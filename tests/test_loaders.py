import json

import pytest
from docx import Document
from pypdf import PdfWriter

from lattice.loaders import load_file, load_folder
from lattice.repo import analyze_repo, owners_for
from lattice.synth import generate


@pytest.fixture(scope="module")
def nw(tmp_path_factory):
    out = tmp_path_factory.mktemp("nw")
    return out, generate(out)


def test_folder_load_covers_all_docs(nw):
    out, truth = nw
    docs = load_folder(out)
    assert sorted(d.id for d in docs) == sorted("docs/" + k for k in truth["documents"])  # ground_truth + repo skipped
    kinds = {d.kind for d in docs}
    assert {"md", "txt", "csv", "chat", "eml"} <= kinds


def test_each_format(nw):
    out, _ = nw
    md = load_file(out / "docs/meetings/2026-09-22-acme-storefront-replan.md", out)
    assert md.title.startswith("Acme Storefront Replan") and "Decision: Move the storefront" in md.text
    sow = load_file(out / "docs/sows/acme-loyalty-app.txt", out)
    assert sow.kind == "txt" and "Account Manager: Raj Patel" in sow.text
    roster = load_file(out / "docs/roster.csv", out)
    assert len(roster.meta["rows"]) == 10 and roster.meta["rows"][0]["email"].endswith("@northwind.studio")
    chat = load_file(out / "docs/chat/eng-channel.json", out)
    assert chat.kind == "chat" and chat.meta["messages"][0]["from"] == "Tom Berg" and "tracker" in chat.text
    eml = load_file(next((out / "docs/emails").glob("2026-09-11*")), out)
    assert eml.title == "Re: Points expiry question" and "Commitment: Send revised timeline" in eml.text
    assert "pshah@northwind.studio" in eml.meta["cc"]


def test_pdf_and_docx(tmp_path):
    d = Document()
    d.add_heading("Vendor Agreement", 0)
    d.add_paragraph("Payment due in 30 days.")
    d.save(tmp_path / "a.docx")
    r = load_file(tmp_path / "a.docx", tmp_path)
    assert r.kind == "docx" and "Payment due" in r.text
    w = PdfWriter()
    w.add_blank_page(200, 200)
    with open(tmp_path / "b.pdf", "wb") as f:
        w.write(f)
    p = load_file(tmp_path / "b.pdf", tmp_path)
    assert p.kind == "pdf" and p.meta["pages"] == 1
    (tmp_path / "x.bin").write_bytes(b"\0")
    assert load_file(tmp_path / "x.bin", tmp_path) is None


def test_generic_json_not_chat(tmp_path):
    (tmp_path / "c.json").write_text(json.dumps({"a": 1}))
    assert load_file(tmp_path / "c.json", tmp_path).kind == "json"


def test_repo_analysis(nw):
    out, truth = nw
    facts = analyze_repo(out / "repo")
    by = {f.path: f for f in facts.files}
    gt = truth["repo"]
    assert set(by) == set(gt["files"])
    for p, imps in gt["imports"].items():
        assert sorted(by[p].imports) == sorted(imps), p
    for p, authors in gt["file_authors"].items():
        if p in by:
            got = {a.email: a.commits for a in by[p].authors}
            # alias identities (tberg@, wzhang@) are reported as-is; fold them back for comparison
            alias = {v: k for k, v in gt["git_alias_identities"].items()}
            folded: dict[str, int] = {}
            for e, c in got.items():
                folded[alias.get(e, e)] = folded.get(alias.get(e, e), 0) + c
            assert folded == authors, p
    assert by["northwind/loyalty/points.py"].owners == ["@raj-patel"]
    assert by["northwind/portal/api.py"].owners == ["@ana-ruiz", "@sam-okafor"]
    assert by["northwind/storefront/pricing.py"].owners == ["@ana-ruiz"]  # code owner is not the author
    assert by["northwind/db.py"].owners == ["@tomas-berg"]
    assert by["northwind/loyalty/points.py"].module == "northwind.loyalty.points"


def test_owner_rule_matching():
    rules = [("*", ["@a"]), ("*.md", ["@docs"]), ("/src/", ["@b"]), ("lib/x.py", ["@c"])]
    assert owners_for(rules, "README.md") == ["@docs"]
    assert owners_for(rules, "src/deep/f.py") == ["@b"]
    assert owners_for(rules, "pkg/lib/x.py") == ["@a"]
    assert owners_for(rules, "lib/x.py") == ["@c"]
