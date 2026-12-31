"""GitHub connector: read-only code health of one repository (METRICS §6).

What it does:
    ``GitHubSource`` reads one repository's main branch, counts its open
    issues and open pull requests (search totals, never the items), and works
    out how the newest commit on the main branch built across its workflows,
    through the ``JsonGetter`` the core hands it. ``FakeGitHubSource`` serves a
    fixed shape for tests. ``GitHubBuildLog`` reads, only when triage asks,
    the newest failed run's first failed job log (ADR-029): a cleaned,
    redacted excerpt that is always untrusted; ``FakeGitHubBuildLog`` stands
    in for it. ``GitHubFiles`` reads, for the scout (ADR-039), the main
    branch's paths (secret files left out) and a few files' text, always
    untrusted; ``GitHubRepos`` lists the repositories the token covers;
    ``GitHubProfile`` reads a project's languages and the providers code
    finds in it (F17 slice 5b-1). ``GitHubCode`` reads, only when an agent
    asks, one pull request (title, description, changed files with patches)
    or one file's text, cut at the SDK's caps and always untrusted.
    ``GitHubChanges`` reads what reached the main branch between two commits, for the
    project's fact sheet (titles, first lines and paths: untrusted, cut, cleaned by the core).

Public interface:
    ``GitHubSource``, ``FakeGitHubSource``, ``GitHubBuildLog``,
    ``FakeGitHubBuildLog``, ``GitHubFiles``, ``GitHubProfile``, ``Head``, ``GitHubRepos``, ``GitHubCode``,
    ``GitHubChanges``,
    ``BASE_URL``, ``ALLOWED_HOSTS``, ``LOG_HOST``, ``API_HEADERS``, ``SOURCE``.
    Manifest: ``plugin.yaml`` next to this file.

How to test:
    ``uv run pytest tests/unit/test_github_mapping.py tests/contract/test_repo_source_contract.py``
    ``uv run pytest tests/unit/test_github_logs.py tests/contract/test_build_log_contract.py``
    (a pretend GitHub; no real network).

Must never:
    Call anything but its named GET endpoints; read an issue title, a body, a
    name or a commit message (people write those, so they are untrusted), the
    one build log, the scout's files, an agent's pull request or file and
    the fact sheet's titles aside, which are handed on untrusted; read or list a secret file
    (the SDK's list);
    hold or log the token (the core's client carries it); guess a count
    GitHub says is incomplete.
"""

from agentzaaheen.plugins.connectors.github.adapter import ALLOWED_HOSTS, API_HEADERS, BASE_URL, GitHubSource
from agentzaaheen.plugins.connectors.github.changes import GitHubChanges
from agentzaaheen.plugins.connectors.github.fake import FakeGitHubBuildLog, FakeGitHubSource
from agentzaaheen.plugins.connectors.github.files import (
    DocList,
    GitHubDocs,
    GitHubFiles,
    GitHubProfile,
    GitHubRepos,
    Head,
)
from agentzaaheen.plugins.connectors.github.logs import LOG_HOST, GitHubBuildLog
from agentzaaheen.plugins.connectors.github.mapping import SOURCE
from agentzaaheen.plugins.connectors.github.review import GitHubCode

__all__ = [
    "ALLOWED_HOSTS",
    "API_HEADERS",
    "BASE_URL",
    "LOG_HOST",
    "SOURCE",
    "DocList",
    "FakeGitHubBuildLog",
    "FakeGitHubSource",
    "GitHubBuildLog",
    "GitHubChanges",
    "GitHubCode",
    "GitHubDocs",
    "GitHubFiles",
    "GitHubProfile",
    "GitHubRepos",
    "GitHubSource",
    "Head",
]
