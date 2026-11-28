"""Endpoint 1: fetch a repository from GitHub, live, and measure what shipped."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from starlette.datastructures import State

from app.services import fetch, people, repo_ref, themes
from app.services import metrics as engine
from app.services.llm import LLMGateway
from app.services.report_store import Key
from app.services.snapshot import DeliveryReport

router = APIRouter(prefix="/v1")

DEFAULT_RANGE = timedelta(days=7)
TREND_WEEKS = 4

# The query both endpoints take.
RepoQuery = Annotated[str, Query(description="owner/repo or a github.com link")]
FromQuery = Annotated[datetime | None, Query(alias="from")]
ToQuery = Annotated[datetime | None, Query(alias="to")]


# A checked request: what to read, the dates it means now, and what a stored report is found by.
@dataclass(frozen=True)
class Asked:
    ref: repo_ref.RepoRef
    period: engine.Period
    key: Key


# Turn the optional from/to into a checked period; the default is the last 7 days.
def _period(start: datetime | None, end: datetime | None, now: datetime) -> engine.Period:
    # Bounds also keep the date arithmetic below from overflowing.
    for value in (start, end):
        if value is not None and not 2000 <= value.year <= 2100:
            raise HTTPException(422, "`from` and `to` must be between the years 2000 and 2100")
    end = _as_utc(end) if end else now
    start = _as_utc(start) if start else end - DEFAULT_RANGE
    if start >= end:
        raise HTTPException(422, "`from` must be earlier than `to`")
    return engine.Period(start=start, end=end)


def _as_utc(value: datetime) -> datetime:
    # A date or a time without a zone is read as UTC.
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


# Check the repository and dates, without reading anything. The link is parsed, never fetched.
def check_request(repo: str, start: datetime | None, end: datetime | None, now: datetime) -> Asked:
    try:
        ref = repo_ref.parse_repo_ref(repo)
    except repo_ref.InvalidRepoRef as error:
        raise HTTPException(400, str(error)) from error
    period = _period(start, end, now)
    key = (
        f"{ref.owner}/{ref.repo}",
        _as_utc(start) if start else None,
        _as_utc(end) if end else None,
    )
    return Asked(ref, period, key)


# Read GitHub, compute the numbers and keep the report for a while.
async def build_report(state: State, asked: Asked, now: datetime) -> DeliveryReport:
    data_since = now - timedelta(days=state.settings.sync_window_days)
    # Checked here, not above: a report already held was complete when it was read.
    if asked.period.start < data_since:
        raise HTTPException(
            422,
            f"The period starts before data_since ({data_since.isoformat()}): "
            "only that much is read from GitHub",
        )

    async with state.github() as client:
        data = await fetch.fetch_dataset(client, asked.ref, data_since)
        commits = await fetch.fetch_commits(client, asked.ref, asked.period.start, asked.period.end)

    current, delta = engine.compute(data, asked.period, now, data_since)
    unplanned = engine.unplanned_merged(data, asked.period)
    gateway: LLMGateway = state.llm
    weeks = min(TREND_WEEKS, state.settings.sync_window_days // 7)
    report = DeliveryReport(
        repo=asked.key[0],
        period=asked.period,
        data_since=data_since,
        fetched_at=now,
        metrics=current,
        period_delta=delta,
        unplanned=themes.choose_inputs(unplanned),
        unplanned_total=len(unplanned),
        trend=engine.trend(data, weeks, now),
        people=people.rank(data, commits, asked.period),
        models=await gateway.list_models(),
    )
    await state.reports.save(asked.key, report)
    return report


# A recent report for the same question is returned as it is; `refresh=true` reads GitHub again.
@router.get("/delivery")
async def get_delivery(
    request: Request,
    repo: RepoQuery,
    start: FromQuery = None,
    end: ToQuery = None,
    refresh: Annotated[bool, Query(description="Read GitHub even if a report is saved")] = False,
) -> DeliveryReport:
    now = datetime.now(UTC)
    asked = check_request(repo, start, end, now)
    saved = None if refresh else await request.app.state.reports.get(asked.key)
    if saved is None:
        return await build_report(request.app.state, asked, now)
    # Which models are usable can have changed since the report was saved.
    gateway: LLMGateway = request.app.state.llm
    current: DeliveryReport = saved.model_copy(update={"models": await gateway.list_models()})
    return current
