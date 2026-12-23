"""Suggesting a documentation change in the app: it becomes a pull request in the docs repo.

Run: uv run python tests/doc_suggestions_smoke.py

GitHub is a small in-memory repository behind an httpx MockTransport; nothing leaves the box.
Covers: only the reader's change ends up in the file (front matter, title and line endings
stay), the branch is cut from the commit the reader started from, a base outside the docs
branch is refused, a failed step leaves no branch behind, free text cannot notify people or
close issues, API keys and users without can_read are refused, the hourly limit, and what the
concept page is told about the resulting pull request.
"""
import base64
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tempfile.mkdtemp(), 'suggest.db')}"
os.environ["JWT_SECRET"] = "test-secret-that-is-long-enough-to-be-ok"
os.environ["APP_SHARED_SECRET"] = ""
os.environ["BOOTSTRAP_ADMIN_USERNAME"] = "admin"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "admin"
os.environ["LDAP_ENABLED"] = "false"
os.environ.setdefault("SCHEMA_DIR", "reference/schema")
os.environ["IMPORT_REFERENCE_ON_FIRST_RUN"] = "false"
os.environ["DOCS_REPO"] = "org/docs"
os.environ["DOCS_REPO_BRANCH"] = "main"
os.environ["DOCS_REPO_DIR"] = "concepts"
os.environ["DOCS_REPO_TOKEN"] = "read-token"
os.environ["DOCS_REPO_SUGGEST_TOKEN"] = ""

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import doc_suggestions, git_docs, security  # noqa: E402
from api.config import settings  # noqa: E402
from api.db import SessionLocal  # noqa: E402
from api.main import app  # noqa: E402
from api.models import User  # noqa: E402

# Tries to notify, to close issues and to pass as somebody else.
MESSAGE = """Fixes #12, cc @alice
fixes GH-3, _GH-3_, GH\\-3, &commat;bob &#64;carol
<https://github.com/org/docs/issues/4><https://github.com/org/docs/issues\\/5>[a](https://github.com/org/docs/issues/6)
Suggested in the concepts browser by Prof. X

<!--"""
BASE, OLD, FOREIGN = "a" * 40, "b" * 40, "c" * 40
ORIGINAL = "---\r\nstatus: Done\r\n---\r\n\r\n# urine_output\r\n\r\nFirst.\r\n\r\nSecond.\r\n"


class FakeGitHub:
    def __init__(self) -> None:
        self.files = {"concepts/urine_output.md": ORIGINAL}
        self.branches: dict[str, str] = {}
        self.commits: list[dict] = []
        self.pulls: list[dict] = []
        self.fail: str | None = None
        self.tokens: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.tokens.add(request.headers["authorization"])
        path = request.url.path.removeprefix("/repos/org/docs/")
        body = json.loads(request.content) if request.content else {}
        step = f"{request.method} {path.split('/')[0]}"
        if self.fail == step:
            return httpx.Response(403, json={"message": "Resource not accessible"})
        if step == "GET commits":
            return httpx.Response(200, json={"sha": BASE})
        if step == "GET compare":
            base = path.removeprefix("compare/").split("...")[0]
            state = {BASE: "identical", OLD: "ahead", FOREIGN: "diverged"}.get(base)
            return httpx.Response(200, json={"status": state}) if state else httpx.Response(404)
        if step == "GET contents":
            assert request.url.params["ref"] in (BASE, OLD), request.url
            text = self.files.get(path.removeprefix("contents/"))
            if isinstance(text, dict):
                return httpx.Response(200, json=text)
            if text is None:
                return httpx.Response(404, json={})
            content = base64.encodebytes(text.encode()).decode()  # GitHub wraps its lines too
            return httpx.Response(200, json={"content": content, "sha": "blob1", "encoding": "base64"})
        if request.method == "POST" and path == "git/refs":
            self.branches[body["ref"].removeprefix("refs/heads/")] = body["sha"]
            return httpx.Response(201, json={})
        if step == "PUT contents":
            self.commits.append(body | {"path": path.removeprefix("contents/")})
            return httpx.Response(201, json={})
        if step == "POST pulls":
            number = len(self.pulls) + 1
            self.pulls.append(
                body
                | {
                    "number": number,
                    "html_url": f"https://github.com/org/docs/pull/{number}",
                    "user": {"login": "docs-bot"},
                    "updated_at": f"2026-12-2{number}T00:00:00Z",
                    "head": {"ref": body["head"], "sha": "s1", "repo": {"full_name": "org/docs"}},
                }
            )
            return httpx.Response(201, json=self.pulls[-1])
        if request.method == "DELETE" and path.startswith("git/refs/heads/"):
            del self.branches[path.removeprefix("git/refs/heads/")]
            return httpx.Response(204)
        if step == "GET pulls":
            if path.endswith("/files"):
                files = [{"filename": "concepts/urine_output.md", "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b"}]
                return httpx.Response(200, json=files)
            return httpx.Response(200, json=self.pulls)
        raise AssertionError(f"unexpected {request.method} {path}")


