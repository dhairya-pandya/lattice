.PHONY: up down test synth
up:
	docker compose up -d || docker start lattice-falkordb
down:
	docker compose down
test:
	uv run pytest -q
synth:
	uv run python -m lattice.synth data/northwind
