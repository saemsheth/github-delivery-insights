"""Who did the work in a period. Definitions are in METRICS.md. Bots are left out.

`/delivery` returns these rankings. An AI summary also sends them to the chosen model.
"""

from collections import Counter
from collections.abc import Sequence

from pydantic import BaseModel

from app.services import metrics as engine
from app.services.records import Commit

# How many names each ranking lists.
TOP = 5


# One person's place in a ranking.
class Ranked(BaseModel):
    name: str
    count: int


# Top contributors, ranked three ways.
class Contributors(BaseModel):
    by_commits: list[Ranked]
    by_prs_merged: list[Ranked]
    by_lines_changed: list[Ranked]


# Top reviewers of other people's pull requests, ranked three ways.
class Reviewers(BaseModel):
    by_reviews: list[Ranked]
    by_review_comments: list[Ranked]
    by_approvals: list[Ranked]


# Top closers of issues.
class Closers(BaseModel):
    by_issues_closed: list[Ranked]


# All the rankings for one period.
class People(BaseModel):
    contributors: Contributors
    reviewers: Reviewers
    closers: Closers


# The highest counts first, then by name so that ties never change order. Zeros are left out.
def _top(counts: Counter[str]) -> list[Ranked]:
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0].lower()))
    return [Ranked(name=name, count=count) for name, count in ordered if count > 0][:TOP]


# Count each person's commits, merged PRs, reviews and closed issues in the period.
def rank(data: engine.Dataset, commits: Sequence[Commit], period: engine.Period) -> People:
    # GitHub also returns a commit made exactly at the end, which the period leaves out.
    committed = Counter(
        c.author
        for c in commits
        if c.author and not c.author_is_bot and period.contains(c.committed_at)
    )

    merged: Counter[str] = Counter()
    lines: Counter[str] = Counter()
    for pr in engine.merged_prs(data, period):
        if pr.author:
            merged[pr.author] += 1
            lines[pr.author] += pr.additions + pr.deletions

    reviews: Counter[str] = Counter()
    comments: Counter[str] = Counter()
    approvals: Counter[str] = Counter()
    # Every PR, including bots' PRs: reviewing one is still review work.
    for pr in data.prs.values():
        for review in pr.reviews:
            name = review.author
            if not name or review.by_bot or name == pr.author:
                continue
            if period.contains(review.submitted_at):
                reviews[name] += 1
                comments[name] += review.comments
                approvals[name] += review.state == "APPROVED"

    closed = Counter(
        item.closed_by for item in data.items if item.closed_by and period.contains(item.closed_at)
    )

    return People(
        contributors=Contributors(
            by_commits=_top(committed),
            by_prs_merged=_top(merged),
            by_lines_changed=_top(lines),
        ),
        reviewers=Reviewers(
            by_reviews=_top(reviews),
            by_review_comments=_top(comments),
            by_approvals=_top(approvals),
        ),
        closers=Closers(by_issues_closed=_top(closed)),
    )
