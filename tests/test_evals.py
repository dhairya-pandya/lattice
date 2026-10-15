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


def test_fuzzy_map_matches_paraphrases_one_to_one():
    m = evals._fuzzy_map(["move storefront frontend next.js drop hydrogen", "use shopify hydrogen storefront frontend"],
                         ["move the storefront frontend to next.js and drop hydrogen",
                          "use shopify hydrogen for the storefront frontend"])
    assert set(m.values()) == {"move the storefront frontend to next.js and drop hydrogen",
                               "use shopify hydrogen for the storefront frontend"} and len(m) == 2


def test_messy_scores_drop_for_the_rule_based_provider(tmp_path):
    import json
    import uuid
    from lattice import synth
    from lattice.store import Store
    synth.generate(tmp_path, messy=True)
    org = f"m{uuid.uuid4().hex[:8]}"
    try:
        m = evals.run(org, tmp_path, FakeProvider(), messy=True)
        # the fake provider only understands the labelled formats, so prose documents must hurt it
        assert m["entities"]["decisions"]["recall"] < 0.5
        assert m["entities"]["commitments"]["recall"] < 0.5
        assert m["tools"]["who_knows_clients"]["top1"] < 1.0
        assert m["tools"]["contradictions"]["detected"] == 0.0
    finally:
        Store(org).delete()
