from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

from kama_claude.cli.commands import core as core_commands
from kama_claude.core.config import KamaConfig


def _daemon_env(port: int) -> dict[str, str]:
    env = os.environ.copy()
    env["KAMA_PORT"] = str(port)
    env["KAMA_LOG_FILE"] = ""
    env["KAMA_LOG_LEVEL"] = "WARNING"
    env["KAMA_TRACE_ENABLED"] = "0"
    return env


def _is_running(config: KamaConfig) -> bool:
    try:
        asyncio.run(core_commands._ping_check(config))
        return True
    except (ConnectionRefusedError, OSError):
        return False


def test_cmd_core_stop_stops_foreground_daemon_without_pid(
    free_port: int,
    monkeypatch,
    tmp_path: Path,
) -> None:
    config = KamaConfig(port=free_port)
    monkeypatch.setattr(core_commands, "_PID_FILE", tmp_path / "kama-core.pid")

    proc = subprocess.Popen([sys.executable, "-m", "kama_claude.core"], env=_daemon_env(free_port))
    try:
        asyncio.run(core_commands._wait_until_running(config, 3.0, proc=proc))
        core_commands.cmd_core_stop(config)
        proc.wait(timeout=5.0)
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=5.0)


def test_cmd_core_start_and_stop_roundtrip(
    free_port: int,
    monkeypatch,
    tmp_path: Path,
) -> None:
    config = KamaConfig(port=free_port)
    monkeypatch.setattr(core_commands, "_PID_FILE", tmp_path / "kama-core.pid")
    monkeypatch.setenv("KAMA_PORT", str(free_port))
    monkeypatch.setenv("KAMA_LOG_FILE", "")
    monkeypatch.setenv("KAMA_LOG_LEVEL", "WARNING")
    monkeypatch.setenv("KAMA_TRACE_ENABLED", "0")

    try:
        core_commands.cmd_core_start(config)
        assert core_commands._PID_FILE.exists()
        asyncio.run(core_commands._ping_check(config))

        core_commands.cmd_core_stop(config)
        assert not core_commands._PID_FILE.exists()
        assert not _is_running(config)
    finally:
        if _is_running(config):
            core_commands.cmd_core_stop(config)
