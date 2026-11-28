"""Planned work: the repository's GitHub issues."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from app.clients import github

_CANCELLED = frozenset({"NOT_PLANNED", "DUPLICATE"})


# One planned piece of work: an issue.
@dataclass(frozen=True)
class PlanItem:
    number: int
    title: str
    created_at: datetime
    due_at: datetime | None
    # PRs that GitHub says close this issue.
    closing_prs: tuple[int, ...] = ()
    assigned_at: datetime | None = None
    closed_at: datetime | None = None
    closed_as_completed: bool = False
    # Closed as "not planned" or as a duplicate.
    cancelled: bool = False
    # Who closed it last; None if it is open, or a bot or an unknown account closed it.
    closed_by: str | None = None


# Convert a GitHub issue into planned work.
def plan_item(issue: github.Issue, closing_prs: Sequence[int]) -> PlanItem:
    closed = issue.state == "CLOSED"
    due = issue.milestone.due_on if issue.milestone else None
    assignments = issue.assignments.nodes
    closures = issue.closures.nodes
    closer = closures[-1].actor if closed and closures else None
    return PlanItem(
        number=issue.number,
        title=issue.title,
        created_at=issue.created_at,
        due_at=due or issue.created_at,
        closing_prs=tuple(sorted(closing_prs)),
        # The latest assignment event counts only while somebody is still assigned.
        assigned_at=assignments[-1].created_at if issue.assignees.nodes and assignments else None,
        closed_at=issue.closed_at,
        closed_as_completed=closed and issue.state_reason == "COMPLETED",
        cancelled=closed and issue.state_reason in _CANCELLED,
        closed_by=closer.login if closer and not closer.is_bot else None,
    )
