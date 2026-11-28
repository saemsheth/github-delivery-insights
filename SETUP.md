# Setup guide

How to run Delivery Insights on your own computer. The dashboard shows, for a public GitHub
repository, how much of the planned work (issues) shipped (merged pull requests).
[README.md](README.md) describes the API and [METRICS.md](METRICS.md) defines every number.

You will run up to three programs, each in its own terminal:

| Program | Address | Needed for |
|---|---|---|
| Model server | <http://localhost:8080> | AI explanation only (optional) |
| API | <http://localhost:8000> | everything |
| Dashboard | <http://localhost:8501> | everything |

Without the model server you still get all the numbers, the charts and a rule-based summary.

## 1. Install the tools

You need [Git](https://git-scm.com/downloads), [uv](https://docs.astral.sh/uv/), `make`
(optional) and, for the AI explanation, [llama.cpp](https://github.com/ggml-org/llama.cpp).
You do not need to install Python: uv downloads Python 3.12 if you do not have it.

**Windows** (PowerShell):

```powershell
winget install astral-sh.uv
winget install ezwinports.make
winget install ggml.llamacpp
```

**macOS** (with [Homebrew](https://brew.sh); `make` comes with Apple's command line tools,
`xcode-select --install`):

```bash
brew install uv llama.cpp
```

**Linux:** install uv by following its
[installation page](https://docs.astral.sh/uv/getting-started/installation/), `make` with your
package manager, and llama.cpp from its
[releases page](https://github.com/ggml-org/llama.cpp/releases).

Close and reopen your terminal afterwards, so that it finds the new tools.

## 2. Get the code

```bash
git clone https://github.com/saemsheth/github-delivery-insights.git
cd github-delivery-insights
```

Run every command below from this folder.

## 3. Create a GitHub token

The API reads repositories through GitHub, which needs a token.

1. Open <https://github.com/settings/personal-access-tokens/new>.
2. Give it a name and an expiry date.
3. Under **Repository access**, keep **Public repositories** (read-only).
4. Add no other permissions, then choose **Generate token** and copy it.

## 4. Add your settings

Windows (PowerShell):

```powershell
Copy-Item .env.example .env
```

macOS or Linux:

```bash
cp .env.example .env
```

Open `.env` and paste your token after `GITHUB_TOKEN=`, with no quotes or spaces. The other
settings can stay as they are.

> Keep your token private. `.env` is ignored by Git: never commit it or share it.

## 5. Install the project

```bash
uv sync --locked
```

## 6. Start the model server (optional)

In the **first terminal**:

```bash
llama-server -hf bartowski/Qwen_Qwen3-4B-GGUF:Q4_K_M --jinja --port 8080 -c 8192
```

The first start downloads about 2.5 GB, with no account or key. Wait until it reports that it
is listening, and leave it running.

If the download fails, download `Qwen_Qwen3-4B-Q4_K_M.gguf` in your browser from
[this Hugging Face page](https://huggingface.co/bartowski/Qwen_Qwen3-4B-GGUF/tree/main), then
start the server with the file's path:

```bash
llama-server -m path/to/Qwen_Qwen3-4B-Q4_K_M.gguf --jinja --port 8080 -c 8192
```

## 7. Start the API

In a **second terminal**:

```bash
make dev
```

Without `make`:

```bash
uv run --env-file .env uvicorn app.main:create_app --factory --reload
```

Wait for `Application startup complete`.

## 8. Start the dashboard

In a **third terminal**:

```bash
make ui
```

Without `make`:

```bash
uv run streamlit run ui/streamlit_app.py
```

## 9. Use it

1. Open <http://localhost:8501>. It does not open by itself.
2. Type `microsoft/playwright` (or any public `owner/repo`) and press Enter. A busy
   repository takes up to about a minute.
3. Select **Generate explanation** for the AI explanation. A local model can take up to a
   minute. Text the model wrote is highlighted in violet.

The model's text is **not verified** and can be wrong. Check it against the number cards and
the rule-based summary.

The dashboard shows the last 7 days. Choose **Custom dates** for another period within the
last 30 days. To go further back, set `SYNC_WINDOW_DAYS` in `.env` (up to 90) and restart
the API.

API documentation is at <http://localhost:8000/docs>.

## Stop

Press `Ctrl+C` in each terminal.

## Save reports in Postgres (optional)

Without this, the app remembers only the latest report, until you stop the API. With Postgres
it keeps recent reports, also across restarts, so repeating a question does not read GitHub.
Docker Compose (below) sets this up by itself.

To use it without Compose, start a Postgres, for example with Docker. Choose your own
password:

```bash
docker run -d --name delivery-db -e POSTGRES_USER=delivery -e POSTGRES_PASSWORD=choose-one -e POSTGRES_DB=delivery -p 127.0.0.1:5432:5432 -v delivery-db:/var/lib/postgresql/data postgres:17.5-alpine
```

Then add this line to `.env` with the same password, and restart the API. If port 5432 is in
use, change the first `5432` in the command and in this address.

```text
DATABASE_URL=postgresql://delivery:choose-one@localhost:5432/delivery
```

The API creates its table by itself. If it cannot reach the database, it still works and logs
`report database unavailable`.

## Run with Docker instead

This replaces steps 1 and 5 to 8: you need only Git and
[Docker](https://docs.docker.com/get-started/get-docker/). Do steps 2 to 4 first, and make
sure Docker is running.

With the model inside Docker (the first start downloads about 2.5 GB):

```bash
docker compose --profile local-llm up --build
```

Inside Docker the model runs on the CPU and is much slower: in a test on a 16-core computer
an explanation took about 3 minutes. Each of its two model requests may take at most 2
minutes, so a slower computer can end with "did not answer in time". Then use a model server
you started yourself (below), or a hosted provider.

Without the AI explanation:

```bash
docker compose up --build
```

On Windows or macOS you can instead use a model server you started yourself (step 6). In
PowerShell:

```powershell
$env:COMPOSE_LOCAL_LLM_BASE_URL="http://host.docker.internal:8080/v1"
docker compose up --build
```

On macOS:

```bash
COMPOSE_LOCAL_LLM_BASE_URL=http://host.docker.internal:8080/v1 docker compose up --build
```

Open <http://localhost:8501>. To stop, press `Ctrl+C`, then run `docker compose down`.

## Use a hosted AI provider instead (optional)

You can use Groq, OpenAI or OpenRouter in place of the local model. Choose it under
**Provider and model** in the dashboard and enter your API key, or set `GROQ_API_KEY`,
`OPENAI_API_KEY` or `OPENROUTER_API_KEY` in `.env` and restart the API. The provider receives
pull request and issue text, and may charge you. It also receives the GitHub names of the top contributors, reviewers and
issue closers.

## Problems

| What you see | What to do |
|---|---|
| `uv`, `make` or `llama-server` is not recognized | Close and reopen the terminal (or your editor). For `make`, you can use the commands without it. |
| `GITHUB_TOKEN is missing` | Check that `.env` exists in the project folder and contains your token. |
| `GitHub rejected the token (401)` | The token is wrong or has expired. Create a new one, update `.env` and restart the API. |
| `GitHub rate limit` with a time to wait | Wait that long, then try again. |
| `Cannot reach the API` in the dashboard | Check that the API from step 7 is still running. |
| `Local model server not running` | Start step 6, wait until it is listening, then select **Generate explanation** again. |
| A port is already in use | Another copy is still running. Stop it with `Ctrl+C`. |
| A uv error about hardlinks, or "cloud operation" (folders synced by OneDrive) | Run `$env:UV_LINK_MODE="copy"` in PowerShell, then try again. |

## Check your setup (optional)

```bash
make check
```

This runs the style checks and type checks. There are no automated tests, so passing does not
show that the app works: open the dashboard and try a repository. Without `make`:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict app
```

## Security

The API has no login. It is meant for one person on their own computer: any program on your
computer can call it and use your token and any keys in `.env`. Do not expose it to a network
or the internet.
