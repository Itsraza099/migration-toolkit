.PHONY: install lint format typecheck test check db demo

install:
	uv sync

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

typecheck:
	uv run mypy

test:
	uv run pytest

check: lint typecheck test

db:
	docker compose up -d postgres

# A full rehearsal against the sample data: seed, dry run, apply.
demo:
	uv run migrate init-db
	uv run migrate seed-target samples/target_customers.csv
	uv run migrate load mappings/customers.yaml samples/legacy_customers.csv
	uv run migrate load mappings/customers.yaml samples/legacy_customers.csv --apply
