import time
import uuid

import pytest
from fastapi.testclient import TestClient

from lattice.web.app import create_app


def _wait(client, org, job, tries=120):
    for _ in range(tries):
        j = client.get(f"/api/orgs/{org}/jobs/{job}").json()
        if j["status"] != "running":
            return j
        time.sleep(0.5)
    raise AssertionError("ingest job did not finish")


@pytest.fixture(scope="module")
def client():
    with TestClient(create_app("fake")) as c:
        yield c


@pytest.fixture(scope="module")
def org(client, world_dir):
    name = f"Web Test {uuid.uuid4().hex[:6]}"
    r = client.post("/api/orgs", json={"name": name, "description": "A test agency", "industry": "Agency"})
    assert r.status_code == 201, r.text
    slug = r.json()["org"]
    r = client.post(f"/api/orgs/{slug}/ingest", data={"path": str(world_dir)})
    assert r.status_code == 202, r.text
    j = _wait(client, slug, r.json()["job"])
    assert j["status"] == "done", j
    assert j["report"]["documents"] > 10
    yield slug
    client.delete(f"/api/orgs/{slug}")


def test_create_org_and_list(client, org):
    orgs = {o["org"]: o for o in client.get("/api/orgs").json()}
    assert orgs[org]["description"] == "A test agency" and orgs[org]["industry"] == "Agency"
    assert client.post("/api/orgs", json={"name": orgs[org]["name"]}).status_code == 409
    assert client.post("/api/orgs", json={"name": "  "}).status_code == 422
    assert "Web Test" in client.get("/").text


def test_stats_and_graph(client, org):
    s = client.get(f"/api/orgs/{org}/stats").json()
    assert s["nodes"]["Person"] >= 10 and s["total_edges"] > 50 and s["key_people"]
    assert "Org" not in s["nodes"]
    g = client.get(f"/api/orgs/{org}/graph").json()
    assert 0 < len(g["nodes"]) <= 400 and g["edges"]
    assert "Chunk" not in {n["label"] for n in g["nodes"]}
    ids = {n["id"] for n in g["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in g["edges"])
    only = client.get(f"/api/orgs/{org}/graph", params={"labels": "Client"}).json()
    assert {n["label"] for n in only["nodes"]} == {"Client"}
    capped = client.get(f"/api/orgs/{org}/graph", params={"limit": 5}).json()
    assert len(capped["nodes"]) == 5 and capped["capped"]


def test_node_detail_has_provenance(client, org):
    g = client.get(f"/api/orgs/{org}/graph", params={"labels": "Person"}).json()
    seen = []
    for n in g["nodes"][:8]:
        d = client.get(f"/api/orgs/{org}/node", params={"label": n["label"], "key": n["key"]}).json()
        seen += d["edges"]
        assert d["name"]
    assert any(e["quote"] for e in seen)
    assert client.get(f"/api/orgs/{org}/node", params={"label": "Person", "key": "nobody"}).status_code == 404


def test_ask_returns_paths_and_citations(client, org):
    q = "Who knows the most about the Acme client?"
    r = client.post(f"/api/orgs/{org}/ask", json={"question": q}).json()
    assert r["text"] and r["tool_calls"]
    assert r["paths"] or r["citations"]
    page = client.post(f"/ui/orgs/{org}/ask", data={"question": q})
    assert page.status_code == 200 and 'class="hl"' in page.text
    assert '<strong>' in page.text and 'id="cite-1"' in page.text and "Tools used and Cypher" in page.text
    assert "MATCH" in page.text and "Based on the graph" not in page.text


def test_depart_plan(client, org):
    people = client.get(f"/api/orgs/{org}/people").json()
    assert people
    plan = None
    for p in people:
        r = client.post(f"/api/orgs/{org}/depart", json={"name": p["name"]})
        if r.status_code == 200 and r.json()["payload"]["items"]:
            plan = r.json()
            break
    assert plan and plan["kind"] == "handoff_plan"
    assert client.post(f"/api/orgs/{org}/depart", json={"name": "zzzz nobody"}).status_code == 404
    page = client.post(f"/ui/orgs/{org}/depart", data={"name": plan["payload"]["person"]})
    assert page.status_code == 200 and "leaving orphans" in page.text and "Why at risk" in page.text
    assert set(plan["payload"]["bus_factor"]) == {"clients", "files", "commitments", "tasks"}
    assert all(i["risk"] for i in plan["payload"]["items"])


def test_pr_check_and_actions(client, org):
    r = client.post(f"/api/orgs/{org}/pr", json={"files": ["northwind/auth.py"]})
    assert r.status_code == 200 and r.json()["kind"] == "pr_review"
    assert client.post(f"/api/orgs/{org}/pr", json={"files": []}).status_code == 422
    assert any(a["kind"] == "pr_review" for a in client.get(f"/api/orgs/{org}/actions").json())
    assert client.get(f"/ui/orgs/{org}/actions").status_code == 200
    assert client.post(f"/ui/orgs/{org}/pr", data={"files": "northwind/auth.py"}).status_code == 200


def test_org_page_renders(client, org):
    html = client.get(f"/orgs/{org}").text
    assert "cytoscape" in html and "htmx" in html and 'id="cy"' in html
    assert client.get("/orgs/does_not_exist").status_code == 404
    assert client.get(f"/ui/orgs/{org}/stats").status_code == 200


def test_upload_zip_and_bad_path(client, org, world_dir, tmp_path):
    import zipfile
    z = tmp_path / "docs.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for p in sorted((world_dir / "docs").rglob("*"))[:3]:
            if p.is_file():
                zf.write(p, p.name)
    with open(z, "rb") as f:
        r = client.post(f"/api/orgs/{org}/ingest", files=[("files", ("docs.zip", f, "application/zip"))])
    assert r.status_code == 202
    j = _wait(client, org, r.json()["job"], 60)
    assert j["status"] == "done" and j["report"]["documents"] >= 1
    assert client.post(f"/api/orgs/{org}/ingest", data={"path": "/no/such/dir"}).status_code == 400
    assert client.post(f"/api/orgs/{org}/ingest").status_code == 400


def test_graph_hides_clutter_labels_by_default(client, org):
    g = client.get(f"/api/orgs/{org}/graph").json()
    assert not {"Chunk", "Document", "Task"} & {n["label"] for n in g["nodes"]}
    g = client.get(f"/api/orgs/{org}/graph", params={"labels": "Task,Document"}).json()
    assert {"Task", "Document"} & {n["label"] for n in g["nodes"]}
