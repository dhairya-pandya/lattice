"""Entity resolution. People are merged by email, explicit aliases, handle patterns and fuzzy names;
ambiguous candidates are recorded, never guessed."""
from __future__ import annotations

from collections import Counter

from rapidfuzz import fuzz

from .ontology import key_prop, node_key, normalize

FUZZY = 90
FUZZY_LABELS = {"Client", "Project", "Team"}   # other labels (tasks, decisions...) only merge on exact text


def _toks(name: str) -> list[str]:
    return [t.strip(".") for t in normalize(name).split() if t.strip(".")]


def _first_ok(a: str, b: str) -> bool:
    if a == b or (len(a) == 1 and b.startswith(a)) or (len(b) == 1 and a.startswith(b)):
        return True
    return min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a))


def _last_ok(a: str, b: str) -> bool:
    return a == b or (len(a) == 1 and b.startswith(a)) or (len(b) == 1 and a.startswith(b))


def names_compatible(a: str, b: str) -> bool:
    """Two full names plausibly denote the same person (Tom Berg / Tomas Berg, Wei Z. / Wei Zhang)."""
    ta, tb = _toks(a), _toks(b)
    if len(ta) < 2 or len(tb) < 2:
        return False
    if fuzz.ratio(normalize(a), normalize(b)) >= FUZZY:
        return True
    return _first_ok(ta[0], tb[0]) and _last_ok(ta[-1], tb[-1])


def _is_full(name: str) -> bool:
    return len(_toks(name)) >= 2


class Cluster:
    def __init__(self):
        self.names: Counter[str] = Counter()
        self.emails: Counter[str] = Counter()

    def absorb(self, other: "Cluster"):
        self.names += other.names
        self.emails += other.emails

    def full_names(self) -> list[str]:
        return [n for n in self.names if _is_full(n)]

    def canonical_name(self) -> str:
        pool = self.full_names() or list(self.names)
        return max(pool, key=lambda n: (len(_toks(n)) > 1, self.names[n], len(n), n)) if pool else ""

    def canonical_email(self) -> str:
        if not self.emails:
            return ""
        t = _toks(self.canonical_name())
        want = f"{t[0]}.{t[-1]}" if len(t) > 1 else ""
        return max(self.emails, key=lambda e: (e.split("@")[0] == want, self.emails[e], -len(e), e))

    def handles(self) -> set[str]:
        """Strings that may stand for this person: first names, local parts, initial+last, etc."""
        out = {e.split("@")[0] for e in self.emails}
        for n in self.full_names():
            t = _toks(n)
            f, l = t[0], t[-1]
            if len(l) > 1:
                out |= {f"{f}{l}", f"{f}.{l}", f"{f}_{l}", f"{f[0]}{l}", f"{f[0]}.{l}", l}
            out.add(f)
        return out


class Resolution:
    def __init__(self):
        self.people: dict[str, dict] = {}     # key -> {name, email, aliases, emails}
        self.key_map: dict[str, str] = {}     # normalized name/email/alias -> person key
        self.ambiguous: list[dict] = []
        self.merges: list[tuple[str, str]] = []  # (alias, canonical key)
        self.entity_map: dict[tuple[str, str], str] = {}  # (label, normalized name) -> canonical name

    def person_key(self, name: str = "", email: str = "") -> str:
        for s in (email, name):
            if s and normalize(s) in self.key_map:
                return self.key_map[normalize(s)]
        return node_key("Person", {"name": name or email, "email": email})

    def key(self, label: str, name: str, email: str = "") -> str:
        if label == "Person":
            return self.person_key(name, email)
        canon = self.entity_map.get((label, normalize(name)), name)
        return node_key(label, {key_prop(label): canon})


