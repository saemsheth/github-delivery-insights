# Delivery metrics

The question: **how much of what the team planned actually shipped, and why not?**

Planned work is the repository's GitHub issues. Shipped work is merged pull requests.

`GET /v1/delivery?repo&from&to`

## Rules that apply to every metric

- **Period.** UTC and half-open: `from` is included, `to` is not. A date or a time without a zone
  is read as UTC. The default is the last 7 days. A period cannot start before `data_since`,
  the oldest data a request reads (30 days ago by default).
- **Matching** is exact, with two rules. Each link records which rule made it.
  1. `explicit`: GitHub says the PR closes the issue (a closing keyword such as `Fixes #12`).
  2. `reference`: the PR title or body mentions `#12`, an issue in this repository, without
     closing it. Mentions in code, URLs and HTML comments, mentions of other repositories and
     mentions of PRs do not count. Nor does a mention of an issue that was already closed when
     the PR was created.

  `reference` is **lower confidence** than `explicit`: "see #12" can point at an issue the PR does
  not deliver. `match_coverage` counts each rule so you can see how much rests on mentions.
- **Shipped.** An issue has shipped when it has at least one merged PR and no linked PR is still
  open. The time it shipped is its last merge. A PR closed without merging is ignored.
- **Bots.** PRs by bot authors are left out of PR counts. An issue
  that a bot's PR delivered still counts as delivered.
- **Ratios** are 0 to 1, rounded to 4 places. **Hours** are rounded to 2.
- **Empty.** With nothing to measure, values are 0 and `sample_size` is 0. Read `sample_size`
  before the value.
- **Lists** hold at most 50 items. The counts beside them are complete.

## Metrics

### `plan_completion`
Issues due in the period that have shipped ÷ issues due in the period.

- **Why:** it is the direct answer to "did we ship what we planned?"
- An issue's due date is its milestone's due date, or if it has none, the day it was created.
- "Shipped" means shipped by now, not by `to`. A past period has had longer to finish than the
  current one, so expect `period_delta` to flatter it.
- An issue closed as "not planned" or as a duplicate is not counted at all: it was not planned
  work. This uses how the issue is closed now, also for past periods.
- Any other issue closed without a linked merged PR counts as not shipped.

### `unplanned_share`
PRs merged into the default branch with no linked issue ÷ all PRs merged into it. `by_lines` is the same
ratio weighted by lines added plus deleted. `prs` lists the unplanned ones, largest first.

- **Why:** unplanned work is the most common reason planned work slips. The line weighting shows
  whether it was many small fixes or a few large changes. Lines are a rough measure of effort:
  generated files and dependency updates inflate them.

### `unplanned_by_label`
The unplanned merged PRs grouped by label into `bug`, `feature`, `dependencies`, `chore` and
`other`. A PR with labels from several groups goes to the first in that order. The label names
for each group are in `app/config.py`. No model is involved.

- **Why:** it is the cheapest answer to "what was the unplanned work?", and the baseline for
  anything cleverer. It is only as good as the repository's labelling. Bots are excluded, so
  automated dependency updates do not show here.

### `lead_time`
Median and 90th percentile hours, for issues that shipped in the period:

- `to_first_pr`: issue created to its first linked PR opened (waiting to start)
- `first_pr_to_merge`: that PR opened to the issue's last merge (building and review)
- `total`: issue created to last merge

**Why:** the split shows where the time goes. The median is the typical case; the p90 shows the
long tail an average would hide. A PR opened before its issue was created counts as 0 hours.
With fewer than 5 issues, `low_sample` is true. Percentiles interpolate between neighbouring
values.

### `stalled_work`
PRs open at `to` (or now, if `to` is in the future) that were more than 5 days old and had no
review by anyone other than the author.

**Why:** this is work that looks active but is not moving. Drafts are included and flagged with
`is_draft`. Any account's review counts, including a bot's. Work someone has taken on but not
started shows up as `assigned_no_pr` under `status_drift`.

### `status_drift`
Issues whose open or closed state disagrees with their linked PRs, measured at `to`, or now if
`to` is in the future. Each item names its rule; an issue fires at most one.

