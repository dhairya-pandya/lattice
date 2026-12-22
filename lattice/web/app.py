"""Lattice web app: a thin HTMX UI over a JSON API (/api). Run with `lattice serve`."""
from __future__ import annotations

import re
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from pydantic import BaseModel, Field

from ..agent import Agent
from ..llm import get_provider
from ..ontology import NODE_LABELS, slugify
from ..store import Store, list_orgs
from ..tools import NAME, Tools

HERE = Path(__file__).parent
GRAPH_CAP = 400
HIDDEN_BY_DEFAULT = {"Chunk", "Org", "Document", "Task"}
LABEL_COLORS = {
    "Person": "#D7262E", "Team": "#7A4DA3", "Client": "#E8A300", "Project": "#2A6FDB",
    "Decision": "#1E9E5A", "Commitment": "#EF7A1A", "File": "#0F8C8C", "PR": "#C2338B",
    "Repo": "#8A5A2B", "Document": "#8C96A3", "Task": "#7E8F2A", "Action": "#18202E",
    "Chunk": "#B4BCC4", "Org": "#18202E",
}


def routes(paths) -> list[list[dict]]:
    """Chain edges into routes: [{'node':{...}, 'rel': str|None}] where rel is the edge leading to the next stop."""
    out: list[list[dict]] = []
    for p in paths or []:
        src, dst = p["src"], p["dst"]
        if out and out[-1][-1]["node"].get("key") == src.get("key") and out[-1][-1]["node"].get("label") == src.get("label"):
            out[-1][-1]["rel"] = p["rel"]
            out[-1].append({"node": dst, "rel": None})
        else:
            out.append([{"node": src, "rel": p["rel"]}, {"node": dst, "rel": None}])
    return out


def rich(text: str, cites: bool = True) -> Markup:
    """Escape, then render **bold**, paragraphs and [n] citation markers."""
    out = []
    for para in str(text or "").split("\n\n"):
        h = str(escape(para)).replace("\n", "<br>")
        h = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", h)
        if cites:
            h = re.sub(r"\[(\d{1,2})\]", r'<sup class="cite"><a href="#cite-\1">\1</a></sup>', h)
        out.append(f"<p class=\"answer\">{h}</p>")
    return Markup("".join(out))


class OrgIn(BaseModel):
    name: str
    description: str = ""
    industry: str = ""


class AskIn(BaseModel):
    question: str


class DepartIn(BaseModel):
    name: str


class PRIn(BaseModel):
    files: list[str] = Field(default_factory=list)


def _extract_zip(zf: Path, dest: Path):
    root = dest.resolve()
    with zipfile.ZipFile(zf) as z:
        for m in z.infolist():
            target = (dest / m.filename).resolve()
            if root != target and root not in target.parents:
                raise HTTPException(400, f"unsafe path in zip: {m.filename}")
        z.extractall(dest)


class Jobs:
    """In-memory ingest jobs; each runs in a daemon thread."""

    def __init__(self):
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()

    def start(self, org: str, path: Path, provider_name: str | None, cleanup: Path | None) -> str:
        jid = uuid.uuid4().hex[:10]
        self.jobs[jid] = {"id": jid, "org": org, "status": "running", "path": str(path), "report": None,
                          "error": None, "started": time.time()}

        def run():
            from ..ingest import ingest_folder
            try:
                rep = ingest_folder(org, path, get_provider(provider_name))
                self.jobs[jid].update(status="done", report=rep.model_dump())
            except Exception as e:  # shown in the UI
                self.jobs[jid].update(status="failed", error=f"{type(e).__name__}: {e}")
            finally:
                if cleanup:
                    shutil.rmtree(cleanup, ignore_errors=True)

        threading.Thread(target=run, daemon=True).start()
        return jid


