"""Documentation from a Git repository: the reimport pull and the open-PR listing.

Run: uv run python tests/git_docs_smoke.py

GitHub is faked at the HTTP layer with an httpx MockTransport; nothing leaves the box. Covers:
the format (front matter, free text kept verbatim), no file blanking the rest, `python -m api.reimport` writing notion_docs.json from
the tarball and applying it, the documentation-source endpoint listing the open pull requests
on a concept's file (and only that file's, and only against the docs branch), the cache, and
the endpoint without a docs repository.
"""
import io
import json
import os
import pathlib
import sys
import tarfile
import tempfile
import threading
import time
from datetime import datetime
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "sync"))

_ref_dir = tempfile.mkdtemp()
db_path = os.path.join(tempfile.mkdtemp(), "git_docs.db")
os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
os.environ["JWT_SECRET"] = "test-secret-that-is-long-enough-to-be-ok"
os.environ["APP_SHARED_SECRET"] = ""
os.environ["BOOTSTRAP_ADMIN_USERNAME"] = "admin"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "admin"
os.environ["LDAP_ENABLED"] = "false"
os.environ.setdefault("SCHEMA_DIR", "reference/schema")
os.environ["IMPORT_REFERENCE_ON_FIRST_RUN"] = "true"
os.environ["REFERENCE_DATASETS"] = "[]"
_docs_path = os.path.join(_ref_dir, "notion_docs.json")
os.environ["REFERENCE_NOTION_DOCS_FILE"] = _docs_path
os.environ["NOTION_API_KEY"] = ""
os.environ["NOTION_DATABASE_ID"] = ""
os.environ["DOCS_REPO"] = ""
os.environ["DOCS_REPO_DIR"] = "concepts"
os.environ["DOCS_REPO_BRANCH"] = "main"

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

import sync  # noqa: E402
from api import git_docs, importer, reimport  # noqa: E402
from api.config import settings  # noqa: E402
from api.db import SessionLocal, engine  # noqa: E402
from api.main import app  # noqa: E402
from api.models import Concept, ConceptTaxonomy, Taxonomy  # noqa: E402

REPO = "org/concept-docs"
HEART = """---
status: Publication ready
notion: https://app.notion.com/p/heart_rate
---

# heart_rate

## Clinical

Beats per minute.
# not a heading of ours

- second line

## Caveats

Artefacts during transport.
"""
FILES = {
    "concepts/heart_rate.md": HEART,
    "concepts/unclosed.md": "---\nstatus: never closed\n",
    "concepts/free.md": "Just a sentence.\n",
    "README.md": "# not a concept\n",
}
PULLS = [
    {
        "number": 7,
        "title": "Clarify heart rate artefacts",
        "html_url": f"https://github.com/{REPO}/pull/7",
        "user": {"login": "alice"},
        "draft": False,
        "updated_at": "2026-12-20T10:00:00Z",
        "head": {"sha": "aaa"},
        "base": {"ref": "main"},
    },
    {
        "number": 8,
        "title": "Unrelated README tweak",
        "html_url": f"https://github.com/{REPO}/pull/8",
        "user": {"login": "bob"},
        "draft": True,
        "updated_at": "2026-12-19T10:00:00Z",
        "head": {"sha": "bbb"},
        "base": {"ref": "main"},
    },
    {
        "number": 9,
        "title": "Against another branch",
        "html_url": f"https://github.com/{REPO}/pull/9",
        "user": {"login": "carol"},
        "draft": False,
        "updated_at": "2026-12-18T10:00:00Z",
        "head": {"sha": "ccc"},
        "base": {"ref": "experimental"},
    },
]
PR_FILES = {
    7: [{"filename": "concepts/heart_rate.md", "status": "modified"}],
    8: [{"filename": "README.md", "status": "modified"}],
    9: [{"filename": "concepts/heart_rate.md", "status": "modified"}],
}


def _tarball() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path, text in FILES.items():
            data = text.encode()
            info = tarfile.TarInfo(f"org-concept-docs-abc123/{path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


calls: list[str] = []


def _github(request: httpx.Request) -> httpx.Response:
    calls.append(request.url.path)
    path = request.url.path
    if path == f"/repos/{REPO}/tarball/main":
        return httpx.Response(200, content=_tarball())
    if path == f"/repos/{REPO}/pulls":
        base = request.url.params["base"]
        return httpx.Response(200, json=[p for p in PULLS if p["base"]["ref"] == base])
    if path.startswith(f"/repos/{REPO}/pulls/") and path.endswith("/files"):
        return httpx.Response(200, json=PR_FILES[int(path.split("/")[-2])])
    return httpx.Response(404, json={"message": "Not Found"})


def _mock_client(*_: object) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(_github), follow_redirects=True)


def check(cond: bool, msg: str) -> None:
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)
    print(f"ok   {msg}")


