from urllib.parse import parse_qs, urlsplit

import pytest

from cinebridge.library_audit import audit_library

TITLE = "梦响年代"
SHOW = "/Mediary Scout/TV/梦响年代(2026)"
SEASON = SHOW + "/Season 01"
WRONG = "/Mediary Scout/Movies/梦响年代 (2026)"


def episode(n, quality=2160):
    return f"S01E{n:02d} {quality}p WEB-DL H265 DDP Atmos.mkv"


def source(folder, entries, recorded=None):
    def request(url):
        if url == "/library":
            return [
                {
                    "title": TITLE,
                    "folder": folder,
                    "downloader_id": "drive",
                    "files": recorded if recorded is not None else list(entries),
                    "share_url": "private",
                }
            ]
        parts = urlsplit(url)
        assert parts.path == "/library/browse"
        args = parse_qs(parts.query)
        assert args["connection_id"] == ["drive"]
        path = args["path"][0]
        children = {}
        for full, size in entries.items():
            if not full.startswith(path + "/"):
                continue
            name, slash, _ = full[len(path) + 1 :].partition("/")
            children[name] = {"name": name, "path": path + "/" + name, "size": size, "is_dir": bool(slash)}
        return {"root": "/Mediary Scout", "items": list(children.values())}

    return request


def test_nested_versions_are_not_missing_episodes():
    files = {
        f"{WRONG}/梦响年代 (2026)/Season 1 {q}p/{TITLE} S01E{n:02d} - 第 {n} 集 - {episode(n, q).split(' ', 1)[1]}": 10
        for n in range(1, 23)
        for q in (1080, 2160)
    }
    report = audit_library(source(WRONG, files), TITLE, tmdb_id=256726, season=1, episodes=22)
    assert not report["ok"]
    assert report["videos"] == 44 and report["names_ok"] == 0
    assert report["folders_ok"] == 0
    assert report["episode_counts"] == {"S01": 22}
    assert report["missing"] == []
    assert report["issues"][0]["expected"] == f"{SEASON}/{episode(1, 1080)}"
    assert "private" not in str(report)


def test_clean_layout_and_separate_history_delta():
    files = {f"{SEASON}/{episode(n)}": 10 for n in range(1, 23)}
    report = audit_library(
        source(SEASON, files, list(files) + ["old.mkv"]), TITLE, tmdb_id=256726, season=1, episodes=22
    )
    assert report["ok"] and not report["issues"]
    assert report["recorded_only"] == 1
    assert report["videos"] == report["folders_ok"] == report["names_ok"] == 22


def test_bad_name_wrong_season_empty_file_and_gap():
    files = {
        SEASON + "/Wrong.S01E01.1080p.MKV": 10,
        SEASON + "/" + episode(2): 0,
        SEASON + "/梦响年代 S02E03 - 第 3 集.mkv": 10,
        SEASON + "/cover.jpg": 10,
    }
    report = audit_library(source(SEASON, files), TITLE, season=1, episodes=3)
    assert not report["ok"] and report["missing"] == [2, 3]
    assert report["videos"] == 3
    assert any("文件名" in i["problems"] for i in report["issues"])
    assert any("空文件" in i["problems"] for i in report["issues"])
    assert any("季号" in i["problems"] for i in report["issues"])


def test_empty_and_unreadable_are_never_success():
    assert not audit_library(source(SEASON, {}), TITLE)["ok"]

    def request(url):
        if url == "/library":
            return source(SEASON, {})(url)
        raise ValueError("unreadable")

    with pytest.raises(ValueError, match="unreadable"):
        audit_library(request, TITLE)


def test_unexpected_episode_and_duplicate_target():
    files = {f"{SEASON}/{episode(1)}": 10, f"{SEASON}/sub/{episode(1)}": 9, f"{SEASON}/{episode(2)}": 6}
    report = audit_library(source(SEASON, files), TITLE, season=1, episodes=1)
    assert report["unexpected"] == [2]
    assert report["collisions"] == 1
    assert not report["ok"]


def test_movie_and_subtitle():
    files = {f"{WRONG}/{TITLE} (2026) - 1080p.mkv": 10, f"{WRONG}/{TITLE} (2026) - 1080p.中字.srt": 8}
    report = audit_library(source(WRONG, files), TITLE, category="Movies", year=2026)
    assert report["ok"] and report["names_ok"] == 2 and report["subtitles"] == 1
