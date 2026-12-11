"""Facts every benchmark report records: machine, power, commit and tool versions."""

from __future__ import annotations

import importlib.metadata
import platform
import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from typing import Any

from bench.candidates import REPO_ROOT

Run = Callable[[Sequence[str]], str]


def _run(command: Sequence[str]) -> str:
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argv, no shell
            list(command), capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (completed.stdout + completed.stderr).strip()


def _field(text: str, label: str) -> str | None:
    match = re.search(rf"^\s*{re.escape(label)}:\s*(.+)$", text, re.MULTILINE)
    return match.group(1).strip() if match else None


def machine(run: Run = _run) -> dict[str, Any]:
    hardware = run(["system_profiler", "SPHardwareDataType"])
    displays = run(["system_profiler", "SPDisplaysDataType"])
    return {
        "model": _field(hardware, "Model Name"),
        "chip": _field(hardware, "Chip"),
        "cpu_cores": _field(hardware, "Total Number of Cores"),
        "gpu_cores": _field(displays, "Total Number of Cores"),
        "memory": _field(hardware, "Memory"),
        "os": f"macOS {run(['sw_vers', '-productVersion'])}"
        if platform.system() == "Darwin"
        else platform.platform(),
    }


def on_battery(run: Run = _run) -> bool:
    """True when a Mac is running on battery (benchmarks must run plugged in)."""
    lines = run(["pmset", "-g", "batt"]).splitlines()
    return bool(lines) and "Battery Power" in lines[0]


def commit(run: Run = _run) -> dict[str, Any]:
    root = str(REPO_ROOT)
    sha = run(["git", "-C", root, "rev-parse", "HEAD"])
    dirty = bool(run(["git", "-C", root, "status", "--porcelain", "--untracked-files=no"]))
    return {"sha": sha, "dirty": dirty}


def _package(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def llama_cpp_version(run: Run = _run) -> str | None:
    if shutil.which("llama-server") is None:
        return None
    match = re.search(r"version:\s*(.+)", run(["llama-server", "--version"]))
    return match.group(1).strip() if match else None


def tools(run: Run = _run) -> dict[str, Any]:
    return {
        "mlx": _package("mlx"),
        "mlx_lm": _package("mlx-lm"),
        "mlx_lm_lora": _package("mlx-lm-lora"),
        "llama_cpp": llama_cpp_version(run),
    }
