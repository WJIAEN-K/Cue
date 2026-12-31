"""Shared season parsing and library routing for release names."""

import re
import unicodedata
from typing import NamedTuple

_CN_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def parse_cn_or_int(token: str) -> int | None:
    t = (token or "").strip()
    if not t:
        return None
    if t.isdigit():
        return int(t)
    if t == "十":
        return 10
    if "十" in t:
        parts = t.split("十", 1)
        tens = _CN_DIGITS.get(parts[0], 1) if parts[0] else 1
        ones = _CN_DIGITS.get(parts[1], 0) if parts[1] else 0
        return tens * 10 + ones
    if len(t) == 1 and t in _CN_DIGITS:
        return _CN_DIGITS[t]
    return None


def extract_seasons(text: str) -> set[int]:
    s = unicodedata.normalize("NFKC", text or "")
    seasons: set[int] = set()
    for m in re.finditer(r"全\s*([一二两三四五六七八九十\d]{1,3})\s*季", s):
        n = parse_cn_or_int(m.group(1))
        if n and 1 <= n <= 50:
            seasons.update(range(1, n + 1))
    for m in re.finditer(
        r"第?\s*([一二两三四五六七八九十\d]{1,2})\s*[-~至到]\s*第?\s*([一二两三四五六七八九十\d]{1,2})\s*季",
        s,
    ):
        a, b = parse_cn_or_int(m.group(1)), parse_cn_or_int(m.group(2))
        if a and b and 1 <= a <= b <= 50:
            seasons.update(range(a, b + 1))
    for m in re.finditer(r"第\s*([一二两三四五六七八九十\d]{1,3})\s*季", s):
        n = parse_cn_or_int(m.group(1))
        if n and 1 <= n <= 50:
            seasons.add(n)
    for m in re.finditer(r"(?i)(?<![A-Za-z0-9])S(\d{1,2})\s*[-~]\s*S?(\d{1,2})(?![A-Za-z0-9])", s):
        a, b = int(m.group(1)), int(m.group(2))
        if 1 <= a <= b <= 50:
            seasons.update(range(a, b + 1))
    for m in re.finditer(
        r"(?i)(?:^|[\s._\-\[\]【】()]|(?<=[\u4e00-\u9fff]))S(\d{1,2})(?:E\d{1,3}|(?![A-Za-z0-9]))",
        s,
    ):
        n = int(m.group(1))
        if 1 <= n <= 50:
            seasons.add(n)
    for m in re.finditer(
        r"(?i)(?:(?<![A-Za-z0-9])|(?<=[\u4e00-\u9fff]))Season\s*(\d{1,2})(?![A-Za-z0-9])", s
    ):
        n = int(m.group(1))
        if 1 <= n <= 50:
            seasons.add(n)
    return seasons


class MediaRoute(NamedTuple):
    category: str
    season: int | None = None


_EPISODES = re.compile(
    r"(?:全|更新至|更至|第)\s*[一二两三四五六七八九十百零0-9]+\s*[集话話]|"
    r"(?<![a-z0-9])EP\d{1,4}(?![a-z0-9])|电视剧|连续剧|韩剧|日剧|美剧|英剧|台剧|港剧|国产剧|网剧",
    re.I,
)


def release_year(title, name=""):
    match = re.search(r"\(((?:19|20)\d{2})\)|\b((?:19|20)\d{2})\b", f"{name} {title}")
    return int(match[1] or match[2]) if match else None


def media_route(title: str, name: str = "") -> MediaRoute:
    text = unicodedata.normalize("NFKC", f"{name} {title}")
    seasons = extract_seasons(text)
    # A multi-season pack belongs at the show root, never inside its first season.
    season = next(iter(seasons)) if len(seasons) == 1 and not has_attached_seasons(text) else None
    if re.search(r"动漫|番剧|アニメ", text):
        return MediaRoute("Anime", season)
    if seasons or _EPISODES.search(text):
        return MediaRoute("TV", season)
    return MediaRoute("Movies")


class SeriesIdentity(NamedTuple):
    title: str
    first_year: int
    tmdb_id: int
    season: int | None


def series_base_title(title: str) -> str:
    text = unicodedata.normalize("NFKC", title).strip()
    return (
        re.sub(
            r"(?i)[ ._-]*(?:第[一二两三四五六七八九十0-9]+季|Season *[0-9]{1,2}|(?<![a-z0-9])S[0-9]{1,2}(?:E[0-9]+)?全?)$",
            "",
            text,
        ).strip()
        or text
    )


_ATTACHED_SEASON = re.compile(r"(?:附赠?|含|赠送)\s*(?:第\s*[一二两三四五六七八九十0-9]+\s*季|S[0-9]{1,2})", re.I)


def has_attached_seasons(text):
    return bool(_ATTACHED_SEASON.search(unicodedata.normalize("NFKC", text)))


def primary_season(title, name):
    release = unicodedata.normalize("NFKC", f"{title} {name}")
    seasons = extract_seasons(_ATTACHED_SEASON.sub(" ", release))
    return next(iter(seasons)) if len(seasons) == 1 else None
