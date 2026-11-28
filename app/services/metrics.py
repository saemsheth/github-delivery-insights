"""Delivery metrics over a half-open UTC period. Definitions are in METRICS.md."""

import statistics
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.config import LABEL_BUCKETS
from app.services import matching
from app.services.plans import PlanItem
from app.services.records import PullRequest

STALLED_AFTER = timedelta(days=5)
OPEN_AFTER_MERGE_GRACE = timedelta(hours=24)
ASSIGNED_WITHOUT_PR_AFTER = timedelta(days=5)

OPEN_AFTER_MERGE = "open_after_merge"
CLOSED_WITHOUT_PR = "closed_without_pr"
ASSIGNED_NO_PR = "assigned_no_pr"
DRIFT_RULES = (OPEN_AFTER_MERGE, CLOSED_WITHOUT_PR, ASSIGNED_NO_PR)
OTHER_BUCKET = "other"
# Lists in a response are cut to this length; the counts beside them stay complete.
MAX_ITEMS = 50
LOW_SAMPLE = 5


# A time range that includes its start and excludes its end.
class Period(BaseModel):
    # Sent as "from" and "to", and read back that way from a saved report.
    model_config = ConfigDict(serialize_by_alias=True)
    start: datetime = Field(
        validation_alias=AliasChoices("start", "from"), serialization_alias="from"
    )
    end: datetime = Field(validation_alias=AliasChoices("end", "to"), serialization_alias="to")

    # Whether a moment falls inside the period.
    def contains(self, moment: datetime | None) -> bool:
        return moment is not None and self.start <= moment < self.end

    # The period of the same length just before this one.
    def previous(self) -> "Period":
        return Period(start=self.start - (self.end - self.start), end=self.start)


# Share of the issues due that shipped.
class PlanCompletion(BaseModel):
    value: float
    shipped: int
    sample_size: int


# One merged PR with no linked issue.
class UnplannedPr(BaseModel):
    number: int
    url: str
    title: str
    lines_changed: int


# How much merged work no issue planned, by PRs and by lines.
class UnplannedShare(BaseModel):
    value: float
    by_lines: float
    unplanned_prs: int
    sample_size: int
    # The largest first.
    prs: list[UnplannedPr]


# A typical value and a slow one, in hours.
class Percentiles(BaseModel):
    median_hours: float
    p90_hours: float


# Time from opening an issue to shipping it, split into two parts.
class LeadTime(BaseModel):
    to_first_pr: Percentiles
    first_pr_to_merge: Percentiles
    total: Percentiles
    sample_size: int
    low_sample: bool


# A stalled PR as listed in the report.
class PrRef(BaseModel):
    number: int
    url: str
    title: str
    age_days: float
    is_draft: bool


# Open PRs that have waited too long for a review.
class StalledWork(BaseModel):
    prs_without_review: int
    prs: list[PrRef]
    sample_size: int


# An issue whose state disagrees with its PRs.
class DriftItem(BaseModel):
    issue_number: int
    title: str
    rule: str


# All such disagreements, counted by rule.
class StatusDrift(BaseModel):
    count: int
    by_rule: dict[str, int]
    items: list[DriftItem]
    sample_size: int


# Unplanned PRs grouped by what their labels say.
class UnplannedByLabel(BaseModel):
    buckets: dict[str, int]
    sample_size: int


# Share of merged PRs that link to an issue.
class MatchCoverage(BaseModel):
    value: float
    matched_prs: int
    unmatched_prs: int
    links_by_rule: dict[str, int]
    sample_size: int


# All the numbers for one period.
class Metrics(BaseModel):
    plan_completion: PlanCompletion
    unplanned_share: UnplannedShare
    unplanned_by_label: UnplannedByLabel
    lead_time: LeadTime
    stalled_work: StalledWork
    status_drift: StatusDrift
    match_coverage: MatchCoverage


# The previous period's numbers, for comparison.
class PeriodDelta(BaseModel):
    # None when the previous period reaches back before the data read.
    metrics: Metrics | None
    delta_unavailable_reason: str | None = None


# Planned and unplanned merges in one week.
class TrendWeek(BaseModel):
    week_start: date
    merged_planned: int
    merged_unplanned: int


# The issues, PRs and links read from GitHub for one request.
@dataclass
class Dataset:
    default_branch: str | None
    items: Sequence[PlanItem]
    prs: dict[int, PullRequest]  # by PR number
    links: dict[int, list[tuple[PullRequest, str]]]  # issue number -> (PR, rule)

    # The PRs linked to an issue.
    def linked_prs(self, item: PlanItem) -> list[PullRequest]:
        return [pr for pr, _ in self.links.get(item.number, [])]


def is_reviewed(pr: PullRequest, before: datetime | None = None) -> bool:
    """Whether someone other than the author reviewed the PR."""
    return any(
        review.author != pr.author
        and (before is None or (review.submitted_at and review.submitted_at < before))
        for review in pr.reviews
    )


