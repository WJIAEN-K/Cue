"""Cross-drive transfers use file metadata until local relay is explicitly enabled."""

from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from cinebridge.app import create_app
from cinebridge.connectors import choose_candidate
from cinebridge.core import Store, share_fields
from cinebridge.engine import Engine
from cinebridge.guangya import GuangyaDirect
from cinebridge.quark import QuarkClient

DIGEST = "1a" * 16
GY = "https://www.guangyapan.com/s/direct"
Q1 = "https://pan.quark.cn/s/first"
Q2 = "https://pan.quark.cn/s/second"


def source(url, res=2160):
    return dict(title="Film", name=f"Film.2024.{res}p.中字", year=2024, resolution=res, **share_fields(url))


def test_direct_precedes_quality_and_ai_cannot_bypass_rules(tmp_path, monkeypatch):
    engine = Engine(Store(tmp_path))
    pool = [source(Q1), source(GY, 1080), dict(source(GY + "dv"), name="Film.2024.DV.中字")]
    assert choose_candidate("Film", 2024, pool) is pool[1]
    monkeypatch.setattr(engine, "ai_config", lambda: ("https://example.invalid", "", "model"))
    monkeypatch.setattr("cinebridge.ai_pick.ai_pick", lambda *args: args[-1][-1])
    assert engine.pick_candidates("Film", 2024, pool) == [pool[1], pool[0]]


def test_quark_reads_by_id_verifies_size_and_ignores_urls():
    import json

    def handler(request):
        assert request.url.path.endswith("/file/download")
        assert json.loads(request.content) == {
            "fids": ["a", "b", "c"],
            "pwd_id": "s",
            "stoken": "t",
            "fids_token": ["ta", "tb", "tc"],
        }
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": [
                    {"fid": "b", "size": 88, "md5": DIGEST},
                    {"fid": "a", "size": 10, "md5": DIGEST.upper(), "download_url": "secret"},
                    {"fid": "c", "size": 10, "md5": "invalid"},
                    {"fid": "other", "size": 10, "md5": DIGEST},
                ],
            },
        )

    files = [{"fid": fid, "share_fid_token": "t" + fid, "size": 10} for fid in "abc"]
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        assert QuarkClient("cookie", http=http).share_md5s("s", "t", files) == {"a": DIGEST}


@pytest.mark.parametrize("code", [156, "156", 0, 403])
def test_guangya_instant_request_and_miss_cleanup(code):
    calls = []

    def post(path, body):
        calls.append((path.rsplit("/", 1)[1], body))
        if path.endswith("/get_res_center_token"):
            return {"code": code, "data": {"taskId": "job"}}
        if path.endswith("/get_info_by_task_id"):
            return {"code": 0, "data": {"fileId": "done"}}
        return {"code": 0}

    with httpx.Client() as http:
        drive = GuangyaDirect({"access_token": "t"}, http=http)
        drive._post_api_raw = post
        drive.prepare = lambda folder: "dir"
        args = ("/Movies", "file.mkv", 10, DIGEST)
        if code == 403:
            with pytest.raises(ValueError):
                drive.try_instant_upload(*args)
            assert len(calls) == 1
            return
        hit = drive.try_instant_upload(*args)
        assert hit == (str(code) == "156")
        assert calls[0] == (
            "get_res_center_token",
            {"capacity": 2, "name": "file.mkv", "parentId": "dir", "res": {"fileSize": 10, "md5": DIGEST}},
        )
        assert calls[1] == (
            ("get_info_by_task_id", {"taskId": "job"})
            if hit
            else ("delete_upload_task", {"taskIds": ["job"]})
        )


