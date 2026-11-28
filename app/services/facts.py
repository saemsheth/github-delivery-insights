"""Metrics as a flat list of named facts: the only numbers a summary may state."""

from dataclasses import dataclass
from typing import Literal

from app.services.metrics import Metrics, PeriodDelta

Unit = Literal["percent", "count", "hours", "days"]


# One named number, with its value in the previous period.
@dataclass(frozen=True)
class Fact:
    id: str
    value: float
    unit: Unit
    # The same fact for the previous period; None if there is nothing to compare with.
    prev: float | None = None


def build_facts(current: Metrics, delta: PeriodDelta) -> list[Fact]:
    """Ratios become percentages: that is how a reader, and a model, says them."""
    now = _values(current)
    before = _values(delta.metrics) if delta.metrics else {}
    facts = []
    for key, (value, unit) in now.items():
        previous = before.get(key)
        facts.append(Fact(key, value, unit, previous[0] if previous else None))
    return facts


# Flatten the metrics into named values with units.
def _values(m: Metrics) -> dict[str, tuple[float, Unit]]:
    values: dict[str, tuple[float, Unit]] = {
        "plan_completion.rate": (_percent(m.plan_completion.value), "percent"),
        "plan_completion.shipped": (m.plan_completion.shipped, "count"),
        "plan_completion.due": (m.plan_completion.sample_size, "count"),
        "unplanned_share.rate": (_percent(m.unplanned_share.value), "percent"),
        "unplanned_share.rate_by_lines": (_percent(m.unplanned_share.by_lines), "percent"),
        "unplanned_share.unplanned_prs": (m.unplanned_share.unplanned_prs, "count"),
        "unplanned_share.merged_prs": (m.unplanned_share.sample_size, "count"),
        "lead_time.issues_shipped": (m.lead_time.sample_size, "count"),
        "stalled_work.prs_without_review": (m.stalled_work.prs_without_review, "count"),
        "status_drift.count": (m.status_drift.count, "count"),
        "match_coverage.rate": (_percent(m.match_coverage.value), "percent"),
    }
    for name, part in (
        ("total", m.lead_time.total),
        ("waiting_to_start", m.lead_time.to_first_pr),
        ("in_review", m.lead_time.first_pr_to_merge),
    ):
        values[f"lead_time.{name}.median_hours"] = (part.median_hours, "hours")
        values[f"lead_time.{name}.p90_hours"] = (part.p90_hours, "hours")
    for bucket, count in m.unplanned_by_label.buckets.items():
        values[f"unplanned_by_label.{bucket}"] = (count, "count")
    for rule, count in m.status_drift.by_rule.items():
        values[f"status_drift.{rule}"] = (count, "count")
    for rule, count in m.match_coverage.links_by_rule.items():
        values[f"match_coverage.{rule}_links"] = (count, "count")
    return values


# Turn a 0-1 ratio into a percentage.
def _percent(ratio: float) -> float:
    return round(ratio * 100, 1)
