.PHONY: setup run test lint typecheck check searxng-up searxng-down clean-cache install-browser

setup:
	./scripts/setup.sh

run:
	./scripts/run.sh

test:
	uv run pytest -q

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run mypy contentfetch

check: lint typecheck test

searxng-up:
	docker compose up -d

searxng-down:
	docker compose down

clean-cache:
	uv run python -m contentfetch.cli clear-cache

install-browser:
	uv sync --extra embeddings --extra pdf --extra browser
	uv run playwright install chromium
