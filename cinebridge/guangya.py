"""GuangYaPan QR login, folder browsing, share transfer and upload.

Protocol notes (public web-client API, no official SDK):
- Account service: https://account.guangyapan.com
  POST /v1/auth/device/code  -> device_code + verification_uri_complete (QR content)
  POST /v1/auth/token        -> device_code grant polling / refresh_token grant
  GET  /v1/user/me           -> account identity
- File service: https://api.guangyapan.com
  POST /userres/v1/file/get_file_list, /nd.bizuserres.s/v1/file/create_dir
Credentials (access/refresh token) are only ever kept in the local encrypted
connection config; refreshed tokens are handed back through ``on_config_update``
so the caller can persist them.
"""

from __future__ import annotations

import contextlib
import posixpath
import re
import secrets
import time
from concurrent.futures import CancelledError

import httpx

from .connectors import _TLS_CTX, _classify_resolved_ip, _discover_system_http_proxy
from .core import normalize_cloud_path, parse_guangya_share_url, transfer_checkpoint

ACCOUNT_BASE = "https://account.guangyapan.com"
API_BASE = "https://api.guangyapan.com"
# Public web-client application id (also the default in community drivers);
# overridable per connection via config["client_id"].
DEFAULT_CLIENT_ID = "aMe-8VSlkrbQXpUR"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"

MEDIA_EXTS = {
    ".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".m2ts", ".iso", ".wmv", ".flv", ".webm", ".rmvb"
}
BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class ShareUnavailable(ValueError):
    """The source is unavailable and no restore request has been issued."""


class GuangyaAuthError(ValueError):
    """Raised when the GuangYaPan login token is invalid or expired."""


def _new_device_id() -> str:
    return secrets.token_hex(16)


def _account_headers(client_id: str, device_id: str) -> dict:
    return {
        "User-Agent": BROWSER_UA,
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "X-Device-Model": "chrome%2F147.0.0.0",
        "X-Device-Name": "PC-Chrome",
        "X-Device-Sign": "wdi10." + device_id,
        "X-Net-Work-Type": "NONE",
        "X-OS-Version": "MacIntel",
        "X-Platform-Version": "1",
        "X-Protocol-Version": "301",
        "X-Provider-Name": "NONE",
        "X-SDK-Version": "9.0.2",
        "X-Client-Id": client_id,
        "X-Client-Version": "0.0.1",
        "X-Device-Id": device_id,
    }


def _http_client(host_hint: str = "account.guangyapan.com") -> httpx.Client:
    # Explicit env/system proxy wins; otherwise only route via a discovered
    # local proxy when DNS is fake-ip hijacked (Clash-style setups).
    proxy_url = _discover_system_http_proxy(allow_port_probe=False)
    if not proxy_url and _classify_resolved_ip(host_hint) == "fake_ip":
        proxy_url = _discover_system_http_proxy(allow_port_probe=True)
    return httpx.Client(
        verify=_TLS_CTX,
        timeout=httpx.Timeout(15.0, connect=5.0),
        follow_redirects=True,
        trust_env=False,
        proxy=proxy_url or None,
        headers={"User-Agent": BROWSER_UA, "Accept": "application/json, text/plain, */*"},
    )


def _json_obj(r: httpx.Response, action: str) -> dict:
    try:
        obj = r.json()
    except ValueError:
        raise ValueError(f"{action}失败：光鸭云盘返回异常，请稍后重试") from None
    if not isinstance(obj, dict):
        raise ValueError(f"{action}返回格式异常")
    return obj


def _account_name(me: dict, fallback: str = "") -> str:
    for key in ("nickname", "nick_name", "name", "username", "user_name", "phone_number", "phone"):
        val = str(me.get(key) or "").strip()
        if val:
            return val
    return fallback or "我的光鸭云盘"



SUBTITLE_EXTS = {".ass", ".ssa", ".srt", ".vtt", ".sup"}


