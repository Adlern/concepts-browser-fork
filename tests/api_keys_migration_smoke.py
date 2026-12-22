"""Booting onto `api_keys` tables from before MCP tokens. Run: uv run python tests/api_keys_migration_smoke.py

MCP tokens are `api_keys` rows with `kind='mcp'` and a `project_id`, so the table gains both
columns (`main._add_key_kind_and_project`). That step has to run before every boot pass that
loads `ApiKey` through the ORM — `_pin_admin_keys_once` among them, which itself adds a column —
because the ORM selects every mapped column and would fail on a table without them.

Two historical shapes are booted, each with existing keys:

* the oldest one, without `scopes_pinned` either (so `_pin_admin_keys_once` runs its ORM pass
  on the same boot);
* the one just before this change, with `scopes_pinned`.

Each must come up with every existing key as `kind='api'`, no project, the index in place, and
a second `_migrate()` must be a no-op. Finally a fresh database must get the same columns from
`create_all()`.
"""
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_dir = tempfile.mkdtemp()

os.environ["JWT_SECRET"] = "test-secret-that-is-at-least-32-bytes-long!!"
os.environ["APP_SHARED_SECRET"] = ""
os.environ["BOOTSTRAP_ADMIN_USERNAME"] = "admin"
os.environ["BOOTSTRAP_ADMIN_PASSWORD"] = "admin"
os.environ.setdefault("SCHEMA_DIR", "reference/schema")
os.environ["IMPORT_REFERENCE_ON_FIRST_RUN"] = "false"
os.environ["LDAP_ENABLED"] = "false"
os.environ["MCP_ENABLED"] = "false"
os.environ["FILE_DIR"] = tempfile.mkdtemp()

_USERS = """
    CREATE TABLE users (
        id INTEGER NOT NULL PRIMARY KEY,
        username VARCHAR(64) NOT NULL,
        password_hash TEXT NOT NULL,
        ldap_guid VARCHAR(128),
        display_name VARCHAR(128),
        ldap_profile JSON,
        capabilities JSON NOT NULL,
        is_active BOOLEAN NOT NULL,
        created_at DATETIME NOT NULL
    );
    CREATE UNIQUE INDEX ix_users_username ON users (username);
    INSERT INTO users VALUES
        (1, 'boss', '', NULL, 'Boss', NULL, '["can_admin"]', 1, '2025-01-01 00:00:00'),
        (2, 'reader', '', NULL, 'Reader', NULL, '["can_read", "create_api_key"]', 1,
         '2025-01-01 00:00:00');
"""

_KEYS_OLDEST = """
    CREATE TABLE api_keys (
        id INTEGER NOT NULL PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users (id),
        name VARCHAR(128) NOT NULL,
        key_hash VARCHAR(64) NOT NULL,
        key_prefix VARCHAR(16) NOT NULL,
        scopes JSON NOT NULL,
        created_at DATETIME NOT NULL,
        expires_at DATETIME,
        revoked BOOLEAN NOT NULL,
        last_used_at DATETIME
    );
    CREATE UNIQUE INDEX ix_api_keys_key_hash ON api_keys (key_hash);
    CREATE INDEX ix_api_keys_user_id ON api_keys (user_id);
    INSERT INTO api_keys VALUES
        (1, 1, 'admin-key', 'h1', 'cak_aaaaaaaa', '["can_edit"]', '2025-01-02 00:00:00', NULL, 0,
         NULL),
        (2, 2, 'reader-key', 'h2', 'cak_bbbbbbbb', '["can_read"]', '2025-01-02 00:00:00', NULL, 0,
         NULL);
"""

_KEYS_PINNED = _KEYS_OLDEST.replace(
    "last_used_at DATETIME\n", "last_used_at DATETIME,\n        scopes_pinned BOOLEAN\n"
).replace("NULL, 0,\n         NULL)", "NULL, 0,\n         NULL, 1)", 1).replace(
    "NULL, 0,\n         NULL);", "NULL, 0,\n         NULL, 0);"
)


def _fresh_modules() -> None:
    for module in [m for m in list(sys.modules) if m.startswith("api")]:
        del sys.modules[module]


def _boot(db_path: str):
    """Boot the app onto `db_path` (lifespan: create_all + _migrate + seed), return the engine
    and `_migrate` of that module generation."""
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
    _fresh_modules()
    from fastapi.testclient import TestClient

    from api.db import engine
    from api.main import _migrate, app

    with TestClient(app):
        pass
    return engine, _migrate


def _columns(conn, table: str) -> dict[str, tuple]:
    return {r[1]: (r[2], r[3], r[4]) for r in conn.exec_driver_sql(f"PRAGMA table_info({table})")}


def _indexes(conn, table: str) -> set[str]:
    return {r[1] for r in conn.exec_driver_sql(f"PRAGMA index_list({table})")}


def check_shape(label: str, keys_sql: str) -> None:
    db_path = os.path.join(_dir, f"{label}.db")
    legacy = sqlite3.connect(db_path)
    legacy.executescript(_USERS + keys_sql)
    legacy.commit()
    legacy.close()

    engine, migrate = _boot(db_path)
    from sqlalchemy import select

    from api.db import SessionLocal
    from api.models import KEY_KIND_API, ApiKey

    with engine.connect() as conn:
        cols = _columns(conn, "api_keys")
        assert {"kind", "project_id", "scopes_pinned"} <= set(cols), (label, cols)
        assert "ix_api_keys_project_id" in _indexes(conn, "api_keys"), label
        rows = conn.exec_driver_sql(
            "SELECT id, kind, project_id, scopes_pinned FROM api_keys ORDER BY id"
        ).all()
    assert [(r[0], r[1], r[2]) for r in rows] == [(1, "api", None), (2, "api", None)], (
        label,
        rows,
    )
    # The admin's key is pinned (by `_pin_admin_keys_once` on the oldest shape, or as it was).
    assert bool(rows[0][3]) and not bool(rows[1][3]), (label, rows)

    with SessionLocal() as db:  # the ORM reads the migrated table
        keys = db.scalars(select(ApiKey).order_by(ApiKey.id)).all()
        assert [k.kind for k in keys] == [KEY_KIND_API, KEY_KIND_API], label
        assert all(k.project is None and k.project_name is None for k in keys), label

    migrate()  # second run: a no-op
    with engine.connect() as conn:
        assert _columns(conn, "api_keys") == cols, label
        assert conn.exec_driver_sql(
            "SELECT id, kind, project_id, scopes_pinned FROM api_keys ORDER BY id"
        ).all() == rows, label
    engine.dispose()
    print(f"ok  {label}: kind/project_id added, existing keys kind='api', re-run no-op")


check_shape("oldest", _KEYS_OLDEST)
check_shape("pinned", _KEYS_PINNED)

# --- and the same columns from scratch ---------------------------------------------------------
engine, _ = _boot(os.path.join(_dir, "fresh.db"))
with engine.connect() as conn:
    cols = _columns(conn, "api_keys")
    assert cols["kind"][0].upper().startswith("VARCHAR") and cols["kind"][1] == 1, cols
    assert cols["project_id"][0].upper() == "VARCHAR(36)", cols
    assert "ix_api_keys_project_id" in _indexes(conn, "api_keys")
    fks = {(r[3], r[2], r[4]) for r in conn.exec_driver_sql("PRAGMA foreign_key_list(api_keys)")}
    assert ("project_id", "projects", "id") in fks, fks
engine.dispose()
print("ok  fresh: create_all() gives the same columns")
print("api_keys migration smoke: all checks passed")
