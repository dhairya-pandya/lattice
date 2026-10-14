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
