"""Per-concept documentation from a Git repository of Markdown files, and its open PRs.

An alternative to the Notion export (api/notion_pull.py): with DOCS_REPO set, the documentation
lives in a GitHub repository as one Markdown file per concept, ``<DOCS_REPO_DIR>/<name>.md`` (file
name = the concept's name in NOTION_DOCS_TAXONOMY). Changes are pull requests; merging one
publishes it. Two things come from here:

- ``pull_git_docs`` writes the files on DOCS_REPO_BRANCH into ``notion_docs.json``, as ``{name:
  {body, status, url}}``, which ``api/importer.py`` applies like the Notion export. It takes precedence over Notion when both are configured.
- ``doc_pulls`` lists the open pull requests touching a concept's file, for the concept page.
  The answer is cached for DOCS_REPO_PULLS_TTL seconds, so a busy page costs GitHub a handful of
  requests per TTL rather than one per view.

A file is free Markdown, with optional front matter whose `status` is the workflow label::

    ---
    status: Publication ready
    ---

    # urine_output

    Anything, in any structure.

The sidecar owns the same pull in ``sync/sync.py``; see api/notion_pull.py for why the two
are deliberate duplicates.
"""
from __future__ import annotations

import io
import json
import logging
import tarfile
import threading
import time
from pathlib import Path, PurePosixPath

import httpx

from .config import settings

log = logging.getLogger(__name__)
# httpx logs every URL, and GitHub redirects a private tarball to one carrying a credential.
logging.getLogger("httpx").setLevel(logging.WARNING)

GITHUB = "https://api.github.com"
TIMEOUT = 30.0
# The PR listing answers a page view, so it gives up early and looks at a bounded number of PRs.
PULLS_TIMEOUT = 5.0
MAX_PULLS = 50
# Seconds a failed listing is remembered before GitHub is asked again.
PULLS_RETRY = 60


def configured() -> bool:
    return bool(settings.docs_repo)


def _dir() -> str:
    return settings.docs_repo_dir.strip("/")


def _headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if settings.docs_repo_token:
        headers["Authorization"] = f"Bearer {settings.docs_repo_token}"
    return headers


def _client(timeout: float = TIMEOUT) -> httpx.Client:
    return httpx.Client(timeout=timeout, follow_redirects=True)


def _get(client: httpx.Client, url: str, params: dict | None = None) -> httpx.Response:
    r = client.get(url, headers=_headers(), params=params)
    if r.status_code != 200:
        # Not raise_for_status(): its message holds the redirect target, credential included.
        raise RuntimeError(f"GitHub answered {r.status_code} for {url}")
    return r


def repo_files_url() -> str:
    """What the `notion_url` of every concept documented in this repository starts with."""
    return f"https://github.com/{settings.docs_repo}/blob/"


def file_url(name: str) -> str:
    return f"https://github.com/{settings.docs_repo}/blob/{settings.docs_repo_branch}/{_dir()}/{name}.md"


def edit_url(name: str) -> str:
    """GitHub's web editor for the file; saving there offers to open a pull request."""
    return f"https://github.com/{settings.docs_repo}/edit/{settings.docs_repo_branch}/{_dir()}/{name}.md"


def new_url(name: str) -> str:
    """GitHub's 'create file' form, prefilled with the file name and title."""
    skeleton = f"# {name}\n\n"
    return str(
        httpx.URL(
            f"https://github.com/{settings.docs_repo}/new/{settings.docs_repo_branch}/{_dir()}",
            params={"filename": f"{name}.md", "value": skeleton},
        )
    )


def parse(name: str, text: str) -> dict[str, str | None]:
    """One file -> {body, status}. The text is free Markdown and kept as written, minus the
    front matter and a leading ``# <name>`` title (the page already shows the name). Front
    matter keys other than `status` are ignored."""
    lines = text.replace("\r\n", "\n").split("\n")
    status = None
    if lines[0].rstrip() == "---":
        end = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---"), None)
        if end is not None:  # an unclosed block is text, as it is on GitHub
            for line in lines[1:end]:
                key, _, value = line.partition(":")
                if key.strip() == "status":
                    status = value.strip().strip("\"'") or None
            lines = lines[end + 1:]
    body = "\n".join(lines).strip("\n")
    title, _, rest = body.partition("\n")
    if title.strip() == f"# {name}":
        body = rest.strip("\n")
    return {"body": body.rstrip() or None, "status": status}


def docs_from_tarball(data: bytes) -> dict[str, dict]:
    """The repository tarball GitHub serves -> the importer's docs mapping.

    The archive's top directory is ``<owner>-<repo>-<sha>/``; files are matched below it.
    Finding none is an error: the importer clears documentation whose file is gone, and a
    mistyped DOCS_REPO_DIR must not clear all of it.
    """
    docs: dict[str, dict] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar:
            if not member.isfile():
                continue
            path = PurePosixPath(*PurePosixPath(member.name).parts[1:])
            if str(path.parent) != _dir() or path.suffix != ".md":
                continue
            fh = tar.extractfile(member)
            if fh is None:
                continue
            text = fh.read().decode("utf-8-sig", errors="replace")
            docs[path.stem] = {**parse(path.stem, text), "url": file_url(path.stem)}
    if not docs:
        raise RuntimeError(f"no {_dir()}/*.md in {settings.docs_repo}")
    return docs


