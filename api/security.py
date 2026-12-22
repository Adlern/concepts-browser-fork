import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

import bcrypt
import jwt

from .config import settings

# Capabilities. CAN_ADMIN implies all others (see deps.require_capability).
# "Approved" = has >=1 capability; a freshly provisioned LDAP user has none (pending review).
#
# Most capabilities are *incremental*: they form one chain (see CAPABILITY_CHAIN below), and
# holding one entails every lesser one. Only `create_api_key`, `add_project` and `can_admin`
# sit outside it, as independent flags.
CAN_READ = "can_read"
# May read what a concept *computes*, not just what it declares: the `py` snippets and the bytes
# of the data files those snippets read. `can_read` alone stops at the JSON definition — see
# `deps.has_capability` and the routes in `routers/files.py` / `routers/source_files.py`.
CAN_READ_DETAIL = "can_read_detail"
CAN_EDIT = "can_edit"
CAN_PUBLISH = "can_publish"
CREATE_API_KEY = "create_api_key"
# May create projects. Editing a project is governed by lead membership, not this capability.
ADD_PROJECT = "add_project"
CAN_ADMIN = "can_admin"
# Chain first, weakest to strongest, then the independent flags — the order the admin UI
# lists them in.
ALL_CAPABILITIES = [
    CAN_READ,
    CAN_READ_DETAIL,
    CAN_EDIT,
    CAN_PUBLISH,
    CREATE_API_KEY,
    ADD_PROJECT,
    CAN_ADMIN,
]


# The incremental chain, weakest first. Holding one entails every capability to its left:
# an editor can read what they edit, a publisher can review what they release. Storage is
# untouched by this — a row may hold `can_publish` alone; entailment is evaluation-time only,
# resolved by `expand_capabilities` and never written back.
#
# Everything *not* in the chain keeps independent semantics: `create_api_key` and `add_project`
# are orthogonal permissions (nobody gets to mint keys by being able to publish), and
# `can_admin` is the one blanket flag — it implies all of them.
CAPABILITY_CHAIN = [CAN_READ, CAN_READ_DETAIL, CAN_EDIT, CAN_PUBLISH]


def expand_capabilities(caps) -> set[str]:
    """Resolve implied capabilities: `can_admin` grants everything, and every chain capability
    grants the lesser ones (see `CAPABILITY_CHAIN`).

    The single place the hierarchy is interpreted. `deps.has_capability` asks it whether a
    subject holds something; `deps.resolve_key` expands *both* sides before
    intersecting, so a key scoped `can_publish` reads code while a key scoped `can_read`
    still does not, whatever its owner holds.
    """
    caps = set(caps or [])
    if CAN_ADMIN in caps:
        return set(ALL_CAPABILITIES)
    highest = max((CAPABILITY_CHAIN.index(c) for c in caps if c in CAPABILITY_CHAIN), default=-1)
    return caps | set(CAPABILITY_CHAIN[: highest + 1])


def default_key_scopes(owner_caps) -> list[str]:
    """The scopes a key gets when nobody chose them: read-only, but reading as far as the owner
    can. A key stuck at `can_read` while its owner may read code would 403 on every snippet
    fetch, which is precisely what corr-vars mints keys for."""
    if CAN_READ_DETAIL in expand_capabilities(owner_caps):
        return [CAN_READ_DETAIL]
    return [CAN_READ]


def raised_key_scopes(scopes, owner_caps) -> list[str] | None:
    """The new scopes for an unpinned key whose owner now reads further than it does, or None
    when it already covers the owner default. Only ever raises: a demotion narrows the key
    live (`deps.resolve_key` intersects with the owner), so the stored scope can stay
    and is simply in force again after a re-promotion."""
    default = default_key_scopes(owner_caps)
    if set(default) <= expand_capabilities(scopes):
        return None
    return default


# API keys are presented as bearer tokens; this prefix lets `deps` tell a key from a JWT.
API_KEY_PREFIX = "cak_"
# MCP tokens (`api_keys.kind='mcp'`). A distinct prefix, so `deps.get_current_user` never routes
# one to API-key auth (it falls into JWT decode and gets a 401); `kind` is the second wall.
MCP_TOKEN_PREFIX = "cmk_"

# MCP token lifetime. An MCP token sits in an AI tool's config file, so it always expires:
# the API requires `expires_in_days` and caps it at a year. The UI offers its own
# choices within that (`MCP_TOKEN_EXPIRY_OPTIONS_DAYS` in app/src/lib/types.ts).
MCP_TOKEN_MAX_EXPIRY_DAYS = 365


def generate_api_key(prefix: str = API_KEY_PREFIX) -> tuple[str, str, str]:
    """Mint a new API key (or, with `prefix=MCP_TOKEN_PREFIX`, an MCP token). Returns
    `(plaintext, key_hash, key_prefix)` — the plaintext is shown to the user exactly once; we
    persist only the hash and a display prefix."""
    plaintext = prefix + secrets.token_urlsafe(32)
    return plaintext, hash_api_key(plaintext), plaintext[:12]


def hash_api_key(key: str) -> str:
    """sha256 hex of an API key. Fast (the key is a high-entropy secret, not a password) and
    deterministic, so a presented key can be looked up by hash."""
    return hashlib.sha256(key.encode()).hexdigest()


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


def create_access_token(user) -> tuple[str, datetime]:
    now = datetime.now(timezone.utc)
    expires = now + timedelta(hours=settings.token_expire_hours)
    payload = {
        "sub": str(user.id),
        "username": user.username,
        "caps": list(user.capabilities or []),
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, expires


def decode_access_token(token: str) -> dict:
    return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])


# --- Bulk capability changes ------------------------------------------------------------------
# The admin users page assigns or revokes one capability on many users at once
# (`POST /admin/users/bulk-capabilities`). The new stored set is computed here, purely, so the
# semantics are table-tested (tests/capability_chain_smoke.py) apart from the route.

BulkAction = Literal["assign", "revoke"]


def bulk_capability_change(
    caps: list[str] | None, capability: str, action: BulkAction
) -> list[str]:
    """The capability set to *store* after assigning or revoking `capability` on a user holding
    `caps`. Always the full expanded set, sorted — what the row toggles on the users page store.

    * assign: `expand(caps ∪ {capability})` — granting `can_edit` also stores `can_read` and
      `can_read_detail`; granting `can_admin` stores everything.
    * revoke a chain capability: the expanded set minus it *and every stronger chain
      capability* — revoking `can_read` leaves no `can_read_detail` / `can_edit` /
      `can_publish` behind, since each of those entails reading.
    * revoke `create_api_key`, `add_project` or `can_admin`: the expanded set minus that one
      capability (revoking `can_admin` keeps what it had implied, stored explicitly).
    """
    if action == "assign":
        return sorted(expand_capabilities(set(caps or []) | {capability}))
    if action != "revoke":
        raise ValueError(f"unknown action: {action!r}")
    current = expand_capabilities(caps)
    if capability in CAPABILITY_CHAIN:
        removed = set(CAPABILITY_CHAIN[CAPABILITY_CHAIN.index(capability):])
    else:
        removed = {capability}
    return sorted(current - removed)
