"""Deterministic provider for tests and offline demos: regex extraction tuned to the synth formats,
hashing embeddings, keyword tool routing."""
from __future__ import annotations

import csv
import hashlib
import io
import math
import re
from email.utils import getaddresses

from ..loaders import RawDoc
from .base import ChatReply, Entity, Extraction, Relation, ToolCall

DIM = 256
DATE = r"\d{4}-\d\d-\d\d"
STOP = {"who", "whom", "knows", "know", "about", "what", "whats", "which", "where", "why", "was", "were", "is", "are",
        "the", "a", "an", "of", "to", "do", "does", "did", "we", "how", "when", "decided", "decide", "decision",
        "impact", "if", "leaves", "leave", "leaving", "left", "on", "for", "me", "tell", "show", "and", "between", "path",
        "from", "open", "commitments", "commitment", "promises", "happens", "happen", "break", "breaks", "change",
        "changes", "changing", "find", "search", "expert", "experts", "in", "our", "client", "clients", "goes", "go",
        "down", "fails", "fail", "outage", "connected", "connection", "relate", "related", "with", "us", "i", "it",
        "key", "people", "person", "most", "top", "outstanding", "pending", "items", "work", "move", "off", "choose",
        "chose", "pick", "picked", "use", "used", "using", "affect", "affects", "depend", "depends", "can", "should",
        "will", "would", "has", "have", "any", "all", "there", "this", "that", "then", "than", "or", "as", "at", "by",
        "be", "been", "owns", "own", "owner", "owned", "responsible", "handles", "handle", "being", "so", "no", "not", "my", "your", "their", "project", "file", "team", "service"}



class _B:
    """Collects entities and relations while parsing one document."""

    def __init__(self):
        self.ents: dict[tuple[str, str], Entity] = {}
        self.rels: list[Relation] = []

    def ent(self, label: str, name: str, aliases: list[str] | None = None, **props):
        name = name.strip()
        e = self.ents.setdefault((label, name), Entity(label=label, name=name))
        e.props.update({k: v for k, v in props.items() if v not in (None, "")})
        for a in aliases or []:
            if a not in e.aliases:
                e.aliases.append(a)
        return name

    def rel(self, sl, s, rel, dl, d, quote, conf=1.0):
        self.rels.append(Relation(src_label=sl, src=s.strip(), rel=rel, dst_label=dl, dst=d.strip(),
                                  quote=quote.strip(), confidence=conf))

    def done(self) -> Extraction:
        return Extraction(entities=list(self.ents.values()), relations=self.rels)


def _field(text: str, name: str) -> str | None:
    m = re.search(rf"^{name}: (.+)$", text, re.M)
    return m.group(1).strip() if m else None


def _client_of(summary: str) -> str | None:
    m = re.search(r"\b(?:to|with|for) ((?:[A-Z][\w&]*)(?: [A-Z][\w&]*)*)$", summary)
    return m.group(1) if m else None


def _roster(b: _B, text: str):
    if not text.lower().startswith("name,email"):
        return
    for row in csv.DictReader(io.StringIO(text)):
        n, q = row["name"], ",".join(row.values())
        b.ent("Person", n, email=row["email"], role=row.get("role"))
        if row.get("team"):
            b.ent("Team", row["team"])
            b.rel("Person", row["email"], "MEMBER_OF", "Team", row["team"], q)
        if row.get("manager"):
            b.ent("Person", row["manager"])
            b.rel("Person", row["manager"], "MANAGES", "Person", row["email"], q)


def _commitments(b: _B, text: str):
    for m in re.finditer(rf"^Commitment: (.+?) by ({DATE})\. Owner: (.+?)\. Status: (\w+)", text, re.M):
        summ, due, owner, status = m.groups()
        b.ent("Commitment", summ, due=due, status=status)
        b.ent("Person", owner)
        b.rel("Person", owner, "RESPONSIBLE", "Commitment", summ, m.group(0))
        if client := _client_of(summ):
            b.ent("Client", client)
            b.rel("Commitment", summ, "PROMISED_TO", "Client", client, m.group(0))


def _actions(b: _B, text: str, project: str | None):
    for m in re.finditer(rf"^Action: (.+?) to (.+?) by ({DATE})( \[done\])?$", text, re.M):
        who, what, due, done = m.groups()
        b.ent("Task", what, due=due, status="done" if done else "open")
        b.ent("Person", who)
        b.rel("Person", who, "ASSIGNED", "Task", what, m.group(0))
        if project:
            b.rel("Task", what, "PART_OF", "Project", project, m.group(0))