def fetch_git_docs(client: httpx.Client) -> dict[str, dict]:
    url = f"{GITHUB}/repos/{settings.docs_repo}/tarball/{settings.docs_repo_branch}"
    return docs_from_tarball(_get(client, url).content)


def pull_git_docs() -> int | None:
    """Fetch the docs and write them to ``reference_notion_docs_file``.

    Returns the number of documented concepts, or None when no docs repo is configured. Every
    failure past that point propagates, as in pull_notion_docs.
    """
    if not configured():
        return None
    with _client() as client:
        docs = fetch_git_docs(client)
    path = Path(settings.reference_notion_docs_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(docs, indent=1, sort_keys=True))
    return len(docs)


# --- open pull requests ------------------------------------------------------------------------

class PullsUnavailable(RuntimeError):
    """GitHub could not be asked and there is no earlier answer to fall back on."""


# (when to ask again, last good answer or None)
_pulls_cache: tuple[float, dict[str, list[dict]] | None] = (0.0, None)
_pulls_refresh = threading.Lock()
# {PR number: (head sha, {concept name: file status})} — a PR's files change only with its head.
_pull_files: dict[int, tuple[str, dict[str, str]]] = {}


def _touched(client: httpx.Client, url: str) -> dict[str, str]:
    """``{concept name: file status}`` of one PR. GitHub lists at most 3000 files of a PR."""
    out: dict[str, str] = {}
    for page in range(1, 31):
        files = _get(client, url, {"per_page": 100, "page": page}).json()
        for f in files:
            for key in ("filename", "previous_filename"):
                path = PurePosixPath(f.get(key) or "")
                if str(path.parent) == _dir() and path.suffix == ".md":
                    out.setdefault(path.stem, f.get("status") or "modified")
        if len(files) < 100:
            break
    return out


def fetch_doc_pulls(client: httpx.Client) -> dict[str, list[dict]]:
    """``{concept name: [open PR touching its file, most recently updated first]}``."""
    base = f"{GITHUB}/repos/{settings.docs_repo}/pulls"
    pulls = _get(
        client,
        base,
        {
            "state": "open",
            "base": settings.docs_repo_branch,
            "sort": "updated",
            "direction": "desc",
            "per_page": MAX_PULLS,
        },
    ).json()
    if len(pulls) == MAX_PULLS:
        log.warning("docs repo: only the %d latest open pull requests are listed", MAX_PULLS)
    by_name: dict[str, list[dict]] = {}
    for pr in pulls:
        number, sha = pr["number"], pr["head"]["sha"]
        if _pull_files.get(number, ("",))[0] != sha:
            _pull_files[number] = (sha, _touched(client, f"{base}/{number}/files"))
        for name, change in _pull_files[number][1].items():
            by_name.setdefault(name, []).append(
                {
                    "number": number,
                    "title": pr["title"],
                    "url": pr["html_url"],
                    "files_url": f"{pr['html_url']}/files",
                    "author": (pr.get("user") or {}).get("login"),
                    "draft": bool(pr.get("draft")),
                    "change": change,
                    "updated_at": pr.get("updated_at"),
                }
            )
    for number in set(_pull_files) - {pr["number"] for pr in pulls}:
        del _pull_files[number]
    return by_name


def doc_pulls(names: list[str]) -> list[dict]:
    """Open PRs touching any of a concept's names, from the cache when it is fresh enough.

    One request refreshes; the others never wait for it but take the last good answer, or
    raise PullsUnavailable when there is none. A failed refresh keeps the last good answer
    and is not repeated for PULLS_RETRY seconds, so a GitHub that hangs costs one thread.
    """
    global _pulls_cache
    due, pulls = _pulls_cache
    if time.monotonic() >= due and _pulls_refresh.acquire(blocking=False):
        try:
            try:
                with _client(PULLS_TIMEOUT) as client:
                    pulls = fetch_doc_pulls(client)
                wait = settings.docs_repo_pulls_ttl
            except Exception as exc:  # noqa: BLE001 — a proxy's HTML page fails as ValueError
                log.warning("docs repo: listing open pull requests failed (%s)", exc)
                wait = min(PULLS_RETRY, settings.docs_repo_pulls_ttl)
            _pulls_cache = (time.monotonic() + wait, pulls)
        finally:
            _pulls_refresh.release()
    if pulls is None:
        raise PullsUnavailable("open pull requests are not known yet")
    found = {pr["number"]: pr for name in names for pr in pulls.get(name, [])}
    return sorted(found.values(), key=lambda pr: pr["updated_at"] or "", reverse=True)


def reset_cache() -> None:
    global _pulls_cache
    _pulls_cache = (0.0, None)
    _pull_files.clear()
