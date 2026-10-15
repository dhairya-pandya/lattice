"""Deterministic synthetic digital agency ("Northwind Studio") with ground truth.

Usage: python -m lattice.synth out_dir
Writes docs/ (md, txt, csv, eml, json), a git repo in repo/ and ground_truth.json.
"""
from __future__ import annotations

import csv
import json
import os
import random
import shutil
import subprocess
import sys
from email.message import EmailMessage
from email.utils import format_datetime
from datetime import datetime, timedelta, timezone
from pathlib import Path

SEED = 7
TODAY = "2026-10-15"
DOMAIN = "northwind.studio"

# ---------------------------------------------------------------- the world
# key: (name, team, role, manager key, aliases)
PEOPLE = {
    "maria": ("Maria Lopez", "Account Management", "Managing Director", None, ["Maria"]),
    "priya": ("Priya Shah", "Account Management", "Head of Accounts", "maria",
              ["Priya", "P. Shah", f"pshah@{DOMAIN}"]),
    "raj": ("Raj Patel", "Account Management", "Account Manager", "priya",
            ["Raj", "R. Patel", f"rpatel@{DOMAIN}"]),
    "lena": ("Lena Fischer", "Account Management", "Account Manager", "priya", ["Lena"]),
    "tomas": ("Tomas Berg", "Engineering", "Engineering Lead", "maria",
              ["Tom Berg", "Tomas", f"tberg@{DOMAIN}"]),
    "ana": ("Ana Ruiz", "Engineering", "Senior Engineer", "tomas", ["Ana", "Ana R."]),
    "wei": ("Wei Zhang", "Engineering", "Engineer", "tomas", ["Wei", "Wei Z."]),
    "sam": ("Sam Okafor", "Engineering", "Engineer", "tomas", ["Sam"]),
    "maya": ("Maya Ortiz", "Design", "Design Lead", "maria", ["Maya"]),
    "jo": ("Jo Bell", "Design", "Designer", "maya", ["Jo"]),
}


def email_of(k: str) -> str:
    first, last = PEOPLE[k][0].lower().split()
    return f"{first}.{last}@{DOMAIN}"


def name_of(k: str) -> str:
    return PEOPLE[k][0]


CLIENTS = {
    "Acme Retail": "raj",
    "Helio Health": "raj",
    "Globex Logistics": "lena",
    "Pinnacle Bank": "lena",
}
CONTACTS = {  # external client contacts
    "Acme Retail": ("Dana Whitfield", "dana.whitfield@acmeretail.com"),
    "Helio Health": ("Marcus Hale", "marcus.hale@heliohealth.org"),
    "Globex Logistics": ("Ines Duarte", "ines.duarte@globexlogistics.com"),
    "Pinnacle Bank": ("Owen Price", "owen.price@pinnaclebank.com"),
}
PROJECTS = {  # name: (client, status, lead, depends_on, start)
    "Acme Storefront Redesign": ("Acme Retail", "active", "tomas", [], "2026-06-01"),
    "Acme Loyalty App": ("Acme Retail", "active", "ana", ["Acme Storefront Redesign"], "2026-07-20"),
    "Helio Patient Portal": ("Helio Health", "active", "ana", [], "2026-06-15"),
    "Globex Fleet Dashboard": ("Globex Logistics", "active", "wei", [], "2026-07-01"),
    "Pinnacle Onboarding Flow": ("Pinnacle Bank", "active", "sam", [], "2026-07-10"),
}
DELIVERABLES = {  # project -> [(deliverable, due, owner)]
    "Acme Storefront Redesign": [
        ("Wireframes and design system", "2026-06-26", "maya"),
        ("Cart service", "2026-08-14", "tomas"),
        ("Storefront beta", "2026-10-30", "tomas"),
    ],
    "Acme Loyalty App": [
        ("Points service", "2026-08-20", "raj"),
        ("Loyalty points API v2", "2026-11-10", "raj"),
    ],
    "Helio Patient Portal": [
        ("Portal architecture document", "2026-07-10", "ana"),
        ("HIPAA audit pack", "2026-11-05", "raj"),
    ],
    "Globex Fleet Dashboard": [
        ("Live tracking prototype", "2026-08-28", "wei"),
        ("Dashboard beta", "2026-11-12", "lena"),
    ],
    "Pinnacle Onboarding Flow": [
        ("Onboarding phase one", "2026-11-20", "lena"),
        ("Onboarding phase two", "2026-12-15", "sam"),
    ],
}
SOW_START = {p: v[4] for p, v in PROJECTS.items()}

# decisions: id, date, summary, subject, subject_type, owner, rationale, doc
DECISIONS = [
    ("D1", "2026-06-12", "Use Shopify Hydrogen for the storefront frontend", "Acme Storefront Redesign",
     "Project", "tomas", "Fastest path to a branded storefront on the client's existing Shopify plan"),
    ("D2", "2026-06-19", "Host the patient portal in AWS eu-west-1", "Helio Patient Portal",
     "Project", "tomas", "Helio requires EU data residency for patient records"),
    ("D3", "2026-07-07", "Use WebSockets for live vehicle tracking", "Globex Fleet Dashboard",
     "Project", "wei", "Polling would not meet the five second freshness target"),
    ("D4", "2026-07-14", "Collect KYC documents through a third party verification vendor",
     "Pinnacle Onboarding Flow", "Project", "priya", "Pinnacle compliance does not want to store raw ID scans"),
    ("D5", "2026-07-28", "Keep the loyalty points ledger in Postgres rather than Redis", "Acme Loyalty App",
     "Project", "raj", "Points are money-like and need transactional guarantees"),
    ("D6", "2026-08-11", "Adopt trunk-based development with mandatory code review", "Engineering Process",
     "Process", "tomas", "Long-lived branches caused painful merges on the storefront"),
    ("D7", "2026-08-25", "Raj stays sole point of contact for Acme Retail and Helio Health through Q4",
     "Account Coverage", "Process", "priya", "Both clients asked for a single consistent contact"),
    ("D8", "2026-09-08", "Loyalty points expire after 12 months", "Acme Loyalty App",
     "Project", "raj", "Acme legal wants the points liability bounded"),
    ("D9", "2026-09-22", "Move the storefront frontend to Next.js and drop Hydrogen",
     "Acme Storefront Redesign", "Project", "tomas",
     "Hydrogen could not support the loyalty widgets without a fork"),
    ("D10", "2026-09-29", "Cap the fleet dashboard refresh at five seconds", "Globex Fleet Dashboard",
     "Project", "wei", "Higher refresh rates overloaded the tracker service"),
    ("D11", "2026-10-06", "Launch the onboarding flow in two phases", "Pinnacle Onboarding Flow",
     "Project", "lena", "Phase one covers identity checks, phase two adds account funding"),
    ("D12", "2026-10-08", "Pause new client intake until Q1 2027", "Client Intake",
     "Process", "maria", "Delivery capacity is stretched across five active projects"),
    ("D13", "2026-10-13", "Ship points expiry as part of the loyalty API v2", "Acme Loyalty App",
     "Project", "raj", "Expiry rules depend on the new ledger schema"),
]
CONTRADICTIONS = [("D1", "D9")]