def _media_tags(name: str) -> list[str]:
    tags: list[str] = []
    m = re.search(r"(?i)\b(2160p|1080p|720p|480p)\b", name)
    if m:
        tags.append(m.group(1).lower())
    elif re.search(r"(?i)\b4k\b", name):
        tags.append("2160p")
    for pat, label in (
        (r"(?i)blu-?ray", "BluRay"),
        (r"(?i)\bremux\b", "REMUX"),
        (r"(?i)web-?dl", "WEB-DL"),
        (r"(?i)webrip", "WEBRip"),
        (r"(?i)\bhdtv\b", "HDTV"),
    ):
        if re.search(pat, name):
            tags.append(label)
    if re.search(r"(?i)hdr10\+", name):
        tags.append("HDR10+")
    elif re.search(r"(?i)\bhdr10\b", name):
        tags.append("HDR10")
    elif re.search(r"(?i)\bhdr\b", name):
        tags.append("HDR")
    if re.search(r"(?i)\b(?:h\.?265|x265|hevc)\b", name):
        tags.append("H265")
    elif re.search(r"(?i)\b(?:h\.?264|x264|avc)\b", name):
        tags.append("H264")
    if re.search(r"(?i)10\s*-?\s*bit", name):
        tags.append("10bit")
    audio = ""
    m = re.search(r"(?i)dts-?hd[\s.]*ma[\s.]*(\d\.\d)?", name)
    if m:
        audio = "DTS-HD MA" + (f" {m.group(1)}" if m.group(1) else "")
    elif re.search(r"(?i)truehd", name):
        audio = "TrueHD"
    else:
        m = re.search(r"(?i)\b(ddp|dd|eac3|ac3|aac|flac)\s*(\d\.\d)?", name)
        if m:
            audio = m.group(1).upper() + (f" {m.group(2)}" if m.group(2) else "")
    if re.search(r"(?i)\batmos\b", name):
        audio = (audio + " Atmos").strip()
    if audio:
        tags.append(audio)
    return tags


def normalized_media_name(title: str, year, filename: str, season_hint: int = 0) -> str:
    stem, ext = posixpath.splitext(filename)
    ext = ext.lower()
    clean_title = re.sub(r"\s+", " ", str(title or "").strip()) or "Untitled"
    season = episode = 0
    m = re.search(r"(?i)\bS(\d{1,2})E(\d{1,4})\b", filename)
    if m:
        season, episode = int(m.group(1)), int(m.group(2))
    else:
        m = re.search(r"第\s*(\d{1,4})\s*集", filename) or re.search(
            r"(?i)(?:^|[\s._\[\]【】-])E(\d{1,4})(?![0-9])", filename
        )
        if m:
            season, episode = season_hint or 1, int(m.group(1))
    tags = " ".join(_media_tags(filename))
    if episode:
        base = f"{clean_title} S{season:02d}E{episode:02d} - 第 {episode} 集"
    else:
        base = f"{clean_title} ({year})" if year else clean_title
    if tags:
        base += f" - {tags}"
    if ext in SUBTITLE_EXTS:
        lang = ""
        lm = re.search(
            r"(?i)(?:^|[._\s-])(zh|zho|chi|chs|cht|sc|tc|cn|en|eng|ja|jpn|简体|繁体|简中|繁中|中字|双语)(?:[._\s-]|$)",
            stem,
        )
        if lm:
            lang = "." + lm.group(1)
        return base + lang + ext
    return base + ext


def qr_start(client_id: str = "", device_id: str = "", http: httpx.Client | None = None) -> dict:
    """Start a device-code QR login. The QR code encodes verification_uri_complete."""
    client_id = (client_id or DEFAULT_CLIENT_ID).strip()
    device_id = (device_id or _new_device_id()).strip()
    own = http is None
    http = http or _http_client()
    try:
        r = http.post(
            ACCOUNT_BASE + "/v1/auth/device/code",
            json={"client_id": client_id, "scope": "user"},
            headers=_account_headers(client_id, device_id),
        )
        obj = _json_obj(r, "获取光鸭登录二维码")
    finally:
        if own:
            http.close()
    if obj.get("error") or not obj.get("device_code"):
        raise ValueError("无法获取光鸭云盘登录二维码，请稍后重试")
    uri = str(obj.get("verification_uri_complete") or obj.get("verification_uri") or "").strip()
    if not uri:
        raise ValueError("无法获取光鸭云盘登录二维码，请稍后重试")
    return {
        "device_code": str(obj["device_code"]),
        "user_code": str(obj.get("user_code") or ""),
        "verification_uri": uri,
        "expires_in": int(obj.get("expires_in") or 300),
        "interval": max(1, int(obj.get("interval") or 2)),
        "client_id": client_id,
        "device_id": device_id,
    }


