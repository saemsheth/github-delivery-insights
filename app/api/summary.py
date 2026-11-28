"""Endpoint 2: explain a delivery report. The model reads and explains; code checks it."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Request
from pydantic import BaseModel

from app.api.delivery import FromQuery, RepoQuery, ToQuery, build_report, check_request
from app.services import baseline_summary
from app.services import metrics as engine
from app.services import narrative as narratives
from app.services import themes as theming
from app.services.facts import Fact
from app.services.llm import LLMGateway
from app.services.people_narrative import PeopleSummary, explain_people
from app.services.report_store import ReportStore
from app.services.snapshot import DeliveryReport

router = APIRouter(prefix="/v1")


# Everything /summary returns.
class SummaryReport(BaseModel):
    # Which data was explained, and when GitHub was read for it.
    repo: str
    period: engine.Period
    fetched_at: datetime
    model: str | None = None
    # Null in rules mode.
    narrative: narratives.Narrative | None = None
    themes: theming.ThemesResult | None = None
    # The rule-based summary of the same facts: always given, to compare with or fall back on.
    baseline: baseline_summary.Baseline
    # Every fact that may be cited, so a reader can look up each `fact_id`.
    facts: list[Fact]
    # Top contributors, reviewers and closers, with the model's reading of them in LLM mode.
    people: PeopleSummary


@router.post("/summary")
async def post_summary(
    request: Request,
    repo: RepoQuery,
    start: FromQuery = None,
    end: ToQuery = None,
    model: str | None = None,
    mode: Literal["llm", "rules"] = "llm",
    api_key: Annotated[str | None, Header(alias="X-LLM-API-Key")] = None,
) -> SummaryReport:
    """Explain a repository's delivery. Uses a recent report if there is one, else reads GitHub."""
    now = datetime.now(UTC)
    # Everything that can be refused is checked before GitHub may be read.
    asked = check_request(repo, start, end, now)
    gateway: LLMGateway = request.app.state.llm
    choice = None
    if mode == "llm":
        # In rules mode no model is chosen, so that works with no LLM configured at all.
        choice = gateway.choose(model, api_key)
        gateway.require_key(choice)

    store: ReportStore = request.app.state.reports
    report: DeliveryReport = await store.get(asked.key) or await build_report(
        request.app.state, asked, now
    )

    if choice is None:
        facts = narratives.period_facts(report)
        narrative, themes = None, None
        people = PeopleSummary(rankings=report.people)
    else:
        result = await narratives.explain(report, choice)
        facts, narrative, themes = result.facts, result.narrative, result.themes
        # A request of its own, so that it cannot spoil the explanation above.
        people = await explain_people(report.people, choice)
    return SummaryReport(
        repo=report.repo,
        period=report.period,
        fetched_at=report.fetched_at,
        model=choice.model.id if choice else None,
        narrative=narrative,
        themes=themes,
        baseline=baseline_summary.summarise(facts),
        facts=facts,
        people=people,
    )
