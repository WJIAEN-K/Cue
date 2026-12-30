"""Cue 2.0 consumer-first tests: 2-step setup, native GuangYaPan QR & direct API, magnet mode, diagnostics."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from cinebridge import app as app_mod
from cinebridge.app import create_app, extract_douban_user_id
from cinebridge.core import Store
from cinebridge.engine import Engine
from cinebridge.guangya import GuangyaDirect

SAMPLE_MAGNET = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&dn=Dune.2024.2160p"


def test_extract_douban_user_id():
    assert extract_douban_user_id("https://www.douban.com/people/12345678/") == "12345678"
    assert extract_douban_user_id("https://m.douban.com/people/demo_2026/?from=app") == "demo_2026"
    assert extract_douban_user_id("12345678") == "12345678"
    assert extract_douban_user_id("@demo-film/") == "demo-film"
    with pytest.raises(ValueError):
        extract_douban_user_id("https://example.com/not-douban")


def test_cue_first_run_and_magnet_mode(tmp_path):
    client = TestClient(create_app(tmp_path, worker=False))
    r = client.get("/api/cue/state")
    assert r.status_code == 200
    st = r.json()
    assert st["setup_done"] is False
    assert st["has_guangya"] is False

    # Switch to magnet-only mode (no NAS, no GuangYaPan)
    r2 = client.post("/api/cue/mode", json={"mode": "magnet", "setup_done": True})
    assert r2.status_code == 200
    st2 = r2.json()
    assert st2["setup_done"] is True
    assert st2["mode"] == "magnet"
    assert st2["has_guangya"] is False


def test_cue_douban_url_bind_and_unbind(tmp_path, monkeypatch):
    app = create_app(tmp_path, worker=False)
    monkeypatch.setattr(app.state.engine, "sync", lambda sid: None)
    client = TestClient(app)

    r = client.post(
        "/api/cue/douban",
        json={"input": "https://www.douban.com/people/24681357/", "enabled": True},
    )
    assert r.status_code == 200
    sub = r.json()["subscription"]
    assert sub["user_id"] == "24681357"
    assert sub["enabled"] is True

    # Switching to another Douban user replaces cleanly
    r2 = client.post("/api/cue/douban", json={"input": "99887766", "enabled": True})
    assert r2.status_code == 200
    assert r2.json()["subscription"]["user_id"] == "99887766"
    assert len(client.get("/api/subscriptions").json()) == 1

    # Unbind
    r3 = client.delete("/api/cue/douban")
    assert r3.status_code == 200
    assert client.get("/api/cue/state").json()["douban"] is None



def test_cue_guangya_qr_flow_and_redaction(tmp_path, monkeypatch):
    app = create_app(tmp_path, worker=False)
    monkeypatch.setattr(app.state.engine, "sync", lambda sid: None)

    monkeypatch.setattr(
        app_mod,
        "qr_start",
        lambda: {
            "device_code": "device-secret-code",
            "user_code": "ABCD-EFGH",
            "verification_uri": "https://www.guangyapan.com/device?user_code=ABCD-EFGH",
            "expires_in": 300,
            "interval": 2,
            "client_id": "test-client",
            "device_id": "d" * 32,
        },
    )
    monkeypatch.setattr(
        app_mod,
        "qr_poll",
        lambda device_code, client_id, device_id: {
            "state": "confirmed",
            "access_token": "secret-access-token",
            "refresh_token": "secret-refresh-token",
            "expires_in": 3600,
            "account": "测试影迷",
            "uid": "12345",
            "client_id": client_id,
            "device_id": device_id,
        },
    )

    class DummyGuangya:
        def __init__(self, cfg, **kwargs):
            self.cfg = cfg

        def prepare(self, root):
            return "999"

        def ls(self, path="/"):
            return [
                {"name": "Cue影音", "path": "/Cue影音", "is_dir": True, "size": 0, "cid": "999"},
                {"name": "电影", "path": "/电影", "is_dir": True, "size": 0, "cid": "1000"},
            ]

        def close(self):
            pass

    monkeypatch.setattr(app_mod, "GuangyaDirect", DummyGuangya)

    client = TestClient(app)
    client.post("/api/cue/douban", json={"input": "11223344", "enabled": True})

    s = client.post("/api/guangya/qr/start", json={})
    assert s.status_code == 200
    tok = s.json()
    assert tok["image_url"].startswith("/api/guangya/qr/image?session_id=")
    assert "device-secret-code" not in json.dumps(tok)

    img = client.get(tok["image_url"])
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/png"
    assert img.content.startswith(b"\x89PNG")

    poll = client.post(
        "/api/guangya/qr/poll",
        json={"session_id": tok["session_id"], "root": "/Cue影音"},
    )
    assert poll.status_code == 200
    body = poll.json()
    assert body["state"] == "confirmed"
    assert body["account"] == "测试影迷"
    assert "secret-access-token" not in json.dumps(body)
    assert "secret-refresh-token" not in json.dumps(body)
    assert body["connection"]["has_cookie"] is True
    assert body["connection"]["kind"] == "guangya"

    st = client.get("/api/cue/state").json()
    assert st["setup_done"] is True
    assert st["mode"] == "guangya"
    assert st["has_guangya"] is True
    assert st["douban"]["auto_download"] is True
    assert "secret-access-token" not in json.dumps(st)

    fl = client.get("/api/guangya/folders?path=/")
    assert fl.status_code == 200
    assert [f["name"] for f in fl.json()["folders"]] == ["Cue影音", "电影"]

    upd = client.post("/api/guangya/folder", json={"root": "/电影", "create": True})
    assert upd.status_code == 200
    assert upd.json()["config"]["root"] == "/电影"

    diag = client.get("/api/diagnostics")
    assert diag.status_code == 200
    raw_diag = json.dumps(diag.json(), ensure_ascii=False)
    assert "secret-access-token" not in raw_diag
    assert "secret-refresh-token" not in raw_diag
    assert diag.json()["app"] == "Cue"



def test_guangya_direct_adapter_operations():
    created_dirs = []
    created_tasks = []
    dirs = {"": [], "555": [
        {"fileName": "Dune.2160p.mkv", "fileId": "f1", "fileSize": 9999999, "resType": 1},
    ]}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/v1/user/me"):
            return httpx.Response(200, json={"sub": "888", "nickname": "测试用户"})
        if "get_assets" in url:
            return httpx.Response(200, json={"code": 0, "msg": "success", "data": {
                "totalSpaceSize": 14 * 1024**4, "usedSpaceSize": 1024**4}})
        body = json.loads(request.content or b"{}")
        if "get_file_list" in url:
            rows = dirs.get(body.get("parentId", ""), [])
            return httpx.Response(200, json={"code": 0, "msg": "success",
                "data": {"total": len(rows), "list": rows}})
        if "create_dir" in url:
            created_dirs.append(body)
            dirs[body["parentId"]].append(
                {"fileName": body["dirName"], "fileId": "555", "fileSize": 0, "resType": 2})
            return httpx.Response(200, json={"code": 0, "msg": "success",
                "data": {"fileId": "555", "fileName": body["dirName"], "resType": 2}})
        if "resolve_res" in url:
            return httpx.Response(200, json={"code": 0, "msg": "success", "data": {
                "resType": 2, "url": body["url"],
                "btResInfo": {"infoHash": "0123456789abcdef0123456789abcdef01234567",
                              "fileName": "Dune.2024.2160p", "subfiles": [
                                  {"fileName": "Dune.2160p.mkv", "fileIndex": 0, "fileSize": 9999999}]}}})
        if "create_task" in url:
            created_tasks.append(body)
            return httpx.Response(200, json={"code": 0, "msg": "success", "data": {"taskId": "t1"}})
        if "list_task" in url:
            return httpx.Response(200, json={"code": 0, "msg": "success", "data": {
                "total": 1, "cursor": "", "list": [{
                    "taskId": "t1", "fileName": "Dune.2024.2160p", "status": 2, "progress": 100,
                    "res": SAMPLE_MAGNET, "fileId": "555"}]}})
        raise AssertionError(f"Unexpected URL: {url}")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    p = GuangyaDirect({"access_token": "tok", "root": "/Cue影音"}, http=client)
    info = p.user_info()
    assert info["account"] == "测试用户"
    assert info["space_remain"] == "13.0 TB"

    assert p.prepare("/Cue影音") == "555"
    assert created_dirs and created_dirs[0]["dirName"] == "Cue影音"

    p.submit(SAMPLE_MAGNET, "/Cue影音")
    assert created_tasks[0]["parentId"] == "555"
    assert created_tasks[0]["fileIndexes"] == [0]

    st = p.status("0123456789abcdef0123456789abcdef01234567", "/Cue影音")
    assert st["status"] == "finished"
    assert st["progress"] == 100.0

    assert p.media_files("/Cue影音") == ["/Cue影音/Dune.2160p.mkv"]


def test_engine_magnet_mode_caches_best_magnet(tmp_path):
    store = Store(tmp_path)
    store.set_setting("mode", "magnet")
    sub = store.save_subscription(
        {
            "name": "豆瓣想看",
            "user_id": "12345",
            "statuses": ["wish"],
            "auto_download": False,
            "import_history": True,
            "enabled": True,
        }
    )
    store.cache_resource(
        {
            "title": "Dune",
            "name": "Dune.2024.2160p.WEB-DL.中字.mkv",
            "year": 2024,
            "resolution": 2160,
            "magnet": SAMPLE_MAGNET,
            "size": 10_000_000_000,
            "format": "magnet",
        },
        "import",
    )
    engine = Engine(store)
    engine.ingest(sub["id"], [{"subject_id": "3541415", "title": "Dune", "year": 2024}])
    engine.search_waiting()

    wl = store.watchlist()
    assert len(wl) == 1
    assert wl[0]["status"] == "ready_magnet"
    assert wl[0]["best_magnet"] == SAMPLE_MAGNET
    assert wl[0]["best_resolution"] == 2160


def test_env_source_bootstrap(tmp_path, monkeypatch):
    monkeypatch.setenv("CUE_SOURCE_URL", "https://gateway.example.com")
    monkeypatch.setenv("CUE_SOURCE_KIND", "gateway")
    monkeypatch.setenv("CUE_SOURCE_TOKEN", "top-secret-token-xyz")
    client = TestClient(create_app(tmp_path, worker=False))
    st = client.get("/api/cue/state").json()
    assert len(st["sources"]) == 1
    assert st["sources"][0]["id"] == "env-source"
    assert st["sources"][0]["has_token"] is True
    assert "top-secret-token-xyz" not in json.dumps(st)


def test_package_data_includes_all_static_posters():
    import fnmatch
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    cfg = tomllib.loads((root / "pyproject.toml").read_text())
    pkg_data = cfg["tool"]["setuptools"]["package-data"]["cinebridge"]
    assert "static/posters/*" in pkg_data

    pkg_dir = root / "cinebridge"
    poster_files = sorted((pkg_dir / "static" / "posters").glob("*.jpg"))
    assert len(poster_files) >= 11

    for poster in poster_files:
        rel = poster.relative_to(pkg_dir).as_posix()
        # setuptools package-data '*' does not cross '/' boundaries
        matched = any(
            rel.count("/") == pat.count("/") and fnmatch.fnmatch(rel, pat)
            for pat in pkg_data
        )
        assert matched, f"{rel} not covered by package-data {pkg_data}"


def test_batch_cache_ttl_cleanup_and_preserve_imports(tmp_path):
    import time

    store = Store(tmp_path)
    imp = store.cache_resource(
        {"title": "My Import", "name": "My.Import.2160p", "magnet": SAMPLE_MAGNET, "size": 1, "format": "magnet"},
        "import",
    )
    batch = store.cache_resources(
        [
            {"title": f"Film {i}", "name": f"Film.{i}.1080p", "ref": f"ref-{i}", "size": i, "format": "torrent"}
            for i in range(50)
        ],
        "gw-1",
    )
    assert len(batch) == 50
    with store.db() as db:
        assert db.execute("SELECT COUNT(*) FROM resources").fetchone()[0] == 51
        old_ts = time.time() - 90000
        db.execute("UPDATE resources SET created=?", (old_ts,))

    removed = store.cleanup_resources(max_age=86400)
    assert removed == 50
    assert store.resource(imp["id"]) is not None
    with store.db() as db:
        assert db.execute("SELECT COUNT(*) FROM resources").fetchone()[0] == 1


def test_search_memory_cache_and_resolve_magnet_writeback(tmp_path, monkeypatch):
    store = Store(tmp_path)
    c = store.save_connection(
        {"name": "GW", "kind": "gateway", "config": {"url": "https://gateway.example", "token": "tok"}}
    )
    search_calls = []
    resolve_calls = []

    class FakeGateway:
        def __init__(self, cfg):
            self.http = type("H", (), {"close": lambda self: None})()

        def search(self, q):
            search_calls.append(q)
            return [
                {
                    "title": "沙丘2",
                    "name": "Dune.Part.Two.2024.2160p.中字",
                    "year": 2024,
                    "resolution": 2160,
                    "size": 12345,
                    "torrent_bytes": 100,
                    "format": "torrent",
                    "ref": "ref-dune2",
                }
            ]

        def resolve(self, item):
            resolve_calls.append(item["ref"])
            return SAMPLE_MAGNET

    engine = Engine(store)
    monkeypatch.setattr(engine, "source", lambda conn: FakeGateway(conn["config"]))

    r1 = engine.search("沙丘2")
    r2 = engine.search("  沙丘2  ")
    assert len(r1["items"]) == 1
    assert len(r2["items"]) == 1
    assert search_calls == ["沙丘2"]

    rid = r1["items"][0]["id"]
    assert engine.resolve(rid) == SAMPLE_MAGNET
    assert engine.resolve(rid) == SAMPLE_MAGNET
    assert resolve_calls == ["ref-dune2"]
    assert store.resource(rid)["magnet"] == SAMPLE_MAGNET
    assert c["id"] == r1["items"][0]["source_id"]


def test_engine_tick_slow_network_does_not_block_web_api_lock(tmp_path):
    import threading
    import time

    app = create_app(tmp_path, worker=False)
    store = app.state.store
    engine = app.state.engine
    conn = store.save_connection(
        {"name": "SlowCD2", "kind": "cd2", "config": {"url": "http://127.0.0.1:19798", "root": "/Movies"}}
    )
    t_running = store.enqueue("Running", SAMPLE_MAGNET, conn["id"], "/Movies")
    store.update_task(t_running["id"], status="downloading")
    t_queued = store.enqueue(
        "Queued", "magnet:?xt=urn:btih:" + "ef" * 20, conn["id"], "/Movies"
    )
    # Prevent claim() from claiming t_queued by temporarily disabling before claim or keeping t_queued separate:
    # Actually let's test cancelling a second queued task while status() is blocked!
    entered = threading.Event()
    release = threading.Event()

    class BlockingDownloader:
        def prepare(self, folder):
            pass

        def submit(self, magnet, folder):
            pass

        def status(self, info_hash, folder):
            entered.set()
            release.wait(timeout=3)
            return {"status": "downloading", "progress": 25}

        def media_files(self, folder):
            return []

        def close(self):
            pass

    engine.downloader_factory = lambda c: BlockingDownloader()
    # Let tick claim nothing first by having only t_running, then enqueue t_queued once inside status()
    store.update_task(t_queued["id"], status="failed")
    worker_thread = threading.Thread(target=engine.tick, daemon=True)
    worker_thread.start()
    assert entered.wait(timeout=2)

    client = TestClient(app)
    t0 = time.perf_counter()
    resp = client.post(f"/api/tasks/{t_queued['id']}/retry", json={})
    elapsed_ms = (time.perf_counter() - t0) * 1000
    release.set()
    worker_thread.join(timeout=2)

    assert resp.status_code == 200
    assert resp.json()["status"] == "queued"
    assert elapsed_ms < 300


def test_poster_singleflight_and_negative_cache(tmp_path, monkeypatch):
    import threading
    import time

    from cinebridge import connectors

    app = create_app(tmp_path, worker=False)
    store = app.state.store
    sub = store.save_subscription({"name": "x", "user_id": "me", "statuses": ["wish"]})
    app.state.engine.ingest(
        sub["id"],
        [
            {"subject_id": "101", "title": "Good", "cover": "https://img9.doubanio.com/view/photo/m_ratio_poster/public/p101.jpg"},
            {"subject_id": "102", "title": "Bad", "cover": "https://img9.doubanio.com/view/photo/m_ratio_poster/public/p102.jpg"},
        ],
    )

    good_calls = 0
    bad_calls = 0
    lock = threading.Lock()

    def fake_fetch(url, http=None, limit=5 * 1024 * 1024):
        nonlocal good_calls, bad_calls
        if "p101" in url:
            time.sleep(0.08)
            with lock:
                good_calls += 1
            return b"\xff\xd8\xff\xe0" + b"0" * 64
        with lock:
            bad_calls += 1
        raise ValueError("upstream timeout")

    monkeypatch.setattr(app_mod, "fetch_poster", fake_fetch)
    monkeypatch.setattr(connectors, "fetch_poster", fake_fetch)
    client = TestClient(app)

    results = []
    threads = [threading.Thread(target=lambda: results.append(client.get("/api/posters/101").status_code)) for _ in range(5)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert results == [200, 200, 200, 200, 200]
    assert good_calls == 1

    assert client.get("/api/posters/102").status_code == 502
    assert client.get("/api/posters/102").status_code == 502
    assert bad_calls == 1



def test_diagnostics_masks_guangya_personal_account_name(tmp_path):
    app = create_app(tmp_path, worker=False)
    app.state.store.save_connection(
        {
            "id": "guangya-direct",
            "name": "光鸭云盘 · 13800138000",
            "kind": "guangya",
            "config": {"access_token": "tok", "account": "13800138000", "uid": "1", "root": "/Cue影音"},
            "enabled": True,
        }
    )
    client = TestClient(app)
    diag = client.get("/api/diagnostics").json()
    raw = json.dumps(diag, ensure_ascii=False)
    assert "13800138000" not in raw
    assert diag["connections"][0]["name"] == "光鸭云盘"


