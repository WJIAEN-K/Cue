"""PanSou source + GuangYaPan share-transfer tests."""

from __future__ import annotations

import json

import httpx
from fastapi.testclient import TestClient

from cinebridge.app import create_app
from cinebridge.connectors import PanSouSource, choose_candidate
from cinebridge.guangya import GuangyaDirect

SHARE_URL = "https://www.guangyapan.com/s/1947864096514232347_amtV6IXLP9l33m6z?pwd=ab12"
MAGNET = "magnet:?xt=urn:btih:" + "cd" * 20


def _pansou_payload(results):
    return {"code": 0, "message": "success", "data": {"total": len(results), "results": results}}


def test_pansou_search_filters_to_magnet_guangya_and_quark_share():
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = json.loads(req.content)
        assert body == {"kw": "恶缘", "res": "all"}
        if calls["n"] == 1:
            return httpx.Response(200, json=_pansou_payload([]))
        return httpx.Response(200, json=_pansou_payload([
            {"title": "恶缘 Karma 2025 全6集 2160p 中字", "channel": "tg1", "links": [
                {"type": "guangya", "url": SHARE_URL, "password": "ab12"},
                {"type": "quark", "url": "https://pan.quark.cn/s/xyz"},
                {"type": "magnet", "url": MAGNET},
                {"type": "115", "url": "https://115.com/s/abc"},
            ]},
        ]))

    http = httpx.Client(transport=httpx.MockTransport(handler))
    src = PanSouSource({"url": "http://localhost:8899"}, http=http, sleep=lambda s: None)
    items = src.search("恶缘")
    assert calls["n"] >= 2  # polled until stable
    formats = sorted(i["format"] for i in items)
    assert formats == ["magnet", "share", "share"]
    share = next(i for i in items if i.get("share_brand") == "guangya")
    assert any(i.get("share_brand") == "quark" for i in items)
    assert share["share_url"] == SHARE_URL
    assert share["resolution"] == 2160
    assert src.resolve(share) == SHARE_URL


def test_pansou_zero_hits_and_error_shapes():
    def zero(req):
        return httpx.Response(200, json={"code": 0, "data": {"total": 0}})

    src = PanSouSource({"url": "http://x"}, http=httpx.Client(transport=httpx.MockTransport(zero)),
                       sleep=lambda s: None)
    assert src.search("不存在的片") == []

    def bad(req):
        return httpx.Response(502, text="bad gateway")

    src = PanSouSource({"url": "http://x"}, http=httpx.Client(transport=httpx.MockTransport(bad)),
                       sleep=lambda s: None)
    try:
        src.search("恶缘")
        raise AssertionError("should raise")
    except ValueError as exc:
        assert "PanSou" in str(exc)


def test_choose_candidate_prefers_share_at_equal_quality():
    base = {"title": "恶缘", "name": "恶缘 Karma 2025 2160p 中字", "year": 2025, "resolution": 2160}
    magnet = dict(base, format="magnet", magnet=MAGNET)
    share = dict(base, format="share", share_url=SHARE_URL)
    assert choose_candidate("恶缘", 2025, [magnet, share])["format"] == "share"


def test_guangya_submit_share_flow():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        body = json.loads(req.content or b"{}")
        seen.append(url.rsplit("/", 1)[-1])
        if "get_file_list" in url:
            return httpx.Response(200, json={"code": 0, "msg": "success", "data": {
                "total": 1, "list": [{"fileName": "Cue影音", "fileId": "9", "resType": 2}]}})
        if "get_share_access_token" in url:
            assert body == {"shareId": "1947864096514232347_amtV6IXLP9l33m6z", "code": "ab12"}
            return httpx.Response(200, json={"code": 0, "msg": "success",
                "data": {"accessToken": "share-tok"}})
        if "get_share_page_files_list" in url:
            assert body["accessToken"] == "share-tok"
            return httpx.Response(200, json={"code": 0, "msg": "success", "data": {
                "total": 1, "cursor": 0, "list": [
                    {"fileName": "恶缘", "fileId": "dir1", "resType": 2}]}})
        if "restore_share" in url:
            assert body == {"accessToken": "share-tok", "fileIds": ["dir1"], "parentId": "9"}
            return httpx.Response(200, json={"code": 0, "msg": "success",
                "data": {"taskId": "restore1"}})
        if "get_task_status" in url:
            return httpx.Response(200, json={"code": 0, "msg": "success",
                "data": {"status": 2}})
        raise AssertionError(url)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = GuangyaDirect({"access_token": "tok"}, http=http)
    adapter.submit_share(SHARE_URL, "/Cue影音")
    assert seen[-1] == "get_task_status"


