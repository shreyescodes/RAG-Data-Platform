# Build brief: voice mode on a fine-tuned local model for RAG-Data-Platform

Read this whole brief before you touch anything. It is the spec, the rules and the plan for a build that will run over many sessions. Your first job (section 12) is to save it into the repo so every later session can resume from it. Do nothing else until section 12 tells you to.

## 1. Mission

Add a voice mode to RAG-Data-Platform that runs entirely on my MacBook Air. I ask a finance question out loud ("What did Berkshire Hathaway buy last quarter?") and hear a grounded answer, with sources and the fact check on screen. The LLM behind it is a small model I fine-tune on this Mac with LoRA SFT and then DPO, using this repo's own eval harness and fact checker to label the data.

This repo is my public portfolio. Optimise for one thing: a hiring manager can verify every claim and every number in 10 minutes. When the build is done, the repo must show:

- **Local SLM:** three base models benchmarked on the same Mac, quality against speed, published.
- **Fine-tuning:** LoRA SFT then DPO, with before/after numbers on a held-out test set.
- **Real-time voice:** a measured latency budget per stage, timeouts and graceful degradation, every failure path tested.
- **No regressions:** hybrid retrieval, citations, the fact check, the CI eval gates and the observability dashboard (p50/p95/p99, cost per request) all keep working and stay green.

## 2. Machine and hard constraints

- MacBook Air, Apple Silicon, 10-core CPU, 10-core GPU, 16 GB unified memory, no fan. Long runs throttle. Keep training runs short with frequent checkpoints, log tokens per second per step, and run benchmarks plugged in after a cool-down, median of 3 runs.
- Docker on macOS has no Metal GPU passthrough. The model server, speech-to-text, text-to-speech and training run natively on macOS. The backend and Postgres stay in Docker. The backend reaches native servers at `http://host.docker.internal:<port>`, which `docker-compose.yml` already maps.
- No paid services. Groq's free tier (about 200,000 tokens a day, per `docs/results.md`) is the only hosted model, used for the gpt-oss-120b reference and optional data generation. Ask me for the key and never commit it.
- One LLM loaded at a time. Quit Docker while training.

## 3. Standing orders (copy this section verbatim into CLAUDE.md)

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

## 4. What already exists: reuse it, don't rebuild it

- `backend/eval/cases.json`: 56 cases. 50 have `truth_sql`; 6 are behaviour checks (refusal, live-data fallback, prompt injection, PII, cache).
- `backend/eval/run.py`: end-to-end eval. Flags include `--sql-only`, `--only`, `--out`, `--cases`, `--resume`, `--wait-on-limit`. It reads the model from `LLM_BASE_URL` and `LLM_MODEL`.
- `backend/eval/retrieval.py` and `backend/eval/hallucination.py`: the offline CI gates. `backend/eval/load.py` and `backend/eval/stub_llm.py`: the load test with a stub LLM.
- `backend/app/agents/verification.py`: the fact checker, `heuristic` (deterministic) or `hybrid` (plus an LLM judge).
- `backend/app/agents/analysis.py`: `AnalysisPayload` with `answer`, `summary` and `insights`.
- `backend/app/rag/sql_generator.py`: `SQLGenerationOutput` (`answerable`, `sql`, `explanation`, `tables_used`, `confidence`). `backend/app/services/structured_output.py` handles validation and retries.
- `backend/app/core/config.py`: `LLM_BASE_URL`, `LLM_MODEL`, `LLM_FALLBACK_MODEL`, `LLM_TIMEOUT_SECONDS`, `LLM_STRUCTURED_OUTPUT` (`json_schema`, `json_object` or `prompt`), `LLM_STRUCTURED_MAX_ATTEMPTS`, `SQL_REPAIR_ATTEMPTS`, the response caches, `VERIFICATION_MODE`, `RETRIEVAL_HYBRID`, `RETRIEVAL_RERANK`.
- `backend/app/observability/`: per-stage latency (`STAGES` in `metrics.py`), percentiles in `aggregation.py`, prices in `pricing.py`, the `request_metrics` and `llm_calls` tables, and `routes/metrics.py` behind the API key.
- `POST /api/query/stream` in `backend/app/api/routes/query.py`: SSE events `stage`, `result` and `error`. `QueryRequest` has `query` and `conversation_id`.
- `backend/app/agents/name_matching.py`: company name matching. `backend/app/utils/pii_redactor.py`.
- `backend/tests/fakes.py` (`FakeChatModel`, `sql_reply`, `HashingEmbedder`, `FakeMarketData`, `FakeSecEdgar`) and `backend/tests/factories.py`.
- `docker-compose.yml`: backend on `127.0.0.1:8000`, `host.docker.internal` mapped, profiles for Ollama, vLLM and llama.cpp.
- Results so far: gpt-oss-120b on Groq scores 49/50 SQL accuracy (`docs/results.md`). On an older dataset, qwen2.5:1.5b on CPU scored 9/12 at 58.3 s per answer.
- A broken link: `docs/features.md` and `docs/capabilities.md` both link `docs/evaluation-local-llm.md`, which doesn't exist. Phase 0 creates it.