def _decisions(b: _B, text: str, date: str | None):
    pat = r"^Decision: (.+)\nSubject: (.+)\nOwner: (.+)\nRationale: (.+)$"
    for m in re.finditer(pat, text, re.M):
        summ, subj, owner, why = m.groups()
        b.ent("Decision", summ, date=date, rationale=why, subject=subj)
        b.ent("Person", owner)
        b.rel("Person", owner, "DECIDED", "Decision", summ, m.group(0))
    by_date = {}
    lines = re.findall(rf"^- \[({DATE})\] Decision: (.+?) \(Subject: (.+?); Owner: (.+?)\)\.(.*)$", text, re.M)
    for d, summ, *_ in lines:
        by_date[d] = summ
    for d, summ, subj, owner, rest in lines:
        b.ent("Decision", summ, date=d, subject=subj)
        b.ent("Person", owner)
        b.rel("Person", owner, "DECIDED", "Decision", summ, f"[{d}] Decision: {summ}")
        if (r := re.search(rf"Replaces the ({DATE}) .*?decision", rest)) and r.group(1) in by_date:
            b.rel("Decision", summ, "SUPERSEDES", "Decision", by_date[r.group(1)], r.group(0))


def _meeting(b: _B, text: str):
    date, project, client = _field(text, "Date"), _field(text, "Project"), _field(text, "Client")
    if project:
        b.ent("Project", project)
    if client:
        b.ent("Client", client)
        if project:
            b.rel("Project", project, "FOR_CLIENT", "Client", client, f"Project: {project} / Client: {client}")
    if att := _field(text, "Attendees"):
        for a in att.split(","):
            b.ent("Person", a)
            if project:
                b.rel("Person", a, "WORKS_ON", "Project", project, f"Attendees: {att}", 0.7)
    _decisions(b, text, date)
    _actions(b, text, project)


def _postmortem(b: _B, text: str):
    owner, project, comp = _field(text, "Owner"), _field(text, "Project"), _field(text, "Component")
    b.ent("File", comp, path=comp)
    if project:
        b.ent("Project", project)
    if owner:
        b.ent("Person", owner)
        if project:
            b.rel("Person", owner, "WORKS_ON", "Project", project, f"Owner: {owner}", 0.8)


def _sow(b: _B, text: str):
    client, project = _field(text, "Client"), _field(text, "Project")
    if client:
        b.ent("Client", client)
    if project:
        b.ent("Project", project, status="active")
        if client:
            b.rel("Project", project, "FOR_CLIENT", "Client", client, f"Client: {client}")
    if am := _field(text, "Account Manager"):
        b.ent("Person", am)
        if client:
            b.rel("Person", am, "ACCOUNT_FOR", "Client", client, f"Account Manager: {am}")
    if lead := _field(text, "Engagement Lead"):
        b.ent("Person", lead)
        b.rel("Person", lead, "OWNS", "Project", project, f"Engagement Lead: {lead}")
    for dep in (_field(text, "Depends on") or "").split(","):
        if dep.strip():
            b.ent("Project", dep)
            b.rel("Project", project, "DEPENDS_ON", "Project", dep, f"Depends on: {dep.strip()}")
    for m in re.finditer(rf"^Deliverable: (.+?), due ({DATE})\. Owner: (.+)$", text, re.M):
        what, due, owner = m.groups()
        b.ent("Task", what, due=due, status="open" if due >= "2026-10-15" else "done")
        b.ent("Person", owner)
        b.rel("Person", owner, "ASSIGNED", "Task", what, m.group(0))
        b.rel("Task", what, "PART_OF", "Project", project, m.group(0))


def _client_brief(b: _B, text: str):
    client = _field(text, "Client")
    b.ent("Client", client)
    if am := _field(text, "Account Manager"):
        b.ent("Person", am)
        b.rel("Person", am, "ACCOUNT_FOR", "Client", client, f"Account Manager: {am}")
    if c := re.search(r"^Client Contact: (.+?) <(.+?)>", text, re.M):
        b.ent("Person", c.group(1), email=c.group(2), role="Client contact")
    if e := re.search(r"Escalations go to (.+?) \((.+?)\)\.", text):
        b.ent("Person", e.group(1), aliases=[e.group(2)])


def _email(b: _B, text: str):
    for hdr in ("From", "To", "Cc"):
        if v := _field(text, hdr):
            for name, addr in getaddresses([v]):
                b.ent("Person", name or addr, email=addr)


def _chat(b: _B, text: str):
    for m in re.finditer(r"^\[[^\]]*\] (.+?): ", text, re.M):
        b.ent("Person", m.group(1))


