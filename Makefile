PY ?= python3

.PHONY: run build test test-local up api down clean samples dataset evaluate benchmark

run: build
	docker compose run --rm app
	docker compose up -d api dashboard
	@echo ""
	@echo "Done. Dashboard: http://localhost:8501   API docs: http://localhost:8000/docs"
	@echo "Stop with: make down   (make clean also deletes the database volume)"

build:
	docker compose build app

test: build
	docker compose run --rm app python -m pytest -q

up: build
	docker compose up -d api dashboard
	@echo "Dashboard: http://localhost:8501   API docs: http://localhost:8000/docs"

api: build
	docker compose up api

down:
	docker compose down

clean:
	docker compose down -v

benchmark: build
	docker compose run --rm app python -m src.benchmarks.run

test-local:
	$(PY) -m pytest -q

samples:
	$(PY) -m src.cli audit data/samples/conversations.json data/samples/conversations.csv data/samples/manual_transcript.txt

dataset:
	$(PY) -m src.dataset.generate

evaluate:
	$(PY) -m src.dataset.evaluate data/generated/dev.jsonl data/evaluation/holdout.jsonl data/evaluation/challenge.jsonl
