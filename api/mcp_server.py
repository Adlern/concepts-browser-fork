"""Read-only MCP server at `/mcp` (stateless streamable HTTP, JSON responses).

Only mounted when `settings.mcp_enabled`; otherwise `/mcp` does not exist (404). See
"MCP server" in README.md.

    Route("/mcp") ─► McpGate ─► SDK session manager (stateless, json_response) ─► tools

* `McpGate` authenticates every request with an MCP token (`api_keys.kind='mcp'`, `cmk_…`) and
  re-checks live that the token is valid, the owner active and still holding `create_api_key`,
  and the token's project not deleted and licensed (`deps.resolve_key`,
  `audit.check_project_usable`). It then hands the request to the SDK with the caller in a
  contextvar. It marks the audit state only for a `tools/call` (so a call the SDK refuses
  before the tool runs still gets a row); `initialize`, `tools/list` and notifications leave
  no audit row.
* The tools are thin wrappers over the code the REST routes run (`routers.concepts`,
  `routers.reference`, `services`), so a tool serves exactly what the matching REST read serves,
  including the `py_locked` withholding for callers without `can_read_detail`. Each tool call
  marks the request for the audit middleware: one row per `tools/call`, `auth_method='mcp'`,
  `client_type='external'`, attributed to the token's project.
* `json_response=True` matters: with SSE the audit middleware would see the response start
  before the tool marked the request.
"""
from __future__ import annotations

import contextvars
import json
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator

from fastapi import HTTPException
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE, TransportSecuritySettings
from mcp.shared.dispatcher import as_request_id
import pydantic_core
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Message, Receive, Scope, Send

from . import audit, security, services
from .config import mcp_allowed_hosts, mcp_allowed_origins, mcp_server_name, settings
from .db import SessionLocal
from .deps import has_capability, resolve_key
from .models import CLIENT_EXTERNAL, KEY_KIND_MCP, Project, User
from .routers import concepts as concept_routes
from .routers import reference as reference_routes
from .schemas import (
    ConceptDetail,
    ConceptHistoryEntry,
    ConceptSearchResult,
    ConceptSelector,
    SourceOut,
    TaxonomyOut,
)

log = logging.getLogger("concepts.mcp")

# Path of the route inside the API app (external: `<origin>/api/mcp`).
MCP_PATH = "/mcp"

# `audit_log.auth_method` for a request authenticated with an MCP token.
AUTH_METHOD_MCP = "mcp"

SEARCH_MAX_LIMIT = 50


# --- the caller ------------------------------------------------------------------------------


@dataclass(frozen=True)
class McpCaller:
    """Who is calling, as the gate resolved it for this one HTTP request."""

    user: User  # detached, carrying the token's *effective* capabilities
    project_id: str
    request: Request  # the HTTP request, for `audit.mark_*` (writes into `scope["state"]`)


_caller: contextvars.ContextVar[McpCaller | None] = contextvars.ContextVar(
    "mcp_caller", default=None
)


def _current_caller() -> McpCaller:
    caller = _caller.get()
    if caller is None:  # pragma: no cover - the gate always sets it
        raise ToolError("Not authenticated")
    return caller


# --- the tools -------------------------------------------------------------------------------

_INSTRUCTIONS = (
    "Read-only access to the CORR concept repository: clinical concept definitions (per-source "
    "JSON and, where permitted, Python snippets), their version history, sources, taxonomies "
    "and config-type JSON schemas. Find a concept with search_concepts, then read it with "
    "get_concept."
)

mcp = MCPServer(
    name=mcp_server_name(),
    title=settings.app_display_name,
    instructions=_INSTRUCTIONS,
    log_level="WARNING",
)

# Longest string each tool argument may be, from the DB columns it is matched against
# (`concept_taxonomy.identifier` 128, `taxonomies.key` / `sources.key` 64, `configs.type` 32).
# Longer input cannot match anything, and refusing it keeps audit rows small.
_ARG_MAX_LEN = {"query": 200, "name": 128, "taxonomy": 64, "source": 64, "type": 32, "date": 64}
# Integers SQLite can bind; anything outside raises in the driver.
_INT_MIN, _INT_MAX = -(2**63), 2**63 - 1
# Caps on what an audit row keeps of a call's strings (arguments, error text, tool name).
_AUDIT_ARG_LEN = 256
_AUDIT_ERROR_LEN = 500
_AUDIT_TOOL_LEN = 128


