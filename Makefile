PY ?= python3

.PHONY: run build test test-local up api down clean samples dataset evaluate benchmark

# One command, end to end (target: < 3 minutes from a clean checkout):
# build the image, start PostgreSQL, run the invariant/safety tests, audit the
# sample files, evaluate the held-out + challenge sets (results stored), then
# start the API and dashboard in the background.
run: build
	docker compose run --rm app
	docker compose up -d api dashboard
	@echo ""
	@echo "Done. Dashboard: http://localhost:8501   API docs: http://localhost:8000/docs"
	@echo "Stop with: make down   (make clean also deletes the database volume)"

build:
	docker compose build app

# Full test suite (1,100+ tests) in Docker against PostgreSQL
test: build
	docker compose run --rm app python -m pytest -q

# Start API + dashboard only (uses data already stored)
up: build
	docker compose up -d api dashboard
	@echo "Dashboard: http://localhost:8501   API docs: http://localhost:8000/docs"

# Only the HTTP API, in the foreground
api: build
	docker compose up api

down:
	docker compose down

clean:
	docker compose down -v

# Benchmarks (in Docker, with PostgreSQL) -> data/benchmarks/benchmark.json
benchmark: build
	docker compose run --rm app python -m src.benchmarks.run

# ---- without Docker (Python 3.12, pip install -r requirements.lock) --------

test-local:
	$(PY) -m pytest -q

samples:
	$(PY) -m src.cli audit data/samples/conversations.json data/samples/conversations.csv data/samples/manual_transcript.txt

dataset:
	$(PY) -m src.dataset.generate

evaluate:
	$(PY) -m src.dataset.evaluate data/generated/dev.jsonl data/evaluation/holdout.jsonl data/evaluation/challenge.jsonl
