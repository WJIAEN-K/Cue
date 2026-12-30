"""Quark （夸克网盘） support: QR-code login, share parsing, save-to-own-drive
and CDN download-link resolution.

Protocol notes (live-verified by the Mediary Scout project, 0BSD, and
partially re-verified 2026-12-30): cookie auth against drive-pc.quark.cn,
JSON envelope {code, message, data} with code==0 success, dead cookie is
HTTP 401 / code 31001. QR login rides the Alibaba CAS flow at uop.quark.cn.
The CDN download URL requires Cookie + Referer + desktop-client UA headers;
a bare fetch may be refused, which callers must surface honestly.
"""

from __future__ import annotations

import os
import re
import uuid
from urllib.parse import quote, urlsplit

import httpx

from .connectors import _discover_system_http_proxy
from .core import (
    parse_quark_share_url,  # noqa: F401  (re-exported)
    transfer_checkpoint,
)

QUARK_BASE = "https://drive-pc.quark.cn"
QUARK_QUERY = {"pr": "ucpro", "fr": "pc", "uc_param_str": ""}
CAS_BASE = "https://uop.quark.cn/cas/ajax"
CLIENT_ID = "532"
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124 Safari/537.36"
)
DOWNLOAD_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "quark-cloud-drive/2.5.20 Chrome/100.0.4896.160 Electron/18.3.5.4-b478491100 "
    "Safari/537.36 Channel/pckk_other_ch"
)
COOKIE_KEYS = ["__pus", "__uid", "__kps", "__ktd", "__puus", "_UP_A4A_11_", "_UP_D_"]
MEDIA_EXTS = {".mkv", ".mp4", ".avi", ".mov", ".wmv", ".ts", ".m2ts", ".flv", ".webm", ".iso"}
SUB_EXTS = {".ass", ".ssa", ".srt", ".vtt", ".sup"}


def _http_client():
    # Quark geo-blocks some egress IPs; allow routing via a user proxy
    # (e.g. an SSH-tunneled HTTP proxy on a CN/HK server).
    # Plain httpx client: Cue's compact TLS context (for Cloudflare edges)
    # is rejected by Quark with TLSV1_ALERT_INTERNAL_ERROR.
    proxy_url = os.environ.get("QUARK_HTTP_PROXY", "").strip() or _discover_system_http_proxy(
        allow_port_probe=False
    )
    return httpx.Client(proxy=proxy_url or None, trust_env=False, timeout=20.0)




class QuarkQrLogin:
    def __init__(self, http=None):
        self.http = http or _http_client()

    def _headers(self, cookie=""):
        h = {"User-Agent": UA, "Referer": "https://pan.quark.cn/", "Accept": "application/json"}
        if cookie:
            h["Cookie"] = cookie
        return h

    def start(self):
        r = self.http.get(
            f"{CAS_BASE}/getTokenForQrcodeLogin",
            params={"client_id": CLIENT_ID, "v": "1.2", "request_id": str(uuid.uuid4()), "uc_param_str": ""},
            headers=self._headers(),
            timeout=15.0,
        )
        r.raise_for_status()
        token = (((r.json().get("data") or {}).get("members") or {}).get("token") or "")
        if not token:
            raise ValueError("夸克扫码登录：未拿到 token")
        content = f"https://su.quark.cn/4_eMHBJ?token={token}&client_id={CLIENT_ID}&v=1.2&uc_param_str="
        return {"token": token, "qrcode_content": content}

    def poll(self, token: str):
        """Return ('waiting'|'expired'|'confirmed', service_ticket)."""
        r = self.http.get(
            f"{CAS_BASE}/getServiceTicketByQrcodeToken",
            params={
                "client_id": CLIENT_ID, "v": "1.2", "request_id": str(uuid.uuid4()),
                "token": token, "uc_param_str": "",
            },
            headers=self._headers(),
            timeout=15.0,
        )
        r.raise_for_status()
        data = r.json()
        ticket = (((data.get("data") or {}).get("members") or {}).get("service_ticket") or "")
        if data.get("status") == 2000000 and ticket:
            return "confirmed", ticket
        if data.get("status") == 50004002:
            return "expired", ""
        return "waiting", ""

    def exchange_cookie(self, service_ticket: str) -> str:
        jar: dict[str, str] = {}
        url = f"https://pan.quark.cn/account/info?st={quote(service_ticket)}&fr=pc&platform=pc"
        for _ in range(6):
            host = urlsplit(url).hostname or ""
            if not (host == "quark.cn" or host.endswith(".quark.cn")):
                raise ValueError("夸克扫码登录：兑换跳转离开了夸克域名")
            cookie = "; ".join(f"{k}={v}" for k, v in jar.items())
            r = self.http.get(url, headers=self._headers(cookie), timeout=15.0, follow_redirects=False)
            for raw in r.headers.get_list("set-cookie") if hasattr(r.headers, "get_list") else []:
                pair = raw.split(";")[0]
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    if v.strip():
                        jar[k.strip()] = v.strip()
            loc = r.headers.get("location")
            if r.status_code in (301, 302, 303, 307, 308) and loc:
                from urllib.parse import urljoin

                url = urljoin(url, loc)
                continue
            break
        if not jar.get("__pus"):
            raise ValueError("夸克扫码登录：兑换 cookie 失败（缺 __pus），请改用手动粘贴 cookie")
        return "; ".join(f"{k}={jar[k]}" for k in COOKIE_KEYS if jar.get(k))


