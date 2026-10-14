# Lattice — company brain on FalkorDB

GraphHacks 2026 (FalkorDB x WeMakeDevs). Tracks: 01 Agents That Act on Connected Data, 03 Company Brain.

## Problem

Stack Overflow 2026: 75% of developers spend 5+ h/week searching for information; 61% say context lives in people's heads. AI coding agents break things they cannot see (cross-module dependencies, owners, past incidents, decisions). Non-IT orgs have the same problem with clients, commitments and decisions.

## Product

A company uploads files and repos. Lattice builds a typed, sourced, interconnected graph of the organization in FalkorDB (one graph per org), exposes it over MCP for any agent, and runs its own agent that acts on it.

The graph is load-bearing: every tool is a Cypher traversal or graph algorithm. Remove FalkorDB and nothing works.

## Ontology

Core (every org):
- Nodes: `Person{name, email, aliases, role}`, `Team{name}`, `Client{name}`, `Project{name, status}`, `Document{title, kind, path}`, `Decision{summary, date, rationale}`, `Task{title, status, due}`, `Commitment{summary, due, status}`, `Chunk{text, embedding}`, `Action{kind, summary, created_at, payload}`.
- Edges: `MEMBER_OF`, `MANAGES`, `OWNS`, `WORKS_ON`, `ACCOUNT_FOR` (Person→Client), `FOR_CLIENT` (Project→Client), `DECIDED` (Person→Decision), `ABOUT` (Decision→Project|File|Client), `SUPERSEDES` (Decision→Decision), `ASSIGNED` (Person→Task), `PART_OF` (Task→Project), `PROMISED_TO` (Commitment→Client), `RESPONSIBLE` (Person→Commitment), `MENTIONS` (Document→any), `FROM_DOC` (Chunk→Document), `DEPENDS_ON` (Project→Project).
- Code pack: `Repo{name}`, `File{path, module}`, `PR{number, title, state}`; edges `IN_REPO`, `IMPORTS` (File→File), `AUTHORED` (Person→File|PR, with `commits`), `TOUCHES` (PR→File), `REVIEWED` (Person→PR), `CODEOWNER` (Person|Team→File), `REPO_OF` (Repo→Project).

Every extracted edge carries provenance: `source` (document id), `quote`, `confidence` (0–1), `observed_at`.

## Components

| Module | Job |
|---|---|
| `lattice/ontology.py` | Pydantic models for nodes, edges, extraction result |
| `lattice/store.py` | FalkorDB client; per-org graph `org_<slug>`; idempotent MERGE upserts; indexes; vector index on Chunk |
| `lattice/loaders/` | files → `RawDoc` (text + metadata); formats md, txt, csv, json chat export, eml, pdf, docx |
| `lattice/repo.py` | git repo → File/IMPORTS/AUTHORED/CODEOWNER facts, no LLM |
| `lattice/llm/` | `Provider` protocol: `extract(text, schema) -> model`, `chat(messages, tools) -> reply`, `embed(texts)`. Adapters: `gemini`, `fake` (deterministic, rule-based) |
| `lattice/extract.py` | chunk docs, call provider, validate, retry once, skip+log on failure |
| `lattice/resolve.py` | entity resolution: normalize, email/alias match, fuzzy name match; ambiguous merges flagged not guessed |
| `lattice/ingest.py` | pipeline orchestration: load → extract → resolve → store → post-ingest hooks |
| `lattice/tools.py` | Cypher tool library (see below), each returns data + the graph paths used |
| `lattice/agent.py` | tool-calling loop + playbooks; writes `Action` nodes |
| `lattice/mcp_server.py` | FastMCP server exposing tools for an org |
| `lattice/web/` | FastAPI + HTMX + Cytoscape.js UI |
| `lattice/synth.py` | synthetic digital agency generator with ground truth |
| `lattice/evals.py` | scores extraction + tool answers against ground truth |

## Tools (Cypher)

- `who_knows(topic)` — people ranked by authorship/ownership/assignment/decisions around matching projects, files, clients.
- `why_decided(subject)` — decisions about a subject, with deciders, rationale, superseded chain, source quotes.
- `impact_of(entity)` — transitive dependents (IMPORTS*, DEPENDS_ON*, FOR_CLIENT, commitments) up to depth 4.
- `departure_impact(person)` — what they own/manage/are sole author of; bus-factor-1 files; clients and open commitments left without owner; ranked successor candidates by graph proximity.
- `open_commitments(client?)` — open commitments with due dates and responsible people.
- `trace_path(a, b)` — shortest path between two entities.
- `key_people()` — PageRank over collaboration edges.
- `search(text)` — entity name match + chunk text match.
- `pr_blast_radius(files)` — dependents, codeowners, suggested reviewers, decisions about those files.

## Agent

Tool loop with the provider; system prompt requires citing graph paths, answering "unknown" without evidence.

Playbooks:
1. **Departure** — `departure_impact` → handoff plan Action (per item: new owner, reason path).
2. **Contradiction check** — after each ingest, compare new Decisions against existing Decisions about the same subject; contradiction → alert Action.
3. **PR review** — `pr_blast_radius` → review comment Action with reviewers and risk.

Deterministic fallback: playbooks produce structured Actions from tool output even without an LLM (LLM only writes the prose). This keeps demos and tests working with the fake provider.

## Data flow

upload → loaders → chunks → extract → resolve → store → contradiction playbook → UI/MCP read same graph.

## Errors

Chunk extraction failure: retry once, then skip and record in ingest report. Invalid LLM JSON rejected by Pydantic. Low confidence (<0.6) facts stored and flagged. Missing FalkorDB: clear startup error.

## Testing

pytest; real FalkorDB via Docker (`localhost:6379`), each test uses its own throwaway graph. Fake provider for deterministic extraction. Synthetic agency ground truth for evals.

## Config

`.env`: `FALKORDB_URL`, `LATTICE_LLM=gemini|fake`, `GEMINI_API_KEY`, `GEMINI_MODEL`.

## Out of scope

Auth, real connectors (Slack/Drive APIs), production deployment hardening.
