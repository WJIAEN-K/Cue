import threading
from concurrent.futures import CancelledError
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from cinebridge.app import create_app
from cinebridge.core import TRANSFER_CANCEL, transfer_checkpoint
from cinebridge.guangya import GuangyaDirect


@pytest.fixture
def queue(tmp_path):
    app = create_app(tmp_path, worker=False, use_default_source=False)
    store = app.state.store
    conn = store.save_connection({"name": "test", "kind": "guangya", "config": {"access_token": "test"}})

    def add(name="example", quark=False):
        host = "pan.quark.cn" if quark else "www.guangyapan.com"
        return store.enqueue_share(name, f"https://{host}/s/{name}", "", conn["id"], "/Movies")["id"]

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


@pytest.mark.parametrize("size", [0, 4096])
def test_cancel_quark_stream_cleans_temp_and_allows_next_task(queue, size, tmp_path, monkeypatch):
    client, store, engine, add = queue
    store.set_setting("local_relay_enabled", "1")
    tid = add("first", quark=True)
    other = add("next")
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    streaming = threading.Event()
    counts = {"chunks": 0}
    removed, uploads, submitted = [], [], []

    class SlowClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def close(self):
            pass

        @contextmanager
        def stream(self, *args, **kwargs):
            yield self

        status_code = 206

        def iter_bytes(self):
            streaming.set()
            for _ in range(200):
                counts["chunks"] += 1
                threading.Event().wait(0.01)
                yield b"x" * 16

    # Use a separate patched CDN client without changing the TestClient's transport.
    monkeypatch.setattr(httpx, "Client", SlowClient)
    old = {"fid": "old", "file_name": "movie.mkv"}
    new = {"fid": "new", "file_name": "movie.mkv"}
    listings = iter([[old], [old, new]])
    quark = SimpleNamespace(
        http=SlowClient(), share_token=lambda *a: "test", share_media_files=lambda *a: [new],
        share_md5s=lambda *a: {}, ensure_folder=lambda *a: "stage", list_own=lambda *a: next(listings),
        save_share=lambda *a, **kw: "saved", poll_task=lambda *a: True,
        download_url=lambda *a: {"headers": {}, "url": "https://example.invalid", "size": size},
        delete_files=removed.extend,
    )
    engine.quark_client = lambda: quark
    engine.downloader_factory = lambda c: SimpleNamespace(
        prepare=lambda folder: None, upload_file=lambda *a, **kw: uploads.append(a),
        submit_share=lambda url, folder: submitted.append(url), status=lambda folder: {"status": "unknown"},
    )
    worker = threading.Thread(target=engine.tick)
    worker.start()
    assert streaming.wait(2)
    assert list(tmp_path.glob("cue-relay-*"))
    assert client.post(f"/api/tasks/{tid}/cancel").status_code == 200
    worker.join(timeout=1)
    assert not worker.is_alive()
    assert not list(tmp_path.glob("cue-relay-*"))
    assert not uploads and removed == ["new"]
    assert counts["chunks"] < 100
    assert store.task(tid)["status"] == "cancelled"
    assert store.task(other)["status"] == "submitted"
    assert submitted == ["https://www.guangyapan.com/s/next"]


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


def test_cancel_multipart_aborts_only_unfinished_upload(tmp_path, monkeypatch):
    path = tmp_path / "movie.mkv"
    path.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    signal = threading.Event()
    requests = []
    remote = GuangyaDirect({"access_token": "test"})
    remote._resolve_id = lambda *a, **kw: "folder"
    remote._post_api_raw = lambda *a, **kw: {"code": 0, "data": {
        "taskId": "upload-task",
        "accessKeyID": "test", "secretAccessKey": "test", "sessionToken": "test",
        "bucketName": "test", "endPoint": "https://example.invalid", "objectPath": "file",
    }}

    def request(method, url, **kwargs):
        requests.append((method, url))
        if method == "PUT":
            signal.set()
        return httpx.Response(200, text="<UploadId>upload</UploadId>", headers={"etag": "part"})

    monkeypatch.setattr(httpx, "request", request)
    token = TRANSFER_CANCEL.set(signal)
    try:
        with pytest.raises(CancelledError):
            remote.upload_file(str(path), "/Movies")
    finally:
        TRANSFER_CANCEL.reset(token)
        remote.close()
    assert [method for method, _ in requests] == ["POST", "PUT", "DELETE"]
    assert requests[-1][1].endswith("?uploadId=upload")