## 5. Target architecture

| Part | Runs | What it does |
| --- | --- | --- |
| React app (existing `frontend/`) | Browser | New mic button and WebRTC client. Shows the live transcript, spoken sentences, sources and fact check. The typed path is unchanged. |
| `voice/` (new, Pipecat) | Native on macOS | Audio in and out, turn-taking, STT, TTS, barge-in. Calls the backend; holds no business logic. |
| Model server (new) | Native on macOS | The fine-tuned model behind an OpenAI-compatible API, on the Apple GPU. |
| `training/` (new) | Native on macOS, offline | Benchmarks, data generation, SFT, DPO, eval and export. |
| Backend (existing) | Docker | The same pipeline, plus `answer_style`, sentence streaming and voice metrics. |
| PostgreSQL (existing) | Docker | Unchanged, plus a `voice_turns` table. |
| CI (existing workflow) | GitHub Actions, Linux CPU | New `model-eval` job: the GGUF export on CPU against a fixture database. |

Reference build of nearly the same voice stack: https://github.com/kwindla/macos-local-voice-agents (Silero VAD, Smart Turn, MLX Whisper, Kokoro and SmallWebRTC on Pipecat, with voice-to-voice latency under 800 ms reported on M-series Macs). Read its `server/bot.py` before writing `voice/`.

## 6. Phase 0: baseline three base models on this Mac

Phases 0 and 5 are independent. Do Phase 0 first.

**Build** `training/bench/`:

- A runner that, for each candidate, starts the native model server, runs `backend/eval/run.py --sql-only` against it with its own `--out`, and stops the server.
- A micro-benchmark on the 50 SQL prompts: streaming requests that record time to first token, prompt tokens per second and decode tokens per second. Also record the server's peak memory (`/usr/bin/time -l` on macOS, or psutil sampling).
- An aggregator that writes `docs/evaluation-local-llm.md` and `docs/evaluation-local-llm.json`.

**Candidates**, all at 4-bit (mlx-community builds, or converted with `mlx_lm.convert`):

| Model | Licence | Why |
| --- | --- | --- |
| Qwen2.5-Coder-1.5B-Instruct | Apache 2.0 | Code-tuned and tiny |
| Qwen3.5-2B | Apache 2.0 | Newest small generation, the speed pick |
| Qwen3.5-4B | Apache 2.0 | The quality pick |
| gpt-oss-120b on Groq | Apache 2.0 | Reference ceiling only; reuse the 49/50 unless a rerun is cheap |

Not Qwen2.5-Coder-3B: it is under the Qwen Research Licence (non-commercial).

**Rules:**

- Run with `LLM_STRUCTURED_OUTPUT=prompt` so constrained decoding can't hide JSON errors. Also record `json_schema` results where the server supports them.
- If the Qwen3.5 chat template turns thinking on, turn it off and write down how. A reasoning trace would blow the voice budget.
- **[verify]** For each candidate: it loads text-only in mlx-lm; it trains under mlx-lm and mlx-lm-lora; it converts to GGUF and runs in llama.cpp (Qwen3.5 uses hybrid attention). A candidate that fails a check can still be benchmarked, but it can't be picked.
- Choose the model server: `mlx_lm.server`, LM Studio (which documents `json_schema` structured output), or the llama.cpp server with GGUF and a grammar. Record the decision in `docs/voice/adr-001-model-server.md`.