def _clip(value: Any, limit: int) -> Any:
    """`value` cut to `limit` characters with a marker saying how long it was; non-strings
    are returned as they are, except integers beyond SQLite's range (cut like text)."""
    if isinstance(value, int) and not _INT_MIN <= value <= _INT_MAX:
        value = str(value)
    if isinstance(value, str) and len(value) > limit:
        return f"{value[:limit]}… [truncated, {len(value)} chars]"
    return value


def _check_arguments(arguments: dict[str, Any]) -> None:
    for key, value in arguments.items():
        limit = _ARG_MAX_LEN.get(key)
        if limit is not None and isinstance(value, str) and len(value) > limit:
            raise HTTPException(400, f"'{key}' is too long (at most {limit} characters)")
        if isinstance(value, int) and not _INT_MIN <= value <= _INT_MAX:
            raise HTTPException(400, f"'{key}' is out of range")


def _run_tool(name: str, arguments: dict[str, Any], body: Callable[[Session, McpCaller], Any]) -> str:
    """Run one tool call: mark the audit row, refuse oversized arguments, open a DB session,
    require `can_read` (as every REST read does), and turn an `HTTPException` from the reused
    REST code into a tool error carrying its detail. Anything else is logged with its traceback
    here and reaches the client only as "Internal error"."""
    caller = _current_caller()
    request = caller.request
    audit.mark_user(request, user_id=caller.user.id, auth_method=AUTH_METHOD_MCP)
    audit.mark_client(request, client_type=CLIENT_EXTERNAL, project_id=caller.project_id)
    audit.mark_detail(
        request,
        mcp_tool=name,
        mcp_arguments={
            k: _clip(v, _AUDIT_ARG_LEN) for k, v in arguments.items() if v is not None
        },
    )
    try:
        _check_arguments(arguments)
        if not has_capability(caller.user, security.CAN_READ):
            raise HTTPException(403, f"Missing capability: {security.CAN_READ}")
        with SessionLocal() as db:
            return _json(body(db, caller))
    except HTTPException as exc:
        message = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail)
        audit.mark_detail(request, mcp_error=_clip(message, _AUDIT_ERROR_LEN))
        raise ToolError(_clip(message, _AUDIT_ERROR_LEN)) from None
    except ToolError as exc:
        audit.mark_detail(request, mcp_error=_clip(str(exc), _AUDIT_ERROR_LEN))
        raise
    except Exception:
        log.exception("MCP tool %s failed", name)
        audit.mark_detail(request, mcp_error="internal error")
        raise ToolError("Internal error") from None


def _selector(version: int | None, date: str | None) -> ConceptSelector:
    if version is not None and date is not None:
        raise HTTPException(400, "Pass at most one of: version, date")
    try:
        return ConceptSelector.model_validate({"v": version, "date": date})
    except ValidationError:
        raise HTTPException(400, f"Invalid date {date!r}; use ISO 8601, e.g. 2026-01-31") from None


def _address(
    name: str | None, taxonomy: str | None, id: int | None
) -> dict[str, Any]:
    """`name` (+ optional `taxonomy`) or `id`, exactly one of the two."""
    if (name is None) == (id is None):
        raise HTTPException(400, "Pass exactly one of: name, id")
    if id is not None:
        return {"concept_id": id}
    return {"taxonomy": taxonomy or settings.default_taxonomy, "name": name}


def _dump(model, rows) -> list[dict]:
    """Serialize like the REST `response_model` does, as plain JSON values."""
    return [model.model_validate(r).model_dump(mode="json", by_alias=True) for r in rows]


def _json(value: Any) -> str:
    """A tool result as one JSON text block (the SDK would split a list into one block per
    item, and drop an empty list altogether)."""
    return json.dumps(value, ensure_ascii=False, default=str)


@mcp.tool(structured_output=False)
def search_concepts(query: str, limit: int = 20) -> str:
    """Search the CORR concept repository by any part of a concept's names (identifiers or
    display names, in every taxonomy). Returns one entry per concept with its matching names
    and its `concept_id`; read one with get_concept."""
    args = {"query": query, "limit": limit}

    def body(db: Session, caller: McpCaller) -> list[dict]:
        if not query.strip():
            raise HTTPException(400, "query must not be empty")
        if not 1 <= limit <= SEARCH_MAX_LIMIT:
            raise HTTPException(400, f"limit must be between 1 and {SEARCH_MAX_LIMIT}")
        return _dump(ConceptSearchResult, services.search_concepts(db, query, limit=limit))

    return _run_tool("search_concepts", args, body)


