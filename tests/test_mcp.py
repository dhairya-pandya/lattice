import asyncio
import json

import pytest

from lattice.llm.fake import FakeProvider
from lattice.mcp_server import build_server

NAMES = {"who_knows", "why_decided", "impact_of", "departure_impact", "open_commitments", "trace_path",
         "key_people", "search", "pr_blast_radius", "ask", "list_actions"}


@pytest.fixture(scope="module")
def srv(world):
    return build_server(world[2].org, FakeProvider(), world[2])


def call(srv, name, **args):
    r = asyncio.run(srv.call_tool(name, args))
    assert not r.is_error, r
    return r.structured_content if r.structured_content is not None else json.loads(r.content[0].text)


def test_tools_listed(srv):
    tools = asyncio.run(srv.list_tools())
    assert {t.name for t in tools} == NAMES


def test_who_knows_and_departure(srv):
    out = call(srv, "who_knows", topic="pricing")
    assert out["results"][0]["key"] == "raj.patel@northwind.studio" and out["paths"] and out["cypher"]
    dep = call(srv, "departure_impact", person="Raj")
    assert "Acme Retail" in dep["results"]["clients_without_owner"] or dep["results"]["clients_without_owner"]


def test_other_tools(srv):
    assert call(srv, "pr_blast_radius", files=["northwind/storefront/pricing.py"])["results"]["dependents"]
    assert call(srv, "open_commitments")["results"]
    ans = call(srv, "ask", question="Why did we decide to move off Hydrogen?")
    assert ans["tool_calls"] and ans["text"]
    assert isinstance(call(srv, "list_actions"), (list, dict))
