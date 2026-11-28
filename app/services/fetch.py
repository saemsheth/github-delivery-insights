"""Read a repository's recent pull requests and issues from GitHub, live, into memory."""

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime

from app.clients import github
from app.clients.github import GitHubError as GitHubError  # re-exported for the API layer
from app.services import matching
from app.services.metrics import Dataset
from app.services.plans import plan_item
from app.services.records import Commit, PullRequest, Review
from app.services.repo_ref import RepoRef

logger = logging.getLogger(__name__)

# At most this many older issues are fetched by number for one request.
MAX_LINKED_ISSUES = 200

ClientFactory = Callable[[], AbstractAsyncContextManager[github.GitHubClient]]


async def fetch_dataset(client: github.GitHubClient, ref: RepoRef, cutoff: datetime) -> Dataset:
    """Everything updated since `cutoff`, plus older issues that those PRs close or mention."""
    full_name = f"{ref.owner}/{ref.repo}"
    prs: dict[int, PullRequest] = {}
    closing: dict[int, set[int]] = {}  # issue number -> PRs that close it
    mentioned: set[int] = set()
    default_branch: str | None = None
    async for page in client.pull_request_pages(ref.owner, ref.repo):
        default_branch = page.default_branch
        # GitHub cannot filter PRs by update time, so read newest first and stop at old ones.
        fresh = [pr for pr in page.items if pr.updated_at >= cutoff]
        for node in fresh:
            prs[node.number] = _pull_request(node)
            for issue_number in _closing_numbers(node, full_name):
                closing.setdefault(issue_number, set()).add(node.number)
            for text in (node.title, node.body):
                mentioned.update(matching.find_references(text, full_name))
        if len(fresh) < len(page.items):
            break

    issues: dict[int, github.Issue] = {}
    async for issue_page in client.issue_pages(ref.owner, ref.repo, cutoff):
        issues.update((issue.number, issue) for issue in issue_page.items)

    # Without these, a PR closing a months-old issue would count as unplanned.
    known = issues.keys() | prs.keys()
    # Closing references first, so the cap drops mere mentions before them. Newest first.
    wanted = sorted(closing.keys() - known, reverse=True)
    wanted += sorted(mentioned - closing.keys() - known, reverse=True)
    if len(wanted) > MAX_LINKED_ISSUES:
        # shortcut: the rest stay unlinked, raise the cap if a repo hits it
        logger.warning("linked issue cap hit", extra={"wanted": len(wanted)})
    older = await client.issues_by_number(ref.owner, ref.repo, wanted[:MAX_LINKED_ISSUES])
    issues.update((issue.number, issue) for issue in older)

    items = [plan_item(issues[n], list(closing.get(n, ()))) for n in sorted(issues)]
    return Dataset(default_branch, items, prs, matching.match(items, prs, full_name))


# Commits on the default branch between two moments.
async def fetch_commits(
    client: github.GitHubClient, ref: RepoRef, since: datetime, until: datetime
) -> list[Commit]:
    found = await client.commits(ref.owner, ref.repo, since, until)
    return [_commit(node) for node in found]


# Name a commit's author by GitHub login where possible.
def _commit(node: github.Commit) -> Commit:
    author = node.author
    name = (author.user.login if author.user else author.name) if author else None
    # A bot often has no user account here, only its git name.
    bot = any(
        value and value.endswith("[bot]") for value in (name, author.name if author else None)
    )
    return Commit(name, node.committed_date, bot)


# Convert GitHub's PR into the record the metrics use.
def _pull_request(node: github.PullRequest) -> PullRequest:
    author = node.author
    return PullRequest(
        number=node.number,
        url=node.url,
        title=node.title,
        body=node.body,
        base_branch=node.base_ref_name,
        state=node.state.lower(),
        created_at=node.created_at,
        merged_at=node.merged_at,
        closed_at=node.closed_at,
        author=author.login if author else None,
        author_is_bot=author is not None and author.is_bot,
        labels=tuple(label.name for label in node.labels.nodes),
        additions=node.additions,
        deletions=node.deletions,
        is_draft=node.is_draft,
        # A pending review is an unsent draft, visible only to its author.
        reviews=tuple(
            Review(
                r.author.login if r.author else None,
                r.submitted_at,
                r.state,
                r.comments.total_count,
                r.author is not None and r.author.is_bot,
            )
            for r in node.reviews.nodes
            if r.state != "PENDING"
        ),
    )


def _closing_numbers(pr: github.PullRequest, full_name: str) -> list[int]:
    # Issue numbers are only unique per repository, so drop cross-repository references.
    return [
        ref.number
        for ref in pr.closing_issues_references.nodes
        if ref.repository.name_with_owner.lower() == full_name
    ]