@mcp.tool(structured_output=False)
def get_concept(
    name: str | None = None,
    taxonomy: str | None = None,
    id: int | None = None,
    version: int | None = None,
    date: str | None = None,
) -> str:
    """Read a concept from the CORR concept repository: its description, documentation and the
    published definition per source. Address it by `name` (in `taxonomy`, default the server's
    default taxonomy) or by `id`. Optionally pin a published `version` or read as of an ISO
    `date`. A name can denote several concepts, so the result is a list."""
    args = {"name": name, "taxonomy": taxonomy, "id": id, "version": version, "date": date}

    def body(db: Session, caller: McpCaller) -> list[dict]:
        where = _address(name, taxonomy, id)
        sel = _selector(version, date)
        payloads, info = concept_routes.read_concepts(
            db, sel=sel, detail=has_capability(caller.user, security.CAN_READ_DETAIL), **where
        )
        concept_routes.mark_read(caller.request, info)
        return _dump(ConceptDetail, payloads)

    return _run_tool("get_concept", args, body)


@mcp.tool(structured_output=False)
def get_concept_history(
    name: str | None = None, taxonomy: str | None = None, id: int | None = None
) -> str:
    """The published version history of one concept in the CORR concept repository, newest
    first: version, source, change type, message, author. Address it by `name` (+ optional
    `taxonomy`) or by `id`."""
    args = {"name": name, "taxonomy": taxonomy, "id": id}

    def body(db: Session, caller: McpCaller) -> list[dict]:
        rows, info = concept_routes.read_history(db, **_address(name, taxonomy, id))
        concept_routes.mark_read(caller.request, info)
        return _dump(ConceptHistoryEntry, rows)

    return _run_tool("get_concept_history", args, body)


@mcp.tool(structured_output=False)
def list_sources() -> str:
    """The data sources of the CORR concept repository a concept can be defined for, with the
    config types each supports."""
    return _run_tool(
        "list_sources", {}, lambda db, _c: _dump(SourceOut, reference_routes.list_sources(db))
    )


@mcp.tool(structured_output=False)
def list_taxonomies() -> str:
    """The taxonomies (naming schemes) of the CORR concept repository; a concept `name` is an
    identifier within one taxonomy."""
    return _run_tool(
        "list_taxonomies",
        {},
        lambda db, _c: _dump(TaxonomyOut, reference_routes.list_taxonomies(db)),
    )


@mcp.tool(structured_output=False)
def get_type_schema(source: str, type: str) -> str:
    """The JSON schema a definition of config `type` for `source` follows in the CORR concept
    repository (see list_sources for the available pairs)."""
    return _run_tool(
        "get_type_schema",
        {"source": source, "type": type},
        lambda _db, _c: reference_routes.source_type_schema(source, type),
    )


# --- the gate --------------------------------------------------------------------------------


@dataclass
class _Runtime:
    manager: StreamableHTTPSessionManager | None = None


_runtime = _Runtime()


def _bearer(scope: Scope) -> str | None:
    for key, value in scope.get("headers") or []:
        if key == b"authorization":
            scheme, _, token = value.decode("latin-1").partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                return token.strip()
            return None
    return None


def _authenticate(token: str) -> tuple[User, Project]:
    """Live checks for one request (sync, run in the threadpool). Raises `HTTPException`."""
    with SessionLocal() as db:
        key, owner = resolve_key(token, db, KEY_KIND_MCP)
        project = db.get(Project, key.project_id) if key.project_id else None
        if project is None:
            raise HTTPException(403, "The MCP token's project no longer exists")
        audit.check_project_usable(db, project)
        db.expunge(project)
        return owner, project