# commitments: id, summary, client, due, owner, status, source email index
COMMITMENTS = [
    ("C0", "Deliver storefront wireframes to Acme Retail", "Acme Retail", "2026-06-26", "raj", "done"),
    ("C1", "Deliver points service staging build to Acme Retail", "Acme Retail", "2026-08-28", "raj", "done"),
    ("C2", "Send revised timeline to Acme Retail", "Acme Retail", "2026-11-02", "raj", "open"),
    ("C3", "Deliver HIPAA audit pack to Helio Health", "Helio Health", "2026-11-05", "raj", "open"),
    ("C4", "Complete storefront UAT sign-off with Acme Retail", "Acme Retail", "2026-12-01", "raj", "open"),
    ("C5", "Deliver loyalty points API v2 to Acme Retail", "Acme Retail", "2026-11-10", "raj", "open"),
    ("C6", "Deliver dashboard beta to Globex Logistics", "Globex Logistics", "2026-11-12", "lena", "open"),
    ("C7", "Deliver onboarding phase one to Pinnacle Bank", "Pinnacle Bank", "2026-11-20", "lena", "open"),
]
CM = {c[0]: c for c in COMMITMENTS}


def commit_line(cid: str) -> str:
    _, summary, _, due, owner, status = CM[cid]
    return f"Commitment: {summary} by {due}. Owner: {name_of(owner)}. Status: {status}"


# meetings: date, slug, title, project, client, attendees, notes, decisions, actions, commitments
MEETINGS = [
    ("2026-06-12", "acme-storefront-kickoff", "Acme Storefront Kickoff", "Acme Storefront Redesign",
     "Acme Retail", ["maria", "priya", "raj", "tomas", "maya"],
     "We walked through the SOW and agreed the team structure. Acme wants a branded storefront live before the holiday season.",
     ["D1"], [("maya", "deliver wireframes and the design system", "2026-06-26"),
              ("tomas", "scope the cart service", "2026-07-03")], ["C0"]),
    ("2026-06-19", "helio-portal-kickoff", "Helio Patient Portal Kickoff", "Helio Patient Portal",
     "Helio Health", ["raj", "tomas", "ana", "jo"],
     "Helio handles sensitive patient records so compliance drives most of the early architecture choices.",
     ["D2"], [("ana", "draft the portal architecture document", "2026-07-10"),
              ("jo", "prepare accessible form mockups", "2026-07-17")], []),
    ("2026-07-07", "globex-fleet-kickoff", "Globex Fleet Dashboard Kickoff", "Globex Fleet Dashboard",
     "Globex Logistics", ["lena", "priya", "wei", "maya"],
     "Globex dispatchers need to see vehicles move in near real time. We reviewed the telemetry feed they can give us.",
     ["D3"], [("wei", "build the live tracking prototype", "2026-08-28")], []),
    ("2026-07-14", "pinnacle-onboarding-kickoff", "Pinnacle Onboarding Kickoff", "Pinnacle Onboarding Flow",
     "Pinnacle Bank", ["lena", "priya", "sam", "jo"],
     "Pinnacle wants new customers onboarded in under ten minutes. Compliance review is the main risk.",
     ["D4"], [("sam", "prototype the identity check step", "2026-08-07")], []),
    ("2026-07-28", "acme-loyalty-kickoff", "Acme Loyalty App Kickoff", "Acme Loyalty App",
     "Acme Retail", ["raj", "ana", "maya", "priya"],
     "The loyalty app builds on the storefront cart. Raj will own the points logic since he wrote the billing integration earlier.",
     ["D5"], [("raj", "write the points service", "2026-08-20")], ["C1"]),
    ("2026-08-11", "engineering-weekly", "Engineering Weekly", None, None,
     ["tomas", "ana", "wei", "sam"],
     "Merge conflicts on the storefront cost us two days last sprint. We discussed branching strategy and review load.",
     ["D6"], [("sam", "write up the review checklist", "2026-08-25")], []),
    ("2026-08-25", "accounts-sync", "Accounts Sync", None, None,
     ["priya", "raj", "lena", "maria"],
     "Coverage planning for Q4. Both Acme and Helio asked to keep one consistent contact at Northwind.",
     ["D7"], [("lena", "share the Globex escalation contacts with the team", "2026-09-01")], []),
    ("2026-09-08", "acme-weekly-0908", "Acme Weekly", "Acme Loyalty App", "Acme Retail",
     ["raj", "tomas", "ana"],
     "Points service is in staging. Acme legal raised the question of unbounded points liability.",
     ["D8"], [("ana", "add ledger reconciliation job", "2026-09-22")], []),
    ("2026-09-15", "helio-checkin", "Helio Check-in", "Helio Patient Portal", "Helio Health",
     ["raj", "ana", "jo"],
     "Helio's security team will run an audit in November and needs documentation from us first.",
     [], [("jo", "finish the consent form designs", "2026-10-02")], ["C3"]),
    ("2026-09-22", "acme-storefront-replan", "Acme Storefront Replan", "Acme Storefront Redesign",
     "Acme Retail", ["tomas", "maya", "raj", "priya"],
     "Loyalty widgets do not fit the current frontend stack. We reviewed options and agreed to change course.",
     ["D9"], [("tomas", "migrate the cart service to the new frontend", "2026-10-30")], ["C4"]),
    ("2026-09-29", "globex-review", "Globex Review", "Globex Fleet Dashboard", "Globex Logistics",
     ["lena", "wei", "priya"],
     "The prototype impressed dispatchers but the tracker service struggled under their full fleet size.",
     ["D10"], [("wei", "load test the tracker with 2000 vehicles", "2026-10-20")], ["C6"]),
    ("2026-10-06", "pinnacle-sync", "Pinnacle Sync", "Pinnacle Onboarding Flow", "Pinnacle Bank",
     ["lena", "sam"],
     "Compliance approved the identity check design. We discussed how to phase the delivery.",
     ["D11"], [("sam", "build the phase one identity check screens", "2026-11-06")], ["C7"]),
    ("2026-10-08", "leadership-sync", "Leadership Sync", None, None,
     ["maria", "priya", "tomas", "maya"],
     "Capacity review. Raj is on the critical path for both Acme and Helio, which concerns us. Nothing is documented about his integration work.",
     ["D12"], [("priya", "review account coverage risks", "2026-10-30")], []),
    ("2026-10-13", "acme-weekly-1013", "Acme Weekly", "Acme Loyalty App", "Acme Retail",
     ["raj", "ana", "tomas"],
     "Acme confirmed the v2 date. Expiry rules need the new ledger schema so both ship together.",
     ["D13"], [("ana", "migrate the ledger schema", "2026-10-27")], ["C2", "C5"]),
]

