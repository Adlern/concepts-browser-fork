"""API-key management, gated by `create_api_key`.

A user mints keys tied to their own account for automation/CI. Keys are presented as bearer
tokens (see `deps.get_current_user`) and carry a subset of the owner's capabilities. Only the
hash is stored, so the plaintext is returned exactly once, at creation.
"""
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, security
from ..config import mcp_server_name, mcp_url, settings
from ..db import get_db
from ..deps import has_capability, require_capability
from ..models import KEY_KIND_API, KEY_KIND_MCP, ApiKey, Project, User, _utcnow
from ..schemas import (
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyOut,
    McpInfoOut,
    McpTokenCreate,
    McpTokenCreated,
    McpTokenOut,
)

router = APIRouter(prefix="/api-keys", tags=["api-keys"])

# Minting/managing keys requires the create_api_key capability.
_can_create = require_capability(security.CREATE_API_KEY)


@router.get("", response_model=list[ApiKeyOut])
def list_keys(db: Session = Depends(get_db), user: User = Depends(_can_create)):
    """The current user's own REST keys, newest first. MCP tokens are listed by `GET /mcp`."""
    return db.scalars(
        select(ApiKey)
        .where(ApiKey.user_id == user.id, ApiKey.kind == KEY_KIND_API)
        .order_by(ApiKey.created_at.desc())
    ).all()


# --- MCP tokens --------------------------------------------------------------------------------
# Declared before `/{key_id}` routes for readability; the methods differ, so order is not load-
# bearing. Revoking an MCP token is the shared `DELETE /api-keys/{key_id}` below.


@router.get("/mcp", response_model=McpInfoOut)
def mcp_info(db: Session = Depends(get_db), user: User = Depends(_can_create)):
    """Whether MCP is enabled, the URL to connect to, and the caller's MCP tokens (newest
    first, revoked included). Disabled ⇒ `enabled:false, url:null, tokens:[]`."""
    if not settings.mcp_enabled:
        return McpInfoOut(enabled=False, url=None, server_name=mcp_server_name(), tokens=[])
    tokens = db.scalars(
        select(ApiKey)
        .where(ApiKey.user_id == user.id, ApiKey.kind == KEY_KIND_MCP)
        .order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
    ).all()
    return McpInfoOut(
        enabled=True,
        url=mcp_url(),
        server_name=mcp_server_name(),
        tokens=[McpTokenOut.model_validate(t) for t in tokens],
    )


@router.post("/mcp", response_model=McpTokenCreated, status_code=status.HTTP_201_CREATED)
def create_mcp_token(
    body: McpTokenCreate,
    db: Session = Depends(get_db),
    user: User = Depends(_can_create),
):
    """Mint an MCP token bound to `project_id` (owner-default scopes, unpinned). 404 when MCP is
    disabled; 400 if the project is unknown, deleted or its license is outdated. The plaintext
    `token` is in the response and cannot be retrieved again."""
    if not settings.mcp_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "MCP is not enabled")
    project = db.get(Project, body.project_id)
    if project is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Project not found")
    try:
        audit.check_project_usable(db, project)
    except HTTPException as exc:
        # Same reason the query path would give, as a 400: the request names a bad project.
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.detail) from None

    # Always the owner default, unpinned — also for admins: the token reads as far as its owner
    # can, follows a promotion, and never writes.
    plaintext, key_hash, key_prefix = security.generate_api_key(security.MCP_TOKEN_PREFIX)
    token = ApiKey(
        user_id=user.id,
        name=body.name,
        key_hash=key_hash,
        key_prefix=key_prefix,
        scopes=security.default_key_scopes(user.capabilities),
        scopes_pinned=False,
        expires_at=_utcnow() + timedelta(days=body.expires_in_days),
        kind=KEY_KIND_MCP,
        project_id=project.id,
    )
    db.add(token)
    db.commit()
    db.refresh(token)
    return McpTokenCreated(
        **McpTokenOut.model_validate(token).model_dump(), token=plaintext, url=mcp_url()
    )


@router.post("", response_model=ApiKeyCreated, status_code=status.HTTP_201_CREATED)
def create_key(
    body: ApiKeyCreate,
    db: Session = Depends(get_db),
    user: User = Depends(_can_create),
):
    """Mint a key. Only admins choose scopes (bounded by their capabilities); everyone else
    gets a read-only key. `create_api_key` is never a scope — a key must not mint more keys.
    The plaintext key is in the response and cannot be retrieved again."""
    if has_capability(user, security.CAN_ADMIN):
        # Admins scope freely within what they hold, minus the key-minting capability itself.
        allowed = security.expand_capabilities(user.capabilities) - {security.CREATE_API_KEY}
        requested = set(body.scopes) - {security.CREATE_API_KEY}
        excess = sorted(requested - allowed)
        if excess:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, f"Scopes exceed your capabilities: {excess}"
            )
        scopes = sorted(requested)
        pinned = True
    else:
        # Non-admins can't scope keys: a key only ever reads, as far as its owner can. It is
        # left unpinned so a later promotion raises it too (see `admin.update_user`).
        scopes = security.default_key_scopes(user.capabilities)
        pinned = False

    plaintext, key_hash, key_prefix = security.generate_api_key()
    expires_at = (
        _utcnow() + timedelta(days=body.expires_in_days)
        if body.expires_in_days is not None
        else None
    )
    key = ApiKey(
        user_id=user.id,
        name=body.name,
        key_hash=key_hash,
        key_prefix=key_prefix,
        scopes=scopes,
        scopes_pinned=pinned,
        expires_at=expires_at,
    )
    db.add(key)
    db.commit()
    db.refresh(key)
    # Serialize the stored row, then attach the one-time plaintext.
    return ApiKeyCreated(**ApiKeyOut.model_validate(key).model_dump(), key=plaintext)


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_key(
    key_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(_can_create),
):
    """Revoke one of the current user's keys (idempotent). Takes effect on the next request."""
    key = db.scalar(
        select(ApiKey).where(ApiKey.id == key_id, ApiKey.user_id == user.id)
    )
    if key is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "API key not found")
    key.revoked = True
    db.commit()