def test_setting_defaults_off_and_persists(tmp_path):
    client = TestClient(create_app(tmp_path, worker=False))
    assert client.get("/api/cue/state").json()["local_relay_enabled"] is False
    path = "/api/cue/local-relay"
    assert client.post(path, json={"enabled": "true"}).status_code == 422
    assert client.post(path, json={"enabled": True}).status_code == 200
    restarted = TestClient(create_app(tmp_path, worker=False))
    assert restarted.get("/api/cue/state").json()["local_relay_enabled"] is True
    assert restarted.post(path, json={"enabled": False}).status_code == 200
    assert not restarted.get("/api/cue/state").json()["local_relay_enabled"]
    demo = TestClient(create_app(tmp_path / "demo", demo_mode=True))
    assert demo.post(path, json={"enabled": True}).status_code == 403


@pytest.fixture
def queue(tmp_path):
    store = Store(tmp_path)
    store.save_connection({"name": "drive", "kind": "guangya", "config": {"access_token": "test"}})
    calls = []
    files = [{"file_name": "movie.mkv", "fid": "a", "size": 10}]
    quark = SimpleNamespace(
        http=SimpleNamespace(close=lambda: None),
        share_token=lambda pid, code: pid,
        share_media_files=lambda pid, st: files,
        share_md5s=lambda pid, st, items: {i["fid"]: DIGEST for i in items},
    )
    drive = SimpleNamespace(
        prepare=lambda folder: None,
        submit_share=lambda url, folder: calls.append("direct"),
        try_instant_upload=lambda folder, name, size, digest: calls.append(name) or False,
        status=lambda folder: {"status": "finished"},
        media_files=lambda folder: ["movie.mkv"],
    )
    engine = Engine(store, downloader_factory=lambda conn: drive)
    engine.quark_client = lambda: quark

    def enqueue(urls):
        entries = [store.cache_resource(source(u), "import") for u in urls]
        return engine.enqueue_resource(entries[0]["id"], alternatives=entries[1:])["id"]

    return SimpleNamespace(**locals())


def test_no_local_io_on_miss_with_relay_disabled(queue):
    tid = queue.enqueue([Q1])
    queue.engine.tick()
    task = queue.store.task(tid)
    assert task["status"] == "failed" and "未命中" in task["message"] and "关闭" in task["message"]
    assert queue.calls == ["movie.mkv"]


def test_switch_source_survives_restart_without_relay(queue, tmp_path):
    tid = queue.enqueue([Q1, Q2])
    queue.drive.try_instant_upload = lambda *a: queue.calls.append("flash") or len(queue.calls) == 2
    queue.store.set_setting("local_relay_enabled", "1")
    engine = Engine(Store(tmp_path), downloader_factory=lambda conn: queue.drive)
    engine.quark_client = lambda: queue.quark
    engine.tick()
    assert queue.calls == ["flash", "flash"]
    assert queue.store.task(tid)["status"] == "completed"
    assert queue.store.task(tid)["share_url"] == Q2
    assert len(queue.store.tasks()) == 1


def test_no_switch_on_uncertain_write(queue):
    tid = queue.enqueue([Q1, Q2])
    queue.drive.media_files = lambda folder: []

    def timeout(*args):
        queue.calls.append("timeout")
        raise TimeoutError()

    queue.drive.try_instant_upload = timeout
    queue.engine.tick()
    assert queue.calls == ["timeout"]
    assert queue.store.task(tid)["status"] != "completed"


@pytest.mark.parametrize("enabled", [False, True])
def test_partial_pack_is_not_replaced_or_falsely_completed(queue, enabled):
    queue.files.append({"file_name": "movie.srt", "fid": "b", "size": 2})
    tid = queue.enqueue([Q1, Q2])
    queue.store.set_setting("local_relay_enabled", "1" if enabled else "0")
    queue.drive.try_instant_upload = lambda folder, name, *a: (
        queue.calls.append(name) or name.endswith(".mkv")
    )
    relay = []
    queue.engine._relay_missing_files = lambda q, pid, st, missing, *a: relay.extend(missing)
    queue.engine.tick()
    assert queue.calls == ["movie.mkv", "movie.srt"]
    assert relay == (queue.files[1:] if enabled else [])
    assert queue.store.task(tid)["status"] == ("completed" if enabled else "failed")


