"""MCP server + MCP token smoke test. Run: uv run python tests/mcp_smoke.py

`/mcp` is registered at import time from `MCP_ENABLED`, so the two states run in two processes:
this script re-runs itself with `--off` for the disabled half, then runs the enabled half.

Off: `/mcp` 404, `GET /api-keys/mcp` says `enabled:false`, `POST /api-keys/mcp` 404.

On, against a temp SQLite DB with real HTTP calls through the TestClient:
* token API: create (non-admin, admin) ⇒ `cmk_`, `kind='mcp'`, owner-default scopes, unpinned,
  bound to the project; unknown / deleted / unlicensed project ⇒ 400; expiry required, 1..365;
  list in `GET /api-keys/mcp`, never in `GET /api-keys`; revoke via `DELETE /api-keys/{id}`.
* protocol: `initialize`, `tools/list`, every tool's happy path, a request with the newest
  (2026) protocol version, Host (421) and Origin (403) checks.
* `py` withheld for a `can_read` owner exactly as REST does it (same payload).
* the kind wall both ways (`cak_` on /mcp, `cmk_` on REST, and `resolve_key` directly).
* live checks: revoked, expired, owner inactive, owner lost `create_api_key` (and works again
  after a re-grant), project deleted, license outdated.
* audit: one row per `tools/call` (user, project, external, auth `mcp`, concept columns, tool
  in detail), none for `initialize` / `tools/list`; `last_used_at` stamped.
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
from datetime import timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

OFF = "--off" in sys.argv

os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tempfile.mkdtemp(), 'mcp.db')}"
os.environ["JWT_SECRET"] = "test-secret-that-is-at-least-32-bytes-long!!"
os.environ["APP_SHARED_SECRET"] = ""
os.environ["BOOTSTRAP_ADMIN_USERNAME"] = "admin"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "admin"
os.environ.setdefault("SCHEMA_DIR", "reference/schema")
os.environ["IMPORT_REFERENCE_ON_FIRST_RUN"] = "false"
os.environ["LDAP_ENABLED"] = "false"
os.environ["FILE_DIR"] = tempfile.mkdtemp()
# The TestClient sends `Host: testserver`; the default allowlist is FRONTEND_ORIGIN's host.
os.environ["FRONTEND_ORIGIN"] = "http://testserver"
os.environ["MCP_PUBLIC_URL"] = ""
os.environ["MCP_ALLOWED_HOSTS"] = ""
os.environ["MCP_ENABLED"] = "false" if OFF else "true"

import warnings  # noqa: E402

warnings.filterwarnings("ignore")

if not OFF:
    # The disabled half first, in its own process (module state differs).
    done = subprocess.run([sys.executable, os.path.abspath(__file__), "--off"], cwd=ROOT)
    assert done.returncode == 0, "mcp_smoke --off failed"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from api import security  # noqa: E402
from api.db import SessionLocal  # noqa: E402
from api.main import app  # noqa: E402
from api.models import ApiKey, AuditLog, License, Project, User, _utcnow  # noqa: E402


def login(c: TestClient, username: str, password: str = "pw") -> dict:
    r = c.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"authorization": f"Bearer {r.json()['access_token']}"}


def make_user(username: str, caps: list[str]) -> int:
    with SessionLocal() as db:
        u = User(
            username=username,
            password_hash=security.hash_password("pw"),
            capabilities=caps,
            is_active=True,
        )
        db.add(u)
        db.commit()
        return u.id


def set_user(user_id: int, **fields) -> None:
    with SessionLocal() as db:
        u = db.get(User, user_id)
        for k, v in fields.items():
            setattr(u, k, v)
        db.commit()


# --- MCP off ---------------------------------------------------------------------------------

if OFF:
    # MCP off never loads the SDK or the MCP module.
    assert "api.mcp_server" not in sys.modules, "api.mcp_server imported with MCP off"
    assert not [m for m in sys.modules if m == "mcp" or m.startswith("mcp.")], "SDK loaded"
    with TestClient(app) as c:
        h = login(c, "admin", "admin")
        assert c.post("/mcp", headers=h, json={}).status_code == 404
        assert c.get("/mcp", headers=h).status_code == 404
        r = c.get("/api-keys/mcp", headers=h)
        assert r.status_code == 200, r.text
        info = r.json()
        assert info["enabled"] is False and info["url"] is None and info["tokens"] == [], info
        assert info["server_name"] == "concepts-browser", info
        p = c.post("/projects", headers=h, json={"name": "study", "accept_license": True}).json()
        r = c.post(
            "/api-keys/mcp", headers=h,
            json={"name": "t", "project_id": p["id"], "expires_in_days": 30},
        )
        assert r.status_code == 404, r.text
        # /auth/me tells the app to hide the MCP UI.
        assert c.get("/auth/me", headers=h).json()["mcp_enabled"] is False
    print("mcp_smoke --off: OK")
    sys.exit(0)


# --- MCP on ----------------------------------------------------------------------------------

from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS, LATEST_MODERN_VERSION  # noqa: E402

from api.deps import resolve_key  # noqa: E402
from fastapi import HTTPException  # noqa: E402

LEGACY = HANDSHAKE_PROTOCOL_VERSIONS[-1]  # newest handshake (2025) version
ACCEPT = "application/json, text/event-stream"
ND = {"type": "native_dynamic", "table_name": "d", "where_clause": "x = 1"}
CODE = "def v(var, cohort):\n    return var\n"
TOOLS = {
    "search_concepts", "get_concept", "get_concept_history",
    "list_sources", "list_taxonomies", "get_type_schema",
}

_ids = iter(range(1, 10_000))


def rpc(c, token, method, params=None, *, version=LEGACY, headers=None):
    """POST one JSON-RPC request to /mcp; returns the raw response."""
    h = {"authorization": f"Bearer {token}", "accept": ACCEPT, "content-type": "application/json"}
    if method != "initialize":
        h["mcp-protocol-version"] = version
    h.update(headers or {})
    body = {"jsonrpc": "2.0", "id": next(_ids), "method": method}
    if params is not None:
        body["params"] = params
    return c.post("/mcp", headers=h, json=body)


def initialize(c, token):
    return rpc(c, token, "initialize", {
        "protocolVersion": LEGACY, "capabilities": {},
        "clientInfo": {"name": "smoke", "version": "1"},
    })


def call(c, token, name, arguments=None, **kw):
    """tools/call; returns (is_error, parsed JSON or error text)."""
    r = rpc(c, token, "tools/call", {"name": name, "arguments": arguments or {}}, **kw)
    assert r.status_code == 200, (name, r.status_code, r.text)
    result = r.json()["result"]
    text = result["content"][0]["text"]
    if result["isError"]:
        return True, text
    import json

    return False, json.loads(text)


def mcp_rows() -> list[AuditLog]:
    with SessionLocal() as db:
        rows = db.scalars(
            select(AuditLog).where(AuditLog.auth_method == "mcp").order_by(AuditLog.id)
        ).all()
        db.expunge_all()
        return rows


def audit_count() -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.count(AuditLog.id)))


with TestClient(app) as c:
    admin_h = login(c, "admin", "admin")

    # --- fixtures: a concept with a snippet, users, projects --------------------------------
    assert c.post("/concepts", headers=admin_h, json={"name": "mcp_var"}).status_code == 201
    draft = c.post(
        "/concept/corr_v1/mcp_var/drafts", headers=admin_h,
        json={"source": "cub_hdp", "empty": True, "type": "native_dynamic",
              "json": ND, "py": CODE},
    )
    assert draft.status_code == 201, draft.text
    pub = c.post(
        f"/concept/corr_v1/mcp_var/drafts/{draft.json()['id']}/publish",
        headers=admin_h, json={},
    )
    assert pub.status_code == 200, pub.text

    reader_id = make_user("reader", ["can_read", "create_api_key"])
    deep_id = make_user("deep", ["can_read_detail", "create_api_key"])
    make_user("nokeys", ["can_read"])
    # Holds `create_api_key` but cannot read: the token is valid, the tools refuse.
    make_user("keyonly", ["create_api_key"])
    reader_h, deep_h = login(c, "reader"), login(c, "deep")

    proj = c.post("/projects", headers=admin_h, json={"name": "study", "accept_license": True})
    assert proj.status_code == 201, proj.text
    project_id = proj.json()["id"]
    gone = c.post("/projects", headers=admin_h, json={"name": "gone", "accept_license": True})
    assert c.post(f"/projects/{gone.json()['id']}/delete", headers=admin_h).status_code in (200, 204)
    unlic = c.post("/projects", headers=admin_h, json={"name": "unlic", "accept_license": True})
    with SessionLocal() as db:
        db.get(Project, unlic.json()["id"]).license_approval = 0
        db.commit()

    # --- /auth/me ----------------------------------------------------------------------------
    assert c.get("/auth/me", headers=reader_h).json()["mcp_enabled"] is True
    assert c.get("/auth/me", headers=login(c, "nokeys")).json()["mcp_enabled"] is False

    # --- token API ---------------------------------------------------------------------------
    def create(h, project=project_id, days=90, name="claude"):
        return c.post(
            "/api-keys/mcp", headers=h,
            json={"name": name, "project_id": project, "expires_in_days": days},
        )

    r = create(reader_h)
    assert r.status_code == 201, r.text
    reader_tok = r.json()
    assert reader_tok["token"].startswith("cmk_"), reader_tok
    assert reader_tok["key_prefix"] == reader_tok["token"][:12], reader_tok
    assert reader_tok["kind"] == "mcp" and reader_tok["scopes"] == ["can_read"], reader_tok
    assert reader_tok["scopes_pinned"] is False, reader_tok
    assert reader_tok["project_id"] == project_id and reader_tok["project_name"] == "study"
    assert reader_tok["url"] == "http://testserver/mcp", reader_tok
    assert reader_tok["expires_at"] is not None and reader_tok["last_used_at"] is None
    READER = reader_tok["token"]

    deep_tok = create(deep_h).json()
    assert deep_tok["scopes"] == ["can_read_detail"], deep_tok
    DEEP = deep_tok["token"]

    # Admins get the owner default too, unpinned (never write scopes).
    admin_tok = create(admin_h).json()
    assert admin_tok["scopes"] == security.default_key_scopes(["can_admin"]), admin_tok
    assert admin_tok["scopes_pinned"] is False, admin_tok

    # Refusals: no capability, bad project, bad expiry.
    assert create(login(c, "nokeys")).status_code == 403
    assert create(reader_h, project="no-such-project").status_code == 400
    r = create(reader_h, project=gone.json()["id"])
    assert r.status_code == 400 and "deleted" in r.json()["detail"], r.text
    r = create(reader_h, project=unlic.json()["id"])
    assert r.status_code == 400 and "license" in r.json()["detail"], r.text
    for days in (0, 366):
        assert create(reader_h, days=days).status_code == 422, days
    r = c.post("/api-keys/mcp", headers=reader_h, json={"name": "x", "project_id": project_id})
    assert r.status_code == 422, r.text

    # Listing: MCP tokens in /api-keys/mcp only, newest first, no plaintext.
    info = c.get("/api-keys/mcp", headers=reader_h).json()
    assert info["enabled"] is True and info["url"] == "http://testserver/mcp", info
    assert info["server_name"] == "concepts-browser", info
    assert [t["id"] for t in info["tokens"]] == [reader_tok["id"]], info
    assert "token" not in info["tokens"][0] and info["tokens"][0]["kind"] == "mcp"
    assert c.get("/api-keys", headers=reader_h).json() == []
    rest_key = c.post("/api-keys", headers=reader_h, json={"name": "rest"}).json()
    assert [k["kind"] for k in c.get("/api-keys", headers=reader_h).json()] == ["api"]
    assert len(c.get("/api-keys/mcp", headers=reader_h).json()["tokens"]) == 1

    # --- protocol: initialize, tools/list (no audit rows) -----------------------------------
    before = audit_count()
    r = initialize(c, READER)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json"), r.headers
    result = r.json()["result"]
    assert result["serverInfo"]["name"] == "concepts-browser", result
    assert "tools" in result["capabilities"], result
    r = rpc(c, READER, "tools/list")
    assert r.status_code == 200, r.text
    assert {t["name"] for t in r.json()["result"]["tools"]} == TOOLS, r.text
    # A notification is acknowledged and leaves no row either.
    h = {"authorization": f"Bearer {READER}", "accept": ACCEPT, "mcp-protocol-version": LEGACY}
    r = c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status_code == 202, (r.status_code, r.text)
    assert audit_count() == before, "initialize / tools/list / notifications must not be audited"

    # last_used_at stamped by MCP use.
    info = c.get("/api-keys/mcp", headers=reader_h).json()
    assert info["tokens"][0]["last_used_at"] is not None, info

    # --- every tool, happy path, one audit row each -----------------------------------------
    rows_before = len(mcp_rows())

    err, hits = call(c, READER, "search_concepts", {"query": "mcp_v", "limit": 5})
    assert not err and hits[0]["matches"][0]["identifier"] == "mcp_var", hits
    concept_id = hits[0]["concept_id"]

    err, by_name = call(c, READER, "get_concept", {"name": "mcp_var"})
    assert not err and len(by_name) == 1 and by_name[0]["id"] == concept_id, by_name
    block = by_name[0]["sources"]["cub_hdp"]
    assert block["json"] == ND, block

    # Locked py: a can_read token gets exactly what REST gives a can_read caller.
    assert block["py"] is None and block["py_locked"] is True, block
    rest = c.get("/concept/corr_v1/mcp_var", headers=login(c, "nokeys"),
                 params={"project": "internal"})
    assert rest.status_code == 200 and rest.headers.get("X-Concepts-Locked"), rest.text
    assert by_name == rest.json(), "MCP get_concept must match the REST payload"

    # can_read_detail token: the snippet comes through, again identical to REST.
    err, deep = call(c, DEEP, "get_concept", {"id": concept_id, "version": 1})
    assert not err and deep[0]["sources"]["cub_hdp"]["py"] == CODE, deep
    assert deep[0]["sources"]["cub_hdp"]["py_locked"] is False, deep
    rest = c.get(f"/concept/id/{concept_id}", headers=deep_h,
                 params={"project": "internal", "v": 1})
    assert deep == [rest.json()], "MCP get_concept by id must match the REST payload"

    err, as_of = call(c, READER, "get_concept",
                      {"name": "mcp_var", "taxonomy": "corr_v1", "date": "2999-01-01"})
    assert not err and as_of[0]["id"] == concept_id, as_of

    err, history = call(c, READER, "get_concept_history", {"name": "mcp_var"})
    assert not err and history[0]["version"] == 1 and history[0]["source"] == "cub_hdp", history
    rest = c.get("/concept/corr_v1/mcp_var/history", headers=reader_h,
                 params={"project": "internal"})
    assert history == rest.json(), history
    err, history_id = call(c, READER, "get_concept_history", {"id": concept_id})
    assert not err and history_id == history, history_id

    err, sources = call(c, READER, "list_sources")
    assert not err and "cub_hdp" in {s["key"] for s in sources}, sources
    assert sources == c.get("/sources", headers=reader_h).json()

    err, taxonomies = call(c, READER, "list_taxonomies")
    assert not err and "corr_v1" in {t["key"] for t in taxonomies}, taxonomies

    err, schema = call(c, READER, "get_type_schema",
                       {"source": "cub_hdp", "type": "native_dynamic"})
    assert not err and isinstance(schema, dict) and schema, schema
    assert schema == c.get("/sources/cub_hdp/schema/native_dynamic", headers=reader_h).json()

    # Errors from the reused REST code come back as tool errors with their message.
    err, text = call(c, READER, "get_concept", {"name": "nope"})
    assert err and "not found" in text, text
    err, text = call(c, READER, "get_concept", {"name": "mcp_var", "id": concept_id})
    assert err and "exactly one" in text, text
    err, text = call(c, READER, "get_concept", {"name": "mcp_var", "version": 1, "date": "2020-01-01"})
    assert err and "at most one" in text, text
    err, text = call(c, READER, "get_concept", {"name": "mcp_var", "date": "not-a-date"})
    assert err and "Invalid date" in text, text
    err, text = call(c, READER, "search_concepts", {"query": "x", "limit": 51})
    assert err and "limit" in text, text
    err, text = call(c, READER, "get_type_schema", {"source": "cub_hdp", "type": "nope"})
    assert err and "No schema" in text, text

    # --- audit: one row per tools/call ------------------------------------------------------
    rows = mcp_rows()[rows_before:]
    assert len(rows) == 15, [(r.path, (r.detail or {}).get("mcp_tool")) for r in rows]
    for row in rows:
        assert row.project_id == project_id, row.project_id
        assert row.client_type == "external" and row.auth_method == "mcp", row
        assert row.path == "/mcp" and row.method == "POST" and row.status_code == 200, row
        assert row.detail.get("mcp_tool") in TOOLS, row.detail
    first = rows[0]
    assert first.user_id == reader_id and first.detail["mcp_arguments"] == {
        "query": "mcp_v", "limit": 5
    }, first.detail
    read = rows[1]  # get_concept by name
    assert read.detail["mcp_tool"] == "get_concept", read.detail
    assert (read.concept_id, read.concept_name, read.taxonomy, read.concept_version) == (
        concept_id, "mcp_var", "corr_v1", 1
    ), (read.concept_id, read.concept_name, read.taxonomy, read.concept_version)
    assert read.detail["selector"] == {"v": None, "date": None, "draft": None}, read.detail
    assert rows[2].user_id == deep_id and rows[2].detail["selector"]["v"] == 1
    assert rows[9].detail.get("mcp_error"), rows[9].detail  # the first error case
    assert "mcp_error" not in rows[1].detail

    # --- review round 1: oversized input, SDK-refused calls, crashes -----------------------
    def last_row() -> AuditLog:
        return mcp_rows()[-1]

    # Oversized arguments are refused, and the audit row stays small.
    n = len(mcp_rows())
    err, text = call(c, READER, "get_concept", {"name": "x" * 200_000})
    assert err and "too long" in text and len(text) < 1000, text[:200]
    err, text = call(c, READER, "search_concepts", {"query": "q" * 201})
    assert err and "too long" in text, text
    err, text = call(c, READER, "get_type_schema", {"source": "s" * 65, "type": "t"})
    assert err and "too long" in text, text
    rows = mcp_rows()
    assert len(rows) == n + 3, len(rows)
    big = rows[n]
    assert len(json.dumps(big.detail)) < 2000, len(json.dumps(big.detail))
    assert big.detail["mcp_arguments"]["name"].endswith("[truncated, 200000 chars]")
    assert "too long" in big.detail["mcp_error"], big.detail

    # Integers SQLite cannot bind are a normal tool error, not an internal one; the largest it
    # can bind is simply not found.
    n = len(mcp_rows())
    for tool, arguments, field in [
        ("get_concept", {"id": 2**63}, "id"),
        ("get_concept", {"id": -(2**63) - 1}, "id"),
        ("get_concept", {"id": 10**2000}, "id"),
        ("get_concept", {"name": "any_dialysis", "version": 2**63}, "version"),
        ("get_concept_history", {"id": 2**63}, "id"),
    ]:
        err, text = call(c, READER, tool, arguments)
        assert err and f"'{field}' is out of range" in text, (tool, field, text[:200])
    rows = mcp_rows()
    assert len(rows) == n + 5, len(rows)
    assert all("out of range" in r.detail["mcp_error"] for r in rows[n:]), rows[-1].detail
    assert all(len(json.dumps(r.detail)) < 2000 for r in rows[n:])
    err, text = call(c, READER, "get_concept", {"id": 2**63 - 1})
    assert err and "not found" in text.lower(), text

    # Calls the SDK refuses before the tool body runs still get a row (marked by the gate).
    n = len(mcp_rows())
    r = rpc(c, READER, "tools/call", {"name": "no_such_tool", "arguments": {}})
    assert r.status_code == 200 and r.json()["result"]["isError"] is True, r.text
    assert len(mcp_rows()) == n + 1 and last_row().detail["mcp_tool"] == "no_such_tool"
    r = rpc(c, READER, "tools/call", {"name": "get_concept", "arguments": {"id": "abc"}})
    assert r.status_code == 200 and r.json()["result"]["isError"] is True, r.text
    row = last_row()
    assert len(mcp_rows()) == n + 2 and row.detail["mcp_tool"] == "get_concept", row.detail
    assert row.project_id == project_id and row.auth_method == "mcp", row
    r = rpc(c, READER, "tools/call", {"name": "t" * 5000, "arguments": {}})
    assert r.status_code == 200, r.text
    assert len(last_row().detail["mcp_tool"]) < 200, len(last_row().detail["mcp_tool"])

    # A crash in a tool: the client sees only "Internal error", the row says so.
    import api.mcp_server as mcp_module  # noqa: E402

    def boom(db):
        raise RuntimeError("secret internals")

    real = mcp_module.reference_routes.list_taxonomies
    mcp_module.reference_routes.list_taxonomies = boom
    try:
        err, text = call(c, READER, "list_taxonomies")
    finally:
        mcp_module.reference_routes.list_taxonomies = real
    assert err and "Internal error" in text and "secret" not in text, text
    assert last_row().detail["mcp_error"] == "internal error", last_row().detail

    # Still no rows for initialize / tools/list / notifications.
    n = len(mcp_rows())
    initialize(c, READER)
    rpc(c, READER, "tools/list")
    c.post("/mcp", headers=h, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert len(mcp_rows()) == n

    # --- review round 2: the gate's body peek ---------------------------------------------
    raw_h = {"authorization": f"Bearer {READER}", "accept": ACCEPT,
             "content-type": "application/json", "mcp-protocol-version": LEGACY}
    n = len(mcp_rows())
    # Deep nesting: a JSON-RPC parse error from the SDK (400, -32700), not a 500.
    r = c.post("/mcp", headers=raw_h, content=b"[" * 200_000)
    assert r.status_code == 400 and r.json()["error"]["code"] == -32700, (r.status_code, r.text[:200])
    r = c.post("/mcp", headers=raw_h, content=b"{not json")
    assert r.status_code == 400 and r.json()["error"]["code"] == -32700, r.text[:200]
    # Over the SDK's 4 MiB body limit: 413.
    r = c.post("/mcp", headers=raw_h, content=b" " * (4 * 1024 * 1024 + 10))
    assert r.status_code == 413, (r.status_code, r.text[:200])
    # A declared 100 MB body is refused on the header alone, without buffering.
    r = c.post("/mcp", headers={**raw_h, "content-length": str(100 * 1024 * 1024)}, content=b"{}")
    assert r.status_code == 413, (r.status_code, r.text[:200])
    # The SDK would answer 413 either way, so check the peek itself: `receive` comes back uncalled.
    async def must_not_receive():
        raise AssertionError("the gate read a body declared over the limit")

    declared = {"type": "http", "method": "POST",
                "headers": [(b"content-length", str(100 * 1024 * 1024).encode())]}
    passed = asyncio.run(
        mcp_module._peek_tool_call(declared, must_not_receive, None, None, None)
    )
    assert passed is must_not_receive, "an oversized body must reach the SDK unbuffered"
    # No token: 401 before the body is read, however large it is.
    r = c.post("/mcp", headers={"accept": ACCEPT, "content-type": "application/json"},
               content=b" " * (8 * 1024 * 1024))
    assert r.status_code == 401, (r.status_code, r.text[:200])
    # A tools/call without an id is a notification: 202, nothing runs, no row.
    r = c.post("/mcp", headers=raw_h, json={"jsonrpc": "2.0", "method": "tools/call",
                                            "params": {"name": "list_sources"}})
    assert r.status_code == 202, (r.status_code, r.text)
    # A tools/call the SDK does not accept as a request (id not a str/int, or not JSON-RPC 2.0):
    # 400, nothing runs, no row.
    good = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "list_sources", "arguments": {}}}
    bad = [{**good, "id": bad_id} for bad_id in (True, 1.5, {}, [1])]
    bad += [{**good, "jsonrpc": "1.0"}, {k: v for k, v in good.items() if k != "jsonrpc"}]
    for body in bad:
        r = c.post("/mcp", headers=raw_h, json=body)
        assert r.status_code == 400, (body, r.status_code, r.text)
        assert len(mcp_rows()) == n, ("a refused message must not be audited", body)
    assert len(mcp_rows()) == n, "no audit rows for refused bodies or notifications"
    # The accepted id shapes (int, 0, str) still get their row.
    for good_id in (1, 0, "a"):
        r = c.post("/mcp", headers=raw_h, json={**good, "id": good_id})
        assert r.status_code == 200 and r.json()["id"] == good_id, (good_id, r.text)
        n += 1
        assert len(mcp_rows()) == n, good_id
    # A non-string tool name: the call gets a row, the name is not stored.
    r = rpc(c, READER, "tools/call", {"name": {"x": 1}, "arguments": {}})
    assert r.status_code in (200, 400), (r.status_code, r.text)
    rows = mcp_rows()
    assert len(rows) == n + 1 and rows[-1].detail.get("mcp_tool") is None, rows[-1].detail

    # Bare `Host: localhost` (no port) is in the default allowlist.
    r = rpc(c, READER, "tools/list", headers={"host": "localhost"})
    assert r.status_code == 200, r.text

    # --- newest protocol version (2026, no handshake; needs the _meta envelope) -------------
    meta = {
        "io.modelcontextprotocol/protocolVersion": LATEST_MODERN_VERSION,
        "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {"name": "smoke", "version": "1"},
    }
    n = len(mcp_rows())
    r = rpc(
        c, DEEP, "tools/call",
        {"name": "get_concept", "arguments": {"id": concept_id}, "_meta": meta},
        version=LATEST_MODERN_VERSION,
        headers={"mcp-method": "tools/call", "mcp-name": "get_concept"},
    )
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["isError"] is False, result  # the caller contextvar reached the tool
    import json  # noqa: E402

    assert json.loads(result["content"][0]["text"])[0]["sources"]["cub_hdp"]["py"] == CODE
    rows = mcp_rows()
    assert len(rows) == n + 1 and rows[-1].user_id == deep_id, len(rows)
    assert rows[-1].project_id == project_id and rows[-1].concept_id == concept_id
    r = rpc(c, DEEP, "tools/list", {"_meta": meta}, version=LATEST_MODERN_VERSION,
            headers={"mcp-method": "tools/list"})
    assert r.status_code == 200 and len(r.json()["result"]["tools"]) == len(TOOLS), r.text
    assert len(mcp_rows()) == n + 1, "tools/list must not be audited (modern path)"

    # --- Host / Origin (SDK transport security) ---------------------------------------------
    r = rpc(c, READER, "tools/list", headers={"host": "evil.example.org"})
    assert r.status_code == 421, (r.status_code, r.text)
    r = rpc(c, READER, "tools/list", headers={"origin": "http://evil.example.org"})
    assert r.status_code == 403, (r.status_code, r.text)
    r = rpc(c, READER, "tools/list", headers={"origin": "http://testserver"})
    assert r.status_code == 200, r.text
    r = rpc(c, READER, "tools/list", headers={"host": "localhost:8000"})
    assert r.status_code == 200, r.text

    # --- authentication: missing / wrong kind both ways -------------------------------------
    r = c.post("/mcp", headers={"accept": ACCEPT}, json={"jsonrpc": "2.0", "id": 1,
                                                         "method": "tools/list"})
    assert r.status_code == 401 and r.json() == {"detail": "Invalid MCP token"}, r.text
    r = rpc(c, "cmk_not-a-real-token", "tools/list")
    assert r.status_code == 401 and r.json()["detail"] == "Invalid MCP token", r.text
    # A REST key on /mcp.
    r = rpc(c, rest_key["key"], "tools/list")
    assert r.status_code == 401 and r.json()["detail"] == "Invalid MCP token", r.text
    # An MCP token on REST (prefix routing sends it to JWT decode: 401).
    r = c.get("/concepts", headers={"authorization": f"Bearer {READER}"},
              params={"project": "study"})
    assert r.status_code == 401, r.text
    # The kind wall itself, independent of the prefix routing: both directions.
    with SessionLocal() as db:
        for token, kind, message in (
            (READER, "api", "Invalid API key"),
            (rest_key["key"], "mcp", "Invalid MCP token"),
        ):
            try:
                resolve_key(token, db, kind)
            except HTTPException as exc:
                assert exc.status_code == 401 and exc.detail == message, exc.detail
            else:
                raise AssertionError(f"resolve_key accepted a {kind} request with a wrong key")
        # The right kind resolves, with the token's effective caps on a detached owner.
        key, owner = resolve_key(READER, db, "mcp")
        assert key.kind == "mcp" and owner.id == reader_id and owner.capabilities == ["can_read"]
    # A REST key still works on REST (the refactor kept the path).
    r = c.get("/concepts", headers={"authorization": f"Bearer {rest_key['key']}"},
              params={"project": "study"})
    assert r.status_code == 200, r.text

    # --- live checks ------------------------------------------------------------------------
    def status_of(token):
        return rpc(c, token, "tools/list").status_code

    # Owner lost create_api_key: refused (401), not revoked; works again after a re-grant.
    set_user(reader_id, capabilities=["can_read"])
    r = rpc(c, READER, "tools/list")
    assert r.status_code == 401, r.text
    assert r.json()["detail"] == "MCP token owner inactive or lacks API access", r.text
    with SessionLocal() as db:
        assert db.get(ApiKey, reader_tok["id"]).revoked is False
    set_user(reader_id, capabilities=["can_read", "create_api_key"])
    assert status_of(READER) == 200

    # Owner inactive.
    set_user(reader_id, is_active=False)
    assert status_of(READER) == 401
    set_user(reader_id, is_active=True)
    assert status_of(READER) == 200

    # Owner promoted through the admin API: the unpinned token follows (snippets come through).
    r = c.patch(f"/admin/users/{reader_id}", headers=admin_h,
                json={"capabilities": ["can_read_detail", "create_api_key"]})
    assert r.status_code == 200, r.text
    err, promoted = call(c, READER, "get_concept", {"id": concept_id})
    assert not err and promoted[0]["sources"]["cub_hdp"]["py"] == CODE, promoted
    # Demoted again: effective caps are bounded by the owner's live caps, the snippet is locked.
    set_user(reader_id, capabilities=["can_read", "create_api_key"])
    err, demoted = call(c, READER, "get_concept", {"id": concept_id})
    assert not err and demoted[0]["sources"]["cub_hdp"]["py_locked"] is True, demoted

    # Owner holds create_api_key but cannot read: token valid, every tool refuses.
    keyonly_h = login(c, "keyonly")
    keyonly = create(keyonly_h).json()
    # Stored scope is the default `can_read`; effective = scopes ∩ owner caps = nothing.
    assert keyonly["scopes"] == ["can_read"], keyonly
    assert initialize(c, keyonly["token"]).status_code == 200
    err, text = call(c, keyonly["token"], "list_sources")
    assert err and "can_read" in text, text

    # Expired.
    with SessionLocal() as db:
        db.get(ApiKey, deep_tok["id"]).expires_at = _utcnow() - timedelta(minutes=1)
        db.commit()
    r = rpc(c, DEEP, "tools/list")
    assert r.status_code == 401 and r.json()["detail"] == "MCP token expired", r.text

    # Revoked through the shared DELETE.
    assert c.delete(f"/api-keys/{admin_tok['id']}", headers=admin_h).status_code == 204
    assert status_of(admin_tok["token"]) == 401
    listed = c.get("/api-keys/mcp", headers=admin_h).json()["tokens"]
    assert listed[0]["revoked"] is True, listed

    # License outdated: 403 with the license message, back after re-acceptance.
    with SessionLocal() as db:
        db.query(License).update({License.active: False})
        db.add(License(version=99, body="CORR license v99", active=True))
        db.commit()
    r = rpc(c, READER, "tools/list")
    assert r.status_code == 403 and "license" in r.json()["detail"], r.text
    r = c.patch(f"/projects/{project_id}", headers=admin_h, json={"accept_license": True})
    assert r.status_code == 200, r.text
    assert status_of(READER) == 200

    # Project deleted later: 403.
    assert c.post(f"/projects/{project_id}/delete", headers=admin_h).status_code in (200, 204)
    r = rpc(c, READER, "tools/list")
    assert r.status_code == 403 and "deleted" in r.json()["detail"], r.text

    # Refused requests leave no MCP audit rows (unauthenticated, like REST 401s).
    # (Every MCP row is a tools/call: it carries the `mcp_tool` key, None for a non-string name.)
    assert all("mcp_tool" in r.detail for r in mcp_rows())

print("mcp_smoke: OK")