# emails: date, from (key or contact name), to, cc, subject, body lines, commitments
EMAILS = [
    ("2026-07-30", "raj", "Acme Retail", ["priya"], "Loyalty app kickoff recap",
     ["Hi Dana,", "", "Thanks for joining the kickoff on Tuesday. Recap of what we agreed: the loyalty ledger will live in Postgres and I will own the points logic.", ""], ["C1"]),
    ("2026-09-10", "Acme Retail", "raj", [], "Points expiry question",
     ["Hi Raj,", "", "Our legal team is asking whether loyalty points will expire. Can you confirm how this is going to work?", "", "Dana"], []),
    ("2026-09-11", "raj", "Acme Retail", ["priya_alias"], "Re: Points expiry question",
     ["Hi Dana,", "", "Yes, points will expire after 12 months. I will send you a revised project timeline reflecting the extra ledger work.", ""], ["C2"]),
    ("2026-09-17", "Helio Health", "raj", [], "HIPAA audit preparation",
     ["Hi Raj,", "", "Our security team starts its audit in November. Please send the documentation pack beforehand.", "", "Marcus"], []),
    ("2026-09-18", "raj", "Helio Health", [], "Re: HIPAA audit preparation",
     ["Hi Marcus,", "", "Understood, the architecture and data flow documentation will be ready before the audit.", ""], ["C3"]),
    ("2026-09-24", "raj", "Acme Retail", ["tomas"], "Storefront moving to Next.js",
     ["Hi Dana,", "", "Heads up that we are moving the storefront frontend from Hydrogen to Next.js, because the loyalty widgets need it. Tom Berg is leading the migration.", ""], ["C4"]),
    ("2026-10-01", "Globex Logistics", "lena", [], "Dashboard beta date",
     ["Hi Lena,", "", "Our dispatch managers are asking when they can try the dashboard.", "", "Ines"], []),
    ("2026-10-02", "lena", "Globex Logistics", ["wei"], "Re: Dashboard beta date",
     ["Hi Ines,", "", "Good news, Wei's load tests are scheduled this month so the beta stays on track.", ""], ["C6"]),
    ("2026-10-07", "lena", "Pinnacle Bank", [], "Onboarding delivery phases",
     ["Hi Owen,", "", "As agreed we will deliver the onboarding flow in two phases, identity checks first.", ""], ["C7"]),
    ("2026-10-12", "raj", "Acme Retail", ["priya_alias"], "Loyalty API v2 date",
     ["Hi Dana,", "", "Confirming the date for the second version of the points API. Expiry ships together with it.", ""], ["C5"]),
]

POSTMORTEMS = [
    ("2026-08-30", "points-double-credit", "Points double credited on retried requests", "Acme Loyalty App",
     "raj", "northwind/loyalty/points.py",
     "Retried API calls credited points twice because the ledger write was not idempotent.",
     "Add an idempotency key to every ledger entry."),
    ("2026-09-19", "pricing-rounding", "Cart totals off by one cent", "Acme Storefront Redesign",
     "raj", "northwind/storefront/pricing.py",
     "Discounts were rounded per line instead of per order.",
     "Round once at order level and add regression tests."),
    ("2026-10-03", "tracker-socket-drop", "Fleet tracker dropped websocket connections", "Globex Fleet Dashboard",
     "wei", "northwind/fleet/tracker.py",
     "Missing heartbeats let the load balancer close idle connections.",
     "Send heartbeats every 15 seconds and reconnect with backoff."),
]

