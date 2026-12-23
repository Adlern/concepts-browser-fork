"""Suggesting a change to a concept's documentation from the app, without a GitHub account.

The documentation repository (api/git_docs.py) may be private, and most readers of this app
have no access to it. With DOCS_REPO_SUGGEST_TOKEN set, a signed-in reader edits the text here
and the change becomes a pull request there: a branch, one commit, and the reader's name in the
description. Reviewing and merging stay on GitHub; nothing is published by suggesting it.

The reader starts from the file as it is on the docs branch right now, not from the published
copy, and the branch is cut from exactly that commit. If the file changes meanwhile, Git merges
the two or reports the conflict to the reviewer; nobody's change is silently undone.

The token must be able to write contents and pull requests, so it is separate from the
read-only DOCS_REPO_TOKEN, which the sidecar holds too.
"""
from __future__ import annotations

import base64
import logging
import re
import secrets
import threading
import time
from collections import deque

import httpx

from . import git_docs
from .config import settings

log = logging.getLogger(__name__)

TIMEOUT = 15.0
# Per user and hour: every suggestion notifies the people watching the repository, and every
# look at the current text uses up some of the token's GitHub quota.
MAX_PER_HOUR = 10
MAX_ASKED_PER_HOUR = 120
BRANCH_PREFIX = "suggest/"
# A concept's name becomes a path in the repository and part of a branch name.
_FILE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_SIGNATURE = "Suggested in the concepts browser by "
_BOM = "\ufeff"

_recent: dict[tuple[str, int], deque[float]] = {}
_recent_lock = threading.Lock()


