# Notes

How much of what a team planned (GitHub issues) shipped (merged pull requests), and why not.
More detail: [SETUP.md](SETUP.md) (step by step), [README.md](README.md) (API),
[METRICS.md](METRICS.md) (definitions), [DECISIONS.md](DECISIONS.md) (design decisions).

## 1. Run it locally

**Needed:** Git and a GitHub token ([create one](https://github.com/settings/personal-access-tokens/new):
public repositories, read-only, no other permissions). Then either Docker, or
[uv](https://docs.astral.sh/uv/) (it installs Python 3.12) with `make` optional. For the AI text:
[llama.cpp](https://github.com/ggml-org/llama.cpp) or a hosted provider key.

```bash
git clone https://github.com/saemsheth/github-delivery-insights.git
cd github-delivery-insights
cp .env.example .env        # then put your token after GITHUB_TOKEN=
```

**With Docker** (starts the API, dashboard and Postgres):

```bash
docker compose up --build                       # numbers and rule-based summary
docker compose --profile local-llm up --build   # also a local model (about 2.5 GB download)
```

The model is slow inside Docker (about 3 minutes for an explanation in testing, and it can hit
the time limit). Faster on Windows or macOS: run `llama-server` as below, set
`COMPOSE_LOCAL_LLM_BASE_URL=http://host.docker.internal:8080/v1` in `.env`, and use the first
command.

**Without Docker**, one terminal each:

```bash
llama-server -hf bartowski/Qwen_Qwen3-4B-GGUF:Q4_K_M --jinja --port 8080 -c 8192   # optional
uv sync --locked && make dev    # API, http://localhost:8000/docs
make ui                         # dashboard, http://localhost:8501
```

Without `make`: `uv run --env-file .env uvicorn app.main:create_app --factory --reload` and
`uv run streamlit run ui/streamlit_app.py`. If the model download fails, download the `.gguf`
file in a browser and use `llama-server -m <file>` in place of `-hf`. Then open the dashboard and
enter `microsoft/playwright`. `make check` runs lint and type checks.

| Variable (in `.env`) | Purpose |
|---|---|
| `GITHUB_TOKEN` | required |
| `DATABASE_URL` | optional Postgres report cache, `postgresql://user:password@host:port/db`; empty keeps one report in memory. Compose sets its own. See [SETUP.md](SETUP.md) |
| `SYNC_WINDOW_DAYS` | days of GitHub history read, 7 to 90 (default 30) |
| `LOCAL_LLM_BASE_URL`, `LOCAL_LLM_HF_REPO` | local model address and name |
| `GROQ_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY` | optional hosted providers (or enter a key in the dashboard) |
| `LOG_LEVEL` | default `INFO` |
| `COMPOSE_LOCAL_LLM_BASE_URL`, `COMPOSE_DATABASE_URL` | Docker Compose only: use a model server or Postgres elsewhere |

There is no login. Run it on your own machine only.

## 2. Architecture and main decisions

A Streamlit dashboard talks only to two FastAPI endpoints. `GET /v1/delivery` reads recent pull
requests, issues and commits from GitHub's GraphQL API, links PRs to issues by closing
references and `#123` mentions, and computes every number in plain Python: delivery metrics, a
4-week trend and top contributors, reviewers and closers. `POST /v1/summary` explains the same
repository and dates. Finished reports are cached for an hour in Postgres (optional, with an
in-memory fallback), so a repeat query took about 0.01 s in testing instead of about 29 s for a
first read of `microsoft/playwright`, and the two endpoints work in either order. I chose to cache
finished reports instead of syncing raw GitHub data: one table and no sync logic, at the price
of a full read for each new date range and data that can be an hour old (`refresh=true` forces a
new read).

The main rule is **code counts, the model only explains**. The model gets computed facts, and
an answer with an unknown figure or citation is rejected; PR text is wrapped as untrusted data,
and a rule-based summary is the fallback. Grouping unplanned work and describing top people are
separate model requests, checked by code. The people request may state no figures and is told
only who is first, because with full rankings the local model misordered reviewers in 4 of 6
runs. These checks do **not** make the prose true: the small local model still writes wrong
sentences using real figures, so the dashboard highlights AI text and labels the explanation
unverified. Local and hosted models share one OpenAI-compatible adapter; the default is a local
Qwen3 4B, so no PR text or names leave the machine. A pasted repository link is parsed and never
fetched, secrets come only from environment variables or a request header, and logs redact them.

## 3. With another day

1. **Tests and CI.** There are no automated tests now: I removed them to keep the codebase
   small, and I would bring them back first, starting with the metrics, the checks on model
   output and the report cache.
2. **Fix known gaps.** "Stalled PRs" misses open PRs untouched for longer than the read window,
   which are the most stalled. Bare web addresses in PR titles or model text still become links
   in the dashboard.
3. **Measure the AI text.** A small labelled set to score themes and explanations, to compare
   prompts and models. If a summary's main explanation fails its checks, return the rest
   instead of failing the whole request.
4. **Faster new queries.** Save PRs and issues in Postgres and fetch only changes; join identical
   requests that arrive together.
5. **Before sharing it:** a login, per-user limits and a connection pool. Hosted providers also
   still need a run with real keys.

## 4. How I used AI

**To build it:** I used Claude Code, Anthropic's coding agent, for most of the work. It wrote the
bulk of the code and documentation from my phased plan and instructions, ran the commands,
debugged, and reviewed its own changes. I set the scope and made the main product calls, and
changed several along the way: from a synced database and demo mode to two live endpoints, then
to a Postgres report cache; keeping Docker; removing the tests; and adding the people rankings.
I also used add-ons for it: a code-review style that favours less code, and a code-graph tool
for navigating the project.

Checking was mostly done by the agent running things: automated tests while they existed, then
real calls to GitHub and a local model, including comparing one week's top-people rankings with
a separate count through GitHub's REST API. That live testing found real bugs, such as a click
during loading starting a second GitHub read and the model misordering reviewers.

**In the product:** an LLM (local Qwen3 4B by default, or Groq, OpenAI or OpenRouter) groups
unplanned work into themes and writes the explanations described above. It computes no numbers.
