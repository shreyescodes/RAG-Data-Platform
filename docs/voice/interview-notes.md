# Interview notes: voice build

Design questions each phase answers, with short answers. Numbers live in the
linked reports, not here.

## Phase 0: baseline three base models

**Why convert the models yourself instead of downloading ready-made 4-bit builds?**
Provenance. The ready-made Qwen3.5 MLX builds were made with a development branch
of another tool, carried unused vision weights, and one listed the pretrained base
model instead of the chat model. `bench/prepare.py` downloads Qwen's own weights at
a pinned commit and quantises all three the same way (4-bit, group size 64), and
writes a `provenance.json` beside each. Anyone can rebuild the exact files.

**How do you measure peak memory on Apple Silicon, where the GPU shares RAM?**
Resident set size misses Metal allocations. The server runs under `/usr/bin/time -l`,
which reports the process's peak memory footprint, and that includes GPU buffers in
unified memory. The server is stopped with SIGINT, not SIGTERM: `time` ignores
SIGINT, so it outlives the server and prints the report.

**Why does the prefill rate ignore requests that mostly hit the prompt cache?**
Model servers cache the shared prefix (the system prompt and schema). A request with
10 uncached tokens and a 100 ms first token gives a meaningless "100 tokens per
second". The micro-benchmark only rates prefill on requests with at least 256
uncached tokens, and the warm-up uses an unrelated prompt so the first measured
prompt is not already cached. Time to first token is reported as measured, with the
cache on, because that is what a user waits for.

**The GGUF export failed. What was wrong?**
A dependency split. `mlx_lm fuse` re-saves the tokenizer with transformers 5, which
writes extra special tokens as a list. llama.cpp's converter pins transformers 4.57,
which expects a dict, and crashed. LoRA never changes the tokenizer, so the export
copies the base model's original tokenizer files back before converting. The
converter runs in its own throwaway uv environment built from llama.cpp's own
requirements file, so its old pins never touch the training project.

**How do you stop a reasoning model's "thinking" from blowing the voice budget?**
Qwen3.5's chat template takes `enable_thinking`. The server gets
`{"enable_thinking": false}`, which renders an empty `<think></think>` block. This
is verified twice: `bench/checks.py` checks the rendered prompt and the output, and
the micro-benchmark counts any reasoning text the server streams back, which must
be zero.
