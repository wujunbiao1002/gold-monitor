"""后台服务控制：python -m app.service_control status|stop

监控进程通过 SQLite 同目录下的 .lock 文件记录 PID；停止时写入 .stop 请求文件，
监控进程检测到后正常退出（关闭小窗口、释放锁）。超时未退出才强制结束进程树。
"""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from app.config import settings


def lock_path() -> Path:
    return settings.sqlite_path.with_suffix(".lock")


def stop_request_path() -> Path:
    return settings.sqlite_path.with_suffix(".stop")


def refresh_request_path() -> Path:
    """小窗口点击刷新时写入；监控进程立即取一次报价，完成后删除该文件。"""
    return settings.sqlite_path.with_suffix(".refresh")


def read_lock_pid(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def is_process_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        process_query_limited_information = 0x1000
        still_active = 259
        error_access_denied = 5
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            # 无权限查询说明进程存在；其余错误视为进程不存在。
            return ctypes.get_last_error() == error_access_denied
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return True
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def running_pid(lock: Path) -> int | None:
    pid = read_lock_pid(lock)
    return pid if pid is not None and is_process_running(pid) else None


def force_kill(pid: int) -> None:
    if sys.platform == "win32":
        # /T 一并结束桌面小窗口子进程。
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        import signal

        os.kill(pid, signal.SIGKILL)


def stop_service(
    lock: Path,
    stop_request: Path,
    timeout_seconds: float = 60,
    poll_seconds: float = 0.5,
) -> str:
    pid = running_pid(lock)
    if pid is None:
        lock.unlink(missing_ok=True)  # 清理异常退出遗留的锁
        stop_request.unlink(missing_ok=True)
        return "not_running"

    stop_request.parent.mkdir(parents=True, exist_ok=True)
    stop_request.write_text(str(pid), encoding="utf-8")
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not is_process_running(pid):
            stop_request.unlink(missing_ok=True)
            return "stopped"
        time.sleep(poll_seconds)

    force_kill(pid)
    lock.unlink(missing_ok=True)
    stop_request.unlink(missing_ok=True)
    return "killed"


def wait_until_running(lock: Path, wait_seconds: float, settle_seconds: float = 2) -> int | None:
    """等待进程出现，并确认稳定运行一小段时间（排除启动即退出）。"""
    deadline = time.monotonic() + wait_seconds
    while True:
        pid = running_pid(lock)
        if pid is not None:
            time.sleep(settle_seconds)
            return running_pid(lock)
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="积存金监控后台服务控制")
    subparsers = parser.add_subparsers(dest="command", required=True)
    status_parser = subparsers.add_parser("status", help="查看是否在运行")
    status_parser.add_argument("--wait", type=float, default=0, help="最多等待启动的秒数")
    stop_parser = subparsers.add_parser("stop", help="停止后台服务")
    stop_parser.add_argument("--timeout", type=float, default=60, help="等待正常退出的秒数")
    args = parser.parse_args(argv)

    if args.command == "status":
        pid = wait_until_running(lock_path(), args.wait) if args.wait > 0 else running_pid(lock_path())
        if pid is None:
            print("积存金监控未运行")
            return 1
        print(f"积存金监控正在后台运行（PID {pid}）")
        return 0

    print("正在停止积存金监控...")
    result = stop_service(lock_path(), stop_request_path(), args.timeout)
    print(
        {
            "not_running": "积存金监控未运行",
            "stopped": "积存金监控已停止",
            "killed": "积存金监控未在超时内退出，已强制结束",
        }[result]
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
