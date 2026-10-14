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
