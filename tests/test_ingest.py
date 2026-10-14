import json
import uuid

import pytest

from lattice.extract import chunk_text, extract_doc
from lattice.ingest import ingest_folder
from lattice.llm.fake import FakeProvider
from lattice.loaders import RawDoc
from lattice.resolve import Resolver
from lattice.store import Store
from lattice import synth


def test_chunk_text_overlap():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
    cs = chunk_text(text, size=1000, overlap=100)
    assert len(cs) > 5 and all(len(c) <= 1100 for c in cs)
    assert cs[0].splitlines()[-1] in cs[1]          # overlap carries the tail line
    assert chunk_text("short") == ["short"] and chunk_text("  ") == []


def test_extract_retries_then_skips():
    class Flaky(FakeProvider):
        calls = 0

        def extract(self, doc):
            Flaky.calls += 1
            if "boom" in doc.text:
                raise RuntimeError("bad json")
            if Flaky.calls == 1:
                raise ValueError("first try fails")
            return super().extract(doc)

    ok = extract_doc(RawDoc(id="a", path="a", title="a", kind="eml", text="From: A B <a@x.io>\n\nhi"), Flaky())
    assert not ok.failures and ok.extraction.entities
    bad = extract_doc(RawDoc(id="b", path="b", title="b", kind="md", text="boom"), Flaky())
    assert len(bad.failures) == 1 and "bad json" in bad.failures[0]


def test_resolver_rules():
    r = Resolver()
    r.add_person("Priya Shah", "priya.shah@n.io")
    r.add_person("Raj Patel", "raj.patel@n.io")
    r.add_person("Sam Okafor", "sam.okafor@n.io")
    r.add_person("Sam Smith", "sam.smith@n.io")
    r.add_person("P. Shah", "pshah@n.io")
    r.add_person("Tom Berg", "tberg@n.io")
    r.add_person("Tomas Berg", "tomas.berg@n.io")
    for n in ["Priya", "rpatel", "raj.patel", "Raj", "Sam", "Okafor"]:
        r.add_person(n)
    res = r.resolve()
    assert res.person_key("P. Shah") == res.person_key("Priya") == "priya.shah@n.io"
    assert res.person_key(email="pshah@n.io") == "priya.shah@n.io"
    assert res.person_key("rpatel") == res.person_key("Raj") == "raj.patel@n.io"
    assert res.person_key("Tom Berg") == "tomas.berg@n.io"
    assert res.person_key("Sam") not in ("sam.okafor@n.io", "sam.smith@n.io")   # ambiguous: not guessed
    assert any(a["name"] == "Sam" for a in res.ambiguous)
    assert res.person_key("Okafor") == "sam.okafor@n.io"
    assert len(res.people) == 6  # five people plus the unmerged ambiguous "Sam"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    out = tmp_path_factory.mktemp("world")
    truth = synth.generate(out)
    org = f"t{uuid.uuid4().hex[:8]}"
    report = ingest_folder(org, out, FakeProvider())
    store = Store(org)
    yield truth, report, store
    store.delete()


def q(store, cypher, **p):
    return store.rows(cypher, p)


def test_report(world):
    _, rep, _ = world
    assert rep.failures == [] and rep.documents == 40 and rep.repos == ["repo"] and rep.chunks >= rep.documents


def test_people_once_with_aliases_merged(world):
    truth, _, s = world
    for p in truth["people"]:
        rows = q(s, "MATCH (n:Person) WHERE n.email = $e RETURN n.name, n.aliases", e=p["email"])
        assert len(rows) == 1, p["name"]
        assert rows[0][0] == p["name"]
    names = {r[0] for r in q(s, "MATCH (n:Person) RETURN n.name")}
    for bad in ["Raj", "P. Shah", "Tom Berg", "Wei Z.", "rpatel", "pshah", "tberg"]:
        assert bad not in names, bad
    internal = q(s, "MATCH (n:Person) WHERE n.email ENDS WITH '@northwind.studio' RETURN count(n)")[0][0]
    assert internal == len(truth["people"])


