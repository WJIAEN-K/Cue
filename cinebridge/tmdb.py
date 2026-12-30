"""TMDB lookup for the {tmdb-id} library-folder suffix.

Strict matching only: same media type, year within one year, and the
normalized title must match the result's title/original title. A wrong
id is worse than none (players scrape by it), so anything ambiguous
returns None and the folder simply has no suffix.
"""

from __future__ import annotations

import re
import unicodedata

from .connectors import _discover_system_http_proxy, _get_proxy_client, normalize, pooled_client

TMDB_API_BASE = "https://api.themoviedb.org/3"


def _norm_title(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    text = re.sub(r"第\s*[一二三四五六七八九十\d]+\s*季", "", text)
    text = re.sub(r"\bseason\s*\d+\b", "", text)
    return normalize(text)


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

    def tv_detail(self, tmdb_id: int):
        """Full tv detail (seasons + last_episode_to_air) or None."""
        if not self.api_key or not tmdb_id:
            return None
        try:
            r = self.http.get(
                f"{self.base_url}/tv/{int(tmdb_id)}",
                params={"api_key": self.api_key, "language": "zh-CN"},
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
