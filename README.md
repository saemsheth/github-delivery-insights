# delivery-insights

For a public GitHub repository: **how much of what the team planned actually shipped, and why
not?** Planned work is the repository's issues. Shipped work is merged pull requests.
[METRICS.md](METRICS.md) defines every number.
[NOTES.md](NOTES.md) covers running it, the architecture, next steps and how AI was used.

It is two API endpoints and a dashboard that calls them. Finished reports are saved for up to
an hour, in Postgres or else in memory, so that asking the same thing again does not read
GitHub. No AI answer, token or key is saved.

## Run it

First time here? Follow the step-by-step [setup guide](SETUP.md).

Needs [uv](https://docs.astral.sh/uv/) and `make`.

1. `cp .env.example .env`
2. Set `GITHUB_TOKEN` in `.env`: a fine-grained token with read-only access to public
   repositories.
3. Start the local model (below), then `make dev`, and in another terminal `make ui`.
4. Open <http://localhost:8501> and paste `microsoft/playwright`.

Or with Docker, after steps 1 and 2:

```bash
docker compose --profile local-llm up --build
```

Without `--profile local-llm` the numbers still work, and the dashboard shows a rule-based
summary. To use a model server running outside Docker, set
`COMPOSE_LOCAL_LLM_BASE_URL=http://host.docker.internal:8080/v1`.

### The local model

The default is a local model served by llama.cpp's `llama-server`: no key and no login
([install llama.cpp](https://github.com/ggml-org/llama.cpp)):

```bash
llama-server -hf bartowski/Qwen_Qwen3-4B-GGUF:Q4_K_M --jinja --port 8080 -c 8192
```

The first run downloads about 2.5 GB. If the download fails, fetch the `.gguf` file from
Hugging Face yourself and start with `-m path/to/file.gguf` instead of `-hf`.

To use a hosted provider, pick it in the dashboard and enter your key, or set `GROQ_API_KEY`,
`OPENAI_API_KEY` or `OPENROUTER_API_KEY`. Keys are never stored or logged. A hosted provider
receives the PR and issue text used as evidence, and the GitHub names in the people rankings.

## The two endpoints

Interactive docs: <http://localhost:8000/docs>.

### `GET /v1/delivery?repo=…`

Reads the repository from GitHub and returns the metrics, the same metrics for the period
before, a 4-week trend, the unplanned PRs, the top contributors, reviewers and issue closers
(`people`), and the models you can use.

`repo` is `owner/repo` or a `https://github.com/...` link; the link is parsed, never fetched.
Optional: `from` and `to` (default: the last 7 days).

If a report for the same repository and dates was saved in the last hour, it is returned as it
is; `fetched_at` says when GitHub was read. `refresh=true` reads GitHub again. A read covers
the last `SYNC_WINDOW_DAYS` days (default 30), so a busy repository takes about a minute and
uses part of your GitHub rate limit.

```bash
curl "localhost:8000/v1/delivery?repo=microsoft/playwright"
```

### `POST /v1/summary?repo=…`

Returns the model's explanation, themes for the unplanned work, a rule-based summary and the
facts each statement may cite. It takes the same `repo`, `from` and `to` as `/delivery`, and no
body. Optional: `model`, the `X-LLM-API-Key` header, and `mode=rules` for the rule-based
summary alone.

```bash
curl -X POST "localhost:8000/v1/summary?repo=microsoft/playwright"
curl -X POST "localhost:8000/v1/summary?repo=microsoft/playwright&mode=rules"
```

The two endpoints work in either order. If a report for the same repository and dates is
saved, `/summary` explains it without reading GitHub. Otherwise it reads GitHub first, which
adds the time such a read takes, and saves the report. To explain fresh data, call
`/delivery?refresh=true` first.

A local model can take up to a minute. Every call asks the model again, so wording differs
between calls. In Windows PowerShell use `curl.exe`.

## Saved reports

With `DATABASE_URL` set, reports are kept in Postgres and survive a restart: at most 100, each
reused for up to an hour. Docker Compose starts Postgres and sets this for you. Without it,
only the latest report is held, in memory. If the database cannot be reached, requests still
work, each a few seconds slower, and the API logs a warning. A saved report holds numbers, PR
titles and short excerpts, and GitHub names.

## The AI text is not verified

Code checks that every figure and citation the model uses exists. It cannot check what a
sentence claims about them, and the small local model does get this wrong.

## Checks and settings

`make check` runs lint and type checks. There are no automated tests. All settings come
from environment variables, listed in [.env.example](.env.example). `make dev` loads `.env`.
The API has no login: it answers only to local host names and refuses requests made by other
websites. Do not expose it to a network.
