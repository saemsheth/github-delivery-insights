"""Delivery Insights dashboard. An HTTP client of the API and nothing else."""

import os
import re
from datetime import date, datetime, timedelta
from typing import Any

import httpx
import pandas as pd
import streamlit as st

# Server configuration, never user input.
API_URL = os.environ.get("API_URL", "http://localhost:8000")
# A load with no saved report reads GitHub, which takes about a minute for a busy repository.
LOAD_TIMEOUT_SECONDS = 600
# A local model may need two answers, each retried.
EXPLAIN_TIMEOUT_SECONDS = 1000
# How far back the date picker goes before the first load says how much is read.
DEFAULT_WINDOW_DAYS = 30

Params = tuple[tuple[str, str], ...]
Json = Any
# The repository as pasted and the date parameters: what a report was loaded for.
Wanted = tuple[str, Params]

# The heading shown above each kind of failed explanation.
_FAILURES = {
    401: "No API key, or the provider rejected it",
    429: "The provider's rate limit was reached",
    502: "The model's answer failed the checks",
    503: "The model is unavailable",
}
_NEWER = "This summary uses newer data than the numbers shown. Select **Refresh data** to see them."
# The lists shown for each group of people.
_RANKINGS = {
    "contributors": {
        "by_commits": "Commits on main branch",
        "by_prs_merged": "PRs merged",
        "by_lines_changed": "Lines changed",
    },
    "reviewers": {
        "by_reviews": "Reviews",
        "by_review_comments": "Review comments",
        "by_approvals": "Approvals",
    },
    "closers": {"by_issues_closed": "Issues closed"},
}
_MARKDOWN = re.compile(r"([\\`*_{}\[\]()<>#+\-.!|~$:])")


# A failed API call, with the status and a message to show.
class ApiError(Exception):
    # Keep the status beside the message.
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


# Call the API and turn every kind of failure into ApiError.
def call(
    method: str,
    path: str,
    params: Params = (),
    headers: dict[str, str] | None = None,
    timeout: float = 30,
) -> Json:
    try:
        response = httpx.request(
            method,
            f"{API_URL}{path}",
            params=dict(params),
            headers=headers,
            timeout=timeout,
        )
    except httpx.TimeoutException:
        raise ApiError(0, "The request took too long. The API may still be working.") from None
    except httpx.HTTPError as error:
        raise ApiError(0, f"Cannot reach the API at {API_URL} ({type(error).__name__})") from None
    if response.status_code >= 400:
        try:
            detail = response.json()["detail"]
        except (ValueError, KeyError, TypeError):
            detail = f"The API answered {response.status_code}"
        raise ApiError(response.status_code, str(detail))
    return response.json()


def md(text: object) -> str:
    """Show text as written. PR titles and model output must not become links or images."""
    return _MARKDOWN.sub(r"\\\1", " ".join(str(text).split()))


def ai(text: object) -> str:
    """Highlight text a model wrote, so it is never mistaken for a computed result."""
    return f":violet-background[{md(text)}]"


# A clickable link, but only to github.com; anything else stays plain text.
def link(label: str, url: str) -> str:
    if not url.startswith("https://github.com/") or any(c in url for c in " ()"):
        return md(label)
    return f"[{md(label)}]({url})"


# The whole page, top to bottom; Streamlit reruns it on every click.
def main() -> None:
    st.set_page_config(page_title="Delivery Insights", layout="wide")
    st.title("Delivery Insights")
    st.caption("How much of what a team planned actually shipped, and why not?")

    pasted = st.text_input(
        "GitHub repository", placeholder="owner/repo or https://github.com/owner/repo"
    ).strip()
    if not pasted:
        st.info(
            "Paste a public repository. Planned work is its issues; shipped work is merged PRs."
        )
        return

    loaded = st.session_state.get("loaded")
    since = loaded["report"]["data_since"] if loaded and loaded["report"] else None
    params = period_picker(since)
    wanted = (pasted, params)
    # Streamlit reruns this script on every click, so GitHub is read only when the
    # repository or the dates change, or on request.
    unfinished = loaded is not None and not (loaded["report"] or loaded["error"])
    if loaded is None or loaded["wanted"] != wanted or unfinished:
        loaded = load(wanted)
    if loaded["error"]:
        st.error(md(loaded["error"]))
        if st.button("Try again"):
            del st.session_state["loaded"]
            st.rerun()
        return

    report = loaded["report"]
    model = model_picker(report["models"])
    left, right = st.columns([5, 1])
    fetched = datetime.fromisoformat(report["fetched_at"])
    left.caption(
        f"**{md(report['repo'])}** \u00b7 read from GitHub {fetched:%d %b %Y %H:%M} UTC "
        f"\u00b7 period {report['period']['from'][:10]} to {report['period']['to'][:10]}"
    )
    if right.button("Refresh data"):
        del st.session_state["loaded"]
        st.session_state["refresh"] = True  # skip the API's saved report
        st.rerun()

    cards(report)
    charts(report)
    answered = explanation_section(report, model, loaded["wanted"])
    people_section(report, answered)
    lists(report["repo"], report["metrics"])


