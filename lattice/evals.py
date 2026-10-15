"""Evaluate the graph and tools against the synthetic ground truth.

python -m lattice.evals [--org X --data path] [--provider fake|gemini]
"""
from __future__ import annotations

import argparse
import json
import re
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


_WORDS = {"the", "a", "an", "to", "of", "for", "and", "in", "on", "with", "as", "by", "at", "is", "we", "will", "our"}


def _toks(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9.]+", s.lower()) if w not in _WORDS and len(w) > 1}


def _fuzzy_map(pred: list[str], truth: list[str], threshold: float = 0.6) -> dict[str, str]:
    """Greedy one-to-one match of predicted to true free-text names (decisions, commitments) by token overlap.
    Messy documents paraphrase, so exact-key matching would unfairly punish any extractor that rephrases."""
    pairs = []
    for p in pred:
        tp = _toks(p)
        for t in truth:
            tt = _toks(t)
            if tp and tt:
                sc = len(tp & tt) / min(len(tp), len(tt))
                if sc >= threshold:
                    pairs.append((sc, p, t))
    out: dict[str, str] = {}
    used: set[str] = set()
    for sc, p, t in sorted(pairs, reverse=True):
        if p not in out and t not in used:
            out[p] = t
            used.add(t)
    return out


def _owner_of(path: str, rules: list[dict], handles: dict) -> set[str]:
    owners: list[str] = []
    for r in rules:                       # CODEOWNERS: the last matching pattern wins
        pat = r["pattern"]
        if pat == "*" or ("/" + path == pat) or (pat.endswith("/") and ("/" + path).startswith(pat)):
            owners = r["owners"]
    return {handles[o] for o in owners if o in handles}


def evaluate(store: Store, truth: dict, provider: Provider | None = None, fuzzy: bool | None = None) -> dict:
    """fuzzy: match decisions and commitments by token overlap instead of exact key (default: on for messy data)."""
    fuzzy = bool(truth.get("messy")) if fuzzy is None else fuzzy
    rows = store.rows
    tools = Tools(store)
    m: dict = {"entities": {}, "edges": {}, "tools": {}}

    fmaps: dict[str, dict[str, str]] = {}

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
        pred_keys = [r[0] for r in rows(f"MATCH (n:{label}) RETURN n.key")]
        want = {normalize(i) for i in items}
        if fuzzy and name in ("decisions", "commitments"):
            fm = _fuzzy_map(pred_keys, sorted(want))
            fmaps[name] = fm
            pred_keys = [fm.get(k, k) for k in pred_keys]
        m["entities"][name] = _pr(pred_keys, want)

    # ---- edges
    def edges(rel: str) -> list[tuple]:
        cm = fmaps.get("commitments", {})
        return [(a, cm.get(b, b)) for a, b in
                (tuple(r) for r in rows(f"MATCH (a)-[:{rel}]->(b) WHERE NOT a:Action RETURN a.key, b.key"))]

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
            [("commitment", next(normalize(c["summary"]) if fuzzy else c["summary"] for c in truth["commitments"]
                                 if c["id"] == i)) for i in d["open_commitments"]])
    cmap = fmaps.get("commitments", {})
    have = ({("client", c) for c in r["clients_without_owner"]} | {("file", f) for f in r["sole_author_files"]} |
            {("commitment", cmap.get(normalize(c["commitment"]), c["commitment"])) for c in r["open_commitments"]})
    top = {s["key"] for s in r["successors"][:4]}
    m["tools"]["departure_coverage"] = {"coverage": round(len(set(want) & have) / len(want), 3), "n": len(want),
                                        "successor_hits": len(top & set(d["successor_hint"]))}

    agent = Agent(store, provider)
    agent.check_contradictions()
    by_id = {x["id"]: normalize(x["summary"]) for x in truth["decisions"]}
    want_pairs = {(by_id[c["newer"]], by_id[c["older"]]) for c in truth["contradictions"]}
    dm = fmaps.get("decisions", {})
    got_pairs = {(dm.get(a.payload["newer"]["key"], a.payload["newer"]["key"]),
                  dm.get(a.payload["older"]["key"], a.payload["older"]["key"]))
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
        keep: bool = True, store: Store | None = None, messy: bool = False, fresh: bool = False) -> dict:
    """Ingest the synth data if the org graph is empty, then score it. Returns the metrics dict.
    messy=True generates the paraphrased corpus (data/northwind_messy) instead of the clean one."""
    from . import synth
    provider = provider or get_provider()
    data = Path(data or ("data/northwind_messy" if messy else "data/northwind"))
    if not (data / "ground_truth.json").exists():
        synth.generate(data, messy=messy)
    truth = json.loads((data / "ground_truth.json").read_text())
    store = store or Store(org or ("evals_messy" if messy else "evals"))
    if fresh:
        store.delete()
        store = Store(store.org)
    created = False
    if not store.rows("MATCH (n) RETURN count(n)")[0][0]:
        ingest_folder(store.org, data, provider, store)
        created = True
    try:
        return evaluate(store, truth, provider)
    finally:
        if created and not keep:
            store.delete()


