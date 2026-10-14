import uuid

import pytest

from lattice.agent import Agent
from lattice.ingest import ingest_folder
from lattice.llm.fake import FakeProvider
from lattice.store import Store

RAJ = "raj.patel@northwind.studio"


@pytest.fixture(scope="module")
def aw(world_dir):
    """Own graph: playbooks write Action nodes, which must not leak into the shared tool tests."""
    import json
    org = f"a{uuid.uuid4().hex[:8]}"
    report = ingest_folder(org, world_dir, FakeProvider())
    store = Store(org)
    yield json.loads((world_dir / "ground_truth.json").read_text()), report, Agent(store, FakeProvider())
    store.delete()


def test_ask_uses_tools_and_cites(aw):
    a = aw[2].ask("Why did we decide to move off Hydrogen?")
    assert a.tool_calls and a.tool_calls[0]["name"] == "why_decided" and a.tool_calls[0]["cypher"]
    assert a.paths and a.citations and a.citations[0]["doc"]
    assert "Hydrogen" in a.text or "hydrogen" in a.text.lower()


def test_ask_unknown_without_evidence(aw):
    a = aw[2].ask("who knows about zzzznothing")
    assert a.tool_calls and "unknown" in a.text.lower()


def test_ask_step_limit(aw):
    class Loop(FakeProvider):
        def chat(self, messages, tools=None):
            from lattice.llm import ChatReply, ToolCall
            return ChatReply(tool_calls=[ToolCall(name="key_people", args={})])
    a = Agent(aw[2].store, Loop()).ask("loop")
    assert len(a.tool_calls) == 6 and "unknown" in a.text.lower()


def test_departure_plan_raj(aw):
    truth, _, agent = aw
    d = truth["departure_demo"]
    act = agent.departure("Raj")
    assert act.kind == "handoff_plan" and act.summary
    items = act.payload["items"]
    assert {i["item"] for i in items if i["kind"] == "client"} == set(d["sole_account_manager_of"])
    assert set(d["sole_author_files"]) <= {i["item"] for i in items if i["kind"] == "file"}
    open_c = {c["summary"] for c in truth["commitments"] if c["id"] in d["open_commitments"]}
    cs = [i for i in items if i["kind"] == "commitment"]
    assert {i["item"] for i in cs} == open_c
    for i in items:
        if i["kind"] != "task":
            assert i["new_owner_key"] and i["new_owner_key"] != RAJ and i["reason"]
    assert all(i["path"] for i in cs)
    # idempotent, stored with CONCERNS edges
    agent.departure("Raj")
    stored = [a for a in agent.list_actions("handoff_plan")]
    assert len(stored) == 1 and any(c["key"] == RAJ for c in stored[0].concerns)
    assert agent.departure("nobody zzz") is None


def test_contradiction_detected_once(aw):
    _, report, agent = aw
    assert report.contradictions == 1            # found by the post-ingest hook
    assert agent.check_contradictions() == []    # idempotent
    alerts = agent.list_actions("contradiction_alert")
    assert len(alerts) == 1 and len(alerts[0].concerns) >= 3
    p = alerts[0].payload
    assert p["newer"]["date"] == "2026-09-22" and p["older"]["date"] == "2026-06-12"
    assert agent.store.rows("MATCH (:Decision)-[r:SUPERSEDES]->(:Decision) RETURN count(r)")[0][0] == 1


def test_contradiction_creates_missing_supersedes(aw):
    _, _, agent = aw
    agent.store.query("MATCH (:Decision)-[r:SUPERSEDES]->(:Decision) DELETE r")
    agent.store.query("MATCH (a:Action) WHERE a.kind = 'contradiction_alert' DETACH DELETE a")
    made = agent.check_contradictions()
    assert len(made) == 1
    assert agent.store.rows("MATCH (:Decision)-[r:SUPERSEDES]->(:Decision) RETURN count(r)")[0][0] == 1
    assert agent.check_contradictions() == []


