"""Only native shares can be selected, saved, or restored from the local cache."""

import json

import httpx
from fastapi.testclient import TestClient

from cinebridge.app import create_app
from cinebridge.core import Store
from cinebridge.guangya import ShareUnavailable

NATIVE = "https://www.guangyapan.com/s/native"
OTHER = "https://pan.quark.cn/s/example"


def test_legacy_cache_and_queue_cannot_reintroduce_other_drives(tmp_path):
    store = Store(tmp_path)
    with store.write_db() as db:
        entry = {
            "id": "legacy",
            "title": "Film",
            "name": "Film.2160p.中字",
            "format": "share",
            "share_url": OTHER,
        }
        db.execute("INSERT INTO resources VALUES ('legacy','import','Film',?,0)", (json.dumps(entry),))
        db.execute(
            "INSERT INTO tasks(id,title,share_url,share_key,downloader_id,folder,created,updated) "
            "VALUES ('old','Film',?,'key','drive','/Movies',0,0)",
            (OTHER,),
        )
        db.execute(
            "INSERT INTO watchlist(id,subscription_id,subject_id,title,status,task_id) "
            "VALUES ('w','s','1','Film','queued','old')"
        )
    app = create_app(tmp_path, worker=False, use_default_source=False)
    client = TestClient(app)
    assert client.get("/api/search?q=Film").json()["items"] == []
    assert client.post("/api/import", json={"title": "Film", "share_url": OTHER}).status_code == 400
    assert client.post("/api/tasks", json={"resource_id": "legacy"}).status_code == 400
    assert (
        client.post("/api/search/recommend", json={"ids": ["legacy"], "query": "Film"}).json()["id"] is None
    )
    assert client.post("/api/cue/shortcut", json={"query": "Film"}).json()["ok"] is False
    assert client.get("/api/tasks").json() == []
    assert app.state.store.claim() is None
    assert app.state.store.watchlist_item("w")["status"] == "baseline"
    for path in ("/api/quark/qr/start", "/api/cue/quark-cookie", "/api/cue/local-relay"):
        assert client.post(path, json={}).status_code == 404
    assert not {"has_quark", "local_relay_enabled"}.intersection(client.get("/api/cue/state").json())


def test_native_fallback_after_unavailable_share(tmp_path):
    app = create_app(tmp_path, worker=False, use_default_source=False)
    store, engine = app.state.store, app.state.engine
    drive = store.save_connection({"name": "Test", "kind": "guangya", "config": {"access_token": "test"}})
    item = store.cache_resource({"title": "Film", "share_url": NATIVE}, "import")
    alt = NATIVE + "2"
    task = engine.enqueue_resource(item["id"], drive["id"], alternatives=[{"share_url": alt}])
    with store.write_db() as db:
        options = store.cipher.encrypt(json.dumps([NATIVE, OTHER, alt]).encode()).decode()
        db.execute("UPDATE tasks SET source_options=? WHERE id=?", (options, task["id"]))
    calls = []

    class FakeDrive:
        def prepare(self, folder):
            pass

        def submit_share(self, url, folder):
            calls.append(url)
            if url == NATIVE:
                raise ShareUnavailable("失效")

        def status(self, folder):
            return {"status": "finished"}

        def media_files(self, folder):
            return ["movie.mkv"]

    engine.downloader_factory = lambda _: FakeDrive()
    engine.tick()
    assert calls == [NATIVE, alt]
    assert store.task(task["id"])["status"] == "completed"
    assert store.task(task["id"])["share_url"] == alt


def test_watchlist_upgrade_restores_cloud_automation(tmp_path, monkeypatch):
    store = Store(tmp_path)
    drive = store.save_connection({"name": "Test", "kind": "guangya", "config": {"access_token": "test"}})
    sub = store.save_subscription(
        {
            "name": "Watchlist",
            "user_id": "example",
            "statuses": ["wish"],
            "auto_download": True,
            "downloader_id": drive["id"],
        }
    )
    with store.write_db() as db:
        db.execute("DROP TABLE watchlist")
        db.execute(
            "CREATE TABLE watchlist(id TEXT PRIMARY KEY, subscription_id TEXT, subject_id TEXT, title TEXT, year INTEGER, status TEXT, cover TEXT, UNIQUE(subscription_id,subject_id))"
        )
    app = create_app(tmp_path, worker=False, use_default_source=False)
    engine = app.state.engine
    monkeypatch.setattr(engine, "ai_config", lambda: ("", "", ""))
    engine.ingest(sub["id"], [{"title": "Old", "subject_id": "1"}])
    engine.ingest(sub["id"], [{"title": "Film", "subject_id": "2", "year": 2024}])
    monkeypatch.setattr(
        engine,
        "search",
        lambda query: {
            "items": [
                {"name": "Film.2024.2160p.中字", "title": "Film", "format": "share", "share_url": OTHER}
            ]
        },
    )
    engine.search_waiting()
    assert not store.tasks()
    assert store.watchlist()[0]["status"] == "waiting"
    item = store.cache_resource(
        {"title": "Film", "name": "Film.2024.1080p.中字", "share_url": NATIVE}, "import"
    )
    with store.write_db() as db:
        db.execute("UPDATE watchlist SET last_search=0")
    monkeypatch.setattr(engine, "search", lambda query: {"items": [item]})
    engine.search_waiting()
    assert [t["share_url"] for t in store.tasks()] == [NATIVE]
    assert store.watchlist()[0]["status"] == "queued"


def test_recommendation_is_explicit_and_only_sends_titles(tmp_path, monkeypatch):
    app = create_app(tmp_path, worker=False, use_default_source=False)
    client = TestClient(app)
    monkeypatch.setattr(app.state.engine, "ai_config", lambda: ("https://example.invalid", "", "test"))
    calls = []

    def pick(*args, **kwargs):
        calls.append(kwargs["json"])
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"index":0}'}}]},
            request=httpx.Request("POST", "https://example.invalid"),
        )

    monkeypatch.setattr("cinebridge.ai_pick.httpx.post", pick)
    item = client.post(
        "/api/import",
        json={"title": "Film.2024.2160p.中字", "share_url": "https://www.guangyapan.com/s/abc?pwd=secret"},
    ).json()
    assert not calls
    body = {"query": "Film", "ids": [item["id"]]}
    assert client.post("/api/search/recommend", json=body).json() == {"id": item["id"], "method": "ai"}
    assert len(calls) == 1 and "secret" not in str(calls) and "guangyapan.com" not in str(calls)
    monkeypatch.setattr("cinebridge.ai_pick.ai_pick", lambda *args: None)
    assert client.post("/api/search/recommend", json=body).json()["method"] == "rules"
