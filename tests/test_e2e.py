"""Isolated HTTP catalog -> API -> share transfer -> verified library."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fastapi.testclient import TestClient

from cinebridge.app import create_app


def test_catalog_to_library_survives_restart_without_duplicate(tmp_path):

    class Catalog(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(
                {
                    "items": [
                        {
                            "title": "Independent Test Film",
                            "year": 2026,
                            "share_url": "https://www.guangyapan.com/s/example",
                            "name": "Independent Test Film.2026.1080p.中字",
                            "resolution": 1080,
                        }
                    ]
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Catalog)
    http_thread = threading.Thread(target=http.serve_forever, daemon=True)
    http_thread.start()
    state = {"submitted": 0, "status": 1, "folder": ""}

    class Drive:
        def prepare(self, folder):
            pass

        def submit_share(self, url, folder):
            assert url == "https://www.guangyapan.com/s/example"
            state["submitted"] += 1
            state["folder"] = folder

        def status(self, folder):
            assert folder == state["folder"]
            if state["status"] == 2:
                return {"status": "finished", "progress": 100}
            return {"status": "downloading", "progress": 30}

        def media_files(self, folder):
            return [{"name": "film.mkv", "path": folder + "/film.mkv"}]


    try:
        app = create_app(tmp_path, worker=False)
        c = TestClient(app)
        c.headers["Authorization"] = "Bearer " + app.state.store.token
        assert (
            c.post(
                "/api/connections",
                json={
                    "name": "Isolated catalog",
                    "kind": "json",
                    "config": {"url": f"http://127.0.0.1:{http.server_port}/catalog.json"},
                },
            ).status_code
            == 200
        )
        cd = c.post(
            "/api/connections",
            json={
                "name": "Protocol fixture",
                "kind": "guangya",
                "config": {"access_token": "test", "root": "/Movies"},
            },
        ).json()
        sub = c.post(
            "/api/subscriptions",
            json={
                "name": "Fixture watchlist",
                "user_id": "example",
                "auto_download": True,
                "downloader_id": cd["id"],
            },
        ).json()
        engine = app.state.engine
        engine.downloader_factory = lambda c: Drive()
        engine.ingest(sub["id"], [{"subject_id": "old", "title": "Historical"}])
        engine.search_waiting()
        assert c.get("/api/tasks").json() == []
        added = [{"subject_id": "new", "title": "Independent Test Film", "year": 2026}]
        engine.ingest(sub["id"], added)
        engine.search_waiting()
        engine.ingest(sub["id"], added)
        engine.search_waiting()
        jobs = c.get("/api/tasks").json()
        assert len(jobs) == 1
        job = jobs[0]
        app.state.engine.tick()
        assert c.get("/api/tasks").json()[0]["status"] == "downloading"
        restarted = create_app(tmp_path, worker=False)
        restarted.state.engine.downloader_factory = lambda c: Drive()
        restarted.state.store.recover()
        state["status"] = 2
        restarted.state.engine.tick()
        library = c.get("/api/library").json()
        assert len(library) == 1 and library[0]["files"][0]["name"] == "film.mkv"
        assert library[0]["id"] == job["id"]
        assert state["submitted"] == 1
    finally:
        http.shutdown()
        http.server_close()
