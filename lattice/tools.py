"""Cypher tool library. Every tool returns {"results", "paths", "cypher"}:
results = the answer, paths = [{"src","rel","dst"}] edges (nodes as {label,key,name}) for UI highlighting,
cypher = the queries that were run.

FalkorDB notes (verified against the running server):
- shortestPath() is only allowed in WITH/RETURN, not MATCH: `WITH shortestPath((a)-[*..6]-(b)) AS p`.
  Returning the Path object itself breaks the python client, so we return nodes()/relationships() lists.
- PageRank: `CALL algo.pageRank(label|null, relType|null) YIELD node, score` works; one label only, so we rank the
  whole graph and keep Person nodes.
- Full-text: `CALL db.idx.fulltext.queryNodes(label, 'a | b') YIELD node, score`.
"""
from __future__ import annotations

import re
from collections import defaultdict

from .ontology import EDGE_TYPES, normalize
from .store import Store

NAME = "coalesce({v}.name, {v}.title, {v}.summary, {v}.path, {v}.key)"
STRUCTURAL = "|".join(sorted(EDGE_TYPES - {"MENTIONS", "FROM_DOC", "CONCERNS"}))
ENTITY_LABELS = ("Person", "Team", "Client", "Project", "Decision", "Task", "Commitment", "File", "Repo")
WHO_WEIGHTS = {"AUTHORED": 1, "CODEOWNER": 3, "OWNS": 3, "ACCOUNT_FOR": 3, "WORKS_ON": 1, "MANAGES": 2,
               "DECIDED": 2, "ASSIGNED": 1, "RESPONSIBLE": 1}


def node_ref(label: str, key: str, name: str | None = None) -> dict:
    return {"label": label, "key": key, "name": name or key}


def edge_ref(a: dict, rel: str, b: dict) -> dict:
    return {"src": a, "rel": rel, "dst": b}


