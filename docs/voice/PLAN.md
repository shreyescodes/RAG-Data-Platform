# Voice build: status board

The spec is [BRIEF.md](BRIEF.md). Every phase runs on the branch
`voice-finetune-build` and ends with a report in this folder. Phases 0 and
5 are independent; Phase 0 goes first.

| Phase | Goal | Gate | Status | Report |
| --- | --- | --- | --- | --- |
| 0 | Baseline three base models on this Mac | Report published for all three models (median of 3 runs); broken links resolve; one base model picked | In progress (setup done) | `phase-00-report.md`, not written yet |
| 1 | Training data | Decontamination reports 0 overlaps; every SQL label executes; every set within its target range | Not started | `phase-01-report.md`, not written yet |
| 2 | SFT with LoRA | Beats the base on typed and spoken execution accuracy; first-try JSON validity in `prompt` mode 99% or higher; behaviour checks 6/6 | Not started | `phase-02-report.md`, not written yet |
| 3 | DPO with execution feedback | At least as good as SFT on typed accuracy and fully supported spoken answers; behaviour checks 6/6; answer length does not grow | Not started | `phase-03-report.md`, not written yet |
| 4 | Serve, export and the CI gate | One `model-eval` run on the base model fails and one on the fine-tuned model passes | Not started | `phase-04-report.md`, not written yet |
| 5 | Voice loop | 50 recordings run end to end through `replay.py`, with answers, per-stage timings and spoken execution accuracy | Not started | `phase-05-report.md`, not written yet |
| 6 | Hardening | Every failure row has a passing test; the dashboard shows voice p50 and p95 against the targets | Not started | `phase-06-report.md`, not written yet |
| 7 | Ship | On a fresh clone, the documented commands reproduce the numbers, and every number links to its script | Not started | `phase-07-report.md`, not written yet |
| 8 | Agentic analyst mode (typed questions only) | On the same cases plus a new multi-step set, agent and pipeline are compared on accuracy, latency, tokens and cost; the router's choice is justified by those numbers; no regression on the 50 cases | Not started | `phase-08-report.md`, not written yet |

## Phase 0: baseline three base models

- [x] Save the brief as `docs/voice/BRIEF.md`
- [x] Create this status board
- [x] Create `CLAUDE.md` with the standing orders and commands
- [x] Ignore generated data, recordings, training runs and model weights
- [ ] Check the [verify] items for each candidate: text-only load in mlx-lm, training under mlx-lm and mlx-lm-lora, GGUF conversion and llama.cpp run
- [ ] Choose the model server (`docs/voice/adr-001-model-server.md`)
- [ ] Build the runner in `training/bench/`
- [ ] Build the micro-benchmark (time to first token, prompt and decode tokens per second, peak memory)
- [ ] Build the aggregator (`docs/evaluation-local-llm.md` and `.json`)
- [ ] Run the benchmarks, median of 3 runs per model
- [ ] Pick the base model (`docs/voice/adr-002-base-model.md`)
- [ ] Write the phase report, update this board, add interview notes

## Phase 1: training data

- [ ] `templates.py`, `paraphrase.py`, `freeform.py`, `refusals.py`, `answers.py`, `voice_noise.py`
- [ ] `decontaminate.py` and `split.py`
- [ ] Data card `docs/voice/data.md` and a 50-row sample
- [ ] Phase report, board, interview notes

## Phase 2: SFT with LoRA

- [ ] Train one adapter on both tasks; score dev accuracy and JSON validity per checkpoint
- [ ] Fuse, serve and run the typed, spoken and behaviour cases
- [ ] Phase report, board, interview notes

## Phase 3: DPO with execution feedback

- [ ] Build SQL pairs and answer pairs
- [ ] Train DPO; log preference margin and dev accuracy per checkpoint
- [ ] Phase report, board, interview notes

## Phase 4: serve, export and the CI gate

- [ ] `make model-serve` and the `.env.example` entry
- [ ] GGUF export to Q4_K_M
- [ ] Draft the model card (publish only after approval)
- [ ] `model-eval` CI job, fixture database and `docs/voice/model-baseline.json`
- [ ] Phase report with links to one failing and one passing run, board, interview notes

## Phase 5: voice loop

- [ ] Backend: `answer_style`, spoken analysis, sentence-level fact check, `sentence` SSE event
- [ ] `voice/` Pipecat app, acknowledgement and normaliser
- [ ] Parakeet A/B (`docs/voice/adr-003-stt.md`)
- [ ] `voice/replay.py` and `training/voice_eval/record.py`
- [ ] Frontend mic button and WebRTC client, with a Playwright test
- [ ] Voice metrics: `POST /api/metrics/voice`, `voice_turns` table, dashboard panel
- [ ] Phase report, board, interview notes

## Phase 6: hardening

- [ ] One fault-injection test per failure row in the brief
- [ ] Voice p50 and p95 against the targets on the dashboard
- [ ] Phase report, board, interview notes

## Phase 7: ship

- [ ] Point the backend at the fine-tuned model; rerun every eval and the latency budget; regenerate every report
- [ ] README "Start here", before/after table, latency table; update features, capabilities and architecture docs
- [ ] `docs/voice/demo-script.md` and the final model card (publish only after approval)
- [ ] Phase report, board, interview notes

## Phase 8: agentic analyst mode

Added after the brief, on request. Typed questions only: a multi-step loop does
not fit the voice latency budget.

- [ ] Tools over existing code: `search_schema`, `run_sql` (sqlglot validator, read-only, row cap), `get_quote`, `get_filings`, `check_claim`
- [ ] Bounded tool-calling loop: at most 6 steps, a token budget, every step in the trace, final answer through the fact check
- [ ] Self-correcting fact check: a flagged claim triggers a verifying query, then the claim is fixed or dropped
- [ ] Router: simple questions keep the fixed pipeline, multi-step questions go to the agent
- [ ] A multi-step question set (about 10 cases), kept out of training data like the eval set
- [ ] Agent vs pipeline report: accuracy, latency, tokens and cost on both question sets
- [ ] Phase report, board, interview notes

