import contextlib
import contextvars
import hashlib
import hmac
import ipaddress
import json
import os
import posixpath
import re
import secrets
import socket
import sqlite3
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import CancelledError
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from cryptography.fernet import Fernet, InvalidToken

from .media import MediaRoute, media_route, release_year

# Scoped to one submission or verification pass. Download workers inherit the same signal.
TRANSFER_CANCEL: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar(
    "cue_transfer_cancel", default=None
)


def transfer_checkpoint(delay: float = 0) -> None:
    signal = TRANSFER_CANCEL.get()
    if signal is None:
        if delay:
            time.sleep(delay)
    elif signal.is_set() or (delay and signal.wait(delay)):
        raise CancelledError()


VIEWER_IP_CTX: contextvars.ContextVar[str] = contextvars.ContextVar("cue_viewer_ip", default="")
_TRUSTED_V4_NETS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
)
_TRUSTED_V6_NETS = (
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)
_DOCKER_BRIDGE_NET = ipaddress.ip_network("172.16.0.0/12")
_LAN_V4_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
)
_LAN_V6_NETS = (ipaddress.ip_network("fc00::/7"),)
_LOCAL_HOST_SUFFIXES = (
    ".local",
    ".lan",
    ".home",
    ".internal",
    ".arpa",
    ".ts.net",
    ".localhost",
)
_SAFE_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")
REMOTE_PBKDF2_ITERATIONS = 200_000
REMOTE_SESSION_TTL = 30 * 86400


def is_trusted_proxy_ip(raw_ip: str) -> bool:
    s = (raw_ip or "").strip()
    if not s:
        return False
    if s == "testclient":
        return True
    try:
        addr = ipaddress.ip_address(s)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if isinstance(addr, ipaddress.IPv4Address):
        return any(addr in net for net in _TRUSTED_V4_NETS)
    return any(addr in net for net in _TRUSTED_V6_NETS)


def extract_viewer_ip(client_ip: str, x_forwarded_for: str) -> str:
    if not is_trusted_proxy_ip(client_ip) or not x_forwarded_for:
        return ""
    valid_ips: list[str] = []
    for part in x_forwarded_for.split(","):
        cand = part.strip()
        if not cand:
            continue
        try:
            addr = ipaddress.ip_address(cand)
        except ValueError:
            continue
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        valid_ips.append(str(addr))
    for ip_str in reversed(valid_ips):
        if not is_trusted_proxy_ip(ip_str):
            return ip_str
    return valid_ips[-1] if valid_ips else ""


def is_container_env(
    dockerenv_path: str | Path = "/.dockerenv",
    containerenv_path: str | Path = "/run/.containerenv",
    cgroup_path: str | Path = "/proc/1/cgroup",
) -> bool:
    with contextlib.suppress(OSError):
        if Path(dockerenv_path).exists() or Path(containerenv_path).exists():
            return True
    with contextlib.suppress(OSError):
        cgroup_raw = Path(cgroup_path).read_text(encoding="utf-8", errors="ignore").lower()
        if any(token in cgroup_raw for token in ("docker", "containerd", "kubepods", "lxc")):
            return True
    return False


def detect_lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("223.5.5.5", 80))
        ip = s.getsockname()[0]
        addr = ipaddress.ip_address(ip)
        if addr.is_loopback or addr.is_unspecified:
            return ""
        if isinstance(addr, ipaddress.IPv4Address) and addr in _DOCKER_BRIDGE_NET and is_container_env():
            return ""
        return ip
    except (OSError, ValueError):
        return ""
    finally:
        s.close()


def parse_host_header(raw_host: str) -> tuple[str, int | None]:
    raw = (raw_host or "").strip()
    if not raw or any(ch in raw for ch in ("/", "\\", "?", "#", "@", " ", "\t", "\r", "\n")):
        return "", None
    try:
        parsed = urlsplit(f"http://{raw}")
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return "", None
    return host, port


def is_external_host(raw_host: str) -> bool:
    raw = (raw_host or "").strip()
    if not raw:
        return False
    host, _ = parse_host_header(raw)
    if not host:
        return True
    try:
        addr = ipaddress.ip_address(host)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return not is_trusted_proxy_ip(str(addr))
    except ValueError:
        pass
    if host in ("localhost", "testserver", "testclient"):
        return False
    if "." not in host:
        return not bool(_SAFE_HOSTNAME_RE.fullmatch(host))
    if host.endswith(_LOCAL_HOST_SUFFIXES):
        return False
    return True


def is_usable_lan_host(hostname: str, in_container: bool | None = None) -> bool:
    h = (hostname or "").strip().lower().rstrip(".")
    if not h or h in ("localhost", "testserver", "testclient", "0.0.0.0", "::", "::1"):
        return False
    try:
        addr = ipaddress.ip_address(h)
    except ValueError:
        if not _SAFE_HOSTNAME_RE.fullmatch(h):
            return False
        if "." not in h:
            return True
        return h.endswith(_LOCAL_HOST_SUFFIXES)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    if addr.is_loopback or addr.is_unspecified:
        return False
    container_flag = is_container_env() if in_container is None else in_container
    if isinstance(addr, ipaddress.IPv4Address):
        if container_flag and addr in _DOCKER_BRIDGE_NET:
            return False
        return any(addr in net for net in _LAN_V4_NETS)
    return any(addr in net for net in _LAN_V6_NETS)


def hash_remote_password(password: str, salt: bytes | None = None) -> str:
    pw = (password or "").strip()
    if not (4 <= len(pw) <= 128):
        raise ValueError("个人访问密码长度须在 4 至 128 位之间")
    salt_bytes = salt if salt is not None else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt_bytes, REMOTE_PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${salt_bytes.hex()}${dk.hex()}"