# --- format -------------------------------------------------------------------------------------
doc = git_docs.parse("heart_rate", HEART)
check(doc["status"] == "Publication ready", "front matter status parsed")
check(
    doc["body"] == HEART.split("# heart_rate\n\n", 1)[1].rstrip(),
    "text kept verbatim, without front matter and title",
)
other = "# Other title\n\ntext"
check(
    git_docs.parse("x", other + "\n") == {"body": other, "status": None},
    "no structure required, a different title stays",
)

with TestClient(app) as client:
    git_docs._client = _mock_client  # every GitHub call goes to the fake

    # --- without a docs repository ------------------------------------------------------------
    db = SessionLocal()
    tax = db.scalar(select(Taxonomy).where(Taxonomy.key == settings.default_taxonomy))
    row = db.scalar(
        select(ConceptTaxonomy).where(
            ConceptTaxonomy.taxonomy_id == tax.id, ConceptTaxonomy.identifier == "heart_rate"
        )
    )
    check(row is not None, "reference import created heart_rate")
    cid, tax_id = row.concept_id, tax.id
    db.close()

    token = client.post("/auth/login", json={"username": "admin", "password": "admin"}).json()[
        "access_token"
    ]
    auth = {"Authorization": f"Bearer {token}"}
    r = client.get(f"/concept/id/{cid}/documentation/source", headers=auth)
    check(r.status_code == 200 and r.json()["external"] is False, "no docs repo: edited in the app")
    check(not calls, "no docs repo: GitHub not asked")

    # --- reimport pulls the branch ------------------------------------------------------------
    settings.docs_repo = REPO
    out = io.StringIO()
    with redirect_stdout(out):
        rc = reimport.main()
    check(rc == 0, f"reimport succeeds (rc={rc})")
    written = json.loads(open(_docs_path).read())
    check(set(written) == {"heart_rate", "free", "unclosed"}, "every file read, README ignored")
    check(
        written["heart_rate"]["url"] == f"https://github.com/{REPO}/blob/main/concepts/heart_rate.md",
        "url points at the file on GitHub",
    )
    db = SessionLocal()
    concept = db.get(Concept, cid)
    check("Beats per minute." in concept.doc_body, "documentation applied to the concept")
    check(concept.doc_clinical is None, "the three plain-text fields stay empty")
    check(concept.doc_status == "Publication ready", "status applied")
    db.close()

    r = client.get(
        "/concepts/table", params={"project": "x", "q": "artefacts during"}, headers=auth
    )
    row = r.json()["rows"][0]
    check(row["name"] == "heart_rate" and row["doc_size"] == "S", "text is searched and sized")
    check(row["doc_clinical_excerpt"].startswith("Beats per minute."), "excerpt skips headings")

    # --- open pull requests -------------------------------------------------------------------
    calls.clear()
    r = client.get(f"/concept/id/{cid}/documentation/source", headers=auth)
    body = r.json()
    check(r.status_code == 200 and body["external"] is True, "docs repo reported")
    check(body["name"] == "heart_rate", "concept resolved to its file name")
    check([p["number"] for p in body["pulls"]] == [7], "only PRs on this file, against main")
    check("github.com" not in r.text and REPO not in r.text, "nothing leads to the repository")
    settings.app_shared_secret = "app"  # as the web app asks, which needs no real project
    r = client.get(
        f"/concept/id/{cid}", params={"project": "x"}, headers=auth | {"X-App-Secret": "app"}
    )
    settings.app_shared_secret = ""
    check(r.json()["doc_body"] and REPO not in r.text, "nor does the concept itself")
    first = len(calls)
    client.get(f"/concept/id/{cid}/documentation/source", headers=auth)
    check(len(calls) == first, "second view served from the cache")

    git_docs._pulls_cache = (0.0, git_docs._pulls_cache[1])  # due again
    calls.clear()
    client.get(f"/concept/id/{cid}/documentation/source", headers=auth)
    check(calls == [f"/repos/{REPO}/pulls"], "an unchanged PR's files are not fetched again")

    # --- GitHub failing -----------------------------------------------------------------------
    asked: list[str] = []

    def _html(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, text="<html>proxy login</html>")

    git_docs._client = lambda *_: httpx.Client(transport=httpx.MockTransport(_html))
    git_docs._pulls_cache = (0.0, git_docs._pulls_cache[1])
    for _ in range(3):
        r = client.get(f"/concept/id/{cid}/documentation/source", headers=auth)
        check([p["number"] for p in r.json()["pulls"]] == [7], "failure keeps the last answer")
    check(len(asked) == 1, "a failure is remembered")
    git_docs.reset_cache()
    for _ in range(3):
        r = client.get(f"/concept/id/{cid}/documentation/source", headers=auth)
        check(r.status_code == 200 and r.json()["pulls_error"], "no answer yet: page still works")
    check(len(asked) == 2, "also without an earlier answer")

    # --- a slow GitHub does not hold up the rest ----------------------------------------------
    entered, release, held = threading.Event(), threading.Event(), []

    def _slow(request: httpx.Request) -> httpx.Response:
        held.append(engine.pool.checkedout())
        entered.set()
        release.wait(20)
        return httpx.Response(503)

    git_docs._client = lambda *_: httpx.Client(transport=httpx.MockTransport(_slow))
    git_docs.reset_cache()
    first_view = threading.Thread(
        target=lambda: client.get(f"/concept/id/{cid}/documentation/source", headers=auth)
    )
    first_view.start()
    entered.wait(10)
    started = time.monotonic()
    r = client.get(f"/concept/id/{cid}/documentation/source", headers=auth)
    check(r.json()["pulls_error"] and time.monotonic() - started < 5, "a second view does not wait")
    check(held == [0], "no database connection is held while GitHub is asked")
    release.set()
    first_view.join()

    # --- several names for one concept --------------------------------------------------------
    git_docs._client = _mock_client
    git_docs.reset_cache()
    db = SessionLocal()
    db.add(ConceptTaxonomy(taxonomy_id=tax_id, concept_id=cid, identifier="a_hr"))
    db.commit()
    db.close()
    body = client.get(f"/concept/id/{cid}/documentation/source", headers=auth).json()
    check(body["name"] == "heart_rate", "the documented name wins over an earlier one")
    check([p["number"] for p in body["pulls"]] == [7], "its pull request is listed")

    # --- a retired name keeps its documentation while the file is there -----------------------
    db = SessionLocal()
    old = db.scalar(select(ConceptTaxonomy).where(ConceptTaxonomy.identifier == "heart_rate"))
    old.deprecated_at = datetime(2026, 1, 1)
    db.commit()
    reimport.pull_git_docs()
    importer._apply_notion_docs(db, db.get(Taxonomy, tax_id), pathlib.Path(_docs_path))
    check(db.get(Concept, cid).doc_body is not None, "a renamed concept keeps its documentation")
    old.deprecated_at = None
    db.commit()
    db.close()

    # --- a pull request with many files --------------------------------------------------------
    many = [{"filename": f"concepts/c{i}.md", "status": "modified"} for i in range(150)]

    def _many(request: httpx.Request) -> httpx.Response:
        start = 100 * (int(request.url.params["page"]) - 1)
        return httpx.Response(200, json=many[start : start + 100])

    with httpx.Client(transport=httpx.MockTransport(_many)) as http:
        check(len(git_docs._touched(http, "https://api.github.com/x")) == 150, "all its files count")

    # --- deleting a file, and an empty repository ---------------------------------------------
    del FILES["concepts/heart_rate.md"]
    with redirect_stdout(io.StringIO()):
        check(reimport.main() == 0, "reimport after deleting the file")
    db = SessionLocal()
    concept = db.get(Concept, cid)
    check(
        (concept.doc_body, concept.doc_status, concept.notion_url) == (None, None, None),
        "deleting the file removes the documentation",
    )
    db.close()
    settings.docs_repo_dir = "typo"
    with redirect_stdout(io.StringIO()):
        check(reimport.main() == 2, "a directory without files aborts instead of clearing")
    settings.docs_repo_dir = "concepts"

    # --- docs repository switched off again ---------------------------------------------------
    settings.docs_repo = ""
    r = client.patch(
        f"/concept/id/{cid}/documentation", json={"doc_body": "Edited in app."}, headers=auth
    )
    check(r.status_code == 200 and r.json()["doc_body"] == "Edited in app.", "body editable in app")