# Read the repository through the API and keep the result for this session.
def load(wanted: Wanted) -> dict[str, Any]:
    repo, params = wanted
    result: dict[str, Any] = {"wanted": wanted, "report": None, "error": None}
    # Put in the session before the call and filled in after it. A click during the load stops
    # this run at its next use of Streamlit, session state included. Filling a dict is not one.
    st.session_state["loaded"] = result
    st.session_state.pop("explanation", None)
    fresh = (("refresh", "true"),) if st.session_state.pop("refresh", False) else ()
    with st.spinner("Loading. Reading a busy repository from GitHub takes about a minute."):
        try:
            result["report"] = call(
                "GET",
                "/v1/delivery",
                (("repo", repo), *params, *fresh),
                timeout=LOAD_TIMEOUT_SECONDS,
            )
        except ApiError as error:
            # Kept too, so that a failure is not retried by the next click anywhere.
            result["error"] = error.detail
    return result


# Sidebar: the last 7 days, or custom dates applied with a button.
def period_picker(data_since: str | None) -> Params:
    st.sidebar.header("Period")
    choice = st.sidebar.radio(
        "Period", ["Last 7 days", "Custom dates"], label_visibility="collapsed"
    )
    if choice == "Last 7 days":
        return ()  # the API's default, to the second
    today = date.today()
    # The first whole day that is read.
    earliest = (
        datetime.fromisoformat(data_since).date() + timedelta(days=1)
        if data_since
        else today - timedelta(days=DEFAULT_WINDOW_DAYS - 1)
    )
    latest = max(today, earliest)
    # A form, so that picking dates does not read GitHub until they are applied.
    with st.sidebar.form("dates"):
        picked = st.date_input(
            "From and to (both included)",
            value=(max(latest - timedelta(days=6), earliest), latest),
            min_value=earliest,
            max_value=latest,
        )
        if st.form_submit_button("Load these dates"):
            if isinstance(picked, tuple) and len(picked) == 2:
                first, last = picked
                st.session_state["applied_dates"] = (
                    ("from", first.isoformat()),
                    ("to", (last + timedelta(days=1)).isoformat()),
                )
            else:
                st.caption("Pick an end date too.")
    chosen: Params = st.session_state.get("applied_dates", ())
    return chosen


# Sidebar: choose a model and, for hosted ones, enter a key.
def model_picker(models: Json) -> dict[str, Any]:
    st.sidebar.header("Model")

    # The name shown for one model in the list.
    def describe(index: int) -> str:
        model = models[index]
        suffix = "" if model["available"] else " (not running at last load)"
        return f"{model['provider']}: {model['label']}{suffix}"

    index = st.sidebar.selectbox("Provider and model", range(len(models)), format_func=describe)
    model: dict[str, Any] = dict(models[index])
    if not model["available"]:
        st.sidebar.caption(md(model["unavailable_reason"]))
    model["api_key"] = None
    if model["needs_key"]:
        model["api_key"] = st.sidebar.text_input(
            "API key",
            type="password",
            # One box per provider, so a key typed for one is never sent to another.
            key=f"api_key_{model['provider']}",
            help="Sent with this request only. Never stored or logged by the API. A hosted "
            "provider receives the PR and issue text used as evidence, and the Top people names.",
        )
    return model