# The numbers for a period and, if the data reaches, for the one before.
def compute(
    data: Dataset, period: Period, now: datetime, data_since: datetime
) -> tuple[Metrics, PeriodDelta]:
    previous = period.previous()
    if previous.start < data_since:
        # Half a period of data would look like a real change.
        delta = PeriodDelta(metrics=None, delta_unavailable_reason="before_data_since")
    else:
        earlier = _metrics(data, previous, now)
        delta = PeriodDelta(metrics=earlier)
    return _metrics(data, period, now), delta


def trend(data: Dataset, weeks: int, now: datetime) -> list[TrendWeek]:
    """One row per ISO week (Monday to Monday, UTC): the last `weeks`, ending with this one."""
    this_monday = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    rules = _rules_by_pr(data)
    rows = []
    for ago in range(weeks - 1, -1, -1):
        start = this_monday - timedelta(weeks=ago)
        week = Period(start=start, end=start + timedelta(weeks=1))
        coverage = _match_coverage(merged_prs(data, week), rules)
        rows.append(
            TrendWeek(
                week_start=start.date(),
                merged_planned=coverage.matched_prs,
                merged_unplanned=coverage.unmatched_prs,
            )
        )
    return rows


def unplanned_merged(data: Dataset, period: Period) -> list[PullRequest]:
    """The PRs `unplanned_share` counts as unplanned: merged by people, with no linked issue."""
    rules = _rules_by_pr(data)
    return [pr for pr in merged_prs(data, period) if pr.number not in rules]


def _humans(data: Dataset) -> list[PullRequest]:
    # Bots are left out of PR counts. An issue a bot's PR delivered still counts as delivered.
    return [pr for pr in data.prs.values() if not pr.author_is_bot]


def merged_prs(data: Dataset, period: Period) -> list[PullRequest]:
    """PRs merged into the default branch during the period."""
    return [
        pr
        for pr in _humans(data)
        if period.contains(pr.merged_at)
        and (data.default_branch is None or pr.base_branch == data.default_branch)
    ]


# For each linked PR, the rules that linked it.
def _rules_by_pr(data: Dataset) -> dict[int, list[str]]:
    rules: dict[int, list[str]] = defaultdict(list)
    for linked in data.links.values():
        for pr, rule in linked:
            rules[pr.number].append(rule)
    return rules


# Compute all seven metrics for one period.
def _metrics(data: Dataset, period: Period, now: datetime) -> Metrics:
    prs = _humans(data)
    merged = merged_prs(data, period)
    rules = _rules_by_pr(data)
    return Metrics(
        plan_completion=_plan_completion(data, period),
        unplanned_share=_unplanned_share(merged, rules),
        unplanned_by_label=_unplanned_by_label(merged, rules),
        lead_time=_lead_time(data, period),
        stalled_work=_stalled_work(prs, min(period.end, now)),
        status_drift=_status_drift(data, period, min(period.end, now)),
        match_coverage=_match_coverage(merged, rules),
    )


# Of the issues due in the period, count those that have shipped.
def _plan_completion(data: Dataset, period: Period) -> PlanCompletion:
    due = [item for item in data.items if period.contains(item.due_at) and not item.cancelled]
    shipped = sum(matching.shipped_at(data.linked_prs(item)) is not None for item in due)
    return PlanCompletion(value=_ratio(shipped, len(due)), shipped=shipped, sample_size=len(due))


# Count merged PRs with no link, and their share of the changed lines.
def _unplanned_share(merged: list[PullRequest], rules: dict[int, list[str]]) -> UnplannedShare:
    unplanned = [pr for pr in merged if pr.number not in rules]
    total_lines = sum(pr.additions + pr.deletions for pr in merged)
    unplanned_lines = sum(pr.additions + pr.deletions for pr in unplanned)
    return UnplannedShare(
        value=_ratio(len(unplanned), len(merged)),
        by_lines=_ratio(unplanned_lines, total_lines),
        unplanned_prs=len(unplanned),
        sample_size=len(merged),
        prs=[
            UnplannedPr(
                number=pr.number,
                url=pr.url,
                title=pr.title,
                lines_changed=pr.additions + pr.deletions,
            )
            for pr in sorted(unplanned, key=lambda p: (-(p.additions + p.deletions), p.number))
        ][:MAX_ITEMS],
    )


# The first label group a PR's labels match, else "other".
def label_bucket(labels: Sequence[str]) -> str:
    names = {label.lower() for label in labels}
    return next((bucket for bucket, known in LABEL_BUCKETS if names & known), OTHER_BUCKET)


# Count the unplanned PRs in each label group.
def _unplanned_by_label(merged: list[PullRequest], rules: dict[int, list[str]]) -> UnplannedByLabel:
    found = Counter(label_bucket(pr.labels) for pr in merged if pr.number not in rules)
    names = [*(bucket for bucket, _ in LABEL_BUCKETS), OTHER_BUCKET]
    return UnplannedByLabel(
        buckets={name: found[name] for name in names}, sample_size=found.total()
    )


