# Lattice implementation plan

Spec: `docs/superpowers/specs/2026-10-15-company-brain-design.md`. Execution: subagent-driven, sequential tasks, TDD, commit per task.

Conventions: Python 3.12+, uv, package `lattice/`, tests `tests/`, FalkorDB at `redis://localhost:6379` (docker container `lattice-falkordb`). Commit messages: short plain sentences, no prefixes, no co-author trailers.

## Task 1 — scaffold
pyproject (uv), deps: falkordb, pydantic, fastapi, uvicorn, jinja2, python-multipart, mcp, google-genai, pypdf, python-docx, python-dotenv, rapidfuzz, pytest. docker-compose.yml for FalkorDB. `.env.example`, `.gitignore`, `Makefile`/scripts. conftest with `graph` fixture (unique graph, deleted after).

## Task 2 — ontology + store
Pydantic models. `Store(org)` with `upsert_node(label, key, props)`, `upsert_edge(...)` with provenance, `query(cypher, params)`, `ensure_indexes()`, `delete()`, `list_orgs()`. Tests.

## Task 3 — synthetic agency generator
`lattice/synth.py` writes a folder: ~40 docs (meeting notes md, SOW/contract txt, client emails eml, chat export json, team roster csv, decision log md) + a small Python repo with git history by several authors + CODEOWNERS, and `ground_truth.json` (people, teams, client accounts, owners, decisions incl. one contradiction, commitments, file authors). Deterministic seed.

## Task 4 — loaders + repo ingest
Loaders per format → `RawDoc`. Repo analyzer: imports, git log authorship, CODEOWNERS. Tests on synth output.

## Task 5 — LLM providers
`Provider` protocol; `FakeProvider` (rule/regex extraction tuned to synth formats + simple deterministic embeddings); `GeminiProvider` (google-genai, structured JSON output with schema, function calling for chat). Gemini tests skipped without key.

## Task 6 — extract + resolve + ingest pipeline
Chunking, extraction with retry, resolver, `ingest_folder(org, path)` returning report. Test: synth folder → graph contains expected people/clients/edges.

## Task 7 — tools
All Cypher tools from spec, each returning `{results, paths}`. Tests against ingested synth graph checked against ground truth.

## Task 8 — agent + playbooks
Tool loop, three playbooks, Action nodes, deterministic fallback. Tests with fake provider.

## Task 9 — MCP server
FastMCP exposing tools; `lattice-mcp --org X`. Test by calling tool functions through the server object.

## Task 10 — evals
`python -m lattice.evals` prints precision/recall for entities/edges and tool-answer accuracy vs ground truth.

## Task 11 — web UI
FastAPI: create org, upload files/zip/repo path, ingest progress, graph view (Cytoscape), ask box (agent) with highlighted path, actions feed, departure button. Smoke tests with TestClient.

## Task 12 — README + polish
README: pitch, architecture, graph data model, key Cypher queries, setup, MCP config snippet, demo script, AI-assistant disclosure. Final full test run.
