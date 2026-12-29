"""Independent backup polling with real temporary archives and an in-memory test vault."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from threading import Event

import pytest
from test_backup import PHRASE, MemoryVault
from test_workflow_gateway import Workflow

from shiwen import backup, worker
from shiwen.backup import schedule


@pytest.fixture
def scheduled(tmp_path, monkeypatch):
    vault = MemoryVault()
    monkeypatch.setattr(schedule, "_backend", lambda: vault)
    flow = Workflow(tmp_path / "test.sqlite")
    target = tmp_path / "scheduled"
    with closing(flow.db.connect()) as db:
        backup.configure_backup(db, target, PHRASE)
    try:
        yield flow, target
    finally:
        flow.worker.shutdown()


def test_stalled_archive_allows_extraction_and_shutdown_prevents_publication(scheduled, monkeypatch):
    flow, directory = scheduled
    staged, processed = Event(), Event()
    actual_stage = schedule.stage
    process = flow.worker._process

    @contextmanager
    def hold(*args, **kwargs):
        with actual_stage(*args, **kwargs) as archive:
            staged.set()
            if not flow.worker.stop.wait(12):
                raise RuntimeError("test did not stop")
            yield archive

    def mark(task):
        process(task)
        if task["kind"] == "generate":
            processed.set()

    monkeypatch.setattr(schedule, "stage", hold)
    monkeypatch.setattr(flow.worker, "_process", mark)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _: flow.worker.start(), range(8)))
    assert staged.wait(10)
    assert len(list(directory.iterdir())) == 1 and not list(directory.glob("*.swb"))
    with closing(flow.db.connect()) as db:
        assert backup.get_backup_status(db, now=flow.now)["running"]
    flow.collect()
    flow.worker.wake.set()
    assert processed.wait(5)
    assert flow.job()["state"] == "done" and len(flow.calls) == 1
    flow.worker.shutdown()
    assert not flow.worker._thread.is_alive() and not flow.worker._backup_thread.is_alive()
    assert not list(directory.iterdir())
    with closing(flow.db.connect()) as db:
        status = backup.get_backup_status(db, now=flow.now)
        assert not status["running"] and status["last_success"] is None


def test_two_services_use_the_database_lease_for_one_valid_publication(scheduled, monkeypatch):
    flow, directory = scheduled
    peer = worker.Pipeline(flow.db, flow.gateway, lambda: flow.now)
    staged, release, observed, written = Event(), Event(), Event(), Event()
    actual_stage = schedule.stage
    check = backup.run_scheduled_backup
    outputs = []

    @contextmanager
    def hold(*args, **kwargs):
        with actual_stage(*args, **kwargs) as archive:
            outputs.append(archive[0])
            staged.set()
            if not release.wait(10):
                raise RuntimeError("test did not resume")
            yield archive

    def measure(db, *, now, stopping):
        assert not db.in_transaction
        result = check(db, now=now, stopping=stopping)
        if result["running"]:
            observed.set()
        if result["status"] == "ok":
            written.set()
        return result

    monkeypatch.setattr(schedule, "stage", hold)
    monkeypatch.setattr(backup, "run_scheduled_backup", measure)
    try:
        flow.worker.start()
        assert staged.wait(10)
        peer.start()
        assert observed.wait(5) and len(outputs) == 1
        release.set()
        assert written.wait(5)
    finally:
        release.set()
        peer.shutdown()
        flow.worker.shutdown()
    (archive,) = directory.iterdir()
    assert archive.suffix == ".swb"
    assert backup.verify_backup(None, archive, PHRASE)["created_at"] == flow.now


def test_unresponsive_platform_call_is_bounded_and_cannot_restart(scheduled, monkeypatch):
    flow, _ = scheduled
    entered, release, stopped = Event(), Event(), Event()
    checks = []

    def frozen(db, *, now, stopping):
        checks.append(now)
        entered.set()
        release.wait(10)
        assert stopping()
        stopped.set()

    monkeypatch.setattr(backup, "run_scheduled_backup", frozen)
    monkeypatch.setattr(worker, "SHUTDOWN_TIMEOUT", 0.05)
    monkeypatch.setattr(worker, "BACKUP_INTERVAL", 0.01)
    flow.worker.start()
    assert entered.wait(5)
    threads = (flow.worker._thread, flow.worker._backup_thread)
    try:
        with ThreadPoolExecutor(1) as pool:
            pool.submit(flow.worker.shutdown).result(timeout=2)
        assert flow.worker.stop.is_set() and not stopped.is_set()
        flow.worker.start()
        assert (flow.worker._thread, flow.worker._backup_thread) == threads
    finally:
        release.set()
        for thread in threads:
            thread.join(timeout=5)
    assert stopped.is_set() and not any(thread.is_alive() for thread in threads)
    flow.worker.start()
    assert (flow.worker._thread, flow.worker._backup_thread) == threads
    assert checks == [flow.now]
    flow.collect()
    assert not flow.worker.run_one() and flow.job("rules")["state"] == "queued"


def test_failed_backup_check_is_private_and_polled_again(scheduled, monkeypatch, caplog):
    flow, _ = scheduled
    assert worker.BACKUP_INTERVAL == 60
    recovered = Event()
    calls = []

    def failing(db, *, now, stopping):
        calls.append(now)
        if len(calls) == 1:
            raise OSError("sensitive fixture detail")
        recovered.set()

    monkeypatch.setattr(backup, "run_scheduled_backup", failing)
    monkeypatch.setattr(worker, "BACKUP_INTERVAL", 0.03)
    flow.worker.start()
    assert recovered.wait(4)
    flow.worker.shutdown()
    assert "Scheduled backup check failed" in caplog.text
    assert "sensitive fixture detail" not in caplog.text
    assert len(calls) >= 2
