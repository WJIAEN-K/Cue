import contextlib
import contextvars
import inspect
import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import CancelledError
from datetime import datetime
from zoneinfo import ZoneInfo

from .connectors import (
    DoubanRateLimitError,
    DoubanSource,
    GatewaySource,
    JsonSource,
    PanSouSource,
    rank_candidates,
    safe_poster_url,
)
from .core import TRANSFER_CANCEL, is_safe_user_error, parse_quark_share_url, transfer_checkpoint
from .guangya import GuangyaAuthError, GuangyaDirect, ShareUnavailable

DRIVE_KINDS = ("guangya", "cd2")
SOURCE_KINDS = ("gateway", "json", "pansou")
DEFAULT_PUBLIC_GATEWAY = "https://cue-api.nyork.cn"
BUILTIN_SOURCE_ID = "builtin-gateway"


def _default_downloader(connection, on_config_update=None):
    if connection["kind"] != "guangya":
        raise ValueError("请先连接光鸭云盘")
    return GuangyaDirect(connection["config"], on_config_update=on_config_update)


class Engine:
    SEARCH_CACHE_TTL = 120.0

    def __init__(self, store, downloader_factory=None, default_gateway: str = ""):
        self.store = store
        self.downloader_factory = downloader_factory or self._make_downloader
        self.default_gateway = (default_gateway or "").strip()
        self.lock = threading.RLock()
        self._tick_lock = threading.Lock()
        self._transfers: dict[str, threading.Event] = {}
        self._search_waiting_lock = threading.Lock()
        self._search_pending = False
        self._syncing_sids: set[str] = set()
        self._search_cache: dict[tuple, tuple[float, list[dict]]] = {}
        self._verify_retries: dict[str, int] = {}
        self._last_auth_event_ts = 0.0
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.last_tick = 0
        self.worker_error = ""

    def _make_downloader(self, connection):
        cid = connection.get("id", "")
        return _default_downloader(
            connection,
            on_config_update=lambda updates: self.store.update_connection_config(cid, updates),
        )

    def wake(self):
        self.wake_event.set()

    def stop(self):
        self.stop_event.set()
        self.wake_event.set()

    def _builtin_source_conn(self) -> dict:
        tok = (
            os.environ.get("CUE_DEFAULT_GATEWAY_TOKEN")
            or os.environ.get("CUE_SOURCE_TOKEN")
            or ""
        ).strip()
        return {
            "id": BUILTIN_SOURCE_ID,
            "name": "云端片源网关",
            "kind": "gateway",
            "config": {"url": self.default_gateway or DEFAULT_PUBLIC_GATEWAY, "token": tok},
            "enabled": True,
        }

    def source(self, connection):
        return {"json": JsonSource, "gateway": GatewaySource, "pansou": PanSouSource}[connection["kind"]](
            connection["config"]
        )

    def search(self, query):
        results = self.store.imported_resources(query)
        errors = []
        active_sources = [
            c
            for c in self.store.connections(private=True)
            if c["kind"] in SOURCE_KINDS and c["enabled"]
        ]
        if not active_sources and self.default_gateway:
            active_sources = [self._builtin_source_conn()]
        if not active_sources:
            return {"items": results, "errors": errors}

        q_clean = query.strip()
        cache_key = (
            q_clean.casefold(),
            tuple(
                (c["id"], c["kind"], c["config"].get("url", ""), c["config"].get("root", ""))
                for c in active_sources
            ),
        )
        now = time.time()
        with self.lock:
            cached = self._search_cache.get(cache_key)
            if cached and now - cached[0] < self.SEARCH_CACHE_TTL:
                return {"items": results + [dict(x) for x in cached[1]], "errors": []}

        # 若搜索词是“中文 + 空格 + 数字”（如 "沙丘 2"），优先用紧凑词 "沙丘2" 补充检索避免网关空格分词丢失主片源
        compact_q = re.sub(r"([\u4e00-\u9fff])\s+(\d+)\b", r"\1\2", q_clean)
        query_variants = [compact_q, q_clean] if compact_q != q_clean else [q_clean]

        remote_items = []
        for c in active_sources:
            source = self.source(c)
            merged_raw = []
            seen_urls = set()
            last_exc: Exception | None = None
            try:
                for idx_q, qv in enumerate(query_variants):
                    try:
                        batch = source.search(qv)
                    except Exception as exc:
                        last_exc = exc
                        if idx_q == 0 and len(query_variants) > 1:
                            continue
                        break
                    for item in batch:
                        url = item.get("share_url")
                        if not url or url in seen_urls:
                            continue
                        seen_urls.add(url)
                        merged_raw.append(item)
                    # 紧凑片名（如“沙丘2”）已命中充足片源时，无需再发第二次带空格的冗余慢请求
                    if idx_q == 0 and len(merged_raw) >= 5:
                        break
                if merged_raw:
                    remote_items.extend(self.store.cache_resources(merged_raw, c["id"]))
                elif last_exc is not None:
                    raise last_exc
            except Exception as exc:
                msg = (
                    str(exc)
                    if is_safe_user_error(exc)
                    else "搜索失败，请检查片源连接或网络"
                )
                errors.append({"source": c["name"], "message": msg})
            finally:
                source.http.close()

        if not errors:
            with self.lock:
                if len(self._search_cache) >= 128:
                    cutoff = time.time() - self.SEARCH_CACHE_TTL
                    self._search_cache = {k: v for k, v in self._search_cache.items() if v[0] > cutoff}
                    if len(self._search_cache) >= 128:
                        oldest = min(self._search_cache, key=lambda k: self._search_cache[k][0])
                        self._search_cache.pop(oldest, None)
                self._search_cache[cache_key] = (time.time(), [dict(x) for x in remote_items])

        results.extend(remote_items)
        return {"items": results, "errors": errors}

    def tmdb_id_for(self, title, year, name=""):
        """Strict TMDB id lookup with a persistent cache; None when no
        API key is configured or no confident match exists."""
        api_key = (os.environ.get("TMDB_API_KEY") or self.store.get_secret_setting("tmdb_api_key", "")).strip()
        if not api_key or not title:
            return None
        haystack = f"{name} {title}"
        is_tv = bool(
            re.search(r"(?i)\bS\d{1,2}E\d{1,3}\b|全\s*\d+\s*集|第\s*\d+\s*季|Season\s*\d+", haystack)
        )
        media_type = "tv" if is_tv else "movie"
        cache_key = f"tmdb:{media_type}:{title}:{year or ''}"
        cached = self.store.get_setting(cache_key, "")
        if cached:
            return int(cached) if cached.isdigit() else None
        from .tmdb import TmdbLookup

        tmdb_id = TmdbLookup(api_key).lookup(title, year, media_type)
        self.store.set_setting(cache_key, str(tmdb_id) if tmdb_id else "none")
        return tmdb_id

    # -- AI candidate selection -------------------------------------------
    def ai_config(self):
        base = (os.environ.get("CUE_AI_BASE_URL") or self.store.get_setting("ai_base_url", "")).strip()
        model = (os.environ.get("CUE_AI_MODEL") or self.store.get_setting("ai_model", "")).strip()
        key = (os.environ.get("CUE_AI_API_KEY") or self.store.get_secret_setting("ai_api_key", "")).strip()
        return base, key, model

    def pick_candidates(self, title, year, pool, context=""):
        """AI may promote a compliant source within the preferred drive only."""
        shares = [item for item in pool if item.get("format") == "share" and item.get("share_url")]
        ranked = rank_candidates(title, year, shares, allow_single_episode=False)
        if not ranked:
            return []
        base, key, model = self.ai_config()
        if base and model:
            from .ai_pick import ai_pick

            preferred = [r for r in ranked if r.get("share_brand") == ranked[0].get("share_brand")]
            ctx = context or f"目标作品：《{title}》({year or '年份未知'})"
            picked = ai_pick(base, key, model, ctx, preferred)
            if picked in preferred:
                ranked.remove(picked)
                ranked.insert(0, picked)
        return ranked

    def pick_candidate(self, title, year, pool, context=""):
        ranked = self.pick_candidates(title, year, pool, context)
        return ranked[0] if ranked else None

    def local_relay_enabled(self):
        return self.store.get_setting("local_relay_enabled", "0") == "1"

    # -- missing-episode patrol -------------------------------------------
    def patrol(self, force: bool = False) -> dict:
        """Scan library TV/Anime, compare with TMDB aired episodes, and
        enqueue gap-filling sources. Runs at most daily unless forced."""
        now = time.time()
        last = float(self.store.get_setting("patrol_last", "0") or 0)
        if not force and now - last < 24 * 3600:
            return {"skipped": True}
        if getattr(self, "_patrol_lock", None) is None:
            self._patrol_lock = threading.Lock()
        if not self._patrol_lock.acquire(blocking=False):
            return {"skipped": True, "reason": "巡检进行中"}
        try:
            return self._patrol_inner(now)
        finally:
            self._patrol_lock.release()

    def _patrol_inner(self, now: float) -> dict:
        from .patrol import aired_episodes, missing_episodes, scan_library
        from .tmdb import TmdbLookup

        report = {"shows": 0, "gaps": 0, "enqueued": 0, "details": []}
        drive_conns = [
            c for c in self.store.connections(private=True)
            if c["kind"] == "guangya" and c["enabled"]
        ]
        api_key = (os.environ.get("TMDB_API_KEY") or self.store.get_secret_setting("tmdb_api_key", "")).strip()
        if not drive_conns or not api_key:
            report["reason"] = "需要光鸭连接 + TMDB key 才能巡检"
            self.store.set_setting("patrol_last", str(now))
            return report
        conn = drive_conns[0]
        root = conn["config"].get("root", "/Mediary Scout")
        drive = self.downloader_factory(conn)
        tmdb = TmdbLookup(api_key)
        active_folders = {
            t["folder"] for t in self.store.tasks()
            if t["status"] in ("queued", "submitting", "submitted", "downloading", "needs_review")
        }
        try:
            shows = scan_library(drive, root)
        finally:
            if hasattr(drive, "close"):
                drive.close()
        for show in shows:
            if self.stop_event.is_set():
                break
            tmdb_id = show["tmdb_id"] or self.tmdb_id_for(
                show["title"], show["year"], f"{show['title']} Season 1"
            )
            if not tmdb_id:
                continue
            detail = tmdb.tv_detail(tmdb_id)
            if not detail:
                continue
            report["shows"] += 1
            gaps = missing_episodes(show["present"], aired_episodes(detail))
            if not gaps:
                continue
            report["gaps"] += sum(len(v) for v in gaps.values())
            gap_text = "、".join(
                f"S{s:02d}缺{','.join(str(e) for e in eps[:12])}" for s, eps in gaps.items()
            )
            if show["folder"] in active_folders or any(
                f.startswith(show["folder"]) for f in active_folders
            ):
                report["details"].append(f"{show['title']} {gap_text}（已有任务在跑）")
                continue
            pool = (self.search(show["title"]).get("items") or [])
            candidates = self.pick_candidates(
                show["title"], show["year"], pool,
                context=f"目标作品：《{show['title']}》({show['year'] or ''})，巡检补缺：{gap_text}",
            )
            if not candidates:
                report["details"].append(f"{show['title']} {gap_text}（无合规源，下轮重试）")
                continue
            try:
                self.enqueue_resource(candidates[0]["id"], conn["id"], alternatives=candidates[1:])
                report["enqueued"] += 1
                report["details"].append(f"{show['title']} {gap_text}（已入队补缺）")
            except Exception as exc:
                report["details"].append(f"{show['title']} {gap_text}（入队失败：{exc}）")
        self.store.set_setting("patrol_last", str(now))
        self.store.set_setting("patrol_report", json.dumps(report, ensure_ascii=False))
        if report["enqueued"]:
            self.wake()
        self.store.event(
            f"巡检完成：{report['shows']} 部剧，缺 {report['gaps']} 集，补缺入队 {report['enqueued']} 个"
        )
        return report

    def enqueue_resource(self, rid, downloader_id="", *, alternatives=()):
        if not downloader_id:
            downloader_id = next(
                (c["id"] for c in self.store.connections() if c["kind"] == "guangya" and c["enabled"]), ""
            )
        item = self.store.resource(rid)
        c = self.store.connection(downloader_id, private=True)
        if not item or item.get("format") != "share" or not c or c["kind"] != "guangya" or not c["enabled"]:
            raise ValueError("请选择有效的分享链接和已启用的光鸭云盘连接")
        return self.store.enqueue_share(
            item["title"],
            item["share_url"],
            item.get("share_password", ""),
            c["id"],
            c["config"].get("root", "/Mediary Scout"),
            year=item.get("year"),
            name=item.get("name", ""),
            tmdb_id=self.tmdb_id_for(item["title"], item.get("year"), item.get("name", "")),
            alternatives=[entry["share_url"] for entry in alternatives],
        )

    def cancel_task(self, tid):
        with self.lock:
            self.store.cancel_task(tid)
            signal = self._transfers.get(tid)
            if signal:
                signal.set()

    def unbind_guangya(self):
        with self.lock:
            self.store.unbind_guangya()
            for signal in self._transfers.values():
                signal.set()

    @contextlib.contextmanager
    def _transfer_scope(self, task):
        tid = task["id"]
        signal = threading.Event()
        with self.lock:
            current = self.store.task(tid)
            if not current or current["status"] != task["status"]:
                signal.set()
            self._transfers[tid] = signal
        token = TRANSFER_CANCEL.set(signal)
        try:
            transfer_checkpoint()
            yield
        finally:
            TRANSFER_CANCEL.reset(token)
            with self.lock:
                self._transfers.pop(tid, None)

    def quark_client(self):
        cookie = (os.environ.get("QUARK_COOKIE") or self.store.get_secret_setting("quark_cookie", "")).strip()
        if not cookie:
            raise ValueError("夸克源转存需要先绑定夸克账号（高级设置扫码或粘贴 cookie）")
        from .quark import QuarkClient

        return QuarkClient(
            cookie,
            on_cookie_update=lambda c: self.store.set_secret_setting("quark_cookie", c),
        )

    def _submit_sources(self, task, remote):
        """Only move to a different release before any file has been committed."""
        tid = task["id"]
        urls = self.store.task_sources(task)
        fallback = None
        reason = "没有可用的分享链接"
        with contextlib.ExitStack() as stack:
            quark = None
            for index, url in enumerate(urls, 1):
                transfer_checkpoint()
                if not self.store.select_task_source(tid, url):
                    continue
                parsed = parse_quark_share_url(url)
                prefix = f"片源 {index}/{len(urls)} · " if len(urls) > 1 else ""
                if not parsed:
                    self._update_active_task(tid, message=prefix + "正在光鸭直接转存")
                    try:
                        remote.submit_share(url, task["folder"])
                    except ShareUnavailable as exc:
                        reason = str(exc)
                        continue
                    return "光鸭直接转存"

                if quark is None:
                    quark = self.quark_client()
                    stack.callback(quark.http.close)
                pwd_id, passcode = parsed
                self._update_active_task(tid, message=prefix + "正在读取夸克分享信息")
                try:
                    stoken = quark.share_token(pwd_id, passcode)
                    media = quark.share_media_files(pwd_id, stoken)
                except ValueError as exc:
                    if "cookie" in str(exc).lower():
                        raise
                    reason = "夸克分享不可用，请检查链接或提取码"
                    continue
                if not media:
                    reason = "夸克分享里没有找到媒体文件"
                    continue
                # Try the largest video first. An early miss lets us switch releases
                # without leaving subtitles or episodes from a different release behind.
                media.sort(key=lambda item: int(item.get("size") or 0), reverse=True)
                try:
                    hashes = quark.share_md5s(pwd_id, stoken, media)
                except ValueError as exc:
                    if "cookie" in str(exc).lower():
                        raise
                    hashes = {}
                self._update_active_task(tid, message=prefix + "正在尝试夸克 MD5 秒传")
                missing = self._instant_files(remote, task, media, hashes, stop_on_first_miss=True)
                if not missing:
                    return "夸克 MD5 秒传"
                if len(missing) < len(media):
                    # At least one hit: do not mix versions. Relay only the missing files.
                    if not self.local_relay_enabled():
                        raise ValueError(
                            f"秒传部分成功，{len(missing)}/{len(media)} 个文件未命中，本地中转已关闭"
                        )
                    self._relay_missing_files(quark, pwd_id, stoken, missing, task, remote)
                    return "夸克秒传及本地中转"
                if fallback is None:
                    fallback = (url, pwd_id, stoken, media, hashes)
                    reason = "光鸭秒传未命中" if hashes.get(media[0]["fid"]) else "未获取到有效的文件 MD5"

            if fallback is None:
                raise ValueError(reason)
            if not self.local_relay_enabled():
                raise ValueError(f"{reason}，本地中转已关闭，请更换片源")
            url, pwd_id, stoken, media, hashes = fallback
            if not self.store.select_task_source(tid, url):
                transfer_checkpoint()
                raise ValueError("该分享已有入库任务")
            # Exhaust instant options for the rest of the chosen release before relaying.
            missing = media[:1] + self._instant_files(remote, task, media[1:], hashes)
            self._relay_missing_files(quark, pwd_id, stoken, missing, task, remote)
            return "夸克本地中转"

    @staticmethod
    def _instant_files(remote, task, media, hashes, *, stop_on_first_miss=False):
        missing = []
        for index, item in enumerate(media):
            transfer_checkpoint()
            digest = hashes.get(item["fid"])
            if digest and remote.try_instant_upload(
                task["folder"], item["file_name"], int(item["size"]), digest
            ):
                continue
            if index == 0 and stop_on_first_miss:
                return media
            missing.append(item)
        return missing

    def _relay_missing_files(self, quark, pwd_id, stoken, media, task, remote):
        transfer_checkpoint()
        if not self.local_relay_enabled():
            raise ValueError("本地中转已关闭")
        self._update_active_task(task["id"], message="秒传未命中，正在准备本地中转")
        staging = quark.ensure_folder("Cue中转")
        before = {i["fid"] for i in quark.list_own(staging)}
        task_id = quark.save_share(pwd_id, stoken, media, to_pdir_fid=staging)
        if not quark.poll_task(task_id):
            raise ValueError("夸克转存超时，请稍后重试")
        names = {item.get("file_name") for item in media}
        saved = [
            item for item in quark.list_own(staging)
            if not item.get("dir") and item.get("file_name") in names and item["fid"] not in before
        ]
        if len(saved) != len(media):
            raise ValueError("夸克中转文件数量不符，请核对中转目录")
        try:
            for item in saved:
                transfer_checkpoint()
                if not self.local_relay_enabled():
                    raise ValueError("本地中转已关闭")
                link = quark.download_url(item["fid"])
                self._relay_to_guangya(quark, link, item, task, remote)
        finally:
            # Cleanup may run after cancellation. Never delete pre-existing files by name.
            token = TRANSFER_CANCEL.set(None)
            try:
                with contextlib.suppress(Exception):
                    quark.delete_files([i["fid"] for i in saved])
            finally:
                TRANSFER_CANCEL.reset(token)

    def _relay_to_guangya(self, quark, link, item, task, remote):
        """Download a Quark CDN file (headers required; Guangya's offline
        fetcher cannot send them and gets refused — live-verified
        2026-12-30) and upload it into the Guangya library folder."""
        import os
        import tempfile

        name = item.get("file_name") or link["file_name"] or "relay.bin"
        fd, tmp = tempfile.mkstemp(prefix="cue-relay-", suffix=os.path.splitext(name)[1])
        os.close(fd)
        try:
            transfer_checkpoint()
            if not self._update_active_task(task["id"], message="正在从夸克下载到本机"):
                raise CancelledError()
            self._parallel_download(quark, link, tmp)
            transfer_checkpoint()
            if not self._update_active_task(task["id"], message="夸克文件已下载，正在上传光鸭"):
                raise CancelledError()
            transfer_checkpoint()
            remote.upload_file(tmp, task["folder"], name=name)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    @staticmethod
    def _parallel_download(quark, link, tmp, connections: int = 4):
        """Range-parallel download; Quark CDN is slow per connection."""
        import httpx

        size = int(link.get("size") or 0)
        headers = link["headers"]
        transfer_checkpoint()
        if size <= 0:
            with quark.http.stream(
                "GET", link["url"], headers=headers,
                timeout=httpx.Timeout(15.0), follow_redirects=True,
            ) as r:
                if r.status_code >= 300:
                    raise ValueError(f"夸克直链下载失败（HTTP {r.status_code}）")
                with open(tmp, "wb") as fh:
                    for chunk in r.iter_bytes():
                        transfer_checkpoint()
                        fh.write(chunk)
            return
        with open(tmp, "wb") as fh:
            fh.truncate(size)
        seg = (size + connections - 1) // connections
        errors: list = []

        def worker(i):
            start = i * seg
            end = min(size - 1, start + seg - 1)
            for attempt in range(4):
                try:
                    transfer_checkpoint()
                    _download_segment(start, end)
                    return
                except CancelledError:
                    return
                except Exception as exc:
                    if attempt == 3:
                        errors.append(exc)
                    else:
                        try:
                            transfer_checkpoint(2 * (attempt + 1))
                        except CancelledError:
                            return

        def _download_segment(start, end):
            client = httpx.Client(
                proxy=os.environ.get("QUARK_HTTP_PROXY") or None,
                trust_env=False, timeout=httpx.Timeout(15.0),
            )
            with client:
                with client.stream(
                    "GET", link["url"],
                    headers={**headers, "Range": f"bytes={start}-{end}"},
                    follow_redirects=True,
                ) as r:
                    if r.status_code not in (200, 206):
                        raise ValueError(f"夸克直链下载失败（HTTP {r.status_code}）")
                    with open(tmp, "r+b") as fh:
                        fh.seek(start)
                        for chunk in r.iter_bytes():
                            transfer_checkpoint()
                            fh.write(chunk)

        threads = [
            threading.Thread(target=contextvars.copy_context().run, args=(worker, i))
            for i in range(connections) if i * seg < size
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        transfer_checkpoint()
        if errors:
            err = errors[0]
            if is_safe_user_error(err):
                raise err
            raise ValueError("夸克直链下载失败，请检查网络或稍后重试") from None

    def tick(self):
        with self._tick_lock:
            self._tick()
            self.last_tick = time.time()

    def _update_active_task(self, tid, **fields) -> bool:
        with self.lock:
            cur = self.store.task(tid)
            if not cur or cur["status"] in ("queued", "cancelled"):
                return False
            self.store.update_task(tid, **fields)
            return True

    def _report_auth_expired(self, msg: str):
        now = time.time()
        if now - self._last_auth_event_ts >= 600:
            self._last_auth_event_ts = now
            self.store.event(msg)

    def _submit_task(self, task):
        tid = task["id"]
        connection = self.store.connection(task["downloader_id"], private=True)
        remote = None
        prepared = False
        try:
            if not connection or not connection["enabled"]:
                raise ValueError("下载连接不可用或已停用")
            remote = self.downloader_factory(connection)
            remote.prepare(task["folder"])
            transfer_checkpoint()
            prepared = True
            route = self._submit_sources(task, remote)
            self._update_active_task(tid, status="submitted", message=f"{route}，等待验证媒体文件")
        except CancelledError:
            raise
        except Exception as exc:
            transfer_checkpoint()
            if isinstance(exc, GuangyaAuthError):
                self._report_auth_expired(str(exc))
            if is_safe_user_error(exc):
                self._update_active_task(tid, status="failed", message=str(exc))
            elif not prepared:
                self._update_active_task(tid, status="failed", message="准备光鸭云盘目录失败，请检查扫码登录态与目录权限")
            else:
                current = self.store.task(tid)
                is_quark = current and parse_quark_share_url(current["share_url"])
                self._update_active_task(
                    tid, status="needs_review",
                    message=("夸克转存结果未确认，请先核对光鸭目录，再决定是否重试" if is_quark
                             else "提交超时结果待核对，将自动核查远端；不会自动重复提交"),
                )
        finally:
            if remote and hasattr(remote, "close"):
                remote.close()

    def _tick(self):
        while not self.stop_event.is_set():
            task = self.store.claim()
            if not task:
                break
            with contextlib.suppress(CancelledError), self._transfer_scope(task):
                self._submit_task(task)
        remotes_cache: dict[str, object] = {}
        try:
            for task in self.store.tasks():
                if task["status"] not in ("submitted", "downloading", "downloaded", "needs_review"):
                    self._verify_retries.pop(task["id"], None)
                    continue
                # A populated season folder cannot confirm an interrupted per-file upload.
                if task["status"] == "needs_review" and parse_quark_share_url(task["share_url"]):
                    continue
                try:
                    with self._transfer_scope(task):
                        did = task["downloader_id"]
                        remote_entry = remotes_cache.get(did)
                        if remote_entry is None:
                            connection = self.store.connection(did, private=True)
                            if not connection or not connection["enabled"]:
                                continue
                            remote = self.downloader_factory(connection)
                            remotes_cache[did] = (remote, connection)
                        else:
                            remote, connection = remote_entry
                        status = remote.status(task["folder"])
                        if status["status"] == "finished" or task["status"] == "downloaded":
                            if not self._update_active_task(
                                task["id"], status="downloaded", progress=100, message="转存完成，正在验证媒体文件"
                            ):
                                continue
                            files = remote.media_files(task["folder"])
                            transfer_checkpoint()
                            if files:
                                self._verify_retries.pop(task["id"], None)
                                if hasattr(remote, "rename_media"):
                                    try:
                                        renamed = remote.rename_media(task["folder"], task["title"])
                                        if renamed:
                                            files = renamed
                                    except Exception:
                                        pass  # naming is cosmetic; never fail a completed task
                                route = task["message"].removesuffix("，等待验证媒体文件")
                                if route not in ("光鸭直接转存", "夸克 MD5 秒传", "夸克秒传及本地中转", "夸克本地中转"):
                                    route = "网盘转存"
                                done_msg = f"{route}完成，媒体文件已验证"
                                if self._update_active_task(
                                    task["id"],
                                    status="completed",
                                    files=files,
                                    message=done_msg,
                                ):
                                    self.store.event("任务完成，媒体文件已验证")
                            else:
                                tries = self._verify_retries.get(task["id"], 0) + 1
                                if tries >= 20:
                                    self._verify_retries.pop(task["id"], None)
                                    self._update_active_task(
                                        task["id"],
                                        status="needs_review",
                                        message="远端已完成但目标目录未检出媒体文件，请在网盘核对",
                                    )
                                else:
                                    self._verify_retries[task["id"]] = tries
                        elif status["status"] in ("pending", "downloading"):
                            self._verify_retries.pop(task["id"], None)
                            self._update_active_task(
                                task["id"], status="downloading", progress=status["progress"], message="正在转存"
                            )
                        elif status["status"] == "error":
                            self._verify_retries.pop(task["id"], None)
                            err_msg = "光鸭转存失败，可稍后重试"
                            self._update_active_task(task["id"], status="failed", message=err_msg)
                except CancelledError:
                    continue
                except GuangyaAuthError as exc:
                    msg = str(exc) or "光鸭云盘登录态已过期，请重新扫码绑定"
                    self._report_auth_expired(msg)
                    self._update_active_task(task["id"], message=msg)
                except Exception as exc:
                    msg = (
                        str(exc)
                        if is_safe_user_error(exc)
                        else "暂时无法核对远端状态，将在下一轮重试"
                    )
                    self._update_active_task(task["id"], message=msg)
        finally:
            for rem_pair in remotes_cache.values():
                rem_obj = rem_pair[0]
                if rem_obj and hasattr(rem_obj, "close"):
                    rem_obj.close()

    def ingest(self, sid, items, snapshot=None, finalize_init: bool = True, nickname: str = ""):
        sub = self.store.subscription(sid)
        if not sub:
            return
        baseline = not sub.get("initialized") and not sub.get("import_history", False)
        base_date_init = (
            datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
            if (not sub.get("initialized") and finalize_init)
            else None
        )
        clean_nick = nickname or (snapshot.get("nickname", "") if isinstance(snapshot, dict) else "")
        with self.store.write_db() as db:
            row_now = db.execute("SELECT data FROM subscriptions WHERE id=?", (sid,)).fetchone()
            if not row_now:
                return
            latest_sub = json.loads(row_now[0])
            baseline = not latest_sub.get("initialized") and not latest_sub.get("import_history", False)
            if base_date_init and not latest_sub.get("initialized"):
                latest_sub["baseline_date"] = base_date_init
            if clean_nick:
                latest_sub["nickname"] = clean_nick
            if snapshot and finalize_init:
                latest_sub["snapshot"] = snapshot
                latest_sub["visibility_guard"] = latest_sub.get("visibility_guard", False) or snapshot.get(
                    "visibility_gap", False
                )
            for item in items:
                item_status = "baseline" if baseline else "waiting"
                if not baseline and latest_sub.get("visibility_guard") and not latest_sub.get("import_history"):
                    try:
                        marked = datetime.strptime(item.get("marked_date", ""), "%Y-%m-%d").date().isoformat()
                    except ValueError:
                        marked = ""
                    if not marked or marked == latest_sub.get("baseline_date"):
                        item_status = "needs_review"
                    elif marked < latest_sub.get("baseline_date", ""):
                        item_status = "baseline"
                cover = safe_poster_url(item.get("cover", ""))
                db.execute(
                    "INSERT OR IGNORE INTO watchlist(id,subscription_id,subject_id,title,year,status,cover) VALUES (?,?,?,?,?,?,?)",
                    (
                        uuid.uuid4().hex,
                        sid,
                        item["subject_id"],
                        item["title"],
                        item.get("year"),
                        item_status,
                        cover,
                    ),
                )
                if cover:
                    # Only refresh artwork on existing rows; status/baseline stay untouched.
                    db.execute(
                        "UPDATE watchlist SET cover=? WHERE subscription_id=? AND subject_id=? AND cover!=?",
                        (cover, sid, item["subject_id"], cover),
                    )
                if item.get("title"):
                    # Backfill empty titles from v2.0.0 Douban selector bug without altering baseline/status.
                    db.execute(
                        "UPDATE watchlist SET title=?, year=COALESCE(year, ?) "
                        "WHERE subscription_id=? AND subject_id=? "
                        "AND (title IS NULL OR TRIM(title)='' OR title='未命名影片')",
                        (item["title"], item.get("year"), sid, item["subject_id"]),
                    )
                    db.execute(
                        "UPDATE watchlist SET last_search=0 "
                        "WHERE subscription_id=? AND subject_id=? AND status='waiting'",
                        (sid, item["subject_id"]),
                    )
            if finalize_init:
                latest_sub.update(
                    initialized=True,
                    last_poll=time.time(),
                    backoff_until=0,
                    fail_streak=0,
                    message=(
                        f"已同步公开可见 {len(items)} 条"
                        + (
                            f"，页面标注 {snapshot['declared']} 条"
                            if snapshot and snapshot.get("visibility_gap")
                            else ""
                        )
                        + ("；历史基线已保留" if baseline else "")
                    ),
                )
            else:
                latest_sub.update(
                    message=f"已加载最新 {len(items)} 条，后台正在继续同步其余想看片单…",
                )
            db.execute("UPDATE subscriptions SET data=? WHERE id=?", (json.dumps(latest_sub), sid))

    def trigger_search_async(self):
        self.wake()

        def _bg():
            with contextlib.suppress(Exception):
                self.search_waiting()
                self.wake()

        threading.Thread(target=_bg, daemon=True, name="cinebridge-search-now").start()

    def sync(self, sid, manual: bool = True):
        cooldown = 15 if manual else 600
        attempt_ts = time.time()
        with self.lock:
            sub = self.store.subscription(sid)
            if not sub:
                raise ValueError("订阅不存在")
            if sid in self._syncing_sids:
                raise ValueError("豆瓣片单正在同步中，请稍候")
            if not manual and attempt_ts < sub.get("backoff_until", 0):
                raise ValueError("豆瓣反爬退避冷却中，请稍后再试")
            prev_attempt = sub.get("last_attempt", 0)
            elapsed = attempt_ts - prev_attempt
            if elapsed < cooldown:
                wait_s = max(1, int(cooldown - elapsed))
                if manual:
                    raise ValueError(f"刚刚同步过，请等 {wait_s} 秒后再试")
                raise ValueError("距离上次自动同步不足 10 分钟，请稍后再试")
            self._syncing_sids.add(sid)
            self.store.save_subscription(dict(sub, last_attempt=attempt_ts))
            user_id = sub["user_id"]
            statuses = list(sub["statuses"])

        source = DoubanSource(allow_truncate=True)
        try:
            def _on_sync_preview(preview_items, preview_snap, preview_nick, is_complete):
                if not is_complete:
                    with self.lock:
                        if self.store.subscription(sid):
                            self.ingest(
                                sid,
                                preview_items,
                                snapshot=preview_snap,
                                finalize_init=False,
                                nickname=preview_nick,
                            )

            if "on_preview" in inspect.signature(source.fetch).parameters:
                items = source.fetch(user_id, statuses, on_preview=_on_sync_preview)
            else:
                items = source.fetch(user_id, statuses)
            with self.lock:
                if self.store.subscription(sid):
                    self.ingest(
                        sid, items, snapshot=source.snapshot, finalize_init=True, nickname=source.nickname
                    )
        except Exception as exc:
            # Only our own parser errors are safe for display; upstream exceptions can contain URLs/tokens.
            message = (
                str(exc) if is_safe_user_error(exc) else "豆瓣访问失败，请检查公开片单与网络连接"
            )
            with self.lock:
                cur_sub = self.store.subscription(sid)
                if cur_sub:
                    updates = {"message": message}
                    if manual:
                        # 手动同步失败回滚 last_attempt，允许用户修复后立即手动重试
                        updates["last_attempt"] = prev_attempt
                    else:
                        # 后台自动同步失败绝不回滚 last_attempt，避免每 30 秒死循环高频刷豆瓣；遇反爬额外指数退避
                        updates["last_attempt"] = attempt_ts
                        if isinstance(exc, DoubanRateLimitError):
                            streak = int(cur_sub.get("fail_streak") or 0) + 1
                            backoff_s = min(7200, 1800 * (2 ** min(streak - 1, 2)))
                            updates["fail_streak"] = streak
                            updates["backoff_until"] = time.time() + backoff_s
                    self.store.save_subscription(dict(cur_sub, **updates))
            raise ValueError(message) from None
        finally:
            source.http.close()
            with self.lock:
                self._syncing_sids.discard(sid)
        if manual:
            with self.store.write_db() as db:
                db.execute("UPDATE watchlist SET last_search=0 WHERE subscription_id=? AND status='waiting'", (sid,))
            self.trigger_search_async()

    def sync_with_fast_preview(self, sid):
        """首次绑定或保存豆瓣时：前 3 页同步校验并落库预览（<=1.5s），若超过 3 页则后台无缝续拉全量片单。"""
        with self.lock:
            sub = self.store.subscription(sid)
            if not sub:
                raise ValueError("订阅不存在")
            if sid in self._syncing_sids:
                return
            prev_attempt = sub.get("last_attempt", 0)
            if time.time() - prev_attempt < 15 and sub.get("initialized"):
                raise ValueError("刚刚同步过，请稍后再试")
            self._syncing_sids.add(sid)
            self.store.save_subscription(dict(sub, last_attempt=time.time()))
            user_id = sub["user_id"]
            statuses = list(sub["statuses"])

        ready_evt = threading.Event()
        result_box: dict = {"error": None}

        def _worker():
            source = DoubanSource(allow_truncate=True)

            def _on_preview(preview_items, preview_snap, preview_nick, is_complete):
                if not is_complete:
                    with self.lock:
                        if self.store.subscription(sid):
                            self.ingest(
                                sid,
                                preview_items,
                                snapshot=preview_snap,
                                finalize_init=False,
                                nickname=preview_nick,
                            )
                    ready_evt.set()

            try:
                items = source.fetch(user_id, statuses, on_preview=_on_preview)
                with self.lock:
                    if self.store.subscription(sid):
                        self.ingest(
                            sid,
                            items,
                            snapshot=source.snapshot,
                            finalize_init=True,
                            nickname=source.nickname,
                        )
            except Exception as exc:
                msg = (
                    str(exc) if is_safe_user_error(exc) else "豆瓣访问失败，请检查公开片单与网络连接"
                )
                result_box["error"] = msg
                with self.lock:
                    cur_sub = self.store.subscription(sid)
                    if cur_sub:
                        self.store.save_subscription(dict(cur_sub, last_attempt=prev_attempt, message=msg))
            finally:
                source.http.close()
                with self.lock:
                    self._syncing_sids.discard(sid)
                ready_evt.set()
            if not result_box["error"]:
                self.trigger_search_async()

        th = threading.Thread(target=_worker, daemon=True, name="cinebridge-douban-fast")
        th.start()
        ready_evt.wait(timeout=18.0)
        if result_box["error"]:
            raise ValueError(result_box["error"])

    def search_waiting(self):
        self._search_pending = True
        if not self._search_waiting_lock.acquire(blocking=False):
            return
        try:
            while self._search_pending and not self.stop_event.is_set():
                self._search_pending = False
                self._search_waiting_inner()
        finally:
            self._search_waiting_lock.release()

    def _search_waiting_inner(self):
        drive_conns = [c for c in self.store.connections() if c["kind"] == "guangya" and c["enabled"]]
        drive_ids = {c["id"] for c in drive_conns}
        for item in self.store.watchlist():
            if self.stop_event.is_set():
                break
            now = time.time()
            if item["status"] != "waiting" or now - item["last_search"] < 6 * 3600:
                continue
            sub = self.store.subscription(item["subscription_id"])
            if not sub or not sub.get("enabled"):
                continue
            if not sub.get("auto_download") or not drive_conns:
                continue
            search_res = self.search(item["title"])
            items_found = search_res.get("items") or []
            had_error = bool(search_res.get("errors")) and not items_found
            short_retry_ts = now - 6 * 3600 + 180
            candidates = self.pick_candidates(item["title"], item["year"], items_found)
            cur_wl = self.store.watchlist_item(item["id"])
            cur_sub = self.store.subscription(item["subscription_id"])
            if (
                not cur_wl or cur_wl["status"] != "waiting" or not cur_sub
                or not cur_sub.get("enabled") or not cur_sub.get("auto_download")
            ):
                continue
            if not candidates:
                next_ts = short_retry_ts if had_error else now
                with self.store.write_db() as db:
                    db.execute("UPDATE watchlist SET last_search=? WHERE id=? AND status='waiting'", (next_ts, item["id"]))
                continue
            pref_did = cur_sub.get("downloader_id", "")
            target_did = pref_did if pref_did in drive_ids else ""
            try:
                task = self.enqueue_resource(candidates[0]["id"], target_did, alternatives=candidates[1:])
                with self.store.write_db() as db:
                    db.execute(
                        "UPDATE watchlist SET status='queued',task_id=?,last_search=? WHERE id=? AND status='waiting'",
                        (task["id"], now, item["id"]),
                    )
                self.wake()
            except Exception:
                with self.store.write_db() as db:
                    db.execute(
                        "UPDATE watchlist SET last_search=? WHERE id=? AND status='waiting'",
                        (short_retry_ts, item["id"]),
                    )
                self.store.event("订阅转存提交准备失败，保留片单等待下次重试")

    def _arm_empty_title_repair(self):
        """Reset sync cooldown on startup for subscriptions whose watchlist has v2.0.0 empty titles."""
        with self.store.write_db() as db:
            broken_sids = [
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT subscription_id FROM watchlist "
                    "WHERE title IS NULL OR TRIM(title)='' OR title='未命名影片'"
                ).fetchall()
                if r and r[0]
            ]
            for bsid in broken_sids:
                row = db.execute("SELECT data FROM subscriptions WHERE id=?", (bsid,)).fetchone()
                if not row:
                    continue
                with contextlib.suppress(ValueError):
                    sub = json.loads(row[0])
                    if isinstance(sub, dict):
                        sub["last_attempt"] = 0
                        sub["backoff_until"] = 0
                        db.execute("UPDATE subscriptions SET data=? WHERE id=?", (json.dumps(sub), bsid))

    def run(self):
        self.store.recover()
        with contextlib.suppress(Exception):
            self._arm_empty_title_repair()
        while not self.stop_event.is_set():
            try:
                self.tick()
                for sub in self.store.subscriptions():
                    now = time.time()
                    if (
                        sub.get("enabled")
                        and now >= sub.get("backoff_until", 0)
                        and now - sub.get("last_attempt", 0) >= 600
                    ):
                        with contextlib.suppress(ValueError):
                            self.sync(sub["id"], manual=False)
                self.search_waiting()
                with contextlib.suppress(Exception):
                    self.patrol()
                self.store.cleanup_resources()
                self.worker_error = ""
            except Exception:
                self.worker_error = "后台任务出错，下一轮重试"
            self.wake_event.wait(30)
            self.wake_event.clear()