CHAT_ENG = [
    ("2026-09-02T09:14:00", "Tom Berg", "morning all, trunk-based is live, please keep PRs small"),
    ("2026-09-02T09:20:00", "ana", "got it. Raj, can you review my cart change? you know pricing best"),
    ("2026-09-02T09:31:00", "raj.patel", "sure, send it over. pricing.py has some quirks around discounts, I will leave notes"),
    ("2026-09-04T14:02:00", "wei", "tracker is dropping sockets again under load, looking into heartbeats"),
    ("2026-09-04T14:05:00", "tberg", "ok, log it as an incident. who else knows the tracker code?"),
    ("2026-09-04T14:06:00", "Wei Z.", "only me honestly, sam has touched fleet/api.py"),
    ("2026-09-11T10:40:00", "Sam", "portal records endpoint is ready for review"),
    ("2026-09-11T10:44:00", "Ana R.", "will look after lunch"),
    ("2026-09-23T16:10:00", "Tomas", "Next.js migration branch is up. loyalty widgets render fine now"),
    ("2026-09-23T16:12:00", "raj", "great, the points api is untouched by the move"),
    ("2026-10-09T11:00:00", "tberg", "reminder: loyalty/ and pricing are basically only Raj's code. we should pair on it"),
    ("2026-10-09T11:03:00", "ana", "agreed, nobody else can safely change points.py right now"),
]
CHAT_ACC = [
    ("2026-08-26T09:00:00", "pshah", "Raj is staying primary on Acme and Helio through Q4, per yesterday's sync"),
    ("2026-08-26T09:05:00", "Raj", "fine by me. Dana from Acme prefers email, Marcus at Helio prefers calls"),
    ("2026-09-03T15:20:00", "Lena", "Globex asked for weekly status reports, I will send Fridays"),
    ("2026-09-12T10:12:00", "P. Shah", "Raj did you send Dana the timeline yet?"),
    ("2026-09-12T10:14:00", "rpatel", "after the dashboard review, it is on my list for the 2nd of November"),
    ("2026-09-30T13:30:00", "Maria", "can someone summarise open client promises for the board pack?"),
    ("2026-09-30T13:41:00", "Priya", "they live in the emails and Raj's head mostly, I will compile"),
    ("2026-10-10T08:50:00", "lena", "Pinnacle phase one date is the 20th of November, writing it in the tracker"),
]

# ---------------------------------------------------------------- repo plan
# path -> (imports, authors{key: commits})
REPO = {
    "northwind/__init__.py": ([], {"tomas": 1}),
    "northwind/config.py": ([], {"tomas": 3, "ana": 1}),
    "northwind/utils.py": (["northwind/config.py"], {"ana": 1, "wei": 1, "sam": 1}),
    "northwind/db.py": (["northwind/config.py"], {"tomas": 2, "ana": 3}),
    "northwind/models.py": (["northwind/db.py", "northwind/utils.py"], {"tomas": 2, "ana": 2, "sam": 1}),
    "northwind/auth.py": (["northwind/config.py", "northwind/db.py", "northwind/models.py"], {"ana": 4, "wei": 1}),
    "northwind/storefront/__init__.py": ([], {"ana": 1}),
    "northwind/storefront/pricing.py": (["northwind/utils.py", "northwind/config.py"], {"raj": 5}),
    "northwind/storefront/cart.py": (["northwind/models.py", "northwind/storefront/pricing.py", "northwind/db.py"],
                                    {"ana": 3, "raj": 1}),
    "northwind/loyalty/__init__.py": ([], {"raj": 1}),
    "northwind/loyalty/points.py": (["northwind/db.py", "northwind/models.py", "northwind/storefront/pricing.py"],
                                   {"raj": 6}),
    "northwind/loyalty/api.py": (["northwind/auth.py", "northwind/loyalty/points.py", "northwind/storefront/cart.py"],
                                {"raj": 4}),
    "northwind/portal/__init__.py": ([], {"sam": 1}),
    "northwind/portal/records.py": (["northwind/db.py", "northwind/models.py", "northwind/auth.py"],
                                   {"ana": 3, "sam": 2}),
    "northwind/portal/api.py": (["northwind/auth.py", "northwind/portal/records.py"], {"sam": 3, "ana": 1}),
    "northwind/fleet/__init__.py": ([], {"wei": 1}),
    "northwind/fleet/tracker.py": (["northwind/db.py", "northwind/utils.py", "northwind/config.py"], {"wei": 5}),
    "northwind/fleet/api.py": (["northwind/auth.py", "northwind/fleet/tracker.py"], {"wei": 3, "sam": 1}),
    "northwind/onboarding/__init__.py": ([], {"sam": 1}),
    "northwind/onboarding/flow.py": (["northwind/auth.py", "northwind/models.py", "northwind/utils.py"], {"sam": 4}),
}
CODEOWNERS = [
    ("*", ["@tomas-berg"]),
    ("/northwind/auth.py", ["@ana-ruiz"]),
    ("/northwind/storefront/", ["@ana-ruiz"]),
    ("/northwind/loyalty/", ["@raj-patel"]),
    ("/northwind/portal/", ["@ana-ruiz", "@sam-okafor"]),
    ("/northwind/fleet/", ["@wei-zhang"]),
    ("/northwind/onboarding/", ["@sam-okafor"]),
]
HANDLES = {f"@{email_of(k).split('@')[0].replace('.', '-')}": email_of(k) for k in PEOPLE}
# alias identities used in some git commits (same person, different name/email)
GIT_ALIASES = {"tomas": ("Tom Berg", f"tberg@{DOMAIN}"), "wei": ("Wei Z.", f"wzhang@{DOMAIN}")}


def module_name(path: str) -> str:
    p = path[:-3].replace("/", ".")
    return p[: -len(".__init__")] if p.endswith(".__init__") else p


def py_source(path: str, imports: list[str]) -> str:
    mod = module_name(path)
    lines = [f'"""{mod}: part of the Northwind platform."""']
    for imp in imports:
        m = module_name(imp)
        pkg, _, leaf = m.rpartition(".")
        lines.append(f"from {pkg} import {leaf}" if pkg else f"import {m}")
    leaf = mod.rsplit(".", 1)[-1]
    lines += ["", "", f"def {leaf}_ready() -> bool:", f'    return True  # {mod}', ""]
    return "\n".join(lines)


