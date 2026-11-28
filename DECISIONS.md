# Design decisions

## Decisions

### Two endpoints and a report cache

`GET /v1/delivery` returns a saved report for the same repository and dates, or reads GitHub,
computes and saves one. `POST /v1/summary` explains that report, and reads GitHub itself when
there is none.

- Repeating a question costs no GitHub read: in testing, about 0.01 s in place of about 29 s.
- The two endpoints work in either order, with nothing to copy between them, and a caller
  cannot change the numbers that get explained.
- The price is age: a saved report can be an hour old. `fetched_at` shows when it was read,
  and `refresh=true` (the dashboard's **Refresh data**) reads again.
- **Only finished reports are saved**, one row each. That answers repeat queries with one
  table and no sync logic. A new date range still reads the whole window. The next step, if
  history or many date ranges mattered, would be to save pull requests and issues and fetch
  only what changed.
- **Why Postgres:** it is shared by several API processes and survives restarts. It is
  optional: without `DATABASE_URL` the latest report is held in memory, and if the database
  fails the API keeps working. Redis would also suit a cache that expires; Postgres leaves room
  to store GitHub data later.
- **`json`, not `jsonb`:** `jsonb` reorders object keys, and the order of some lists of counts
  matters to the summary and the charts.
- Old rows are removed on each write and the table is capped at 100. The key includes the read
  window, and a saved report that no longer fits the current shape is ignored. A change to how
  a number is calculated can still be served from an older report for up to an hour.
- Not done: a connection pool, and joining two identical requests that arrive together. Both
  matter only with more users, who would first need a login.

### The model reads; code counts and checks

- Code computes every metric. The model gets them as named facts and may only copy them.
- An answer is rejected if it states a figure that no fact holds, and retried once. A citation
  of a fact that does not exist is dropped.
- The model's own job is the part code cannot do: reading unplanned PR titles and descriptions
  to group them by cause. Code drops unknown and repeated PR numbers and does all the counting.
- A rule-based summary of the same facts is the bar to beat, and the fallback.
- PR and issue text goes to the model inside `<untrusted>` tags that the text cannot close.

These checks stop invented numbers and citations. They do not make the reasoning good: a true
number can still be described wrongly, and a theme can hold a PR that does not fit.

### People reasoning is a request of its own

- The model reads the top-people rankings in a separate request, so a bad answer costs only
  that text. It adds one model call to each AI summary.
- It is told only who is first in each list. Given the full lists, the local model put the
  second and third reviewers in the wrong order in 4 of 6 runs, and code cannot check that.
- It may write no figures at all. A small model can attach a real figure to the wrong person,
  which a check that the figure exists would not catch.
- It needs GitHub names, so a hosted provider receives them. A local model keeps them on the
  machine. The prompt forbids judging people; that is an instruction, not a guarantee.

### The local model runs in its own server

The API never loads a model. There is no `transformers` or `torch` in it. A local model is served
by llama.cpp's `llama-server`, and the API talks to it over HTTP like any other
OpenAI-compatible provider.

- The API stays small and starts in a second. Model memory and GPU drivers are the model
  server's problem.
- The same adapter serves local and hosted providers. Only the way a structured answer is
  requested differs: local sends a JSON schema that constrains decoding, hosted providers get a
  forced tool call.
- Restarting or swapping the model does not restart the API, and a missing model server only
  affects the LLM endpoints.

### The official `openai` SDK

One maintained client for every OpenAI-compatible server, with timeouts and a single retry. It
reads several `OPENAI_*` environment variables on its own, so the adapter removes the
organisation, project and (for the local server) authorization headers on every request: nothing
meant for OpenAI reaches another provider.
