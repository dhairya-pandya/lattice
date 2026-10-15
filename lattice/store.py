"""FalkorDB store: one graph per org, idempotent MERGE upserts with provenance."""
from __future__ import annotations

import os
from datetime import datetime, timezone

import redis
from falkordb import FalkorDB

from .ontology import EDGE_TYPES, NODE_LABELS, Provenance, slugify

PREFIX = "org_"
DEFAULT_URL = "redis://localhost:6379"


def connect(url: str | None = None) -> FalkorDB:
    url = url or os.environ.get("FALKORDB_URL", DEFAULT_URL)
    # Do NOT use FalkorDB.from_url(): it builds a throwaway redis.Redis, keeps only its connection pool,
    # and redis-py >= 8 closes that pool when the throwaway client is garbage collected. A GC run in the
    # middle of a large reply then nulls the parser buffer ('NoneType' has no attribute 'readline').
    # Build the pool ourselves so nothing owns-and-closes it. RESP2 is what the falkordb client expects.
    pool = redis.ConnectionPool.from_url(url, protocol=2, decode_responses=True)
    db = FalkorDB(connection_pool=pool)
    try:
        db.connection.ping()
    except Exception as e:  # redis.ConnectionError
        raise RuntimeError(
            f"Cannot reach FalkorDB at {url}. Start it with `make up` "
            "(container lattice-falkordb)."
        ) from e
    return db


def list_orgs(url: str | None = None) -> list[str]:
    return sorted(g[len(PREFIX):] for g in connect(url).list_graphs() if g.startswith(PREFIX))


class Store:
    def __init__(self, org: str, url: str | None = None):
        self.org = slugify(org)
        self.db = connect(url)
        self.graph = self.db.select_graph(PREFIX + self.org)

    def query(self, cypher: str, params: dict | None = None):
        return self.graph.query(cypher, params or {})

    def rows(self, cypher: str, params: dict | None = None) -> list[list]:
        return self.query(cypher, params).result_set

    def upsert_node(self, label: str, key: str, props: dict | None = None):
        if label not in NODE_LABELS:
            raise ValueError(f"unknown label {label}")
        self.query(f"MERGE (n:{label} {{key: $key}}) SET n += $props",
                   {"key": key, "props": props or {}})

    def upsert_edge(self, src: tuple[str, str], rel: str, dst: tuple[str, str],
                    props: dict | None = None, prov: Provenance | None = None) -> bool:
        """MERGE rel between two existing nodes given as (label, key). Returns False if an endpoint is missing."""
        if rel not in EDGE_TYPES:
            raise ValueError(f"unknown edge type {rel}")
        for lbl, _ in (src, dst):
            if lbl not in NODE_LABELS:
                raise ValueError(f"unknown label {lbl}")
        p = dict(props or {})
        if prov:
            p.update(source=prov.source, quote=prov.quote, confidence=prov.confidence,
                     observed_at=prov.observed_at or datetime.now(timezone.utc).isoformat())
        res = self.query(
            f"MATCH (a:{src[0]} {{key: $ak}}), (b:{dst[0]} {{key: $bk}}) "
            f"MERGE (a)-[r:{rel}]->(b) SET r += $props RETURN count(r)",
            {"ak": src[1], "bk": dst[1], "props": p})
        return bool(res.result_set and res.result_set[0][0])

    BATCH = 500

    def upsert_nodes(self, label: str, rows: list[tuple[str, dict]]):
        """Batched MERGE of many nodes of one label: rows = [(key, props)]. Idempotent like upsert_node."""
        if label not in NODE_LABELS:
            raise ValueError(f"unknown label {label}")
        for i in range(0, len(rows), self.BATCH):
            batch = [{"key": k, "props": p} for k, p in rows[i:i + self.BATCH]]
            self.query(f"UNWIND $rows AS row MERGE (n:{label} {{key: row.key}}) SET n += row.props", {"rows": batch})

    def upsert_edges(self, src_label: str, rel: str, dst_label: str,
                     rows: list[tuple[str, str, dict]]) -> int:
        """Batched MERGE of many edges of one (src label, rel, dst label): rows = [(src key, dst key, props)].
        Returns how many rows had both endpoints (rows with a missing endpoint are skipped, as upsert_edge does)."""
        if rel not in EDGE_TYPES:
            raise ValueError(f"unknown edge type {rel}")
        for lbl in (src_label, dst_label):
            if lbl not in NODE_LABELS:
                raise ValueError(f"unknown label {lbl}")
        done = 0
        for i in range(0, len(rows), self.BATCH):
            batch = [{"a": a, "b": b, "props": p} for a, b, p in rows[i:i + self.BATCH]]
            res = self.query(
                f"UNWIND $rows AS row MATCH (a:{src_label} {{key: row.a}}), (b:{dst_label} {{key: row.b}}) "
                f"MERGE (a)-[r:{rel}]->(b) SET r += row.props RETURN count(r)", {"rows": batch})
            done += res.result_set[0][0] if res.result_set else 0
        return done

    @staticmethod
    def edge_props(props: dict | None, prov: Provenance | None) -> dict:
        p = dict(props or {})
        if prov:
            p.update(source=prov.source, quote=prov.quote, confidence=prov.confidence,
                     observed_at=prov.observed_at or datetime.now(timezone.utc).isoformat())
        return p

    def set_embeddings(self, vectors: dict[str, list[float]]):
        items = list(vectors.items())
        for i in range(0, len(items), 200):
            batch = [{"k": k, "v": v} for k, v in items[i:i + 200]]
            self.query("UNWIND $rows AS row MATCH (c:Chunk {key: row.k}) SET c.embedding = vecf32(row.v)",
                       {"rows": batch})

    def ensure_indexes(self, embedding_dim: int | None = None):
        """Range index on key per label; full-text on names. Vector index on Chunk.embedding if dim given."""
        for lbl in NODE_LABELS:
            self._try(lambda l=lbl: self.graph.create_node_range_index(l, "key"))
        for lbl, prop in [("Person", "name"), ("Client", "name"), ("Project", "name"), ("Chunk", "text")]:
            self._try(lambda l=lbl, p=prop: self.graph.create_node_fulltext_index(l, p))
        if embedding_dim:
            self._try(lambda: self.graph.create_node_vector_index(
                "Chunk", "embedding", dim=embedding_dim, similarity_function="cosine"))

    @staticmethod
    def _try(fn):
        try:
            fn()
        except Exception as e:
            if "already indexed" not in str(e).lower():
                raise

    def delete(self):
        try:
            self.graph.delete()
        except Exception:
            pass  # graph did not exist