def build_repo(repo: Path) -> dict:
    rng = random.Random(SEED)
    if repo.exists():
        shutil.rmtree(repo)
    repo.mkdir(parents=True)
    run = lambda *a, env=None: subprocess.run(a, cwd=repo, check=True, capture_output=True, text=True,
                                              env={**os.environ, **(env or {})})
    run("git", "init", "-q", "-b", "main")
    run("git", "config", "user.name", "Northwind Synth")
    run("git", "config", "user.email", f"synth@{DOMAIN}")
    run("git", "config", "commit.gpgsign", "false")
    events = []  # (date, author, path, msg)
    for i, (path, (_, authors)) in enumerate(REPO.items()):
        order = [a for a, c in authors.items() for _ in range(c)]
        base = 20 + i * 3  # days after 2026-05-01
        for k, a in enumerate(order):
            day = base + k * rng.randint(6, 12)
            start = datetime(2026, 5, 1, 9 + rng.randint(0, 8), rng.randint(0, 59), tzinfo=timezone.utc)
            events.append((start + timedelta(days=day), a, path,
                           f"Update {module_name(path)}" if k else f"Add {module_name(path)}"))
    events.sort(key=lambda e: (e[0], e[2]))
    ctr: dict[str, int] = {}
    for when, a, path, msg in events:
        f = repo / path
        f.parent.mkdir(parents=True, exist_ok=True)
        if not f.exists():
            f.write_text(py_source(path, REPO[path][0]))
        else:
            ctr[path] = ctr.get(path, 0) + 1
            with f.open("a") as fh:
                fh.write(f"# revision {ctr[path]} by {a}\n")
        # alias identity used for roughly the second half of that person's commits
        name, mail = (GIT_ALIASES[a] if a in GIT_ALIASES and when.day % 2 else (name_of(a), email_of(a)))
        iso = when.isoformat()
        env = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": mail, "GIT_AUTHOR_DATE": iso,
               "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": mail, "GIT_COMMITTER_DATE": iso}
        run("git", "add", path)
        run("git", "commit", "-q", "-m", msg, env=env)
    (repo / "CODEOWNERS").write_text(
        "# Code owners for the Northwind platform\n"
        + "\n".join(f"{pat} {' '.join(owners)}" for pat, owners in CODEOWNERS) + "\n")
    (repo / "README.md").write_text("# northwind-platform\n\nShared backend for Northwind client projects.\n")
    env = {"GIT_AUTHOR_NAME": name_of("tomas"), "GIT_AUTHOR_EMAIL": email_of("tomas"),
           "GIT_AUTHOR_DATE": "2026-10-01T10:00:00+00:00", "GIT_COMMITTER_NAME": name_of("tomas"),
           "GIT_COMMITTER_EMAIL": email_of("tomas"), "GIT_COMMITTER_DATE": "2026-10-01T10:00:00+00:00"}
    run("git", "add", "CODEOWNERS", "README.md")
    run("git", "commit", "-q", "-m", "Add CODEOWNERS and readme", env=env)
    counts: dict[str, dict[str, int]] = {}
    for path, (_, authors) in REPO.items():
        counts[path] = {email_of(k): c for k, c in authors.items()}
    counts["CODEOWNERS"] = {email_of("tomas"): 1}
    counts["README.md"] = {email_of("tomas"): 1}
    return counts


