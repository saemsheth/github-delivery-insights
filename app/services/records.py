"""What is read from GitHub, held in memory for one request."""

from dataclasses import dataclass
from datetime import datetime


# A review: who, when, and what it was.
@dataclass(frozen=True)
class Review:
    author: str | None
    submitted_at: datetime | None
    state: str = "COMMENTED"  # APPROVED, CHANGES_REQUESTED, COMMENTED or DISMISSED
    comments: int = 0  # inline comments on the code
    by_bot: bool = False


# A commit on the default branch.
@dataclass(frozen=True)
class Commit:
    author: str | None  # the GitHub login, or the git name if GitHub knows no account
    committed_at: datetime
    author_is_bot: bool = False


# The parts of a PR that the metrics need.
@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str
    title: str
    body: str
    base_branch: str
    state: str  # open | closed | merged
    created_at: datetime
    merged_at: datetime | None = None
    closed_at: datetime | None = None
    author: str | None = None
    author_is_bot: bool = False
    labels: tuple[str, ...] = ()
    additions: int = 0
    deletions: int = 0
    is_draft: bool = False
    reviews: tuple[Review, ...] = ()
