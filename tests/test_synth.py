import json
import subprocess

import pytest

from lattice.synth import generate


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    out = tmp_path_factory.mktemp("nw")
    return out, generate(out)


def test_layout_and_size(synth):
    out, truth = synth
    assert (out / "ground_truth.json").exists()
    assert 35 <= len(truth["documents"]) <= 45
    for rel in truth["documents"]:
        assert (out / "docs" / rel).is_file()
    assert {"Engineering", "Account Management"} <= set(truth["teams"])
    assert 8 <= len(truth["people"]) <= 12 and len(truth["clients"]) == 4 and len(truth["projects"]) == 5
    assert json.loads((out / "ground_truth.json").read_text())["company"] == "Northwind Studio"


def test_deterministic(synth, tmp_path):
    out, _ = synth
    generate(tmp_path)
    for rel in ["docs/roster.csv", "docs/meetings/2026-09-22-acme-storefront-replan.md", "ground_truth.json"]:
        assert (out / rel).read_text() == (tmp_path / rel).read_text()
    git = lambda p: subprocess.run(["git", "-C", str(p / "repo"), "log", "--format=%H"], capture_output=True, text=True).stdout
    assert git(out) == git(tmp_path)


def test_repo_history_and_codeowners(synth):
    out, truth = synth
    log = subprocess.run(["git", "-C", str(out / "repo"), "log", "--format=%ae"], capture_output=True, text=True).stdout.split()
    assert len(set(log)) >= 6 and len(log) > 50
    assert "tberg@northwind.studio" in log  # alias identity
    assert (out / "repo/CODEOWNERS").read_text().count("@") >= 6
    # imports in ground truth exist as real import statements
    for path, imps in truth["repo"]["imports"].items():
        src = (out / "repo" / path).read_text()
        for imp in imps:
            leaf = imp[:-3].split("/")[-1]
            assert f"import {leaf}" in src


def test_departure_star_and_contradiction(synth):
    _, truth = synth
    d = truth["departure_demo"]
    assert set(d["sole_account_manager_of"]) == {"Acme Retail", "Helio Health"}
    assert len(d["sole_author_files"]) >= 3 and len(d["open_commitments"]) >= 4
    for f in d["sole_author_files"]:
        assert list(truth["repo"]["file_authors"][f]) == [d["person_email"]]
    older, newer = truth["contradictions"][0]["older"], truth["contradictions"][0]["newer"]
    dec = {x["id"]: x for x in truth["decisions"]}
    assert dec[older]["subject"] == dec[newer]["subject"] and dec[older]["date"] < dec[newer]["date"]
    assert any(len(p["aliases"]) >= 3 for p in truth["people"])


def test_messy_mode_is_prose_with_same_truth(synth, tmp_path):
    import random
    import re
    from lattice import synth as S
    _, tc = synth
    messy = tmp_path / "m"
    tm = generate(messy, messy=True)
    assert tm["messy"] and not tc["messy"]
    assert tc["decisions"] == tm["decisions"] and tc["commitments"] == tm["commitments"]   # same world, same truth
    assert len(tm["documents"]) == len(tc["documents"])
    text = "\n".join(p.read_text() for p in (messy / "docs").rglob("*.md"))
    assert not re.search(r"^(Decision|Subject|Rationale|Owner|Commitment): ", text, re.M)
    assert "We agreed to move to Next.js" in text
    assert (messy / "docs/roster.csv").read_text().startswith("Full Name,")
    again = tmp_path / "m2"
    S.gen_docs_messy(again, random.Random(S.SEED + 1))   # docs only: no need to rebuild the git repo
    assert (messy / "docs/decision_log.md").read_text() == (again / "docs/decision_log.md").read_text()
