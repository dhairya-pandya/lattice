import pytest

from lattice.tools import Tools

RAJ = "raj.patel@northwind.studio"


@pytest.fixture(scope="module")
def tools(world):
    return Tools(world[2])


def shape(out):
    assert set(out) == {"results", "paths", "cypher"} and out["cypher"]
    for p in out["paths"]:
        assert {"src", "rel", "dst"} == set(p) and {"label", "key", "name"} == set(p["src"])


def test_who_knows(tools):
    out = tools.who_knows("pricing")
    shape(out)
    assert out["results"][0]["key"] == RAJ and out["paths"]
    assert tools.who_knows("tracker")["results"][0]["key"] == "wei.zhang@northwind.studio"
    assert tools.who_knows("zzzznothing")["results"] == []


def test_why_decided(tools):
    out = tools.why_decided("Hydrogen")
    shape(out)
    by_date = {d["date"]: d for d in out["results"]}
    assert by_date["2026-06-12"]["status"] == "superseded" and by_date["2026-09-22"]["status"] == "current"
    new = by_date["2026-09-22"]
    assert new["supersedes"] == [by_date["2026-06-12"]["decision"]]
    assert new["deciders"] == ["Tomas Berg"] and "fork" in new["rationale"]
    assert new["sources"] and new["sources"][0]["quote"]
    assert {d["date"] for d in tools.why_decided("Acme Storefront Redesign")["results"]} >= {"2026-06-12", "2026-09-22"}


def test_impact_of_file_project_client(tools):
    out = tools.impact_of("northwind/storefront/pricing.py")
    shape(out)
    deps = {d["name"]: d["depth"] for d in out["results"]["dependents"]}
    assert deps["northwind/storefront/cart.py"] == 1 and deps["northwind/loyalty/api.py"] == 2
    assert out["results"]["people"][0]["person"] == "Raj Patel"
    pr = tools.impact_of("Acme Storefront Redesign")["results"]
    assert "Acme Loyalty App" in {d["name"] for d in pr["dependents"]}
    assert "Acme Retail" in pr["clients"] and pr["open_commitments"]
    assert tools.impact_of("Acme Retail")["results"]["open_commitments"]
    assert tools.impact_of("no such thing xyz")["results"]["entity"] is None


def test_departure_impact_raj(tools, world):
    truth = world[0]["departure_demo"]
    out = tools.departure_impact("Raj")
    shape(out)
    r = out["results"]
    assert r["key"] == RAJ
    assert set(r["clients_without_owner"]) == set(truth["sole_account_manager_of"])
    assert set(truth["sole_author_files"]) <= set(r["sole_author_files"])
    assert "northwind/loyalty/points.py" in r["sole_codeowner_files"]
    open_c = {c["commitment"] for c in r["open_commitments"]}
    expected = {c["summary"] for c in world[0]["commitments"] if c["id"] in truth["open_commitments"]}
    assert open_c == expected and all(c["unowned_after_exit"] for c in r["open_commitments"])
    top = [s["key"] for s in r["successors"]][:4]
    assert len(set(top) & set(truth["successor_hint"])) >= 2
    assert RAJ not in {s["key"] for s in r["successors"]}


def test_open_commitments(tools, world):
    out = tools.open_commitments()
    shape(out)
    truth_open = {c["summary"] for c in world[0]["commitments"] if c["status"] == "open"}
    assert {c["commitment"] for c in out["results"]} == truth_open
    acme = tools.open_commitments("acme")["results"]
    assert acme and all(c["client"] == "Acme Retail" for c in acme)
    assert [c["due"] for c in acme] == sorted(c["due"] for c in acme)


def test_trace_path(tools):
    out = tools.trace_path("Raj Patel", "Globex Logistics")
    shape(out)
    r = out["results"]
    assert r["found"] and r["length"] <= 3 and len(out["paths"]) == r["length"]
    assert not any("MENTIONS" in h for h in r["hops"])      # real relationships preferred
    assert tools.trace_path("Raj", "nonexistent entity zzz")["results"]["found"] is False


def test_key_people(tools):
    out = tools.key_people(5)
    shape(out)
    names = [p["person"] for p in out["results"]]
    assert "Raj Patel" in names[:3] and len(names) == 5
    assert "pageRank" in out["cypher"][0]


def test_search(tools):
    out = tools.search("Hydrogen")
    shape(out)
    assert out["results"]["chunks"] and "ydrogen" in out["results"]["chunks"][0]["snippet"]
    ents = tools.search("Raj")["results"]["entities"]
    assert ents[0]["key"] == RAJ
    assert any(e["label"] == "Client" for e in tools.search("Helio")["results"]["entities"])


def test_pr_blast_radius(tools):
    out = tools.pr_blast_radius(["northwind/storefront/pricing.py"])
    shape(out)
    r = out["results"]
    assert {d["file"] for d in r["dependents"]} >= {"northwind/storefront/cart.py", "northwind/loyalty/points.py",
                                                    "northwind/loyalty/api.py"}
    assert r["suggested_reviewers"][0]["key"] == RAJ
    assert "Ana Ruiz" in r["codeowners"]
    assert any("pricing" in d["document"] for d in r["documents"])
    wide = tools.pr_blast_radius(["northwind/db.py", "northwind/nothing.py"])["results"]
    assert wide["risk"] == "high" and wide["unmatched"] == ["northwind/nothing.py"]