# Measure each issue that shipped in the period.
def _lead_time(data: Dataset, period: Period) -> LeadTime:
    to_first_pr: list[float] = []
    to_merge: list[float] = []
    total: list[float] = []
    for task in data.items:
        linked = data.linked_prs(task)
        shipped = matching.shipped_at(linked)
        if shipped is None or not period.contains(shipped):
            continue
        opened = min(pr.created_at for pr in linked)
        # A PR opened before its task was written down counts as zero, not negative.
        to_first_pr.append(max(_hours(opened - task.created_at), 0.0))
        to_merge.append(_hours(shipped - opened))
        total.append(max(_hours(shipped - task.created_at), 0.0))
    return LeadTime(
        to_first_pr=_percentiles(to_first_pr),
        first_pr_to_merge=_percentiles(to_merge),
        total=_percentiles(total),
        sample_size=len(total),
        low_sample=len(total) < LOW_SAMPLE,
    )


# Open PRs older than the limit that nobody else has reviewed.
def _stalled_work(prs: list[PullRequest], as_of: datetime) -> StalledWork:
    open_prs = [pr for pr in prs if _was_open(pr, as_of)]
    stalled_prs = sorted(
        (
            pr
            for pr in open_prs
            if as_of - pr.created_at > STALLED_AFTER and not is_reviewed(pr, before=as_of)
        ),
        key=lambda pr: (pr.created_at, pr.number),
    )
    return StalledWork(
        prs_without_review=len(stalled_prs),
        prs=[
            PrRef(
                number=pr.number,
                url=pr.url,
                title=pr.title,
                age_days=round((as_of - pr.created_at) / timedelta(days=1), 1),
                is_draft=pr.is_draft,
            )
            for pr in stalled_prs[:MAX_ITEMS]
        ],
        sample_size=len(open_prs),
    )


# Whether a PR was open at a given moment.
def _was_open(pr: PullRequest, moment: datetime) -> bool:
    ended = [end for end in (pr.merged_at, pr.closed_at) if end is not None]
    return pr.created_at < moment and all(end >= moment for end in ended)


# Check each relevant issue against the drift rules.
def _status_drift(data: Dataset, period: Period, as_of: datetime) -> StatusDrift:
    checked = [
        t
        for t in data.items
        if t.created_at < as_of and (_issue_open(t, as_of) or period.contains(t.closed_at))
    ]
    found = [(task, rule) for task in checked if (rule := _drift_rule(data, task, as_of))]
    # Newest issues first, so the cut list shows what is most likely still actionable.
    found.sort(key=lambda pair: (pair[0].created_at, pair[0].number), reverse=True)
    by_rule = Counter(rule for _, rule in found)
    return StatusDrift(
        count=len(found),
        by_rule={rule: by_rule[rule] for rule in DRIFT_RULES},
        items=[
            DriftItem(issue_number=task.number, title=task.title, rule=rule)
            for task, rule in found[:MAX_ITEMS]
        ],
        sample_size=len(checked),
    )


# Whether an issue was open at a given moment.
def _issue_open(task: PlanItem, moment: datetime) -> bool:
    return task.closed_at is None or task.closed_at >= moment


def _drift_rule(data: Dataset, task: PlanItem, as_of: datetime) -> str | None:
    """The one way an issue's state disagrees with its linked PRs, or None."""
    linked = data.linked_prs(task)
    if not _issue_open(task, as_of):
        # `checked` only holds closed issues that closed within the period.
        merged = any(pr.merged_at for pr in linked)
        return CLOSED_WITHOUT_PR if task.closed_as_completed and not merged else None
    if any(pr.merged_at and as_of - pr.merged_at > OPEN_AFTER_MERGE_GRACE for pr in linked):
        return OPEN_AFTER_MERGE
    if (
        task.assigned_at
        and as_of - task.assigned_at > ASSIGNED_WITHOUT_PR_AFTER
        and not any(pr.created_at < as_of for pr in linked)
    ):
        return ASSIGNED_NO_PR
    return None


# Count linked and unlinked merged PRs.
def _match_coverage(merged: list[PullRequest], rules: dict[int, list[str]]) -> MatchCoverage:
    matched = sum(pr.number in rules for pr in merged)
    by_rule = Counter(rule for pr in merged for rule in rules.get(pr.number, []))
    return MatchCoverage(
        value=_ratio(matched, len(merged)),
        matched_prs=matched,
        unmatched_prs=len(merged) - matched,
        links_by_rule={rule: by_rule[rule] for rule in (matching.EXPLICIT, matching.REFERENCE)},
        sample_size=len(merged),
    )


# Divide safely: nothing out of nothing is 0.
def _ratio(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


# A time span in hours.
def _hours(span: timedelta) -> float:
    return span / timedelta(hours=1)


def _percentiles(values: list[float]) -> Percentiles:
    """Median and 90th percentile, interpolating between the two nearest values."""
    if not values:
        return Percentiles(median_hours=0.0, p90_hours=0.0)
    if len(values) == 1:
        p90 = values[0]
    else:
        p90 = statistics.quantiles(values, n=10, method="inclusive")[-1]
    return Percentiles(median_hours=round(statistics.median(values), 2), p90_hours=round(p90, 2))
