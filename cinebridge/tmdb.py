"""Resolve movie IDs and TV series identities from the TMDB catalog."""

from __future__ import annotations

import json
import os
import re
import unicodedata

from .connectors import _discover_system_http_proxy, _get_proxy_client, normalize, pooled_client
from .media import SeriesIdentity, series_base_title

TMDB_API_BASE = "https://api.themoviedb.org/3"


def _norm_title(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    text = re.sub(r"第\s*[一二三四五六七八九十\d]+\s*季", "", text)
    text = re.sub(r"\bseason\s*\d+\b", "", text)
    return normalize(text)


def _title_queries(title):
    # Split bilingual release titles at word boundaries. Keep mixed-script words and digits intact.
    scripts = re.compile(
        r"(?P<cjk>[\u3400-\u9fff\u3040-\u30ff])|(?P<hangul>[\uac00-\ud7a3])|(?P<latin>[a-zA-Z])"
    )
    parts = [""]
    previous = None
    for word in title.split():
        match = scripts.search(word)
        script = match.lastgroup if match else previous
        if previous is not None and script != previous:
            parts.append("")
        parts[-1] = (parts[-1] + " " + word).strip()
        previous = script
    return list(dict.fromkeys([title, *(part for part in parts if len(part) >= 2)]))[:4]


def _title_keys(row):
    return {
        _norm_title(part)
        for field in ("name", "original_name")
        for part in re.split(r"[/／|]", row.get(field) or "")
    } - {""}


def _air_year(value):
    year = str(value or "")[:4]
    return int(year) if year.isdigit() else None


def pick_tmdb_id(results: list, title: str, year, media_type: str):
    want = _norm_title(title)
    if not want:
        return None
    best = None
    for r in results or []:
        if not isinstance(r, dict) or not r.get("id"):
            continue
        date = str(r.get("release_date") or r.get("first_air_date") or "")
        r_year = int(date[:4]) if date[:4].isdigit() else None
        if year and r_year and abs(int(year) - r_year) > 1:
            continue
        names = [
            r.get("title") or r.get("name") or "",
            r.get("original_title") or r.get("original_name") or "",
        ]
        score = 0
        for n in names:
            # TMDB entries often carry composite names like
            # "第二个信号/ 信号2 / 信号 第二季"; match any segment.
            for segment in re.split(r"[/／|]", n):
                nn = _norm_title(segment)
                if nn and nn == want:
                    score = max(score, 2)
                elif nn and (nn in want or want in nn) and min(len(nn), len(want)) >= 2:
                    score = max(score, 1)
        if not score:
            continue
        exact_year = 1 if year and r_year == int(year) else 0
        rank = (score, exact_year, float(r.get("popularity") or 0))
        if best is None or rank > best[0]:
            best = (rank, int(r["id"]))
    # Require an exact normalized-title match; containment alone is too
    # risky for sequels/remakes sharing a title stem.
    if best and best[0][0] >= 2:
        return best[1]
    return None


class TmdbLookup:
    def __init__(self, api_key: str, http=None, base_url: str = TMDB_API_BASE):
        self.api_key = (api_key or "").strip()
        self.base_url = base_url.rstrip("/")
        if http is not None:
            self.http = http
            return
        proxy_url = _discover_system_http_proxy(allow_port_probe=False)
        if proxy_url:
            inner = _get_proxy_client(proxy_url)

            class _NoClose:
                def get(self, *a, **kw):
                    return inner.get(*a, **kw)

                def close(self):
                    pass

            self.http = _NoClose()
        else:
            self.http = pooled_client()

    def lookup(self, title: str, year, media_type: str):
        """media_type: 'movie' or 'tv'. Returns int id or None."""
        if not self.api_key or not title:
            return None
        params = {
            "api_key": self.api_key,
            "query": title,
            "language": "zh-CN",
            "include_adult": "false",
        }
        if year:
            params["year" if media_type == "movie" else "first_air_date_year"] = int(year)
        results = self._search(media_type, params)
        if not results and year:
            # Entries without a release/first-air date vanish when the
            # year filter is set; retry unfiltered, local strict checks
            # in pick_tmdb_id still apply.
            params = {k: v for k, v in params.items() if k not in ("year", "first_air_date_year")}
            results = self._search(media_type, params)
        return pick_tmdb_id(results, title, year, media_type)

    def series_identity(self, title, year, season=None, *, tmdb_id=None):
        """Match a series or a documented season title, using the release date as evidence."""
        release_year = int(year) if str(year).isdigit() else None
        if release_year:
            title = re.sub(rf"\s*\({release_year}\)\s*$", "", title)
        title = series_base_title(title)
        queries = _title_queries(title)
        wanted = {_norm_title(q) for q in queries} - {""}
        ids = {int(tmdb_id)} if tmdb_id else self._series_candidates(queries, wanted)
        matches = []
        for tid in ids:
            detail = self.tv_detail(tid, aliases=True) or {}
            seasons = [s for s in detail.get("seasons") or [] if s.get("season_number", 0) > 0]
            first_season = next((s for s in seasons if s["season_number"] == 1), {})
            first = _air_year(first_season.get("air_date")) or _air_year(detail.get("first_air_date"))
            if not first or not detail.get("name"):
                continue
            if tmdb_id:
                matches.append((1, SeriesIdentity(detail["name"], first, tid, season)))
                continue
            main = _title_keys(detail)
            alternate = detail.get("alternative_titles", {}).get("results", [])
            for entry in alternate:
                if not re.search(r"(?i)\bseason\s*\d+\b", entry.get("type") or ""):
                    main.add(_norm_title(entry.get("title", "")))
            for row in seasons or [{"season_number": 1, "air_date": detail.get("first_air_date")}]:
                number = row["season_number"]
                if season and number != season:
                    continue
                aired = _air_year(row.get("air_date"))
                names = _title_keys(row)
                names.update(
                    _norm_title(entry.get("title", ""))
                    for entry in alternate
                    if re.fullmatch(rf"(?i)season\s*0*{number}", (entry.get("type") or "").strip())
                )
                # A season-specific alias and release year are stronger evidence than a standalone search result.
                year_matches = release_year is not None and aired == release_year
                if number > 1 and (names - main) & wanted and year_matches:
                    rank = 2
                elif ((main | names) & wanted and year_matches) or (
                    wanted & main and (not release_year or (season and first == release_year))
                ):
                    rank = 1
                else:
                    continue
                matches.append((rank, SeriesIdentity(detail["name"], first, tid, number)))
        if not matches:
            return None
        strongest = max(rank for rank, _ in matches)
        identities = [identity for rank, identity in matches if rank == strongest]
        if len({identity.tmdb_id for identity in identities}) != 1:
            return None
        return identities[0]._replace(season=identities[0].season if len(identities) == 1 else None)

    def _series_candidates(self, queries, wanted):
        ids = {}
        for query in queries:
            rows = self._search(
                "tv",
                {
                    "api_key": self.api_key,
                    "query": query,
                    "language": "zh-CN",
                    "include_adult": "false",
                },
            )
            for index, row in enumerate(rows):
                if row.get("id") and (index < 3 or _title_keys(row) & wanted):
                    ids[row["id"]] = None
        return ids

    def tv_detail(self, tmdb_id: int, *, aliases=False):
        """Full tv detail (seasons + last_episode_to_air) or None."""
        if not self.api_key or not tmdb_id:
            return None
        params = {"api_key": self.api_key, "language": "zh-CN"}
        if aliases:
            params["append_to_response"] = "alternative_titles"
        try:
            r = self.http.get(
                f"{self.base_url}/tv/{int(tmdb_id)}",
                params=params,
                timeout=10.0,
                follow_redirects=True,
            )
            r.raise_for_status()
            return r.json()
        except Exception:
            return None

    def _search(self, media_type, params):
        try:
            r = self.http.get(
                f"{self.base_url}/search/{media_type}",
                params=params,
                timeout=10.0,
                follow_redirects=True,
            )
            r.raise_for_status()
            return r.json().get("results") or []
        except Exception:
            return []


def resolve_series(store, title, year, season=None, *, tmdb_id=None):
    """Share successful catalog matches between ingestion, organization and audits."""
    key = f"tmdb:series:{title}:{year}:{season}:{tmdb_id}"
    cached = store.get_setting(key, "")
    if cached:
        return SeriesIdentity(*json.loads(cached))
    api_key = (os.environ.get("TMDB_API_KEY") or store.get_secret_setting("tmdb_api_key", "")).strip()
    if not api_key or not title:
        return None
    identity = TmdbLookup(api_key).series_identity(title, year, season, tmdb_id=tmdb_id)
    if identity:
        store.set_setting(key, json.dumps(identity, ensure_ascii=False))
        store.set_setting(f"tmdb:tv:{identity.title}:{identity.first_year}", identity.tmdb_id)
    return identity