**Pick rule:** the most accurate model whose SQL-generation p95 is 1.5 s or less on this Mac. Record it in `docs/voice/adr-002-base-model.md`.

**Gate:** the report is published with, for all three models (median of 3 runs): accuracy on the 50 cases, the 6 behaviour checks, first-try JSON-valid rate, SQL latency p50 and p95, time to first token, prompt and decode tokens per second, and peak memory. The broken links now resolve. One base model is picked.

## 7. Phase 1: training data

The core idea: generate the SQL labels with code, not with an LLM, so every label is correct by construction. LLMs only vary the wording.

**Build** `training/data/`:

| Script | Output | Target size |
| --- | --- | --- |
| `templates.py` | Intents the schema supports (latest value of a metric, top N in a period, change between two dates, sector aggregates, price or moving average on a date, 13F holdings by fund and quarter, biggest position changes between quarters, multi-table joins) crossed with real tickers, funds and dates from the DB through the read-only role. Execute each query and keep non-empty results. The target is a full `SQLGenerationOutput` JSON with an explanation of 12 words or fewer. | 2,000 to 3,000 |
| `paraphrase.py` | 3 to 5 rewordings per question. Uses the local model by default, or gpt-oss-120b on Groq if I provide the key. Drop a paraphrase when SQL written from it alone returns different rows. | 3 per template question |
| `freeform.py` | Teacher-written SQL for open questions the templates can't express. Keep only when two independent generations return identical rows. | 300 to 500 |
| `refusals.py` | Questions the schema can't answer, prompt injections, requests for personal data. Target: `answerable: false`, `sql: null`. Cover the behaviour checks' themes without copying their wording. | 200 |
| `answers.py` | Spoken answers: 1 to 2 sentences, 35 words or fewer, written from the result rows with digits and units exactly as in the rows. Keep only answers where the heuristic fact checker marks every claim supported. | 1,000 |
| `voice_noise.py` | Kokoro reads each question in several voices (list the voices from the installed version); the Phase 5 STT engine transcribes them back. Keep transcripts that differ from the text, with the same labels. | 1 to 2 per question |
| `decontaminate.py` | Drops any training question within 0.9 cosine similarity of an eval question or its spoken versions (use all-MiniLM-L6-v2, which the project already loads), plus exact matches after normalisation. Reports the counts. | |
| `split.py` | 90/10 train/dev, stratified by intent. The test set is the 50 eval cases. | |

**Format:** mlx-lm chat JSONL, `{"messages": [...]}`, with two system prompts. The SQL task uses the same schema prompt `sql_generator.py` builds for the retrieved tables. The spoken-answer task uses the result rows.

**Deliverables:** `docs/voice/data.md`, a data card covering sets, counts, sources and licences, dedupe counts and intent coverage. Generated JSONL goes in `training/data/out/` (gitignored); commit a 50-row sample.

**Gate:** decontamination reports 0 overlaps, every SQL label executes, and every set is within its target range.

## 8. Phase 2: SFT with LoRA

- Train one adapter on both tasks with `mlx_lm.lora --train --mask-prompt` against the 4-bit base. A quantized base makes it QLoRA. **[verify]** flags against the installed mlx-lm.
- Start from the tool defaults and mlx-lm-lora's memory table (batch size 4 and 16 layers for 1B to 3B models; halve the batch for 4B). Tune rank and learning rate only if dev accuracy stalls.
- Save every run's config and metrics in `training/runs/<run-id>/` (gitignored, except a summary file).
- Score dev execution accuracy and the JSON-valid rate at every checkpoint. Keep the best checkpoint by dev accuracy, not by loss.
- Fuse with `mlx_lm.fuse`, serve it, and run the 50 typed cases, their spoken versions and the 6 behaviour checks.

**Gate:** the SFT model beats its base on typed and spoken execution accuracy, first-try JSON validity in `prompt` mode is 99% or higher, and the behaviour checks pass 6/6.

## 9. Phase 3: DPO with execution feedback

