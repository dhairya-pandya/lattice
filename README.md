# Lattice

**A company brain on FalkorDB.** Upload your documents, chats and repos. Lattice builds a typed, sourced knowledge graph of your organisation, serves it to any agent over MCP, and runs its own agent that answers questions and acts on what the graph shows.

Built for GraphHacks 2026 (FalkorDB x WeMakeDevs). Tracks entered:

- **01 Agents That Act on Connected Data**: the agent does not just answer. It writes handoff plans, contradiction alerts and PR reviews back into the graph as `Action` nodes.
- **03 Company Brain**: one graph per organisation, built from the files a company already has, with every fact traceable to a quote.

## The problem

According to the Stack Overflow 2026 survey, **75% of developers spend 5+ hours a week searching for information**, and **61% say the context they need lives in people's heads**. Coding agents make it worse: they edit files whose owners, dependents and past decisions they cannot see. Non-engineering teams have the same gap with clients, commitments and decisions.

Vector search over documents does not close it. The questions that matter are about relationships: *who owns this, what depends on it, what breaks if she leaves, which decision replaced that one.* Those are graph traversals.

## What it does

- **Ingest** md, txt, csv, json chat exports, eml, pdf, docx and git repos (history, imports, CODEOWNERS). Entities are extracted, deduplicated across documents (`Priya S.` and `priya@...` become one person) and written with provenance.
- **Ask** in plain language. The agent answers only from graph tool results, cites documents and quotes, and says `unknown` when there is no evidence.
- **What if X leaves?** A handoff plan: clients with no other account owner, files only she authored, open commitments, and a proposed new owner for each with the path that justifies it.
- **PR check.** Give it changed files; get dependents, codeowners, suggested reviewers and related decisions.
- **Contradiction alerts.** After each ingest, newer decisions that reverse older ones raise an `Action`.
- **MCP server.** The same tools for Claude Code, Cursor or any MCP client.
- **Web UI.** Graph view with provenance, an ask box with cited answers, the Cypher that ran and a Focus answer toggle, a What if… handoff table, PR check, Actions feed and ingest.

## Architecture

```mermaid
flowchart LR
  F[Files, chats, repos] --> L[Loaders and git analyzer]
  L --> X[Extractor<br/>Gemini or fake]
  X --> R[Entity resolution<br/>rapidfuzz + email keys]
  R --> S[(FalkorDB<br/>graph per org)]
  S --> T[Cypher tool library<br/>who_knows, impact_of, ...]
  T --> A[Agent<br/>bounded tool loop]
  T --> M[MCP server]
  A --> P[Playbooks<br/>handoff, PR review, contradictions]
  P -->|Action nodes| S
  A --> W[Web UI + JSON API]
  M --> C[Claude Code / Cursor]
```

## Graph data model

One graph per organisation, named `org_<slug>`. Nodes are upserted with `MERGE` on `key`, so re-ingesting is idempotent.

| Node | Key properties |
|---|---|
| `Person` | name, email, aliases, role |
| `Team`, `Client`, `Project`, `Repo` | name (`Project` also status) |
| `Document` | title, kind, path |
| `Decision` | summary, date, rationale, subject |
| `Task`, `Commitment` | title or summary, due, status |
| `Chunk` | text, embedding (vector index) |
| `File`, `PR` | path and module; number, title, state |
| `Action` | kind, title, summary, payload, created_at |
| `Org` | name, description, industry (UI metadata) |

| Edge | Meaning |
|---|---|
| `MEMBER_OF`, `MANAGES`, `OWNS`, `WORKS_ON` | people and teams |
| `ACCOUNT_FOR` (Person to Client), `FOR_CLIENT` (Project to Client) | client ownership |
| `DECIDED`, `ABOUT`, `SUPERSEDES` | decisions and their history |
| `ASSIGNED`, `PART_OF`, `PROMISED_TO`, `RESPONSIBLE` | tasks and commitments |
| `MENTIONS`, `FROM_DOC` | document to entity, chunk to document |
| `DEPENDS_ON` (Project to Project) | project dependencies |
| `IN_REPO`, `IMPORTS`, `AUTHORED`, `TOUCHES`, `REVIEWED`, `CODEOWNER`, `REPO_OF` | code |
| `CONCERNS` | Action to the entities it is about |