def test_raj_accounts_and_files(world):
    truth, _, s = world
    raj = truth["departure_demo"]["person_email"]
    clients = {r[0] for r in q(s, "MATCH (:Person {key:$k})-[:ACCOUNT_FOR]->(c:Client) RETURN c.name", k=raj)}
    assert clients == set(truth["departure_demo"]["sole_account_manager_of"])
    for path in truth["departure_demo"]["sole_author_files"]:
        rows = q(s, "MATCH (p:Person)-[:AUTHORED]->(f:File {key:$k}) RETURN p.key", k=path)
        assert [r[0] for r in rows] == [raj], path


def test_authorship_counts_sum_across_aliases(world):
    truth, _, s = world
    for path, authors in truth["repo"]["file_authors"].items():
        if not path.endswith(".py"):
            continue
        got = {r[0]: r[1] for r in q(s, "MATCH (p:Person)-[a:AUTHORED]->(f:File {key:$k}) RETURN p.key, a.commits", k=path)}
        assert got == authors, path


def test_imports_codeowners(world):
    truth, _, s = world
    n = q(s, "MATCH (:File)-[r:IMPORTS]->(:File) RETURN count(r)")[0][0]
    assert n == sum(len(v) for v in truth["repo"]["imports"].values())
    owners = {r[0] for r in q(s, "MATCH (p:Person)-[:CODEOWNER]->(:File {key:'northwind/loyalty/points.py'}) RETURN p.key")}
    assert owners == {"raj.patel@northwind.studio"}


def test_decisions_and_supersedes(world):
    truth, _, s = world
    for d in truth["decisions"]:
        rows = q(s, "MATCH (p:Person)-[:DECIDED]->(d:Decision {key:$k}) RETURN p.key, d.date", k=d["summary"].lower())
        assert rows and rows[0][0] == d["owner_email"] and rows[0][1] == d["date"], d["id"]
    sup = {r[0] for r in q(s, "MATCH (n:Decision)-[:SUPERSEDES]->(o:Decision) RETURN n.date + '>' + o.date")}
    assert sup == {"2026-09-22>2026-06-12"}
    about = q(s, "MATCH (:Decision)-[:ABOUT]->(p:Project {key:'acme storefront redesign'}) RETURN count(*)")[0][0]
    assert about == 2


def test_commitments_responsible(world):
    truth, _, s = world
    for c in truth["commitments"]:
        rows = q(s, "MATCH (p:Person)-[:RESPONSIBLE]->(c:Commitment {key:$k})-[:PROMISED_TO]->(cl:Client) "
                    "RETURN p.key, cl.name, c.status", k=c["summary"].lower())
        assert rows == [[c["owner_email"], c["client"], c["status"]]], c["id"]


def test_projects_chunks_provenance(world):
    truth, _, s = world
    for p in truth["projects"]:
        rows = q(s, "MATCH (p:Project {key:$k})-[:FOR_CLIENT]->(c:Client) RETURN c.name", k=p["name"].lower())
        assert rows == [[p["client"]]], p["name"]
    assert q(s, "MATCH (:Project {key:'acme loyalty app'})-[:DEPENDS_ON]->(d) RETURN d.name") == [["Acme Storefront Redesign"]]
    src, quote, conf = q(s, "MATCH (:Person)-[r:ACCOUNT_FOR]->(:Client) RETURN r.source, r.quote, r.confidence LIMIT 1")[0]
    assert src and quote and conf == 1.0
    assert q(s, "MATCH (c:Chunk)-[:FROM_DOC]->(:Document) WHERE c.embedding IS NOT NULL RETURN count(c)")[0][0] == 40


def test_reingest_idempotent(world, tmp_path):
    truth, rep, s = world
    before = q(s, "MATCH (n) RETURN count(n)")[0][0], q(s, "MATCH ()-[r]->() RETURN count(r)")[0][0]
    ingest_folder(s.org, tmp_path.parent.glob("world*").__next__(), FakeProvider(), store=s)
    after = q(s, "MATCH (n) RETURN count(n)")[0][0], q(s, "MATCH ()-[r]->() RETURN count(r)")[0][0]
    assert before == after
