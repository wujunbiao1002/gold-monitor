import os
import threading

import pytest

from app import service_control
from app.main import SingleInstanceLock, watch_stop_request
from app.service_control import is_process_running, running_pid, stop_service

DEAD_PID = 999_999_999


def test_current_process_is_running_and_missing_pid_is_not() -> None:
    assert is_process_running(os.getpid())
    assert not is_process_running(DEAD_PID)


def test_stop_when_not_running_cleans_stale_files(tmp_path) -> None:
    lock = tmp_path / "monitor.lock"
    stop_request = tmp_path / "monitor.stop"
    lock.write_text(str(DEAD_PID), encoding="utf-8")
    stop_request.write_text("1", encoding="utf-8")

    assert stop_service(lock, stop_request) == "not_running"
    assert not lock.exists()
    assert not stop_request.exists()


def test_stop_writes_request_and_waits_for_exit(tmp_path, monkeypatch) -> None:
    lock = tmp_path / "monitor.lock"
    stop_request = tmp_path / "monitor.stop"
    lock.write_text("4242", encoding="utf-8")
    seen_requests: list[bool] = []

    def fake_running(pid: int) -> bool:
        # 停止请求写入后，模拟监控进程退出。
        seen_requests.append(stop_request.exists())
        return not stop_request.exists()

    monkeypatch.setattr(service_control, "is_process_running", fake_running)

    assert stop_service(lock, stop_request, timeout_seconds=1, poll_seconds=0.01) == "stopped"
    assert seen_requests == [False, True]
    assert not stop_request.exists()


def test_stop_force_kills_after_timeout(tmp_path, monkeypatch) -> None:
    lock = tmp_path / "monitor.lock"
    stop_request = tmp_path / "monitor.stop"
    lock.write_text("4242", encoding="utf-8")
    killed: list[int] = []
    monkeypatch.setattr(service_control, "is_process_running", lambda _pid: True)
    monkeypatch.setattr(service_control, "force_kill", killed.append)

    assert stop_service(lock, stop_request, timeout_seconds=0.05, poll_seconds=0.01) == "killed"
    assert killed == [4242]
    assert not lock.exists()


def test_lock_replaces_stale_lock_but_rejects_live_one(tmp_path) -> None:
    path = tmp_path / "monitor.lock"
    path.write_text(str(DEAD_PID), encoding="utf-8")
    lock = SingleInstanceLock(path)
    lock.acquire()
    assert running_pid(path) == os.getpid()

    with pytest.raises(RuntimeError):
        SingleInstanceLock(path).acquire()
    lock.release()
    assert not path.exists()


def test_refresh_request_wakes_monitor_early(tmp_path) -> None:
    import time

    from app.main import wait_for_next_tick

    refresh_request = tmp_path / "monitor.refresh"
    stop_event = threading.Event()

    started = time.monotonic()
    wait_for_next_tick(stop_event, refresh_request, 0.2, check_seconds=0.01)
    assert time.monotonic() - started >= 0.2  # 没有请求时等满间隔

    refresh_request.write_text("1", encoding="utf-8")
    started = time.monotonic()
    wait_for_next_tick(stop_event, refresh_request, 30, check_seconds=0.01)
    assert time.monotonic() - started < 1  # 有刷新请求时立即返回


def test_stop_request_file_sets_stop_event(tmp_path) -> None:
    stop_request = tmp_path / "monitor.stop"
    stop_event = threading.Event()
    watcher = threading.Thread(
        target=watch_stop_request,
        args=(stop_request, stop_event, 0.01),
        daemon=True,
    )
    watcher.start()
    stop_request.write_text("1", encoding="utf-8")

    assert stop_event.wait(2)
    watcher.join(1)