# --- the sidecar's copy ---------------------------------------------------------------------------
sync.DOCS_REPO, sync.TARGET_DIR = REPO, pathlib.Path(tempfile.mkdtemp())
samples = [HEART, "\ufeff" + HEART, "---\nopen\n", "plain", "", "# x\n\nbody\n", "---\r\nstatus: a\r\n---\r\nt"]
check(
    all(sync.parse_concept_doc("x", t) == git_docs.parse("x", t) for t in samples),
    "sidecar and api parse alike",
)
settings.docs_repo = REPO
FILES["concepts/bom.md"] = "\ufeff---\nstatus: Done\n---\ntext\n"
reimports: list[int] = []
fail = [True]


def _trigger(_client: httpx.Client) -> None:
    reimports.append(1)
    if fail[0]:
        raise RuntimeError("api down")


def _sidecar(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/commits/main"):
        return httpx.Response(200, json={"sha": "abc"})
    return httpx.Response(200, content=_tarball())


sync.trigger_reimport = _trigger
with httpx.Client(transport=httpx.MockTransport(_sidecar)) as http:
    try:
        sync.git_docs_once(http, None)
        check(False, "a failed reimport propagates, so the commit is retried")
    except RuntimeError:
        check(True, "a failed reimport propagates, so the commit is retried")
    fail[0] = False
    check(sync.git_docs_once(http, None) == "abc", "sidecar publishes the commit")
    sync.git_docs_once(http, "abc")
    check(len(reimports) == 2, "an unchanged branch triggers nothing")
written = json.loads((sync.TARGET_DIR / "notion_docs.json").read_text())
check(written == git_docs.docs_from_tarball(_tarball()), "sidecar and api write the same export")
check(written["bom"] == {"body": "text", "status": "Done", "url": git_docs.file_url("bom")}, "BOM ignored")

print("all git docs checks passed")