class Tools:
    def __init__(self, store: Store):
        self.store = store

    # ------------------------------------------------------------ plumbing
    def _run(self, log: list[str], cypher: str, **params) -> list[list]:
        log.append(cypher)
        return self.store.rows(cypher, params)

    @staticmethod
    def _out(results, paths, cypher) -> dict:
        seen, uniq = set(), []
        for p in paths:
            k = (p["src"]["key"], p["rel"], p["dst"]["key"])
            if k not in seen:
                seen.add(k)
                uniq.append(p)
        return {"results": results, "paths": uniq, "cypher": cypher}

    def find(self, text: str, labels: tuple[str, ...] = ENTITY_LABELS, limit: int = 5,
             log: list[str] | None = None) -> list[dict]:
        """Best-matching entities for free text: exact key/name/alias first, then prefix, then substring."""
        t, k = text.strip().lower(), normalize(text)
        if not t:
            return []
        q = (f"MATCH (n) WHERE any(l IN labels(n) WHERE l IN $labels) AND ("
             f"n.key = $k OR toLower({NAME.format(v='n')}) CONTAINS $t "
             f"OR any(a IN coalesce(n.aliases, []) WHERE toLower(a) = $t)) "
             f"WITH n, {NAME.format(v='n')} AS nm "
             f"RETURN labels(n)[0], n.key, nm, "
             f"CASE WHEN n.key = $k OR toLower(nm) = $t OR any(a IN coalesce(n.aliases, []) WHERE toLower(a) = $t) THEN 0 "
             f"WHEN toLower(nm) STARTS WITH $t THEN 1 ELSE 2 END AS rank ORDER BY rank, size(nm) LIMIT $lim")
        rows = self._run(log if log is not None else [], q, labels=list(labels), k=k, t=t, lim=limit)
        return [node_ref(r[0], r[1], r[2]) for r in rows]

    def _one(self, text: str, labels: tuple[str, ...], log: list[str]) -> dict | None:
        hits = self.find(text, labels, 1, log)
        return hits[0] if hits else None

    # ------------------------------------------------------------ who_knows
    def who_knows(self, topic: str, limit: int = 8) -> dict:
        log: list[str] = []
        t = topic.strip().lower()
        words = [w for w in re.findall(r"[a-z0-9_.]+", t) if len(w) > 2]
        rels = "|".join(WHO_WEIGHTS)
        q = (f"MATCH (t) WHERE any(l IN labels(t) WHERE l IN ['Project','Client','File','Team','Decision','Task','Commitment']) "
             f"AND any(term IN $terms WHERE toLower({NAME.format(v='t')}) CONTAINS term) "
             f"MATCH (p:Person)-[r:{rels}]->(t) "
             f"RETURN p.key, p.name, type(r), coalesce(r.commits, 1), labels(t)[0], t.key, {NAME.format(v='t')}, "
             f"r.source, r.quote, t.status")
        rows = self._run(log, q, terms=[t] if t else [])
        if not rows and len(words) > 1:
            rows = self._run(log, q, terms=words)
        people: dict[str, dict] = {}
        paths = []
        for pk, pn, rel, w, tl, tk, tn, src, quote, status in rows:
            e = people.setdefault(pk, {"person": pn, "key": pk, "score": 0, "evidence": []})
            e["score"] += WHO_WEIGHTS[rel] * (w if rel == "AUTHORED" else 1)
            ev = {"rel": rel, "target": tn, "label": tl}
            if rel == "AUTHORED":
                ev["commits"] = w
            if rel == "RESPONSIBLE":
                ev["open"] = status == "open"
            if src:
                ev.update(doc=src, quote=quote or "")
            e["evidence"].append(ev)
            paths.append(edge_ref(node_ref("Person", pk, pn), rel, node_ref(tl, tk, tn)))
        ranked = sorted(people.values(), key=lambda e: (-e["score"], e["person"]))[:limit]
        keep = {e["key"] for e in ranked}
        return self._out(ranked, [p for p in paths if p["src"]["key"] in keep], log)

    # ------------------------------------------------------------ why_decided
    def why_decided(self, subject: str) -> dict:
        log: list[str] = []
        t = subject.strip().lower()
        q = ("MATCH (d:Decision) WHERE toLower(d.summary) CONTAINS $t OR toLower(coalesce(d.subject,'')) CONTAINS $t "
             "OR toLower(coalesce(d.rationale,'')) CONTAINS $t "
             "OPTIONAL MATCH (p:Person)-[dr:DECIDED]->(d) "
             "OPTIONAL MATCH (d)-[:SUPERSEDES]->(old:Decision) "
             "OPTIONAL MATCH (nw:Decision)-[:SUPERSEDES]->(d) "
             "RETURN d.key, d.summary, d.date, d.rationale, d.subject, p.key, p.name, dr.source, dr.quote, "
             "old.key, old.summary, nw.key, nw.summary ORDER BY d.date")
        decisions: dict[str, dict] = {}
        paths = []
        for dk, summ, date, why, subj, pk, pn, src, quote, ok, osum, nk, nsum in self._run(log, q, t=t):
            d = decisions.setdefault(dk, {"decision": summ, "date": date, "subject": subj, "rationale": why,
                                          "deciders": [], "supersedes": [], "superseded_by": [], "sources": []})
            dn = node_ref("Decision", dk, summ)
            if pk and pn not in d["deciders"]:
                d["deciders"].append(pn)
                paths.append(edge_ref(node_ref("Person", pk, pn), "DECIDED", dn))
            if src and {"doc": src, "quote": quote} not in d["sources"]:
                d["sources"].append({"doc": src, "quote": quote})
            if ok and osum not in d["supersedes"]:
                d["supersedes"].append(osum)
                paths.append(edge_ref(dn, "SUPERSEDES", node_ref("Decision", ok, osum)))
            if nk and nsum not in d["superseded_by"]:
                d["superseded_by"].append(nsum)
        for d in decisions.values():
            d["status"] = "superseded" if d["superseded_by"] else "current"
        docs = self._run(log, "MATCH (doc:Document)-[:MENTIONS]->(d:Decision) WHERE d.key IN $keys "
                              "RETURN d.key, doc.path", keys=list(decisions))
        for dk, path in docs:
            decisions[dk].setdefault("documents", []).append(path)
        return self._out(list(decisions.values()), paths, log)

    # ------------------------------------------------------------ impact_of
    def impact_of(self, entity: str, depth: int = 4) -> dict:
        log: list[str] = []
        e = self._one(entity, ("File", "Project", "Client", "Person", "Team"), log)
        if not e:
            return self._out({"entity": None, "note": f"no entity matches {entity!r}"}, [], log)
        lbl, key = e["label"], e["key"]
        res: dict = {"entity": e, "dependents": [], "clients": [], "open_commitments": [], "people": []}
        paths: list[dict] = []
        client_keys: set[str] = set()
        if lbl in ("File", "Project"):
            rel, nl = ("IMPORTS", "File") if lbl == "File" else ("DEPENDS_ON", "Project")
            q = (f"MATCH p = (d:{nl})-[:{rel}*1..{int(depth)}]->(x:{lbl} {{key: $k}}) "
                 f"WITH d, min(length(p)) AS dist RETURN d.key, {NAME.format(v='d')}, dist ORDER BY dist, d.key")
            for dk, dn, dist in self._run(log, q, k=key):
                res["dependents"].append({"name": dn, "key": dk, "depth": dist})
            q = (f"MATCH p = (d:{nl})-[:{rel}*1..{int(depth)}]->(x:{lbl} {{key: $k}}) UNWIND relationships(p) AS r "
                 f"RETURN DISTINCT startNode(r).key, {NAME.format(v='startNode(r)')}, endNode(r).key, "
                 f"{NAME.format(v='endNode(r)')}")
            for a, an, b, bn in self._run(log, q, k=key):
                paths.append(edge_ref(node_ref(nl, a, an), rel, node_ref(nl, b, bn)))
        if lbl == "File":
            q = ("MATCH (p:Person)-[r:AUTHORED|CODEOWNER]->(f:File {key: $k}) "
                 "RETURN p.key, p.name, type(r), coalesce(r.commits, 0) AS c, r.source ORDER BY c DESC")
            for pk, pn, rel, c, src in self._run(log, q, k=key):
                res["people"].append({"person": pn, "rel": rel, "commits": c, **({"source": src} if src else {})})
                paths.append(edge_ref(node_ref("Person", pk, pn), rel, e))
        if lbl == "Project":
            q = ("MATCH (x:Project {key: $k}) OPTIONAL MATCH (d:Project)-[:DEPENDS_ON*0..4]->(x) "
                 "MATCH (d)-[:FOR_CLIENT]->(c:Client) RETURN DISTINCT d.key, d.name, c.key, c.name")
            for dk, dn, ck, cn in self._run(log, q, k=key):
                client_keys.add(ck)
                res["clients"].append(cn)
                paths.append(edge_ref(node_ref("Project", dk, dn), "FOR_CLIENT", node_ref("Client", ck, cn)))
        if lbl == "Client":
            client_keys.add(key)
            res["clients"].append(e["name"])
            for pk, pn in self._run(log, "MATCH (p:Project)-[:FOR_CLIENT]->(c:Client {key: $k}) RETURN p.key, p.name", k=key):
                res["dependents"].append({"name": pn, "key": pk, "depth": 1})
                paths.append(edge_ref(node_ref("Project", pk, pn), "FOR_CLIENT", e))
        if client_keys:
            q = ("MATCH (c:Commitment)-[:PROMISED_TO]->(cl:Client) WHERE cl.key IN $ks AND c.status = 'open' "
                 "OPTIONAL MATCH (p:Person)-[rr:RESPONSIBLE]->(c) RETURN c.key, c.summary, c.due, cl.key, cl.name, p.key, p.name, "
                 "rr.source, rr.quote ORDER BY c.due")
            for ck, cs, due, clk, cln, pk, pn, src, quote in self._run(log, q, ks=list(client_keys)):
                res["open_commitments"].append({"commitment": cs, "due": due, "client": cln, "owner": pn,
                                                **({"doc": src, "quote": quote or ""} if src else {})})
                paths.append(edge_ref(node_ref("Commitment", ck, cs), "PROMISED_TO", node_ref("Client", clk, cln)))
        if lbl in ("Person", "Team"):
            q = (f"MATCH (x {{key: $k}})-[r]-(o) WHERE NOT type(r) IN ['MENTIONS','FROM_DOC','CONCERNS'] "
                 f"RETURN type(r), labels(o)[0], o.key, {NAME.format(v='o')} LIMIT 50")
            for rel, ol, ok, on in self._run(log, q, k=key):
                res["dependents"].append({"name": on, "key": ok, "depth": 1, "via": rel})
                paths.append(edge_ref(e, rel, node_ref(ol, ok, on)))
        return self._out(res, paths, log)

    # ------------------------------------------------------------ departure_impact
    def departure_impact(self, person: str) -> dict:
        log: list[str] = []
        p = self._one(person, ("Person",), log)
        if not p:
            return self._out({"person": None, "note": f"no person matches {person!r}"}, [], log)
        k, me = p["key"], p
        paths: list[dict] = []
        res: dict = {"person": p["name"], "key": k}

        def edges(rows, rel, label, outgoing=True):
            for xk, xn in rows:
                t = node_ref(label, xk, xn)
                paths.append(edge_ref(me, rel, t) if outgoing else edge_ref(t, rel, me))

        rows = self._run(log, "MATCH (p:Person {key: $k})-[:OWNS]->(x) RETURN x.key, " + NAME.format(v="x"), k=k)
        res["owns"] = [r[1] for r in rows]
        edges(rows, "OWNS", "Project")
        rows = self._run(log, "MATCH (p:Person {key: $k})-[:MANAGES]->(x:Person) RETURN x.key, x.name", k=k)
        res["manages"] = [r[1] for r in rows]
        edges(rows, "MANAGES", "Person")
        rows = self._run(log, "MATCH (p:Person {key: $k})-[:WORKS_ON]->(x:Project) RETURN x.key, x.name", k=k)
        res["projects"] = [r[1] for r in rows]
        edges(rows, "WORKS_ON", "Project")
        # clients where the leaver is the only account owner
        q = ("MATCH (p:Person {key: $k})-[:ACCOUNT_FOR]->(c:Client) OPTIONAL MATCH (o:Person)-[:ACCOUNT_FOR]->(c) "
             "WHERE o <> p WITH c, count(o) AS others RETURN c.key, c.name, others")
        rows = self._run(log, q, k=k)
        res["clients"] = [r[1] for r in rows]
        res["clients_without_owner"] = [r[1] for r in rows if r[2] == 0]
        edges([r[:2] for r in rows], "ACCOUNT_FOR", "Client")
        # bus factor: files only this person authored
        q = ("MATCH (p:Person {key: $k})-[a:AUTHORED]->(f:File) WHERE NOT coalesce(f.trivial, false) "
             "OPTIONAL MATCH (o:Person)-[:AUTHORED]->(f) WHERE o <> p "
             "WITH f, a.commits AS commits, count(o) AS others RETURN f.key, f.path, commits, others ORDER BY commits DESC")
        rows = self._run(log, q, k=k)
        res["files_authored"] = len(rows)
        res["sole_author_files"] = [r[1] for r in rows if r[3] == 0]
        edges([r[:2] for r in rows if r[3] == 0], "AUTHORED", "File")
        q = ("MATCH (p:Person {key: $k})-[:CODEOWNER]->(f:File) WHERE NOT coalesce(f.trivial, false) "
             "OPTIONAL MATCH (o:Person)-[:CODEOWNER]->(f) WHERE o <> p "
             "WITH f, count(o) AS others WHERE others = 0 RETURN f.key, f.path")
        rows = self._run(log, q, k=k)
        res["sole_codeowner_files"] = [r[1] for r in rows]
        edges(rows, "CODEOWNER", "File")
        q = ("MATCH (p:Person {key: $k})-[rr:RESPONSIBLE]->(c:Commitment) WHERE c.status = 'open' "
             "OPTIONAL MATCH (o:Person)-[:RESPONSIBLE]->(c) WHERE o <> p "
             "OPTIONAL MATCH (c)-[:PROMISED_TO]->(cl:Client) "
             "WITH c, cl, rr, count(o) AS others RETURN c.key, c.summary, c.due, cl.name, others, rr.source, rr.quote "
             "ORDER BY c.due")
        rows = self._run(log, q, k=k)
        res["open_commitments"] = [{"commitment": r[1], "due": r[2], "client": r[3], "unowned_after_exit": r[4] == 0,
                                    **({"doc": r[5], "quote": r[6] or ""} if r[5] else {})} for r in rows]
        edges([r[:2] for r in rows], "RESPONSIBLE", "Commitment")
        rows = self._run(log, "MATCH (p:Person {key: $k})-[:ASSIGNED]->(t:Task) WHERE t.status = 'open' "
                              "RETURN t.key, t.title, t.due ORDER BY t.due", k=k)
        res["open_tasks"] = [{"task": r[1], "due": r[2]} for r in rows]
        edges([r[:2] for r in rows], "ASSIGNED", "Task")
        res["successors"] = self._successors(k, me, log, paths)
        return self._out(res, paths, log)

    def _successors(self, k: str, me: dict, log: list[str], paths: list[dict]) -> list[dict]:
        """People ranked by how many graph nodes they share with the leaver."""
        shared: dict[str, dict] = defaultdict(lambda: {"shared": [], "name": ""})
        q = ("MATCH (p:Person {key: $k})-[:MEMBER_OF|WORKS_ON|OWNS|ACCOUNT_FOR|AUTHORED]->(x)"
             "<-[:MEMBER_OF|WORKS_ON|OWNS|ACCOUNT_FOR|AUTHORED]-(o:Person) WHERE o <> p "
             "RETURN DISTINCT o.key, o.name, labels(x)[0], x.key, " + NAME.format(v="x"))
        for ok, on, xl, xk, xn in self._run(log, q, k=k):
            shared[ok]["name"] = on
            shared[ok]["shared"].append({"kind": xl, "name": xn})
            paths.append(edge_ref(node_ref("Person", ok, on), "SHARES", node_ref(xl, xk, xn)))
        q = ("MATCH (p:Person {key: $k})-[:MANAGES]-(o:Person) RETURN o.key, o.name UNION "
             "MATCH (p:Person {key: $k})<-[:MANAGES]-(m:Person)-[:MANAGES]->(o:Person) WHERE o <> p RETURN o.key, o.name UNION "
             "MATCH (p:Person {key: $k}) MATCH (o:Person) WHERE o <> p AND p.role IS NOT NULL AND o.role = p.role "
             "RETURN o.key, o.name")
        for ok, on in self._run(log, q, k=k):
            shared[ok]["name"] = on
            shared[ok]["shared"].append({"kind": "Reporting line or role", "name": "manager, report or same role"})
        ranked = sorted(shared.items(), key=lambda kv: (-len(kv[1]["shared"]), kv[1]["name"]))
        return [{"person": v["name"], "key": ok, "score": len(v["shared"]), "shared": v["shared"]}
                for ok, v in ranked if v["name"] and ok != k][:8]

    # ------------------------------------------------------------ open_commitments
    def open_commitments(self, client: str | None = None) -> dict:
        log: list[str] = []
        q = ("MATCH (c:Commitment) WHERE c.status = 'open' OPTIONAL MATCH (c)-[:PROMISED_TO]->(cl:Client) "
             "OPTIONAL MATCH (p:Person)-[rr:RESPONSIBLE]->(c) "
             "WITH c, cl, p, rr WHERE $cl = '' OR toLower(coalesce(cl.name, '')) CONTAINS $cl "
             "RETURN c.key, c.summary, c.due, cl.key, cl.name, p.key, p.name, rr.source, rr.quote ORDER BY c.due")
        rows = self._run(log, q, cl=(client or "").strip().lower())
        res, paths = [], []
        for ck, cs, due, clk, cln, pk, pn, src, quote in rows:
            res.append({"commitment": cs, "due": due, "client": cln, "owner": pn,
                        **({"doc": src, "quote": quote or ""} if src else {})})
            c = node_ref("Commitment", ck, cs)
            if clk:
                paths.append(edge_ref(c, "PROMISED_TO", node_ref("Client", clk, cln)))
            if pk:
                paths.append(edge_ref(node_ref("Person", pk, pn), "RESPONSIBLE", c))
        return self._out(res, paths, log)

    # ------------------------------------------------------------ trace_path
    def trace_path(self, a: str, b: str) -> dict:
        log: list[str] = []
        ea, eb = self._one(a, ENTITY_LABELS, log), self._one(b, ENTITY_LABELS, log)
        if not ea or not eb:
            return self._out({"found": False, "note": f"could not resolve {a if not ea else b!r}"}, [], log)
        for types in (STRUCTURAL, ""):   # prefer real relationships over "mentioned in the same document"
            rel = f":{types}" if types else ""
            q = (f"MATCH (a {{key: $a}}), (b {{key: $b}}) WHERE labels(a)[0] = $al AND labels(b)[0] = $bl "
                 f"WITH shortestPath((a)-[{rel}*..6]-(b)) AS p WHERE p IS NOT NULL "
                 f"RETURN length(p), [r IN relationships(p) | [labels(startNode(r))[0], startNode(r).key, "
                 f"{NAME.format(v='startNode(r)')}, type(r), labels(endNode(r))[0], endNode(r).key, "
                 f"{NAME.format(v='endNode(r)')}, r.source, r.quote]]")
            rows = self._run(log, q, a=ea["key"], b=eb["key"], al=ea["label"], bl=eb["label"])
            if rows:
                hops = rows[0][1]
                paths = [edge_ref(node_ref(h[0], h[1], h[2]), h[3], node_ref(h[4], h[5], h[6])) for h in hops]
                return self._out({"found": True, "length": rows[0][0], "from": ea, "to": eb,
                                  "hops": [f"{h[2]} -{h[3]}-> {h[6]}" for h in hops],
                                  "steps": [{"src": h[2], "rel": h[3], "dst": h[6],
                                             **({"doc": h[7], "quote": h[8] or ""} if h[7] else {})} for h in hops]},
                                 paths, log)
        return self._out({"found": False, "from": ea, "to": eb}, [], log)

    # ------------------------------------------------------------ key_people
    def key_people(self, limit: int = 10) -> dict:
        log: list[str] = []
        q = ("CALL algo.pageRank(null, null) YIELD node, score WITH node, score WHERE node:Person "
             "AND coalesce(node.role, '') <> 'Client contact' RETURN node.key, node.name, node.role, score "
             "ORDER BY score DESC LIMIT $lim")
        rows = self._run(log, q, lim=limit)
        res = [{"person": r[1], "key": r[0], "role": r[2], "score": round(r[3], 5)} for r in rows]
        return self._out(res, [], log)

    # ------------------------------------------------------------ search
    def search(self, text: str, limit: int = 8) -> dict:
        log: list[str] = []
        words = re.findall(r"[A-Za-z0-9_]+", text)
        ft = " | ".join(words)
        ents: dict[str, dict] = {}
        for h in self.find(text, ENTITY_LABELS, limit, log):
            ents[h["key"]] = {**h, "match": "name"}
        if ft:
            for lbl in ("Person", "Client", "Project"):
                q = (f"CALL db.idx.fulltext.queryNodes('{lbl}', $q) YIELD node, score "
                     f"RETURN labels(node)[0], node.key, {NAME.format(v='node')}, score LIMIT $lim")
                for l, k, n, s in self._run(log, q, q=ft, lim=limit):
                    ents.setdefault(k, {**node_ref(l, k, n), "match": "fulltext"})
        chunks = []
        if ft:
            q = ("CALL db.idx.fulltext.queryNodes('Chunk', $q) YIELD node, score "
                 "OPTIONAL MATCH (node)-[:FROM_DOC]->(d:Document) RETURN node.key, d.path, d.title, node.text, score "
                 "ORDER BY score DESC LIMIT $lim")
            for ck, path, title, body, score in self._run(log, q, q=ft, lim=limit):
                i = max(body.lower().find(words[0].lower()), 0)
                chunks.append({"chunk": ck, "document": path, "title": title, "score": round(score, 3),
                               "snippet": body[max(i - 80, 0): i + 200].replace("\n", " ")})
        paths = [edge_ref(node_ref("Chunk", c["chunk"]), "FROM_DOC", node_ref("Document", c["document"] or "", c["title"]))
                 for c in chunks if c["document"]]
        return self._out({"entities": list(ents.values())[:limit], "chunks": chunks}, paths, log)

    # ------------------------------------------------------------ pr_blast_radius
    def pr_blast_radius(self, files: list[str] | str, depth: int = 4) -> dict:
        log: list[str] = []
        if isinstance(files, str):
            files = [files]
        targets = []
        for f in files:
            hit = self._one(f, ("File",), log)
            if hit and hit not in targets:
                targets.append(hit)
        keys = [t["key"] for t in targets]
        paths: list[dict] = []
        res: dict = {"files": [t["name"] for t in targets],
                     "unmatched": [f for f in files if not any(normalize(f) in t["key"] for t in targets)],
                     "dependents": [], "codeowners": [], "suggested_reviewers": [], "decisions": [], "documents": []}
        q = (f"MATCH p = (d:File)-[:IMPORTS*1..{int(depth)}]->(x:File) WHERE x.key IN $ks AND NOT d.key IN $ks "
             "WITH d, min(length(p)) AS dist RETURN d.key, d.path, dist ORDER BY dist, d.key")
        deps = self._run(log, q, ks=keys)
        res["dependents"] = [{"file": r[1], "depth": r[2]} for r in deps]
        q = (f"MATCH p = (d:File)-[:IMPORTS*1..{int(depth)}]->(x:File) WHERE x.key IN $ks UNWIND relationships(p) AS r "
             "RETURN DISTINCT startNode(r).key, startNode(r).path, endNode(r).key, endNode(r).path")
        for a, an, b, bn in self._run(log, q, ks=keys):
            paths.append(edge_ref(node_ref("File", a, an), "IMPORTS", node_ref("File", b, bn)))
        dep_keys = [r[0] for r in deps]
        q = ("MATCH (o)-[:CODEOWNER]->(f:File) WHERE f.key IN $ks RETURN labels(o)[0], o.key, "
             + NAME.format(v="o") + ", f.key, f.path")
        score: dict[str, dict] = {}
        for ol, ok, on, fk, fp in self._run(log, q, ks=keys):
            if on not in res["codeowners"]:
                res["codeowners"].append(on)
            s = score.setdefault(ok, {"person": on, "key": ok, "score": 0.0, "why": []})
            s["score"] += 3
            s["why"].append(f"codeowner of {fp}")
            paths.append(edge_ref(node_ref(ol, ok, on), "CODEOWNER", node_ref("File", fk, fp)))
        q = ("MATCH (p:Person)-[a:AUTHORED]->(f:File) WHERE f.key IN $ks OR f.key IN $dk "
             "RETURN p.key, p.name, f.key, f.path, a.commits, f.key IN $ks")
        for pk, pn, fk, fp, c, direct in self._run(log, q, ks=keys, dk=dep_keys):
            s = score.setdefault(pk, {"person": pn, "key": pk, "score": 0.0, "why": []})
            s["score"] += c if direct else c * 0.25
            s["why"].append(f"{c} commits on {fp}" + ("" if direct else " (dependent)"))
            if direct:
                paths.append(edge_ref(node_ref("Person", pk, pn), "AUTHORED", node_ref("File", fk, fp)))
        res["suggested_reviewers"] = sorted((s for s in score.values() if "@" in s["key"]),
                                            key=lambda s: (-s["score"], s["person"]))[:5]
        q = ("MATCH (d:Decision)-[:ABOUT]->(f:File) WHERE f.key IN $ks "
             "RETURN d.key, d.summary, d.date, f.key, f.path")
        for dk, ds, dd, fk, fp in self._run(log, q, ks=keys):
            res["decisions"].append({"decision": ds, "date": dd, "file": fp})
            paths.append(edge_ref(node_ref("Decision", dk, ds), "ABOUT", node_ref("File", fk, fp)))
        q = ("MATCH (doc:Document)-[:MENTIONS]->(f:File) WHERE f.key IN $ks RETURN doc.path, doc.title, f.key, f.path")
        for dp, dt, fk, fp in self._run(log, q, ks=keys):
            res["documents"].append({"document": dp, "title": dt, "file": fp})
            paths.append(edge_ref(node_ref("Document", dp, dt), "MENTIONS", node_ref("File", fk, fp)))
        n = len(res["dependents"])
        res["risk"] = "high" if n >= 5 else "medium" if n >= 2 else "low"
        return self._out(res, paths, log)
