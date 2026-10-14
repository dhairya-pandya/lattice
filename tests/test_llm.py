import os

import pytest

from lattice.llm import get_provider
from lattice.llm.base import ChatReply, Extraction
from lattice.llm.fake import DIM, FakeProvider
from lattice.loaders import RawDoc


def doc(kind, text, id="x"):
    return RawDoc(id=id, path=id, title=id, kind=kind, text=text)


MEETING = """# Replan - 2026-09-22

Date: 2026-09-22
Attendees: Tom Berg, Raj
Project: Acme Storefront Redesign
Client: Acme Retail

## Decisions
Decision: Move to Next.js
Subject: Acme Storefront Redesign
Owner: Tomas Berg
Rationale: Widgets

## Actions
Action: Tomas Berg to migrate the cart by 2026-10-30

## Commitments
Commitment: Complete UAT sign-off with Acme Retail by 2026-12-01. Owner: Raj Patel. Status: open
"""


def rels(x, kind):
    return {(r.src, r.dst) for r in x.relations if r.rel == kind}


def test_fake_meeting():
    x = FakeProvider().extract(doc("md", MEETING))
    assert ("Tomas Berg", "Move to Next.js") in rels(x, "DECIDED")
    assert ("Tomas Berg", "migrate the cart") in rels(x, "ASSIGNED")
    assert ("Raj Patel", "Complete UAT sign-off with Acme Retail") in rels(x, "RESPONSIBLE")
    assert ("Complete UAT sign-off with Acme Retail", "Acme Retail") in rels(x, "PROMISED_TO")
    assert ("Project", "Acme Storefront Redesign") in {(e.label, e.name) for e in x.entities}


def test_fake_roster_and_email():
    p = FakeProvider()
    r = p.extract(doc("csv", "name,email,team,role,manager\nRaj Patel,raj@x.io,Accounts,AM,Priya Shah\n"))
    assert ("Priya Shah", "raj@x.io") in rels(r, "MANAGES")
    e = p.extract(doc("eml", "From: P. Shah <pshah@x.io>\nTo: Raj Patel <raj@x.io>\nSubject: hi\n\nbody"))
    assert {x.props["email"] for x in e.entities} == {"pshah@x.io", "raj@x.io"}


def test_embed_deterministic_and_similar():
    p = FakeProvider()
    a, b, c = p.embed(["loyalty points ledger", "loyalty points ledger", "hipaa audit security"])
    assert a == b and len(a) == DIM
    dot = lambda u, v: sum(x * y for x, y in zip(u, v))
    assert dot(a, a) > 0.99 and dot(a, c) < 0.5


TOOLS = [{"name": n, "description": n, "parameters": {"type": "object"}}
         for n in ["who_knows", "why_decided", "departure_impact", "search", "open_commitments"]]


def test_chat_routes_and_summarizes():
    p = FakeProvider()
    r = p.chat([{"role": "user", "content": "What happens if Raj Patel leaves?"}], TOOLS)
    assert r.tool_calls[0].name == "departure_impact" and r.tool_calls[0].args == {"person": "Raj Patel"}
    r = p.chat([{"role": "user", "content": "Why did we drop Hydrogen?"}], TOOLS)
    assert r.tool_calls[0].name == "why_decided"
    r = p.chat([{"role": "user", "content": "q"}, {"role": "tool", "name": "x", "content": "RESULT"}], TOOLS)
    assert not r.tool_calls   # answer composition happens in the agent (lattice.answer)


def test_get_provider(monkeypatch):
    monkeypatch.delenv("LATTICE_LLM", raising=False)
    assert isinstance(get_provider(), FakeProvider)
    with pytest.raises(ValueError):
        get_provider("nope")


@pytest.mark.skipif(not os.environ.get("GEMINI_API_KEY"), reason="needs GEMINI_API_KEY")
def test_gemini_live():
    p = get_provider("gemini")
    x = p.extract(doc("md", MEETING))
    assert isinstance(x, Extraction) and x.entities
    assert isinstance(p.chat([{"role": "user", "content": "Why was Next.js chosen?"}], TOOLS), ChatReply)
    assert len(p.embed(["hello"])[0]) > 100
