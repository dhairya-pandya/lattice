"""Deterministic answer composer: turns tool results into a short human answer with numbered citations.

Used when the provider is the fake one, and as the fallback when the LLM fails. Text uses **bold** and [n]
markers; `n` indexes the returned citation list ([{doc, quote}], 1-based).
"""
from __future__ import annotations

import re

VERB = {"ACCOUNT_FOR": "is account manager for", "OWNS": "owns", "MANAGES": "manages", "WORKS_ON": "works on",
        "AUTHORED": "authored", "CODEOWNER": "is codeowner of", "DECIDED": "decided", "ASSIGNED": "is assigned",
        "RESPONSIBLE": "is responsible for", "PROMISED_TO": "promised to", "FOR_CLIENT": "is for",
        "DEPENDS_ON": "depends on", "IMPORTS": "imports", "MEMBER_OF": "is a member of", "SUPERSEDES": "supersedes",
        "ABOUT": "is about", "MENTIONS": "mentions", "SHARES": "shares work with"}


class Cites:
    def __init__(self):
        self.items: list[dict] = []
        self._idx: dict[tuple, int] = {}

    def add(self, doc: str | None, quote: str = "") -> str:
        """Register a source; returns ' [n]' to append to a sentence, or '' when there is no source."""
        if not doc:
            return ""
        quote = re.sub(r"\s+", " ", quote or "").strip()
        if len(quote) > 240:
            quote = quote[:237].rstrip() + "..."
        k = (doc, quote)
        if k not in self._idx:
            self.items.append({"doc": doc, "quote": quote})
            self._idx[k] = len(self.items)
        return f" [{self._idx[k]}]"


