FROM ghcr.io/astral-sh/uv:0.6.14 AS uv

FROM python:3.12.10-slim AS base
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN useradd --uid 10001 --create-home appuser

FROM base AS api
RUN uv sync --locked --no-default-groups
COPY app ./app
USER appuser
EXPOSE 8000
CMD ["/opt/venv/bin/uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

# The dashboard gets only its own dependencies and none of the API's code.
FROM base AS ui
RUN uv sync --locked --only-group ui
COPY ui ./ui
COPY .streamlit ./.streamlit
USER appuser
EXPOSE 8501
CMD ["/opt/venv/bin/streamlit", "run", "ui/streamlit_app.py", "--server.address=0.0.0.0", "--server.port=8501"]
