"""Ingest pipeline: load -> extract -> resolve -> store (+ repo facts, chunks, embeddings)."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from pydantic import BaseModel, Field

from .extract import ExtractedDoc, extract_doc
from .llm import Provider, get_provider
from .loaders import load_folder
from .ontology import EDGE_TYPES, NODE_LABELS, Provenance, key_prop, node_key, normalize
from .repo import RepoFacts, analyze_repo
from .resolve import Resolver, Resolution
from .store import Store

LOW_CONFIDENCE = 0.6


class IngestReport(BaseModel):
    org: str
    documents: int = 0
    chunks: int = 0
    nodes: int = 0
    edges: int = 0
    repos: list[str] = Field(default_factory=list)
    people: int = 0
    merges: list[tuple[str, str]] = Field(default_factory=list)
    ambiguous: list[dict] = Field(default_factory=list)
    failures: list[str] = Field(default_factory=list)
    low_confidence: int = 0
    skipped_relations: list[str] = Field(default_factory=list)
    contradictions: int = 0


def _find_repos(root: Path) -> list[Path]:
    root = root.resolve()
    found = {p.parent for p in root.rglob(".git")}
    return sorted(found)


def _handle_to_name(handle: str) -> str:
    return handle.lstrip("@").replace("-", " ").replace("_", " ")


def _clean(props: dict) -> dict:
    return {k: v for k, v in props.items() if v not in (None, "", [])}


class _Writer:
    """Buffers merged node props so each node is written once, then writes edges."""

    def __init__(self, store: Store, res: Resolution):
        self.store, self.res = store, res
        self.nodes: dict[tuple[str, str], dict] = defaultdict(dict)
        self.edges: list[tuple[tuple[str, str], str, tuple[str, str], dict, Provenance | None]] = []

    def node(self, label: str, name: str, props: dict | None = None, email: str = "") -> tuple[str, str]:
        if label == "Person":
            key = self.res.person_key(name, email)
            info = self.res.people.get(key, {"name": name, "email": email, "aliases": []})
            self.nodes[(label, key)].update(_clean({"name": info["name"], "email": info["email"],
                                                    "aliases": info["aliases"]}))
        else:
            canon = self.res.entity_map.get((label, normalize(name)), name)
            key = node_key(label, {key_prop(label): canon})
            self.nodes[(label, key)].setdefault(key_prop(label), canon)
        self.nodes[(label, key)].update(_clean({k: v for k, v in (props or {}).items() if k != "email"}))
        return label, key

    def edge(self, a, rel, b, props=None, prov=None):
        self.edges.append((a, rel, b, props or {}, prov))

    def flush(self) -> tuple[int, int, list[str]]:
        """Write everything with UNWIND batches: one query per label / edge type instead of one per node or edge."""
        by_label: dict[str, list[tuple[str, dict]]] = defaultdict(list)
        for (label, key), props in self.nodes.items():
            by_label[label].append((key, props))
        for label, rows in by_label.items():
            self.store.upsert_nodes(label, rows)
        groups: dict[tuple[str, str, str], list[tuple[str, str, dict]]] = defaultdict(list)
        for a, rel, b, props, prov in self.edges:
            groups[(a[0], rel, b[0])].append((a[1], b[1], self.store.edge_props(props, prov)))
        skipped, written = [], 0
        for (sl, rel, dl), rows in groups.items():
            n = self.store.upsert_edges(sl, rel, dl, rows)
            if n < len(rows):   # some endpoint is missing: find which rows, one by one
                n = 0
                for ak, bk, p in rows:
                    if self.store.upsert_edge((sl, ak), rel, (dl, bk), p):
                        n += 1
                    else:
                        skipped.append(f"{ak} -{rel}-> {bk}")
            written += n
        return len(self.nodes), written, skipped


def ingest_folder(org: str, path: str | Path, provider: Provider | None = None,
                  store: Store | None = None) -> IngestReport:
    provider = provider or get_provider()
    store = store or Store(org)
    root = Path(path)
    report = IngestReport(org=store.org)

    # 1. load + extract
    extracted: list[ExtractedDoc] = [extract_doc(d, provider) for d in load_folder(root)]
    repos: list[tuple[Path, RepoFacts]] = [(p, analyze_repo(p)) for p in _find_repos(root)]
    report.documents, report.repos = len(extracted), [f.name for _, f in repos]
    report.failures = [f for e in extracted for f in e.failures]

    # 2. resolve identities across everything seen
    rz = Resolver()
    for e in extracted:
        for ent in e.extraction.entities:
            if ent.label == "Person":
                rz.add_person(ent.name, ent.props.get("email", ""), ent.aliases)
            else:
                rz.add_entity(ent.label, ent.name)
        for r in e.extraction.relations:
            for lbl, s in ((r.src_label, r.src), (r.dst_label, r.dst)):
                if lbl == "Person":
                    rz.add_person(email=s) if "@" in s else rz.add_person(s)
                else:
                    rz.add_entity(lbl, s)
    for _, facts in repos:
        for f in facts.files:
            for a in f.authors:
                rz.add_person(a.name, a.email)
            for o in f.owners:
                if "/" not in o:
                    rz.add_person(_handle_to_name(o))
    res = rz.resolve()
    report.merges, report.ambiguous, report.people = res.merges, res.ambiguous, len(res.people)

    # 3. build graph writes
    w = _Writer(store, res)
    decisions: list[tuple[tuple[str, str], str]] = []
    vectors = provider.embed([c for e in extracted for c in e.chunks])
    vi = 0
    for e in extracted:
        doc = e.doc
        dnode = w.node("Document", doc.id, {"title": doc.title, "kind": doc.kind})
        w.nodes[dnode]["path"] = doc.id
        mentioned: set[tuple[str, str]] = set()
        for ent in e.extraction.entities:
            n = w.node(ent.label, ent.name, ent.props, ent.props.get("email", "")) if ent.label in NODE_LABELS else None
            if n:
                mentioned.add(n)
                if ent.label == "Decision" and ent.props.get("subject"):
                    decisions.append((n, ent.props["subject"]))
        for r in e.extraction.relations:
            if r.confidence < LOW_CONFIDENCE:
                report.low_confidence += 1
            if r.rel in EDGE_TYPES and r.src_label in NODE_LABELS and r.dst_label in NODE_LABELS:
                a = w.node(r.src_label, r.src, email=r.src if "@" in r.src else "")
                b = w.node(r.dst_label, r.dst, email=r.dst if "@" in r.dst else "")
                mentioned |= {a, b}
                w.edge(a, r.rel, b, prov=Provenance(source=doc.id, quote=r.quote, confidence=r.confidence))
        for m in mentioned:
            w.edge(dnode, "MENTIONS", m, prov=Provenance(source=doc.id, confidence=1.0))
        for i, text in enumerate(e.chunks):
            ck = f"{doc.id}#{i}"
            w.nodes[("Chunk", ck)] = {"text": text, "doc": doc.id, "_vec": vectors[vi]}
            w.edge(("Chunk", ck), "FROM_DOC", dnode)
            vi += 1
        report.chunks += len(e.chunks)

    for repo_dir, facts in repos:
        _repo_into(w, res, facts, f"repo:{facts.name}")

    # decisions about something that exists in the graph
    for dn, subject in decisions:
        for label in ("Project", "Client", "File"):
            k = node_key(label, {key_prop(label): subject})
            if (label, k) in w.nodes:
                w.edge(dn, "ABOUT", (label, k))

    # 4. write
    store.ensure_indexes(getattr(provider, "dim", len(vectors[0]) if vectors else None))
    vecs = {k: p.pop("_vec") for k, p in w.nodes.items() if k[0] == "Chunk"}
    report.nodes, report.edges, report.skipped_relations = w.flush()
    store.set_embeddings({ck: v for (_, ck), v in vecs.items()})
    # post-ingest: flag decisions that contradict earlier ones
    from .playbooks import Playbooks
    report.contradictions = len(Playbooks(store, provider).check_contradictions())
    return report


def _repo_into(w: _Writer, res: Resolution, facts: RepoFacts, source: str):
    repo = w.node("Repo", facts.name)
    prov = Provenance(source=source, confidence=1.0)
    for f in facts.files:
        fn = w.node("File", f.path, {"module": f.module, "path": f.path, "trivial": f.trivial})
        w.edge(fn, "IN_REPO", repo, prov=prov)
        for imp in f.imports:
            w.edge(fn, "IMPORTS", w.node("File", imp, {"path": imp}), prov=prov)
        commits: dict[tuple[str, str], int] = defaultdict(int)
        for a in f.authors:
            commits[w.node("Person", a.name, email=a.email)] += a.commits
        for p, n in commits.items():
            w.edge(p, "AUTHORED", fn, {"commits": n}, prov)
        for o in f.owners:
            owner = w.node("Team", o.lstrip("@")) if "/" in o else w.node("Person", _handle_to_name(o))
            w.edge(owner, "CODEOWNER", fn, prov=prov)
