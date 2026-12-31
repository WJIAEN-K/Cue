"""Search metadata, TMDB lookup and the destination must agree on the release type."""

import pytest

from cinebridge.connectors import parse_release
from cinebridge.core import Store
from cinebridge.engine import Engine
from cinebridge.media import SeriesIdentity
from cinebridge.tmdb import TmdbLookup

RELEASE = "梦响年代 (2026) NF 1080P & 4K SDR S01全 内封简中"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (RELEASE, "TV/梦响年代(2026)/Season 01"),
        ("梦响年代S01全", "TV/梦响年代(2026)/Season 01"),
        ("梦响年代.S01.1080p", "TV/梦响年代(2026)/Season 01"),
        ("梦响年代 第二季", "TV/梦响年代(2026)/Season 02"),
        ("梦响年代 Season 2", "TV/梦响年代(2026)/Season 02"),
        ("梦响年代S01E02", "TV/梦响年代(2026)/Season 01"),
        ("梦响年代 S01-S03", "TV/梦响年代(2026)"),
        ("梦响年代 更新至12集", "TV/梦响年代(2026)"),
        ("梦响年代 第12集", "TV/梦响年代(2026)"),
        ("梦响年代 [韩剧] 1080p", "TV/梦响年代(2026)"),
        ("梦响年代 动漫 S01全", "Anime/梦响年代 (2026)/Season 01"),
        ("梦响年代 (2026) 4K SDR DTS 5.1", "Movies/梦响年代 (2026)"),
        ("梦响年代 (2026) DS01 电影", "Movies/梦响年代 (2026)"),
    ],
)
def test_media_folder(name, expected):
    assert Store.media_folder("/Root", "梦响年代", 2026, name) == "/Root/" + expected


def test_real_release_uses_tv_even_with_a_cached_movie_miss(tmp_path, monkeypatch):
    store = Store(tmp_path)
    engine = Engine(store)
    store.save_connection(
        {"kind": "guangya", "name": "Test", "config": {"access_token": "test", "root": "/Root"}}
    )
    monkeypatch.setenv("TMDB_API_KEY", "test")
    store.set_setting("tmdb:movie:梦响年代:2026", "none")
    called = []

    def identity(self, title, year, season, **kwargs):
        called.append((title, year, season))
        return SeriesIdentity(title, year, 256726, season)

    monkeypatch.setattr(TmdbLookup, "series_identity", identity)
    item = store.cache_resource(
        dict(parse_release(RELEASE), share_url="https://www.guangyapan.com/s/demo"), "test"
    )
    task = engine.enqueue_resource(item["id"])
    assert called == [("梦响年代", 2026, 1)]
    assert task["folder"] == "/Root/TV/梦响年代(2026)/Season 01"
    assert store.get_setting("tmdb:tv:梦响年代:2026") == "256726"


def test_unmarked_title_can_use_tmdb_tv_match(tmp_path, monkeypatch):
    store = Store(tmp_path)
    engine = Engine(store)
    store.save_connection(
        {"kind": "guangya", "name": "Test", "config": {"access_token": "test", "root": "/Root"}}
    )
    monkeypatch.setenv("TMDB_API_KEY", "test")
    monkeypatch.setattr(TmdbLookup, "lookup", lambda *args: None)
    monkeypatch.setattr(
        TmdbLookup, "series_identity", lambda *args, **kwargs: SeriesIdentity("梦响年代", 2026, 256726, 1)
    )
    item = store.cache_resource(
        {"title": "梦响年代", "year": 2026, "share_url": "https://www.guangyapan.com/s/demo"}, "test"
    )
    assert engine.enqueue_resource(item["id"])["folder"] == "/Root/TV/梦响年代(2026)/Season 01"


def test_patrol_counts_nested_share_editions_once():
    from cinebridge.patrol import scan_library

    def directory(name):
        return {"is_dir": True, "name": name, "path": name}

    class Drive:
        def ls(self, path, only_dirs=False):
            if path == "/Root/TV":
                return [directory("梦响年代 (2026) {tmdb-256726}")]
            if path == "梦响年代 (2026) {tmdb-256726}":
                return [directory("Season 01")]
            if path == "Season 01":
                return [directory("梦响年代 (2026)")]
            if path == "梦响年代 (2026)":
                return [directory("Season 1 1080p"), directory("Season 1 2160p")]
            if path.startswith("Season 1 "):
                return [{"name": f"梦响年代 S01E{i:02d}.mkv", "is_dir": False} for i in range(1, 23)]
            return []

    shows = scan_library(Drive(), "/Root")
    assert shows[0]["present"] == {1: list(range(1, 23))}


def test_patrol_does_not_report_unreadable_folder_as_missing():
    from cinebridge.patrol import scan_library

    class Drive:
        def ls(self, path, only_dirs=False):
            if only_dirs:
                return [{"name": "Show", "path": "Show", "is_dir": True}]
            raise TimeoutError()

    assert not scan_library(Drive(), "/Root")


def test_ambiguous_unmarked_movie_keeps_precedence(tmp_path, monkeypatch):
    engine = Engine(Store(tmp_path))
    monkeypatch.setenv("TMDB_API_KEY", "test")
    queries = []

    def lookup(self, title, year, kind):
        queries.append(kind)
        return 100 if kind == "movie" else 200

    monkeypatch.setattr(TmdbLookup, "lookup", lookup)
    route, tmdb_id = engine._library_metadata("同名作品", 2026, "同名作品 2026 4K")
    assert (route.category, tmdb_id) == ("Movies", 100)
    assert queries == ["movie"]


def test_explicit_season_stays_in_tv_if_tmdb_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("TMDB_API_KEY", "test")
    monkeypatch.setattr(TmdbLookup, "lookup", lambda *args: None)
    monkeypatch.setattr(TmdbLookup, "series_identity", lambda *args, **kwargs: None)
    engine = Engine(Store(tmp_path))
    route, tmdb_id = engine._library_metadata("梦响年代", 2026, RELEASE)
    assert (route.category, route.season, tmdb_id) == ("TV", 1, None)
