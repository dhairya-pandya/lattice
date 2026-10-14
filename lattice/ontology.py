"""Node/edge vocabulary and identity keys."""
from __future__ import annotations

import re
import unicodedata

from pydantic import BaseModel, Field

NODE_LABELS = {
    "Person", "Team", "Client", "Project", "Document", "Decision", "Task",
    "Commitment", "Chunk", "Action", "Repo", "File", "PR", "Org",
}
EDGE_TYPES = {
    "MEMBER_OF", "MANAGES", "OWNS", "WORKS_ON", "ACCOUNT_FOR", "FOR_CLIENT",
    "DECIDED", "ABOUT", "SUPERSEDES", "ASSIGNED", "PART_OF", "PROMISED_TO",
    "RESPONSIBLE", "MENTIONS", "FROM_DOC", "DEPENDS_ON", "IN_REPO", "IMPORTS",
    "AUTHORED", "TOUCHES", "REVIEWED", "CODEOWNER", "REPO_OF", "CONCERNS",
}

# Property that carries the human identity of each label (Person is special).
_KEY_PROP = {
    "Team": "name", "Client": "name", "Project": "name", "Repo": "name",
    "Document": "path", "Decision": "summary", "Task": "title",
    "Commitment": "summary", "File": "path", "Chunk": "id", "Action": "id",
    "PR": "number", "Org": "name",
}


def normalize(text: str) -> str:
    t = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9@._/ -]", "", t.lower())).strip()


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", normalize(text)).strip("_")


def node_key(label: str, props: dict) -> str:
    """Identity key: Person -> email if known else normalized name; others -> normalized key prop."""
    if label == "Person":
        return normalize(props.get("email") or props["name"])
    return normalize(props[_KEY_PROP[label]])


class Provenance(BaseModel):
    source: str
    quote: str = ""
    confidence: float = Field(default=1.0, ge=0, le=1)
    observed_at: str = ""


def key_prop(label: str) -> str:
    """Property holding the human-readable identity of a label."""
    return "name" if label == "Person" else _KEY_PROP[label]
