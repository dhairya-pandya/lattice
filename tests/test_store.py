import uuid

import pytest

from lattice.ontology import Provenance, node_key
from lattice.store import Store, list_orgs


@pytest.fixture
def store():
    s = Store(f"t{uuid.uuid4().hex[:8]}")
    yield s
    s.delete()


def test_node_keys():
    assert node_key("Person", {"name": "Priya Shah", "email": "PShah@Northwind.studio"}) == "pshah@northwind.studio"
    assert node_key("Person", {"name": "Priya  Shah"}) == "priya shah"
    assert node_key("Client", {"name": "Acme Corp."}) == "acme corp."
    assert node_key("File", {"path": "app/Core.py"}) == "app/core.py"


def test_upsert_node_idempotent(store):
    store.upsert_node("Client", "acme", {"name": "Acme"})
    store.upsert_node("Client", "acme", {"name": "Acme", "tier": "gold"})
    assert store.rows("MATCH (c:Client) RETURN count(c), c.tier") == [[1, "gold"]]


def test_upsert_edge_with_provenance(store):
    store.upsert_node("Person", "raj", {"name": "Raj"})
    store.upsert_node("Client", "acme", {"name": "Acme"})
    prov = Provenance(source="doc1", quote="Raj is AM", confidence=0.9)
    for _ in range(2):
        assert store.upsert_edge(("Person", "raj"), "ACCOUNT_FOR", ("Client", "acme"), prov=prov)
    rows = store.rows("MATCH (:Person)-[r:ACCOUNT_FOR]->(:Client) RETURN count(r), r.source, r.quote, r.confidence, r.observed_at")
    assert rows[0][:4] == [1, "doc1", "Raj is AM", 0.9]
    assert rows[0][4]


def test_edge_missing_endpoint_and_bad_names(store):
    store.upsert_node("Client", "acme", {"name": "Acme"})
    assert not store.upsert_edge(("Person", "ghost"), "ACCOUNT_FOR", ("Client", "acme"))
    with pytest.raises(ValueError):
        store.upsert_edge(("Person", "x"), "BAD", ("Client", "acme"))
    with pytest.raises(ValueError):
        store.upsert_node("Bad", "x")


def test_indexes_and_vector(store):
    store.ensure_indexes(embedding_dim=4)
    store.ensure_indexes(embedding_dim=4)  # idempotent
    store.query("CREATE (:Chunk {key:'c1', text:'hello world', embedding: vecf32([1.0,0.0,0.0,0.0])})")
    store.query("CREATE (:Chunk {key:'c2', text:'other', embedding: vecf32([0.0,1.0,0.0,0.0])})")
    rows = store.rows("CALL db.idx.vector.queryNodes('Chunk', 'embedding', 1, vecf32([1.0,0.1,0.0,0.0])) YIELD node RETURN node.key")
    assert rows == [["c1"]]
    rows = store.rows("CALL db.idx.fulltext.queryNodes('Chunk', 'hello') YIELD node RETURN node.key")
    assert rows == [["c1"]]


def test_connection_survives_gc_and_big_replies(store):
    """Regression: FalkorDB.from_url let GC close the shared pool mid-read (AttributeError ... readline)."""
    import gc
    for i in range(300):
        store.upsert_node("Task", f"t{i}", {"title": f"task {i}", "pad": "x" * 200})
    for _ in range(25):
        gc.collect()
        assert len(store.rows("MATCH (n:Task) RETURN n")) == 300
    assert store.db.connection.connection_pool.connection_kwargs["protocol"] == 2


def test_batched_upserts_are_idempotent_and_skip_missing_endpoints(store):
    people = [(f"p{i}", {"name": f"P{i}"}) for i in range(1200)]       # more than one batch
    store.upsert_nodes("Person", people)
    store.upsert_nodes("Person", people)
    store.upsert_nodes("Client", [("acme", {"name": "Acme"})])
    rows = [(f"p{i}", "acme", {"confidence": 1.0}) for i in range(1200)] + [("ghost", "acme", {})]
    assert store.upsert_edges("Person", "ACCOUNT_FOR", "Client", rows) == 1200
    assert store.upsert_edges("Person", "ACCOUNT_FOR", "Client", rows) == 1200
    assert store.rows("MATCH (p:Person) RETURN count(p)") == [[1200]]
    assert store.rows("MATCH ()-[r:ACCOUNT_FOR]->() RETURN count(r)") == [[1200]]
    store.set_embeddings({})
    with pytest.raises(ValueError):
        store.upsert_edges("Person", "NOPE", "Client", rows)
