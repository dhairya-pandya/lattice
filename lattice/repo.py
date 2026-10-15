"""Git repo -> structured facts (files, imports, authorship, CODEOWNERS). No LLM."""
from __future__ import annotations

import ast
import fnmatch
import subprocess
from pathlib import Path

from pydantic import BaseModel, Field

SENTINEL = "\x1e"


class AuthorStat(BaseModel):
    email: str
    name: str
    commits: int


class FileFacts(BaseModel):
    path: str
    module: str
    imports: list[str] = Field(default_factory=list)       # repo file paths
    authors: list[AuthorStat] = Field(default_factory=list)  # most commits first
    owners: list[str] = Field(default_factory=list)         # CODEOWNERS handles
    trivial: bool = False                                   # empty or docstring-only


class RepoFacts(BaseModel):
    name: str
    files: list[FileFacts]
    codeowners: list[tuple[str, list[str]]] = Field(default_factory=list)  # (pattern, owners)


def module_name(path: str) -> str:
    m = path[:-3].replace("/", ".")
    return m[: -len(".__init__")] if m.endswith(".__init__") else m


def is_trivial(source: str) -> bool:
    """True for files with no code: empty, comments only, or just a docstring."""
    try:
        body = ast.parse(source).body
    except SyntaxError:
        return False
    return all(isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)
               for n in body)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def parse_codeowners(text: str) -> list[tuple[str, list[str]]]:
    rules = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            pat, *owners = line.split()
            rules.append((pat, owners))
    return rules


def _matches(pattern: str, path: str) -> bool:
    if pattern == "*":
        return True
    anchored = pattern.startswith("/")
    pat = pattern.lstrip("/")
    if pat.endswith("/"):
        d = pat.rstrip("/")
        return path.startswith(d + "/") if anchored else (path.startswith(d + "/") or f"/{d}/" in f"/{path}")
    if anchored or "/" in pat:
        return fnmatch.fnmatch(path, pat) or path.startswith(pat + "/")
    return fnmatch.fnmatch(path.rsplit("/", 1)[-1], pat)


def owners_for(rules: list[tuple[str, list[str]]], path: str) -> list[str]:
    result: list[str] = []
    for pat, owners in rules:  # last matching rule wins
        if _matches(pat, path):
            result = owners
    return result


def resolve_imports(source: str, path: str, modules: dict[str, str]) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    pkg = module_name(path) if path.endswith("__init__.py") else module_name(path).rpartition(".")[0]
    found: list[str] = []

    def add(mod: str):
        p = modules.get(mod)
        if p and p != path and p not in found:
            found.append(p)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                add(a.name)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = pkg.split(".") if pkg else []
                parts = parts[: len(parts) - (node.level - 1)] if node.level > 1 else parts
                base = ".".join(parts + ([node.module] if node.module else []))
            for a in node.names:
                if f"{base}.{a.name}" in modules:
                    add(f"{base}.{a.name}")
                else:
                    add(base)
    return found


def authorship(repo: Path) -> dict[str, dict[str, AuthorStat]]:
    """path -> email -> AuthorStat, counting commits that touch the path (renames follow new path)."""
    out = _git(repo, "log", "--no-merges", "--numstat", "--no-renames",
               f"--format={SENTINEL}%ae{SENTINEL}%an")
    stats: dict[str, dict[str, AuthorStat]] = {}
    mail = name = ""
    for line in out.split("\n"):
        if line.startswith(SENTINEL):
            _, mail, name = line.split(SENTINEL)
        elif line.strip():
            parts = line.split("\t")
            if len(parts) == 3:
                s = stats.setdefault(parts[2], {}).setdefault(mail.lower(), AuthorStat(email=mail.lower(), name=name, commits=0))
                s.commits += 1
    return stats


def analyze_repo(path: str | Path, name: str | None = None) -> RepoFacts:
    repo = Path(path).resolve()
    tracked = [f for f in _git(repo, "ls-files").splitlines() if f]
    py = sorted(f for f in tracked if f.endswith(".py"))
    modules = {module_name(f): f for f in py}
    co_file = next((c for c in ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS") if c in tracked), None)
    rules = parse_codeowners((repo / co_file).read_text()) if co_file else []
    auth = authorship(repo)
    files = []
    for f in py:
        stats = sorted(auth.get(f, {}).values(), key=lambda s: (-s.commits, s.email))
        src = (repo / f).read_text()
        files.append(FileFacts(path=f, module=module_name(f), trivial=is_trivial(src),
                               imports=resolve_imports(src, f, modules),
                               authors=stats, owners=owners_for(rules, f)))
    return RepoFacts(name=name or repo.name, files=files, codeowners=rules)
