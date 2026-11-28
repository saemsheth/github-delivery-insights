"""A summary from fixed rules and no model.

It is the bar the LLM has to beat, and what is shown when no model is available.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.services.facts import Fact

COMPLETION_CHANGE_POINTS = 15
UNPLANNED_PERCENT = 40
P90_RISE = 1.5  # up more than 50%

QUIET = "Nothing crossed a reporting threshold in this period."

Facts = dict[str, Fact]


# The rule-based summary.
@dataclass(frozen=True)
class Baseline:
    summary: str


# Run every rule and join the sentences of those that apply.
def summarise(facts: Sequence[Fact]) -> Baseline:
    by_id = {fact.id: fact for fact in facts}
    return Baseline(" ".join(text for rule in _RULES if (text := rule(by_id))) or QUIET)


# Rule: plan completion moved by more than the threshold.
def _completion_change(facts: Facts) -> str | None:
    rate, due = facts["plan_completion.rate"], facts["plan_completion.due"]
    # No issues due in either period means a rate of 0 that says nothing.
    if rate.prev is None or not due.value or not due.prev:
        return None
    if abs(rate.value - rate.prev) <= COMPLETION_CHANGE_POINTS:
        return None
    direction = "rose" if rate.value > rate.prev else "fell"
    return f"Plan completion {direction} from {_n(rate.prev)}% to {_n(rate.value)}%."


# Rule: a large share of merged PRs was unplanned.
def _unplanned_high(facts: Facts) -> str | None:
    rate = facts["unplanned_share.rate"]
    if rate.value <= UNPLANNED_PERCENT:
        return None
    prefix = "unplanned_by_label."
    buckets = [f for key, f in facts.items() if key.startswith(prefix)]
    top = max(buckets, key=lambda f: f.value)  # the first listed wins a tie
    return (
        f"{_n(rate.value)}% of merged PRs were unplanned "
        f"({_n(facts['unplanned_share.unplanned_prs'].value)} of "
        f"{_n(facts['unplanned_share.merged_prs'].value)}); the largest label group was "
        f"'{top.id.removeprefix(prefix)}' ({_n(top.value)})."
    )


# Rule: the slowest shipments got much slower.
def _lead_time_up(facts: Facts) -> str | None:
    p90 = facts["lead_time.total.p90_hours"]
    if not p90.prev or p90.value <= p90.prev * P90_RISE:
        return None
    growth = {}
    for part in ("waiting_to_start", "in_review"):
        fact = facts[f"lead_time.{part}.p90_hours"]
        growth[part] = fact.value - (fact.prev or 0)
    where = (
        "waiting to start"
        if growth["waiting_to_start"] >= growth["in_review"]
        else "time in review"
    )
    return (
        f"The 90th percentile lead time rose from {_n(p90.prev)} to {_n(p90.value)} hours, "
        f"mostly in {where}."
    )


# Rule: some issue states disagree with their PRs.
def _drift(facts: Facts) -> str | None:
    count = facts["status_drift.count"]
    if not count.value:
        return None
    rules = [f for key, f in facts.items() if key.startswith("status_drift.") and key != count.id]
    top = max(rules, key=lambda f: f.value)
    return (
        f"{_n(count.value)} issues disagree with their pull requests; the most common rule is "
        f"'{top.id.removeprefix('status_drift.')}' ({_n(top.value)})."
    )


_RULES: list[Callable[[Facts], str | None]] = [
    _completion_change,
    _unplanned_high,
    _lead_time_up,
    _drift,
]


# Write a number without a needless ".0".
def _n(value: float) -> str:
    return f"{value:g}"
