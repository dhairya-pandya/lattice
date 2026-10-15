"""`lattice` command line: synth, ingest, ask, depart, evals, serve."""
from __future__ import annotations

import argparse
import json

from .llm import get_provider


def main(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(prog="lattice", description="Company brain on FalkorDB")
    ap.add_argument("--provider", default=None, help="fake or gemini (default: env LATTICE_LLM, else fake)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("synth", help="generate the synthetic Northwind agency")
    s.add_argument("out")
    s.add_argument("--messy", action="store_true", help="paraphrased prose documents instead of labelled formats")
    s = sub.add_parser("ingest", help="ingest a folder (docs and git repos) into an org graph")
    s.add_argument("org")
    s.add_argument("path")
    s = sub.add_parser("ask", help="ask a question")
    s.add_argument("org")
    s.add_argument("question")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("depart", help="plan the handoff if a person leaves")
    s.add_argument("org")
    s.add_argument("name")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("evals", help="score the graph and tools against the synthetic ground truth")
    s.add_argument("--org", default="evals")
    s.add_argument("--data", default="data/northwind")
    s.add_argument("--messy-data", default="data/northwind_messy")
    s.add_argument("--mode", choices=["clean", "messy", "both"], default="both")
    s.add_argument("--reuse", action="store_true")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("serve", help="run the web UI")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    a = ap.parse_args(argv)

    if a.cmd == "synth":
        from . import synth
        t = synth.generate(a.out, messy=a.messy)
        print(f"Wrote {len(t['documents'])} docs, {len(t['repo']['files'])} source files to {a.out}")
    elif a.cmd == "ingest":
        from .ingest import ingest_folder
        r = ingest_folder(a.org, a.path, get_provider(a.provider))
        print(f"org={r.org} documents={r.documents} chunks={r.chunks} nodes={r.nodes} edges={r.edges} "
              f"people={r.people} repos={r.repos} contradictions={r.contradictions}")
        for label, items in (("failures", r.failures), ("skipped relations", r.skipped_relations)):
            if items:
                print(f"{label}: {len(items)}")
    elif a.cmd == "ask":
        from .agent import Agent
        from .store import Store
        ans = Agent(Store(a.org), get_provider(a.provider)).ask(a.question)
        if a.json:
            print(ans.model_dump_json(indent=2))
        else:
            print(ans.text)
            for p in ans.paths[:12]:
                print(f"  path: {p['src']['name']} -{p['rel']}-> {p['dst']['name']}")
            for c in ans.citations[:8]:
                print(f"  source: {c['doc']}" + (f' - "{c["quote"][:100]}"' if c["quote"] else ""))
    elif a.cmd == "depart":
        from .agent import Agent
        from .store import Store
        act = Agent(Store(a.org), get_provider(a.provider)).departure(a.name)
        if act is None:
            raise SystemExit(f"no person matches {a.name!r}")
        if a.json:
            print(act.model_dump_json(indent=2))
        else:
            print(act.title + "\n" + act.summary)
            for i in act.payload["items"]:
                print(f"  [{i['kind']}] {i['item']} -> {i['new_owner']}  ({i['reason']})")
    elif a.cmd == "serve":
        from .web.app import main as serve
        serve(a.host, a.port, a.provider)
    elif a.cmd == "evals":
        from . import evals
        argv = ["--org", a.org, "--data", a.data, "--messy-data", a.messy_data, "--mode", a.mode]
        argv += (["--reuse"] if a.reuse else []) + (["--json"] if a.json else [])
        evals.main(argv + (["--provider", a.provider] if a.provider else []))

if __name__ == "__main__":
    main()
