"""MCP settings parse from the environment without stopping the API. Run: uv run python tests/mcp_config_smoke.py

`MCP_ALLOWED_HOSTS` is a list setting. pydantic-settings JSON-decodes list settings by default,
so an empty or plain value (`a.org,b.org`) used to raise SettingsError on `import api.config`
and the API could not boot, MCP off or not. Each value below is imported in a fresh module
generation. Also checks that `ApiKeyOut.kind` accepts exactly `models.KEY_KINDS`.
"""
import os
import sys
import tempfile
from typing import get_args

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# No .env from the working directory may leak in.
os.chdir(tempfile.mkdtemp())

os.environ["MCP_ENABLED"] = "false"
os.environ["FRONTEND_ORIGIN"] = "http://localhost:3000"
os.environ.pop("MCP_PUBLIC_URL", None)
os.environ.pop("MCP_SERVER_NAME", None)
os.environ.pop("APP_DISPLAY_NAME", None)


def _fresh_modules() -> None:
    for module in [m for m in list(sys.modules) if m.startswith("api")]:
        del sys.modules[module]


def _load(value: str | None):
    if value is None:
        os.environ.pop("MCP_ALLOWED_HOSTS", None)
    else:
        os.environ["MCP_ALLOWED_HOSTS"] = value
    _fresh_modules()
    import api.config

    return api.config


DEFAULT = ["localhost:3000", "localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*"]

CASES = [
    (None, [], DEFAULT),
    ("", [], DEFAULT),
    ("   ", [], DEFAULT),
    ("a.example.org", ["a.example.org"], ["a.example.org"]),
    (" a.example.org , b.example.org:8443 ,, ", ["a.example.org", "b.example.org:8443"],
     ["a.example.org", "b.example.org:8443"]),
    ('["a.example.org", "b.example.org"]', ["a.example.org", "b.example.org"],
     ["a.example.org", "b.example.org"]),
    # The JSON form is cleaned like the comma form: trimmed, empty entries dropped.
    ('[" a.example.org ", "", "  ", "b.example.org:8443"]',
     ["a.example.org", "b.example.org:8443"], ["a.example.org", "b.example.org:8443"]),
    ('["", " "]', [], DEFAULT),
    ("[]", [], DEFAULT),
    # Not meant as a host list, but not JSON either: read as one comma-list entry, still boots.
    ("not json!!", ["not json!!"], ["not json!!"]),
]

for value, raw, effective in CASES:
    cfg = _load(value)
    assert cfg.settings.mcp_allowed_hosts == raw, (value, cfg.settings.mcp_allowed_hosts)
    assert cfg.mcp_allowed_hosts() == effective, (value, cfg.mcp_allowed_hosts())
    assert cfg.settings.mcp_enabled is False

# A broken JSON array is refused, and the message names the variable.
try:
    _load('["a.example.org"')
except Exception as exc:  # pydantic_settings wraps the ValidationError
    text = str(exc) + str(getattr(exc, "__cause__", "") or "")
    assert "MCP_ALLOWED_HOSTS" in text, text
else:
    raise AssertionError("a malformed JSON array must be refused")

# The whole app imports with MCP off and a plain list set.
cfg = _load("a.example.org,b.example.org")
os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/t.db"
import api.main  # noqa: E402,F401

# mcp_url() default: FRONTEND_ORIGIN + ROOT_PATH + /mcp (behind a proxy); MCP_PUBLIC_URL wins.
os.environ["ROOT_PATH"] = "/api"
cfg = _load(None)
assert cfg.mcp_url() == "http://localhost:3000/api/mcp", cfg.mcp_url()
os.environ["MCP_PUBLIC_URL"] = "http://localhost:8000/mcp"
cfg = _load(None)
assert cfg.mcp_url() == "http://localhost:8000/mcp", cfg.mcp_url()

# The server name: MCP_SERVER_NAME, else the display name; always a non-empty [a-z0-9-] slug, and
# no value stops the import (the last one is an env byte that is not UTF-8).
CHARITE = "Charité Outcomes Research Repository (CORR)"
for setting, display, name in [
    (None, None, "concepts-browser"),
    (None, CHARITE, "charite-outcomes-research-repository-corr"),
    ("", CHARITE, "charite-outcomes-research-repository-corr"),
    ("   ", CHARITE, "charite-outcomes-research-repository-corr"),
    ("corr-concepts", CHARITE, "corr-concepts"),
    ("  Größe / Étude__2 ", None, "grosse-etude-2"),
    ("---", CHARITE, "concepts-browser"),
    ("研究", CHARITE, "concepts-browser"),
    (None, "研究", "concepts-browser"),
    ('["x"', None, "x"),
    ("a" * 5000, None, "a" * 5000),
    ("corr\udcff", None, "corr"),
]:
    for var, value in (("MCP_SERVER_NAME", setting), ("APP_DISPLAY_NAME", display)):
        if value is None:
            os.environ.pop(var, None)
        else:
            os.environ[var] = value
    cfg = _load(None)
    assert cfg.mcp_server_name() == name, (setting, display, cfg.mcp_server_name())
os.environ.pop("MCP_SERVER_NAME", None)
os.environ.pop("APP_DISPLAY_NAME", None)

# ApiKeyOut.kind is exactly the stored kinds.
from api.models import KEY_KINDS  # noqa: E402
from api.schemas import ApiKeyOut  # noqa: E402

assert set(get_args(ApiKeyOut.model_fields["kind"].annotation)) == set(KEY_KINDS)
try:
    ApiKeyOut.model_validate({
        "id": 1, "name": "k", "key_prefix": "cak_x", "created_at": "2025-01-01T00:00:00",
        "kind": "other",
    })
except Exception:
    pass
else:
    raise AssertionError("ApiKeyOut.kind must reject unknown kinds")

print("mcp_config_smoke: OK")
