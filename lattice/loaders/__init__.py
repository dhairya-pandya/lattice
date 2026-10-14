"""File loaders: every supported format becomes one or more RawDoc."""
from __future__ import annotations

import csv
import email
import io
import json
from email import policy
from pathlib import Path

from pydantic import BaseModel, Field

SKIP_FILES = {"ground_truth.json"}


class RawDoc(BaseModel):
    id: str            # path relative to the load root (posix)
    path: str          # absolute path on disk
    title: str
    kind: str          # md | txt | csv | chat | json | eml | pdf | docx
    text: str
    meta: dict = Field(default_factory=dict)


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8", errors="replace")


def load_md(p: Path) -> tuple[str, str, dict]:
    text = _read(p)
    title = next((ln.lstrip("# ").strip() for ln in text.splitlines() if ln.startswith("#")), p.stem)
    return title, text, {}


def load_txt(p: Path):
    text = _read(p)
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), p.stem)
    return first.title() if first.isupper() else first, text, {}


def load_csv(p: Path):
    text = _read(p)
    rows = list(csv.DictReader(io.StringIO(text)))
    return p.stem, text, {"rows": rows, "columns": list(rows[0]) if rows else []}


def load_json(p: Path):
    data = json.loads(_read(p))
    if isinstance(data, list) and data and all(isinstance(m, dict) and {"from", "text"} <= m.keys() for m in data):
        text = "\n".join(f"[{m.get('ts', '')}] {m['from']}: {m['text']}" for m in data)
        return p.stem, text, {"messages": data, "chat": True}
    return p.stem, json.dumps(data, indent=2), {"chat": False}


def load_eml(p: Path):
    msg = email.message_from_bytes(p.read_bytes(), policy=policy.default)
    body = msg.get_body(preferencelist=("plain", "html"))
    content = body.get_content() if body else ""
    meta = {k: str(msg[k] or "") for k in ("from", "to", "cc", "subject", "date")}
    header = "\n".join(f"{k.title()}: {v}" for k, v in meta.items() if v)
    return meta["subject"] or p.stem, f"{header}\n\n{content}", meta


def load_pdf(p: Path):
    from pypdf import PdfReader
    r = PdfReader(str(p))
    text = "\n\n".join((pg.extract_text() or "") for pg in r.pages)
    title = (r.metadata.title if r.metadata and r.metadata.title else None) or p.stem
    return title, text, {"pages": len(r.pages)}


def load_docx(p: Path):
    import docx
    d = docx.Document(str(p))
    parts = [para.text for para in d.paragraphs]
    for t in d.tables:
        parts += [" | ".join(c.text for c in row.cells) for row in t.rows]
    text = "\n".join(parts)
    title = d.core_properties.title or next((x for x in parts if x.strip()), p.stem)
    return title, text, {}


LOADERS = {".md": ("md", load_md), ".txt": ("txt", load_txt), ".csv": ("csv", load_csv),
           ".json": ("json", load_json), ".eml": ("eml", load_eml), ".pdf": ("pdf", load_pdf),
           ".docx": ("docx", load_docx)}


def load_file(path: str | Path, root: str | Path | None = None) -> RawDoc | None:
    p = Path(path).resolve()
    ext = p.suffix.lower()
    if ext not in LOADERS or p.name in SKIP_FILES:
        return None
    kind, fn = LOADERS[ext]
    title, text, meta = fn(p)
    if kind == "json" and meta.get("chat"):
        kind = "chat"
    rel = p.relative_to(Path(root).resolve()).as_posix() if root else p.name
    return RawDoc(id=rel, path=str(p), title=title, kind=kind, text=text, meta=meta)


def load_folder(root: str | Path) -> list[RawDoc]:
    """Load every supported file under root. Git repositories and hidden dirs are skipped."""
    root = Path(root).resolve()
    docs = []
    for p in sorted(root.rglob("*")):
        rel_parts = p.relative_to(root).parts
        if not p.is_file() or any(x.startswith(".") for x in rel_parts):
            continue
        if any((root.joinpath(*rel_parts[:i]) / ".git").exists() for i in range(1, len(rel_parts))):
            continue  # inside a nested git repo: handled by lattice.repo
        d = load_file(p, root)
        if d:
            docs.append(d)
    return docs
