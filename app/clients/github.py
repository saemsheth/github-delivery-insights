"""Async client for the GitHub GraphQL API."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic.alias_generators import to_camel

logger = logging.getLogger(__name__)

# Fixed here, so that no setting can send the token anywhere else.
API_URL = "https://api.github.com/graphql"
PAGE_SIZE = 50
# Commits are small, so a page can hold the most GitHub allows.
COMMIT_PAGE_SIZE = 100
MAX_ATTEMPTS = 5
# Issues fetched by number go this many to a query.
NUMBER_BATCH = 50
# A caller is waiting for the answer: longer rate limit waits fail with the time to retry.
MAX_WAIT_SECONDS = 90
# Stop and wait for the reset once this few points remain.
RATE_LIMIT_FLOOR = 50

# shortcut: only the first 100 reviews and 20 closing issues per PR, page them if a repo needs more
PULLS_QUERY = """
query Pulls($owner: String!, $name: String!, $size: Int!, $cursor: String) {
  rateLimit { remaining resetAt }
  repository(owner: $owner, name: $name) {
    defaultBranchRef { name }
    items: pullRequests(
      first: $size, after: $cursor, orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number url title body state isDraft baseRefName additions deletions
        createdAt updatedAt mergedAt closedAt
        author { login type: __typename }
        labels(first: 20) { nodes { name } }
        reviews(first: 100) {
          nodes { state submittedAt author { login type: __typename } comments { totalCount } }
        }
        closingIssuesReferences(first: 20) {
          nodes { number repository { nameWithOwner } }
        }
      }
    }
  }
}
"""

_ISSUE_FIELDS = """
  number title state stateReason createdAt closedAt
  assignments: timelineItems(itemTypes: [ASSIGNED_EVENT], last: 1) {
    nodes { ... on AssignedEvent { createdAt } }
  }
  assignees(first: 1) { nodes { login } }
  milestone { dueOn }
  closures: timelineItems(itemTypes: [CLOSED_EVENT], last: 1) {
    nodes { ... on ClosedEvent { actor { login type: __typename } } }
  }
"""

# Commits on the default branch, by the date they were committed.
COMMITS_QUERY = """
query Commits(
  $owner: String!, $name: String!, $size: Int!, $cursor: String,
  $since: GitTimestamp!, $until: GitTimestamp!
) {
  rateLimit { remaining resetAt }
  repository(owner: $owner, name: $name) {
    defaultBranchRef {
      target {
        ... on Commit {
          history(first: $size, after: $cursor, since: $since, until: $until) {
            pageInfo { hasNextPage endCursor }
            nodes { committedDate author { name user { login } } }
          }
        }
      }
    }
  }
}
"""

ISSUES_QUERY = (
    """
