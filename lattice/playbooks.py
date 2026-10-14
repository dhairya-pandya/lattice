"""Deterministic playbooks. Structured content comes from tool outputs; the provider only writes prose."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from .llm import Provider
from .ontology import Provenance, normalize, slugify
from .store import Store
from .tools import Tools, edge_ref, node_ref

CUE = re.compile(r"\b(drop|dropp\w*|replac\w*|instead|switch\w*|no longer|revers\w*|abandon\w*|scrap\w*|move\w* .* to)\b", re.I)
GENERIC = {"the", "and", "for", "with", "to", "of", "a", "in", "on", "use", "move", "drop", "from", "that", "this",
           "rather", "than", "into", "our", "all"}


class Action(BaseModel):
    id: str
    kind: str
    title: str
    summary: str = ""
    payload: dict = Field(default_factory=dict)
    concerns: list[dict] = Field(default_factory=list)   # [{label, key, name}]
    created_at: str = ""
    new: bool = True


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9.]+", s.lower()) if len(w) > 3 and w not in GENERIC}


class Playbooks:
    def __init__(self, store: Store, provider: Provider | None = None):
        self.store = store
        self.provider = provider
        self.tools = Tools(store)

    # ------------------------------------------------------------ plumbing
    def _prose(self, template: str, facts: dict) -> str:
        """Fake/absent provider -> the template; a real provider rewrites it as a short briefing."""
        p = self.provider
        if p is None or getattr(p, "name", "") == "fake":
            return template
        try:
            r = p.chat([{"role": "system", "content": "Rewrite the facts as a concise briefing. Use only the "
                         "given facts; do not add names, dates or claims."},
                        {"role": "user", "content": template + "\n\n" + json.dumps(facts, default=str)[:6000]}])
            return r.text.strip() or template
        except Exception:
            return template

    def _save(self, a: Action, rewrite: bool = True) -> Action:
        """Upsert the Action node and CONCERNS edges. Returns the action with .new telling if it was created."""
        key = normalize(a.id)
        old = self.store.rows("MATCH (n:Action {key: $k}) RETURN n.created_at", {"k": key})
        a.new = not old
        if old and not rewrite:
            a.created_at = old[0][0] or ""
            return a
        a.created_at = old[0][0] if old and old[0][0] else datetime.now(timezone.utc).isoformat()
        self.store.upsert_node("Action", key, {"id": a.id, "kind": a.kind, "title": a.title, "summary": a.summary,
                                               "payload": json.dumps(a.payload, default=str),
                                               "created_at": a.created_at, "status": "open"})
        seen = set()
        for c in a.concerns:
            if (c["label"], c["key"]) in seen:
                continue
            seen.add((c["label"], c["key"]))
            self.store.upsert_edge(("Action", key), "CONCERNS", (c["label"], c["key"]),
                                   prov=Provenance(source=f"playbook:{a.kind}", confidence=1.0))
        return a

    def list_actions(self, kind: str | None = None) -> list[Action]:
        rows = self.store.rows(
            "MATCH (a:Action) WHERE $kind = '' OR a.kind = $kind OPTIONAL MATCH (a)-[:CONCERNS]->(x) "
            "RETURN a.id, a.kind, a.title, a.summary, a.payload, a.created_at, CASE WHEN x IS NULL THEN '' ELSE labels(x)[0] END, x.key, "
            "coalesce(x.name, x.title, x.summary, x.path, x.key) ORDER BY a.created_at DESC, a.id",
            {"kind": kind or ""})
        out: dict[str, Action] = {}
        for i, k, t, s, pl, ca, xl, xk, xn in rows:
            a = out.setdefault(i, Action(id=i, kind=k, title=t, summary=s or "", payload=json.loads(pl or "{}"),
                                         created_at=ca or "", new=False))
            if xl:
                a.concerns.append(node_ref(xl, xk, xn))
        return list(out.values())

    # ------------------------------------------------------------ departure
    def departure(self, person: str) -> Action | None:
        out = self.tools.departure_impact(person)
        r = out["results"]
        if not r.get("key"):
            return None
        leaver = node_ref("Person", r["key"], r["person"])
        succ = r["successors"]
        default = succ[0] if succ else None
        items: list[dict] = []
        concerns = [leaver]

        def pick(rows, default_reason: str):
            """rows: [(person_key, person_name, [edge dicts])] ranked best first."""
            if rows:
                best: dict[str, tuple[str, list]] = {}
                count: dict[str, int] = {}
                for pk, pn, path in rows:
                    count[pk] = count.get(pk, 0) + 1
                    best.setdefault(pk, (pn, path))
                rank = {s["key"]: i for i, s in enumerate(succ)}
                pk = sorted(count, key=lambda k: (-count[k], rank.get(k, 99), k))[0]
                return pk, best[pk][0], best[pk][1]
            if default:
                return default["key"], default["person"], [{"src": node_ref("Person", default["key"], default["person"]),
                                                            "rel": "SHARES", "dst": leaver, "note": default_reason}]
            return None, None, []

        def client_rows(ckey: str, cname: str):
            q = ("MATCH (o:Person)-[:WORKS_ON|OWNS]->(p:Project)-[:FOR_CLIENT]->(c:Client {key: $c}) "
                 "WHERE o.key <> $k RETURN o.key, o.name, p.key, p.name")
            rows = []
            for ok, on, pk, pn in self.store.rows(q, {"c": ckey, "k": r["key"]}):
                rows.append((ok, on, [edge_ref(node_ref("Person", ok, on), "WORKS_ON", node_ref("Project", pk, pn)),
                                      edge_ref(node_ref("Project", pk, pn), "FOR_CLIENT", node_ref("Client", ckey, cname))]))
            return rows

        client_owner: dict[str, tuple] = {}
        for c in self.store.rows("MATCH (p:Person {key: $k})-[:ACCOUNT_FOR]->(c:Client) RETURN c.key, c.name",
                                 {"k": r["key"]}):
            ck, cn = c
            pk, pn, path = pick(client_rows(ck, cn), "closest teammate")
            client_owner[ck] = (pk, pn, path)
            sole = cn in r["clients_without_owner"]
            items.append({"kind": "client", "item": cn, "sole_owner": sole, "new_owner": pn, "new_owner_key": pk,
                          "reason": f"{pn} works on projects for {cn}" if path and path[-1]["rel"] == "FOR_CLIENT"
                          else f"{pn} shares the most work with {r['person']}",
                          "path": path})
            concerns.append(node_ref("Client", ck, cn))
        sole_files = set(r["sole_author_files"]) | set(r["sole_codeowner_files"])
        for fpath in sorted(sole_files):
            fk = normalize(fpath)
            rows = []
            for ok, on, gk, gp, rel in self.store.rows(
                    "MATCH (o:Person)-[:AUTHORED|CODEOWNER]->(g:File)-[i:IMPORTS]-(f:File {key: $f}) WHERE o.key <> $k "
                    "RETURN o.key, o.name, g.key, g.path, startNode(i).key = g.key", {"f": fk, "k": r["key"]}):
                imp = edge_ref(node_ref("File", gk, gp), "IMPORTS", node_ref("File", fk, fpath)) if rel else \
                    edge_ref(node_ref("File", fk, fpath), "IMPORTS", node_ref("File", gk, gp))
                rows.append((ok, on, [edge_ref(node_ref("Person", ok, on), "AUTHORED", node_ref("File", gk, gp)), imp]))
            pk, pn, path = pick(rows, "closest teammate")
            items.append({"kind": "file", "item": fpath, "sole_owner": True, "new_owner": pn, "new_owner_key": pk,
                          "reason": f"{pn} maintains neighbouring code that imports or is imported by {fpath}"
                          if rows else f"{pn} shares the most work with {r['person']}",
                          "path": path})
            concerns.append(node_ref("File", fk, fpath))
        for c in self.store.rows(
                "MATCH (p:Person {key: $k})-[:RESPONSIBLE]->(c:Commitment) WHERE c.status = 'open' "
                "OPTIONAL MATCH (c)-[:PROMISED_TO]->(cl:Client) RETURN c.key, c.summary, c.due, cl.key, cl.name "
                "ORDER BY c.due", {"k": r["key"]}):
            ck, cs, due, clk, cln = c
            if clk in client_owner:
                pk, pn, path = client_owner[clk]
            else:
                pk, pn, path = pick(client_rows(clk, cln) if clk else [], "closest teammate")
            cn = node_ref("Commitment", ck, cs)
            items.append({"kind": "commitment", "item": cs, "due": due, "client": cln, "sole_owner": True,
                          "new_owner": pn, "new_owner_key": pk,
                          "reason": f"{pn} takes over the {cln} account" if clk else f"{pn} is the closest teammate",
                          "path": [edge_ref(leaver, "RESPONSIBLE", cn)] + path})
            concerns.append(cn)
        for t in r["open_tasks"]:
            items.append({"kind": "task", "item": t["task"], "due": t["due"], "sole_owner": True,
                          "new_owner": default and default["person"], "new_owner_key": default and default["key"],
                          "reason": "closest teammate by shared work", "path": []})
        if default:
            concerns.append(node_ref("Person", default["key"], default["person"]))
        for it in items:
            if it["new_owner_key"]:
                concerns.append(node_ref("Person", it["new_owner_key"], it["new_owner"]))
        for it in items:
            it["risk"] = {
                "client": ("Only account manager on record for this client" if it["sole_owner"]
                           else "Account is shared, but the relationship lead leaves"),
                "file": "Sole author or codeowner of this file",
                "commitment": f"Open promise to {it.get('client') or 'a client'}"
                              + (f" due {it['due']}" if it.get("due") else "") + f", owned only by {r['person']}",
                "task": f"Open task assigned only to {r['person']}" + (f", due {it['due']}" if it.get("due") else ""),
            }.get(it["kind"], "")
        bus = {"clients": sum(1 for i in items if i["kind"] == "client" and i["sole_owner"]),
               "files": sum(1 for i in items if i["kind"] == "file"),
               "commitments": sum(1 for i in items if i["kind"] == "commitment"),
               "tasks": sum(1 for i in items if i["kind"] == "task")}
        template = (f"{r['person']} leaving: {len(r['clients_without_owner'])} client(s) without another account owner, "
                    f"{len(r['sole_author_files'])} sole-authored file(s), {len(r['open_commitments'])} open "
                    f"commitment(s). Proposed handoff: " +
                    "; ".join(f"{i['item']} -> {i['new_owner']}" for i in items if i["kind"] != "task") + ".")
        a = Action(id=f"handoff_plan:{slugify(r['person'])}", kind="handoff_plan",
                   title=f"Handoff plan for {r['person']}",
                   summary=self._prose(template, {"impact": r, "plan": items}),
                   payload={"person": r["person"], "person_key": r["key"], "items": items, "bus_factor": bus,
                            "successors": succ, "impact": r},
                   concerns=concerns)
        return self._save(a)

    # ------------------------------------------------------------ contradictions
    def check_contradictions(self, since: str | None = None) -> list[Action]:
        """Create SUPERSEDES + a contradiction_alert for newer-vs-older decisions on the same subject.
        Returns only alerts created by this call (idempotent)."""
        rows = self.store.rows(
            "MATCH (d:Decision) OPTIONAL MATCH (d)-[:ABOUT]->(t) "
            "RETURN d.key, d.summary, d.date, coalesce(d.subject, ''), t.key, d.rationale")
        by_subject: dict[str, list[dict]] = {}
        for k, summ, date, subj, tk, why in rows:
            if not date:
                continue
            gk = tk or normalize(subj)
            if not gk:
                continue
            by_subject.setdefault(gk, []).append({"key": k, "summary": summ, "date": date, "subject": subj,
                                                  "why": why})
        existing = {(a, b) for a, b in self.store.rows(
            "MATCH (n:Decision)-[:SUPERSEDES]->(o:Decision) RETURN n.key, o.key")}
        created: list[Action] = []
        for ds in by_subject.values():
            ds.sort(key=lambda d: (d["date"], d["key"]))
            for i, new in enumerate(ds):
                if since and new["date"] < since:
                    continue
                for old in ds[:i]:
                    if old["date"] == new["date"]:
                        continue
                    linked = (new["key"], old["key"]) in existing
                    if not linked and not (CUE.search(new["summary"]) and len(_words(new["summary"]) & _words(old["summary"])) >= 2):
                        continue
                    if not linked:
                        self.store.upsert_edge(("Decision", new["key"]), "SUPERSEDES", ("Decision", old["key"]),
                                               prov=Provenance(source="playbook:check_contradictions", confidence=0.8))
                        existing.add((new["key"], old["key"]))
                    a = self._contradiction(new, old)
                    if a.new:
                        created.append(a)
        return created

    def _contradiction(self, new: dict, old: dict) -> Action:
        who = {k: self.store.rows("MATCH (p:Person)-[:DECIDED]->(d:Decision {key: $k}) RETURN p.key, p.name", {"k": k})
               for k in (new["key"], old["key"])}
        concerns = [node_ref("Decision", new["key"], new["summary"]), node_ref("Decision", old["key"], old["summary"])]
        concerns += [node_ref("Person", pk, pn) for rows in who.values() for pk, pn in rows]
        for tk, tl, tn in self.store.rows(
                "MATCH (d:Decision {key: $k})-[:ABOUT]->(t) RETURN t.key, labels(t)[0], coalesce(t.name, t.path, t.key)",
                {"k": new["key"]}):
            concerns.append(node_ref(tl, tk, tn))
        docs = self.store.rows("MATCH (d:Document)-[:MENTIONS]->(x:Decision) WHERE x.key IN $ks RETURN DISTINCT d.path",
                               {"ks": [new["key"], old["key"]]})
        template = (f"Decision changed on {new['subject'] or 'the same subject'}: \"{old['summary']}\" ({old['date']}) "
                    f"is now contradicted by \"{new['summary']}\" ({new['date']}). Anything built on the old decision "
                    f"needs review.")
        a = Action(id=f"contradiction_alert:{slugify(new['key'])[:60]}:{slugify(old['key'])[:60]}",
                   kind="contradiction_alert", title=f"Contradiction: {new['subject'] or new['summary']}",
                   summary=self._prose(template, {"new": new, "old": old}),
                   payload={"newer": new, "older": old, "deciders_newer": [n for _, n in who[new["key"]]],
                            "deciders_older": [n for _, n in who[old["key"]]], "documents": [d[0] for d in docs]},
                   concerns=concerns)
        return self._save(a, rewrite=False)

    # ------------------------------------------------------------ PR review
    def review_pr(self, files: list[str] | str) -> Action:
        if isinstance(files, str):
            files = [files]
        out = self.tools.pr_blast_radius(files)
        r = out["results"]
        concerns = []
        for f in r["files"]:
            concerns.append(node_ref("File", normalize(f), f))
        for d in r["dependents"]:
            concerns.append(node_ref("File", normalize(d["file"]), d["file"]))
        for s in r["suggested_reviewers"]:
            concerns.append(node_ref("Person", s["key"], s["person"]))
        for p in out["paths"]:
            if p["src"]["label"] == "Decision":
                concerns.append(p["src"])
        template = (f"PR touching {', '.join(r['files']) or ', '.join(files)} has {r['risk']} risk: "
                    f"{len(r['dependents'])} dependent file(s). Suggested reviewers: "
                    f"{', '.join(s['person'] for s in r['suggested_reviewers']) or 'none found'}. "
                    f"{len(r['decisions'])} related decision(s).")
        a = Action(id="pr_review:" + slugify("_".join(sorted(files)))[:80], kind="pr_review",
                   title=f"PR review: {', '.join(files)}"[:120],
                   summary=self._prose(template, r),
                   payload={"files": r["files"], "unmatched": r["unmatched"], "reviewers": r["suggested_reviewers"],
                            "codeowners": r["codeowners"], "dependents": r["dependents"], "decisions": r["decisions"],
                            "documents": r["documents"], "risk": r["risk"]},
                   concerns=concerns)
        return self._save(a)