def test_share_task_end_to_end(tmp_path, monkeypatch):
    app = create_app(tmp_path, worker=False, use_default_source=False)
    store, engine = app.state.store, app.state.engine
    conn = store.save_connection({
        "id": "guangya-direct", "name": "光鸭云盘", "kind": "guangya",
        "config": {"access_token": "tok", "root": "/Cue影音"},
    })
    store.save_connection({
        "id": "pansou1", "name": "PanSou", "kind": "pansou",
        "config": {"url": "http://localhost:8899"},
    })

    def pansou_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_pansou_payload([
            {"title": "恶缘 Karma 2025 全6集 2160p 中字", "channel": "tg", "links": [
                {"type": "guangya", "url": SHARE_URL, "password": "ab12"}]},
        ]))

    monkeypatch.setattr(
        "cinebridge.engine.PanSouSource",
        lambda cfg: PanSouSource(cfg, http=httpx.Client(transport=httpx.MockTransport(pansou_handler)),
                                 sleep=lambda s: None),
    )

    class FakeGuangya:
        def __init__(self, cfg, **kw):
            pass

        def prepare(self, folder):
            return "9"

        def submit_share(self, url, folder, password=""):
            assert url == SHARE_URL

        def status(self, info_hash, folder=""):
            return {"status": "finished", "progress": 100.0}

        def media_files(self, folder):
            return [folder + "/恶缘/E01.mkv"]

        def media_files_by_cid(self, cid, prefix=""):
            return []

        def close(self):
            pass

    engine.downloader_factory = lambda c: FakeGuangya(c["config"])
    client = TestClient(app)
    found = client.get("/api/search", params={"q": "恶缘"}).json()
    assert found["items"][0]["format"] == "share"
    task = client.post("/api/tasks", json={
        "resource_id": found["items"][0]["id"], "downloader_id": conn["id"]}).json()
    assert task["magnet"] == SHARE_URL
    engine.tick()
    engine.tick()
    done = store.task(task["id"])
    assert done["status"] == "completed"
    assert done["files"]


def test_house_rules_cn_sub_no_dv_quality_tiers():
    from cinebridge.connectors import choose_candidate as choose

    def cand(name, res):
        return {"title": "沙丘2", "name": name, "year": 2024, "resolution": res, "format": "magnet"}

    dv = cand("沙丘2.2024.2160p.HDR.DV.中字", 2160)
    no_sub = cand("沙丘2.2024.2160p.HDR.10bit", 2160)
    plain4k = cand("沙丘2.2024.2160p.中字", 2160)
    hdr4k = cand("沙丘2.2024.2160p.HDR.中字", 2160)
    hdr10 = cand("沙丘2.2024.2160p.HDR.10bit.中字", 2160)
    p1080 = cand("沙丘2.2024.1080p.中字", 1080)
    assert choose("沙丘2", 2024, [dv, no_sub]) is None
    assert choose("沙丘2", 2024, [p1080, plain4k, hdr4k, hdr10]) is hdr10
    assert choose("沙丘2", 2024, [p1080, plain4k]) is plain4k
    assert choose("沙丘2", 2024, [p1080]) is p1080


def test_media_folder_mediary_layout():
    from cinebridge.core import Store

    assert Store.media_folder("/Cue影音", "沙丘2", 2024, "Dune.Part.Two.2024.2160p") == \
        "/Mediary Scout/Movies/沙丘2 (2024)"
    assert Store.media_folder("/Mediary Scout", "第二个信号", 2026,
                              "第二个信号 (2026) [1080P] [内封简繁] [全8集]") == \
        "/Mediary Scout/TV/第二个信号 (2026)"
    assert Store.media_folder("/Mediary Scout", "信号", 2026, "信号 S02E01") == \
        "/Mediary Scout/TV/信号 (2026)/Season 02"