def qr_poll(
    device_code: str,
    client_id: str = "",
    device_id: str = "",
    http: httpx.Client | None = None,
) -> dict:
    """Poll a device-code login once. Never returns tokens unless confirmed."""
    client_id = (client_id or DEFAULT_CLIENT_ID).strip()
    device_id = (device_id or _new_device_id()).strip()
    own = http is None
    http = http or _http_client()
    try:
        try:
            r = http.post(
                ACCOUNT_BASE + "/v1/auth/token",
                json={
                    "grant_type": DEVICE_GRANT,
                    "device_code": device_code,
                    "client_id": client_id,
                },
                headers=_account_headers(client_id, device_id),
            )
            obj = _json_obj(r, "确认光鸭登录")
        except (httpx.HTTPError, ValueError):
            return {"state": "waiting", "message": "等待手机扫码"}
        err = str(obj.get("error") or "").strip()
        if err in ("authorization_pending", "slow_down"):
            return {"state": "waiting", "message": "打开光鸭云盘 App 扫一扫并确认"}
        if err in ("expired_token", "invalid_grant"):
            return {"state": "expired", "message": "二维码已过期，请点击刷新"}
        if err in ("access_denied", "authorization_denied"):
            return {"state": "cancelled", "message": "你取消了登录，请重试"}
        if err or not obj.get("access_token"):
            return {"state": "expired", "message": "光鸭登录确认未通过，请刷新二维码重试"}
        access = str(obj["access_token"])
        me: dict = {}
        try:
            mr = http.get(
                ACCOUNT_BASE + "/v1/user/me",
                headers={**_account_headers(client_id, device_id), "Authorization": "Bearer " + access},
            )
            me = _json_obj(mr, "读取光鸭账号")
        except Exception:
            me = {}
        return {
            "state": "confirmed",
            "access_token": access,
            "refresh_token": str(obj.get("refresh_token") or ""),
            "expires_in": int(obj.get("expires_in") or 0),
            "account": _account_name(me),
            "uid": str(me.get("sub") or obj.get("sub") or ""),
            "client_id": client_id,
            "device_id": device_id,
        }
    finally:
        if own:
            http.close()


def _human_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if size < 1024 or unit == "PB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PB"