class FakeProvider:
    name = "fake"
    dim = DIM

    def extract(self, doc: RawDoc) -> Extraction:
        b, text = _B(), doc.text
        _roster(b, text) if doc.kind == "csv" else None
        if doc.kind == "chat":
            _chat(b, text)
        elif doc.kind == "eml":
            _email(b, text)
        elif doc.kind == "txt" and text.startswith("STATEMENT OF WORK"):
            _sow(b, text)
        elif doc.kind == "txt" and text.startswith("CLIENT SERVICES SUMMARY"):
            _client_brief(b, text)
        elif doc.kind == "md" and _field(text, "Component"):
            _postmortem(b, text)
        elif doc.kind == "md":
            _meeting(b, text)
        if doc.kind in ("md", "eml", "txt", "pdf", "docx"):
            _commitments(b, text)
        return b.done()

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            v = [0.0] * DIM
            for tok in re.findall(r"[a-z0-9]+", t.lower()):
                h = int.from_bytes(hashlib.md5(tok.encode()).digest()[:8], "big")
                v[h % DIM] += 1.0 if (h >> 32) & 1 else -1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out

    # ------------------------------------------------------------------ chat
    ROUTES = [  # (keywords, tool, argument name); first match wins, so order from most to least specific
        (("leave", "leaves", "leaving", "depart", "quit", "resign", "gone", "hit by a bus", "bus factor"),
         "departure_impact", "person"),
        (("key people", "key person", "most important", "influential", "most connected", "top people",
          "who matters", "central"), "key_people", None),
        (("who knows", "who know", "expert", "who can help", "knows about", "who owns", "who is responsible",
          "who's responsible", "who works on", "go-to", "point of contact", "who should i ask"), "who_knows", "topic"),
        (("why", "decided", "decision", "rationale", "how come", "reason for", "chose", "choose"), "why_decided",
         "subject"),
        (("commitment", "promise", "promised", "what's open", "whats open", "what is open", "open for", "outstanding",
          "open items", "pending", "we owe", "deliverables due"), "open_commitments", "client"),
        (("blast", "pull request", " pr "), "pr_blast_radius", "files"),
        (("path", "connected", "connection", "between", "related to", "relate to", "link between"), "trace_path", None),
        (("impact", "depend", "break", "affect", "goes down", "go down", "is down", "fails", "outage", "changes",
          "changed", "changing", "what happens if"), "impact_of", "entity"),
    ]

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> ChatReply:
        if messages and messages[-1]["role"] == "tool":
            return ChatReply(text="")   # the agent composes the answer deterministically (lattice.answer)
        q = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        low = f" {q.lower()} "
        allowed = {t["name"] for t in tools or []}
        for kws, tool, arg in self.ROUTES:
            if tool in allowed and any(k in low for k in kws):
                return ChatReply(tool_calls=[ToolCall(name=tool, args=self._args(tool, arg, q))])
        if "search" in allowed:
            return ChatReply(tool_calls=[ToolCall(name="search", args={"text": self._topic(q)})])
        return ChatReply(text="I do not have a tool to answer that.")

    @staticmethod
    def _topic(q: str) -> str:
        quoted = re.findall(r"[\"']([^\"'?]{2,})[\"']", q)
        if quoted:
            return quoted[0]
        # paths and dotted names (loyalty/points.py, Next.js) beat everything
        files = re.findall(r"[\w-]+(?:/[\w.-]+)+|\b[\w-]+\.(?:py|js|ts|tsx|md|json)\b", q)
        if files:
            return files[0]
        caps = [c.rstrip(".") for c in re.findall(r"[A-Z][\w.&]*(?: [A-Z][\w.&]*)*", q)]
        caps = [" ".join(w for w in c.split() if w.lower() not in STOP) for c in caps]
        caps = [c for c in caps if c]
        if caps:
            return max(caps, key=len)
        words = [w for w in re.findall(r"[\w./-]+", q) if w.lower().strip("./-") not in STOP]
        return " ".join(words)

    def _args(self, tool: str, arg: str | None, q: str) -> dict:
        if tool == "key_people":
            return {}
        if tool == "trace_path":
            parts = re.split(r"\band\b|\bto\b|\bfrom\b", q)
            names = [self._topic(p) for p in parts if self._topic(p)]
            return {"a": names[0] if names else "", "b": names[1] if len(names) > 1 else ""}
        if tool == "pr_blast_radius":
            return {"files": re.findall(r"[\w/]+\.py", q)}
        if tool == "open_commitments":
            t = self._topic(q)
            return {"client": t} if t and t.lower() not in ("open", "commitments") else {}
        return {arg: self._topic(q)}
