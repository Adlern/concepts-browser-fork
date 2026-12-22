"""Bulk capability changes on the admin users page. Run: uv run python tests/bulk_users_smoke.py

`POST /admin/users/bulk-capabilities` assigns or revokes one capability on many users, all or
nothing. What this pins down:

1. chain semantics: assign stores the expanded set; revoking a weaker chain capability also
   removes every stronger one; the flags outside the chain move alone;
2. skips: the acting admin (`self`), holders of `can_admin` (`admin`, unless the capability is
   `can_admin` itself), inactive users (`inactive`);
3. unknown ids ⇒ 404 and nothing written; a failure mid-way ⇒ nothing written (atomic);
4. `dry_run` returns the same result and writes nothing;
5. unpinned API keys / MCP tokens follow a promotion, pinned ones are untouched;
6. approval mail only for pending → approved users, counted with and without an address; the
   mailer is disabled, so each shows up as a `skipped` email audit row and nothing leaves;
7. `email` on `GET /admin/users` comes from the directory profile, null for local users;
8. non-admins get 403, the body limits give 422, and the request leaves one audit row.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

db_path = os.path.join(tempfile.mkdtemp(), "bulk_users.db")
os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
os.environ["JWT_SECRET"] = "test-secret-that-is-at-least-32-bytes-long!!"
os.environ["APP_SHARED_SECRET"] = ""
os.environ["BOOTSTRAP_ADMIN_USERNAME"] = "admin"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "admin"
os.environ.setdefault("SCHEMA_DIR", "reference/schema")
os.environ["IMPORT_REFERENCE_ON_FIRST_RUN"] = "false"
os.environ["FILE_DIR"] = tempfile.mkdtemp()
os.environ["EXCHANGE_ENABLED"] = "false"  # nothing may leave the box

import warnings  # noqa: E402

warnings.filterwarnings("ignore")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from api import mailer, security  # noqa: E402
from api.db import SessionLocal  # noqa: E402
from api.main import app  # noqa: E402
from api.models import (  # noqa: E402
    EMAIL_SKIPPED,
    EVENT_API_CALL,
    EVENT_EMAIL,
    KEY_KIND_MCP,
    ApiKey,
    AuditLog,
    User,
)
from api.routers import admin as admin_router  # noqa: E402

R, RD, E, P = (security.CAN_READ, security.CAN_READ_DETAIL, security.CAN_EDIT,
               security.CAN_PUBLISH)
KEY, PROJ, ADM = security.CREATE_API_KEY, security.ADD_PROJECT, security.CAN_ADMIN
URL = "/admin/users/bulk-capabilities"

from api.config import settings  # noqa: E402

# Disabled mailer ⇒ `mailer._send` returns a skip before touching any transport.
assert settings.exchange_enabled is False


def make_user(username, caps, *, active=True, mail=None):
    with SessionLocal() as db:
        u = User(
            username=username,
            password_hash=security.hash_password("pw"),
            capabilities=caps,
            is_active=active,
            ldap_profile={"mail": [mail]} if mail else None,
        )
        db.add(u)
        db.commit()
        return u.id


def make_key(user_id, name, scopes, *, pinned=False, kind="api"):
    _, key_hash, prefix = security.generate_api_key()
    with SessionLocal() as db:
        k = ApiKey(user_id=user_id, name=name, key_hash=key_hash, key_prefix=prefix,
                   scopes=scopes, scopes_pinned=pinned, kind=kind)
        db.add(k)
        db.commit()
        return k.id


def caps_of(user_id):
    with SessionLocal() as db:
        return list(db.get(User, user_id).capabilities or [])


def scopes_of(key_id):
    with SessionLocal() as db:
        return list(db.get(ApiKey, key_id).scopes or [])


def snapshot():
    with SessionLocal() as db:
        return {u.id: (sorted(u.capabilities or []), u.is_active) for u in db.scalars(select(User))}


def email_rows():
    with SessionLocal() as db:
        return [(r.user_id, r.email_status) for r in db.scalars(
            select(AuditLog).where(AuditLog.event == EVENT_EMAIL))]


# --- (1) the pure function, table-driven --------------------------------------------------------
f = security.bulk_capability_change
ALL = sorted(security.ALL_CAPABILITIES)
for caps, cap, action, want in [
    ([], R, "assign", [R]),
    ([], E, "assign", [E, R, RD]),
    ([P], R, "assign", [P, E, R, RD]),             # an unexpanded row is stored expanded
    ([R], KEY, "assign", [KEY, R]),
    ([R], ADM, "assign", ALL),
    ([P], R, "revoke", []),                         # weaker revoke removes the stronger ones
    ([P], RD, "revoke", [R]),
    ([P, KEY], E, "revoke", [R, RD, KEY]),
    ([E], P, "revoke", [E, R, RD]),                 # not held: nothing but re-expansion
    ([P, KEY, PROJ], KEY, "revoke", [PROJ, P, E, R, RD]),
    ([ADM], ADM, "revoke", sorted(set(ALL) - {ADM})),
    (None, R, "revoke", []),
]:
    got = f(caps, cap, action)
    assert got == sorted(want), (caps, cap, action, got, sorted(want))
    assert caps is None or caps == list(caps)  # input untouched (a copy is returned)

with TestClient(app) as c:
    tok = c.post("/auth/login", json={"username": "admin", "password": "admin"}).json()
    c.headers["authorization"] = f"Bearer {tok['access_token']}"
    me = c.get("/auth/me").json()["id"]

    def bulk(ids, cap, action, dry_run=False, **kw):
        return c.post(URL, json={"user_ids": ids, "capability": cap, "action": action,
                                 "dry_run": dry_run}, **kw)

    reader = make_user("reader", [R], mail="reader@example.org")
    pub = make_user("pub", [P, KEY])
    pend_mail = make_user("pending1", [], mail="p1@example.org")
    pend_nomail = make_user("pending2", [])
    gone = make_user("gone", [R], active=False)
    boss = make_user("boss", [ADM])
    k_open = make_key(reader, "open", [R])
    k_pinned = make_key(reader, "pinned", [R], pinned=True)
    k_mcp = make_key(reader, "mcp", [R], kind=KEY_KIND_MCP)

    # --- (7) email on the admin listing ----------------------------------------------------------
    listed = {u["id"]: u for u in c.get("/admin/users").json()}
    assert listed[reader]["email"] == "reader@example.org", listed[reader]
    assert listed[me]["email"] is None and listed[pub]["email"] is None

    # --- (8) access and limits -------------------------------------------------------------------
    hdr_pub = {"authorization": "Bearer " + c.post(
        "/auth/login", json={"username": "pub", "password": "pw"}).json()["access_token"]}
    assert bulk([reader], E, "assign", headers=hdr_pub).status_code == 403
    assert bulk([], R, "assign").status_code == 422
    assert bulk(list(range(1, 2002)), R, "assign").status_code == 422
    assert bulk([reader], "can_fly", "assign").status_code == 422
    assert bulk([reader], R, "grant").status_code == 422
    assert caps_of(reader) == [R]

    # --- (3) unknown ids: 404, nothing written ---------------------------------------------------
    before = snapshot()
    r = bulk([reader, 999999], E, "assign")
    assert r.status_code == 404 and "999999" in r.json()["detail"], r.text
    assert snapshot() == before

    # --- (4) dry run: same numbers, nothing written ----------------------------------------------
    everyone = [me, reader, pub, pend_mail, pend_nomail, gone, boss, reader]  # dup deduped
    dry = bulk(everyone, E, "assign", dry_run=True)
    assert dry.status_code == 200, dry.text
    d = dry.json()
    assert d["changed"] == [reader, pend_mail, pend_nomail], d
    assert d["unchanged"] == [pub], d
    assert d["skipped"] == [
        {"user_id": me, "reason": "self"},
        {"user_id": gone, "reason": "inactive"},
        {"user_id": boss, "reason": "admin"},
    ], d
    assert (d["approval_emails"], d["approval_no_address"]) == (1, 1), d
    assert d["users"] == []
    assert snapshot() == before and email_rows() == []
    assert scopes_of(k_open) == [R]

    # --- (1)(5)(6) the real thing ---------------------------------------------------------------
    real = bulk(everyone, E, "assign")
    assert real.status_code == 200, real.text
    j = real.json()
    for k in ("changed", "unchanged", "skipped", "approval_emails", "approval_no_address"):
        assert j[k] == d[k], (k, j[k], d[k])
    assert [u["id"] for u in j["users"]] == [reader, pend_mail, pend_nomail]
    assert all(sorted(u["capabilities"]) == [E, R, RD] for u in j["users"]), j["users"]
    assert j["users"][0]["email"] == "reader@example.org"
    assert caps_of(reader) == sorted([E, R, RD])
    assert caps_of(pub) == sorted([P, KEY])       # unchanged ⇒ not rewritten
    assert caps_of(gone) == [R] and caps_of(boss) == [ADM]
    # Unpinned key and MCP token raised to the new owner default; pinned key untouched.
    assert scopes_of(k_open) == [RD] and scopes_of(k_mcp) == [RD]
    assert scopes_of(k_pinned) == [R]
    # Approval mail queued for both pending users only; mailer disabled ⇒ two skip rows.
    rows = sorted(email_rows())
    assert rows == sorted([(pend_mail, EMAIL_SKIPPED), (pend_nomail, EMAIL_SKIPPED)]), rows
    # One audit row for the request, listing what changed.
    with SessionLocal() as db:
        audited = [a.detail["bulk"] for a in db.scalars(
            select(AuditLog).where(AuditLog.event == EVENT_API_CALL)) if a.detail
            and "bulk" in a.detail and not a.detail["bulk"]["dry_run"]]
    assert len(audited) == 1 and audited[0]["changed"] == [reader, pend_mail, pend_nomail], (
        audited)

    # A second approval run does not mail again: nobody is pending any more.
    j2 = bulk([reader, pend_mail], KEY, "assign").json()
    assert j2["changed"] == [reader, pend_mail] and j2["approval_emails"] == 0, j2
    assert len(email_rows()) == 2

    # --- revoke: weaker chain cap takes the stronger ones with it ------------------------------
    j = bulk([reader, pub], RD, "revoke").json()
    assert j["changed"] == [reader, pub], j
    assert caps_of(reader) == sorted([KEY, R]) == caps_of(pub), (caps_of(reader), caps_of(pub))
    # Demotion never lowers a stored key scope (it narrows live instead).
    assert scopes_of(k_open) == [RD]
    # Flags outside the chain move alone.
    j = bulk([reader], KEY, "revoke").json()
    assert j["changed"] == [reader] and caps_of(reader) == [R], j
    j = bulk([reader], KEY, "revoke").json()
    assert j["changed"] == [] and j["unchanged"] == [reader], j
    # Revoking can_read empties the row; again on the now-pending user: no-op, no mail.
    j = bulk([pend_nomail], R, "revoke").json()
    assert j["changed"] == [pend_nomail], j
    assert caps_of(pend_nomail) == []
    j = bulk([pend_nomail], R, "revoke").json()
    assert j["unchanged"] == [pend_nomail] and j["approval_emails"] == 0, j

    # --- (2) can_admin itself reaches other admins, never the acting one ---------------------
    j = bulk([me, boss, reader], ADM, "revoke").json()
    assert j["skipped"] == [{"user_id": me, "reason": "self"}], j
    assert j["changed"] == [boss] and j["unchanged"] == [reader], j
    assert caps_of(boss) == sorted(set(ALL) - {ADM})
    assert ADM in caps_of(me)
    j = bulk([boss], ADM, "assign").json()
    assert j["changed"] == [boss] and caps_of(boss) == ALL, j
    # An admin is skipped for any other capability, assign and revoke alike.
    j = bulk([boss], R, "revoke").json()
    assert j["skipped"] == [{"user_id": boss, "reason": "admin"}] and caps_of(boss) == ALL, j

    # --- (3) atomic: a failure on the third user leaves the first two untouched --------------
    # atom1 is pending: its approval mail must not be queued (let alone sent) for a run that
    # never commits, so a refactor that mails before the commit fails here.
    a1 = make_user("atom1", [], mail="atom1@example.org")
    a2, a3 = (make_user(n, [R]) for n in ("atom2", "atom3"))
    before, mails_before = snapshot(), email_rows()
    _real_raise = admin_router._raise_unpinned_keys
    _real_approval = mailer.send_approval_email
    seen, approvals = [], []

    def _boom(db, user):
        seen.append(user.id)
        if len(seen) == 3:
            raise RuntimeError("simulated failure mid-way")
        _real_raise(db, user)

    def _count_approval(user):
        approvals.append(user.id)
        return _real_approval(user)

    admin_router._raise_unpinned_keys = _boom
    mailer.send_approval_email = _count_approval
    try:
        with TestClient(app, raise_server_exceptions=False) as c2:
            c2.headers["authorization"] = c.headers["authorization"]
            r = c2.post(URL, json={"user_ids": [a1, a2, a3], "capability": P,
                                   "action": "assign"})
            assert r.status_code == 500, r.text
    finally:
        admin_router._raise_unpinned_keys = _real_raise
        mailer.send_approval_email = _real_approval
    assert seen == [a1, a2, a3], seen
    assert snapshot() == before, "nothing may be written after a mid-way failure"
    assert approvals == [] and email_rows() == mails_before, (approvals, email_rows())
    # No audit row may claim these ids as changed. (Today the middleware writes no row at all
    # for an unhandled exception; should it start recording 500s, the row the route marked
    # before its writes carries no `changed` list.)
    with SessionLocal() as db:
        bulk_rows = [a for a in db.scalars(select(AuditLog).where(
            AuditLog.event == EVENT_API_CALL)) if a.detail and "bulk" in a.detail]
    assert not [a for a in bulk_rows if a1 in a.detail["bulk"].get("changed", [])], bulk_rows
    assert all("changed" not in a.detail["bulk"] for a in bulk_rows if a.status_code == 500)
    assert bulk([a1, a2, a3], P, "assign").json()["changed"] == [a1, a2, a3]

    # --- a failing approval mail does not fail the request ---------------------------------------
    pend3 = make_user("pending3", [], mail="p3@example.org")
    _real_approval = mailer.send_approval_email

    def _mail_boom(user):
        raise RuntimeError("mail server down")

    mailer.send_approval_email = _mail_boom
    try:
        r = bulk([pend3], R, "assign")
    finally:
        mailer.send_approval_email = _real_approval
    assert r.status_code == 200 and r.json()["approval_emails"] == 1, r.text
    assert caps_of(pend3) == [R]

    # --- the upper limit is accepted (2000 ids, all known) ---------------------------------------
    with SessionLocal() as db:
        db.add_all(User(username=f"bulk{i}", password_hash="", capabilities=[R])
                   for i in range(1990))
        db.commit()
        many = [u.id for u in db.scalars(select(User))][:2000]
    assert len(many) == 2000
    r = bulk(many, R, "assign", dry_run=True)
    assert r.status_code == 200, r.text

print("BULK USERS SMOKE OK")