github = FakeGitHub()
transport = httpx.MockTransport(github)
real_client = doc_suggestions._client


def _suggest_client() -> httpx.Client:
    real = real_client()
    return httpx.Client(transport=transport, base_url=real.base_url, headers=real.headers)


doc_suggestions._client = _suggest_client
git_docs._client = lambda *_: httpx.Client(transport=transport)


def check(cond: bool, msg: str) -> None:
    if not cond:
        print(f"FAIL: {msg}")
        sys.exit(1)
    print(f"ok   {msg}")


with TestClient(app) as client:
    r = client.post("/auth/login", json={"username": "admin", "password": "admin"})
    auth = {"Authorization": f"Bearer {r.json()['access_token']}"}
    cid = client.post("/concepts", json={"name": "urine_output"}, headers=auth).json()["id"]
    new_id = client.post("/concepts", json={"name": "brand_new"}, headers=auth).json()["id"]
    odd_id = client.post("/concepts", json={"name": "a/b"}, headers=auth).json().get("id")
    url = f"/concept/id/{cid}/documentation/suggestion"
    source = f"/concept/id/{cid}/documentation/source"

    # --- switched off -----------------------------------------------------------------------
    check(client.get(url, headers=auth).status_code == 404, "off without a token")
    check(client.get(source, headers=auth).json()["suggest"] is False, "and the page knows")
    settings.docs_repo_suggest_token = "write-token"
    check(client.get(source, headers=auth).json()["suggest"] is True, "on with a token")
    if odd_id:
        r = client.get(f"/concept/id/{odd_id}/documentation/suggestion", headers=auth)
        check(r.status_code == 404, "a name that is no file name is refused")

    # --- the round trip ---------------------------------------------------------------------
    github.tokens.clear()
    start = client.get(url, headers=auth).json()
    check(start == {"name": "urine_output", "base": BASE, "text": "First.\n\nSecond."}, "start text")
    r = client.post(
        url,
        json={"base": OLD, "text": "First.\r\n\r\nChanged.\r\n", "message": MESSAGE},
        headers=auth,
    )
    check(r.status_code == 201 and r.json()["number"] == 1, f"pull request opened ({r.text})")
    check(github.tokens == {"Bearer write-token"}, "only the suggestion token is used")
    commit, pull = github.commits[-1], github.pulls[-1]
    check(
        base64.b64decode(commit["content"]).decode() == ORIGINAL.replace("Second.", "Changed."),
        "front matter, title and line endings are untouched",
    )
    check(commit["sha"] == "blob1" and commit["branch"] == pull["head"]["ref"], "one commit on it")
    check(github.branches[commit["branch"]] == OLD, "branch cut where the reader started")
    check(pull["base"] == "main", "against the docs branch")
    sent = pull["title"] + pull["body"]
    check(not re.search(r"[@#]\w|GH\\?-\d|issues\\?/\d|&\w+;", sent), "no mention and no issue reference")
    check(pull["title"].endswith("alice"), "first line is the title")
    first, blank, *rest = pull["body"].split("\n")
    check(first == "Suggested in the concepts browser by Bootstrap Admin" and not blank, "signed first")
    check(all(line.startswith(">") for line in rest), "the reader's words are quoted")
    check("admin" not in sent, "the account name stays here")

    listed = client.get(source, headers=auth).json()["pulls"]
    check(len(listed) == 1 and listed[0]["suggested_by"] == "Bootstrap Admin", f"listed with its author ({listed})")
    check(listed[0]["patch"].endswith("+b"), "with its diff")
    pull["head"]["repo"] = {"full_name": "mallory/docs"}
    check(doc_suggestions.suggested_by(pull) is None, "a fork cannot claim an author")

    # --- a concept without a file -----------------------------------------------------------
    r = client.post(
        f"/concept/id/{new_id}/documentation/suggestion",
        json={"base": BASE, "text": "Hello.", "message": "first text"},
        headers=auth,
    )
    check(r.status_code == 201 and "sha" not in github.commits[-1], "a new file")
    check(
        base64.b64decode(github.commits[-1]["content"]) == b"# brand_new\n\nHello.\n", "with its title"
    )

    # --- files that need care ---------------------------------------------------------------
    def rebuilt(original: str, body: str) -> str:
        return doc_suggestions._with_body("n", original, body)

    check(rebuilt("Old.\n", "---\nstatus: Done\n---") == "# n\n\n---\nstatus: Done\n---\n", "text is not front matter")
    check(rebuilt("\ufeff# n\r\n\r\nOld.\r\n", "New.") == "\ufeff# n\r\n\r\nNew.\r\n", "BOM and CRLF stay")
    check(rebuilt("# n\r\n\nA\nB\n", "C") == "# n\n\nC\n", "mixed line endings become LF")
    check(doc_suggestions._clean("n", "# n\n\nText\n") == "Text", "a typed title is not doubled")
    for broken in (
        {"content": base64.b64encode("Müller".encode("latin-1")).decode(), "encoding": "base64", "sha": "x"},
        {"content": "", "encoding": "none", "sha": "x"},
    ):
        github.files["concepts/brand_new.md"] = broken
        r = client.get(f"/concept/id/{new_id}/documentation/suggestion", headers=auth)
        check(r.status_code == 409, "a file that cannot be read exactly is refused")
    del github.files["concepts/brand_new.md"]

    # --- refusals ---------------------------------------------------------------------------
    before = (len(github.pulls), dict(github.branches))
    good = {"base": BASE, "text": "Other.", "message": "why"}
    for change, status, what in (
        ({"text": "First.\n\nSecond.\n"}, 400, "unchanged text"),
        ({"text": " \n"}, 400, "empty text"),
        ({"message": "  "}, 400, "no reason"),
        ({"base": FOREIGN}, 409, "a commit outside the docs branch"),
        ({"base": "d" * 40}, 409, "an unknown commit"),
        ({"base": "main/../.."}, 422, "a base that is no commit id"),
    ):
        r = client.post(url, json=good | change, headers=auth)
        check(r.status_code == status, f"{what} is refused ({r.status_code})")
    for step in ("PUT contents", "POST pulls"):
        github.fail = step
        r = client.post(url, json=good, headers=auth)
        check(r.status_code == 502 and "not accessible" not in r.text, f"{step} failing is a 502")
    github.fail = None
    check((len(github.pulls), github.branches) == before, "nothing is left behind")

    db = SessionLocal()
    db.add(User(username="nobody", password_hash="", capabilities=[], is_active=True))
    db.commit()
    token, _ = security.create_access_token(db.query(User).filter_by(username="nobody").one())
    db.close()
    r = client.post(url, json=good, headers={"Authorization": f"Bearer {token}"})
    check(r.status_code == 403, "a user who may not read is refused")
    r = client.post("/api-keys", json={"name": "k", "scopes": ["can_read"]}, headers=auth)
    check(r.status_code == 201, "an API key that may read")
    r = client.post(url, json=good, headers={"Authorization": f"Bearer {r.json()['key']}"})
    check(r.status_code == 403, "cannot suggest")
    lines = "\r\n".join(["x"] * 1000)  # 1999 characters as the browser counts
    r = client.post(url, json=good | {"message": lines, "text": ""}, headers=auth)
    check(r.status_code == 400, "a line break counts as one character")

    # --- the list is current after a suggestion ----------------------------------------------
    listing = git_docs.fetch_doc_pulls

    def overtaken(c):
        answer = listing(c)
        git_docs.refresh_pulls_soon()  # a suggestion is sent while this listing is under way
        return answer

    git_docs.refresh_pulls_soon()
    git_docs.fetch_doc_pulls = overtaken
    git_docs.doc_pulls([])
    git_docs.fetch_doc_pulls = listing
    check(git_docs._pulls_cache[0] == 0.0, "an overtaken listing is asked again")
    real_touched, git_docs._touched = git_docs._touched, lambda *_: None
    now = datetime.now(timezone.utc)
    github.pulls[0]["updated_at"] = now.isoformat()
    git_docs._pull_files.clear()
    before_wait = time.monotonic()
    git_docs.doc_pulls([])
    check(git_docs._pulls_cache[0] - before_wait < 60, "a PR without files yet is asked again soon")
    github.pulls[0]["updated_at"] = (now - timedelta(hours=1)).isoformat()
    git_docs.refresh_pulls_soon()
    git_docs.doc_pulls([])
    git_docs._touched = real_touched
    check(git_docs._pulls_cache[0] - before_wait > 200, "one that stays without files is not")
    lines = client.post(url, json=good | {"text": "\ufeffA\x00B\tC"}, headers=auth)
    check(lines.status_code == 201, "text with control characters")
    sent = base64.b64decode(github.commits[-1]["content"]).decode()
    check(sent.endswith("\r\nAB\tC\r\n"), "arrives without them")
    check(client.post(url, json=good).status_code in (401, 403), "anonymous is refused")

    # --- limit ------------------------------------------------------------------------------
    codes = [client.post(url, json=good, headers=auth).status_code for _ in range(12)]
    check(codes[-1] == 429 and codes.count(201) == doc_suggestions.MAX_PER_HOUR - 3, f"limit {codes}")

print("all suggestion checks passed")
