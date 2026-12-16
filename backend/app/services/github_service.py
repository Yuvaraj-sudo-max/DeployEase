"""GitHub repository URL validation, branch/commit retrieval, and PAT management (SRS Module 4)."""

from __future__ import annotations

import re
from typing import Any

import requests

from ..extensions import db
from ..models import Application, GitHubConnection
from ..models.base import utcnow
from ..utils.crypto import decrypt_secret, encrypt_secret

GITHUB_URL_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
GITHUB_API_BASE = "https://api.github.com"


class GitHubIntegrationError(Exception):
    """Domain error for GitHub validation and API communication."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def parse_github_url(repository_url: str) -> tuple[str, str]:
    """Strictly validate an HTTPS GitHub URL and return (owner, repo)."""
    cleaned = (repository_url or "").strip()
    match = GITHUB_URL_RE.match(cleaned)
    if not match:
        raise GitHubIntegrationError(
            "INVALID_GITHUB_URL",
            "Repository URL must use https://github.com/<owner>/<repo> format.",
            422,
        )
    owner, repo = match.group(1), match.group(2)
    if owner in (".", "..") or repo in (".", ".."):
        raise GitHubIntegrationError("INVALID_GITHUB_URL", "Invalid repository path.", 422)
    return owner, repo


def _github_headers(token: str | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "DeployEase-Platform/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def get_decrypted_repo_token(application: Application) -> str | None:
    """Decrypt stored GitHub token if present for an application."""
    conn = application.github_connection
    if conn and conn.encrypted_token:
        return decrypt_secret(conn.encrypted_token)
    return None


def validate_repository_access(
    repository_url: str, access_token: str | None = None
) -> dict[str, Any]:
    """Verify repository existence and accessibility via GitHub REST API."""
    owner, repo = parse_github_url(repository_url)
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}"
    try:
        resp = requests.get(url, headers=_github_headers(access_token), timeout=10)
    except requests.RequestException as exc:
        raise GitHubIntegrationError(
            "GITHUB_UNREACHABLE",
            f"Unable to reach GitHub API: {exc}",
            502,
        ) from exc

    if resp.status_code == 404:
        raise GitHubIntegrationError(
            "REPO_NOT_FOUND",
            "GitHub repository not found or requires a valid private access token.",
            404,
        )
    if resp.status_code in (401, 403):
        raise GitHubIntegrationError(
            "GITHUB_AUTH_FAILED",
            "GitHub rejected the access token or rate-limited the request.",
            403,
        )
    if resp.status_code >= 400:
        raise GitHubIntegrationError(
            "GITHUB_API_ERROR",
            f"GitHub API returned status {resp.status_code}.",
            502,
        )

    data = resp.json()
    return {
        "owner": owner,
        "repo": repo,
        "full_name": data.get("full_name", f"{owner}/{repo}"),
        "default_branch": data.get("default_branch", "main"),
        "private": bool(data.get("private", False)),
        "html_url": data.get("html_url", f"https://github.com/{owner}/{repo}"),
        "description": data.get("description") or "",
    }


def list_repository_branches(
    repository_url: str, access_token: str | None = None
) -> list[dict[str, Any]]:
    """Retrieve available branches from GitHub."""
    owner, repo = parse_github_url(repository_url)
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}/branches?per_page=100"
    try:
        resp = requests.get(url, headers=_github_headers(access_token), timeout=10)
    except requests.RequestException as exc:
        raise GitHubIntegrationError("GITHUB_UNREACHABLE", f"GitHub API error: {exc}", 502) from exc

    if resp.status_code != 200:
        raise GitHubIntegrationError(
            "BRANCH_FETCH_FAILED",
            f"Failed to retrieve branches (HTTP {resp.status_code}).",
            resp.status_code if resp.status_code in (401, 403, 404) else 502,
        )
    return [
        {"name": item["name"], "commit_sha": item["commit"]["sha"]}
        for item in resp.json()
    ]


def get_branch_commit(
    repository_url: str, branch: str, access_token: str | None = None
) -> dict[str, Any]:
    """Fetch latest commit SHA and metadata for a selected branch."""
    owner, repo = parse_github_url(repository_url)
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}/commits/{branch}"
    try:
        resp = requests.get(url, headers=_github_headers(access_token), timeout=10)
    except requests.RequestException as exc:
        raise GitHubIntegrationError("GITHUB_UNREACHABLE", f"GitHub API error: {exc}", 502) from exc

    if resp.status_code == 404 or resp.status_code == 422:
        raise GitHubIntegrationError(
            "BRANCH_NOT_FOUND",
            f"Branch '{branch}' was not found in repository {owner}/{repo}.",
            404,
        )
    if resp.status_code >= 400:
        raise GitHubIntegrationError(
            "COMMIT_FETCH_FAILED",
            f"Failed to retrieve commit metadata (HTTP {resp.status_code}).",
            502,
        )
    payload = resp.json()
    commit_info = payload.get("commit", {})
    author_info = commit_info.get("author", {})
    return {
        "sha": payload.get("sha", ""),
        "message": (commit_info.get("message") or "").splitlines()[0][:500],
        "author": author_info.get("name", ""),
        "date": author_info.get("date", ""),
    }


def list_repo_root_files(
    repository_url: str, branch: str, access_token: str | None = None
) -> set[str]:
    """List top-level file names in the repository branch for pre-deployment validation."""
    owner, repo = parse_github_url(repository_url)
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}/contents?ref={branch}"
    try:
        resp = requests.get(url, headers=_github_headers(access_token), timeout=10)
    except requests.RequestException as exc:
        raise GitHubIntegrationError("GITHUB_UNREACHABLE", f"GitHub API error: {exc}", 502) from exc

    if resp.status_code != 200:
        raise GitHubIntegrationError(
            "REPO_INSPECT_FAILED",
            f"Could not inspect repository files for branch '{branch}'.",
            400,
        )
    entries = resp.json()
    if not isinstance(entries, list):
        return set()
    return {item.get("name", "") for item in entries if item.get("name")}


def upsert_github_connection(
    application: Application,
    repository_url: str,
    access_token: str | None = None,
    is_private: bool = False,
) -> GitHubConnection:
    """Validate and store/update encrypted GitHub connection metadata."""
    owner, repo = parse_github_url(repository_url)
    conn = application.github_connection
    if not conn:
        conn = GitHubConnection(
            application_id=application.id,
            repo_owner=owner,
            repo_name=repo,
        )
        db.session.add(conn)

    conn.repo_owner = owner
    conn.repo_name = repo
    conn.is_private = is_private
    if access_token:
        conn.encrypted_token = encrypt_secret(access_token)

    effective_token = access_token or (
        decrypt_secret(conn.encrypted_token) if conn.encrypted_token else None
    )

    try:
        info = validate_repository_access(repository_url, effective_token)
        conn.is_private = info["private"] or is_private
        conn.connection_status = "connected"
        conn.last_verified_at = utcnow()
        conn.last_error = None
        application.repository_url = repository_url.strip()
        db.session.commit()
        return conn
    except GitHubIntegrationError as exc:
        conn.connection_status = "error"
        conn.last_error = exc.message
        db.session.commit()
        raise