# ---------------------------------------------------------------- doc writers
def alias_for(rng: random.Random, k: str) -> str:
    """Mostly the canonical name, sometimes an alias, so resolution is exercised."""
    names = [name_of(k)] * 3 + PEOPLE[k][4]
    return rng.choice(names)


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def gen_docs(out: Path, rng: random.Random) -> dict:
    docs = out / "docs"
    truth_docs: dict[str, dict] = {}
    decision_doc: dict[str, str] = {}
    task_list = []

    # roster
    rows = [["name", "email", "team", "role", "manager"]]
    for k, (n, team, role, mgr, _) in PEOPLE.items():
        rows.append([n, email_of(k), team, role, name_of(mgr) if mgr else ""])
    docs.mkdir(parents=True, exist_ok=True)
    with open(docs / "roster.csv", "w", newline="") as f:
        csv.writer(f).writerows(rows)
    truth_docs["roster.csv"] = {"kind": "roster"}

    # meetings
    dec = {d[0]: d for d in DECISIONS}
    for (date, slug, title, project, client, att, notes, decs, actions, cms) in MEETINGS:
        rel = f"meetings/{date}-{slug}.md"
        L = [f"# {title} - {date}", "", f"Date: {date}",
             "Attendees: " + ", ".join(alias_for(rng, k) for k in att)]
        if project:
            L.append(f"Project: {project}")
        if client:
            L.append(f"Client: {client}")
        L += ["", "## Discussion", notes, ""]
        if decs:
            L.append("## Decisions")
            for d in decs:
                _, _, summary, subject, _, owner, why = dec[d]
                L += [f"Decision: {summary}", f"Subject: {subject}", f"Owner: {name_of(owner)}",
                      f"Rationale: {why}", ""]
                decision_doc.setdefault(d, rel)
        if actions:
            L.append("## Actions")
            for who, what, due in actions:
                done = " [done]" if due < TODAY else ""
                L.append(f"Action: {alias_for(rng, who) if rng.random() < .3 else name_of(who)} to {what} by {due}{done}")
                task_list.append({"title": f"{what}", "assignee": email_of(who), "due": due,
                                  "status": "done" if due < TODAY else "open", "project": project, "doc": rel})
            L.append("")
        if cms:
            L.append("## Commitments")
            L += [commit_line(c) for c in cms] + [""]
        write(docs / rel, "\n".join(L))
        truth_docs[rel] = {"kind": "meeting"}

    # SOWs and client briefs
    for proj, (client, _, lead, deps, start) in PROJECTS.items():
        slug = proj.lower().replace(" ", "-")
        am = CLIENTS[client]
        L = ["STATEMENT OF WORK", "", f"Client: {client}", f"Project: {proj}",
             f"Account Manager: {name_of(am)}", f"Engagement Lead: {name_of(lead)}",
             f"Effective: {start}", ""]
        if deps:
            L += [f"Depends on: {', '.join(deps)}", ""]
        L.append("Deliverables:")
        for what, due, owner in DELIVERABLES[proj]:
            L.append(f"Deliverable: {what}, due {due}. Owner: {name_of(owner)}")
        L += ["", f"Signed for Northwind Studio by {name_of('maria')}, Managing Director.", ""]
        write(docs / f"sows/{slug}.txt", "\n".join(L))
        truth_docs[f"sows/{slug}.txt"] = {"kind": "sow"}
    for client, am in CLIENTS.items():
        contact, cmail = CONTACTS[client]
        slug = client.lower().replace(" ", "-")
        L = ["CLIENT SERVICES SUMMARY", "", f"Client: {client}", f"Account Manager: {name_of(am)}",
             f"Client Contact: {contact} <{cmail}>", "Payment terms: net 30", "Termination notice: 60 days", "",
             f"{alias_for(rng, am)} is the day-to-day contact for {client}. "
             f"Escalations go to {name_of('priya')} ({PEOPLE['priya'][4][2]}).", ""]
        write(docs / f"clients/{slug}.txt", "\n".join(L))
        truth_docs[f"clients/{slug}.txt"] = {"kind": "client_brief"}

    # emails
    for i, (date, frm, to, cc, subj, body, cms) in enumerate(EMAILS, 1):
        def addr(x):
            if x in PEOPLE:
                return f"{name_of(x)} <{email_of(x)}>"
            if x == "priya_alias":
                return f"P. Shah <{PEOPLE['priya'][4][2]}>"
            if x in CONTACTS:
                return f"{CONTACTS[x][0]} <{CONTACTS[x][1]}>"
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = addr(frm), addr(to), subj
        if cc:
            m["Cc"] = ", ".join(addr(c) for c in cc)
        d = datetime.fromisoformat(date).replace(hour=10, tzinfo=timezone.utc)
        m["Date"] = format_datetime(d)
        m["Message-ID"] = f"<{i:03d}@{DOMAIN}>"
        text = "\n".join(body)
        if cms:
            text += "\nRecap:\n" + "\n".join(commit_line(c) for c in cms) + "\n"
        sender = name_of(frm) if frm in PEOPLE else CONTACTS[frm][0]
        text += f"\nBest,\n{sender.split()[0]}\n"
        m.set_content(text, cte="7bit")
        rel = f"emails/{date}-{i:02d}.eml"
        write(docs / rel, m.as_string())
        truth_docs[rel] = {"kind": "email"}

    # chat exports
    for name, msgs in (("eng", CHAT_ENG), ("accounts", CHAT_ACC)):
        data = [{"from": f, "ts": ts, "text": t} for ts, f, t in msgs]
        write(docs / f"chat/{name}-channel.json", json.dumps(data, indent=2))
        truth_docs[f"chat/{name}-channel.json"] = {"kind": "chat"}

    # postmortems
    for date, slug, title, proj, owner, path, cause, fix in POSTMORTEMS:
        L = [f"# Incident review: {title}", "", f"Date: {date}", f"Project: {proj}",
             f"Owner: {name_of(owner)}", f"Component: {path}", "", "## Root cause", cause, "",
             "## Fix", fix, "", f"Reviewed by {name_of('tomas')} and {name_of('priya')}.", ""]
        write(docs / f"postmortems/{date}-{slug}.md", "\n".join(L))
        truth_docs[f"postmortems/{date}-{slug}.md"] = {"kind": "postmortem", "component": path}

    # decision log (restates every decision, flags the replacement)
    L = ["# Northwind decision log", "", "One line per decision, newest last.", ""]
    for d in DECISIONS:
        extra = " Replaces the 2026-06-12 Hydrogen decision." if d[0] == "D9" else ""
        L.append(f"- [{d[1]}] Decision: {d[2]} (Subject: {d[3]}; Owner: {name_of(d[5])}).{extra}")
    write(docs / "decision_log.md", "\n".join(L) + "\n")
    truth_docs["decision_log.md"] = {"kind": "decision_log"}
    return {"docs": truth_docs, "decision_doc": decision_doc, "tasks": task_list}


# ---------------------------------------------------------------- messy documents
# The same world, written the way people actually write: prose, no "Decision:" labels, mixed date formats,
# inconsistent name forms and the odd typo. Ground truth is identical to the clean corpus.
MESSY_DEC = {
    "D1": "After comparing options {o} settled on Shopify Hydrogen for the storefront frontend, since it is the fastest route to a branded storefront on the client's existing Shopify plan.",
    "D2": "{o} said we will host the patient portal in AWS eu-west-1 because Helio needs EU data residency for patient records.",
    "D3": "{o} wants live vehicle tracking over WebSockets, polling would not hit the five second freshness target.",
    "D4": "We will use an outside verification vendor to collect KYC documents ({o}'s call), as Pinnacle compliance does not want to hold raw ID scans.",
    "D5": "{o} is keeping the loyalty points ledger in Postgres instead of Redis, as points behave like money and need transactional guarantees.",
    "D6": "Everyone agreed to go trunk-based with code review required on every change ({o} to drive), since long-lived branches caused painful merges on the storefront.",
    "D7": "{o} confirmed Raj remains the single point of contact for Acme Retail and Helio Health until the end of Q4, because both clients asked for one consistent contact.",
    "D8": "Loyalty points will expire after a year, {o} noted, because Acme legal wants the points liability bounded.",
    "D9": "We agreed to move to Next.js and drop Hydrogen for the storefront frontend because Hydrogen could not support the loyalty widgets without a fork ({o} made the call).",
    "D10": "{o} capped the fleet dashboard refresh at 5 seconds, faster refresh rates overloaded the tracker service.",
    "D11": "The onboarding flow will launch in two phases per {o}: identity checks first, account funding second.",
    "D12": "{o} decided we pause taking on new clients until Q1 2027 because delivery capacity is stretched across five active projects.",
    "D13": "Points expiry will ship as part of loyalty API v2, {o} said, since the expiry rules rely on the new ledger schema.",
}
MESSY_COMMIT = {
    "C0": "We promised Acme Retail the storefront wireframes by {d}, {o} owns it.",
    "C1": "{o} committed to getting the points service staging build to Acme Retail by {d}.",
    "C2": "We still owe Acme Retail a revised timeline, due {d} ({o}).",
    "C3": "{o} will get the HIPAA audit pack over to Helio Health by {d}.",
    "C4": "We agreed with Acme Retail to complete the storefront UAT sign-off by {d}, owner {o}.",
    "C5": "{o} has promised Acme Retail that loyalty points API v2 will be delivered by {d}.",
    "C6": "{o} told Globex Logistics the dashboard beta would be delivered by {d}.",
    "C7": "Onboarding phase one goes to Pinnacle Bank by {d}, {o} is accountable.",
}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