def _plural(n: int, word: str, plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def _join(items: list[str], limit: int = 4) -> str:
    items = [i for i in items if i]
    if len(items) > limit:
        items = items[:limit] + [f"{len(items) - limit} more"]
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _bold(s: str) -> str:
    return f"**{s}**"


def _ev_phrase(rel: str, rows: list[dict], c: Cites, person: str = "") -> str:
    names = [r["target"] for r in rows]
    r0 = next((r for r in rows if r.get("doc")), None)
    if r0 and r0["doc"].startswith("repo:") and rel in ("AUTHORED", "CODEOWNER"):
        q = (f"git history: {person} made {r0.get('commits', 1)} commits to {r0['target']}" if rel == "AUTHORED"
             else f"CODEOWNERS: {r0['target']} is owned by {person}")
        cite = c.add(r0["doc"], q)
    else:
        cite = c.add(r0["doc"], r0.get("quote", "")) if r0 else ""
    if rel == "AUTHORED":
        n = sum(r.get("commits", 1) for r in rows)
        what = _join(names, 2)
        return f"author of {what} ({_plural(n, 'commit')}){cite}"
    if rel == "RESPONSIBLE":
        open_rows = [r for r in rows if r.get("open", True)]
        done = len(rows) - len(open_rows)
        names = [r["target"] for r in open_rows]
        tail = f", {done} already done" if done and names else ""
        if not names:
            return f"delivered {_plural(done, 'commitment')}{cite}"
        if len(names) > 2:
            return f"responsible for {_plural(len(names), 'open commitment')} (e.g. {names[0]}){tail}{cite}"
        return f"responsible for {_join(names)}{tail}{cite}"
    if rel == "DECIDED":
        return f"decided “{_join(names, 2)}”{cite}"
    if rel == "ASSIGNED":
        return f"assigned {_plural(len(names), 'task')}{cite}"
    verb = {"ACCOUNT_FOR": "account manager for", "OWNS": "owns", "CODEOWNER": "codeowner of", "WORKS_ON": "works on",
            "MANAGES": "manages"}.get(rel, VERB.get(rel, rel.lower()))
    return f"{verb} {_join(names)}{cite}"


ORDER = ["ACCOUNT_FOR", "OWNS", "CODEOWNER", "AUTHORED", "DECIDED", "RESPONSIBLE", "MANAGES", "ASSIGNED", "WORKS_ON"]


def _who_knows(args: dict, res: list, c: Cites) -> str:
    topic = args.get("topic", "")
    if not res:
        return ""
    def describe(p: dict, limit: int) -> str:
        groups: dict[str, list[dict]] = {}
        for e in p["evidence"]:
            groups.setdefault(e["rel"], []).append(e)
        parts = [_ev_phrase(r, groups[r], c, p['person']) for r in ORDER if r in groups]
        return ", ".join(parts[:limit])
    top = res[0]
    out = f"{_bold(top['person'])} knows {topic} best: {describe(top, 4)}."
    rest = []
    for p in res[1:3]:
        rest.append(f"{_bold(p['person'])} ({describe(p, 2)})")
    if rest:
        out += " Next: " + "; ".join(rest) + "."
    return out


def _why_decided(args: dict, res: list, c: Cites) -> str:
    if not res:
        return ""
    ordered = sorted(res, key=lambda d: (d["status"] != "current", -len(d.get("date") or "")))
    parts = []
    for d in ordered[:3]:
        src = d["sources"][0] if d["sources"] else {}
        cite = c.add(src.get("doc"), _decision_quote(src.get("quote", "")))
        who = _join(d["deciders"]) or "unknown"
        head = f"{_bold(d['decision'])} ({d['date']}, decided by {who}){cite}"
        why = f" Rationale: {d['rationale'].rstrip('.')}." if d.get("rationale") else ""
        if d["status"] == "current":
            rep = f" It replaced “{_join(d['supersedes'], 2)}”." if d["supersedes"] else ""
            parts.append(f"{head} is the current decision.{rep}{why}")
        else:
            parts.append(f"{head} was later superseded by “{_join(d['superseded_by'], 2)}”.{why}")
    return " ".join(parts)


def _decision_quote(q: str) -> str:
    return re.sub(r"\n", " | ", q or "")


def _impact_of(args: dict, res: dict, c: Cites) -> str:
    e = res.get("entity")
    if not e:
        return ""
    name, lbl = e["name"], e["label"]
    deps = res.get("dependents", [])
    bits = []
    if lbl == "File":
        direct = [d["name"] for d in deps if d["depth"] == 1]
        far = [d["name"] for d in deps if d["depth"] > 1]
        if deps:
            bits.append(f"Changing {_bold(name)} touches {_plural(len(deps), 'dependent file')}: "
                        f"{_join(direct)} directly" + (f", and {_join(far)} transitively" if far else "") + ".")
        else:
            bits.append(f"Nothing in the graph imports {_bold(name)}, so a change stays local.")
        auth = [p for p in res.get("people", []) if p["rel"] == "AUTHORED"]
        if auth:
            cite = c.add(auth[0].get("source"), f"{auth[0]['person']}: {auth[0]['commits']} commits to {name}")
            sole = len({p["person"] for p in auth}) == 1
            bits.append(f"{_bold(auth[0]['person'])} is the " + ("sole author" if sole else "main author") +
                        f" ({_plural(auth[0]['commits'], 'commit')}){cite}.")
        owners = [p["person"] for p in res.get("people", []) if p["rel"] == "CODEOWNER"]
        if owners:
            bits.append(f"Codeowner: {_join(owners)}.")
    elif lbl == "Project":
        if deps:
            bits.append(f"{_plural(len(deps), 'project')} depend on {_bold(name)}: {_join([d['name'] for d in deps])}.")
        else:
            bits.append(f"No other project depends on {_bold(name)}.")
    elif lbl == "Client":
        bits.append(f"{_bold(name)} has {_plural(len(deps), 'project')}: {_join([d['name'] for d in deps])}.")
    else:
        bits.append(f"{_bold(name)} is directly connected to {_plural(len(deps), 'entity', 'entities')}: "
                    f"{_join([d['name'] for d in deps], 6)}.")
    if res.get("clients") and lbl in ("File", "Project"):
        bits.append(f"That reaches {_plural(len(res['clients']), 'client')}: {_join(res['clients'])}.")
    cm = res.get("open_commitments", [])
    if cm:
        first = cm[0]
        cite = c.add(first.get("doc"), first.get("quote", ""))
        bits.append(f"{_plural(len(cm), 'open commitment')} at stake, next due {first['due']}: "
                    f"{first['commitment']} (owner {first['owner'] or 'unassigned'}){cite}.")
    return " ".join(bits)


def _departure(args: dict, res: dict, c: Cites) -> str:
    if not res.get("key"):
        return ""
    p = res["person"]
    cl, files, cms = sorted(res["clients_without_owner"]), res["sole_author_files"], res["open_commitments"]
    head = (f"{_bold(p)} leaving orphans {_plural(len(cl), 'client')}"
            + (f" ({_join(cl)})" if cl else "") + f", {_plural(len(files), 'sole-authored file')}"
            + (f" ({_join(files, 3)})" if files else "") + f" and {_plural(len(cms), 'open commitment')}")
    if cms:
        cite = c.add(cms[0].get("doc"), cms[0].get("quote", ""))
        head += f", the first due {cms[0]['due']}: {cms[0]['commitment']}{cite}"
    out = head + "."
    if res.get("owns") or res.get("manages"):
        out += f" They also own {_join(res['owns']) or 'nothing'}" + \
               (f" and manage {_join(res['manages'])}" if res["manages"] else "") + "."
    succ = res.get("successors", [])[:3]
    if succ:
        out += " Best successors by shared work: " + "; ".join(
            f"{_bold(s['person'])} ({_plural(s['score'], 'shared link')})" for s in succ) + "."
    return out + " Use the “What if…” tab for the full handoff plan."


def _commitments(args: dict, res: list, c: Cites) -> str:
    if not res:
        return ""
    by: dict[str, list[dict]] = {}
    for r in res:
        by.setdefault(r["client"] or "no client", []).append(r)
    parts = []
    for client, rows in by.items():
        items = []
        for r in rows[:5]:
            items.append(f"{r['commitment']} (due {r['due']}, {r['owner'] or 'unassigned'}){c.add(r.get('doc'), r.get('quote', ''))}")
        more = f", plus {len(rows) - 5} more" if len(rows) > 5 else ""
        parts.append(f"{_bold(client)} has {_plural(len(rows), 'open commitment')}: " + "; ".join(items) + more + ".")
    return " ".join(parts)


def _trace(args: dict, res: dict, c: Cites) -> str:
    if not res.get("found"):
        return ""
    steps = res.get("steps") or []
    a, b = res["from"]["name"], res["to"]["name"]
    parts = [f"{s['src']} {VERB.get(s['rel'], s['rel'].lower())} {s['dst']}{c.add(s.get('doc'), s.get('quote', ''))}"
             for s in steps]
    return f"{_bold(a)} connects to {_bold(b)} in {_plural(res['length'], 'hop')}: " + " → ".join(parts) + "."


def _key_people(args: dict, res: list, c: Cites) -> str:
    if not res:
        return ""
    lines = [f"{i}. {_bold(p['person'])}" + (f" ({p['role']})" if p.get("role") else "") for i, p in enumerate(res[:6], 1)]
    return "The most connected people by PageRank over the whole graph: " + "; ".join(lines) + "."


def _search(args: dict, res: dict, c: Cites) -> str:
    ents, chunks = res.get("entities", []), res.get("chunks", [])
    if not ents and not chunks:
        return ""
    out = []
    if ents:
        names = [e["name"] + " (" + e["label"] + ")" for e in ents]
        out.append(f"Matching entities: {_join(names, 5)}.")
    for ch in chunks[:3]:
        out.append(f"{ch['title'] or ch['document']}: “{ch['snippet'].strip()}”{c.add(ch['document'], ch['snippet'])}")
    return " ".join(out)


def _pr(args: dict, res: dict, c: Cites) -> str:
    if not res.get("files"):
        return ""
    out = f"Changing {_join(res['files'], 3)} has {res['risk']} blast radius: {_plural(len(res['dependents']), 'dependent file')}."
    if res["suggested_reviewers"]:
        out += " Suggested reviewers: " + _join([r["person"] for r in res["suggested_reviewers"][:3]]) + "."
    if res["decisions"]:
        out += f" Related decision: {res['decisions'][0]['decision']}."
    return out


COMPOSERS = {"who_knows": _who_knows, "why_decided": _why_decided, "impact_of": _impact_of,
             "departure_impact": _departure, "open_commitments": _commitments, "trace_path": _trace,
             "key_people": _key_people, "search": _search, "pr_blast_radius": _pr}


def compose(calls: list[dict]) -> tuple[str, list[dict]]:
    """calls: [{name, args, results}] -> (text with [n] markers, citations). Empty text when nothing to say."""
    c = Cites()
    parts = []
    for call in calls:
        fn = COMPOSERS.get(call["name"])
        if fn and call.get("results") is not None:
            try:
                t = fn(call.get("args", {}), call["results"], c)
            except Exception:
                t = ""
            if t:
                parts.append(t)
    return "\n\n".join(parts), c.items