def _fmt(v, key):
    return f"{v[key]:.2f}"


def format_compare(clean: dict, messy: dict) -> str:
    """Side-by-side clean vs messy table."""
    out = [f"{'':<28}{'clean P':>9}{'R':>6}{'messy P':>10}{'R':>6}"]
    out.append("ENTITIES")
    for k, v in clean["entities"].items():
        w = messy["entities"][k]
        out.append(f"  {k:<26}{v['precision']:>9.2f}{v['recall']:>6.2f}{w['precision']:>10.2f}{w['recall']:>6.2f}")
    out.append("EDGES")
    for k, v in clean["edges"].items():
        w = messy["edges"][k]
        out.append(f"  {k:<26}{v['precision']:>9.2f}{v['recall']:>6.2f}{w['precision']:>10.2f}{w['recall']:>6.2f}")
    out.append(f"{'TOOLS':<28}{'clean':>9}{'':>6}{'messy':>10}")
    for k in ("who_knows_files", "who_knows_clients"):
        out.append(f"  {k + ' top-1':<26}{clean['tools'][k]['top1']:>9.2f}{'':>6}{messy['tools'][k]['top1']:>10.2f}")
        out.append(f"  {k + ' top-3':<26}{clean['tools'][k]['top3']:>9.2f}{'':>6}{messy['tools'][k]['top3']:>10.2f}")
    c, w = clean["tools"], messy["tools"]
    out.append(f"  {'departure_coverage':<26}{c['departure_coverage']['coverage']:>9.2f}{'':>6}{w['departure_coverage']['coverage']:>10.2f}")
    out.append(f"  {'contradiction_found':<26}{c['contradictions']['detected']:>9.2f}{'':>6}{w['contradictions']['detected']:>10.2f}"
               f"   (false alerts: {c['contradictions']['false_alerts']} clean, {w['contradictions']['false_alerts']} messy)")
    return "\n".join(out)


def main(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(prog="python -m lattice.evals")
    ap.add_argument("--org", default="evals")
    ap.add_argument("--data", default="data/northwind")
    ap.add_argument("--messy-data", default="data/northwind_messy")
    ap.add_argument("--mode", choices=["clean", "messy", "both"], default="both",
                    help="clean synth, paraphrased 'messy' synth, or both side by side (default)")
    ap.add_argument("--provider", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--reuse", action="store_true", help="reuse existing eval graphs instead of re-ingesting")
    a = ap.parse_args(argv)
    prov = get_provider(a.provider)
    fresh = not a.reuse
    res: dict = {}
    if a.mode in ("clean", "both"):
        res["clean"] = run(a.org, a.data, prov, fresh=fresh)
    if a.mode in ("messy", "both"):
        res["messy"] = run(f"{a.org}_messy", a.messy_data, prov, messy=True, fresh=fresh)
    if a.json:
        print(json.dumps(res, indent=2))
    elif a.mode == "both":
        print(f"provider: {prov.name}\n" + format_compare(res["clean"], res["messy"]))
    else:
        (k, m), = res.items()
        print(f"provider: {prov.name}, corpus: {k}\n" + format_table(m))


if __name__ == "__main__":
    main()
