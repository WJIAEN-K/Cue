import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cinebridge.app import create_app
from cinebridge.core import transfer_checkpoint


@pytest.fixture
def queue(tmp_path):
    app = create_app(tmp_path, worker=False, use_default_source=False)
    store = app.state.store
    conn = store.save_connection({"name": "test", "kind": "guangya", "config": {"access_token": "test"}})

    def add(name="example"):
        return store.enqueue_share(name, f"https://www.guangyapan.com/s/{name}", "", conn["id"], "/Movies")["id"]

    return TestClient(app), store, app.state.engine, add


@pytest.mark.parametrize("status", ["queued", "submitting", "submitted", "downloading", "downloaded"])
def test_cancel_active_task_detaches_watchlist(queue, status):
    client, store, engine, add = queue
    tid = add()
    store.update_task(tid, status=status)
    with store.write_db() as db:
        db.execute(
            "INSERT INTO watchlist(id, subscription_id, subject_id, title, status, task_id) "
            "VALUES ('film', 'sub', '1', 'example', 'queued', ?)", (tid,)
        )
    for _ in range(2):
        response = client.post(f"/api/tasks/{tid}/cancel")
        assert response.status_code == 200
        assert response.json()["status"] == "cancelled"
    row = store.watchlist_item("film")
    assert row["status"] == "baseline" and row["task_id"] is None
    engine.tick()
    assert store.task(tid)["status"] == "cancelled"


def test_cannot_cancel_completed_task(queue):
    client, store, _, add = queue
    tid = add()
    store.update_task(tid, status="completed")
    assert client.post(f"/api/tasks/{tid}/cancel").status_code == 400
    assert store.task(tid)["status"] == "completed"


@pytest.mark.parametrize("stage", ["prepare", "submit", "error", "poll", "verify"])
def test_late_results_never_revive_cancelled_task(queue, stage):
    client, store, engine, add = queue
    tid = add()
    entered, release = threading.Event(), threading.Event()
    calls = []

    def block():
        entered.set()
        release.wait(4)

    class Remote:
        def prepare(self, folder):
            if stage == "prepare":
                block()

        def submit_share(self, url, folder):
            calls.append("submit")
            if stage in ("submit", "error"):
                block()
            if stage == "error":
                raise ValueError("late error")

        def status(self, folder):
            if stage == "poll":
                block()
            return {"status": "finished"}

        def media_files(self, folder):
            calls.append("verify")
            if stage == "verify":
                block()
            return ["Movie.mkv"]

        def rename_media(self, folder, title):
            calls.append("rename")

    engine.downloader_factory = lambda c: Remote()
    worker = threading.Thread(target=engine.tick)
    worker.start()
    try:
        assert entered.wait(2)
        assert client.post(f"/api/tasks/{tid}/cancel").json()["status"] == "cancelled"
    finally:
        release.set()
        worker.join(timeout=2)
    assert not worker.is_alive()
    assert store.task(tid)["status"] == "cancelled"
    assert "rename" not in calls
    if stage == "poll":
        assert "verify" not in calls
    if stage == "prepare":
        assert "submit" not in calls


def test_cancel_interrupts_cloud_poll_wait(queue):
    client, store, engine, add = queue
    tid = add()
    entered = threading.Event()

    def submit(*args):
        entered.set()
        transfer_checkpoint(5)

    engine.downloader_factory = lambda c: SimpleNamespace(prepare=lambda f: None, submit_share=submit)
    worker = threading.Thread(target=engine.tick)
    worker.start()
    assert entered.wait(2)
    client.post(f"/api/tasks/{tid}/cancel")
    worker.join(timeout=1)
    assert not worker.is_alive()
    assert store.task(tid)["status"] == "cancelled"