# The seven number cards, with the change since the previous period.
def cards(report: Json) -> None:
    now = report["metrics"]
    before = report["period_delta"]["metrics"]
    if before is None:
        st.caption("No comparison: the previous period starts before the data that is read.")

    # The change shown under a card, only if both periods measured something.
    def change(name: str, read: Any, unit: str, scale: float = 1) -> str | None:
        # No delta without a previous value to compare with.
        if before is None or not now[name]["sample_size"] or not before[name]["sample_size"]:
            return None
        difference = (read(now[name]) - read(before[name])) * scale
        return f"{difference:+.1f}{unit}" if unit else f"{difference:+.0f}"

    completion, unplanned = now["plan_completion"], now["unplanned_share"]
    lead, coverage = now["lead_time"], now["match_coverage"]
    stalled, drift = now["stalled_work"], now["status_drift"]
    first = st.columns(4)
    first[0].metric(
        "Plan completion",
        measured(completion["sample_size"], f"{completion['value']:.1%}"),
        change("plan_completion", lambda m: m["value"], " pts", 100),
    )
    first[0].caption(f"{completion['shipped']} of {completion['sample_size']} issues due")
    first[1].metric(
        "Unplanned share",
        measured(unplanned["sample_size"], f"{unplanned['value']:.1%}"),
        change("unplanned_share", lambda m: m["value"], " pts", 100),
        delta_color="inverse",
    )
    first[1].caption(f"{unplanned['unplanned_prs']} of {unplanned['sample_size']} merged PRs")
    for column, label, key in (
        (first[2], "Median lead time", "median_hours"),
        (first[3], "90th percentile lead time", "p90_hours"),
    ):
        column.metric(
            label,
            measured(lead["sample_size"], f"{lead['total'][key]:g} h"),
            change("lead_time", lambda m, k=key: m["total"][k], " h"),
            delta_color="inverse",
        )
        note = " (few samples)" if lead["low_sample"] else ""
        column.caption(f"{lead['sample_size']} issues shipped{note}")
    second = st.columns(4)
    second[0].metric(
        "Stalled PRs",
        stalled["prs_without_review"],
        change_count(before, now, "stalled_work", "prs_without_review"),
        delta_color="inverse",
    )
    second[0].caption("open over 5 days, no review")
    second[1].metric(
        "Status drift",
        drift["count"],
        change_count(before, now, "status_drift", "count"),
        delta_color="inverse",
    )
    second[1].caption(f"of {drift['sample_size']} issues checked")
    second[2].metric(
        "Match coverage",
        measured(coverage["sample_size"], f"{coverage['value']:.1%}"),
        change("match_coverage", lambda m: m["value"], " pts", 100),
    )
    second[2].caption(f"{coverage['matched_prs']} of {coverage['sample_size']} PRs link an issue")


def measured(sample_size: int, text: str) -> str:
    """A dash when there was nothing to measure: 0 would read as a result."""
    return text if sample_size else "\u2014"


# The same for plain counts.
def change_count(before: Json, now: Json, name: str, field: str) -> str | None:
    if before is None:
        return None
    return f"{now[name][field] - before[name][field]:+d}"


# The weekly merges chart and the lead time chart.
def charts(report: Json) -> None:
    left, right = st.columns(2)
    with left:
        st.subheader("Merged PRs by week")
        names = {"week_start": "Week", "merged_planned": "Planned", "merged_unplanned": "Unplanned"}
        weeks = pd.DataFrame(report["trend"]).rename(columns=names)
        weeks.loc[weeks.index[-1], "Week"] += " (this week so far)"
        st.bar_chart(weeks, x="Week", y=["Planned", "Unplanned"])
    with right:
        st.subheader("Where lead time goes")
        lead = report["metrics"]["lead_time"]
        if not lead["sample_size"]:
            st.caption("No issue shipped in this period.")
            return
        frame = pd.DataFrame(
            {
                "Statistic": ["Median", "90th percentile"],
                "Waiting to start (h)": [
                    lead["to_first_pr"]["median_hours"],
                    lead["to_first_pr"]["p90_hours"],
                ],
                "In review (h)": [
                    lead["first_pr_to_merge"]["median_hours"],
                    lead["first_pr_to_merge"]["p90_hours"],
                ],
            }
        )
        # Side by side: medians and percentiles of two parts do not add up to the whole's.
        st.bar_chart(frame, x="Statistic", y=["Waiting to start (h)", "In review (h)"], stack=False)


# Label chart, themes, and the AI explanation or its fallback.
def explanation_section(report: Json, model: dict[str, Any], loaded_for: Wanted) -> Json:
    st.header("AI explanation")
    # Tied to this load: new data never sits beside an older explanation.
    wanted = (report["fetched_at"], model["id"])
    if st.button("Generate explanation", type="primary"):
        asked: dict[str, Any] = {"wanted": wanted}
        st.session_state["explanation"] = asked  # filled in afterwards, as in load()
        with st.spinner("Asking the model. A local model can take up to a minute."):
            asked.update(explain(loaded_for, model))
    kept = st.session_state.get("explanation")
    answered = kept and kept["wanted"] == wanted and len(kept) > 1
    result = kept if answered else None

    if result and result.get("report"):
        warn_if_newer(report, result["report"])
        st.caption(
            f"{ai('Highlighted')} text is written by the AI model. The rest is computed by "
            "code or read from GitHub."
        )

    labels, found = st.columns(2)
    with labels:
        st.subheader("What the labels say")
        buckets = report["metrics"]["unplanned_by_label"]["buckets"]
        frame = pd.DataFrame(
            {"Label group": list(buckets), "Unplanned PRs": list(buckets.values())}
        )
        st.bar_chart(frame, x="Label group", y="Unplanned PRs", horizontal=True)
    with found:
        st.subheader("Why the unplanned work happened")
        if result and result.get("report"):
            themes_panel(result["report"]["themes"])
        else:
            st.caption("What the PRs themselves say appears here after Generate explanation.")

    if result and result.get("error"):
        fallback(report, model, loaded_for, result["error"])
    elif result:
        narrative_panel(result["report"])
    elif not model["available"]:
        fallback(report, model, loaded_for, ApiError(503, model["unavailable_reason"]))
    # The explanation now on screen, if there is one.
    return result.get("report") if result else None


