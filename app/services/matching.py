"""Exact issue-to-pull-request matching. No guessing: an unmatched PR is unplanned work."""

import re
from collections.abc import Iterable, Mapping
from datetime import datetime

from app.services.plans import PlanItem
from app.services.records import PullRequest
from app.services.text import strip_code_and_urls, strip_links

EXPLICIT = "explicit"
REFERENCE = "reference"

# `#12`, optionally written `owner/repo#12`. The lookbehind stops a match starting mid-word,
# after a slash or inside `&#12;`. At most 9 digits keeps the number a valid GraphQL Int.
_MENTION = re.compile(r"(?<![\w/#&.-])([\w.-]+/[\w.-]+)?#(\d{1,9})(?!\w|\.\d)")


def find_references(text: str, full_name: str) -> set[int]:
    """Numbers that `text` mentions in this repository. They may be issues or PRs."""
    return {
        int(number)
        # Links go first, while their URLs are still there to mark where each link ends.
        for repo, number in _MENTION.findall(strip_code_and_urls(strip_links(text)))
        if not repo or repo.lower() == full_name.lower()
    }


def match(
    items: Iterable[PlanItem], prs: Mapping[int, PullRequest], full_name: str
) -> dict[int, list[tuple[PullRequest, str]]]:
    """Each issue's linked PRs and the rule behind each link, `explicit` winning over
    `reference`, in number order."""
    rules: dict[tuple[int, int], str] = {}
    closed_at: dict[int, datetime | None] = {}
    for item in items:
        closed_at[item.number] = item.closed_at
        for pr_number in item.closing_prs:
            if pr_number in prs:
                rules[item.number, pr_number] = EXPLICIT
    for pr in prs.values():
        mentioned = find_references(pr.title, full_name) | find_references(pr.body, full_name)
        # Only known issues: a mention of another PR, or of an unknown number, links nothing.
        for issue_number in mentioned & closed_at.keys():
            closed = closed_at[issue_number]
            # An issue closed before the PR existed is background, not something it delivers.
            if closed is None or closed >= pr.created_at:
                rules.setdefault((issue_number, pr.number), REFERENCE)
    links: dict[int, list[tuple[PullRequest, str]]] = {}
    for (issue_number, pr_number), rule in sorted(rules.items()):
        links.setdefault(issue_number, []).append((prs[pr_number], rule))
    return links


def shipped_at(linked_prs: Iterable[PullRequest]) -> datetime | None:
    """When an issue shipped: its last merge, once no linked PR is still open.

    A PR closed without merging is ignored, so it never ships an issue or blocks one.
    """
    merged: list[datetime] = []
    for pr in linked_prs:
        if pr.state == "open":
            return None
        if pr.state == "merged" and pr.merged_at:
            merged.append(pr.merged_at)
    return max(merged, default=None)