def test_review_pr_points(aw):
    _, _, agent = aw
    act = agent.review_pr(["northwind/loyalty/points.py"])
    assert act.kind == "pr_review" and act.summary
    p = act.payload
    assert p["risk"] in ("low", "medium", "high")
    assert {d["file"] for d in p["dependents"]}
    assert p["reviewers"] and any(r["key"] == RAJ for r in p["reviewers"])
    assert len(agent.list_actions("pr_review")) == 1
    agent.review_pr(["northwind/loyalty/points.py"])
    assert len(agent.list_actions("pr_review")) == 1


def test_ingest_reports_contradictions(world_dir):
    org = f"c{uuid.uuid4().hex[:8]}"
    store = Store(org)
    try:
        report = ingest_folder(org, world_dir, FakeProvider(), store)
        assert report.contradictions == 1
        assert ingest_folder(org, world_dir, FakeProvider(), store).contradictions == 0
    finally:
        store.delete()


# ---- deterministic answer composer, one test per demo question type
def _ask(aw, q):
    a = aw[2].ask(q)
    assert "{" not in a.text and "[{" not in a.text, a.text      # never raw JSON
    for n in range(1, len(a.citations) + 1):
        assert f"[{n}]" in a.text                               # every citation is referenced in the text
    return a


def test_answer_who_knows(aw):
    a = _ask(aw, "Who knows the most about the Acme project?")
    assert a.tool_calls[0]["name"] == "who_knows"
    assert "**Raj Patel** knows Acme best" in a.text and "account manager for Acme Retail" in a.text
    assert "Next:" in a.text and a.citations and a.citations[0]["doc"].endswith(".txt")


def test_answer_why_decided(aw):
    a = _ask(aw, "Why did we decide to move off Hydrogen?")
    assert a.tool_calls[0]["name"] == "why_decided"
    assert "current decision" in a.text and "Next.js" in a.text and "Tomas Berg" in a.text
    assert "superseded" in a.text and a.citations[0]["quote"].startswith("Decision:")


def test_answer_impact_file(aw):
    a = _ask(aw, "What breaks if loyalty/points.py changes?")
    assert a.tool_calls[0]["name"] == "impact_of"
    assert "loyalty/api.py" in a.text and "sole author" in a.text and "Raj Patel" in a.text


def test_answer_impact_client_down(aw):
    a = _ask(aw, "What happens if Acme Retail goes down?")
    assert a.tool_calls[0]["name"] == "impact_of" and "Acme Storefront Redesign" in a.text
    assert "open commitments" in a.text


def test_answer_open_commitments(aw):
    a = _ask(aw, "What's open for client Acme Retail?")
    assert a.tool_calls[0]["name"] == "open_commitments" and a.tool_calls[0]["args"] == {"client": "Acme Retail"}
    assert "3 open commitments" in a.text and "due 2026-11-02" in a.text and len(a.citations) >= 2


def test_answer_trace_path(aw):
    a = _ask(aw, "How is Raj Patel connected to Pinnacle Bank?")
    assert a.tool_calls[0]["name"] == "trace_path"
    assert "**Raj Patel** connects to **Pinnacle Bank**" in a.text and "Lena Fischer" in a.text and a.paths


def test_answer_key_people(aw):
    a = _ask(aw, "Who are the key people?")
    assert a.tool_calls[0]["name"] == "key_people" and "1. **" in a.text


def test_answer_departure(aw):
    a = _ask(aw, "What if Raj leaves?")
    assert a.tool_calls[0]["name"] == "departure_impact"
    assert "leaving orphans 2 clients" in a.text and "sole-authored" in a.text and "Best successors" in a.text


def test_answer_falls_back_when_llm_fails(aw):
    class Broken(FakeProvider):
        name = "gemini"
        def chat(self, messages, tools=None):
            raise RuntimeError("quota exceeded")
    a = Agent(aw[2].store, Broken()).ask("Who knows the most about the Acme project?")
    assert "**Raj Patel**" in a.text and a.tool_calls