# Ask the API to explain what was loaded. It uses the report it holds, or reads GitHub again.
def summary(loaded_for: Wanted, params: Params, headers: dict[str, str] | None = None) -> Json:
    repo, dates = loaded_for
    return call(
        "POST",
        "/v1/summary",
        (("repo", repo), *dates, *params),
        headers=headers,
        timeout=EXPLAIN_TIMEOUT_SECONDS,
    )


# The API may have had to read GitHub again, so the summary can be ahead of the cards.
def warn_if_newer(report: Json, answered: Json) -> None:
    if answered["fetched_at"] != report["fetched_at"]:
        st.warning(_NEWER)


# Ask for a model explanation and return either it or the error.
def explain(loaded_for: Wanted, model: dict[str, Any]) -> dict[str, Any]:
    headers = {"X-LLM-API-Key": model["api_key"]} if model["api_key"] else None
    try:
        return {"report": summary(loaded_for, (("model", model["id"]),), headers)}
    except ApiError as error:
        return {"error": error}


# Say why there is no explanation and show the rule-based summary.
def fallback(report: Json, model: dict[str, Any], loaded_for: Wanted, error: ApiError) -> None:
    title = _FAILURES.get(error.status, "No explanation")
    if error.status == 503 and model["provider"] == "local" and "not reachable" in error.detail:
        title = "Local model server not running"
    st.warning(f"**{title}.** {md(error.detail)}")
    try:
        rules = summary(loaded_for, (("mode", "rules"),))
    except ApiError as failure:
        st.error(md(failure.detail))
        return
    warn_if_newer(report, rules)
    st.subheader("Rule-based summary")
    st.caption("Written by fixed rules, not by a model.")
    st.write(md(rules["baseline"]["summary"]))


# Show the model's explanation, its evidence and the rule-based text.
def narrative_panel(report: Json) -> None:
    narrative = report["narrative"]
    st.markdown(ai(narrative["summary"]))
    if narrative["hypothesis"]:
        st.markdown(f"**Hypothesis:** {ai(narrative['hypothesis'])}")
    st.progress(
        narrative["confidence_adjusted"],
        text=f"Confidence {narrative['confidence_adjusted']:.0%} "
        f"(the model said {ai(f'{narrative["confidence"]:.0%}')})",
    )
    for reason in narrative["confidence_reasons"]:
        st.caption(f"Lowered: {md(reason)}")
    st.warning(
        "AI-written and unverified. The checks cover figures and citations, not what a "
        "sentence claims about them. Compare it with the numbers and the rule-based summary."
    )
    if narrative["evidence"]:
        st.markdown("**Evidence**")
        facts = {fact["id"]: fact for fact in report["facts"]}
        for item in narrative["evidence"]:
            stance = "supports" if item["supports"] else "argues against"
            fact = facts[item["fact_id"]]
            st.markdown(
                f"- {cited(item['fact_id'], report['themes'])} = "
                f"{md(f'{fact["value"]:g} {fact["unit"]}')} ({ai(stance)}): "
                f"{ai(item['observation'])}"
            )
    for heading, items in (
        ("Anomalies", narrative["anomalies"]),
        ("Other explanations", narrative["alternative_explanations"]),
    ):
        if items:
            st.markdown(f"**{heading}**")
            for text in items:
                st.markdown(f"- {ai(text)}")
    st.caption(f"Model: {md(report['model'])}")
    with st.expander("Compare with rule-based summary", expanded=True):
        st.write(md(report["baseline"]["summary"]))