class QuarkClient:
    def __init__(self, cookie: str, http=None, on_cookie_update=None):
        self.cookie = (cookie or "").strip()
        self.http = http or _http_client()
        self.on_cookie_update = on_cookie_update

    def _headers(self, ua=UA):
        return {
            "User-Agent": ua,
            "Referer": "https://pan.quark.cn/",
            "Origin": "https://pan.quark.cn",
            "Accept": "application/json, text/plain, */*",
            "Cookie": self.cookie,
        }

    def _call(self, method, path, params=None, body=None, ua=UA):
        transfer_checkpoint()
        merged = dict(QUARK_QUERY)
        merged.update(params or {})
        r = self.http.request(
            method, f"{QUARK_BASE}{path}", params=merged, json=body,
            headers=self._headers(ua), timeout=20.0, follow_redirects=True,
        )
        self._absorb_puus(r)
        try:
            data = r.json()
        except Exception:
            raise ValueError(f"夸克接口返回异常（HTTP {r.status_code}）")
        if r.status_code == 401 or data.get("code") == 31001:
            raise ValueError("夸克 cookie 已失效，请重新扫码绑定")
        if data.get("code") != 0:
            raise ValueError(f"夸克接口错误：{data.get('message') or data.get('code')}")
        return data.get("data")

    def _absorb_puus(self, response):
        try:
            cookies = response.headers.get_list("set-cookie")
        except Exception:
            cookies = []
        for raw in cookies or []:
            pair = raw.split(";")[0]
            if pair.startswith("__puus=") and len(pair) > 7:
                new = pair.split("=", 1)[1].strip()
                parts = [p for p in self.cookie.split("; ") if not p.startswith("__puus=")]
                parts.append(f"__puus={new}")
                self.cookie = "; ".join(parts)
                if self.on_cookie_update:
                    self.on_cookie_update(self.cookie)

    # -- share ------------------------------------------------------------
    def share_token(self, pwd_id: str, passcode: str = "") -> str:
        data = self._call("POST", "/1/clouddrive/share/sharepage/token",
                          body={"pwd_id": pwd_id, "passcode": passcode})
        stoken = (data or {}).get("stoken") or ""
        if not stoken:
            raise ValueError("夸克分享解析失败：未拿到 stoken（分享可能已失效或被封禁）")
        return stoken

    def share_list(self, pwd_id: str, stoken: str, pdir_fid: str = "0") -> list:
        items, page = [], 1
        while True:
            data = self._call("GET", "/1/clouddrive/share/sharepage/detail", params={
                "pwd_id": pwd_id, "stoken": stoken, "pdir_fid": pdir_fid, "force": "0",
                "_page": str(page), "_size": "100", "_fetch_banner": "0",
                "_fetch_share": "0", "_fetch_total": "1", "_sort": "file_type:asc,updated_at:desc",
            })
            batch = (data or {}).get("list") or []
            items.extend(batch)
            total = int(((data or {}).get("metadata") or {}).get("_total") or len(items))
            if len(items) >= total or not batch:
                return items
            page += 1

    def share_media_files(self, pwd_id: str, stoken: str, max_depth: int = 4) -> list:
        """Recursively collect media+subtitle files inside a share."""
        out = []

        def walk(pdir_fid, depth):
            for item in self.share_list(pwd_id, stoken, pdir_fid):
                if item.get("dir"):
                    if depth < max_depth:
                        walk(item.get("fid") or "0", depth + 1)
                else:
                    name = item.get("file_name") or ""
                    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
                    if ext in MEDIA_EXTS or ext in SUB_EXTS:
                        out.append(item)

        walk("0", 0)
        return out

    def share_md5s(self, pwd_id: str, stoken: str, items: list) -> dict[str, str]:
        """Fetch metadata only. Never follow a download URL or pair files by list order."""
        files = {i["fid"]: i for i in items if i.get("fid") and i.get("share_fid_token")}
        result = {}
        fids = list(files)
        for offset in range(0, len(fids), 50):
            batch = fids[offset:offset + 50]
            data = self._call(
                "POST", "/1/clouddrive/file/download", ua=DOWNLOAD_UA,
                body={"fids": batch, "pwd_id": pwd_id, "stoken": stoken,
                      "fids_token": [files[fid]["share_fid_token"] for fid in batch]},
            )
            for row in data if isinstance(data, list) else [data]:
                if not isinstance(row, dict) or row.get("fid") not in batch:
                    continue
                fid = row["fid"]
                digest = str(row.get("md5") or "").strip().lower()
                if not re.fullmatch("[a-f0-9]{32}", digest) or digest == "0" * 32:
                    continue
                size = str(row.get("size") or "")
                if size.isdecimal() and int(size) > 0 and size == str(files[fid].get("size")):
                    result[fid] = digest
        return result

    def save_share(self, pwd_id: str, stoken: str, items: list, to_pdir_fid: str = "0") -> str:
        data = self._call("POST", "/1/clouddrive/share/sharepage/save", body={
            "fid_list": [i["fid"] for i in items],
            "fid_token_list": [i.get("share_fid_token", "") for i in items],
            "to_pdir_fid": to_pdir_fid, "pwd_id": pwd_id, "stoken": stoken,
            "pdir_fid": "0", "scene": "link",
        })
        task_id = (data or {}).get("task_id") or ""
        if not task_id:
            raise ValueError("夸克转存失败：未返回 task_id")
        return str(task_id)

    def poll_task(self, task_id: str, attempts: int = 30, delay: float = 1.0) -> bool:
        for i in range(attempts):
            data = self._call("GET", "/1/clouddrive/task",
                              params={"task_id": task_id, "retry_index": str(i)})
            if int((data or {}).get("status") or 0) == 2:
                return True
            transfer_checkpoint(delay)
        return False

    # -- own drive ----------------------------------------------------------
    def list_own(self, pdir_fid: str = "0") -> list:
        items, page = [], 1
        while True:
            data = self._call("GET", "/1/clouddrive/file/sort", params={
                "pdir_fid": pdir_fid, "_page": str(page), "_size": "100",
                "_fetch_total": "1", "_sort": "file_type:asc,updated_at:desc",
            })
            batch = (data or {}).get("list") or []
            items.extend(batch)
            total = int(((data or {}).get("metadata") or {}).get("_total") or len(items))
            if len(items) >= total or not batch:
                return items
            page += 1

    def create_folder(self, name: str, parent_id: str = "0") -> str:
        data = self._call("POST", "/1/clouddrive/file", body={
            "pdir_fid": parent_id, "file_name": name, "dir_path": "", "dir_init_lock": False,
        })
        fid = (data or {}).get("fid") or ""
        if not fid:
            raise ValueError("夸克建文件夹失败")
        return str(fid)

    def ensure_folder(self, name: str) -> str:
        for item in self.list_own("0"):
            if item.get("dir") and item.get("file_name") == name:
                return str(item["fid"])
        return self.create_folder(name)

    def download_url(self, fid: str) -> dict:
        data = self._call("POST", "/1/clouddrive/file/download",
                          body={"fids": [fid]}, ua=DOWNLOAD_UA)
        items = data if isinstance(data, list) else [data]
        first = next((i for i in items if isinstance(i, dict)), None)
        if not first or not first.get("download_url"):
            raise ValueError("夸克直链获取失败")
        return {
            "url": first["download_url"],
            "file_name": first.get("file_name") or "",
            "size": int(first.get("size") or 0),
            "headers": {"Cookie": self.cookie, "Referer": "https://pan.quark.cn/", "User-Agent": DOWNLOAD_UA},
        }

    def delete_files(self, fids: list):
        data = self._call("POST", "/1/clouddrive/file/delete", body={
            "action_type": 2, "filelist": fids, "exclude_fids": [],
        })
        task_id = (data or {}).get("task_id")
        if task_id:
            self.poll_task(str(task_id), attempts=10, delay=0.8)

    def user_info(self) -> dict:
        data = self._call("GET", "/1/clouddrive/member")
        return {
            "total_capacity": int((data or {}).get("total_capacity") or 0),
            "use_capacity": int((data or {}).get("use_capacity") or 0),
        }
