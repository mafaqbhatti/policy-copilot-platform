"""Source connectors (v1: a local folder of md/txt/pdf/html).

Access control comes ONLY from the folder manifest `acl.yaml` (admin-controlled). Document
front matter can never grant or widen access: a poisoned document must not be able to make itself
visible. Files with no matching manifest rule are skipped and reported (deny by default).

    default:                      # optional fallback rule
      collection: general
      allowed_roles: [employee]
    rules:                        # first match wins; `*` also crosses directory boundaries
      - match: "hr/*"
        collection: hr
        allowed_roles: [employee, hr]
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol

import yaml
from pydantic import BaseModel, Field, ValidationError

from aiplatform.retrieval.parsers import SUPPORTED_SUFFIXES

MANIFEST_NAME = "acl.yaml"


class ConnectorError(ValueError):
    pass


class SourceDocument(BaseModel):
    source: str
    suffix: str
    data: bytes
    collection: str
    allowed_roles: frozenset[str]


class ListingResult(BaseModel):
    documents: list[SourceDocument] = Field(default_factory=list)
    present_sources: set[str] = Field(default_factory=set)  # every file seen, even skipped ones
    errors: list[dict[str, Any]] = Field(default_factory=list)


class Connector(Protocol):
    def scan(self) -> ListingResult: ...

    @property
    def source_prefix(self) -> str: ...


class _Rule(BaseModel):
    match: str | None = None
    collection: str
    allowed_roles: list[str]


class _Manifest(BaseModel):
    default: _Rule | None = None
    rules: list[_Rule] = Field(default_factory=list)


def load_manifest(root: Path) -> _Manifest:
    path = root / MANIFEST_NAME
    if not path.is_file():
        raise ConnectorError(f"missing {MANIFEST_NAME} in {root}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        manifest = _Manifest.model_validate(raw)
    except (yaml.YAMLError, ValidationError, OSError) as exc:
        raise ConnectorError(f"invalid {MANIFEST_NAME}: {exc}") from exc
    for rule in [*manifest.rules, *([manifest.default] if manifest.default else [])]:
        if not rule.allowed_roles:
            raise ConnectorError("manifest rules must list at least one allowed role")
    return manifest


class LocalFolderConnector:
    def __init__(
        self,
        root: Path,
        *,
        source_prefix: str = "",
        max_file_bytes: int = 2_000_000,
    ) -> None:
        if not root.is_dir():
            raise ConnectorError(f"not a directory: {root}")
        self._root = root.resolve()
        self._prefix = source_prefix
        self._max_bytes = max_file_bytes
        self._manifest = load_manifest(self._root)

    @property
    def source_prefix(self) -> str:
        return self._prefix

    def _rule_for(self, rel: str) -> _Rule | None:
        for rule in self._manifest.rules:
            if rule.match and fnmatch.fnmatchcase(rel, rule.match):
                return rule
        return self._manifest.default

    def _files(self) -> Iterator[Path]:
        for path in sorted(self._root.rglob("*")):
            if path.name.startswith(".") or path.name == MANIFEST_NAME:
                continue
            if path.is_dir() and not path.is_symlink():
                continue
            yield path

    def scan(self) -> ListingResult:
        result = ListingResult()
        for path in self._files():
            rel = path.relative_to(self._root).as_posix()
            source = f"{self._prefix}{rel}"
            result.present_sources.add(source)
            try:
                resolved = path.resolve(strict=True)
            except (OSError, RuntimeError):
                result.errors.append({"source": source, "error": "unreadable"})
                continue
            if self._root not in resolved.parents:
                result.errors.append({"source": source, "error": "path escapes root"})
                continue
            if not resolved.is_file():
                continue
            suffix = path.suffix.lower()
            if suffix not in SUPPORTED_SUFFIXES:
                result.errors.append({"source": source, "error": f"unsupported type {suffix}"})
                continue
            rule = self._rule_for(rel)
            if rule is None:
                result.errors.append({"source": source, "error": "no ACL rule (denied)"})
                continue
            try:
                size = resolved.stat().st_size
                if size > self._max_bytes:
                    result.errors.append({"source": source, "error": "file too large"})
                    continue
                data = resolved.read_bytes()
            except OSError:
                result.errors.append({"source": source, "error": "unreadable"})
                continue
            result.documents.append(
                SourceDocument(
                    source=source,
                    suffix=suffix,
                    data=data,
                    collection=rule.collection,
                    allowed_roles=frozenset(rule.allowed_roles),
                )
            )
        return result