def cited(fact_id: str, themes: Json) -> str:
    """Name what a fact is about, as Markdown: the theme (named by the model), or the metric."""
    if fact_id.startswith("theme."):
        _, slug, field = fact_id.split(".", 2)
        name = next((t["name"] for t in themes["themes"] if t["slug"] == slug), slug)
        return f"Theme {ai(name)}, {md(field.replace('_', ' '))}"
    return md(f"Metric {fact_id}")


# The themes table and the PRs under each theme.
def themes_panel(found: Json) -> None:
    if found["reason"] == "too_few_prs":
        st.caption(f"Only {found['unplanned_total']} unplanned PRs: too few to group.")
    elif found["reason"]:
        st.caption("The model's grouping failed the checks, so no themes are shown.")
    if found["sampled"]:
        shown = sum(t["pr_count"] for t in found["themes"]) + len(found["unthemed_prs"])
        st.caption(f"Sampled {shown} of {found['unplanned_total']} PRs, the largest ones.")
    if found["themes"]:
        frame = pd.DataFrame(
            [
                {
                    "Theme": t["name"],
                    "Description": t["description"],
                    "PRs": t["pr_count"],
                    "Share": f"{t['share']:.0%}",
                    "Lines changed": t["lines_changed"],
                }
                for t in found["themes"]
            ]
        )
        # The same violet as `ai()`, on the two columns the model wrote.
        written = frame.style.set_properties(
            subset=["Theme", "Description"], **{"background-color": "rgba(128, 61, 245, 0.15)"}
        )
        st.dataframe(written, hide_index=True, width="stretch")
    for theme in found["themes"]:
        with st.expander(f"{ai(theme['name'])}: {theme['pr_count']} PRs"):
            pr_lines(theme["prs"])
    if found["unthemed_prs"]:
        with st.expander(f"Unthemed: {len(found['unthemed_prs'])} PRs"):
            pr_lines(found["unthemed_prs"])


# The rankings from the loaded report, with the model's reading once an explanation exists.
def people_section(report: Json, answered: Json) -> None:
    st.header("Top people")
    st.caption(
        "Counts of activity in the period, bots left out. They are not a performance rating."
    )
    # A reading of newer data would sit beside counts it does not describe.
    current = answered and answered["fetched_at"] == report["fetched_at"]
    found = answered["people"] if current else None
    if found and found["reason"] in ("invalid_reply", "unavailable"):
        st.caption("The model gave no usable reading of these rankings, so only counts are shown.")
    for column, (group, measures) in zip(st.columns(3), _RANKINGS.items(), strict=True):
        with column:
            st.subheader(group.capitalize())
            if found and found["reasoning"] and found["reasoning"][group]:
                st.markdown(ai(found["reasoning"][group]))
            for measure, title in measures.items():
                st.markdown(f"**{title}**")
                rows = report["people"][group][measure]
                if not rows:
                    st.caption("Nothing here.")
                for row in rows:
                    st.markdown(f"- {md(row['name'])}: {row['count']:,}")


# A bullet list of PRs.
def pr_lines(prs: Json) -> None:
    for pr in prs:
        st.markdown(f"- {link(f'#{pr["number"]}', pr['url'])} {md(pr['title'])}")


# Tabs listing stalled PRs, status drift and unplanned PRs.
def lists(repo: str, metrics: Json) -> None:
    st.header("Work to look at")
    stalled, drift = metrics["stalled_work"], metrics["status_drift"]
    unplanned = metrics["unplanned_share"]
    tabs = st.tabs(
        [
            f"Stalled PRs ({stalled['prs_without_review']})",
            f"Status drift ({drift['count']})",
            f"Unplanned PRs ({unplanned['unplanned_prs']})",
        ]
    )
    with tabs[0]:
        for pr in stalled["prs"]:
            draft = ", draft" if pr["is_draft"] else ""
            st.markdown(
                f"- {link(f'#{pr["number"]}', pr['url'])} {md(pr['title'])} "
                f"({pr['age_days']:g} days{draft})"
            )
        truncated(len(stalled["prs"]), stalled["prs_without_review"])
    with tabs[1]:
        for item in drift["items"]:
            number = item["issue_number"]
            url = f"https://github.com/{repo}/issues/{number}"
            st.markdown(f"- {link(f'#{number}', url)} `{item['rule']}` {md(item['title'])}")
        truncated(len(drift["items"]), drift["count"])
    with tabs[2]:
        pr_lines(unplanned["prs"])
        truncated(len(unplanned["prs"]), unplanned["unplanned_prs"])


# Say when a list is empty or cut short.
def truncated(shown: int, total: int) -> None:
    if not total:
        st.caption("Nothing here.")
    elif shown < total:
        st.caption(f"Showing {shown} of {total}.")


if __name__ == "__main__":
    main()