| Rule | Fires when |
| --- | --- |
| `open_after_merge` | The issue is open and a linked PR merged more than 24 hours earlier |
| `closed_without_pr` | The issue was closed as completed in the period with no linked merged PR |
| `assigned_no_pr` | The issue is open, was assigned more than 5 days earlier and has no linked PR |

`sample_size` counts issues open at that moment or closed in the period.

**Why:** if issue states are wrong, any report built on them is wrong too. A flag means "check
this", not "this is an error": a maintainer may close an issue after fixing it some other way.
`open_after_merge` can rest on a `reference` link, where the PR never claimed to finish the issue.

### `match_coverage`
Share of merged PRs that matched an issue, the unmatched count, and the number of links per rule.

**Why:** it says how far to trust the other numbers. With low coverage, `unplanned_share` may
reflect missing links more than unplanned work.

### `period_delta`
The same metrics for the period of equal length immediately before.

**Why:** a number needs a comparison to mean anything.

If the previous period starts before `data_since`, `metrics` is `null` and
`delta_unavailable_reason` is `before_data_since`: comparing against partial data would invent
a change. With a 30-day window a 7-day period has a comparison and a 30-day period does not.

Stalled PRs and status drift are rebuilt from timestamps. That is approximate for drift: only
the latest assignment date is known, and a reopened issue looks as if it was never closed.

## People

`people` in the `/delivery` reply ranks up to 5 people for each measure over the period. Ties
are ordered by name, people with 0 are left out, and bots are left out.

`POST /v1/summary` returns the same lists under `people.rankings`. In LLM mode it also sends
the names of those who are first in each list (all of them in a tie) to the chosen model, which
writes `people.reasoning`: a short text for contributors, reviewers and closers. It is not told
the counts or anyone below first place. Code refuses a reply that states any figure, or names a
ranked person under a group where they are not first in a list. It cannot check what a
sentence claims, and cannot spot a name that is in no list. `people.reason` says why there is no text:
`no_activity`, `invalid_reply` or `unavailable`. In rules mode there is no text.

| List | What is counted |
|---|---|
| `contributors.by_commits` | commits on the default branch, by commit date. The GitHub login, or the git name when GitHub knows no account. Co-authors are not counted |
| `contributors.by_prs_merged` | their pull requests merged into the default branch |
| `contributors.by_lines_changed` | lines added plus deleted in those pull requests, including generated files |
| `reviewers.by_reviews` | reviews submitted on other people's pull requests. A reply in a review thread is also a review on GitHub |
| `reviewers.by_review_comments` | inline code comments in those reviews. Comments in the main conversation are not counted |
| `reviewers.by_approvals` | approving reviews. A dismissed approval is not counted |
| `closers.by_issues_closed` | issues closed in the period and still closed, including as not planned. Credit goes to whoever closed it last; when merging a pull request closes an issue, that is the person who merged |

Reviews and issues come from the same data as the other numbers, so its limits below apply.
These counts show activity, not the value of anyone's work.

## Weekly trend

`trend` has one row per ISO week (Monday to Monday, UTC) for the last 4 weeks, **ending with
the week in progress**: `merged_planned` and `merged_unplanned` (matched and unmatched PRs,
bots excluded). It does not follow `from` and `to`. With `SYNC_WINDOW_DAYS` under 28 it has fewer
weeks.

The last row is not a full week until Sunday ends, so a low count there is not yet a drop.

## What the data does not cover

- A report can be a saved one, up to an hour old; `fetched_at` says when GitHub was read.
- Each read of GitHub covers what was updated in the last `SYNC_WINDOW_DAYS` days (default 30), plus up
  to 200 older issues that those PRs close or mention. Any other older PR or issue with no
  activity since then is missing, including a stale open PR.
- Only closing references to issues in the same repository are linked. Work that closes an issue
  in a sister repository counts as unplanned.
- Only the first 100 reviews and 20 closing references per PR are read.
- Issue states and due dates are as of the request (`fetched_at`).