- **SQL pairs:** sample 6 SQL candidates per training question from the SFT model at temperature 0.8 and execute them all. Chosen returns the reference rows; rejected returns wrong rows or errors. Skip questions where every sample agrees.
- **Answer pairs:** chosen passes the fact checker at 35 words or fewer; rejected has an unsupported claim or runs long.
- Rows are `{"prompt", "chosen", "rejected"}` JSONL. Train with `mlx_lm_lora.train --train-mode dpo --beta 0.1 --dpo-cpo-loss-type sigmoid --reference-model-path <fused SFT model>`. **[verify]** every flag against the installed mlx-lm-lora.
- Stop early when dev accuracy stops rising. Log the preference margin and dev accuracy per checkpoint; a growing margin with falling accuracy means it is overfitting.

**Gate:** SFT+DPO is at least as good as SFT on typed execution accuracy and on the rate of fully supported spoken answers, the behaviour checks pass 6/6, and answer length does not grow.

## 10. Phase 4: serve, export and the CI gate

- **Serve:** run the fused model natively with the server from ADR-001. Add a `make model-serve` target. Add `LLM_BASE_URL=http://host.docker.internal:<port>/v1` to `.env.example`, commented.
- **Export:** fuse with the de-quantize option, then llama.cpp's `convert_hf_to_gguf.py`, then `llama-quantize` to Q4_K_M. **[verify]** each step; GGUF export from quantized MLX weights is not supported.
- **Hosting:** put the GGUF on Hugging Face (GitHub release assets cap each file at 2 GiB **[verify]**), but only after I approve. Draft the model card: data recipe, before/after table, licence chain.
- **CI:** add a `model-eval` job to `.github/workflows/ci.yml`:
  - Postgres service and migrations, then a deterministic fixture database seeded via `backend/tests/factories.py` with the companies, dates and funds the eval questions name.
  - The GGUF, cached between runs, served on CPU by llama.cpp or Ollama.
  - `eval/run.py --sql-only` plus the behaviour checks that need no network. Swap live market data for `FakeMarketData` behind a flag, and document which checks are skipped in CI and why.
- **Fail the job when:** execution accuracy drops more than 1 case below the committed baseline in `docs/voice/model-baseline.json` (measured on the fixture DB, not the Mac numbers), JSON validity falls under 98%, or a behaviour check fails.
- Add a `workflow_dispatch` input to choose base or fine-tuned.

**Gate:** one run on the base model fails and one on the fine-tuned model passes. Ask me before pushing; link both runs in the phase report.

## 11. Phases 5 to 7: voice, hardening, ship

### Phase 5: voice loop

This uses the current model until Phase 7 swaps it.

**Backend:**

- Add `answer_style: Literal["text", "spoken"] = "text"` to `QueryRequest`.
- Spoken mode in `AnalysisAgent`: a plain-text answer only (no summary or insights), 1 to 2 sentences, 35 words or fewer, digits and units exactly as in the rows, no markdown, about 96 max tokens.
- In spoken mode, verification runs in `heuristic` mode only (no judge call), sentence by sentence.
- A new SSE event, `sentence` (`{"index", "text"}`), for each sentence that passes, sent before `result`. `result` keeps its shape and also carries withheld sentences with their flags.
- Tests with `FakeChatModel` at the unit and integration level.

**`voice/` (new Pipecat app):**

- **Pipeline:** `SmallWebRTCTransport`, Silero VAD with `stop_secs` 0.2, `LocalSmartTurnAnalyzerV3`, STT (start with `WhisperSTTServiceMLX` on large-v3-turbo), a `BrainProcessor` that calls `POST http://127.0.0.1:8000/api/query/stream` with `answer_style: "spoken"` and the session's `conversation_id`, the speakable-text normaliser, `KokoroTTSService`, then back to the transport. Interruptions are on. **[verify]** all class names and parameters against the installed Pipecat.
- **Acknowledgement:** built from the final transcript without an LLM (the entity from name matching plus intent keywords), for example "Checking Berkshire Hathaway's latest 13F." It plays as soon as the transcript is final and covers the wait.
- **Normaliser:** currency ("$94.0B" to "94 billion dollars"), percentages, dates, quarters ("Q2" to "second quarter"), negatives, and tickers to company names (from the companies table through the backend). Table-driven tests.
- **Parakeet A/B:** a small custom STT service on parakeet-mlx streaming (`transcribe_stream` with `context_size`) **[verify]**. Compare WER and latency on my recordings, keep the winner, and record it in `docs/voice/adr-003-stt.md`.
- **Replay:** `voice/replay.py` feeds WAV files through the same pipeline without WebRTC, for tests and the latency report.
- **Recording:** `training/voice_eval/record.py` walks me through reading the 50 eval questions and saves WAV files locally. Tell me when it is ready.

