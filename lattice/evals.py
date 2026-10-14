"""Evaluate the graph and tools against the synthetic ground truth.

python -m lattice.evals [--org X --data path] [--provider fake|gemini]
"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from .agent import Agent
from .ingest import ingest_folder
from .llm import Provider, get_provider
from .ontology import normalize
from .store import Store, list_orgs, PREFIX
from .tools import Tools


def _pr(pred: list, truth: set) -> dict:
    p = list(pred)
    tp = len(set(p) & truth)
    return {"precision": round(tp / len(p), 3) if p else 0.0, "recall": round(tp / len(truth), 3) if truth else 1.0,
            "predicted": len(p), "truth": len(truth)}


def _owner_of(path: str, rules: list[dict], handles: dict) -> set[str]:
    owners: list[str] = []
    for r in rules:                       # CODEOWNERS: the last matching pattern wins
        pat = r["pattern"]
        if pat == "*" or ("/" + path == pat) or (pat.endswith("/") and ("/" + path).startswith(pat)):
            owners = r["owners"]
    return {handles[o] for o in owners if o in handles}


def evaluate(store: Store, truth: dict, provider: Provider | None = None) -> dict:
    rows = store.rows
    tools = Tools(store)
    m: dict = {"entities": {}, "edges": {}, "tools": {}}

    # ---- entities
    contacts = {normalize(c["contact"]) for c in truth["clients"]}
    people = rows("MATCH (p:Person) RETURN p.key, p.name")
    exp_people = {p["email"] for p in truth["people"]}
    pred_people = [k if k in exp_people else (k if normalize(n) in contacts else k) for k, n in people]
    t_people = exp_people | {k for k, n in people if normalize(n) in contacts}
    m["entities"]["people"] = _pr(pred_people, t_people)
    for name, label, items in [("clients", "Client", [c["name"] for c in truth["clients"]]),
                               ("projects", "Project", [p["name"] for p in truth["projects"]]),
                               ("decisions", "Decision", [d["summary"] for d in truth["decisions"]]),
                               ("commitments", "Commitment", [c["summary"] for c in truth["commitments"]])]:
        m["entities"][name] = _pr([r[0] for r in rows(f"MATCH (n:{label}) RETURN n.key")],
                                  {normalize(i) for i in items})

    # ---- edges
    def edges(rel: str) -> list[tuple]:
        return [tuple(r) for r in rows(f"MATCH (a)-[:{rel}]->(b) WHERE NOT a:Action RETURN a.key, b.key")]

    commit_key = {c["id"]: normalize(c["summary"]) for c in truth["commitments"]}
    t_edges = {
        "ACCOUNT_FOR": {(c["account_manager_email"], normalize(c["name"])) for c in truth["clients"]},
        "AUTHORED": {(e, normalize(f)) for f, a in truth["repo"]["file_authors"].items() for e in a},
        "MEMBER_OF": {(p["email"], normalize(p["team"])) for p in truth["people"]},
        "RESPONSIBLE": {(c["owner_email"], normalize(c["summary"])) for c in truth["commitments"]},
    }
    for rel, t in t_edges.items():
        m["edges"][rel] = _pr(edges(rel), t)

    # ---- tool accuracy
    fa = truth["repo"]["file_authors"]
    top1 = top3 = n = 0
    for f, authors in fa.items():
        if not f.endswith(".py") or f.endswith("__init__.py"):
            continue
        best = max(authors.values())
        expected = {e for e, c in authors.items() if c == best} | _owner_of(f, truth["repo"]["codeowners"],
                                                                              truth["repo"]["handles"])
        got = [r["key"] for r in tools.who_knows(f)["results"]]
        n += 1
        top1 += bool(got and got[0] in expected)
        top3 += bool(set(got[:3]) & expected)
    m["tools"]["who_knows_files"] = {"top1": round(top1 / n, 3), "top3": round(top3 / n, 3), "n": n}
    top1 = top3 = 0
    for c in truth["clients"]:
        got = [r["key"] for r in tools.who_knows(c["name"])["results"]]
        top1 += bool(got and got[0] == c["account_manager_email"])
        top3 += c["account_manager_email"] in got[:3]
    k = len(truth["clients"])
    m["tools"]["who_knows_clients"] = {"top1": round(top1 / k, 3), "top3": round(top3 / k, 3), "n": k}

    d = truth["departure_demo"]
    r = tools.departure_impact(d["person_email"])["results"]
    want = ([("client", c) for c in d["sole_account_manager_of"]] + [("file", f) for f in d["sole_author_files"]] +
            [("commitment", next(c["summary"] for c in truth["commitments"] if c["id"] == i))
             for i in d["open_commitments"]])
    have = ({("client", c) for c in r["clients_without_owner"]} | {("file", f) for f in r["sole_author_files"]} |
            {("commitment", c["commitment"]) for c in r["open_commitments"]})
    top = {s["key"] for s in r["successors"][:4]}
    m["tools"]["departure_coverage"] = {"coverage": round(len(set(want) & have) / len(want), 3), "n": len(want),
                                        "successor_hits": len(top & set(d["successor_hint"]))}

    agent = Agent(store, provider)
    agent.check_contradictions()
    by_id = {x["id"]: normalize(x["summary"]) for x in truth["decisions"]}
    want_pairs = {(by_id[c["newer"]], by_id[c["older"]]) for c in truth["contradictions"]}
    got_pairs = {(a.payload["newer"]["key"], a.payload["older"]["key"])
                 for a in agent.list_actions("contradiction_alert")}
    m["tools"]["contradictions"] = {"detected": len(want_pairs & got_pairs) / len(want_pairs),
                                    "false_alerts": len(got_pairs - want_pairs)}
    return m


def format_table(m: dict) -> str:
    out = [f"{'ENTITIES':<22}{'precision':>10}{'recall':>9}{'pred':>7}{'truth':>7}"]
    for k, v in m["entities"].items():
        out.append(f"  {k:<20}{v['precision']:>10.2f}{v['recall']:>9.2f}{v['predicted']:>7}{v['truth']:>7}")
    out.append(f"{'EDGES':<22}{'precision':>10}{'recall':>9}{'pred':>7}{'truth':>7}")
    for k, v in m["edges"].items():
        out.append(f"  {k:<20}{v['precision']:>10.2f}{v['recall']:>9.2f}{v['predicted']:>7}{v['truth']:>7}")
    t = m["tools"]
    out.append(f"{'TOOLS':<22}{'top-1':>10}{'top-3':>9}{'n':>7}")
    for k in ("who_knows_files", "who_knows_clients"):
        out.append(f"  {k:<20}{t[k]['top1']:>10.2f}{t[k]['top3']:>9.2f}{t[k]['n']:>7}")
    dc, ct = t["departure_coverage"], t["contradictions"]
    out.append(f"  {'departure_coverage':<20}{dc['coverage']:>10.2f}   ({dc['n']} items, {dc['successor_hits']}/3 successor hints in top 4)")
    out.append(f"  {'contradiction_found':<20}{ct['detected']:>10.2f}   ({ct['false_alerts']} false alerts)")
    return "\n".join(out)


def run(org: str | None = None, data: str | Path | None = None, provider: Provider | None = None,
        keep: bool = True, store: Store | None = None) -> dict:
    """Ingest the synth data if the org graph is empty, then score it. Returns the metrics dict."""
    from . import synth
    provider = provider or get_provider()
    data = Path(data or "data/northwind")
    if not (data / "ground_truth.json").exists():
        synth.generate(data)
    truth = json.loads((data / "ground_truth.json").read_text())
    store = store or Store(org or "evals")
    created = False
    if not store.rows("MATCH (n) RETURN count(n)")[0][0]:
        ingest_folder(store.org, data, provider, store)
        created = True
    try:
        return evaluate(store, truth, provider)
    finally:
        if created and not keep:
            store.delete()


def main(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(prog="python -m lattice.evals")
    ap.add_argument("--org", default="evals")
    ap.add_argument("--data", default="data/northwind")
    ap.add_argument("--provider", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    m = run(a.org, a.data, get_provider(a.provider))
    print(json.dumps(m, indent=2) if a.json else format_table(m))


if __name__ == "__main__":
    main()