def typo(rng: random.Random, s: str) -> str:
    words = s.split()
    i = max(range(len(words)), key=lambda j: len(words[j]))
    w = words[i]
    if len(w) > 4:
        j = rng.randint(1, len(w) - 3)
        w = w[:j] + w[j + 1] + w[j] + w[j + 2:]
    words[i] = w
    return " ".join(words)


def mention(rng: random.Random, k: str) -> str:
    """A person as a human would write them: full name, first name, alias, initial form, or a typo."""
    full = name_of(k)
    first, last = full.split()
    r = rng.random()
    if r < .35:
        return full
    if r < .6:
        return first
    if r < .8:
        return rng.choice(PEOPLE[k][4])
    if r < .9:
        return f"{first[0]}. {last}"
    return typo(rng, full)


def fdate(rng: random.Random, iso: str) -> str:
    y, m, d = (int(x) for x in iso.split("-"))
    return rng.choice([f"{d} {MONTHS[m - 1]}", f"{MONTHS[m - 1]} {d}", f"{d} {MONTHS[m - 1][:3]} {y}", iso])


def gen_docs_messy(out: Path, rng: random.Random) -> dict:
    docs = out / "docs"
    truth_docs: dict[str, dict] = {}
    decision_doc: dict[str, str] = {}
    task_list = []
    M = lambda k: mention(rng, k)  # noqa: E731
    dec = {d[0]: d for d in DECISIONS}

    def commit_sentence(cid: str) -> str:
        _, _, _, due, owner, status = CM[cid]
        t = MESSY_COMMIT[cid].format(o=M(owner), d=fdate(rng, due))
        return t + (" That one is already done." if status == "done" else "")

    rows = [["Full Name", "Work Email", "Department", "Title", "Line Manager"]]
    for k, (n, team, role, mgr, _) in PEOPLE.items():
        rows.append([n, email_of(k), team, role, name_of(mgr) if mgr else ""])
    docs.mkdir(parents=True, exist_ok=True)
    with open(docs / "roster.csv", "w", newline="") as f:
        csv.writer(f).writerows(rows)
    truth_docs["roster.csv"] = {"kind": "roster"}

    for (date, slug, title, project, client, att, notes, decs, actions, cms) in MEETINGS:
        rel = f"meetings/{date}-{slug}.md"
        L = [f"# {title.lower().capitalize()} ({fdate(rng, date)})", "",
             "Notes from the call" + (f" about {project}" if project else "") + (f" with {client}" if client else "")
             + f". Present: {', '.join(M(k) for k in att)}.", "", notes, ""]
        for d in decs:
            L += [MESSY_DEC[d].format(o=M(dec[d][5])), ""]
            decision_doc.setdefault(d, rel)
        if actions:
            L.append("Follow ups:")
            for who, what, due in actions:
                done = " (already done)" if due < TODAY else ""
                L.append(f"- {M(who)} will {what}, by {fdate(rng, due)}{done}")
                task_list.append({"title": f"{what}", "assignee": email_of(who), "due": due,
                                  "status": "done" if due < TODAY else "open", "project": project, "doc": rel})
            L.append("")
        for c in cms:
            L.append(commit_sentence(c))
        write(docs / rel, "\n".join(L) + "\n")
        truth_docs[rel] = {"kind": "meeting"}

    for proj, (client, _, lead, deps, start) in PROJECTS.items():
        slug = proj.lower().replace(" ", "-")
        am = CLIENTS[client]
        L = [f"SOW - {proj}", "",
             f"This is the working agreement between Northwind Studio and {client} for the {proj} project, starting "
             f"{fdate(rng, start)}. {M(am)} is the account manager on our side and {M(lead)} leads the engagement."]
        if deps:
            L.append(f"This work builds on {', '.join(deps)}, which has to land first.")
        L.append("")
        L.append("What we are delivering: " + "; ".join(
            f"{what} due {fdate(rng, due)} ({M(owner)} owns it)" for what, due, owner in DELIVERABLES[proj]) + ".")
        L += ["", f"Signed for Northwind by {M('maria')}.", ""]
        write(docs / f"sows/{slug}.txt", "\n".join(L))
        truth_docs[f"sows/{slug}.txt"] = {"kind": "sow"}
    for client, am in CLIENTS.items():
        contact, cmail = CONTACTS[client]
        slug = client.lower().replace(" ", "-")
        L = [f"Quick note on {client}", "",
             f"{M(am)} looks after {client} day to day. Their contact is {contact} ({cmail}). "
             f"Payment is net 30 and either side can terminate with 60 days notice. If something goes wrong, "
             f"escalate to {M('priya')}.", ""]
        write(docs / f"clients/{slug}.txt", "\n".join(L))
        truth_docs[f"clients/{slug}.txt"] = {"kind": "client_brief"}

    for i, (date, frm, to, cc, subj, body, cms) in enumerate(EMAILS, 1):
        def addr(x):
            if x in PEOPLE:
                alias = PEOPLE[x][4][-1] if "@" in PEOPLE[x][4][-1] else None
                return f"{name_of(x)} <{alias or email_of(x)}>"
            if x == "priya_alias":
                return f"P. Shah <{PEOPLE['priya'][4][2]}>"
            if x in CONTACTS:
                return f"{CONTACTS[x][0]} <{CONTACTS[x][1]}>"
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = addr(frm), addr(to), subj
        if cc:
            m["Cc"] = ", ".join(addr(c) for c in cc)
        d = datetime.fromisoformat(date).replace(hour=10, tzinfo=timezone.utc)
        m["Date"] = format_datetime(d)
        m["Message-ID"] = f"<{i:03d}@{DOMAIN}>"
        text = "\n".join(body)
        if cms:
            text += "\n" + " ".join(commit_sentence(c) for c in cms) + "\n"
        sender = name_of(frm) if frm in PEOPLE else CONTACTS[frm][0]
        text += f"\nThanks,\n{sender.split()[0]}\n"
        m.set_content(text, cte="7bit")
        rel = f"emails/{date}-{i:02d}.eml"
        write(docs / rel, m.as_string())
        truth_docs[rel] = {"kind": "email"}

    for name, msgs in (("eng", CHAT_ENG), ("accounts", CHAT_ACC)):
        data = [{"from": f, "ts": ts, "text": t} for ts, f, t in msgs]
        write(docs / f"chat/{name}-channel.json", json.dumps(data, indent=2))
        truth_docs[f"chat/{name}-channel.json"] = {"kind": "chat"}

    for date, slug, title, proj, owner, path, cause, fix in POSTMORTEMS:
        L = [f"Post-incident notes, {fdate(rng, date)}", "",
             f"{title}. This hit {proj} and the problem was in {path}, which {M(owner)} looked into.",
             f"What happened: {cause} What we did about it: {fix}",
             f"{M('tomas')} and {M('priya')} read through it afterwards.", ""]
        write(docs / f"postmortems/{date}-{slug}.md", "\n".join(L))
        truth_docs[f"postmortems/{date}-{slug}.md"] = {"kind": "postmortem", "component": path}

    L = ["# Decision log (informal)", "", "Things we settled, newest last.", ""]
    for d in DECISIONS:
        extra = " This one replaces the Hydrogen choice from June." if d[0] == "D9" else ""
        L.append(f"- {fdate(rng, d[1])}: {MESSY_DEC[d[0]].format(o=M(d[5]))}{extra}")
    write(docs / "decision_log.md", "\n".join(L) + "\n")
    truth_docs["decision_log.md"] = {"kind": "decision_log"}
    return {"docs": truth_docs, "decision_doc": decision_doc, "tasks": task_list}


