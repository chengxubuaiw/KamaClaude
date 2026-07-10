from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

from kama_claude.core.config import KamaConfig
from kama_claude.core.transport.socket_client import IpcError, SocketClient

_PID_FILE = Path.home() / ".kama" / "kama-core.pid"
_STARTUP_TIMEOUT_S = 3.0
_SHUTDOWN_TIMEOUT_S = 5.0


# 尝试连接 daemon，成功则正常返回，失败则抛出 ConnectionRefusedError/OSError
async def _ping_check(config: KamaConfig) -> None:
    _r, w = await asyncio.open_connection(config.host, config.port)
    w.close()
    await w.wait_closed()


async def _wait_until_running(
    config: KamaConfig,
    timeout_s: float,
    proc: subprocess.Popen[bytes] | None = None,
) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"core exited early with code {proc.returncode}")
        try:
            await _ping_check(config)
            return
        except (ConnectionRefusedError, OSError):
            await asyncio.sleep(0.05)
    raise TimeoutError(f"core did not start within {timeout_s:.1f} seconds")


async def _wait_until_stopped(config: KamaConfig, timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            await _ping_check(config)
        except (ConnectionRefusedError, OSError):
            return
        await asyncio.sleep(0.05)
    raise TimeoutError(f"core did not stop within {timeout_s:.1f} seconds")


async def _request_shutdown(config: KamaConfig) -> None:
    client = SocketClient(config.host, config.port)
    await client.connect()
    loop_task = asyncio.create_task(client.run_event_loop())
    try:
        await asyncio.wait_for(client.send_command("core.shutdown", {}), timeout=2.0)
    finally:
        await client.close()
        try:
            await asyncio.wait_for(loop_task, timeout=1.0)
        except TimeoutError:
            loop_task.cancel()
            await asyncio.gather(loop_task, return_exceptions=True)


# 读取 PID 文件并确认进程存活，进程已消失则删除文件并返回 None
def _running_pid() -> int | None:
    if not _PID_FILE.exists():
        return None
    try:
        pid = int(_PID_FILE.read_text().strip())
        os.kill(pid, 0)
        return pid
    except (ValueError, ProcessLookupError, PermissionError):
        _PID_FILE.unlink(missing_ok=True)
        return None


# 打印 daemon 当前状态（running / not running）
def cmd_core_status(config: KamaConfig) -> None:
    try:
        asyncio.run(_ping_check(config))
        print(f"running  ({config.host}:{config.port})")
    except (ConnectionRefusedError, OSError):
        print("not running")


# 在后台启动 daemon，若已在运行则提示并退出
def cmd_core_start(config: KamaConfig) -> None:
    try:
        asyncio.run(_ping_check(config))
        print(f"already running  ({config.host}:{config.port})")
        return
    except (ConnectionRefusedError, OSError):
        pass

    proc = subprocess.Popen(
        [sys.executable, "-m", "kama_claude.core"],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        asyncio.run(_wait_until_running(config, _STARTUP_TIMEOUT_S, proc=proc))
    except (RuntimeError, TimeoutError) as exc:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        print(f"error: failed to start core ({exc})", file=sys.stderr)
        sys.exit(1)

    _PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    _PID_FILE.write_text(str(proc.pid))
    print(f"started  pid={proc.pid}  ({config.host}:{config.port})")


# 向 daemon 发送 SIGTERM 停止进程，若未运行则提示
def cmd_core_stop(config: KamaConfig) -> None:
    pid = _running_pid()
    try:
        asyncio.run(_request_shutdown(config))
        asyncio.run(_wait_until_stopped(config, _SHUTDOWN_TIMEOUT_S))
    except (ConnectionRefusedError, OSError):
        if pid is None:
            print("not running")
            return
        _PID_FILE.unlink(missing_ok=True)
        print("not running")
        return
    except (IpcError, TimeoutError) as exc:
        print(f"error: failed to stop core ({exc})", file=sys.stderr)
        sys.exit(1)

    _PID_FILE.unlink(missing_ok=True)
    if pid is None:
        print(f"stopped  ({config.host}:{config.port})")
    else:
        print(f"stopped  pid={pid}  ({config.host}:{config.port})")
