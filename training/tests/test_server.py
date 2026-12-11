from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import pytest

from bench import server
from bench.candidates import CANDIDATES, get
from bench.server import ManagedServer, ServerFailed, ServerSpec

CODER = get("qwen2.5-coder-1.5b")
QWEN35 = get("qwen3.5-2b")

# A stand-in model server: answers GET /v1/models with 200.
FAKE_SERVER = """
import http.server, sys
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/v1/models" else 404)
        self.end_headers()
        self.wfile.write(b'{"data": []}')
    def log_message(self, *args):
        pass
print("ready", flush=True)
try:
    http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
except KeyboardInterrupt:
    print("stopped cleanly", flush=True)
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def _spec(tmp_path: Path, script: str, port: int) -> ServerSpec:
    command = (sys.executable, "-c", script, str(port))
    return ServerSpec("mlx_lm", command, cwd=tmp_path, port=port, model_name="m")


def test_mlx_spec_turns_thinking_off_only_where_the_template_has_it(tmp_path: Path) -> None:
    coder = server.mlx_spec(CODER, tmp_path, port=9001)
    qwen = server.mlx_spec(QWEN35, tmp_path, port=9001)

    assert "--chat-template-args" not in coder.command
    args = qwen.command[qwen.command.index("--chat-template-args") + 1]
    assert json.loads(args) == {"enable_thinking": False}
    # Runs from the models folder with a relative name the requests repeat.
    assert qwen.cwd == tmp_path
    assert qwen.model_name == QWEN35.mlx_dir(tmp_path).name
    assert qwen.command[qwen.command.index("--model") + 1] == qwen.model_name
    assert qwen.command[qwen.command.index("--host") + 1] == "127.0.0.1"
    assert qwen.base_url == "http://127.0.0.1:9001/v1"


def test_llama_spec_offloads_every_layer_and_uses_the_chat_template(tmp_path: Path) -> None:
    gguf = tmp_path / "model.gguf"
    spec = server.llama_spec(QWEN35, gguf, port=9002)

    assert spec.kind == "llama_cpp"
    assert spec.command[spec.command.index("--model") + 1] == str(gguf)
    assert spec.model_name == QWEN35.key
    assert "--jinja" in spec.command
    assert spec.command[spec.command.index("--n-gpu-layers") + 1] == "999"
    assert "--chat-template-kwargs" in spec.command
    assert "--chat-template-kwargs" not in server.llama_spec(CODER, gguf).command


def test_peak_footprint_is_read_from_the_time_report() -> None:
    log = (
        "server log\n   208666624  maximum resident set size\n   205062696  peak memory footprint\n"
    )
    assert server.peak_footprint_bytes(log) == 205_062_696
    assert server.peak_footprint_bytes("no report") is None


def test_managed_server_starts_waits_and_stops_cleanly(tmp_path: Path) -> None:
    port = _free_port()
    log = tmp_path / "logs" / "server.log"

    with ManagedServer(_spec(tmp_path, FAKE_SERVER, port), log, measure_memory=False) as srv:
        assert srv.wait_ready(timeout_s=30) >= 0

    assert "stopped cleanly" in log.read_text()  # SIGINT, so the server shut down itself
    srv.stop()  # stopping twice is harmless


def test_a_server_that_exits_early_fails_with_its_log(tmp_path: Path) -> None:
    script = "import sys; print('boom: no model'); sys.exit(3)"
    managed = ManagedServer(
        _spec(tmp_path, script, _free_port()), tmp_path / "s.log", measure_memory=False
    )
    with managed, pytest.raises(ServerFailed, match="boom: no model"):
        managed.wait_ready(timeout_s=30)


def test_a_server_that_never_answers_times_out(tmp_path: Path) -> None:
    ticks = iter(range(100))
    script = "import time; time.sleep(60)"
    managed = ManagedServer(
        _spec(tmp_path, script, _free_port()),
        tmp_path / "s.log",
        measure_memory=False,
        clock=lambda: float(next(ticks)),
        sleep=lambda _: None,
    )
    with managed, pytest.raises(ServerFailed, match="not ready after 5s"):
        managed.wait_ready(timeout_s=5)


def test_wait_ready_needs_a_started_server(tmp_path: Path) -> None:
    managed = ManagedServer(_spec(tmp_path, "", _free_port()), tmp_path / "s.log")
    with pytest.raises(ServerFailed, match="not started"):
        managed.wait_ready()


def test_every_candidate_has_a_server_spec(tmp_path: Path) -> None:
    for candidate in CANDIDATES:
        assert server.mlx_spec(candidate, tmp_path).model_name.endswith("4bit")