def verify_remote_password(password: str, stored_hash: str) -> bool:
    cand = (password or "").strip()
    if not cand or len(cand) > 256 or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "pbkdf2_sha256":
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected_dk = bytes.fromhex(parts[2])
    except ValueError:
        return False
    if not salt or not expected_dk:
        return False
    actual_dk = hashlib.pbkdf2_hmac("sha256", cand.encode("utf-8"), salt, REMOTE_PBKDF2_ITERATIONS)
    return hmac.compare_digest(actual_dk, expected_dk)


def is_safe_user_error(exc: BaseException) -> bool:
    if not isinstance(exc, ValueError) or isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        return False
    msg = str(exc).strip()
    if not msg:
        return False
    low = msg.lower()
    return not low.startswith(
        (
            "invalid literal for int()",
            "could not convert string to float",
            "fernet key must be",
            "expecting value:",
            "extra data:",
            "unterminated string",
        )
    )


def normalize_cloud_path(raw: str, default: str = "/Mediary Scout") -> str:
    val = str(raw if raw is not None else "").strip()
    if not val:
        val = default
    if "\\" in val or ".." in val.split("/"):
        raise ValueError("目标目录须为合法的绝对云盘路径")
    stripped = val.strip("/")
    return "/" if not stripped else posixpath.normpath("/" + stripped)



_GUANGYA_SHARE_RE = re.compile(r"^https?://(?:www\.)?guangyapan\.com/s/([0-9A-Za-z_-]+)/?(?:\?|$)")


def parse_guangya_share_url(url: str) -> tuple[str, str] | None:
    """Parse a GuangYaPan share link into (share_id, extract_code).

    The share id is the whole path segment after /s/ (splitting on "_" is
    rejected by the API); the extract code rides in ?pwd= / ?code=.
    """
    if not isinstance(url, str):
        return None
    no_fragment = url.split("#")[0]
    m = _GUANGYA_SHARE_RE.match(no_fragment)
    if not m:
        return None
    query = no_fragment.split("?", 1)[1] if "?" in no_fragment else ""
    params = dict(pair.split("=", 1) for pair in query.split("&") if "=" in pair)
    code = params.get("pwd") or params.get("code") or params.get("password") or ""
    return m.group(1), unquote(code)


def share_fields(url: str, password: str = "") -> dict:
    """Normalize supported shares once for search, copying and task deduplication."""
    if not isinstance(url, str) or len(url) > 4096:
        raise ValueError("请填写有效的光鸭分享链接")
    url = url.strip()
    parsed = parse_guangya_share_url(url)
    if not parsed:
        raise ValueError("请填写有效的光鸭分享链接")
    base = "https://www.guangyapan.com/s/"
    share_id, code = parsed
    code = str(password or code).strip()
    canonical = base + share_id + ("?pwd=" + quote(code, safe="") if code else "")
    return {
        "format": "share",
        "share_brand": "guangya",
        "share_url": canonical,
        "share_key": hashlib.sha1(canonical.encode()).hexdigest(),
    }



def private_file(path, value, validator=None):
    p = Path(path)
    if p.exists():
        with contextlib.suppress(OSError):
            os.chmod(p, 0o600)
        existing = p.read_text(encoding="utf-8").strip()
        if existing:
            if validator is not None:
                validator(existing)
            return existing
    fd, tmp_name = tempfile.mkstemp(dir=p.parent, prefix=f".{p.name}.")
    try:
        with contextlib.suppress(OSError):
            os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(value)
            f.flush()
            with contextlib.suppress(OSError):
                os.fsync(f.fileno())
        os.replace(tmp_name, p)
        with contextlib.suppress(OSError):
            os.chmod(p, 0o600)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return value


def acquire_instance_lock(lock_path):
    """Acquire a non-blocking cross-platform single-instance file lock (POSIX fcntl / Windows msvcrt)."""
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write("0")
                fh.flush()
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        raise RuntimeError("该数据目录已有 Cue 实例在运行，只支持单进程部署") from None


def safe_folder(title):
    return re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", title).strip(" .")[:100] or "Untitled"


_TECH_CUT_RE = re.compile(
    r"(?i)(?:^|[\s._\-\[\]【】()]|(?<=[\u4e00-\u9fff]))(?:2160p|1080[pi]|720p|480p|UHD|ULTRAHD|Blu-?Ray|BDMV|BDRip|WEB-?DL|WEBRip|HDTV|REMUX|HEVC|AVC|x264|x265|H\.?26[45]|Atmos|TrueHD|DTS(?:-HD)?|DDP?\d|DoVi|HDR\d*\+?|120fps|60fps)(?![A-Za-z0-9])"
)
_BRACKET_MOD_RE = re.compile(
    r"[\[【][^\]】]*(?:字幕|音轨|国语|国英|粤语|双语|简繁|特效|帧率|高码|版本|杜比|HDR|原盘|BDMV|ISO|DIY|4ksj|cmct|rarbg|dreamhd|parkhd|www\.|\.com|\.cn|\.net|\d+(?:\.\d+)?\s*[GM]B?)[^\]】]*[\]】]",
    re.I,
)


