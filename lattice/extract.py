"""Chunk documents, run the provider, validate, retry once, record failures."""
from __future__ import annotations

from pydantic import BaseModel, Field, ValidationError

from .llm.base import Extraction, Provider
from .loaders import RawDoc

CHUNK_SIZE = 3000
OVERLAP = 300


class ExtractedDoc(BaseModel):
    doc: RawDoc
    chunks: list[str]
    extraction: Extraction = Field(default_factory=Extraction)
    failures: list[str] = Field(default_factory=list)


def chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = OVERLAP) -> list[str]:
    """Split on line boundaries into ~size-char chunks, each overlapping the previous by ~overlap chars."""
    if len(text) <= size:
        return [text] if text.strip() else []
    chunks, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > size:  # a single huge line
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:size])
            line = line[size - overlap:]
        if len(cur) + len(line) > size and cur:
            chunks.append(cur)
            tail = cur[-overlap:]
            cur = tail[tail.find("\n") + 1:] if "\n" in tail else ""
        cur += line
    if cur.strip():
        chunks.append(cur)
    return chunks


def _call(provider: Provider, chunk_doc: RawDoc) -> Extraction:
    last: Exception | None = None
    for _ in range(2):  # one retry
        try:
            out = provider.extract(chunk_doc)
            return out if isinstance(out, Extraction) else Extraction.model_validate(out)
        except (ValidationError, ValueError, Exception) as e:  # provider/network/JSON errors alike
            last = e
    raise last  # type: ignore[misc]


def extract_doc(doc: RawDoc, provider: Provider) -> ExtractedDoc:
    chunks = chunk_text(doc.text)
    result = ExtractedDoc(doc=doc, chunks=chunks)
    for i, text in enumerate(chunks):
        try:
            part = _call(provider, doc.model_copy(update={"text": text}))
        except Exception as e:
            result.failures.append(f"{doc.id}#{i}: {type(e).__name__}: {str(e)[:200]}")
            continue
        result.extraction.entities += part.entities
        result.extraction.relations += part.relations
    return result
