from lattice import evals
from lattice.llm.fake import FakeProvider


def test_evals_scores(world, world_dir):
    store = world[2]
    m = evals.run(store.org, world_dir, FakeProvider(), store=store)
    assert m["entities"]["people"]["recall"] == 1.0
    for k in ("clients", "projects", "decisions", "commitments"):
        assert m["entities"][k]["recall"] == 1.0 and m["entities"][k]["precision"] >= 0.9, k
    for rel, v in m["edges"].items():
        assert v["recall"] >= 0.9 and v["precision"] >= 0.8, (rel, v)
    t = m["tools"]
    assert t["who_knows_clients"]["top1"] == 1.0
    assert t["who_knows_files"]["top3"] >= 0.8
    assert t["departure_coverage"]["coverage"] == 1.0
    assert t["contradictions"] == {"detected": 1.0, "false_alerts": 0}
    table = evals.format_table(m)
    assert "ENTITIES" in table and "ACCOUNT_FOR" in table and "contradiction_found" in table