def test_upload_reservation_without_code_requires_valid_task_and_upload_fields():
    requests = []
    responses = iter(
        [
            {"msg": "success", "data": {"taskId": "job", "bucketName": "store", "objectPath": "object"}},
            {"code": 0},
            {"data": {"taskId": "unknown"}},
            {"code": 156, "msg": "上传已完成"},
            {"code": 401, "msg": "unauthorized"},
        ]
    )

    def post(path, body):
        requests.append(path.rsplit("/", 1)[1])
        return next(responses)

    with httpx.Client() as http:
        drive = GuangyaDirect({"access_token": "test"}, http=http)
        drive.prepare = lambda folder: "dir"
        drive._post_api_raw = post
        args = ("/Movies", "file.mkv", 10, DIGEST)
        assert drive.try_instant_upload(*args) is False
        with pytest.raises(ValueError, match="未获确认"):
            drive.try_instant_upload(*args)
        with pytest.raises(ValueError, match="任务 ID"):
            drive.try_instant_upload(*args)
        with pytest.raises(ValueError, match="登录"):
            drive.try_instant_upload(*args)
        assert requests.count("delete_upload_task") == 1


def test_auto_enqueued_share_tries_direct_before_instant(queue, monkeypatch):
    from cinebridge.guangya import ShareUnavailable

    def direct(url, folder):
        queue.calls.append("direct")
        raise ShareUnavailable("分享失效")

    monkeypatch.setattr(queue.engine, "ai_config", lambda: ("", "", ""))
    queue.drive.submit_share = direct
    queue.drive.try_instant_upload = lambda *args: queue.calls.append("flash") or True
    items = [queue.store.cache_resource(item, "import") for item in [source(Q1), source(GY, 1080)]]
    sub = queue.store.save_subscription(
        {
            "name": "example",
            "user_id": "demo",
            "statuses": ["wish"],
            "enabled": True,
            "auto_download": True,
            "import_history": True,
        }
    )
    queue.engine.ingest(sub["id"], [{"subject_id": "42", "title": "Film", "year": 2024}])
    queue.engine.search_waiting()
    task = queue.store.tasks()[0]
    assert task["share_url"] == GY
    assert queue.store.task_sources(task) == [GY, Q1]
    assert "source_options" not in task
    queue.engine.tick()
    assert queue.calls == ["direct", "flash"]
    assert queue.store.task(task["id"])["status"] == "completed"
    assert queue.store.watchlist()[0]["task_id"] == task["id"]
    assert queue.engine.enqueue_resource(items[0]["id"])["id"] == task["id"]


def test_all_misses_use_relay_only_after_last_candidate(queue):
    queue.store.set_setting("local_relay_enabled", "1")
    queue.engine._relay_missing_files = lambda q, pid, *a: queue.calls.append("relay-" + pid)
    tid = queue.enqueue([Q1, Q2])
    queue.engine.tick()
    assert queue.calls == ["movie.mkv", "movie.mkv", "relay-first"]
    assert queue.store.task(tid)["share_url"] == Q1
    assert queue.store.task(tid)["status"] == "completed"


def test_missing_metadata_never_stages_or_downloads_by_default(queue):
    queue.quark.share_md5s = lambda *args: {}
    tid = queue.enqueue([Q1])
    queue.engine.tick()
    task = queue.store.task(tid)
    assert task["status"] == "failed"
    assert "MD5" in task["message"] and "关闭" in task["message"]
    assert queue.calls == []


def test_unknown_result_is_not_verified_against_unrelated_existing_media(queue):
    tid = queue.enqueue([Q1, Q2])
    queue.drive.media_files = lambda folder: ["unrelated.mkv"]

    def timeout(*args):
        raise TimeoutError()

    queue.drive.try_instant_upload = timeout
    queue.engine.tick()
    queue.engine.tick()
    assert queue.store.task(tid)["status"] == "needs_review"
    assert queue.store.task(tid)["share_url"] == Q1
