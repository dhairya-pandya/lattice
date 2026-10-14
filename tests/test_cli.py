import uuid

from lattice import cli
from lattice.store import Store


def test_cli_flow(tmp_path, capsys):
    org = f"cli{uuid.uuid4().hex[:8]}"
    cli.main(["synth", str(tmp_path)])
    cli.main(["ingest", org, str(tmp_path)])
    try:
        out = capsys.readouterr().out
        assert "contradictions=1" in out
        cli.main(["ask", org, "Why did we decide to move off Hydrogen?"])
        cli.main(["depart", org, "Raj"])
        out = capsys.readouterr().out
        assert "Handoff plan for Raj Patel" in out and "[client] Acme Retail" in out
    finally:
        Store(org).delete()