Every extracted edge carries `source` (document id), `quote`, `confidence` and `observed_at`. That is what the UI shows when you click a node.

## The Cypher the product depends on

All of these run in `lattice/tools.py`.

**Who knows a topic**: weighted evidence over ownership and authorship edges.

```cypher
MATCH (t) WHERE any(l IN labels(t) WHERE l IN ['Project','Client','File','Team','Decision','Task','Commitment'])
  AND any(term IN $terms WHERE toLower(coalesce(t.name, t.title, t.summary, t.path, t.key)) CONTAINS term)
MATCH (p:Person)-[r:AUTHORED|CODEOWNER|OWNS|ACCOUNT_FOR|WORKS_ON|MANAGES|DECIDED|ASSIGNED|RESPONSIBLE]->(t)
RETURN p.key, p.name, type(r), coalesce(r.commits, 1), labels(t)[0], t.key, coalesce(t.name, t.title, t.summary, t.path, t.key)
```

**Blast radius of a change**: variable-length traversal over `IMPORTS`.

```cypher
MATCH p = (d:File)-[:IMPORTS*1..4]->(x:File) WHERE x.key IN $ks AND NOT d.key IN $ks
WITH d, min(length(p)) AS dist RETURN d.key, d.path, dist ORDER BY dist, d.key
```

**Bus factor**: files only the leaver authored (empty and docstring-only files are skipped).

```cypher
MATCH (p:Person {key: $k})-[a:AUTHORED]->(f:File) WHERE NOT coalesce(f.trivial, false)
OPTIONAL MATCH (o:Person)-[:AUTHORED]->(f) WHERE o <> p
WITH f, a.commits AS commits, count(o) AS others RETURN f.key, f.path, commits, others ORDER BY commits DESC
```

**Clients that lose their only account owner.**

```cypher
MATCH (p:Person {key: $k})-[:ACCOUNT_FOR]->(c:Client) OPTIONAL MATCH (o:Person)-[:ACCOUNT_FOR]->(c)
WHERE o <> p WITH c, count(o) AS others RETURN c.key, c.name, others
```

**Why was it decided, and what replaced it.**

```cypher
MATCH (d:Decision) WHERE toLower(d.summary) CONTAINS $t OR toLower(coalesce(d.subject,'')) CONTAINS $t
  OR toLower(coalesce(d.rationale,'')) CONTAINS $t
OPTIONAL MATCH (p:Person)-[dr:DECIDED]->(d)
OPTIONAL MATCH (d)-[:SUPERSEDES]->(old:Decision)
OPTIONAL MATCH (nw:Decision)-[:SUPERSEDES]->(d)
RETURN d.key, d.summary, d.date, d.rationale, d.subject, p.key, p.name, dr.source, dr.quote,
       old.key, old.summary, nw.key, nw.summary ORDER BY d.date
```

**Shortest explanation path between two entities.** Real relationships are tried first, then any edge.

```cypher
MATCH (a {key: $a}), (b {key: $b}) WHERE labels(a)[0] = $al AND labels(b)[0] = $bl
WITH shortestPath((a)-[:ACCOUNT_FOR|ASSIGNED|...*..6]-(b)) AS p WHERE p IS NOT NULL
RETURN length(p), [r IN relationships(p) | [labels(startNode(r))[0], startNode(r).key, type(r), labels(endNode(r))[0], endNode(r).key]]
```

**Key people**: PageRank over the whole graph, filtered to people.

```cypher
CALL algo.pageRank(null, null) YIELD node, score WITH node, score WHERE node:Person
  AND coalesce(node.role, '') <> 'Client contact' RETURN node.key, node.name, node.role, score
ORDER BY score DESC LIMIT $lim
```

**Full-text search over document chunks**, joined back to their document.

```cypher
CALL db.idx.fulltext.queryNodes('Chunk', $q) YIELD node, score
OPTIONAL MATCH (node)-[:FROM_DOC]->(d:Document) RETURN node.key, d.path, d.title, node.text, score
ORDER BY score DESC LIMIT $lim
```

## Why FalkorDB is load-bearing