class McpGate:
    """ASGI wrapper in front of the SDK app: bearer check + live checks, then the SDK runs with
    the caller in `_caller`. Failures are JSON `{"detail": ...}` like the REST API's."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        manager = _runtime.manager
        if manager is None:  # pragma: no cover - lifespan not running
            await JSONResponse({"detail": "MCP server not running"}, 503)(scope, receive, send)
            return
        token = _bearer(scope)
        if token is None:
            await JSONResponse({"detail": "Invalid MCP token"}, 401)(scope, receive, send)
            return
        try:
            user, project = await run_in_threadpool(_authenticate, token)
        except HTTPException as exc:
            await JSONResponse({"detail": exc.detail}, exc.status_code)(scope, receive, send)
            return

        request = Request(scope)
        receive = await _peek_tool_call(scope, receive, request, user, project)
        caller = McpCaller(
            user=user, project_id=project.id, request=request
        )
        reset = _caller.set(caller)
        try:
            await manager.handle_request(scope, receive, send)
        finally:
            _caller.reset(reset)


async def _peek_tool_call(
    scope: Scope, receive: Receive, request: Request, user: User, project: Project
) -> Receive:
    """Read the request body and, when it is a `tools/call` request (with an `id`; without one
    it is a notification the SDK acknowledges and never runs), mark the request for the audit
    row here already: the SDK refuses an unknown tool or bad arguments before any tool body
    runs, and such a call must still leave a row. The tool marks the same request again with
    its arguments. Other methods (initialize, tools/list, notifications) stay unmarked.

    Returns a `receive` that replays the consumed body to the SDK. A declared or actual body
    over the SDK's limit is not buffered (the original `receive` goes through, the SDK answers
    413). Never raises for a bad body: the SDK reports that itself."""
    if scope.get("method") != "POST" or _declared_too_large(scope):
        return receive
    messages: list[Message] = []
    size = 0
    complete = False
    while True:
        message = await receive()
        messages.append(message)
        if message["type"] != "http.request":
            break
        size += len(message.get("body", b""))
        if size > DEFAULT_MAX_REQUEST_BODY_SIZE:
            break
        if not message.get("more_body", False):
            complete = True
            break

    if complete:
        try:
            _mark_if_tool_call(b"".join(m.get("body", b"") for m in messages), request, user, project)
        except Exception:  # never let the peek fail a request the SDK would answer
            log.warning("MCP gate could not inspect the request body", exc_info=True)

    async def replay() -> Message:
        if messages:
            return messages.pop(0)
        return await receive()

    return replay


def _declared_too_large(scope: Scope) -> bool:
    """True when `Content-Length` is unparseable or over the SDK's body limit."""
    for key, value in scope.get("headers") or []:
        if key == b"content-length":
            try:
                return int(value) > DEFAULT_MAX_REQUEST_BODY_SIZE
            except ValueError:
                return True
    return False


def _mark_if_tool_call(body: bytes, request: Request, user: User, project: Project) -> None:
    # Parsed exactly as the SDK parses it, so the gate and the SDK agree on what is JSON.
    try:
        payload = pydantic_core.from_json(body)
    except ValueError:
        return
    if not (
        isinstance(payload, dict)
        and payload.get("jsonrpc") == "2.0"
        and payload.get("method") == "tools/call"
        # The SDK's own id rule (str or int, not bool): it answers anything else with a 400.
        and as_request_id(payload.get("id")) is not None
    ):
        return
    params = payload.get("params")
    tool = params.get("name") if isinstance(params, dict) else None
    audit.mark_user(request, user_id=user.id, auth_method=AUTH_METHOD_MCP)
    audit.mark_client(request, client_type=CLIENT_EXTERNAL, project_id=project.id)
    audit.mark_detail(
        request, mcp_tool=_clip(tool, _AUDIT_TOOL_LEN) if isinstance(tool, str) else None
    )


def build_mcp_route() -> Route:
    """The `/mcp` route: the auth gate wrapping the SDK's streamable-HTTP app. A `Route`, not a
    `Mount` (a Mount only matches `/mcp/…` and 307-redirects `/mcp`)."""
    return Route(MCP_PATH, endpoint=McpGate())


def _transport_security() -> TransportSecuritySettings:
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=mcp_allowed_hosts(),
        allowed_origins=mcp_allowed_origins(),
    )


@asynccontextmanager
async def mcp_lifespan() -> AsyncIterator[None]:
    """Runs the SDK session manager for the app's lifetime (FastAPI does not run the lifespan of
    a mounted sub-app). Entered from `main.lifespan` only when MCP is enabled.

    A session manager runs only once, so a fresh one is made per lifespan (a test client may
    boot the app several times in one process)."""
    mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=_transport_security(),
    )
    manager = mcp.session_manager
    async with manager.run():
        _runtime.manager = manager
        try:
            yield
        finally:
            _runtime.manager = None