class Resolver:
    def __init__(self):
        self.mentions: list[tuple[str, str, list[str]]] = []   # (name, email, aliases)
        self.entities: dict[str, Counter] = {l: Counter() for l in FUZZY_LABELS}
        self.all_entities: dict[tuple[str, str], str] = {}

    def add_person(self, name: str = "", email: str = "", aliases: list[str] | None = None):
        if name.strip() or email.strip():
            self.mentions.append((name.strip(), email.strip().lower(), list(aliases or [])))

    def add_entity(self, label: str, name: str):
        if label in FUZZY_LABELS and name.strip():
            self.entities[label][name.strip()] += 1

    # ------------------------------------------------------------------ people
    def _union_clusters(self) -> list[Cluster]:
        parent: dict[str, str] = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            parent[find(a)] = find(b)

        raw: dict[str, Cluster] = {}
        short: list[str] = []
        for name, email, aliases in self.mentions:
            ids = [f"e:{email}"] if email else []
            ids += [f"e:{a.lower()}" for a in aliases if "@" in a]
            if _is_full(name):
                ids.append(f"n:{normalize(name)}")
            ids += [f"n:{normalize(a)}" for a in aliases if "@" not in a and _is_full(a)]
            if not ids:
                short += [name] + [a for a in aliases if "@" not in a]
                continue
            for i in ids[1:]:
                union(ids[0], i)
            find(ids[0])
        comps: dict[str, Cluster] = {}
        for name, email, aliases in self.mentions:
            ids = ([f"e:{email}"] if email else []) + [f"e:{a.lower()}" for a in aliases if "@" in a]
            if _is_full(name):
                ids.append(f"n:{normalize(name)}")
            ids += [f"n:{normalize(a)}" for a in aliases if "@" not in a and _is_full(a)]
            if not ids:
                continue
            c = comps.setdefault(find(ids[0]), Cluster())
            if name:
                c.names[name] += 1
            for a in aliases:
                if "@" not in a:
                    c.names[a] += 0 if a in c.names else 1
            for e in [email] + [a.lower() for a in aliases if "@" in a]:
                if e:
                    c.emails[e] += 1
        self._short = short
        return list(comps.values())

    @staticmethod
    def _both_corporate_distinct(a: Cluster, b: Cluster) -> bool:
        """Different first.last style addresses on one domain: treat as different people."""
        def styled(c):
            return {e for e in c.emails if "." in e.split("@")[0]}
        for x in styled(a):
            for y in styled(b):
                if x != y and x.split("@")[1] == y.split("@")[1]:
                    return True
        return False

    def _merge_fuzzy(self, clusters: list[Cluster], res: Resolution) -> list[Cluster]:
        changed = True
        while changed:
            changed = False
            for i, a in enumerate(clusters):
                partners = [j for j, b in enumerate(clusters) if j != i and not self._both_corporate_distinct(a, b)
                            and any(names_compatible(x, y) for x in a.full_names() for y in b.full_names())]
                if len(partners) == 1:
                    j = partners[0]
                    res.merges.append((a.canonical_name(), clusters[j].canonical_name()))
                    clusters[j].absorb(a)
                    clusters.pop(i)
                    changed = True
                    break
                if len(partners) > 1 and not any(r.get("name") == a.canonical_name() for r in res.ambiguous):
                    res.ambiguous.append({"name": a.canonical_name(),
                                          "candidates": [clusters[j].canonical_name() for j in partners]})
        return clusters

    @staticmethod
    def _candidates(name: str, clusters: list[Cluster]) -> list[Cluster]:
        n = normalize(name)
        t = _toks(name)
        out = []
        for c in clusters:
            if n in {normalize(x) for x in c.names} or n in c.emails or any(names_compatible(name, x) for x in c.full_names()):
                out.append(c)
                continue
            if len(t) == 1 and (n in c.handles() or any(_first_ok(t[0], _toks(x)[0]) and min(len(t[0]), 3) >= 3
                                                        for x in c.full_names())):
                out.append(c)
        return out

    def resolve(self) -> Resolution:
        res = Resolution()
        clusters = self._merge_fuzzy(self._union_clusters(), res)
        for name in dict.fromkeys(self._short):
            if not normalize(name):
                continue
            cands = self._candidates(name, clusters)
            if len(cands) == 1:
                cands[0].names[name] += 1
            elif len(cands) > 1:
                res.ambiguous.append({"name": name, "candidates": [c.canonical_name() for c in cands]})
                single = Cluster()
                single.names[name] += 1
                clusters.append(single)
            else:
                single = Cluster()
                single.names[name] += 1
                clusters.append(single)
        for c in clusters:
            name, email = c.canonical_name(), c.canonical_email()
            key = node_key("Person", {"name": name, "email": email})
            if key in res.people:  # same normalized identity from distinct clusters
                continue
            aliases = sorted({x for x in c.names if normalize(x) != normalize(name)} |
                             {e for e in c.emails if e != email}, key=str.lower)
            res.people[key] = {"name": name, "email": email, "aliases": aliases}
            for s in [name, email, *aliases]:
                if s and normalize(s):
                    res.key_map.setdefault(normalize(s), key)
            for s in c.names:
                res.key_map.setdefault(normalize(s), key)
        for label, counts in self.entities.items():
            canon: dict[str, str] = {}
            for n, _ in sorted(counts.items(), key=lambda kv: (-kv[1], len(kv[0]), kv[0])):
                match = next((c for c in set(canon.values()) if fuzz.ratio(normalize(n), normalize(c)) >= FUZZY), None)
                canon[n] = match or n
                if match and match != n:
                    res.merges.append((n, match))
            for n, c in canon.items():
                res.entity_map[(label, normalize(n))] = c
        return res
