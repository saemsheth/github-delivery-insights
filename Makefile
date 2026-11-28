.PHONY: dev ui check lint typecheck

dev:
	uv run $(if $(wildcard .env),--env-file .env) uvicorn app.main:create_app --factory --reload

ui:
	uv run streamlit run ui/streamlit_app.py

check: lint typecheck

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run mypy --strict app