def clean_folder_title(title: str) -> str:
    s = str(title or "").strip()
    if not s:
        return "Untitled"
    s = re.sub(r"\.(?:mkv|mp4|avi|iso|ts|m2ts)$", "", s, flags=re.I)
    s = re.sub(r"^\d{3,6}[\s._-]+(?=[A-Za-z\u4e00-\u9fff\[【])", "", s)
    s = _BRACKET_MOD_RE.sub(" ", s)
    if re.match(r"^[\[【][^\]】]+[\]】]", s):
        s = re.sub(r"^[\[【]([^\]】]+)[\]】]", r"\1 ", s, count=1)
    s = re.sub(r"[\[【][^\]】]*[\]】]", " ", s)
    m_tech = _TECH_CUT_RE.search(s)
    if m_tech and m_tech.start() > 0:
        s = s[: m_tech.start()]
    s = re.sub(r"(?<=[\u4e00-\u9fff])(?:4k|2160p|1080[pi]|uhd|bd)(?![A-Za-z0-9])", "", s, flags=re.I)
    s = re.sub(r"[._]+", " ", s)
    s = re.sub(r"-\d{4,6}$", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ._-()[]【】")
    return s or str(title).strip() or "Untitled"


class Store:
    DEMO_CACHE_MAX = 4096

    def __init__(self, directory, demo_mode: bool | None = None):
        self.directory = Path(directory)
        self.demo_mode = (
            demo_mode
            if demo_mode is not None
            else os.environ.get("CUE_DEMO_MODE", "").strip().lower() in ("1", "true", "yes")
        )
        self._demo_lock = threading.Lock()
        self._demo_resources: OrderedDict[str, dict] = OrderedDict()
        perm_msg = (
            f"数据目录无写入权限（{self.directory}）。Docker 部署请使用具名卷（如 cue-data:/data），"
            f"或将宿主机挂载目录授权给容器运行用户 UID 10001（chown -R 10001:10001 目录 或 chmod 700）。"
        )
        try:
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            with contextlib.suppress(OSError):
                os.chmod(self.directory, 0o700)

            def _check_fernet(k: str) -> None:
                try:
                    Fernet(k.encode())
                except Exception as exc:
                    raise ValueError("密钥文件 master.key 已损坏，请从备份恢复或检查数据目录") from exc

            key_str = private_file(
                self.directory / "master.key", Fernet.generate_key().decode(), validator=_check_fernet
            )
            self.cipher = Fernet(key_str.encode())
            self.token = private_file(self.directory / "admin.token", secrets.token_urlsafe(32))
            self.path = self.directory / "cinebridge.db"
            self._last_resource_cleanup = 0.0
            with self.db() as db:
                db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS connections(id TEXT PRIMARY KEY, name TEXT NOT NULL,
                  kind TEXT NOT NULL, config TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, title TEXT NOT NULL, share_url TEXT NOT NULL,
                  share_key TEXT NOT NULL, downloader_id TEXT NOT NULL, folder TEXT NOT NULL,
                  status TEXT NOT NULL DEFAULT 'queued', progress REAL NOT NULL DEFAULT 0,
                  message TEXT NOT NULL DEFAULT '', files TEXT NOT NULL DEFAULT '[]',
                  created REAL NOT NULL, updated REAL NOT NULL, UNIQUE(share_key,downloader_id));
                CREATE TABLE IF NOT EXISTS resources(id TEXT PRIMARY KEY, source_id TEXT NOT NULL,
                  title TEXT NOT NULL, data TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS subscriptions(id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS watchlist(id TEXT PRIMARY KEY, subscription_id TEXT NOT NULL,
                  subject_id TEXT NOT NULL, title TEXT NOT NULL, year INTEGER, status TEXT NOT NULL,
                  task_id TEXT, last_search REAL NOT NULL DEFAULT 0, UNIQUE(subscription_id,subject_id));
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,
                  created REAL NOT NULL, message TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS idx_resources_source_created ON resources(source_id, created DESC);
                CREATE INDEX IF NOT EXISTS idx_resources_created ON resources(created);
                CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created DESC);
                CREATE INDEX IF NOT EXISTS idx_watchlist_subject ON watchlist(subject_id);
                """)
                db.execute("BEGIN IMMEDIATE")
                columns = {r[1] for r in db.execute("PRAGMA table_info(watchlist)")}
                if "cover" not in columns:
                    db.execute("ALTER TABLE watchlist ADD COLUMN cover TEXT NOT NULL DEFAULT ''")
                if "task_id" not in columns:
                    db.execute("ALTER TABLE watchlist ADD COLUMN task_id TEXT")
                if "last_search" not in columns:
                    db.execute("ALTER TABLE watchlist ADD COLUMN last_search REAL NOT NULL DEFAULT 0")
                task_columns = {r[1] for r in db.execute("PRAGMA table_info(tasks)")}
                if "selection" not in task_columns:
                    db.execute("ALTER TABLE tasks ADD COLUMN selection TEXT NOT NULL DEFAULT ''")
                if "restore_id" not in task_columns:
                    db.execute("ALTER TABLE tasks ADD COLUMN restore_id TEXT NOT NULL DEFAULT ''")
                if "incoming" not in task_columns:
                    db.execute("ALTER TABLE tasks ADD COLUMN incoming TEXT NOT NULL DEFAULT ''")
                if "source_options" not in task_columns:
                    db.execute("ALTER TABLE tasks ADD COLUMN source_options TEXT NOT NULL DEFAULT ''")
                if "magnet" in task_columns:
                    with acquire_instance_lock(self.directory / "worker.lock"):
                        db.execute("ALTER TABLE tasks RENAME COLUMN magnet TO share_url")
                        db.execute("ALTER TABLE tasks RENAME COLUMN info_hash TO share_key")
                        db.execute("UPDATE tasks SET status='archived' WHERE share_url NOT LIKE 'https://%'")
                        db.execute(
                            "UPDATE watchlist SET task_id=NULL, status='baseline' WHERE status='ready_magnet' "
                            "OR task_id IN (SELECT id FROM tasks WHERE status='archived')"
                        )
                # Retain historical rows without executing or exposing unsupported shares.
                db.create_function("is_native_share", 1, lambda url: bool(parse_guangya_share_url(url)))
                db.execute("UPDATE tasks SET status='archived' WHERE status!='archived' AND NOT is_native_share(share_url)")
                db.execute(
                    "UPDATE watchlist SET task_id=NULL, status='baseline' "
                    "WHERE task_id IN (SELECT id FROM tasks WHERE status='archived')"
                )
        except PermissionError as exc:
            raise PermissionError(perm_msg) from exc
        except sqlite3.OperationalError as exc:
            if "readonly" in str(exc).lower() or not os.access(self.directory, os.W_OK):
                raise PermissionError(perm_msg) from exc
            raise
        for db_file in (self.path, Path(f"{self.path}-wal"), Path(f"{self.path}-shm")):
            if db_file.exists():
                with contextlib.suppress(OSError):
                    os.chmod(db_file, 0o600)
        if not self.demo_mode:
            self.cleanup_resources()

    def seed_public_gateway(self, url):
        """Connect the public search gateway once on first start; deleting it is respected."""
        marker = self.directory / "public-gateway.seeded"
        if not url or marker.exists():
            return
        if not any(c["kind"] == "gateway" for c in self.connections()):
            self.save_connection({"name": "云端检索", "kind": "gateway", "config": {"url": url, "token": ""}, "enabled": True})
        marker.write_text(url + "\n", encoding="utf-8")

    @contextlib.contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextlib.contextmanager
    def write_db(self):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
            db.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    def event(self, message):
        with self.db() as db:
            db.execute("INSERT INTO events(created,message) VALUES (?,?)", (time.time(), message))
            db.execute("DELETE FROM events WHERE id < (SELECT MAX(id)-1000 FROM events)")

    def events(self):
        with self.db() as db:
            return [dict(x) for x in db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 30")]

    def get_setting(self, key, default=""):
        with self.db() as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key, value):
        with self.db() as db:
            db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES (?,?)", (key, str(value)))

    def set_secret_setting(self, key, value):
        """Store a credential setting encrypted with the local master key."""
        if value:
            value = "enc:" + self.cipher.encrypt(str(value).encode()).decode()
        self.set_setting(key, value)

    def get_secret_setting(self, key, default=""):
        raw = self.get_setting(key, "")
        if not raw:
            return default
        if raw.startswith("enc:"):
            try:
                return self.cipher.decrypt(raw[4:].encode()).decode()
            except Exception:
                return default
        return raw

    def all_settings(self):
        with self.db() as db:
            return {r[0]: r[1] for r in db.execute("SELECT key,value FROM settings")}

    def has_remote_password(self) -> bool:
        return bool(self.get_setting("remote_password_hash", ""))

    def set_remote_password(self, password: str) -> str:
        pw_hash = hash_remote_password(password)
        new_secret = secrets.token_hex(32)
        with self.write_db() as db:
            db.execute(
                "INSERT OR REPLACE INTO settings(key,value) VALUES ('remote_password_hash', ?)",
                (pw_hash,),
            )
            db.execute(
                "INSERT OR REPLACE INTO settings(key,value) VALUES ('remote_auth_secret', ?)",
                (new_secret,),
            )
        return new_secret

    def clear_remote_password(self) -> str:
        new_secret = secrets.token_hex(32)
        with self.write_db() as db:
            db.execute("DELETE FROM settings WHERE key='remote_password_hash'")
            db.execute(
                "INSERT OR REPLACE INTO settings(key,value) VALUES ('remote_auth_secret', ?)",
                (new_secret,),
            )
        return new_secret

    def check_remote_password(self, password: str) -> bool:
        stored = self.get_setting("remote_password_hash", "")
        if not stored:
            return False
        return verify_remote_password(password, stored)

    def sign_remote_session(self, now: float | None = None, ttl: int = REMOTE_SESSION_TTL) -> str:
        secret = self.get_setting("remote_auth_secret", "")
        if not secret:
            secret = secrets.token_hex(32)
            self.set_setting("remote_auth_secret", secret)
        base_ts = int(time.time() if now is None else now)
        exp = base_ts + int(ttl)
        sig = hmac.new(secret.encode("utf-8"), f"cue-remote:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{exp}.{sig}"

    def verify_remote_session(self, token: str, now: float | None = None) -> bool:
        if not token or "." not in token:
            return False
        with self.db() as db:
            rows = dict(
                db.execute(
                    "SELECT key, value FROM settings WHERE key IN ('remote_password_hash', 'remote_auth_secret')"
                ).fetchall()
            )
        if not rows.get("remote_password_hash") or not rows.get("remote_auth_secret"):
            return False
        exp_str, _, sig_str = token.partition(".")
        if not exp_str.isdigit() or not sig_str:
            return False
        exp = int(exp_str)
        cur_ts = int(time.time() if now is None else now)
        if exp <= cur_ts or exp > cur_ts + REMOTE_SESSION_TTL + 86400:
            return False
        secret = rows["remote_auth_secret"]
        expected_sig = hmac.new(
            secret.encode("utf-8"), f"cue-remote:{exp}".encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(sig_str, expected_sig)

    def save_connection(self, obj):
        from urllib.parse import urlsplit

        cid = obj.get("id") or uuid.uuid4().hex
        kind = obj["kind"]
        if kind not in ("json", "cd2", "gateway", "guangya", "pansou"):
            raise ValueError("未知连接类型")
        with self.write_db() as db:
            config = dict(obj.get("config", {}))
            if obj.get("id"):
                old_row = db.execute("SELECT * FROM connections WHERE id=?", (cid,)).fetchone()
                old = self._decode_connection(old_row, private=True) if old_row else None
                if old and not old.get("broken") and old["kind"] == kind:
                    if kind == "guangya":
                        for field in ("access_token", "refresh_token", "account", "uid", "client_id", "device_id", "token_expires_at"):
                            if not config.get(field):
                                config[field] = old["config"].get(field, "")
                    else:
                        for field in ("token",) if kind == "gateway" else ("token", "username", "password"):
                            if not config.get(field):
                                config[field] = old["config"].get(field, "")
            if kind == "guangya":
                if not config.get("access_token") and not config.get("refresh_token"):
                    raise ValueError("请先用光鸭云盘 App 扫码登录")
                config["root"] = normalize_cloud_path(config.get("root"), default="/Mediary Scout")
            else:
                url = urlsplit(config.get("url", ""))
                if (
                    url.scheme not in ("http", "https")
                    or not url.hostname
                    or url.username
                    or url.password
                    or url.fragment
                ):
                    raise ValueError("连接地址须为 HTTP(S)，凭据请填写在令牌字段")
                if kind == "gateway" and (url.scheme != "https" or url.query or set(config) - {"url", "token"}):
                    raise ValueError("云端网关须使用 HTTPS，仅填写网关地址和访问令牌")
                if kind in ("cd2", "pansou") and url.query:
                    raise ValueError("服务地址不能包含查询参数")
                if kind == "cd2" and "root" in config:
                    config["root"] = normalize_cloud_path(config.get("root"), default="/")
            encrypted = self.cipher.encrypt(json.dumps(config).encode()).decode()
            db.execute(
                "INSERT INTO connections VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "name=excluded.name,kind=excluded.kind,config=excluded.config,enabled=excluded.enabled",
                (cid, obj["name"][:100], kind, encrypted, int(obj.get("enabled", True))),
            )
            saved_row = db.execute("SELECT * FROM connections WHERE id=?", (cid,)).fetchone()
        return self._decode_connection(saved_row, private=False)

    def update_connection_config(self, cid, updates):
        """Merge credential updates (e.g. rotated GuangYaPan tokens) into a connection."""
        with self.write_db() as db:
            row = db.execute("SELECT * FROM connections WHERE id=?", (cid,)).fetchone()
            if not row:
                return None
            conn = self._decode_connection(row, private=True)
            if conn.get("broken"):
                return None
            cfg = dict(conn["config"])
            cfg.update({k: str(v) for k, v in updates.items() if v not in (None, "")})
            encrypted = self.cipher.encrypt(json.dumps(cfg).encode()).decode()
            db.execute("UPDATE connections SET config=? WHERE id=?", (encrypted, cid))
            saved_row = db.execute("SELECT * FROM connections WHERE id=?", (cid,)).fetchone()
        return self._decode_connection(saved_row, private=False)

    def _decode_connection(self, row, private=False):
        out = dict(row)
        try:
            cfg = json.loads(self.cipher.decrypt(out["config"].encode()))
            if not isinstance(cfg, dict):
                raise ValueError("invalid config")
            out["config"] = cfg
        except (InvalidToken, ValueError, TypeError):
            out["config"] = {}
            out["enabled"] = 0
            out["broken"] = True
            if not private:
                out["has_token"] = False
                out["has_cookie"] = False
                out["has_login"] = False
            return out
        if not private:
            out["has_token"] = bool(out["config"].pop("token", None))
            _access = out["config"].pop("access_token", None)
            _refresh = out["config"].pop("refresh_token", None)
            out["has_cookie"] = bool(_access or _refresh)
            out["config"].pop("client_id", None)
            out["config"].pop("device_id", None)
            out["config"].pop("token_expires_at", None)
            out["has_login"] = bool(out["config"].pop("username", None))
            out["config"].pop("password", None)
        return out

    def connection(self, cid, private=False):
        with self.db() as db:
            row = db.execute("SELECT * FROM connections WHERE id=?", (cid,)).fetchone()
        return self._decode_connection(row, private) if row else None

    def connections(self, private=False):
        with self.db() as db:
            rows = db.execute(
                "SELECT * FROM connections WHERE kind IN ('json','pansou','gateway','guangya','cd2') ORDER BY rowid"
            ).fetchall()
        return [self._decode_connection(row, private) for row in rows]

    def delete_connection(self, cid):
        with self.write_db() as db:
            if db.execute(
                "SELECT 1 FROM tasks WHERE downloader_id=? AND status NOT IN ('completed','cancelled','archived')",
                (cid,),
            ).fetchone():
                raise ValueError("连接仍有关联任务，请先处理任务")
            for (raw_sub,) in db.execute("SELECT data FROM subscriptions ORDER BY rowid").fetchall():
                with contextlib.suppress(ValueError, TypeError):
                    sub = json.loads(raw_sub)
                    if isinstance(sub, dict) and sub.get("downloader_id") == cid:
                        raise ValueError("连接仍被订阅使用")
            db.execute("DELETE FROM connections WHERE id=?", (cid,))

    @staticmethod
    def media_folder(root, title, year=None, name="", tmdb_id=None, *, route: MediaRoute | None = None):
        """Build the destination from the same classification used for TMDB lookup."""
        norm_root = normalize_cloud_path(root, default="/")
        if norm_root == "/Cue影音":
            norm_root = "/Mediary Scout"
        category, season = route or media_route(title, name)
        clean = safe_folder(clean_folder_title(title))
        yr = None
        try:
            yr = int(year) if year else None
        except (TypeError, ValueError):
            yr = None
        if not yr:
            yr = release_year(title, name)
        if yr and clean.endswith(f" {yr}"):
            clean = clean[: -len(str(yr)) - 1].rstrip()
        if category == "TV" and yr:
            # clean_folder_title strips trailing punctuation, including a closing parenthesis.
            clean = re.sub(rf"\s*\({yr}\)?$", "", clean).rstrip() or clean
            folder_name = f"{clean}({yr})"
        else:
            folder_name = f"{clean} ({yr})" if yr and f"({yr})" not in clean else clean
        if tmdb_id and category != "TV":
            folder_name += f" {{tmdb-{int(tmdb_id)}}}"
        folder = f"{norm_root.rstrip('/')}/{category}/{folder_name}"
        if category in ("TV", "Anime") and season:
            folder += f"/Season {season:02d}"
        return folder

    def enqueue_share(
        self, title, share_url, password, downloader_id, root, year=None, name="", tmdb_id=None, alternatives=(),
        *, route: MediaRoute | None = None, library_title=None,
    ):
        fields = share_fields(share_url, password)
        canonical, h = fields["share_url"], fields["share_key"]
        sources = {canonical: name}
        for alternative in alternatives:
            url, label = (alternative, "") if isinstance(alternative, str) else alternative
            sources.setdefault(share_fields(url)["share_url"], label)
        # Keep an encrypted snapshot beyond the search-cache lifetime, never in public task responses.
        options = self.cipher.encrypt(json.dumps(sources).encode()).decode() if len(sources) > 1 or name else ""
        if not isinstance(root, str) or not root.startswith("/") or ".." in root.split("/") or "\\" in root:
            raise ValueError("目标目录须为绝对云盘路径")
        folder = self.media_folder(root, library_title or title, year=year, name=name, tmdb_id=tmdb_id, route=route)
        now = time.time()
        with self.write_db() as db:
            existing = db.execute(
                "SELECT id, status FROM tasks WHERE share_key=? AND downloader_id=?", (h, downloader_id)
            ).fetchone()
            if existing:
                tid, old_status = existing[0], existing[1]
                if old_status in ("cancelled", "failed"):
                    db.execute(
                        "UPDATE tasks SET title=?,share_url=?,folder=?,status='queued',progress=0,message='已重新提交',updated=? WHERE id=?",
                        (title[:200], canonical, folder, now, tid),
                    )
            else:
                tid = uuid.uuid4().hex
                db.execute(
                    "INSERT INTO tasks(id,title,share_url,share_key,downloader_id,folder,created,updated) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (tid, title[:200], canonical, h, downloader_id, folder, now, now),
                )
            if not existing or old_status in ("cancelled", "failed"):
                db.execute("UPDATE tasks SET source_options=?,incoming='',restore_id='',selection='' WHERE id=?", (options, tid))
            saved = db.execute("SELECT * FROM tasks WHERE status!='archived' AND id=?", (tid,)).fetchone()
        return self._decode_task(saved)

    def task_sources(self, task):
        with self.db() as db:
            row = db.execute("SELECT source_options FROM tasks WHERE id=?", (task["id"],)).fetchone()
        if not row or not row[0]:
            return [(task["share_url"], "")]
        sources = json.loads(self.cipher.decrypt(row[0].encode()))
        entries = sources.items() if isinstance(sources, dict) else ((url, "") for url in sources)
        return [(url, label or "") for url, label in entries if isinstance(url, str) and parse_guangya_share_url(url)]

    def select_task_source(self, tid, url):
        """Keep the task ID and watchlist link stable. Never claim another task's share."""
        fields = share_fields(url)
        with self.write_db() as db:
            changed = db.execute(
                "UPDATE OR IGNORE tasks SET share_url=?,share_key=?,updated=? WHERE id=? AND status='submitting'",
                (fields["share_url"], fields["share_key"], time.time(), tid),
            )
            return changed.rowcount == 1

    def delete_task(self, tid):
        with self.write_db() as db:
            row = db.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
            if not row:
                raise ValueError("任务不存在")
            if row[0] == "submitting":
                raise ValueError("任务正在提交中，请稍后再试")
            db.execute(
                "UPDATE watchlist SET task_id=NULL, "
                "status=CASE WHEN status='queued' THEN 'baseline' ELSE status END "
                "WHERE task_id=?",
                (tid,),
            )
            db.execute("DELETE FROM tasks WHERE id=?", (tid,))

    def cancel_task(self, tid):
        """Cancel and detach the subscription atomically, without rescheduling it."""
        with self.write_db() as db:
            row = db.execute("SELECT status FROM tasks WHERE id=?", (tid,)).fetchone()
            if not row:
                raise ValueError("任务不存在")
            if row[0] == "cancelled":
                return
            if row[0] not in ("queued", "submitting", "submitted", "downloading", "downloaded"):
                raise ValueError("任务已结束或需核对，无法取消")
            message = "已取消排队" if row[0] == "queued" else "已取消本地任务，网盘已接收的操作可能继续"
            db.execute(
                "UPDATE tasks SET status='cancelled', message=?, updated=? WHERE id=?",
                (message, time.time(), tid),
            )
            db.execute(
                "UPDATE watchlist SET task_id=NULL, status='baseline' WHERE task_id=? AND status='queued'",
                (tid,),
            )

    def unbind_guangya(self):
        now = time.time()
        with self.write_db() as db:
            guangya_ids = [
                r[0] for r in db.execute("SELECT id FROM connections WHERE kind='guangya'").fetchall()
            ]
            for cid in guangya_ids:
                active_tids = [
                    r[0]
                    for r in db.execute(
                        "SELECT id FROM tasks WHERE downloader_id=? AND status NOT IN ('completed','cancelled','archived')",
                        (cid,),
                    ).fetchall()
                ]
                for tid in active_tids:
                    db.execute(
                        "UPDATE watchlist SET task_id=NULL, status='baseline' WHERE task_id=? AND status='queued'",
                        (tid,),
                    )
                db.execute(
                    "UPDATE tasks SET status='cancelled',message='已解绑光鸭云盘连接',updated=? "
                    "WHERE downloader_id=? AND status NOT IN ('completed','cancelled','archived')",
                    (now, cid),
                )
                db.execute("DELETE FROM connections WHERE id=?", (cid,))
            for (raw_sub,) in db.execute("SELECT data FROM subscriptions ORDER BY rowid").fetchall():
                try:
                    sub = json.loads(raw_sub)
                except ValueError:
                    continue
                if sub.get("downloader_id") in guangya_ids or sub.get("auto_download"):
                    sub["auto_download"] = False
                    sub["downloader_id"] = ""
                    db.execute("UPDATE subscriptions SET data=? WHERE id=?", (json.dumps(sub), sub["id"]))
        return guangya_ids

    @staticmethod
    def _decode_task(row):
        out = dict(row)
        out.pop("source_options", None)
        out.pop("selection", None)
        out["restore_pending"] = bool(out.pop("restore_id", ""))
        try:
            files = json.loads(out["files"])
            out["files"] = files if isinstance(files, list) else []
        except (ValueError, TypeError):
            out["files"] = []
        return out

    def task(self, tid):
        with self.db() as db:
            row = db.execute("SELECT * FROM tasks WHERE status!='archived' AND id=?", (tid,)).fetchone()
        return self._decode_task(row) if row else None

    def tasks(self):
        with self.db() as db:
            rows = db.execute("SELECT * FROM tasks WHERE status!='archived' ORDER BY created DESC").fetchall()
        return [self._decode_task(row) for row in rows]

    def restore_id(self, tid):
        with self.db() as db:
            row = db.execute("SELECT restore_id FROM tasks WHERE id=?", (tid,)).fetchone()
        return self.cipher.decrypt(row[0].encode()).decode()

    def task_selection(self, tid):
        with self.db() as db:
            row = db.execute("SELECT selection FROM tasks WHERE id=?", (tid,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def update_task(self, tid, **fields):
        allowed = {"status", "progress", "message", "files", "incoming", "folder", "restore_id", "selection"}
        if not fields or not fields.keys() <= allowed:
            raise ValueError("非法任务更新")
        if fields.get("status") == "queued":
            fields.update(incoming="", restore_id="", selection={})
        if "selection" in fields:
            fields["selection"] = json.dumps(fields["selection"]) if fields["selection"] else ""
        if fields.get("restore_id"):
            fields["restore_id"] = self.cipher.encrypt(fields["restore_id"].encode()).decode()
        if "files" in fields:
            fields["files"] = json.dumps(fields["files"])
        fields["updated"] = time.time()
        with self.db() as db:
            db.execute(
                "UPDATE tasks SET " + ",".join(k + "=?" for k in fields) + " WHERE id=?",
                (*fields.values(), tid),
            )

    def claim(self):
        with self.write_db() as db:
            row = db.execute("SELECT id FROM tasks WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
            if not row:
                return None
            db.execute("UPDATE tasks SET status='submitting',updated=? WHERE id=?", (time.time(), row[0]))
            claimed = db.execute("SELECT * FROM tasks WHERE status!='archived' AND id=?", (row[0],)).fetchone()
        return self._decode_task(claimed) if claimed else None

    def recover(self):
        with self.write_db() as db:
            db.execute(
                "UPDATE tasks SET status='needs_review',message='服务重启，请核对光鸭暂存目录和分季目录' "
                "WHERE incoming!='' AND status IN ('submitting', 'downloaded')"
            )
            db.execute(
                "UPDATE tasks SET status='needs_review',message='服务重启，正在核对远端提交结果' WHERE status='submitting'"
            )

    @staticmethod
    def _prepare_resource(item, source_id, now):
        value = dict(item, source_id=source_id)
        value.update(share_fields(item.get("share_url"), item.get("share_password")))
        value.pop("share_password", None)
        rid = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:24]
        value["id"] = rid
        return value, (rid, source_id, item["title"], json.dumps(value), now)

    def cache_resource(self, item, source_id):
        return self.cache_resources([item], source_id)[0]

    def cache_resources(self, items, source_id, ttl_seconds=86400):
        now = time.time()
        values, rows = [], []
        for item in items:
            value, row = self._prepare_resource(item, source_id, now)
            values.append(value)
            rows.append(row)
        if self.demo_mode:
            with self._demo_lock:
                if ttl_seconds > 0 and now - self._last_resource_cleanup >= 300:
                    cutoff = now - ttl_seconds
                    stale = [
                        k
                        for k, v in self._demo_resources.items()
                        if v.get("source_id") != "import" and v.get("_created", 0.0) < cutoff
                    ]
                    for k in stale:
                        self._demo_resources.pop(k, None)
                    self._last_resource_cleanup = now
                for value in values:
                    rid = value["id"]
                    self._demo_resources[rid] = dict(value, _created=now)
                    self._demo_resources.move_to_end(rid)
                while len(self._demo_resources) > self.DEMO_CACHE_MAX:
                    self._demo_resources.popitem(last=False)
            return values
        if not rows and now - self._last_resource_cleanup < 300:
            return values
        with self.write_db() as db:
            if rows:
                db.executemany("INSERT OR REPLACE INTO resources VALUES (?,?,?,?,?)", rows)
            if ttl_seconds > 0 and now - self._last_resource_cleanup >= 300:
                db.execute(
                    "DELETE FROM resources WHERE source_id != 'import' AND created < ?",
                    (now - ttl_seconds,),
                )
                self._last_resource_cleanup = now
        return values

    def cleanup_resources(self, max_age=86400):
        now = time.time()
        if self.demo_mode:
            with self._demo_lock:
                cutoff = now - max_age
                stale = [
                    k
                    for k, v in self._demo_resources.items()
                    if v.get("source_id") != "import" and v.get("_created", 0.0) < cutoff
                ]
                for k in stale:
                    self._demo_resources.pop(k, None)
                self._last_resource_cleanup = now
                return len(stale)
        with self.write_db() as db:
            cur = db.execute(
                "DELETE FROM resources WHERE source_id != 'import' AND created < ?",
                (now - max_age,),
            )
            self._last_resource_cleanup = now
            return cur.rowcount

    def resource(self, rid):
        if self.demo_mode:
            with self._demo_lock:
                entry = self._demo_resources.get(rid)
                if entry is not None:
                    self._demo_resources.move_to_end(rid)
                    out = dict(entry)
                    out.pop("_created", None)
                    return out
        with self.db() as db:
            row = db.execute("SELECT data FROM resources WHERE id=?", (rid,)).fetchone()
        if not row:
            return None
        try:
            item = json.loads(row[0])
            if isinstance(item, dict) and item.get("format") == "share":
                item.update(share_fields(item.get("share_url"), item.pop("share_password", "")))
                return item
        except ValueError:
            pass
        return None

    def imported_resources(self, query):
        needle = query.casefold()
        norm_needle = re.sub(r"[^\w]|_", "", needle)
        if self.demo_mode:
            with self._demo_lock:
                candidates = [
                    {k: v for k, v in entry.items() if k != "_created"}
                    for entry in reversed(self._demo_resources.values())
                    if entry.get("source_id") == "import"
                ]
        else:
            with self.db() as db:
                rows = db.execute(
                    "SELECT data FROM resources WHERE source_id='import' ORDER BY created DESC"
                ).fetchall()
            candidates = []
            for r in rows:
                with contextlib.suppress(ValueError, TypeError):
                    obj = json.loads(r[0])
                    if isinstance(obj, dict):
                        candidates.append(obj)
        out = []
        for obj in candidates:
            if obj.get("format") != "share":
                continue
            try:
                obj.update(share_fields(obj.get("share_url"), obj.pop("share_password", "")))
            except ValueError:
                continue
            title = str(obj.get("title") or "")
            raw_title = str(obj.get("raw_title") or "")
            hay = f"{title} {raw_title}".casefold()
            norm_hay = re.sub(r"[^\w]|_", "", hay)
            if needle in hay or (norm_needle and norm_needle in norm_hay):
                out.append(obj)
        return out

    def save_subscription(self, obj):
        sid = obj.get("id") or uuid.uuid4().hex
        with self.write_db() as db:
            old_row = db.execute("SELECT data FROM subscriptions WHERE id=?", (sid,)).fetchone()
            old = {}
            if old_row:
                with contextlib.suppress(ValueError, TypeError):
                    parsed = json.loads(old_row[0])
                    if isinstance(parsed, dict):
                        old = parsed
            merged = {**old, **obj, "id": sid}
            merged.setdefault("initialized", False)
            merged.setdefault("enabled", True)
            merged.setdefault("last_poll", 0)
            merged.setdefault("message", "")
            db.execute("INSERT OR REPLACE INTO subscriptions VALUES (?,?)", (sid, json.dumps(merged)))
        return merged

    def subscription(self, sid):
        with self.db() as db:
            row = db.execute("SELECT data FROM subscriptions WHERE id=?", (sid,)).fetchone()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except ValueError:
            return None

    def subscriptions(self):
        with self.db() as db:
            rows = db.execute("SELECT data FROM subscriptions ORDER BY rowid").fetchall()
        out = []
        for r in rows:
            with contextlib.suppress(ValueError, TypeError):
                obj = json.loads(r[0])
                if isinstance(obj, dict):
                    out.append(obj)
        return out

    def delete_subscription(self, sid):
        with self.write_db() as db:
            db.execute("DELETE FROM watchlist WHERE subscription_id=?", (sid,))
            db.execute("DELETE FROM subscriptions WHERE id=?", (sid,))

    def watchlist_cover(self, subject_id):
        with self.db() as db:
            row = db.execute(
                "SELECT cover FROM watchlist WHERE subject_id=? AND cover!='' ORDER BY rowid DESC LIMIT 1",
                (subject_id,),
            ).fetchone()
        return row[0] if row else ""

    _WATCHLIST_SELECT = (
        "SELECT id, subscription_id, subject_id, title, year, status, task_id, last_search, cover FROM watchlist"
    )

    def watchlist(self):
        with self.db() as db:
            return [dict(r) for r in db.execute(self._WATCHLIST_SELECT + " ORDER BY rowid DESC")]

    def watchlist_item(self, wid):
        with self.db() as db:
            row = db.execute(self._WATCHLIST_SELECT + " WHERE id=?", (wid,)).fetchone()
            return dict(row) if row else None

    def watch_item(self, wid):
        with self.write_db() as db:
            row = db.execute(self._WATCHLIST_SELECT + " WHERE id=?", (wid,)).fetchone()
            if not row:
                raise ValueError("想看条目不存在")
            can_reset = row["status"] in ("baseline", "needs_review", "waiting")
            if not can_reset and row["status"] == "queued":
                tid = row["task_id"]
                t_row = (
                    db.execute("SELECT status, downloader_id FROM tasks WHERE id=?", (tid,)).fetchone()
                    if tid
                    else None
                )
                if not t_row or t_row[0] in ("cancelled", "failed"):
                    can_reset = True
                elif not db.execute("SELECT 1 FROM connections WHERE id=?", (t_row[1],)).fetchone():
                    can_reset = True
            if can_reset:
                db.execute("UPDATE watchlist SET status='waiting', task_id=NULL, last_search=0 WHERE id=?", (wid,))
            updated = db.execute(self._WATCHLIST_SELECT + " WHERE id=?", (wid,)).fetchone()
            return dict(updated)

    def watch_all_baseline(self):
        with self.write_db() as db:
            cur = db.execute(
                "UPDATE watchlist SET status='waiting', task_id=NULL, last_search=0 "
                "WHERE status IN ('baseline', 'needs_review') "
                "OR (status='queued' AND (task_id IS NULL OR task_id NOT IN "
                "(SELECT id FROM tasks WHERE status NOT IN ('cancelled', 'failed') "
                "AND downloader_id IN (SELECT id FROM connections))))"
            )
            count = cur.rowcount
            for (raw_sub,) in db.execute("SELECT data FROM subscriptions ORDER BY rowid").fetchall():
                with contextlib.suppress(ValueError, TypeError):
                    sub = json.loads(raw_sub)
                    if isinstance(sub, dict) and sub.get("id"):
                        sub["import_history"] = True
                        db.execute("UPDATE subscriptions SET data=? WHERE id=?", (json.dumps(sub), sub["id"]))
        return count
