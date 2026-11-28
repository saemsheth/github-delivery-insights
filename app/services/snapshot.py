"""A repository's delivery picture at one moment: what `/delivery` returns and `/summary` reads."""

from datetime import datetime

from pydantic import BaseModel

from app.services import metrics as engine
from app.services import themes
from app.services.llm import ModelInfo
from app.services.people import People


# Everything /delivery returns. It is also what gets saved and what /summary reads.
class DeliveryReport(BaseModel):
    repo: str
    period: engine.Period
    data_since: datetime
    # When GitHub was read.
    fetched_at: datetime
    metrics: engine.Metrics
    period_delta: engine.PeriodDelta
    # The unplanned PRs the model may read: the largest, when there are too many.
    unplanned: list[themes.UnplannedInput]
    unplanned_total: int
    # Top contributors, reviewers and issue closers in the period.
    people: People
    trend: list[engine.TrendWeek]
    # The models `/summary` accepts. The first is the default.
    models: list[ModelInfo]
