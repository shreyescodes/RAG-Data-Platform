"""Start a native model server, wait until it answers, stop it and read its peak memory.

Two servers are supported: `mlx_lm.server` (MLX weights) and llama.cpp's
`llama-server` (GGUF). Both listen on loopback only. On macOS the server runs
under `/usr/bin/time -l`, which reports the process's peak memory footprint,
the figure that includes Metal (GPU) allocations in unified memory.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import IO, Literal, Protocol, Self

import httpx

from bench.candidates import Candidate

HOST = "127.0.0.1"
# 8080 is the frontend's port in docker-compose.yml.
DEFAULT_PORT = 8091
_PEAK_FOOTPRINT = re.compile(r"^\s*(\d+)\s+peak memory footprint\s*$", re.MULTILINE)
_LOG_TAIL_CHARS = 2_000

ServerKind = Literal["mlx_lm", "llama_cpp"]
SERVER_KINDS: tuple[ServerKind, ...] = ("mlx_lm", "llama_cpp")


class ServerFailed(RuntimeError):
    """The server exited or never became ready."""


@dataclass(frozen=True)
class ServerSpec:
    kind: ServerKind
    command: tuple[str, ...]
    cwd: Path
    port: int
    # The model name requests must carry; LLM_MODEL is set to it.
    model_name: str

    @property
    def base_url(self) -> str:
        return f"http://{HOST}:{self.port}/v1"


def _no_thinking(candidate: Candidate) -> str | None:
    return json.dumps({"enable_thinking": False}) if candidate.has_thinking else None


def mlx_spec(candidate: Candidate, models_dir: Path, port: int = DEFAULT_PORT) -> ServerSpec:
    """mlx_lm.server loads whatever a request's "model" names, so the server runs
    from `models_dir` with a relative name that requests repeat exactly."""
    name = candidate.mlx_dir(models_dir).name
    command = [sys.executable, "-m", "mlx_lm", "server", "--model", name]
    command += ["--host", HOST, "--port", str(port)]
    if template_args := _no_thinking(candidate):
        command += ["--chat-template-args", template_args]
    return ServerSpec("mlx_lm", tuple(command), cwd=models_dir, port=port, model_name=name)


def llama_spec(candidate: Candidate, gguf: Path, port: int = DEFAULT_PORT) -> ServerSpec:
    command = ["llama-server", "--model", str(gguf), "--alias", candidate.key]
    command += ["--host", HOST, "--port", str(port)]
    # All layers on the GPU, one request at a time, and the model's own chat template.
    command += ["--n-gpu-layers", "999", "--parallel", "1", "--ctx-size", "8192", "--jinja"]
    if template_args := _no_thinking(candidate):
        command += ["--chat-template-kwargs", template_args]
    return ServerSpec(
        "llama_cpp", tuple(command), cwd=gguf.parent, port=port, model_name=candidate.key
    )


class ServerHandle(Protocol):
    """What the runner needs from a running server (ManagedServer, or a test fake)."""

    def __enter__(self) -> Self: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...

    def wait_ready(self) -> float: ...

    def peak_memory_bytes(self) -> int | None: ...


def peak_footprint_bytes(log: str) -> int | None:
    """The peak memory footprint `/usr/bin/time -l` printed, if it did."""
    matches = _PEAK_FOOTPRINT.findall(log)
    return int(matches[-1]) if matches else None


class ManagedServer:
    """A server process for the length of a `with` block."""

    def __init__(
        self,
        spec: ServerSpec,
        log_path: Path,
        *,
        measure_memory: bool = sys.platform == "darwin",
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.spec = spec
        self.log_path = log_path
        self._measure = measure_memory
        self._clock = clock
        self._sleep = sleep
        self._process: subprocess.Popen[bytes] | None = None
        self._log: IO[bytes] | None = None

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()

    def start(self) -> None:
        command = list(self.spec.command)
        if self._measure:
            command = ["/usr/bin/time", "-l", *command]
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = self.log_path.open("wb")
        # Its own process group, so a signal reaches the server under `time` too.
        self._process = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            command,
            cwd=self.spec.cwd,
            stdout=self._log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    def wait_ready(self, timeout_s: float = 300.0) -> float:
        """Block until GET /v1/models answers 200; returns the seconds it took."""
        process = self._require_process()
        started = self._clock()
        while True:
            if process.poll() is not None:
                raise ServerFailed(f"server exited with {process.returncode}:\n{self.log_tail()}")
            try:
                if httpx.get(f"{self.spec.base_url}/models", timeout=2.0).status_code == 200:
                    return self._clock() - started
            except httpx.HTTPError:
                pass
            if self._clock() - started > timeout_s:
                raise ServerFailed(f"not ready after {timeout_s:.0f}s:\n{self.log_tail()}")
            self._sleep(0.5)

    def stop(self, timeout_s: float = 30.0) -> None:
        process = self._process
        if process is None:
            return
        if process.poll() is None:
            # SIGINT, not SIGTERM: `time` ignores SIGINT, so it outlives the
            # server and prints the memory report.
            os.killpg(process.pid, signal.SIGINT)
            try:
                process.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        if self._log is not None:
            self._log.close()
            self._log = None
        self._process = None

    def log_text(self) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def log_tail(self) -> str:
        return self.log_text()[-_LOG_TAIL_CHARS:]

    def peak_memory_bytes(self) -> int | None:
        return peak_footprint_bytes(self.log_text())

    def _require_process(self) -> subprocess.Popen[bytes]:
        if self._process is None:
            raise ServerFailed("server not started")
        return self._process
