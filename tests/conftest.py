import os
import uuid

import pytest
from falkordb import FalkorDB


def _client():
    url = os.environ.get("FALKORDB_URL", "redis://localhost:6379")
    return FalkorDB.from_url(url)


@pytest.fixture
def graph():
    """A uniquely named throwaway graph, deleted after the test."""
    db = _client()
    g = db.select_graph(f"test_{uuid.uuid4().hex[:10]}")
    yield g
    try:
        g.delete()
    except Exception:
        pass


@pytest.fixture(scope="session")
def world_dir(tmp_path_factory):
    from lattice import synth
    out = tmp_path_factory.mktemp("world")
    synth.generate(out)
    return out


@pytest.fixture(scope="session")
def world(world_dir):
    """Synth agency ingested once with the fake provider: (ground truth, report, store)."""
    import json
    from lattice.ingest import ingest_folder
    from lattice.llm.fake import FakeProvider
    from lattice.store import Store
    org = f"t{uuid.uuid4().hex[:8]}"
    report = ingest_folder(org, world_dir, FakeProvider())
    store = Store(org)
    yield json.loads((world_dir / "ground_truth.json").read_text()), report, store
    store.delete()