**Frontend:**

- A mic button and the Pipecat JS WebRTC client (**[verify]** package names). Live transcript, spoken sentences, sources and the fact-check panel.
- The voice server URL comes from `VITE_VOICE_URL`, with CORS on the voice server limited to the app's origin.
- The typed UI stays intact. Add a Playwright test for the mic button with a mocked voice server.

**Voice metrics:**

- `voice/` POSTs per-turn timings to a new `POST /api/metrics/voice`, behind the API key like the other metrics routes.
- They land in a new `voice_turns` table via an Alembic migration (`alembic check` must stay clean). Columns: `request_id`, `end_of_turn_ms`, `stt_ms`, `ack_first_audio_ms`, `answer_first_audio_ms`, `stt_engine`, `tts_engine`, `degraded_reason`, `barge_in`. No transcript text.
- Aggregation adds voice p50 and p95, and the dashboard gets a voice panel.

**Latency budget:** these are p50 targets, timed from VAD's end-of-speech mark; p95 is tracked beside them.

| Stage | Target |
| --- | --- |
| End of turn (VAD 0.2 s plus Smart Turn) | 250 ms |
| Final transcript | 150 ms |
| Acknowledgement, first audio | 150 ms (first audio at 550 ms) |
| Hybrid retrieval | 20 ms |
| SQL generation | 1,200 ms (replace with the Phase 0 measurement) |
| SQL execution | 100 ms |
| First answer sentence | 400 ms |
| Fact check | 50 ms |
| Answer, first audio | 150 ms (answer audio at 2,320 ms) |

**Gate:** my 50 recordings run end to end through `replay.py`, with answers and per-stage timings logged and spoken execution accuracy reported.

### Phase 6: hardening

Each row below is a fault-injection test with fakes, in `voice/tests/` and `backend/tests/`. The timeouts are starting values; tune them from measured p95s.

| Failure | Detected by | Timeout | Fallback | User hears or sees |
| --- | --- | --- | --- | --- |
| No speech after the listening cue | VAD | 8 s | Stop listening | A soft tone; the mic button resets |
| Empty or garbled transcript | Under 2 words, or nothing matches a company or field | 1 s after end of turn | Ask again; show the transcript for a typed fix | "Sorry, could you say that again?" |
| Misheard company | Name matching finds only a near match | None | Confirm before querying | "Did you mean Nvidia?" |
| Model slow to start | No SQL stage completes within the timeout (SSE `stage` events) | 2 s | Holding line, keep waiting | "Still working on that." |
| Model too slow overall | No `result` | 6 s | Stop speaking, finish in text | "That one's taking a while; the answer will be on screen." |
| Backend unreachable | Connection error | 2 s | Text-only error card | "I can't reach the data service right now." |
| SQL fails in the database | Existing repair loop | 1 repair | Explain and show the SQL | "I couldn't build that query." |
| Query returns no rows | Row count 0 | None | Say so plainly | "I found no data for that." |
| Yahoo or SEC slow | Enrichment request | 3 s | Answer from the database only | "Live price unavailable; here's the latest stored figure." |
| A sentence fails the fact check | Verification marks it unsupported | None | Withhold it from speech; show it flagged on screen | The rest of the answer |
| Kokoro fails or stalls | No audio | 500 ms | macOS `say`, then text only | A plainer voice |
| Memory pressure | Free memory under a set floor | None | Refuse to load a second model; log it | Nothing; the dashboard records it |
| User talks over the answer | VAD during playback | Immediate | Cancel playback and pending generation | Silence, then it listens |

**Gate:** every row has a passing test, and the dashboard shows voice p50 and p95 against the targets.

### Phase 7: ship

- Point the backend at the fine-tuned model, rerun every eval, re-measure the latency budget with `replay.py` on my recordings, and regenerate every report.
- README: a "Start here" section at the top (what to look at in 10 minutes), the before/after table (three base models, SFT, SFT+DPO, gpt-oss-120b), the latency table, and links from every number to the report and script that produced it. Update `docs/features.md`, `docs/capabilities.md` and the architecture doc (Mermaid diagram).
- Write `docs/voice/demo-script.md` for a demo video I will record. Finalise the model card, but publish only after I approve.