query Issues(
  $owner: String!, $name: String!, $size: Int!, $cursor: String, $since: DateTime!
) {
  rateLimit { remaining resetAt }
  repository(owner: $owner, name: $name) {
    defaultBranchRef { name }
    items: issues(
      first: $size, after: $cursor, filterBy: {since: $since},
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      pageInfo { hasNextPage endCursor }
      nodes {"""
    + _ISSUE_FIELDS
    + """}
    }
  }
}
"""
)


# Build one query that looks up several issues by their numbers.
def _by_number_query(numbers: list[int]) -> str:
    # The only text added to the query is integers, each formatted with `:d`.
    aliases = "".join(
        f"i{number:d}: issueOrPullRequest(number: {number:d}) "
        f"{{ __typename ... on Issue {{{_ISSUE_FIELDS}}} }}\n"
        for number in numbers
    )
    return (
        "query IssuesByNumber($owner: String!, $name: String!) {\n"
        "rateLimit { remaining resetAt }\n"
        f"repository(owner: $owner, name: $name) {{\n{aliases}}}\n}}"
    )


class GitHubError(Exception):
    """A failure with a message that is safe to show to an API caller."""


# Base for reply models: reads GitHub's camelCase names as snake_case.
class _Model(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel)


# Who wrote a PR or a review.
class Actor(_Model):
    login: str
    type: str = "User"

    @property
    def is_bot(self) -> bool:
        return self.type == "Bot" or self.login.endswith("[bot]")


# How many inline comments a review holds.
class _Count(_Model):
    total_count: int


# One review on a PR.
class Review(_Model):
    state: str
    submitted_at: datetime | None
    author: Actor | None
    comments: _Count


# GitHub's wrapper around a list of reviews.
class _Reviews(_Model):
    nodes: list[Review]


# The repository an issue belongs to, as owner/name.
class _RepoName(_Model):
    name_with_owner: str


# An issue that GitHub says a PR closes.
class ClosingIssue(_Model):
    number: int
    repository: _RepoName


# GitHub's wrapper around those issues.
class _ClosingIssues(_Model):
    nodes: list[ClosingIssue]


# One label.
class _Label(_Model):
    name: str


# GitHub's wrapper around a list of labels.
class _Labels(_Model):
    nodes: list[_Label]


# The account behind a commit, when GitHub can tell which it is.
class _User(_Model):
    login: str


# Who git says wrote a commit.
class _GitAuthor(_Model):
    name: str | None
    user: _User | None


# One commit, shaped as GitHub sends it.
class Commit(_Model):
    committed_date: datetime
    author: _GitAuthor | None


# A pull request, shaped as GitHub sends it.
class PullRequest(_Model):
    number: int
    url: str
    title: str
    body: str
    state: str
    is_draft: bool
    base_ref_name: str
    additions: int
    deletions: int
    created_at: datetime
    updated_at: datetime
    merged_at: datetime | None
    closed_at: datetime | None
    author: Actor | None
    labels: _Labels
    reviews: _Reviews
    closing_issues_references: _ClosingIssues


# A person assigned to an issue.
class _Assignee(_Model):
    login: str


# GitHub's wrapper around assignees.
class _Assignees(_Model):
    nodes: list[_Assignee]


# The issue's milestone; only its due date is used.
class Milestone(_Model):
    due_on: datetime | None


# When someone was assigned.
class _Assignment(_Model):
    created_at: datetime


# GitHub's wrapper around assignment events.
class _Assignments(_Model):
    nodes: list[_Assignment]


# Who closed an issue.
class _Closure(_Model):
    actor: Actor | None = None


# GitHub's wrapper around closing events.
class _Closures(_Model):
    nodes: list[_Closure]


# An issue, shaped as GitHub sends it.
class Issue(_Model):
    number: int
    title: str
    state: str
    created_at: datetime
    closed_at: datetime | None
    state_reason: str | None
    assignees: _Assignees
    assignments: _Assignments
    milestone: Milestone | None
    closures: _Closures


# One page of results, with the repository's default branch.
@dataclass
class Page[T]:
    default_branch: str | None
    items: list[T]


# Talks to GitHub, with paging, retries and rate-limit handling.
class GitHubClient:
    # Keep the HTTP client and set the headers.
    def __init__(self, http: httpx.AsyncClient, token: str | None) -> None:
        self._http = http
        self._headers = {"User-Agent": "delivery-insights"}
        if token:
            self._headers["Authorization"] = f"Bearer {token}"
        self._resume_at = 0.0

    def pull_request_pages(self, owner: str, name: str) -> AsyncIterator[Page[PullRequest]]:
        """Pages of pull requests, most recently updated first."""
        return self._pages(PULLS_QUERY, {"owner": owner, "name": name}, PullRequest)

    def issue_pages(self, owner: str, name: str, since: datetime) -> AsyncIterator[Page[Issue]]:
        """Pages of issues updated at or after `since`."""
        variables = {"owner": owner, "name": name, "since": since.isoformat()}
        return self._pages(ISSUES_QUERY, variables, Issue)

    async def issues_by_number(self, owner: str, name: str, numbers: list[int]) -> list[Issue]:
        """The issues among `numbers`. Numbers that are PRs or do not exist are skipped."""
        issues: list[Issue] = []
        for start in range(0, len(numbers), NUMBER_BATCH):
            query = _by_number_query(numbers[start : start + NUMBER_BATCH])
            data = await self._query(query, {"owner": owner, "name": name}, missing_ok=True)
            try:
                issues.extend(
                    Issue.model_validate(node)
                    for node in data["repository"].values()
                    if node and node["__typename"] == "Issue"
                )
            except (KeyError, TypeError, AttributeError, ValidationError) as error:
                raise GitHubError("GitHub returned data in an unexpected shape") from error
        return issues

    # All commits on the default branch in the time given, newest first.
    async def commits(
        self, owner: str, name: str, since: datetime, until: datetime
    ) -> list[Commit]:
        found: list[Commit] = []
        variables: dict[str, Any] = {
            "owner": owner,
            "name": name,
            "since": since.isoformat(),
            "until": until.isoformat(),
            "size": COMMIT_PAGE_SIZE,
            "cursor": None,
        }
        while True:
            data = await self._query(COMMITS_QUERY, variables)
            try:
                branch = data["repository"]["defaultBranchRef"]
                if branch is None:
                    return found  # an empty repository
                history = branch["target"]["history"]
                found.extend(Commit.model_validate(node) for node in history["nodes"])
                info = history["pageInfo"]
                has_next, variables["cursor"] = info["hasNextPage"], info["endCursor"]
            except (KeyError, TypeError, ValidationError) as error:
                raise GitHubError("GitHub returned data in an unexpected shape") from error
            if not has_next:
                return found

    # Yield one checked page at a time until GitHub says there are no more.
    async def _pages[T: BaseModel](
        self, query: str, variables: dict[str, Any], model: type[T]
    ) -> AsyncIterator[Page[T]]:
        cursor: str | None = None
        while True:
            data = await self._query(query, {**variables, "size": PAGE_SIZE, "cursor": cursor})
            try:
                repository = data["repository"]
                connection = repository["items"]
                branch = repository["defaultBranchRef"]
                page = Page(
                    default_branch=branch["name"] if branch else None,
                    items=[model.model_validate(node) for node in connection["nodes"]],
                )
                info = connection["pageInfo"]
                has_next, cursor = info["hasNextPage"], info["endCursor"]
            except (KeyError, TypeError, ValidationError) as error:
                raise GitHubError("GitHub returned data in an unexpected shape") from error
            yield page
            if not has_next:
                return

    # Send one query: retry passing failures, stop at once on permanent ones.
    async def _query(
        self, query: str, variables: dict[str, Any], missing_ok: bool = False
    ) -> dict[str, Any]:
        failure = "GitHub request failed"
        for attempt in range(MAX_ATTEMPTS):
            await self._wait_for_rate_limit()
            delay = float(2**attempt)
            try:
                response = await self._http.post(
                    API_URL,
                    json={"query": query, "variables": variables},
                    headers=self._headers,
                )
            except httpx.TransportError as error:
                failure = f"Could not reach GitHub ({type(error).__name__})"
            else:
                limited = _rate_limit_delay(response)
                if limited is not None:
                    failure, delay = "GitHub rate limit exceeded", limited
                elif response.status_code >= 500:
                    failure = f"GitHub returned {response.status_code}"
                elif response.status_code == 401:
                    raise GitHubError("GitHub rejected the token (401)")
                elif response.status_code != 200:
                    raise GitHubError(f"GitHub refused the request ({response.status_code})")
                else:
                    body = _json_body(response)
                    errors = body.get("errors")
                    if not errors or (missing_ok and all(map(_is_missing_item, errors))):
                        self._note_rate_limit(body)
                        data: dict[str, Any] = body.get("data") or {}
                        return data
                    messages = "; ".join(str(e.get("message")) for e in errors)
                    failure = f"GitHub query failed: {messages}"
                    if any(e.get("type") == "RATE_LIMITED" for e in errors):
                        delay = _seconds_until_reset(response)
                    elif not messages.startswith("Something went wrong"):
                        raise GitHubError(failure)
            if delay > MAX_WAIT_SECONDS:
                raise GitHubError(f"{failure}: try again in {delay:.0f} seconds")
            if attempt + 1 < MAX_ATTEMPTS:
                logger.warning("retrying GitHub request", extra={"reason": failure, "wait": delay})
                await asyncio.sleep(delay)
        raise GitHubError(f"{failure} after {MAX_ATTEMPTS} attempts")

    # Remember when to resume if only a few rate-limit points remain.
    def _note_rate_limit(self, body: dict[str, Any]) -> None:
        limit = (body.get("data") or {}).get("rateLimit")
        if limit and limit["remaining"] <= RATE_LIMIT_FLOOR:
            self._resume_at = datetime.fromisoformat(limit["resetAt"]).timestamp()

    # Before a query, wait for the reset, or fail if the wait is too long.
    async def _wait_for_rate_limit(self) -> None:
        wait = self._resume_at - time.time()
        self._resume_at = 0.0
        if wait > MAX_WAIT_SECONDS:
            raise GitHubError(f"GitHub rate limit used up: try again in {wait:.0f} seconds")
        if wait > 0:
            logger.warning("waiting for GitHub rate limit reset", extra={"wait": round(wait)})
            await asyncio.sleep(wait)


def _is_missing_item(error: dict[str, Any]) -> bool:
    """A NOT_FOUND for one aliased lookup, as opposed to the repository itself."""
    return error.get("type") == "NOT_FOUND" and len(error.get("path") or []) == 2


# Read the reply as a JSON object, or fail with a clear message.
def _json_body(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError as error:
        raise GitHubError("GitHub returned a response that is not JSON") from error
    if not isinstance(body, dict):
        raise GitHubError("GitHub returned data in an unexpected shape")
    return body


# How long until GitHub's rate limit resets.
def _seconds_until_reset(response: httpx.Response) -> float:
    reset = response.headers.get("x-ratelimit-reset")
    if reset is None:
        return 60.0
    return max(float(reset) - datetime.now(UTC).timestamp(), 1.0)


def _rate_limit_delay(response: httpx.Response) -> float | None:
    """Seconds to wait if this response is a primary or secondary rate limit, else None."""
    if response.status_code not in (403, 429):
        return None
    if retry_after := response.headers.get("retry-after"):
        return float(retry_after)
    if response.headers.get("x-ratelimit-remaining") == "0":
        return _seconds_until_reset(response)
    if response.status_code == 429 or "secondary rate limit" in response.text.lower():
        return 60.0
    return None
