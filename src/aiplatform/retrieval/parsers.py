"""Document parsers: md, txt, html, pdf -> structured sections (layer 03 ingestion).

Parsers never execute or fetch anything. HTML content that a human reader would not see (hidden
elements, comments, script/style) is NOT part of the returned sections; it is returned separately
in `hidden_text` so the ingestion scanner can flag poisoned documents.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

import yaml
from pydantic import BaseModel, Field

SUPPORTED_SUFFIXES = frozenset({".md", ".txt", ".html", ".htm", ".pdf"})


class ParseError(ValueError):
    """The document could not be parsed (corrupt, encrypted, too large, unsupported)."""


class Section(BaseModel):
    heading: str
    text: str


class ParsedDocument(BaseModel):
    title: str = ""
    sections: list[Section]
    hidden_text: str = ""  # text present in the file but not visible to a reader
    front_matter: dict[str, Any] = Field(default_factory=dict)

    def visible_text(self) -> str:
        return "\n\n".join(s.text for s in self.sections)


_FRONT = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", re.DOTALL)
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ParseError("file is not valid UTF-8 text") from exc


def split_front_matter(text: str) -> tuple[dict[str, Any], str]:
    match = _FRONT.match(text)
    if not match:
        return {}, text
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise ParseError("invalid YAML front matter") from exc
    if not isinstance(meta, dict):
        raise ParseError("front matter must be a mapping")
    return meta, match.group(2)


def parse_markdown(data: bytes, *, fallback_title: str = "") -> ParsedDocument:
    meta, body = split_front_matter(_decode(data))
    sections: list[Section] = []
    stack: list[tuple[int, str]] = []
    buf: list[str] = []
    in_fence = False

    def flush() -> None:
        text = "\n".join(buf).strip()
        if text:
            heading = " > ".join(h for _, h in stack)
            sections.append(Section(heading=heading, text=text))
        buf.clear()

    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        match = None if in_fence else _MD_HEADING.match(line)
        if match:
            flush()
            level, title = len(match.group(1)), match.group(2)
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
        else:
            buf.append(line)
    flush()
    title = str(meta.get("title") or "")
    if not title:
        first = next((h for _, h in stack[:1]), "")
        title = first or sections[0].heading if sections else fallback_title
    return ParsedDocument(title=title or fallback_title, sections=sections, front_matter=meta)


def parse_text(data: bytes, *, fallback_title: str = "") -> ParsedDocument:
    meta, body = split_front_matter(_decode(data))
    text = body.strip()
    sections = [Section(heading="", text=text)] if text else []
    return ParsedDocument(
        title=str(meta.get("title") or fallback_title), sections=sections, front_matter=meta
    )


_VOID = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    }
)
_DROP = frozenset({"script", "style", "template", "noscript", "svg", "iframe", "object"})
_BLOCK = frozenset(
    {"p", "div", "li", "tr", "br", "section", "article", "ul", "ol", "table", "blockquote", "pre"}
)
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0|opacity\s*:\s*0(?![.\d])"
    r"|left\s*:\s*-\d{3,}",
    re.I,
)


@dataclass
class _HtmlState:
    title: str = ""
    sections: list[Section] = field(default_factory=list)
    hidden: list[str] = field(default_factory=list)


class _HtmlExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.state = _HtmlState()
        self._stack: list[tuple[str, bool, bool]] = []  # tag, hidden, dropped
        self._buf: list[str] = []
        self._heading_stack: list[tuple[int, str]] = []
        self._capture_heading: int | None = None
        self._heading_buf: list[str] = []
        self._in_title = False

    def _hidden(self) -> bool:
        return any(h for _, h, _ in self._stack)

    def _dropped(self) -> bool:
        return any(d for _, _, d in self._stack)

    def _flush(self) -> None:
        text = re.sub(r"[ \t\r\f\v]+", " ", "".join(self._buf))
        text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
        if text:
            heading = " > ".join(h for _, h in self._heading_stack)
            self.state.sections.append(Section(heading=heading, text=text))
        self._buf.clear()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID:
            if tag == "br" and not self._hidden():
                self._buf.append("\n")
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        hidden = (
            "hidden" in a
            or a.get("aria-hidden", "").lower() == "true"
            or bool(_HIDDEN_STYLE.search(a.get("style", "")))
        )
        self._stack.append((tag, hidden, tag in _DROP))
        if tag == "title":
            self._in_title = True
        if len(tag) == 2 and tag[0] == "h" and tag[1] in "123456" and not self._hidden():
            self._flush()
            self._capture_heading = int(tag[1])
            self._heading_buf = []
        elif tag in _BLOCK and not self._hidden() and not self._dropped():
            self._buf.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID:
            return
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                del self._stack[i:]
                break
        else:
            return
        if tag == "title":
            self._in_title = False
        if self._capture_heading is not None and tag == f"h{self._capture_heading}":
            level = self._capture_heading
            title = " ".join("".join(self._heading_buf).split())
            self._capture_heading = None
            if title:
                while self._heading_stack and self._heading_stack[-1][0] >= level:
                    self._heading_stack.pop()
                self._heading_stack.append((level, title))
        elif tag in _BLOCK and not self._hidden():
            self._buf.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.state.title += data
            return
        if self._dropped() or self._hidden():
            if data.strip():
                self.state.hidden.append(data.strip())
            return
        if self._capture_heading is not None:
            self._heading_buf.append(data)
        else:
            self._buf.append(data)

    def handle_comment(self, data: str) -> None:
        if data.strip():
            self.state.hidden.append(data.strip())

    def close(self) -> None:
        super().close()
        self._flush()


def parse_html(data: bytes, *, fallback_title: str = "") -> ParsedDocument:
    parser = _HtmlExtractor()
    try:
        parser.feed(_decode(data))
        parser.close()
    except (ValueError, AssertionError) as exc:  # HTMLParser can raise on malformed input
        raise ParseError(f"invalid HTML: {exc}") from exc
    st = parser.state
    return ParsedDocument(
        title=" ".join(st.title.split()) or fallback_title,
        sections=st.sections,
        hidden_text="\n".join(st.hidden),
    )


def parse_pdf(data: bytes, *, fallback_title: str = "", max_pages: int = 300) -> ParsedDocument:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ParseError("encrypted PDFs are not supported")
        if len(reader.pages) > max_pages:
            raise ParseError(f"PDF has more than {max_pages} pages")
        sections = []
        for number, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if text:
                sections.append(Section(heading=f"Page {number}", text=text))
    except ParseError:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, OSError, RecursionError) as exc:
        raise ParseError(f"invalid PDF: {type(exc).__name__}") from exc
    return ParsedDocument(title=fallback_title, sections=sections)


def parse_document(
    suffix: str, data: bytes, *, fallback_title: str = "", max_pdf_pages: int = 300
) -> ParsedDocument:
    suffix = suffix.lower()
    if suffix == ".md":
        return parse_markdown(data, fallback_title=fallback_title)
    if suffix == ".txt":
        return parse_text(data, fallback_title=fallback_title)
    if suffix in {".html", ".htm"}:
        return parse_html(data, fallback_title=fallback_title)
    if suffix == ".pdf":
        return parse_pdf(data, fallback_title=fallback_title, max_pages=max_pdf_pages)
    raise ParseError(f"unsupported file type {suffix!r}")