class SuggestionError(Exception):
    """A suggestion that cannot be made; `status` is the HTTP answer, the message is shown."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def enabled(name: str | None) -> bool:
    return bool(
        git_docs.configured()
        and settings.docs_repo_suggest_token
        and name
        and _FILE_NAME.fullmatch(name)
    )


def _client() -> httpx.Client:
    return httpx.Client(
        base_url=f"{git_docs.GITHUB}/repos/{settings.docs_repo}/",
        timeout=TIMEOUT,
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {settings.docs_repo_suggest_token}",
        },
    )


def _call(client: httpx.Client, method: str, path: str, *, missing_ok: bool = False, **kw):
    """One GitHub call -> its JSON (None for a tolerated 404). Any failure is logged here and
    reaches the reader as one plain sentence."""
    try:
        r = client.request(method, path, **kw)
        if missing_ok and r.status_code == 404:
            return None
        if r.is_success:
            return r.json() if r.content else None
        reason = f"{r.status_code} {r.text[:200]}"
        if r.is_redirect:
            reason += " - has the repository been renamed? Update DOCS_REPO"
    except (httpx.HTTPError, ValueError) as exc:
        reason = repr(exc)
    log.warning("docs repo: %s %s failed (%s)", method, path, reason)
    raise SuggestionError(502, "This did not work. Please try again later.")


def _read(client: httpx.Client, name: str, commit: str) -> tuple[str, str | None]:
    """The concept's file at `commit` -> (text, blob sha); ("", None) when there is none.

    The text is written back later, so a file that cannot be read exactly is refused: decoding
    it leniently would damage lines the reader never touched."""
    found = _call(
        client, "GET", f"contents/{git_docs.file_path(name)}", params={"ref": commit}, missing_ok=True
    )
    if found is None:
        return "", None
    try:
        if found.get("encoding") != "base64":  # GitHub leaves out the content of large files
            raise ValueError(f"encoding {found.get('encoding')}")
        return base64.b64decode(found["content"]).decode(), found["sha"]
    except ValueError as exc:
        log.warning("docs repo: %s.md cannot be edited in the app (%s)", name, exc)
        raise SuggestionError(409, "This text cannot be edited here.") from exc


def _parse(name: str, original: str) -> dict[str, str | None]:
    return git_docs.parse(name, original.removeprefix(_BOM))


def _with_body(name: str, original: str, body: str) -> str:
    """`original` with its text replaced: front matter, title, BOM and line endings stay as
    they are, so the diff shows the reader's change and nothing else. (A file mixing both line
    endings is written with LF.)"""
    text = original.removeprefix(_BOM).replace("\r\n", "\n").rstrip()
    old = git_docs.parse(name, text)
    title = f"# {name}\n\n"
    if not text:
        head = title
    elif old["body"]:
        head = text[: -len(old["body"])]
    else:
        head = f"{text}\n\n"
    # Without front matter and title above it, a text starting with `---` would become front
    # matter itself; the title keeps it text.
    for new in (f"{head}{body}\n", f"{head}{title}{body}\n"):
        if git_docs.parse(name, new) == {"body": body, "status": old["status"]}:
            break
    else:
        raise SuggestionError(400, "This text cannot be saved here.")
    if "\n" in original and original.count("\n") == original.count("\r\n"):
        new = new.replace("\n", "\r\n")
    return (_BOM if original.startswith(_BOM) else "") + new


def _clean(name: str, body: str) -> str:
    """The reader's text without surrounding blank lines, and without the title in case they
    typed it: the file has its own."""
    lines = body.replace("\r\n", "\n").strip("\n").rstrip().split("\n")
    if lines[0].strip() == f"# {name}":
        lines = lines[1:]
    return "\n".join(lines).strip("\n")


def _inert(text: str) -> str:
    """Free text in a pull request must not notify people (@name) or refer to issues, which
    can close them on merge (#1, GH-1, a link to one). Entities and Markdown's backslashes
    would spell the same."""
    for pattern in (
        r"[@#](?=\w)",
        r"&(?=\w+;)",
        r"GH\\?-(?=\d)",
        r"(?:issues|pull|discussions)\\?/(?=\d)",
    ):
        text = re.sub(pattern, lambda m: f"{m[0]}\u200b", text, flags=re.IGNORECASE)
    return text


def _description(author: str, message: str) -> str:
    """Who suggested it, then the reader's words as a quote. In this order and quoted, because
    a comment or code fence opened in the message must not hide or replace the name."""
    quoted = "\n".join(f"> {line}".rstrip() for line in _inert(message).splitlines())
    return f"{_SIGNATURE}{_inert(' '.join(author.split()))}\n\n{quoted}"


def _take_slot(kind: str, user_id: int, limit: int) -> None:
    now = time.monotonic()
    with _recent_lock:
        slots = _recent.setdefault((kind, user_id), deque())
        while slots and now - slots[0] > 3600:
            slots.popleft()
        if len(slots) >= limit:
            raise SuggestionError(429, "That is a lot within an hour. Please try again later.")
        slots.append(now)


def _return_slot(kind: str, user_id: int) -> None:
    with _recent_lock:
        if slots := _recent.get((kind, user_id)):
            slots.pop()


def start(name: str, *, user_id: int) -> dict:
    """What the reader edits: the current text, and the commit it was read from."""
    _take_slot("ask", user_id, MAX_ASKED_PER_HOUR)
    with _client() as client:
        commit = _call(client, "GET", f"commits/{settings.docs_repo_branch}")["sha"]
        text, _ = _read(client, name, commit)
    return {"name": name, "base": commit, "text": _parse(name, text)["body"] or ""}


def submit(name: str, *, base: str, text: str, message: str, user_id: int, author: str) -> dict:
    """Open the pull request -> {number}. Of the reader, only `author` goes to GitHub; the
    audit log holds the account."""
    body = _clean(name, text)
    message = message.strip()
    if not body or not message:
        raise SuggestionError(400, "The text and the reason must not be empty.")
    _take_slot("ask", user_id, MAX_ASKED_PER_HOUR)
    with _client() as client:
        # `base` comes back from the browser: only a commit of the docs branch may be built on,
        # or the pull request would carry somebody else's unmerged changes along.
        compared = _call(
            client, "GET", f"compare/{base}...{settings.docs_repo_branch}", missing_ok=True
        )
        if compared is None or compared["status"] not in ("identical", "ahead"):
            raise SuggestionError(
                409,
                "The documentation has been rewritten meanwhile. Copy your text and start over.",
            )
        original, blob = _read(client, name, base)
        if body == _parse(name, original)["body"]:
            raise SuggestionError(400, "The text is unchanged.")
        content = _with_body(name, original, body).encode()

        _take_slot("suggest", user_id, MAX_PER_HOUR)
        try:
            pull = _open_pull(
                client, name, base, blob, content, _description(author, message), message.splitlines()[0]
            )
        except SuggestionError:
            _return_slot("suggest", user_id)
            raise
    git_docs.refresh_pulls_soon()
    return {"number": pull["number"]}


def _open_pull(
    client: httpx.Client,
    name: str,
    base: str,
    blob: str | None,
    content: bytes,
    description: str,
    first_line: str,
) -> dict:
    """Branch, commit, pull request; the branch goes again when a later step fails."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "-", name)
    branch = f"{BRANCH_PREFIX}{safe}-{secrets.token_hex(4)}"
    title = first_line if len(first_line) <= 100 else f"{first_line[:99].rstrip()}…"
    _call(client, "POST", "git/refs", json={"ref": f"refs/heads/{branch}", "sha": base})
    try:
        _call(
            client,
            "PUT",
            f"contents/{git_docs.file_path(name)}",
            json={
                "message": f"{name}: suggested change",
                "content": base64.b64encode(content).decode(),
                "branch": branch,
                **({"sha": blob} if blob else {}),
            },
        )
        return _call(
            client,
            "POST",
            "pulls",
            json={
                "title": f"{name}: {_inert(title)}",
                "head": branch,
                "base": settings.docs_repo_branch,
                "body": description,
            },
        )
    except SuggestionError:
        try:
            _call(client, "DELETE", f"git/refs/heads/{branch}")
        except SuggestionError:
            pass  # logged; a leftover branch without a pull request does no harm
        raise


def suggested_by(pull: dict) -> str | None:
    """Who suggested an open pull request in the app. Only believed on a branch of the docs
    repository itself, which is where `submit` puts it; a fork may write what it likes."""
    head = pull.get("head") or {}
    if (head.get("repo") or {}).get("full_name", "").lower() != settings.docs_repo.lower():
        return None
    if not (head.get("ref") or "").startswith(BRANCH_PREFIX):
        return None
    first = (pull.get("body") or "").splitlines()[:1]
    if not first or not first[0].startswith(_SIGNATURE):
        return None
    return first[0].removeprefix(_SIGNATURE).replace("\u200b", "").strip() or None