- Every tool is a traversal (`IMPORTS*1..4`, `shortestPath`, optional matches on sibling owners) or a graph algorithm (`algo.pageRank`). In a relational store these are recursive CTEs and self-joins; here they are one pattern.
- "Who else could take this over?" is a graph question: count the other `ACCOUNT_FOR`, `AUTHORED` and `CODEOWNER` neighbours of the same node.
- One FalkorDB graph per organisation gives hard tenant isolation with no extra schema.
- Full-text and vector indexes live in the same engine as the graph, so a retrieved chunk joins to its document and the people behind it in one query.
- Agent output (`Action` nodes with `CONCERNS` edges) goes back into the same graph, so the next question can see it.

Remove FalkorDB and nothing works.

## Setup

Requirements: Docker, Python 3.12+, [uv](https://docs.astral.sh/uv/).

```bash
docker run -d --name lattice-falkordb -p 6379:6379 -p 3000:3000 falkordb/falkordb:latest
# or: make up   (uses docker compose if installed, otherwise starts or creates the container)

uv sync
make synth                                    # generate the synthetic Northwind Studio agency into data/northwind
uv run lattice ingest northwind data/northwind
uv run lattice serve                          # http://127.0.0.1:8000
```

Other commands:

```bash
uv run lattice ask northwind "Who knows the most about the Acme client?"
uv run lattice depart northwind "Raj Patel"
uv run lattice evals
make test
```

FalkorDB's browser UI is on http://localhost:3000.

### Use your own data

Open the web UI, create an organisation, then upload files or a `.zip`, or point it at a local folder or repo. The same works from the CLI: `uv run lattice ingest <org> <path>`. Git repositories found under the path are analysed for authorship, imports and CODEOWNERS.

### Gemini

Copy `.env.example` to `.env`:

```bash
LATTICE_LLM=gemini
GEMINI_API_KEY=your-key
GEMINI_MODEL=gemini-2.5-flash
FALKORDB_URL=redis://localhost:6379
```

`--provider gemini` on the CLI overrides the environment for one command.

## MCP

Run the tools inside Claude Code, Cursor or any MCP client. The server speaks stdio by default (`lattice-mcp --org northwind`) or streamable HTTP with `--http`.

Claude Code (`.mcp.json`) or Cursor (`.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "lattice": {
      "command": "uv",
      "args": ["--directory", "/path/to/GraphHacks", "run", "lattice-mcp", "--org", "northwind"],
      "env": { "FALKORDB_URL": "redis://localhost:6379" }
    }
  }
}
```

If `lattice-mcp` is on your `PATH` (for example after `uv tool install .`), use `"command": "lattice-mcp", "args": ["--org", "northwind"]`.

Tools: `who_knows`, `why_decided`, `impact_of`, `departure_impact`, `open_commitments`, `trace_path`, `key_people`, `search`, `pr_blast_radius`, `ask`, `list_actions`. Each returns `{results, paths, cypher}` so the agent can cite the path and show the query.

## Demo script (3 minutes)

Setup: FalkorDB running, `uv run lattice ingest northwind data/northwind`, `uv run lattice serve`, UI open on the Northwind org.

1. **The problem (20s).** 75% of developers lose 5+ hours a week looking for context, and 61% say it lives in people's heads. Coding agents make it worse.
2. **Build the brain (25s).** Show the Northwind folder: docs, chats, emails, a git repo. Point at the stats strip and the graph, then click a person to show the quotes behind each edge.
3. **Ask (40s).** In the **Ask** tab: "Who knows the most about the Acme client?" The answer is cited: each claim carries a document and quote, or the git history behind it. Open **Tools used and Cypher** to show the exact queries that ran. Toggle **Focus answer** and the graph fades everything except the returned paths.
4. **What if Raj leaves? (40s).** Open the **What if…** tab, pick Raj Patel, and click **Plan the handoff**. The headline is the bus factor: how many clients, files and open commitments he orphans. Below it the handoff table lists each item, why it is at risk, and a suggested new owner with the evidence path. Empty `__init__.py` files are ignored.
5. **PR check (15s).** In the **PR check** tab paste `northwind/auth.py`. See the dependents, codeowners, suggested reviewers and related decisions before anyone merges.
6. **Actions feed (10s).** Open the **Actions** tab: the contradiction raised at ingest, plus the handoff plan and PR review just generated, all stored as `Action` nodes.
7. **The MCP moment (30s).** Switch to Claude Code (or Cursor) with the MCP config above, which runs `lattice-mcp --org northwind`. Ask it: "what breaks if I change northwind/loyalty/points.py?" It calls `impact_of` against the same graph, and answers with the dependents, owners and any decisions tied to the file, citing the same paths the UI shows. The agent is now grounded in the company brain, not guessing from the files it can see.

## Evals

`uv run lattice evals` ingests the synthetic agency into scratch graphs and scores extraction and the tools against `ground_truth.json`: entity precision and recall, edge precision and recall, top-1 and top-3 for `who_knows`, departure coverage, and whether the planted contradiction is found with no false alerts.

It scores **two corpora generated from the same ground truth**:

- **clean**: labelled formats (`Decision:`, `Owner:`, `Commitment: ... by ...`). The fake provider's regexes were written against exactly these, so its scores here are close to circular and only show that the pipeline, resolution, graph and tools agree with each other.
- **messy** (`uv run python -m lattice.synth data/northwind_messy --messy`): the same facts rewritten as prose with no labels ("We agreed to move to Next.js and drop Hydrogen because..."), mixed date formats, first-name-only and initial forms, aliases, typos in names, and a differently headed roster. Decisions and commitments are paraphrased, so on this corpus they are matched to the truth by token overlap rather than exact text, otherwise any extractor that rephrases would be punished unfairly.

Output with the fake provider (`uv run lattice evals`, P = precision, R = recall):

```
provider: fake
                              clean P     R   messy P     R
ENTITIES
  people                         1.00  1.00      0.75  0.64
  clients                        1.00  1.00      0.00  0.00
  projects                       1.00  1.00      0.00  0.00
  decisions                      1.00  1.00      0.00  0.00
  commitments                    1.00  1.00      0.00  0.00
EDGES
  ACCOUNT_FOR                    1.00  1.00      0.00  0.00
  AUTHORED                       1.00  0.94      0.84  0.79
  MEMBER_OF                      1.00  1.00      0.00  0.00
  RESPONSIBLE                    1.00  1.00      0.00  0.00
TOOLS                           clean           messy
  who_knows_files top-1          1.00            0.86
  who_knows_files top-3          1.00            0.86
  who_knows_clients top-1        1.00            0.00
  who_knows_clients top-3        1.00            0.00
  departure_coverage             1.00            0.33
  contradiction_found            1.00            0.00   (false alerts: 0 clean, 0 messy)
```

The fake provider drops to near zero on the messy corpus, as it should: it can only read the labelled formats. Only the git-derived facts (authorship, CODEOWNERS) survive, because they do not depend on prose. That gap is what a real extractor has to close.

**Gemini numbers are not in this table.** They need a key: `export GEMINI_API_KEY=...` (or put it in `.env`), then run `LATTICE_LLM=gemini uv run lattice evals` (or `uv run lattice --provider gemini evals`). We have not published Gemini scores because they have not been run for this README, so treat any claim that Gemini handles the messy corpus as unmeasured until you run it.

## Honest note on the LLM

The default `fake` provider is **rule-based and written against the synthetic Northwind data**. It exists so the demo, the tests and the evals are deterministic and free, and its perfect scores on the clean corpus say little about messy real documents (see the clean vs messy table above). Real extraction, answer wording and playbook briefings use **Gemini** (`LATTICE_LLM=gemini`). We have not benchmarked Gemini extraction at scale; expect imperfect entity resolution on real corpora, which is why ambiguous merges and low-confidence relations are reported at the end of every ingest instead of being hidden.

Also worth knowing: the local-folder ingest option in the UI reads any path the server process can read, so run `lattice serve` on localhost only (the default).

## Project layout

```
lattice/
  ontology.py  store.py        graph vocabulary, FalkorDB access
  loaders/  repo.py            file and git readers
  llm/                         fake and Gemini providers
  extract.py  resolve.py  ingest.py
  tools.py                     the Cypher tool library
  agent.py  playbooks.py       question agent, handoff, PR review, contradictions
  mcp_server.py  cli.py  evals.py  synth.py
  web/                         FastAPI + Jinja2 + HTMX + Cytoscape.js UI and /api
tests/
```

## AI assistance disclosure

AI coding assistants (Claude Code) were used during the development of this project, in line with the hackathon rules: for planning, writing code and tests, debugging and drafting this README. The design decisions were reviewed by the author, and the test suite and evals were run against the real FalkorDB.

## License

MIT, see [LICENSE](LICENSE). Copyright 2026 Dhairya Pandya.
