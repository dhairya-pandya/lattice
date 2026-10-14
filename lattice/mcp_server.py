"""MCP server exposing the company brain. `lattice-mcp --org northwind [--http]`."""
from __future__ import annotations

import argparse
import os

from mcp.server.mcpserver import MCPServer

from .agent import Agent
from .llm import Provider
from .store import Store
from .tools import Tools


def build_server(org: str, provider: Provider | None = None, store: Store | None = None) -> MCPServer:
    store = store or Store(org)
    tools = Tools(store)
    agent = Agent(store, provider)
    mcp = MCPServer(f"lattice-{store.org}", instructions=(
        "Company brain over a knowledge graph of people, clients, projects, decisions, commitments and code. "
        "Every tool returns {results, paths, cypher}: cite the paths and document sources."))

    @mcp.tool()
    def who_knows(topic: str, limit: int = 8) -> dict:
        """Rank the people who know a topic, project, client or file."""
        return tools.who_knows(topic, limit)

    @mcp.tool()
    def why_decided(subject: str) -> dict:
        """Decisions about a subject: who decided, why, sources, and what superseded what."""
        return tools.why_decided(subject)

    @mcp.tool()
    def impact_of(entity: str, depth: int = 4) -> dict:
        """What depends on a file, project, client, person or team."""
        return tools.impact_of(entity, depth)

    @mcp.tool()
    def departure_impact(person: str) -> dict:
        """What loses its owner if this person leaves, with likely successors."""
        return tools.departure_impact(person)

    @mcp.tool()
    def open_commitments(client: str = "") -> dict:
        """Open client commitments, optionally filtered by client."""
        return tools.open_commitments(client or None)

    @mcp.tool()
    def trace_path(a: str, b: str) -> dict:
        """Shortest relationship path between two entities."""
        return tools.trace_path(a, b)

    @mcp.tool()
    def key_people(limit: int = 10) -> dict:
        """Most connected people by PageRank."""
        return tools.key_people(limit)

    @mcp.tool()
    def search(text: str, limit: int = 8) -> dict:
        """Full-text search over entities and document chunks."""
        return tools.search(text, limit)

    @mcp.tool()
    def pr_blast_radius(files: list[str]) -> dict:
        """Dependents, suggested reviewers, related decisions and risk for changed files."""
        return tools.pr_blast_radius(files)

    @mcp.tool()
    def ask(question: str) -> dict:
        """Ask a free-form question; the agent answers only from graph evidence with citations and paths."""
        return agent.ask(question).model_dump()

    @mcp.tool()
    def list_actions(kind: str = "") -> list[dict]:
        """Actions raised by playbooks (handoff_plan, contradiction_alert, pr_review)."""
        return [a.model_dump() for a in agent.list_actions(kind or None)]

    return mcp


def main(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(prog="lattice-mcp", description="Lattice MCP server")
    ap.add_argument("--org", default=os.environ.get("LATTICE_ORG"), help="org graph name (or env LATTICE_ORG)")
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args(argv)
    if not a.org:
        ap.error("pass --org or set LATTICE_ORG")
    server = build_server(a.org)
    if a.http:
        server.run("streamable-http", host=a.host, port=a.port)
    else:
        server.run()


if __name__ == "__main__":
    main()