class GuangyaDirect:
    """Native GuangYaPan adapter implementing prepare / submit / status / media_files / ls."""

    def __init__(self, config: dict, http: httpx.Client | None = None, on_config_update=None):
        self.config = dict(config or {})
        self.access_token = str(self.config.get("access_token") or "").strip()
        self.refresh_token = str(self.config.get("refresh_token") or "").strip()
        if not self.access_token and not self.refresh_token:
            raise ValueError("尚未扫码登录光鸭云盘")
        self.client_id = str(self.config.get("client_id") or DEFAULT_CLIENT_ID).strip()
        self.device_id = str(self.config.get("device_id") or "").strip() or _new_device_id()
        self._on_config_update = on_config_update
        if not self.config.get("device_id"):
            self._persist({"device_id": self.device_id})
        self.http = http or _http_client("api.guangyapan.com")
        self._own_http = http is None
        self._id_cache: dict[str, str] = {"/": ""}
        self._list_path = "/userres/v1/file/get_file_list"

    def close(self):
        if self._own_http:
            self.http.close()

    def _persist(self, updates: dict):
        self.config.update(updates)
        if self._on_config_update:
            try:
                self._on_config_update(dict(updates))
            except Exception:
                pass

    # -- auth -------------------------------------------------------------
    def _token_expired(self) -> bool:
        if not self.access_token:
            return True
        try:
            expires_at = float(self.config.get("token_expires_at") or 0)
        except (TypeError, ValueError):
            expires_at = 0
        return bool(expires_at) and time.time() > expires_at - 60

    def _refresh(self):
        if not self.refresh_token:
            raise GuangyaAuthError("光鸭云盘登录态已过期，请重新扫码绑定")
        r = self.http.post(
            ACCOUNT_BASE + "/v1/auth/token",
            json={
                "client_id": self.client_id,
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
            },
            headers=_account_headers(self.client_id, self.device_id),
        )
        obj = _json_obj(r, "刷新光鸭登录态")
        if obj.get("error") or not obj.get("access_token"):
            raise GuangyaAuthError("光鸭云盘登录态已过期，请重新扫码绑定")
        self.access_token = str(obj["access_token"])
        updates = {"access_token": self.access_token}
        if obj.get("refresh_token"):
            self.refresh_token = str(obj["refresh_token"])
            updates["refresh_token"] = self.refresh_token
        expires_in = int(obj.get("expires_in") or 0)
        if expires_in:
            updates["token_expires_at"] = str(int(time.time()) + expires_in)
        self._persist(updates)

    def _ensure_token(self):
        if self._token_expired():
            self._refresh()

    # -- API plumbing ------------------------------------------------------
    def _post_api(self, path: str, body: dict | None = None, _retry: bool = True) -> dict:
        transfer_checkpoint()
        self._ensure_token()
        transfer_checkpoint()
        r = self.http.post(
            API_BASE + path,
            json=body or {},
            headers={
                "Authorization": "Bearer " + self.access_token,
                "Content-Type": "application/json",
                "Did": self.device_id,
                "Dt": "4",
            },
        )
        if r.status_code in (401, 403) and _retry and self.refresh_token:
            self._refresh()
            return self._post_api(path, body, _retry=False)
        try:
            obj = _json_obj(r, "光鸭云盘请求")
        except ValueError:
            raise GuangyaAuthError("光鸭云盘登录态可能已失效或触发网页验证，请重新扫码绑定") from None
        msg = str(obj.get("msg") or "").strip()
        if msg and msg.lower() != "success":
            low = msg.lower()
            if any(k in low for k in ("token", "unauthorized", "login", "auth")) or "登录" in msg:
                raise GuangyaAuthError("光鸭云盘登录态已过期，请重新扫码绑定")
            raise ValueError(f"光鸭云盘操作失败：{msg[:120]}")
        return obj

    def user_info(self) -> dict:
        self._ensure_token()
        r = self.http.get(
            ACCOUNT_BASE + "/v1/user/me",
            headers={
                **_account_headers(self.client_id, self.device_id),
                "Authorization": "Bearer " + self.access_token,
            },
        )
        if r.status_code in (401, 403):
            raise GuangyaAuthError("光鸭云盘登录已失效，请重新扫码")
        me = _json_obj(r, "读取光鸭账号状态")
        if me.get("error") or not (me.get("sub") or me.get("nickname") or me.get("name")):
            raise GuangyaAuthError("光鸭云盘登录已失效，请重新扫码")
        space_remain = ""
        try:
            assets = self._post_api("/nd.bizassets.s/v1/get_assets", {})
            data = assets.get("data") or {}
            total = int(data.get("totalSpaceSize") or 0)
            used = int(data.get("usedSpaceSize") or 0)
            if total > used >= 0:
                space_remain = _human_bytes(total - used)
        except Exception:
            space_remain = ""
        return {
            "ok": True,
            "account": _account_name(me, str(self.config.get("account") or "")),
            "uid": str(me.get("sub") or self.config.get("uid") or ""),
            "space_remain": space_remain,
        }

    # -- folders -----------------------------------------------------------
    def _list_by_parent(self, parent_id: str) -> list[dict]:
        rows: list[dict] = []
        page = 0
        while page < 100:
            body = {
                "parentId": parent_id,
                "page": page,
                "pageSize": 100,
                "orderBy": 3,
                "sortType": 1,
            }
            try:
                obj = self._post_api(self._list_path, body)
            except GuangyaAuthError:
                raise
            except ValueError:
                if self._list_path == "/userres/v1/file/get_file_list":
                    # Some deployments only serve the nd.bizuserres.s variant.
                    self._list_path = "/nd.bizuserres.s/v1/file/get_file_list"
                    obj = self._post_api(self._list_path, body)
                else:
                    raise
            data = obj.get("data") or {}
            batch = data.get("list") or []
            rows.extend(batch)
            total = int(data.get("total") or 0)
            if not batch or (total and len(rows) >= total) or (not total and len(batch) < 100):
                break
            page += 1
        return rows

    @staticmethod
    def _is_dir(entry: dict) -> bool:
        return int(entry.get("resType") or 0) == 2

    def _resolve_id(self, path: str, create: bool = False) -> str:
        norm = normalize_cloud_path(path or "/", default="/")
        if norm in self._id_cache:
            return self._id_cache[norm]
        parent_id = ""
        cur_path = ""
        for part in [p for p in norm.split("/") if p]:
            cur_path = cur_path + "/" + part
            if cur_path in self._id_cache:
                parent_id = self._id_cache[cur_path]
                continue
            found = ""
            for e in self._list_by_parent(parent_id):
                if self._is_dir(e) and str(e.get("fileName") or "") == part:
                    found = str(e.get("fileId") or "")
                    break
            if not found:
                if not create:
                    raise ValueError(f"光鸭云盘中找不到目录 {cur_path}")
                obj = self._post_api(
                    "/nd.bizuserres.s/v1/file/create_dir",
                    {"parentId": parent_id, "dirName": part},
                )
                found = str((obj.get("data") or {}).get("fileId") or "")
                if not found:
                    for e in self._list_by_parent(parent_id):
                        if self._is_dir(e) and str(e.get("fileName") or "") == part:
                            found = str(e.get("fileId") or "")
                            break
                if not found:
                    raise ValueError(f"无法在光鸭云盘创建目录 {cur_path}")
            parent_id = found
            self._id_cache[cur_path] = parent_id
        return parent_id

    def ls(self, path: str = "/", only_dirs: bool = False) -> list[dict]:
        norm = normalize_cloud_path(path or "/", default="/")
        parent_id = self._resolve_id(norm, create=False)
        out = []
        for e in self._list_by_parent(parent_id):
            name = str(e.get("fileName") or "")
            if not name:
                continue
            is_dir = self._is_dir(e)
            if only_dirs and not is_dir:
                continue
            full = (norm.rstrip("/") + "/" + name) if norm != "/" else ("/" + name)
            item = {
                "name": name,
                "path": full,
                "is_dir": is_dir,
                "size": int(e.get("fileSize") or 0),
            }
            if is_dir:
                item["cid"] = str(e.get("fileId") or "")
                self._id_cache[full] = item["cid"]
            out.append(item)
        return out

    def ls_dirs(self, path: str = "/") -> list[dict]:
        return self.ls(path, only_dirs=True)

    def prepare(self, folder: str) -> str:
        return self._resolve_id(normalize_cloud_path(folder, default="/"), create=True)

    # -- upload (relay) -----------------------------------------------------
    def _post_api_raw(self, path: str, body: dict) -> dict:
        transfer_checkpoint()
        self._ensure_token()
        transfer_checkpoint()
        r = self.http.post(
            API_BASE + path,
            json=body,
            headers={
                "Authorization": "Bearer " + self.access_token,
                "Content-Type": "application/json",
                "Did": self.device_id,
                "Dt": "4",
            },
        )
        if r.status_code in (401, 403):
            raise GuangyaAuthError("光鸭云盘登录已失效或权限不足，请重新扫码绑定")
        r.raise_for_status()
        return _json_obj(r, "光鸭云盘请求")

    def _start_upload(self, folder: str, name: str, size: int, md5: str) -> dict | None:
        """This call can create the file. Only a verified hit returns None."""
        parent_id = self.prepare(folder)
        obj = self._post_api_raw(
            "/nd.bizuserres.s/v1/get_res_center_token",
            {"capacity": 2, "name": name, "parentId": parent_id, "res": {"fileSize": size, "md5": md5}},
        )
        data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
        task_id = str(data.get("taskId") or "").strip()
        code = str(obj["code"]).strip() if obj.get("code") is not None else ""
        msg = str(obj.get("msg") or "").strip().lower()
        if code in ("401", "403") or "登录" in msg or "unauthorized" in msg:
            raise GuangyaAuthError("光鸭云盘登录已失效或权限不足，请重新扫码绑定")
        if code not in ("", "0", "156"):
            # Keep server text and temporary credentials out of task messages.
            suffix = f"（错误码 {code}）" if re.fullmatch(r"-?[0-9]{1,8}", code) else ""
            raise ValueError(f"光鸭上传请求未获确认{suffix}，请检查空间和网盘任务")
        if code == "156" or msg in ("秒传成功", "上传已完成", "upload completed", "already uploaded"):
            if not task_id:
                raise ValueError("光鸭秒传未返回任务 ID，请核对网盘文件")
            self._wait_upload_task(task_id)
            return None
        # Some successful reservations omit code. Never discard an ambiguous task.
        if not task_id or (not code and not (data.get("bucketName") and data.get("objectPath"))):
            raise ValueError("光鸭上传请求未获确认，缺少任务 ID 或上传信息，请核对网盘任务")
        return data

    def try_instant_upload(self, folder: str, name: str, size: int, md5: str) -> bool:
        """Try a metadata-only upload without opening a local file or sending any bytes to OSS."""
        if size <= 0 or not re.fullmatch("[0-9a-fA-F]{32}", md5) or md5 == "0" * 32:
            return False
        data = self._start_upload(folder, name, size, md5.lower())
        if data is None:
            return True
        # A miss creates an empty upload task. Release only the reservation we just made.
        with contextlib.suppress(ValueError, httpx.HTTPError):
            self._post_api_raw("/nd.bizuserres.s/v1/file/delete_upload_task", {"taskIds": [data["taskId"]]})
        return False

    def upload_file(self, local_path: str, folder: str, name: str = "", progress=None) -> None:
        """Upload a local file into ``folder`` (MD5 instant-upload first,
        else Aliyun OSS multipart with the STS token Guangya issues).
        Protocol per OpenList's guangyapan driver (AGPL; API facts only)."""
        import base64
        import hashlib
        import hmac
        import os
        from email.utils import formatdate
        from urllib.parse import quote as urlquote

        name = name or os.path.basename(local_path)
        size = os.path.getsize(local_path)
        md5 = hashlib.md5()
        with open(local_path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                transfer_checkpoint()
                md5.update(chunk)
        data = self._start_upload(folder, name, size, md5.hexdigest())
        if data is None:
            return
        task_id = data["taskId"]
        creds = data.get("creds") or {}
        ak = data.get("accessKeyID") or creds.get("accessKeyID") or ""
        sk = data.get("secretAccessKey") or creds.get("secretAccessKey") or ""
        sts = data.get("sessionToken") or creds.get("sessionToken") or ""
        bucket = data.get("bucketName") or ""
        endpoint = (data.get("endPoint") or data.get("fullEndPoint") or "").strip()
        object_path = data.get("objectPath") or ""
        if not (ak and sk and bucket and endpoint and object_path):
            raise ValueError("光鸭上传令牌不完整")
        if not endpoint.startswith("http"):
            host = endpoint
            endpoint = "https://" + (host if host.startswith(bucket + ".") else f"{bucket}.{host}")
        base = endpoint.rstrip("/") + "/" + urlquote(object_path, safe="/")

        def oss_request(method, url, body=b"", content_type=""):
            if method != "DELETE":
                transfer_checkpoint()
            date = formatdate(usegmt=True)
            headers = {"Date": date, "x-oss-security-token": sts}
            if content_type:
                headers["Content-Type"] = content_type
            canon_headers = "".join(
                f"{k.lower()}:{v}\n" for k, v in sorted(headers.items()) if k.lower().startswith("x-oss-")
            )
            from urllib.parse import parse_qsl, urlsplit

            split = urlsplit(url)
            sub = "&".join(
                f"{k}={v}" if v else k
                for k, v in sorted(parse_qsl(split.query))
                if k in ("uploads", "uploadId", "partNumber")
            )
            resource = f"/{bucket}/{object_path}" + (f"?{sub}" if sub else "")
            string_to_sign = f"{method}\n\n{content_type}\n{date}\n{canon_headers}{resource}"
            sig = base64.b64encode(
                hmac.new(sk.encode(), string_to_sign.encode(), hashlib.sha1).digest()
            ).decode()
            headers["Authorization"] = f"OSS {ak}:{sig}"
            r = httpx.request(method, url, content=body, headers=headers, timeout=15.0, trust_env=False)
            if r.status_code >= 300:
                raise ValueError(f"光鸭 OSS 上传失败（HTTP {r.status_code}）：{r.text[:200]}")
            return r

        if size == 0:
            oss_request("PUT", base)
        else:
            part_size = 2 * 1024 * 1024 if size <= 16 * 1024**3 else 4 * 1024 * 1024
            init = oss_request("POST", base + "?uploads")
            m = re.search(r"<UploadId>([^<]+)</UploadId>", init.text)
            if not m:
                raise ValueError("光鸭 OSS 分片初始化失败")
            upload_id = m.group(1)
            upload_url = f"{base}?uploadId={urlquote(upload_id, safe='')}"
            try:
                parts = []
                done = 0
                with open(local_path, "rb") as fh:
                    part_no = 1
                    while True:
                        transfer_checkpoint()
                        chunk = fh.read(part_size)
                        if not chunk:
                            break
                        r = oss_request(
                            "PUT",
                            f"{base}?partNumber={part_no}&uploadId={urlquote(upload_id, safe='')}",
                            body=chunk,
                        )
                        etag = r.headers.get("etag", "").strip()
                        parts.append((part_no, etag))
                        done += len(chunk)
                        if progress:
                            progress(done, size)
                        part_no += 1
                complete = "<CompleteMultipartUpload>" + "".join(
                    f"<Part><PartNumber>{n}</PartNumber><ETag>{e}</ETag></Part>" for n, e in parts
                ) + "</CompleteMultipartUpload>"
                oss_request(
                    "POST", upload_url,
                    body=complete.encode(), content_type="application/xml",
                )
            except CancelledError:
                # Abort only this unfinished multipart upload, never a completed object.
                with contextlib.suppress(Exception):
                    oss_request("DELETE", upload_url)
                raise
        if task_id:
            self._wait_upload_task(task_id)

    def _wait_upload_task(self, task_id: str, attempts: int = 300):
        if not task_id:
            return
        for _ in range(attempts):
            obj = self._post_api_raw(
                "/nd.bizuserres.s/v1/file/get_info_by_task_id", {"taskId": task_id}
            )
            if (obj.get("data") or {}).get("fileId"):
                return
            code = str(obj["code"]) if obj.get("code") is not None else ""
            if code not in ("145", "146", "147", "155", "163", "0", ""):
                raise ValueError("光鸭上传任务失败，请核对网盘任务")
            transfer_checkpoint(1.0)
        raise ValueError("光鸭上传任务超时")

    def submit_share(self, share_url: str, folder: str, password: str = "") -> None:
        """Save a GuangYaPan share into ``folder``.

        Protocol (verified against the real drive by the Mediary Scout
        project, 0BSD): get_share_access_token -> get_share_page_files_list
        (cursor pagination, cursor must be a number) -> restore_share ->
        get_task_status (1 = running, 2 = done).
        """
        parsed = parse_guangya_share_url(share_url)
        if not parsed:
            raise ValueError("不是有效的光鸭云盘分享链接")
        share_id, code = parsed
        code = (password or code or "").strip()
        parent_id = self._resolve_id(normalize_cloud_path(folder, default="/"), create=True)
        try:
            obj = self._post_api(
                "/userres/v1/get_share_access_token", {"shareId": share_id, "code": code}
            )
        except GuangyaAuthError:
            raise
        except ValueError:
            raise ShareUnavailable("光鸭分享转存失败：分享可能已失效或提取码错误") from None
        data = obj.get("data") or {}
        access_token = str(data.get("accessToken") or obj.get("access_token") or "")
        if not access_token:
            raise ShareUnavailable("光鸭分享转存失败：未获取到分享令牌，分享可能已失效")
        file_ids: list[str] = []
        cursor: int | None = None
        for _ in range(50):
            body: dict = {
                "pageSize": 100,
                "accessToken": access_token,
                "orderBy": 0,
                "sortType": 0,
                "parentId": "",
            }
            if cursor is not None:
                body["cursor"] = cursor
            page = self._post_api("/userres/v1/get_share_page_files_list", body)
            pdata = page.get("data") or {}
            batch = pdata.get("list") or []
            for e in batch:
                fid = str(e.get("fileId") or "")
                if fid:
                    file_ids.append(fid)
            nxt = int(pdata.get("cursor") or 0)
            if not batch or nxt <= 0 or nxt == cursor or pdata.get("hasMore") is False:
                break
            cursor = nxt
        else:
            raise ValueError("光鸭分享目录过大，拒绝只转存一部分")
        if not file_ids:
            raise ShareUnavailable("光鸭分享转存失败：分享目录为空或不可见")
        obj = self._post_api(
            "/userres/v1/restore_share",
            {"accessToken": access_token, "fileIds": file_ids, "parentId": parent_id},
        )
        task_id = str((obj.get("data") or {}).get("taskId") or "")
        if not task_id:
            raise ValueError("光鸭分享转存失败：未返回任务 ID")
        # Restore is usually seconds; poll briefly so failures surface now
        # instead of as a stuck task. Completion is also verified later by
        # media_files() in status().
        for _ in range(30):
            st_obj = self._post_api("/userres/v1/get_task_status", {"taskId": task_id})
            st = int((st_obj.get("data") or {}).get("status") or 0)
            if st == 2:
                return
            if st not in (0, 1):
                raise ValueError("光鸭分享转存失败：转存任务异常")
            transfer_checkpoint(2)

    def status(self, folder: str) -> dict:
        if folder and self.media_files(folder):
            return {"status": "finished", "progress": 100.0}
        return {"status": "unknown", "progress": 0.0}

    def rename_media(self, folder: str, title: str, year=None) -> list[str]:
        season_hint = 0
        sm = re.search(r"Season\s*(\d{1,2})\s*$", folder)
        if sm:
            season_hint = int(sm.group(1))
        if not year:
            ym = re.search(r"\(((?:19|20)\d{2})\)", folder)
            year = int(ym.group(1)) if ym else None
        root_id = self._resolve_id(normalize_cloud_path(folder, default="/"), create=False)
        entries: list[tuple[str, str, str]] = []

        def walk(parent_id: str, rel: str, depth: int):
            if depth > 5:
                return
            for e in self._list_by_parent(parent_id):
                name = str(e.get("fileName") or "")
                fid = str(e.get("fileId") or "")
                if not name or not fid:
                    continue
                if self._is_dir(e):
                    walk(fid, f"{rel}/{name}" if rel else name, depth + 1)
                elif posixpath.splitext(name)[1].lower() in MEDIA_EXTS | SUBTITLE_EXTS:
                    entries.append((fid, name, rel))

        walk(root_id, "", 0)
        taken: dict[str, set[str]] = {}
        for _, name, rel in entries:
            taken.setdefault(rel, set()).add(name)
        renamed: list[str] = []
        for fid, name, rel in entries:
            new_name = normalized_media_name(title, year, name, season_hint)
            prefix = f"{folder}/{rel}" if rel else folder
            if new_name == name:
                renamed.append(f"{prefix}/{name}")
                continue
            stem, ext = posixpath.splitext(new_name)
            candidate, n = new_name, 2
            while candidate in taken.get(rel, set()):
                candidate = f"{stem} ({n}){ext}"
                n += 1
            try:
                self._post_api(
                    "/nd.bizuserres.s/v1/file/rename",
                    {"fileId": fid, "newName": candidate},
                )
            except Exception:
                renamed.append(f"{prefix}/{name}")
                continue
            taken.setdefault(rel, set()).discard(name)
            taken[rel].add(candidate)
            renamed.append(f"{prefix}/{candidate}")
        return renamed

    def media_files_by_cid(self, cid: str, prefix: str = "") -> list[str]:
        if not cid:
            return []
        found: list[str] = []

        def walk(cur_id: str, rel_prefix: str, depth: int):
            if depth > 5:
                return
            try:
                rows = self._list_by_parent(cur_id)
            except GuangyaAuthError:
                raise
            except Exception:
                return
            for e in rows:
                name = str(e.get("fileName") or "")
                if not name:
                    continue
                full = f"{rel_prefix}/{name}" if rel_prefix else name
                if self._is_dir(e):
                    walk(str(e.get("fileId") or ""), full, depth + 1)
                elif posixpath.splitext(name)[1].lower() in MEDIA_EXTS and int(e.get("fileSize") or 0) > 0:
                    found.append(full)

        walk(str(cid), prefix.rstrip("/"), 0)
        return found

    def media_files(self, folder: str) -> list[str]:
        found: list[str] = []

        def walk(path: str, depth: int):
            if depth > 5:
                return
            try:
                items = self.ls(path)
            except GuangyaAuthError:
                raise
            except Exception:
                return
            for it in items:
                if it["is_dir"]:
                    walk(it["path"], depth + 1)
                elif posixpath.splitext(it["name"])[1].lower() in MEDIA_EXTS and int(it.get("size") or 0) > 0:
                    found.append(it["path"])

        walk(normalize_cloud_path(folder, default="/"), 0)
        return found
