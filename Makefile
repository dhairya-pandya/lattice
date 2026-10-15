.PHONY: up down test synth synth-messy ingest serve evals

# `docker compose` if the plugin exists, else start or create the container by hand.
up:
	@if docker compose version >/dev/null 2>&1; then docker compose up -d; \
	else docker start lattice-falkordb 2>/dev/null || docker run -d --name lattice-falkordb \
	  -p 6379:6379 -p 3000:3000 -v falkordb_data:/var/lib/falkordb/data falkordb/falkordb:latest; fi
down:
	@if docker compose version >/dev/null 2>&1; then docker compose down; else docker stop lattice-falkordb; fi
test:
	uv run pytest -q
synth:
	uv run python -m lattice.synth data/northwind
synth-messy:
	uv run python -m lattice.synth data/northwind_messy --messy
ingest:
	uv run lattice ingest northwind data/northwind
serve:
	uv run lattice serve
evals:
	uv run lattice evals
