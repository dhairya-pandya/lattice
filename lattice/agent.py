"""Question-answering agent: a bounded tool loop over the Cypher tools, plus the playbooks."""
from __future__ import annotations

import json

from pydantic import BaseModel, Field

from .answer import compose
from .llm import Provider, get_provider
from .playbooks import Action, Playbooks
from .store import Store
from .tools import Tools

MAX_STEPS = 6

SYSTEM = (
    "You are Lattice, a company-brain assistant. Answer ONLY from tool results; never use outside knowledge. "
    "Cite sources: document ids or short quotes from the results, and name the graph path (A -REL-> B) that "
    "supports each claim. If the tools return no evidence, answer exactly 'unknown' and say what is missing."
)

_S = lambda **props: {"type": "object", "properties": props, "required": list(props)}   # noqa: E731
_STR = lambda d: {"type": "string", "description": d}                                    # noqa: E731

TOOL_SPECS = [
    {"name": "who_knows", "description": "Rank people who know a topic, project, client or file.",
     "parameters": _S(topic=_STR("topic or entity name"))},
    {"name": "why_decided", "description": "Decisions about a subject with deciders, rationale, sources, supersession.",
     "parameters": _S(subject=_STR("subject keyword"))},
    {"name": "impact_of", "description": "What depends on a file, project, client, person or team.",
     "parameters": _S(entity=_STR("entity name"))},
    {"name": "departure_impact", "description": "What breaks or lacks an owner if a person leaves.",
     "parameters": _S(person=_STR("person name"))},
    {"name": "open_commitments", "description": "Open client commitments, optionally for one client.",
     "parameters": {"type": "object", "properties": {"client": _STR("client name filter")}}},
    {"name": "trace_path", "description": "Shortest relationship path between two entities.",
     "parameters": _S(a=_STR("first entity"), b=_STR("second entity"))},
    {"name": "key_people", "description": "Most connected people (PageRank).",
     "parameters": {"type": "object", "properties": {"limit": {"type": "integer"}}}},
    {"name": "search", "description": "Full-text search over entities and document chunks.",
     "parameters": _S(text=_STR("search text"))},
    {"name": "pr_blast_radius", "description": "Dependents, reviewers and decisions for changed files.",
     "parameters": _S(files={"type": "array", "items": {"type": "string"}})},
]


class Answer(BaseModel):
    text: str
    tool_calls: list[dict] = Field(default_factory=list)   # [{name, args, cypher}]
    paths: list[dict] = Field(default_factory=list)
    citations: list[dict] = Field(default_factory=list)    # [{doc, quote}]


def _citations(obj, out: list[dict]):
    """Pull document ids and quotes out of a tool result."""
    if isinstance(obj, dict):
        if "doc" in obj and obj.get("quote") is not None:
            out.append({"doc": obj["doc"], "quote": obj["quote"]})
        elif obj.get("document") and (obj.get("snippet") or obj.get("title")):
            out.append({"doc": obj["document"], "quote": obj.get("snippet", "")})
        elif obj.get("document"):
            out.append({"doc": obj["document"], "quote": ""})
        for k, v in obj.items():
            if k == "documents" and isinstance(v, list) and v and isinstance(v[0], str):
                out.extend({"doc": d, "quote": ""} for d in v)
            else:
                _citations(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _citations(v, out)


def _has_evidence(res) -> bool:
    if isinstance(res, dict):
        if res.get("entity", 1) is None or res.get("person", 1) is None or res.get("found", True) is False:
            return False
        return any(_has_evidence(v) for v in res.values() if not isinstance(v, (str, int, float, bool, type(None))))
    return bool(res)


class Agent:
    def __init__(self, store: Store, provider: Provider | None = None):
        self.store = store
        self.provider = provider or get_provider()
        self.tools = Tools(store)
        self.playbooks = Playbooks(store, self.provider)

    def ask(self, question: str) -> Answer:
        msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}]
        calls: list[dict] = []
        paths: list[dict] = []
        cites: list[dict] = []
        text = ""
        evidence = False
        outs: list[dict] = []
        exhausted = False
        provider, fell_back = self.provider, False
        for _ in range(MAX_STEPS):
            try:
                reply = provider.chat(msgs, TOOL_SPECS)
            except Exception:   # LLM down or rate-limited: continue with the deterministic router + composer
                from .llm.fake import FakeProvider
                provider, fell_back = FakeProvider(), True
                reply = provider.chat(msgs, TOOL_SPECS)
            if not reply.tool_calls:
                text = reply.text
                break
            msgs.append({"role": "assistant", "content": reply.text,
                         "tool_calls": [{"name": c.name, "args": c.args} for c in reply.tool_calls]})
            for c in reply.tool_calls:
                fn = getattr(self.tools, c.name, None) if c.name in {t["name"] for t in TOOL_SPECS} else None
                try:
                    out = fn(**c.args) if fn else {"results": [], "paths": [], "cypher": [],
                                                    "error": f"unknown tool {c.name}"}
                except Exception as e:   # surface to the model instead of crashing the loop
                    out = {"results": [], "paths": [], "cypher": [], "error": f"{type(e).__name__}: {e}"}
                calls.append({"name": c.name, "args": c.args, "cypher": out.get("cypher", [])})
                outs.append({"name": c.name, "args": c.args, "results": out.get("results")})
                paths += out.get("paths", [])
                _citations(out.get("results"), cites)
                evidence = evidence or _has_evidence(out.get("results"))
                msgs.append({"role": "tool", "name": c.name, "content": json.dumps(out["results"] if "results" in out else out,
                                                                                    default=str)[:12000]})
        else:
            text, exhausted = "unknown: no conclusion within the step limit.", True
        composed = None
        if calls and evidence and not exhausted and (fell_back or getattr(provider, "name", "") == "fake" or not text.strip()):
            composed = compose(outs)
            text = composed[0] or text
        if calls and not evidence:
            looked = "; ".join(f"{c['name']}({', '.join(str(v) for v in c['args'].values())})" for c in calls[:3])
            text = f"unknown: the graph has no evidence for this question (looked with {looked})."
        seen, uniq = set(), []
        for p in paths:
            k = (p["src"]["key"], p["rel"], p["dst"]["key"])
            if k not in seen:
                seen.add(k)
                uniq.append(p)
        cseen, ucites = set(), []
        for c in cites:
            k = (c["doc"], c["quote"])
            if k not in cseen:
                cseen.add(k)
                ucites.append(c)
        if composed and composed[1] and evidence:
            ucites = composed[1]   # numbering must match the [n] markers in the composed text
        return Answer(text=text or "unknown", tool_calls=calls, paths=uniq, citations=ucites)

    # playbooks
    def departure(self, person: str) -> Action | None:
        return self.playbooks.departure(person)

    def check_contradictions(self, since: str | None = None) -> list[Action]:
        return self.playbooks.check_contradictions(since)

    def review_pr(self, files: list[str] | str) -> Action:
        return self.playbooks.review_pr(files)

    def list_actions(self, kind: str | None = None) -> list[Action]:
        return self.playbooks.list_actions(kind)
