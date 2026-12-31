import pytest

from cinebridge.core import Store
from cinebridge.engine import Engine
from cinebridge.media import media_route
from cinebridge.patrol import parse_show_folder
from cinebridge.tmdb import TmdbLookup

SOURCE = "第二个信号 두번째 시그널"
RELEASE = SOURCE + " (2026) [1080P] [内封简繁] [全8集] [附第1季]"
SHOW = "/Mediary Scout/TV/信号(2016)"


@pytest.fixture
def signal_catalog(monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", "example")
    monkeypatch.setattr(
        TmdbLookup,
        "_search",
        lambda self, kind, params: (
            [
                {"id": 347135, "name": "第二个信号", "original_name": "두번째 시그널"},
                {"id": 64840, "name": "信号", "original_name": "시그널"},
            ]
            if kind == "tv"
            else []
        ),
    )

    def detail(self, tid, **kwargs):
        if tid == 347135:
            return {"name": "第二个信号", "original_name": "두번째 시그널", "first_air_date": "2026-12-07"}
        return {
            "name": "信号",
            "original_name": "시그널",
            "first_air_date": "2016-01-22",
            "seasons": [
                {"season_number": 1, "name": "信号", "air_date": "2016-01-22"},
                {"season_number": 2, "name": "信号2", "air_date": "2026-12-07"},
            ],
            "alternative_titles": {"results": [{"title": "두번째 시그널", "type": "season 2"}]},
        }

    monkeypatch.setattr(TmdbLookup, "tv_detail", detail)


def test_attached_first_season_not_used_as_main_season():
    assert media_route(SOURCE, RELEASE).season is None
    assert (
        Store.media_folder("/Mediary Scout", SOURCE, 2026, RELEASE)
        == "/Mediary Scout/TV/" + SOURCE + "(2026)"
    )
    assert parse_show_folder("信号(2016)")["year"] == 2016
    assert "Movies/信号 (2014)" in Store.media_folder("/Root", "信号", 2014, "电影")
    assert "Movies/信号塔" in Store.media_folder("/Root", "信号塔", 2026)


def test_mixed_pack_routes_to_show_root_even_with_cached_miss(tmp_path, signal_catalog):
    s = Store(tmp_path)
    s.save_connection({"name": "drive", "kind": "guangya", "config": {"access_token": "dummy"}})
    s.set_setting("tmdb:tv:" + SOURCE + ":2026", "none")
    item = s.cache_resource(
        {"title": SOURCE, "year": 2026, "name": RELEASE, "share_url": "https://www.guangyapan.com/s/test"},
        "import",
    )
    assert Engine(s).enqueue_resource(item["id"])["folder"] == SHOW


def test_tmdb_verified_sequel_uses_first_air_date(tmp_path, monkeypatch):
    s = Store(tmp_path)
    s.save_connection({"name": "drive", "kind": "guangya", "config": {"access_token": "dummy"}})
    monkeypatch.setenv("TMDB_API_KEY", "example")
    monkeypatch.setattr(
        TmdbLookup,
        "_search",
        lambda self, kind, params: [{"id": 99, "name": "测试剧", "first_air_date": "2018-01-01"}],
    )
    monkeypatch.setattr(
        TmdbLookup,
        "tv_detail",
        lambda self, tid, **kwargs: {
            "id": 99,
            "name": "测试剧",
            "first_air_date": "2018-01-01",
            "seasons": [{"season_number": 2, "air_date": "2026-01-14"}],
        },
    )
    item = s.cache_resource(
        {
            "title": "测试剧 第二季",
            "year": 2026,
            "name": "测试剧 第二季 (2026) 全8集",
            "share_url": "https://www.guangyapan.com/s/demo",
        },
        "import",
    )
    assert Engine(s).enqueue_resource(item["id"])["folder"] == "/Mediary Scout/TV/测试剧(2018)/Season 02"


def test_episode_tags_override_misleading_outer_folder():
    from cinebridge.series_layout import plan_series

    old = "/Mediary Scout/TV/" + SOURCE + " (2026)/Season 01"
    paths = [
        old
        + "/"
        + SOURCE
        + " (2026)/信号 시그널 (2016)/sub/"
        + SOURCE
        + " S01E01 - 第 1 集 - 2160p H265 AAC.chs.ass",
        old
        + "/"
        + SOURCE
        + " (2026)/信号 시그널 (2016)/"
        + SOURCE
        + " S01E01 - 第 1 集 - 2160p H265 AAC.mkv",
        old + "/" + SOURCE + " (2026)/" + SOURCE + " S02E01 - 第 1 集 - 1080p WEB-DL H264 DDP.mkv",
    ]
    mapping = plan_series(paths, SHOW)
    assert mapping[paths[0]] == SHOW + "/Season 01/S01E01 2160p H265 AAC.chs.ass"
    assert mapping[paths[1]] == SHOW + "/Season 01/S01E01 2160p H265 AAC.mkv"
    assert mapping[paths[2]] == SHOW + "/Season 02/S02E01 1080p WEB-DL H264 DDP.mkv"
    assert all(a == b for a, b in plan_series(mapping.values(), SHOW).items())


def test_ambiguous_episodes_and_name_conflicts_block_moves():
    from cinebridge.series_layout import plan_series

    with pytest.raises(ValueError, match="冲突"):
        plan_series(["/a/S01E01.mkv", "/b/S01E01.mkv"], SHOW)
    with pytest.raises(ValueError, match="集号"):
        plan_series(["/a/movie.mkv"], SHOW)


class FakeDrive:
    def __init__(self):
        self.folders = {}
        self.changes = []

    def prepare(self, folder):
        self.folders.setdefault(folder, [])
        return folder

    def _resolve_id(self, path, create=False):
        if path not in self.folders:
            raise ValueError("光鸭云盘中找不到目录 " + path)
        return path

    def _list_by_parent(self, parent):
        return list(self.folders[parent])

    def _is_dir(self, entry):
        return False

    def submit_share(self, url, folder):
        self.folders[folder] = [
            {"fileName": "original.S01E01.2160p.mkv", "fileId": "a", "fileSize": 10},
            {"fileName": "original.S01E01.2160p.chs.ass", "fileId": "b", "fileSize": 1},
            {"fileName": "original.S02E01.1080p.mkv", "fileId": "c", "fileSize": 9},
        ]

    def status(self, folder):
        assert "/.cue-incoming/" in folder
        return {"status": "finished"}

    def rename_file(self, fid, name):
        self.changes.append(("rename", fid))
        for rows in self.folders.values():
            for row in rows:
                if row["fileId"] == fid:
                    row["fileName"] = name

    def move_files(self, ids, target):
        self.changes.append(("move", target))
        for folder, rows in self.folders.items():
            if folder == target:
                continue
            for row in list(rows):
                if row["fileId"] in ids:
                    rows.remove(row)
                    self.folders[target].append(row)


def test_new_pack_moves_videos_and_subtitles_and_verifies(tmp_path, signal_catalog):
    store = Store(tmp_path)
    store.save_connection({"kind": "guangya", "name": "Test", "config": {"access_token": "test"}})
    drive = FakeDrive()
    engine = Engine(store, downloader_factory=lambda _: drive)
    item = store.cache_resource(
        dict(title=SOURCE, year=2026, name=RELEASE, share_url="https://www.guangyapan.com/s/demo"), "import"
    )
    task = engine.enqueue_resource(item["id"])
    engine.tick()
    task = store.task(task["id"])
    assert task["status"] == "completed"
    assert task["folder"] == SHOW
    assert not task["incoming"]
    assert sorted(task["files"]) == [
        SHOW + "/Season 01/S01E01 2160p.chs.ass",
        SHOW + "/Season 01/S01E01 2160p.mkv",
        SHOW + "/Season 02/S02E01 1080p.mkv",
    ]
    assert len(drive.changes) == 5


def test_preview_and_conflicts_do_not_write():
    from cinebridge.series_layout import organize_series

    drive = FakeDrive()
    drive.submit_share("unused", "/source")
    before = set(drive.folders)
    assert len(organize_series(drive, "/source", SHOW)) == 3
    assert set(drive.folders) == before and not drive.changes
    drive.folders[SHOW + "/Season 02"] = [
        {"fileId": "existing", "fileName": "S02E01 1080p.mkv", "fileSize": 1}
    ]
    with pytest.raises(ValueError, match="同名"):
        organize_series(drive, "/source", SHOW, apply=True)
    assert not drive.changes


def test_unverified_move_is_not_success(tmp_path, signal_catalog):
    store = Store(tmp_path)
    store.save_connection({"kind": "guangya", "name": "Test", "config": {"access_token": "test"}})
    drive = FakeDrive()
    drive.move_files = lambda ids, target: None
    engine = Engine(store, downloader_factory=lambda _: drive)
    item = store.cache_resource(
        dict(title=SOURCE, year=2026, name=RELEASE, share_url="https://www.guangyapan.com/s/demo"), "import"
    )
    task = engine.enqueue_resource(item["id"])
    engine.tick()
    engine.tick()
    assert store.task(task["id"])["status"] == "needs_review"
    assert len(drive.changes) == 2


def test_old_and_new_task_paths_use_canonical_series_name_in_audit():
    from urllib.parse import parse_qs, urlsplit

    from cinebridge.library_audit import audit_library

    entries = [f"{SHOW}/Season {s:02d}/S{s:02d}E01.mkv" for s in (1, 2)]

    def request(url):
        if url == "/library":
            return [{"title": SOURCE, "folder": SHOW, "files": entries, "downloader_id": "d"}]
        folder = parse_qs(urlsplit(url).query)["path"][0]
        children = {}
        for path in entries:
            if not path.startswith(folder + "/"):
                continue
            name, separator, _ = path[len(folder) + 1 :].partition("/")
            children[name] = {
                "name": name,
                "path": folder + "/" + name,
                "is_dir": bool(separator),
                "size": 10,
            }
        return {"root": "/Mediary Scout", "items": list(children.values())}

    assert audit_library(request, "信号")["ok"]
    assert audit_library(request, SOURCE)["ok"]
    assert audit_library(request, "信号", season=2, episodes=1)["ok"]


def test_standalone_season_and_multi_season_without_episode_tags():
    from cinebridge.series_layout import plan_series

    assert list(plan_series(["/incoming/Season 02/EP03.mkv"], SHOW).values()) == [
        SHOW + "/Season 02/S02E03.mkv"
    ]
    assert list(plan_series(["/incoming/第 7 集.mkv"], SHOW, 2).values()) == [SHOW + "/Season 02/S02E07.mkv"]


def test_duplicate_metadata_matches_do_not_merge(monkeypatch):
    tmdb = TmdbLookup("test", http=object())
    monkeypatch.setattr(tmdb, "_search", lambda *a: [{"id": i, "name": "测试剧"} for i in (1, 2)])
    monkeypatch.setattr(
        tmdb,
        "tv_detail",
        lambda i, **kwargs: {
            "name": "测试剧",
            "first_air_date": "2016-03-04",
            "seasons": [{"season_number": 2, "air_date": "2026-01-01"}],
        },
    )
    assert tmdb.series_identity("测试剧", 2026, 2) is None


def test_subtitle_inherits_only_matching_video_stem():
    from cinebridge.series_layout import plan_series

    sub = "/sub/S02E01.chs.ass"
    video = "/S02E01.WEB-DL.1080p.mkv"
    mapping = plan_series([sub, video], SHOW)
    assert mapping[sub] == mapping[video].removesuffix(".mkv") + ".chs.ass"
    with pytest.raises(ValueError, match="字幕"):
        plan_series([sub, video, "/S02E01.2160p.mkv"], SHOW)
    with pytest.raises(ValueError, match="季集号"):
        plan_series(["/Season 01/EP03.mkv"], SHOW, source="/Season 01")
    with pytest.raises(ValueError, match="季集号"):
        plan_series(["/S02E01E02.mkv"], SHOW)
    assert "S02E1000" in next(iter(plan_series(["/S02E1000.mkv"], SHOW).values()))


def test_delayed_restore_separate_from_visible_media(tmp_path, monkeypatch):
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    store = Store(tmp_path)
    store.save_connection({"kind": "guangya", "name": "Test", "config": {"access_token": "test"}})
    drive = FakeDrive()

    def submit(url, folder):
        drive.folders[folder] = [{"fileName": "EP03.mkv", "fileId": "a", "fileSize": 1}]
        return "pending-task-123"

    drive.submit_share = submit
    drive.restore_status = lambda tid: 1
    engine = Engine(store, downloader_factory=lambda _: drive)
    item = store.cache_resource(
        dict(title="测试剧", year=2026, name="测试剧 全8集", share_url="https://www.guangyapan.com/s/test"),
        "import",
    )
    tid = engine.enqueue_resource(item["id"])["id"]
    engine.tick()
    assert store.task(tid)["status"] == "submitted" and not drive.changes
    assert "pending-task-123" not in str(store.tasks())
    assert store.restore_id(tid) == "pending-task-123"
    drive.restore_status = lambda tid: 2
    store.recover()
    Engine(store, downloader_factory=lambda _: drive).tick()
    task = store.task(tid)
    assert task["status"] == "completed" and not task["restore_pending"]
    assert task["files"] == ["/Mediary Scout/TV/测试剧(2026)/Season 01/S01E03.mkv"]


def test_guangya_move_batches_and_status(monkeypatch):
    from cinebridge.guangya import GuangyaDirect

    drive = GuangyaDirect({"access_token": "test"}, http=object())
    moved = []

    def post(path, body):
        if path.endswith("/file/move_file"):
            assert body["parentId"] == "season2"
            moved.append(body["fileIds"])
            return {"data": {"taskId": "move"}}
        assert path.endswith("/get_task_status") and body == {"taskId": "move"}
        return {"data": {"status": 2}}

    monkeypatch.setattr(drive, "_post_api", post)
    ids = [str(i) for i in range(51)]
    drive.move_files(ids, "season2")
    assert moved == [ids[:50], ids[50:]]


def test_legacy_task_apply_and_repeat_is_idempotent(tmp_path, monkeypatch, signal_catalog):
    from cinebridge.series_layout import organize_completed

    store = Store(tmp_path)
    conn = store.save_connection({"kind": "guangya", "name": "Test", "config": {"access_token": "fake"}})
    drive = FakeDrive()
    drive.close = lambda: None
    monkeypatch.setattr("cinebridge.guangya.GuangyaDirect", lambda *a, **k: drive)
    old = "/Mediary Scout/TV/" + SOURCE + " (2026)/Season 01"
    drive.submit_share("unused", old)
    task = store.enqueue_share(SOURCE, "https://www.guangyapan.com/s/test", "", conn["id"], "/Mediary Scout")
    files = [old + "/" + item["fileName"] for item in drive.folders[old]]
    store.update_task(task["id"], folder=old, status="completed", files=files[:-1])
    with pytest.raises(ValueError, match="记录不一致"):
        organize_completed(store, SOURCE, apply=True)
    store.update_task(task["id"], files=files)
    plan = organize_completed(store, SOURCE)
    assert not drive.changes
    assert organize_completed(store, SOURCE, apply=True) == plan
    assert store.task(task["id"])["folder"] == SHOW
    assert set(store.task(task["id"])["files"]) == set(plan.values())
    drive.folders[SHOW] = [
        {"fileId": f"{SHOW}/Season {n:02d}", "fileName": f"Season {n:02d}", "is_dir": True} for n in (1, 2)
    ]
    drive._is_dir = lambda entry: entry.get("is_dir", False)
    drive.changes.clear()
    assert organize_completed(store, SOURCE, apply=True) == {path: path for path in plan.values()}
    assert not drive.changes


def test_renamed_season_with_catalog_alias_uses_same_show_for_new_and_old_tasks(tmp_path, monkeypatch):
    from functools import partial

    from cinebridge.series_layout import canonical_destination
    from cinebridge.tmdb import resolve_series

    store = Store(tmp_path)
    monkeypatch.setenv("TMDB_API_KEY", "example")
    store.save_connection({"kind": "guangya", "name": "Test", "config": {"access_token": "test"}})
    show = {"id": 8001, "name": "北岸", "original_name": "North Shore"}
    seasons = [
        {"season_number": 1, "air_date": "2020-06-01", "name": "北岸"},
        {"season_number": 2, "air_date": "2023-02-01", "name": "潮汐线"},
    ]
    alias = "Low Tide"
    issued = []

    def search(self, kind, params):
        query = params["query"]
        issued.append(query)
        return [show] if kind == "tv" and query in ("北岸", alias) else []

    monkeypatch.setattr(TmdbLookup, "_search", search)
    monkeypatch.setattr(
        TmdbLookup,
        "tv_detail",
        lambda *args, **kwargs: {
            **show,
            "first_air_date": "2019-12-31",
            "seasons": seasons,
            "alternative_titles": {"results": [{"type": "season 2", "title": alias}]},
        },
    )
    engine = Engine(store)
    tasks = []
    for index, (title, year, name) in enumerate(
        (
            ("北岸", 2020, "北岸 2020 全6集"),
            ("潮汐归来 Low Tide", 2023, "潮汐归来 Low Tide 2023 全6集"),
        )
    ):
        item = store.cache_resource(
            {
                "title": title,
                "year": year,
                "name": name,
                "share_url": f"https://www.guangyapan.com/s/test{index}",
            },
            "import",
        )
        tasks.append(engine.enqueue_resource(item["id"]))
    root = "/Mediary Scout/TV/北岸(2020)"
    assert [t["folder"] for t in tasks] == [root + "/Season 01", root + "/Season 02"]
    assert alias in issued and tasks[1]["title"] == "潮汐归来 Low Tide"
    old = "/Mediary Scout/TV/潮汐归来 Low Tide (2023)/Season 01"
    assert canonical_destination(old, [old + "/S02E01.mkv"], partial(resolve_series, store)) == (root, 2)
    assert resolve_series(store, "潮汐归来 Low Tide", 2024, 2) is None


def test_guangya_restores_only_the_best_eligible_files_per_episode(monkeypatch):
    import json

    import httpx

    from cinebridge.guangya import GuangyaDirect
    from cinebridge.series_layout import organize_series

    def file(name, fid):
        return {"fileName": name, "fileId": fid, "resType": 1, "fileSize": 1024}

    def directory(name, fid):
        return {"fileName": name, "fileId": fid, "resType": 2}

    tree = {
        "": [directory("分享目录", "pack")],
        "pack": [directory("4K 内嵌双语字幕", "4k"), directory("1080p", "1080")],
        "4k": [
            file("01.mp4", "4k1"),
            file("02_Dolby.Vision.mp4", "dv2"),
            file("03.仅繁体.mp4", "traditional3"),
        ],
        "1080": [
            file("01.mp4", "1080-1"),
            file("02.mp4", "1080-2"),
            file("03.mp4", "1080-3"),
            directory("字幕", "subs"),
        ],
        "subs": [
            file("01.chs.ass", "sub1"),
            file("02.zh-Hans.en.srt", "sub2"),
            file("03.简中.srt", "sub3"),
            file("02.cht.srt", "other"),
        ],
    }
    selected = {}
    seen = []

    def handler(request):
        body = json.loads(request.content)
        endpoint = request.url.path.rsplit("/", 1)[-1]
        if endpoint == "get_share_access_token":
            data = {"accessToken": "test-share-token"}
        elif endpoint == "get_share_page_files_list":
            files = tree[body["parentId"]]
            data = {"list": files, "total": len(files), "cursor": 0}
        elif endpoint == "restore_share":
            seen.extend(body["fileIds"])
            assert body["parentId"] == "incoming-id"
            data = {"taskId": "restore1"}
        else:
            assert endpoint == "get_task_status"
            data = {"status": 2}
        return httpx.Response(200, json={"code": 0, "data": data})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        client = GuangyaDirect({"access_token": "test"}, http=http)
        monkeypatch.setattr(client, "_resolve_id", lambda path, create=False: "incoming-id")
        client.submit_share(
            "https://www.guangyapan.com/s/demo",
            "/incoming",
            series_destination=SHOW + "/Season 01",
            on_selection=selected.update,
            release_label="1080p & 4K SDR S01全 内封简韩双语字幕",
        )
    assert seen == ["4k1", "1080-2", "sub2", "1080-3", "sub3"]
    assert {row["target"] for row in selected.values()} == {
        SHOW + "/Season 01/" + name
        for name in [
            "S01E01 2160p.mp4",
            "S01E02 1080p.mp4",
            "S01E02 1080p.chs.srt",
            "S01E03 1080p.mp4",
            "S01E03 1080p.chs.srt",
        ]
    }
    drive = FakeDrive()
    drive.folders["/incoming"] = [
        row.copy() for entries in tree.values() for row in entries if row["fileId"] in seen
    ]
    preview = organize_series(drive, "/incoming", SHOW, selection=selected)
    assert set(preview.values()) == {item["target"] for item in selected.values()}
    drive.folders["/incoming"].append(file("unselected.mp4", "extra"))
    with pytest.raises(ValueError, match="不一致"):
        organize_series(drive, "/incoming", SHOW, selection=selected, apply=True)
    assert not drive.changes


def test_share_selection_blocks_unverified_chinese_and_separates_same_names_across_seasons():
    from cinebridge.series_layout import select_share_episodes

    with pytest.raises(ValueError, match="缺少带简体中文字幕"):
        select_share_episodes(
            {
                "/4K/S01E01.mkv": ("4k", 100),
                "/1080p 内嵌双语字幕/S01E01.mkv": ("1080", 80),
            },
            SHOW,
        )
    groups, plan = select_share_episodes(
        {
            "/Season 01/4K 简中/01.mp4": ("s1", 100),
            "/Season 02/1080p 简中/01.mp4": ("s2", 80),
        },
        SHOW,
    )
    assert groups == {"Season 01": ["s1"], "Season 02": ["s2"]}
    assert set(plan) == {"Season 01/01.mp4", "Season 02/01.mp4"}


@pytest.mark.parametrize("alternate_label", ["1080p 内嵌简英双语字幕", ""])
def test_release_subtitles_are_tied_to_the_current_share(tmp_path, monkeypatch, alternate_label):
    from cinebridge.guangya import GuangyaDirect

    store = Store(tmp_path)
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    connection = store.save_connection(
        {"name": "Test", "kind": "guangya", "config": {"access_token": "test"}}
    )
    task = store.enqueue_share(
        "测试剧",
        "https://www.guangyapan.com/s/first",
        "",
        connection["id"],
        "/Mediary Scout",
        year=2026,
        name="S01 全1集 内封简中",
        alternatives=[("https://www.guangyapan.com/s/second", alternate_label)],
    )
    drive = GuangyaDirect({"access_token": "test"}, http=object())
    monkeypatch.setattr(drive, "_resolve_id", lambda path, create=False: "incoming")
    calls = []

    def post(path, body):
        endpoint = path.rsplit("/", 1)[-1]
        if endpoint == "get_share_access_token":
            return {"data": {"accessToken": body["shareId"]}}
        if endpoint == "get_share_page_files_list":
            token = body["accessToken"]
            name = "S01E01.2160p.DV.简中.mkv" if token == "first" else "S01E01.1080p.双语.mkv"
            return {"data": {"list": [{"fileId": token, "fileName": name, "fileSize": 1024, "resType": 1}]}}
        assert endpoint == "restore_share"
        calls.append(body["fileIds"])
        return {"data": {"taskId": "restore2"}}

    monkeypatch.setattr(drive, "_post_api", post)
    monkeypatch.setattr(drive, "restore_status", lambda task_id: 1)
    monkeypatch.setattr("cinebridge.guangya.transfer_checkpoint", lambda delay=0: None)
    Engine(store, downloader_factory=lambda _: drive).tick()
    updated = store.task(task["id"])
    if alternate_label:
        assert calls == [["second"]]
        assert updated["status"] == "submitted" and updated["restore_pending"]
        assert store.restore_id(task["id"]) == "restore2"
        assert set(store.task_selection(task["id"])) == {"S01E01.1080p.双语.mkv"}
    else:
        assert not calls and updated["status"] == "failed"


@pytest.mark.parametrize("label", ["4K 内封繁中 / 1080p 内封简英", "4K Dolby Vision / 1080p SDR 内封简中"])
def test_release_label_scopes_language_and_dolby_vision_to_the_version(label):
    from cinebridge.series_layout import select_share_episodes

    groups, _ = select_share_episodes(
        {"/4K 双语/S01E01.mkv": ("4k", 100), "/1080p 双语/S01E01.mkv": ("1080", 80)},
        SHOW,
        release_label=label,
    )
    assert groups == {"": ["1080"]}
