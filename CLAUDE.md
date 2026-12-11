# CLAUDE.md

Instructions for Claude Code in this repo.

The voice build (a fine-tuned local model behind a voice mode) is specified in
[docs/voice/BRIEF.md](docs/voice/BRIEF.md) and tracked in
[docs/voice/PLAN.md](docs/voice/PLAN.md). Read both at the start of every
session, then plan the next unchecked item in PLAN.md and wait for an OK.

## Standing orders

1. Don't break what exists. `make check` passes, every existing CI job stays green, `make eval-offline` still passes, and typed questions behave exactly as before (`answer_style` defaults to `"text"`).
2. Every number is reproducible. Each number in the docs comes from a script in this repo that writes it. Reports record the date, machine, model id, quantisation, server and commit SHA. Never type a number into the docs by hand.
3. The 50 eval questions in `backend/eval/cases.json`, their paraphrases and their spoken versions never enter training data. Enforce this in code, not by care.
4. Mac-only packages (mlx, mlx-lm, mlx-lm-lora, parakeet-mlx, Pipecat's MLX extras, Kokoro) never go into `backend/requirements*.txt` or the backend image. `training/` and `voice/` are separate Python 3.12 projects, each with its own `pyproject.toml` and uv lockfile. They import on Linux without those extras (lazy imports behind small interfaces), so their unit tests run in CI.
5. Verify, don't recall. CLI flags, Python APIs, model ids and package names change fast. Before you use one, check it against the installed version (`--help`, the source, official docs) and write the version into the phase report. Everything tagged **[verify]** in this brief is unconfirmed.
6. Audio privacy. Audio stays in memory at runtime. Never log audio, transcripts or answer text at INFO level, and keep PII out of logs (reuse `app/utils/pii_redactor.py`). My recordings live in `training/data/recordings/`, which is gitignored.
7. Ask me before you: spend money; create accounts, keys or tokens; push, open a PR or publish to Hugging Face; delete data; commit any audio; start a run you estimate at over 60 minutes; change an existing CI gate's threshold.
8. Plan before editing anything that touches more than one file: scope, files, tests, commands. At the start of each phase, show me the plan and wait for my OK.
9. All phases run on one branch, `voice-finetune-build`. Small commits with conventional messages. Never rewrite pushed history.
10. Code quality matches the repo: ruff and `mypy --strict` as configured in `backend/pyproject.toml`, tests at the right level, and no `type: ignore`, `skip` or `xfail` without a comment and a TODO. Never call anything done without running the checks and showing their real output.
11. Docs style: plain Indian English, short sentences, numbers with units, no em dashes, no hype words.
12. At the end of each phase: write `docs/voice/phase-NN-report.md` (built, decided, verified with commands and their output, numbers, known gaps), update the status in `docs/voice/PLAN.md`, and add 3 to 5 entries to `docs/voice/interview-notes.md` (design questions this phase answers, with crisp answers).

## Commands

Run from the repo root. "Planned" targets are added by the phase shown and do
not exist yet.

| Command | What it does | Status |
| --- | --- | --- |
| `make help` | Show available targets | Exists |
| `make install` | Install backend (dev) and frontend dependencies, and git hooks | Exists |
| `make dev-backend` | Run the API with auto-reload on :8000 | Exists |
| `make dev-frontend` | Run the Vite dev server on :5173 (proxies /api to :8000) | Exists |
| `make migrate` | Apply database migrations | Exists |
| `make seed` | Load real market data and SEC 13F fund holdings, then index the schema | Exists |
| `make index` | Rebuild the schema vector index | Exists |
| `make lint` | Lint backend and frontend | Exists |
| `make format` | Auto-format the backend | Exists |
| `make typecheck` | Static type-check the backend | Exists |
| `make test-backend` | Run backend tests with coverage | Exists |
| `make test-frontend` | Run frontend tests | Exists |
| `make test-e2e` | Playwright browser tests against a production build (mocked API) | Exists |
| `make test` | Run all tests | Exists |
| `make eval` | Score the live pipeline on eval/cases.json (needs seeded DB + an LLM) | Exists |
| `make eval-retrieval` | Dense vs hybrid (vs reranked) schema search (local models, no DB or LLM) | Exists |
| `make eval-hallucination` | Hallucination detector on labelled claims (no DB or LLM) | Exists |
| `make eval-offline` | Every evaluation that needs no database or LLM | Exists |
| `make check` | Everything CI runs (except Docker builds) | Exists |
| `make check-training` | Lint, type-check and test training/ (uv; no GPU needed) | Exists |
| `make docker-up` | Build and start the full stack | Exists |
| `make docker-up-ollama` | Full stack plus a GPU Ollama server | Exists |
| `make docker-down` | Stop the stack (data volumes are kept) | Exists |
| `make clean` | Remove caches and build output | Exists |
| `make bench-local` | Benchmark the base models on this Mac, plugged in (needs a seeded DB) | Exists |
| `make train-data` | Build, decontaminate and split the training data | Planned (Phase 1) |
| `make train-sft` | LoRA SFT on the chosen base model | Planned (Phase 2) |
| `make train-dpo` | DPO on the fused SFT model | Planned (Phase 3) |
| `make model-export` | Fuse, convert to GGUF and quantise to Q4_K_M | Planned (Phase 4) |
| `make model-serve` | Serve the fine-tuned model natively on the Apple GPU | Planned (Phase 4) |
| `make eval-model` | Score a model on the eval cases | Planned (Phase 4) |
| `make voice-dev` | Run the voice server | Planned (Phase 5) |
| `make voice-replay` | Feed WAV files through the voice pipeline | Planned (Phase 5) |
| `make voice-test` | Run the voice tests | Planned (Phase 5) |