def test_normalized_media_name_and_rename_flow():
    from cinebridge.guangya import normalized_media_name as n

    assert n("明日乐园", 2026, "Us.in.Wonderland.S01E07.2160p.WEB-DL.HDR.H265.DDP5.1.mkv") == \
        "明日乐园 S01E07 - 第 7 集 - 2160p WEB-DL HDR H265 DDP 5.1.mkv"
    assert n("奥德赛", 2026, "The.Odyssey.2026.2160p.BluRay.REMUX.HDR10.H265.DTS-HD.MA.5.1.mkv") == \
        "奥德赛 (2026) - 2160p BluRay REMUX HDR10 H265 DTS-HD MA 5.1.mkv"
    assert n("第二个信号", 2026, "第二个信号.E03.1080p.WEB-DL.H264.AAC.mkv", 1) == \
        "第二个信号 S01E03 - 第 3 集 - 1080p WEB-DL H264 AAC.mkv"

    renames = []

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        body = json.loads(req.content or b"{}")
        if "get_file_list" in url:
            pid = body.get("parentId", "")
            listing = {
                "": [{"fileName": "Mediary Scout", "fileId": "1", "resType": 2}],
                "1": [{"fileName": "TV", "fileId": "2", "resType": 2}],
                "2": [{"fileName": "第二个信号 (2026)", "fileId": "3", "resType": 2}],
                "3": [
                    {"fileName": "Signal2.E01.1080p.WEB-DL.H264.mkv", "fileId": "f1", "resType": 1, "fileSize": 9},
                    {"fileName": "Signal2.E01.1080p.WEB-DL.H264.中字.ass", "fileId": "f2", "resType": 1, "fileSize": 9},
                ],
            }.get(pid, [])
            return httpx.Response(200, json={"code": 0, "msg": "success",
                "data": {"total": len(listing), "list": listing}})
        if "rename" in url:
            renames.append(body)
            return httpx.Response(200, json={"code": 0, "msg": "success", "data": {}})
        raise AssertionError(url)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    adapter = GuangyaDirect({"access_token": "tok"}, http=http)
    out = adapter.rename_media("/Mediary Scout/TV/第二个信号 (2026)", "第二个信号")
    assert renames[0] == {"fileId": "f1", "newName": "第二个信号 S01E01 - 第 1 集 - 1080p WEB-DL H264.mkv"}
    assert renames[1]["newName"].endswith(".中字.ass")
    assert out[0].endswith("第二个信号 S01E01 - 第 1 集 - 1080p WEB-DL H264.mkv")


def test_tmdb_strict_matching_and_folder_suffix(tmp_path):
    from cinebridge.core import Store
    from cinebridge.tmdb import TmdbLookup, pick_tmdb_id

    results = [
        {"id": 111, "name": "信号", "first_air_date": "2016-01-22", "popularity": 50},
        {"id": 222, "name": "第二个信号", "first_air_date": "2026-12-07", "popularity": 5},
    ]
    assert pick_tmdb_id(results, "第二个信号", 2026, "tv") == 222
    assert pick_tmdb_id(results, "信号", 2026, "tv") is None  # year mismatch
    assert pick_tmdb_id(results, "信号2", 2026, "tv") is None  # no exact title

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/3/search/tv"
        return httpx.Response(200, json={"results": results})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    assert TmdbLookup("key", http=http).lookup("第二个信号", 2026, "tv") == 222
    assert TmdbLookup("", http=http).lookup("第二个信号", 2026, "tv") is None

    assert Store.media_folder("/Mediary Scout", "第二个信号", 2026, "全8集", tmdb_id=222) == \
        "/Mediary Scout/TV/第二个信号 (2026) {tmdb-222}"


def test_quark_share_kept_and_ranked_below_magnet():
    from cinebridge.connectors import PanSouSource, choose_candidate
    from cinebridge.core import parse_quark_share_url

    assert parse_quark_share_url("https://pan.quark.cn/s/abc123?pwd=xy") == ("abc123", "xy")
    assert parse_quark_share_url("https://evilpan.quark.cn/s/abc") is None
    items = PanSouSource._items([{
        "title": "夜校女生 2024 1080p 内封简繁",
        "links": [
            {"type": "quark", "url": "https://pan.quark.cn/s/abc123", "password": ""},
            {"type": "magnet", "url": "magnet:?xt=urn:btih:" + "a" * 40, "password": ""},
        ],
    }])
    assert {i.get("share_brand") for i in items} == {"quark", None}
    best = choose_candidate("夜校女生", 2024, items)
    assert best["format"] == "magnet"  # equal quality: magnet before quark relay


def test_quark_client_share_chain():
    from cinebridge.quark import QuarkClient

    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("/share/sharepage/token"):
            return httpx.Response(200, json={"code": 0, "data": {"stoken": "st"}})
        if path.endswith("/share/sharepage/detail"):
            return httpx.Response(200, json={"code": 0, "data": {"list": [
                {"fid": "f1", "file_name": "movie.mkv", "dir": False, "share_fid_token": "t1"},
                {"fid": "f2", "file_name": "readme.txt", "dir": False, "share_fid_token": "t2"},
            ], "metadata": {"_total": 2}}})
        if path.endswith("/file/download"):
            return httpx.Response(200, json={"code": 0, "data": [
                {"download_url": "https://cdn.example/movie.mkv", "file_name": "movie.mkv", "size": 10}]},
                headers={"set-cookie": "__puus=newval; Path=/"})
        return httpx.Response(404, json={"code": 1, "message": "nope"})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    seen = []
    client = QuarkClient("__pus=abc; __puus=old", http=http, on_cookie_update=seen.append)
    stoken = client.share_token("abc123")
    media = client.share_media_files("abc123", stoken)
    assert [m["file_name"] for m in media] == ["movie.mkv"]
    link = client.download_url("f1")
    assert link["url"].endswith("movie.mkv")
    assert "__puus=newval" in client.cookie and seen  # rotation persisted
