import importlib.util
import json

import pytest


def core():
    assert importlib.util.find_spec("cinebridge.core") is not None, "persistent core is not implemented"
    from cinebridge.core import Store

    return Store


def test_share_canonicalization_deduplicates_aliases(tmp_path):
    store = core()(tmp_path)
    first = store.enqueue_share("Test", "https://guangyapan.com/s/abc", "pw", "local", "/Movies")
    second = store.enqueue_share("Other", "https://www.guangyapan.com/s/abc?pwd=pw", "", "local", "/Movies")
    assert first["id"] == second["id"]
    assert len(core()(tmp_path).tasks()) == 1


def test_reject_unsupported_links(tmp_path):
    for link in ("", "https://example.org/s/abc", "file:///tmp/movie"):
        with pytest.raises(ValueError):
            core()(tmp_path).enqueue_share("Test", link, "", "local", "/Movies")


def test_secrets_encrypted_and_redacted(tmp_path):
    Store = core()
    s = Store(tmp_path)
    c = s.save_connection(
        {
            "name": "Mine",
            "kind": "json",
            "config": {"url": "https://example.org", "token": "my-super-secret"},
        }
    )
    assert "my-super-secret" not in json.dumps(s.connections())
    assert b"my-super-secret" not in (tmp_path / "cinebridge.db").read_bytes()
    assert s.connection(c["id"], private=True)["config"]["token"] == "my-super-secret"
    s.save_connection(
        {"id": c["id"], "name": "Renamed", "kind": "json", "config": {"url": "https://example.org"}}
    )
    assert s.connection(c["id"], private=True)["config"]["token"] == "my-super-secret"


def test_restart_marks_inflight_submission_uncertain_not_queued(tmp_path):
    Store = core()
    s = Store(tmp_path)
    t = s.enqueue_share("Test", "https://www.guangyapan.com/s/cdcdcdcd", "", "local", "/Movies")
    s.update_task(t["id"], status="submitting")
    s.recover()
    assert s.task(t["id"])["status"] == "needs_review"


def test_task_claim_is_atomic(tmp_path):
    Store = core()
    s = Store(tmp_path)
    s.enqueue_share("Test", "https://www.guangyapan.com/s/efefefef", "", "local", "/Movies")
    assert s.claim() is not None
    assert Store(tmp_path).claim() is None


def test_upgrade_preserves_shares_and_retires_legacy_tasks(tmp_path):
    store = core()(tmp_path)
    url = "https://www.guangyapan.com/s/test"
    task = store.enqueue_share("Keep", url, "", "drive", "/TV")
    with store.write_db() as db:
        db.execute("ALTER TABLE tasks RENAME COLUMN share_url TO magnet")
        db.execute("ALTER TABLE tasks RENAME COLUMN share_key TO info_hash")
        db.execute("ALTER TABLE watchlist ADD COLUMN best_magnet TEXT DEFAULT 'legacy-link'")
        db.execute(
            "INSERT INTO tasks(id,title,magnet,info_hash,downloader_id,folder,created,updated) "
            "VALUES ('old','Old','magnet:?legacy','legacy','drive','/TV',0,0)"
        )
        db.execute(
            "INSERT INTO watchlist(id,subscription_id,subject_id,title,status,task_id) VALUES "
            "('a','sub','1','Old','queued','old'),('b','sub','2','Other','ready_magnet',NULL)"
        )
        db.execute(
            "INSERT INTO resources VALUES ('old','import','Old',?,0)",
            (json.dumps({"format": "magnet", "title": "Old", "magnet": "legacy-link"}),),
        )

    for _ in range(2):
        upgraded = core()(tmp_path)
        assert upgraded.task("old") is None
        assert upgraded.tasks() == [task]
        assert upgraded.enqueue_share("Keep", url, "", "drive", "/TV") == task
        assert upgraded.imported_resources("Old") == []
        assert upgraded.resource("old") is None
        assert [row["status"] for row in upgraded.watchlist()] == ["baseline", "baseline"]
        assert "best_magnet" not in upgraded.watchlist_item("a")
    assert upgraded.claim()["id"] == task["id"]
    assert upgraded.claim() is None