**Gate:** on a fresh clone, the documented commands reproduce the numbers, and every number links to its script.

### Metrics and gates (all phases)

| Metric | Measured on | Target | Gate |
| --- | --- | --- | --- |
| Execution accuracy, typed | 50 cases, `eval/run.py --sql-only` | 45/50 or better | CI: no more than 1 case below the committed fixture baseline |
| Execution accuracy, spoken | Same 50 after the TTS-to-STT round trip, plus my 50 recordings | Within 3 cases of typed | Reported |
| JSON valid on the first try | Every call, `LLM_STRUCTURED_OUTPUT=prompt` | 99% | CI: 98% |
| Behaviour checks | The 6 cases (the network-free ones in CI) | 6/6 | CI: 6/6 |
| Spoken answers fully supported | Answered cases, heuristic fact check | At least gpt-oss-120b's rate | Phase reports |
| Spoken answer length | Answered cases | p95 of 35 words or fewer | Phase reports |
| SQL-generation latency | 50 cases on this Mac | p95 of 1.5 s or less | Phase reports |
| Tokens per second, time to first token, peak memory | `training/bench/` on this Mac | Reported | Reported |

## 12. Your first actions, now

1. Read: `README.md`, `docs/architecture.md`, `docs/results.md`, `docs/capabilities.md`, `docs/features.md`, `Makefile`, `.github/workflows/ci.yml`, `docker-compose.yml`, `backend/pyproject.toml`, `backend/app/agents/`, `backend/app/rag/`, `backend/app/observability/`, `backend/app/services/`, `backend/app/api/routes/query.py`, `backend/eval/`, `backend/tests/fakes.py`, `backend/tests/factories.py`, `frontend/src/`.
2. Create branch `voice/phase-00-setup`. Then:
   - Save this brief verbatim as `docs/voice/BRIEF.md`.
   - Create `docs/voice/PLAN.md`: a status board with phases 0 to 7, each with its gate, status and report link.
   - Create `CLAUDE.md` at the repo root containing section 3 verbatim, a commands table built from the Makefile (including the targets this brief adds: `bench-local`, `train-data`, `train-sft`, `train-dpo`, `model-export`, `model-serve`, `eval-model`, `voice-dev`, `voice-replay`, `voice-test`, each marked "planned" until it exists), and pointers to `docs/voice/BRIEF.md` and `docs/voice/PLAN.md`.
   - Add `.gitignore` entries for `training/data/out/`, `training/data/recordings/`, `training/runs/` and `models/`.
   - Commit.
3. Show me the diff, then the plan for Phase 0 (files, tests, commands, which [verify] items you will check first and how). Wait for my OK.

## 13. Resume prompt for later sessions

When I start a new session, I will say: "Read CLAUDE.md, docs/voice/BRIEF.md and docs/voice/PLAN.md. Tell me in one paragraph where we are, then plan the next unchecked item in PLAN.md and wait for my OK."

## 14. References

- mlx-lm-lora (DPO, data format, flags, memory table): https://github.com/Goekdeniz-Guelmez/mlx-lm-lora
- mlx-tune docs (GGUF export from quantized weights not supported): https://arahim3.github.io/mlx-tune/llm.html
- Docker on macOS, no Metal passthrough: https://www.docker.com/blog/docker-model-runner-vllm-metal-macos/
- Local Pipecat voice agent on macOS: https://github.com/kwindla/macos-local-voice-agents
- parakeet-mlx: https://pypi.org/project/parakeet-mlx/
- Pipecat docs: https://docs.pipecat.ai/server/services/transport/small-webrtc, https://docs.pipecat.ai/server/utilities/smart-turn, https://docs.pipecat.ai/server/services/stt/whisper, https://docs.pipecat.ai/server/services/tts/kokoro
- Smart Turn: https://github.com/pipecat-ai/smart-turn
- Kokoro-82M: https://huggingface.co/hexgrad/Kokoro-82M
- Qwen2.5-Coder licences by size: https://qwenlm.github.io/blog/qwen2.5-coder-family
- Qwen3.5 small models: https://artificialanalysis.ai/articles/qwen3-5-small-models
- LM Studio structured output: https://www.lmstudio.ai/docs/developer/openai-compat/structured-output

