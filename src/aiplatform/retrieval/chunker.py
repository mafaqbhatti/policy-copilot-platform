"""Structure-aware chunker: respects section boundaries, packs paragraphs, configurable overlap.

Sizes are in characters (deterministic, no tokenizer dependency). A chunk never crosses a section
(heading) boundary, so a citation can always name the heading it came from.
"""

from __future__ import annotations

import hashlib
import re

from pydantic import BaseModel

from aiplatform.retrieval.parsers import Section

_SENTENCE = re.compile(r"(?<=[.!?])\s+")


class RawChunk(BaseModel):
    heading: str
    text: str

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


def _split_long(text: str, size: int) -> list[str]:
    """Split one oversized paragraph into pieces <= size (sentences first, then words)."""
    pieces: list[str] = []
    current = ""
    for sentence in _SENTENCE.split(text):
        for word_group in _words_to_fit(sentence, size):
            if current and len(current) + 1 + len(word_group) > size:
                pieces.append(current)
                current = word_group
            else:
                current = f"{current} {word_group}".strip()
    if current:
        pieces.append(current)
    return pieces


def _words_to_fit(sentence: str, size: int) -> list[str]:
    if len(sentence) <= size:
        return [sentence]
    out: list[str] = []
    current = ""
    for word in sentence.split():
        while len(word) > size:  # a single token longer than a chunk: hard split
            if current:
                out.append(current)
                current = ""
            out.append(word[:size])
            word = word[size:]
        if current and len(current) + 1 + len(word) > size:
            out.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        out.append(current)
    return out


def _tail(text: str, overlap: int) -> str:
    if overlap <= 0 or len(text) <= overlap:
        return text if overlap > 0 else ""
    tail = text[-overlap:]
    cut = tail.find(" ")
    return tail[cut + 1 :] if cut != -1 else tail


def chunk_sections(sections: list[Section], *, size: int, overlap: int) -> list[RawChunk]:
    if size < 50:
        raise ValueError("chunk size must be at least 50 characters")
    if not 0 <= overlap < size // 2:
        raise ValueError("overlap must be >= 0 and less than half the chunk size")
    chunks: list[RawChunk] = []
    for section in sections:
        paragraphs: list[str] = []
        for para in re.split(r"\n\s*\n", section.text):
            para = para.strip()
            if not para:
                continue
            paragraphs.extend(_split_long(para, size) if len(para) > size else [para])
        buf = ""
        for para in paragraphs:
            if buf and len(buf) + 2 + len(para) > size:
                chunks.append(RawChunk(heading=section.heading, text=buf))
                carry = _tail(buf, overlap)
                buf = f"{carry}\n\n{para}" if carry and len(carry) + 2 + len(para) <= size else para
            else:
                buf = f"{buf}\n\n{para}" if buf else para
        if buf:
            chunks.append(RawChunk(heading=section.heading, text=buf))
    return chunks
