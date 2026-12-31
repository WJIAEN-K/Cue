"""Missing-episode patrol (borrowed idea: Mediary Scout's 定时巡检补缺).

Scans the Guangya library's TV/Anime folders, parses which episodes are
already on the drive, asks TMDB how many have aired, and reports the
gaps so the engine can search + ingest them under the house rules.
"""

from __future__ import annotations

import re

from .media import extract_seasons

_FOLDER_RE = re.compile(
    r"^(?P<title>.+?)(?:\s*\((?P<year>(?:19|20)\d{2})\))?(?:\s*\{tmdb-(?P<tmdb>\d+)\})?\s*$"
)
_EP_PATTERNS = (
    re.compile(r"[Ss](\d{1,2})[Ee](\d{1,4})(?!\d)"),
    re.compile(r"第\s*(\d{1,4})\s*[集话話]"),
    re.compile(r"(?<![a-z0-9])EP?\s*(\d{1,4})(?![a-z0-9])", re.I),
)
_MEDIA_EXTS = (".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".m2ts", ".iso", ".wmv", ".flv", ".webm", ".rmvb")


def parse_show_folder(name: str) -> dict:
    m = _FOLDER_RE.match((name or "").strip())
    if not m:
        return {"title": (name or "").strip(), "year": None, "tmdb_id": None}
    return {
        "title": m.group("title").strip(),
        "year": int(m.group("year")) if m.group("year") else None,
        "tmdb_id": int(m.group("tmdb")) if m.group("tmdb") else None,
    }


def episode_of(filename: str, season_hint: int = 1):
    """Return (season, episode) or None for a media filename."""
    name = filename or ""
    m = _EP_PATTERNS[0].search(name)
    if m:
        return int(m.group(1)), int(m.group(2))
    for pat in _EP_PATTERNS[1:]:
        m = pat.search(name)
        if m:
            return season_hint, int(m.group(1))
    return None


def _scan_show(drive, folder: str) -> dict[int, set[int]] | None:
    """Allow nested show/season/quality folders without treating partial scans as gaps."""
    present: dict[int, set[int]] = {}
    pending = [(folder, 1, 0)]
    visited = set()
    while pending:
        path, hint, depth = pending.pop()
        if path in visited:
            continue
        if depth > 5 or len(visited) >= 200:
            return None
        visited.add(path)
        try:
            entries = drive.ls(path)
        except Exception:
            return None
        for item in entries:
            name = item["name"]
            if item["is_dir"]:
                seasons = extract_seasons(name)
                season = next(iter(seasons)) if len(seasons) == 1 else hint
                pending.append((item["path"], season, depth + 1))
            elif name.lower().endswith(_MEDIA_EXTS):
                episode = episode_of(name, hint)
                if episode:
                    present.setdefault(episode[0], set()).add(episode[1])
    return present


def scan_library(drive, root: str = "/Mediary Scout") -> list[dict]:
    """List TV/Anime shows on the drive with present episodes per season."""
    shows = []
    for category in ("TV", "Anime"):
        try:
            entries = drive.ls(f"{root}/{category}", only_dirs=True)
        except Exception:
            continue
        for entry in entries:
            info = parse_show_folder(entry["name"])
            present = _scan_show(drive, entry["path"])
            if present is None:
                continue
            shows.append(
                {
                    **info,
                    "category": category,
                    "folder": entry["path"],
                    "present": {s: sorted(eps) for s, eps in present.items()},
                }
            )
    return shows


def aired_episodes(tmdb_detail: dict) -> dict[int, int]:
    """Map season -> aired episode count from a TMDB tv detail payload."""
    seasons = {}
    for s in tmdb_detail.get("seasons") or []:
        num = int(s.get("season_number") or 0)
        count = int(s.get("episode_count") or 0)
        if num >= 1 and count > 0:
            seasons[num] = count
    last = tmdb_detail.get("last_episode_to_air") or {}
    last_season = int(last.get("season_number") or 0)
    last_ep = int(last.get("episode_number") or 0)
    if last_season >= 1 and last_ep > 0:
        # The current season may not have aired all its listed episodes.
        for num in list(seasons):
            if num > last_season:
                del seasons[num]
            elif num == last_season:
                seasons[num] = min(seasons[num], last_ep)
        seasons.setdefault(last_season, last_ep)
    return seasons


def missing_episodes(present: dict, aired: dict) -> dict[int, list[int]]:
    missing = {}
    for season, count in sorted(aired.items()):
        have = set(present.get(season) or present.get(str(season)) or [])
        gaps = [ep for ep in range(1, count + 1) if ep not in have]
        if gaps:
            missing[season] = gaps
    return missing
