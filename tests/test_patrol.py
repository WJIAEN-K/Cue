from cinebridge.ai_pick import ai_pick
from cinebridge.patrol import (
    aired_episodes,
    episode_of,
    missing_episodes,
    parse_show_folder,
    scan_library,
)


def test_parse_show_folder():
    assert parse_show_folder("第二个信号 (2026) {tmdb-347135}") == {
        "title": "第二个信号", "year": 2026, "tmdb_id": 347135,
    }
    assert parse_show_folder("葬送的芙莉莲") == {
        "title": "葬送的芙莉莲", "year": None, "tmdb_id": None,
    }


def test_episode_of():
    assert episode_of("Show S01E07 - 2160p.mkv") == (1, 7)
    assert episode_of("第 12 集.mkv", season_hint=2) == (2, 12)
    assert episode_of("EP03.mkv") == (1, 3)
    assert episode_of("movie.mkv") is None


def test_aired_and_missing():
    detail = {
        "seasons": [
            {"season_number": 1, "episode_count": 8},
            {"season_number": 2, "episode_count": 10},
            {"season_number": 3, "episode_count": 10},
        ],
        "last_episode_to_air": {"season_number": 2, "episode_number": 4},
    }
    aired = aired_episodes(detail)
    assert aired == {1: 8, 2: 4}
    assert missing_episodes({1: list(range(1, 9)), 2: [1, 2, 4]}, aired) == {2: [3]}


class FakeDrive:
    tree = {
        "/Mediary Scout/TV": [
            {"name": "第二个信号 (2026) {tmdb-347135}", "path": "/Mediary Scout/TV/第二个信号 (2026) {tmdb-347135}", "is_dir": True},
        ],
        "/Mediary Scout/TV/第二个信号 (2026) {tmdb-347135}": [
            {"name": "Season 01", "path": "/Mediary Scout/TV/第二个信号 (2026) {tmdb-347135}/Season 01", "is_dir": True},
        ],
        "/Mediary Scout/TV/第二个信号 (2026) {tmdb-347135}/Season 01": [
            {"name": "第二个信号 S01E01 - 第 1 集.mkv", "path": "x", "is_dir": False},
            {"name": "第二个信号 S01E02 - 第 2 集.mkv", "path": "y", "is_dir": False},
            {"name": "poster.jpg", "path": "z", "is_dir": False},
        ],
        "/Mediary Scout/Anime": [],
    }

    def ls(self, path, only_dirs=False):
        return [e for e in self.tree.get(path, []) if e["is_dir"] or not only_dirs]


def test_scan_library():
    shows = scan_library(FakeDrive())
    assert len(shows) == 1
    assert shows[0]["tmdb_id"] == 347135
    assert shows[0]["present"] == {1: [1, 2]}


def test_ai_pick_unconfigured():
    assert ai_pick("", "", "", "ctx", [{"name": "x"}]) is None
    assert ai_pick("https://example.com/v1", "k", "m", "ctx", []) is None