def create_app(provider: str | None = None) -> FastAPI:
    app = FastAPI(title="Lattice", description="Company brain on FalkorDB")
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.globals["colors"] = LABEL_COLORS
    templates.env.filters["rich"] = rich
    templates.env.filters["routes"] = routes
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    stores: dict[str, Store] = {}
    jobs = Jobs()

    # ------------------------------------------------------------ helpers
    def store(org: str) -> Store:
        slug = slugify(org)
        if slug not in list_orgs():
            raise HTTPException(404, f"no such org: {org}")
        if slug not in stores:
            stores[slug] = Store(slug)
        return stores[slug]

    def agent(org: str) -> Agent:
        return Agent(store(org), get_provider(provider))

    def org_meta(org: str) -> dict:
        s = store(org)
        rows = s.rows("MATCH (o:Org) RETURN o.name, o.description, o.industry, o.created_at LIMIT 1")
        name, desc, ind, created = rows[0] if rows else (None, None, None, None)
        return {"org": s.org, "name": name or s.org, "description": desc or "", "industry": ind or "",
                "created_at": created or ""}

    def orgs_info() -> list[dict]:
        out = []
        for o in list_orgs():
            try:
                m = org_meta(o)
                try:
                    m["nodes"] = store(o).rows("MATCH (n) WHERE NOT n:Org RETURN count(n)")[0][0]
                except Exception:
                    m["nodes"] = None
                out.append(m)
            except Exception:
                out.append({"org": o, "name": o, "description": "", "industry": "", "created_at": ""})
        return out

    def create_org(body: OrgIn) -> dict:
        slug = slugify(body.name)
        if not slug:
            raise HTTPException(422, "organisation name is required")
        if slug in list_orgs():
            raise HTTPException(409, f"org {slug!r} already exists")
        s = Store(slug)
        s.upsert_node("Org", slug, {"name": body.name.strip(), "description": body.description.strip(),
                                    "industry": body.industry.strip(),
                                    "created_at": datetime.now(timezone.utc).isoformat()})
        stores[slug] = s
        return org_meta(slug)

    def stats(org: str) -> dict:
        s = store(org)
        nodes = {r[0]: r[1] for r in s.rows("MATCH (n) RETURN labels(n)[0], count(n)")}
        edges = {r[0]: r[1] for r in s.rows("MATCH ()-[r]->() RETURN type(r), count(r)")}
        nodes.pop("Org", None)
        try:
            people = Tools(s).key_people(8)["results"]
        except Exception:
            people = []
        return {"nodes": dict(sorted(nodes.items(), key=lambda kv: -kv[1])),
                "edges": dict(sorted(edges.items(), key=lambda kv: -kv[1])),
                "total_nodes": sum(nodes.values()), "total_edges": sum(edges.values()), "key_people": people}

    def graph(org: str, labels: list[str] | None, limit: int) -> dict:
        s = store(org)
        want = [l for l in (labels or sorted(NODE_LABELS - HIDDEN_BY_DEFAULT)) if l in NODE_LABELS]
        limit = max(1, min(limit, GRAPH_CAP))
        rows = s.rows("MATCH (n) WHERE any(l IN labels(n) WHERE l IN $labels) OPTIONAL MATCH (n)-[r]-() "
                      f"WITH n, count(r) AS deg RETURN id(n), labels(n)[0], n.key, {NAME.format(v='n')}, deg "
                      "ORDER BY deg DESC LIMIT $lim", {"labels": want, "lim": limit})
        ids = [r[0] for r in rows]
        total = s.rows("MATCH (n) WHERE any(l IN labels(n) WHERE l IN $labels) RETURN count(n)",
                       {"labels": want})[0][0]
        erows = s.rows("MATCH (a)-[r]->(b) WHERE id(a) IN $ids AND id(b) IN $ids "
                       "RETURN labels(a)[0], a.key, type(r), labels(b)[0], b.key, r.confidence",
                       {"ids": ids}) if ids else []
        nodes = [{"id": f"{r[1]}|{r[2]}", "label": r[1], "key": r[2], "name": str(r[3])[:60], "degree": r[4]}
                 for r in rows]
        edges = [{"id": f"{e[0]}|{e[1]}|{e[2]}|{e[3]}|{e[4]}", "source": f"{e[0]}|{e[1]}", "target": f"{e[3]}|{e[4]}",
                  "rel": e[2], "confidence": e[5]} for e in erows]
        return {"nodes": nodes, "edges": edges, "total": total, "capped": total > len(nodes), "labels": want,
                "colors": LABEL_COLORS}

    def node_detail(org: str, label: str, key: str) -> dict:
        s = store(org)
        if label not in NODE_LABELS:
            raise HTTPException(422, "unknown label")
        rows = s.rows(f"MATCH (n:{label} {{key: $k}}) RETURN properties(n)", {"k": key})
        if not rows:
            raise HTTPException(404, "no such node")
        props = {k: v for k, v in rows[0][0].items() if k != "embedding"}
        name = next((props[k] for k in ("name", "title", "summary", "path") if props.get(k)), key)
        edges = []
        for direction, q in (("out", f"MATCH (n:{label} {{key: $k}})-[r]->(m) RETURN type(r), labels(m)[0], m.key, "
                                      f"{NAME.format(v='m')}, properties(r) LIMIT 80"),
                             ("in", f"MATCH (n:{label} {{key: $k}})<-[r]-(m) RETURN type(r), labels(m)[0], m.key, "
                                    f"{NAME.format(v='m')}, properties(r) LIMIT 80")):
            for rel, ml, mk, mn, rp in s.rows(q, {"k": key}):
                edges.append({"direction": direction, "rel": rel, "other": {"label": ml, "key": mk, "name": str(mn)[:80]},
                              "source": rp.get("source"), "quote": rp.get("quote"),
                              "confidence": rp.get("confidence")})
        return {"label": label, "key": key, "name": str(name), "properties": props, "edges": edges}

    def people(org: str) -> list[dict]:
        return [{"key": r[0], "name": r[1], "role": r[2]} for r in store(org).rows(
            "MATCH (p:Person) RETURN p.key, p.name, p.role ORDER BY p.name")]

    def start_ingest(org: str, files: list[UploadFile], path: str) -> str:
        s = store(org)
        tmp: Path | None = None
        if path.strip():
            target = Path(path.strip()).expanduser()
            if not target.exists():
                raise HTTPException(400, f"path does not exist: {target}")
            if target.is_file():
                tmp = Path(tempfile.mkdtemp(prefix="lattice_"))
                shutil.copy(target, tmp / target.name)
                target = tmp
        else:
            files = [f for f in files if f.filename]
            if not files:
                raise HTTPException(400, "upload files or give a folder path")
            tmp = target = Path(tempfile.mkdtemp(prefix="lattice_"))
            for f in files:
                name = Path(f.filename).name
                dest = target / name
                dest.write_bytes(f.file.read())
                if name.lower().endswith(".zip"):
                    try:
                        _extract_zip(dest, target / (Path(name).stem or "zip"))
                    finally:
                        dest.unlink(missing_ok=True)
        return jobs.start(s.org, target, provider, tmp)

    def job_or_404(jid: str) -> dict:
        if jid not in jobs.jobs:
            raise HTTPException(404, "no such job")
        return jobs.jobs[jid]

    # ------------------------------------------------------------ JSON API
    @app.get("/api/health")
    def api_health():
        return {"ok": True, "orgs": len(list_orgs()), "provider": provider or "env"}

    @app.get("/api/orgs")
    def api_orgs():
        return orgs_info()

    @app.post("/api/orgs", status_code=201)
    def api_create_org(body: OrgIn):
        return create_org(body)

    @app.get("/api/orgs/{org}")
    def api_org(org: str):
        return {**org_meta(org), "stats": stats(org)}

    @app.delete("/api/orgs/{org}")
    def api_delete_org(org: str):
        s = store(org)
        s.delete()
        stores.pop(s.org, None)
        return {"deleted": s.org}

    @app.get("/api/orgs/{org}/stats")
    def api_stats(org: str):
        return stats(org)

    @app.get("/api/orgs/{org}/graph")
    def api_graph(org: str, labels: str = "", limit: int = GRAPH_CAP):
        return graph(org, [l for l in labels.split(",") if l] or None, limit)

    @app.get("/api/orgs/{org}/node")
    def api_node(org: str, label: str, key: str):
        return node_detail(org, label, key)

    @app.get("/api/orgs/{org}/people")
    def api_people(org: str):
        return people(org)

    @app.post("/api/orgs/{org}/ingest", status_code=202)
    def api_ingest(org: str, files: list[UploadFile] = File(default=[]), path: str = Form("")):
        return {"job": start_ingest(org, files, path)}

    @app.get("/api/orgs/{org}/jobs/{jid}")
    def api_job(org: str, jid: str):
        return job_or_404(jid)

    @app.post("/api/orgs/{org}/ask")
    def api_ask(org: str, body: AskIn):
        return agent(org).ask(body.question).model_dump()

    @app.post("/api/orgs/{org}/depart")
    def api_depart(org: str, body: DepartIn):
        act = agent(org).departure(body.name)
        if act is None:
            raise HTTPException(404, f"no person matches {body.name!r}")
        return act.model_dump()

    @app.post("/api/orgs/{org}/pr")
    def api_pr(org: str, body: PRIn):
        files = [f.strip() for f in body.files if f.strip()]
        if not files:
            raise HTTPException(422, "give at least one file")
        return agent(org).review_pr(files).model_dump()

    @app.get("/api/orgs/{org}/actions")
    def api_actions(org: str, kind: str | None = None):
        return [a.model_dump() for a in agent(org).list_actions(kind)]

    # ------------------------------------------------------------ pages
    def page(request: Request, name: str, **ctx):
        return templates.TemplateResponse(request, name, ctx)

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        return page(request, "home.html", orgs=orgs_info())

    @app.post("/ui/orgs")
    def ui_create_org(name: str = Form(""), description: str = Form(""), industry: str = Form("")):
        meta = create_org(OrgIn(name=name, description=description, industry=industry))
        return RedirectResponse(f"/orgs/{meta['org']}", status_code=303)

    @app.get("/orgs/{org}", response_class=HTMLResponse)
    def org_page(request: Request, org: str):
        meta = org_meta(org)
        return page(request, "org.html", meta=meta, labels=sorted(NODE_LABELS - {"Org"}),
                    default_off=sorted(HIDDEN_BY_DEFAULT), people=people(org))

    # HTMX fragments
    @app.get("/ui/orgs/{org}/stats", response_class=HTMLResponse)
    def ui_stats(request: Request, org: str):
        return page(request, "_stats.html", s=stats(org))

    @app.post("/ui/orgs/{org}/ask", response_class=HTMLResponse)
    def ui_ask(request: Request, org: str, question: str = Form("")):
        if not question.strip():
            return HTMLResponse('<p class="muted">Type a question first, then press Ask.</p>')
        return page(request, "_ask.html", a=agent(org).ask(question), q=question)

    @app.post("/ui/orgs/{org}/depart", response_class=HTMLResponse)
    def ui_depart(request: Request, org: str, name: str = Form("")):
        act = agent(org).departure(name)
        if act is None:
            return HTMLResponse(f'<p class="err">No person matches “{escape(name)}”. Pick someone from the list.</p>')
        return page(request, "_depart.html", act=act)

    @app.post("/ui/orgs/{org}/pr", response_class=HTMLResponse)
    def ui_pr(request: Request, org: str, files: str = Form("")):
        fl = [f.strip() for f in files.replace(",", "\n").splitlines() if f.strip()]
        if not fl:
            return HTMLResponse('<p class="muted">List the changed files, one per line.</p>')
        return page(request, "_pr.html", act=agent(org).review_pr(fl))

    @app.get("/ui/orgs/{org}/actions", response_class=HTMLResponse)
    def ui_actions(request: Request, org: str):
        return page(request, "_actions.html", actions=agent(org).list_actions())

    @app.post("/ui/orgs/{org}/ingest", response_class=HTMLResponse)
    def ui_ingest(request: Request, org: str, files: list[UploadFile] = File(default=[]), path: str = Form("")):
        try:
            jid = start_ingest(org, files, path)
        except HTTPException as e:
            return HTMLResponse(f'<p class="err">{escape(e.detail)}</p>')
        return page(request, "_job.html", job=jobs.jobs[jid], org=slugify(org))

    @app.get("/ui/orgs/{org}/jobs/{jid}", response_class=HTMLResponse)
    def ui_job(request: Request, org: str, jid: str):
        job = job_or_404(jid)
        resp = page(request, "_job.html", job=job, org=slugify(org))
        if job["status"] != "running":
            resp.headers["HX-Trigger"] = "ingested"
        return resp

    @app.exception_handler(HTTPException)
    async def http_err(request: Request, exc: HTTPException):
        if request.url.path.startswith("/ui/") and request.headers.get("HX-Request"):
            return HTMLResponse(f'<p class="err">{escape(exc.detail)}</p>')
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    return app


def main(host: str = "127.0.0.1", port: int = 8000, provider: str | None = None):
    import uvicorn
    uvicorn.run(create_app(provider), host=host, port=port)