def generate(out_dir: str | Path, messy: bool = False) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(SEED + (1 if messy else 0))
    shutil.rmtree(out / "docs", ignore_errors=True)
    g = (gen_docs_messy if messy else gen_docs)(out, rng)
    counts = build_repo(out / "repo")

    imports = {p: [i for i in imps] for p, (imps, _) in REPO.items() if imps}
    sole = sorted(p for p, a in counts.items() if len(a) == 1 and p.endswith(".py") and not p.endswith("__init__.py")
                  and next(iter(a)) == email_of("raj"))
    raj_clients = [c for c, am in CLIENTS.items() if am == "raj"]
    truth = {
        "company": "Northwind Studio",
        "messy": messy,
        "today": TODAY,
        "teams": sorted({p[1] for p in PEOPLE.values()}),
        "people": [{"name": n, "email": email_of(k), "aliases": a, "team": t, "role": r,
                    "manager_email": email_of(m) if m else None}
                   for k, (n, t, r, m, a) in PEOPLE.items()],
        "clients": [{"name": c, "account_manager_email": email_of(am), "contact": CONTACTS[c][0]}
                    for c, am in CLIENTS.items()],
        "projects": [{"name": p, "client": c, "status": s, "lead_email": email_of(l), "depends_on": d}
                     for p, (c, s, l, d, _) in PROJECTS.items()],
        "decisions": [{"id": d[0], "date": d[1], "summary": d[2], "subject": d[3], "subject_type": d[4],
                       "owner_email": email_of(d[5]), "rationale": d[6], "doc": g["decision_doc"][d[0]]} for d in DECISIONS],
        "contradictions": [{"older": o, "newer": n} for o, n in CONTRADICTIONS],
        "commitments": [{"id": c[0], "summary": c[1], "client": c[2], "due": c[3], "owner_email": email_of(c[4]),
                         "status": c[5]} for c in COMMITMENTS],
        "tasks": g["tasks"],
        "documents": g["docs"],
        "repo": {
            "name": "northwind-platform",
            "files": {p: module_name(p) for p in REPO},
            "imports": imports,
            "file_authors": counts,
            "codeowners": [{"pattern": pat, "owners": o} for pat, o in CODEOWNERS],
            "handles": HANDLES,
            "git_alias_identities": {email_of(k): v[1] for k, v in GIT_ALIASES.items()},
        },
        "departure_demo": {
            "person_email": email_of("raj"),
            "sole_account_manager_of": raj_clients,
            "sole_author_files": sole,
            "open_commitments": [c[0] for c in COMMITMENTS if c[4] == "raj" and c[5] == "open"],
            "successor_hint": [email_of("ana"), email_of("lena"), email_of("priya")],
        },
    }
    (out / "ground_truth.json").write_text(json.dumps(truth, indent=2))
    return truth


def main(argv: list[str] | None = None):
    argv = sys.argv[1:] if argv is None else argv
    messy = "--messy" in argv
    argv = [a for a in argv if a != "--messy"]
    if len(argv) != 1:
        raise SystemExit("usage: python -m lattice.synth out_dir [--messy]")
    t = generate(argv[0], messy)
    print(f"Wrote {len(t['documents'])} docs, {len(t['repo']['files'])} source files to {argv[0]}")


if __name__ == "__main__":
    main()
