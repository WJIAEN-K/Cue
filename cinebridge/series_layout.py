"""Plan season folders before touching a cloud file, then verify by file ID and size."""

import posixpath
import re
import unicodedata
from collections import defaultdict
from typing import NamedTuple

from .connectors import _extract_resolution, is_dolby_vision
from .core import Store, normalize_cloud_path, transfer_checkpoint
from .guangya import MEDIA_EXTS, SUBTITLE_EXTS, normalized_episode_name, subtitle_suffix
from .media import MediaRoute, extract_seasons, has_attached_seasons, primary_season
from .patrol import episode_of, parse_show_folder

_SIMPLIFIED = re.compile(
    r"(?i)[简簡](?:[体體中英繁日韩韓]|\s*[/+&]\s*[英繁日韩韓])|"
    r"(?<![a-z0-9])(?:chs|sc|zh[-_. ](?:cn|hans)|simplified(?:[ ._-]+chinese)?)(?![a-z0-9])"
)
_OTHER_SUBTITLE = re.compile(
    r"(?i)繁[体體中英日韩韓]|[英日韩韓]文字幕|(?<![a-z0-9])(?:cht|tc|zh[-_. ](?:tw|hk|hant)|traditional)(?![a-z0-9])"
)
_NO_SIMPLIFIED = re.compile(r"[无無][简簡][体體中]|[仅僅](?:繁[体體中]|[英日韩韓]文)")
_EMBEDDED = re.compile(r"[内內][封嵌掛挂]|硬字幕")
_RESOLUTION = re.compile(r"(?i)(?<![a-z0-9])(?:4k|uhd|2160p|1080[pi]|720p)(?![a-z0-9])")
_OTHER_SUB_EXTENSION = re.compile(r"(?i)[._ -](?:en|eng|ja|jpn|ko|kor)$")
_SUB_DIR = re.compile(r"(?i)^subs?(?:titles)?$|字幕")
_EXTRA = re.compile(r"(?i)预告|花絮|(?<![a-z0-9])(?:sample|trailer)(?![a-z0-9])")


class _ShareFile(NamedTuple):
    path: str
    parent: str
    stem: str
    fid: str
    size: int


class _VideoVersion(NamedTuple):
    file: _ShareFile
    resolution: int
    simplified: bool
    dolby_vision: bool


def _language_marker(text):
    if _NO_SIMPLIFIED.search(text):
        return False
    if _SIMPLIFIED.search(text):
        return True
    if _OTHER_SUBTITLE.search(text):
        return False
    return None


def _subtitle_language(label):
    for component in reversed(label.split("/")):
        language = _language_marker(component)
        if language is not None:
            return language
    return None


def _release_evidence(label, resolution, season, *, embedded):
    """Use published labels from this share when the file and folder labels are inconclusive."""
    if not label or (has_attached_seasons(label) and primary_season("", label) != season):
        return False, False
    parts = list(_RESOLUTION.finditer(label))
    if not parts:
        return bool((embedded or _EMBEDDED.search(label)) and _language_marker(label)), is_dolby_vision(label)
    prefix = label[: parts[0].start()]
    segments = [
        (_extract_resolution({"name": part[0]}), label[part.start() : end])
        for part, end in zip(parts, [p.start() for p in parts[1:]] + [len(label)])
    ]
    relevant = [text for quality, text in segments if quality == resolution]
    if not relevant:
        return False, not resolution and is_dolby_vision(label)
    # One trailing subtitle label can describe several listed resolutions.
    # Earlier language labels make the claims specific to their respective versions.
    earlier_language = any(_language_marker(text) is not None for _, text in segments[:-1])
    subtitle_labels = relevant if earlier_language else [label]
    simplified = any((embedded or _EMBEDDED.search(text)) and _language_marker(text) for text in subtitle_labels)
    dolby_vision = any(is_dolby_vision(text) for text in [prefix, *relevant])
    return simplified, dolby_vision


def split_show_path(folder):
    """Return the series root and optional single-season hint for a TV destination."""
    match = re.fullmatch(r"(.*?/TV/[^/]+)(?:/Season (\d{2}))?", folder)
    if not match:
        raise ValueError("请选择 TV 下的剧集目录")
    return match[1], int(match[2]) if match[2] else None


def canonical_destination(folder, paths=(), resolve=None, *, year=None, tmdb_id=None):
    show, hint = split_show_path(folder)
    info = parse_show_folder(posixpath.basename(show))
    title = info["title"]
    episodes = [episode_of(posixpath.basename(path), 0) for path in paths]
    seasons = {ep[0] for ep in episodes if ep and ep[0]}
    season = next(iter(seasons)) if len(seasons) == 1 else None
    identity = resolve(title, info["year"], season, tmdb_id=tmdb_id or info["tmdb_id"]) if resolve else None
    first_year = info["year"]
    if identity:
        title, first_year = identity.title, identity.first_year
        if first_year != info["year"]:
            hint = None  # A previous task may have misclassified an attached earlier season.
    root = posixpath.dirname(posixpath.dirname(show)) or "/"
    show = Store.media_folder(root, title, year or first_year, route=MediaRoute("TV"))
    if not seasons or seasons == {hint}:
        return show, hint
    tagged = all(ep and ep[0] for ep in episodes)
    return show, season if tagged else None


def _episode(path, default_season, source):
    parent, name = posixpath.split(path)
    if re.search(r"(?i)EP?\d+(?:[ ._-]*EP?\d+|[-~]\d{1,3}\b)", name):
        raise ValueError("无法确定合并文件的季集号，请核对源文件")
    # Only use folders inside this share. The previous library path may itself be wrong.
    relative = posixpath.relpath(parent, source) if source else parent
    for part in [name, *reversed(relative.split("/"))]:
        seasons = extract_seasons(part)
        if len(seasons) > 1 or has_attached_seasons(part):
            default_season = None
            break
        if seasons:
            default_season = next(iter(seasons))
            break
    ep = episode_of(name, default_season or 0)
    if not ep and default_season:
        number = re.match(r"^0*(\d{1,3})(?=[ ._\-]|$)", posixpath.splitext(name)[0])
        if number:
            ep = (default_season, int(number[1]))
    if not ep or not all(ep):
        raise ValueError("无法确定季集号，请核对源文件")
    return ep


def select_share_episodes(files, destination, *, release_label=""):
    """Select one eligible video per episode and return the files to restore and verify."""
    show, hint = canonical_destination(destination)
    info = parse_show_folder(posixpath.basename(show))
    videos = defaultdict(list)
    subtitles = defaultdict(list)
    named_seasons = extract_seasons(" ".join(files))
    release_label = unicodedata.normalize("NFKC", release_label or "")
    if hint is None and len(named_seasons) <= 1:
        hint = next(iter(named_seasons), 1)
    for path, (fid, size) in files.items():
        label = unicodedata.normalize("NFKC", path)
        parent, name = posixpath.split(label)
        stem, ext = posixpath.splitext(name)
        ext = ext.lower()
        if _EXTRA.search(label):
            continue
        default = hint
        if any(
            parse_show_folder(part)["year"] == info["year"] and part.startswith(info["title"] + " ")
            for part in parent.split("/")
            if info["year"]
        ):
            default = 1
        if ext in SUBTITLE_EXTS:
            foreign_only = _OTHER_SUB_EXTENSION.search(stem) and not _SIMPLIFIED.search(stem)
            if not _subtitle_language(label) or foreign_only:
                continue
            # Subtitle subdirectories belong to the video directory above them.
            parts = parent.split("/")
            while parts and (_SUB_DIR.search(parts[-1]) or _SIMPLIFIED.fullmatch(parts[-1])):
                parts.pop()
            subtitles[_episode(path, default, "/")].append(
                _ShareFile(path, "/".join(parts), stem.casefold(), fid, size)
            )
        elif ext in MEDIA_EXTS:
            episode = _episode(path, default, "/")
            variants = videos[episode]
            resolution = next(
                (
                    value
                    for part in [name, *reversed(parent.split("/"))]
                    if (value := _extract_resolution({"name": part}))
                ),
                0,
            )
            simplified = _subtitle_language(label)
            release_simplified, release_dv = _release_evidence(
                release_label, resolution, episode[0], embedded=bool(_EMBEDDED.search(label)),
            )
            variants.append(
                _VideoVersion(
                    _ShareFile(path, parent, stem.casefold(), fid, size),
                    resolution,
                    release_simplified if simplified is None else simplified,
                    release_dv or is_dolby_vision(label),
                )
            )
    if not videos:
        raise ValueError("分享中未找到可识别的剧集视频")
    selected = []
    for (season, episode), variants in sorted(videos.items()):
        eligible = []
        for version in variants:
            video = version.file
            if version.dolby_vision:
                continue
            unique_in_dir = sum(v.file.parent == video.parent for v in variants) == 1
            unique_stem = sum(v.file.stem == video.stem for v in variants) == 1
            matching = []
            for sub in subtitles[season, episode]:
                # Exact release stem wins. Episode-only matches require a single video in that directory.
                same_name = sub.stem == video.stem or sub.stem.startswith(video.stem + ".")
                same_dir = sub.parent == video.parent
                shared_sub_dir = video.parent.startswith(sub.parent.rstrip("/") + "/")
                if (same_name and (same_dir or (unique_stem and shared_sub_dir))) or (
                    same_dir and unique_in_dir
                ):
                    matching.append(sub)
            if version.simplified or matching:
                eligible.append((version, matching))
        if not eligible:
            raise ValueError(f"S{season:02d}E{episode:02d} 缺少带简体中文字幕的非杜比视界版本")
        version, matching = max(
            eligible, key=lambda pair: (pair[0].resolution, pair[0].file.size, pair[0].file.path)
        )
        video = version.file
        folder = f"{show}/Season {season:02d}"
        name = normalized_episode_name(
            posixpath.basename(video.path), season, episode, resolution=version.resolution
        )
        selected.append((video.path, video.fid, video.size, f"{folder}/{name}"))
        used_extensions = set()
        for sub in sorted(matching):
            ext = posixpath.splitext(sub.path)[1].lower()
            if ext not in used_extensions:
                used_extensions.add(ext)
                selected.append(
                    (sub.path, sub.fid, sub.size, f"{folder}/{posixpath.splitext(name)[0]}.chs{ext}")
                )

    names = [posixpath.basename(path).casefold() for path, _, _, _ in selected]
    split_stage = len(set(names)) != len(names)
    plan = {}
    groups = defaultdict(list)
    occupied = set()
    for path, fid, size, target in selected:
        folder = posixpath.basename(posixpath.dirname(target)) if split_stage else ""
        staging_path = posixpath.join(folder, posixpath.basename(path))
        if staging_path.casefold() in occupied:
            raise ValueError("同一季选中的文件含重名，无法安全转存")
        occupied.add(staging_path.casefold())
        groups[folder].append(fid)
        plan[staging_path] = {"size": size, "target": target}
    return groups, plan


def plan_series(paths, show, default_season=None, *, source=None):
    """An explicit episode tag wins over any outer folder or release label."""
    targets = set()
    mapping = {}
    videos = defaultdict(list)
    # Resolve videos first so a subtitle without quality tags inherits the video stem.
    for path in sorted(paths, key=lambda p: posixpath.splitext(p)[1].lower() in SUBTITLE_EXTS):
        name = posixpath.basename(path)
        season, episode = _episode(path, default_season, source)
        canonical = normalized_episode_name(name, season, episode)
        stem, ext = posixpath.splitext(canonical)
        matches = videos[season, episode]
        if ext in MEDIA_EXTS:
            matches.append(stem)
        else:
            suffix = subtitle_suffix(name)
            if len(matches) == 1:
                canonical = matches[0] + suffix
            elif canonical.removesuffix(suffix) not in matches:
                raise ValueError("字幕未能唯一匹配视频，请核对源文件")
        target = posixpath.join(show, f"Season {season:02d}", canonical)
        if target.casefold() in targets:
            raise ValueError("目标文件名冲突，已停止整理")
        targets.add(target.casefold())
        mapping[path] = target
    return mapping


def _collect(drive, folder):
    pending = [(drive._resolve_id(folder, create=False), folder, 0)]
    files = {}
    visited = set()
    while pending:
        parent, path, depth = pending.pop()
        if depth > 5 or len(visited) >= 200 or parent in visited:
            raise ValueError("目录层级异常，无法完整核验")
        visited.add(parent)
        for entry in drive._list_by_parent(parent):
            name = entry.get("fileName") or ""
            fid = str(entry.get("fileId") or "")
            if not fid or not name or "/" in name or name in (".", ".."):
                raise ValueError("光鸭目录条目信息不完整")
            current = posixpath.join(path, name)
            if drive._is_dir(entry):
                pending.append((fid, current, depth + 1))
            elif posixpath.splitext(name)[1].lower() in MEDIA_EXTS | SUBTITLE_EXTS:
                size = int(entry.get("fileSize") or 0)
                if current in files or size <= 0:
                    raise ValueError("源目录中存在重名或空文件")
                files[current] = (fid, size)
    if not any(posixpath.splitext(p)[1].lower() in MEDIA_EXTS for p in files):
        raise ValueError("未找到视频文件")
    return files


def organize_series(drive, source, destination, *, apply=False, expected_paths=None, selection=None):
    """Limit edits to the incoming files. Existing destination files are never overwritten."""
    show, hint = canonical_destination(destination)
    files = _collect(drive, source)
    if expected_paths is not None and set(files) != set(expected_paths):
        raise ValueError("源文件与已完成任务记录不一致，已停止整理")
    if selection:
        mapping = {}
        for path, (_, size) in files.items():
            relative = posixpath.relpath(path, source)
            entry = selection.get(relative) or selection.get(posixpath.basename(path))
            if not entry or entry["size"] != size or not entry["target"].startswith(show + "/"):
                raise ValueError("光鸭转存结果与选定的剧集文件不一致")
            mapping[path] = entry["target"]
        if len(set(mapping.values())) != len(mapping) or len(mapping) != len(selection):
            raise ValueError("光鸭转存结果与选定的剧集数量不一致")
    else:
        mapping = plan_series(files, show, hint, source=source)
    grouped = defaultdict(list)
    occupied = {p.casefold() for p in files}
    for old, new in mapping.items():
        interim = posixpath.join(posixpath.dirname(old), posixpath.basename(new))
        if old != interim and interim.casefold() in occupied:
            raise ValueError("源目录中存在同名文件，已停止整理")
        grouped[posixpath.dirname(new)].append((old, new))
    # Check every target before the first write, including the names used during moves.
    for folder, pairs in grouped.items():
        try:
            parent_id = drive._resolve_id(folder, create=False)
        except ValueError as exc:
            if str(exc).startswith("光鸭云盘中找不到目录"):
                continue
            raise
        existing = {e["fileName"].casefold(): str(e["fileId"]) for e in drive._list_by_parent(parent_id)}
        for old, new in pairs:
            existing_id = existing.get(posixpath.basename(new).casefold())
            if existing_id and existing_id != files[old][0]:
                raise ValueError("目标目录已有同名文件，已停止整理")
    if not apply:
        return mapping
    for folder, pairs in grouped.items():
        transfer_checkpoint()
        parent_id = drive.prepare(folder)
        to_move = []
        for old, new in pairs:
            fid = files[old][0]
            if posixpath.basename(old) != posixpath.basename(new):
                drive.rename_file(fid, posixpath.basename(new))
            if posixpath.dirname(old) != folder:
                to_move.append(fid)
        if to_move:
            drive.move_files(to_move, parent_id)
        actual = {
            str(e["fileId"]): (e["fileName"], int(e.get("fileSize") or 0))
            for e in drive._list_by_parent(parent_id)
        }
        for old, new in pairs:
            fid, size = files[old]
            if actual.get(fid) != (posixpath.basename(new), size):
                raise ValueError("目标目录核验未通过，请核对网盘文件")
    return mapping


def organize_completed(store, title, *, apply=False):
    """Only operate on an exact, unique completed task with an unchanged file list."""
    from .guangya import GuangyaDirect

    tasks = [t for t in store.tasks() if t["title"] == title and t["status"] == "completed"]
    if len(tasks) != 1:
        raise ValueError("请指定唯一的已完成剧集任务片名")
    task = tasks[0]
    connection = store.connection(task["downloader_id"], private=True)
    if not connection or not connection["enabled"] or connection["kind"] != "guangya":
        raise ValueError("原光鸭连接不可用")
    source = task["folder"]
    show, _ = split_show_path(source)
    root = normalize_cloud_path(connection["config"].get("root", "/Mediary Scout")).rstrip("/")
    if root == "/Cue影音":
        root = "/Mediary Scout"
    if posixpath.dirname(show) != root + "/TV" or posixpath.normpath(source) != source:
        raise ValueError("目录不在已配置的剧集库内")
    from functools import partial

    from .tmdb import resolve_series

    show, hint = canonical_destination(source, task["files"], partial(resolve_series, store))
    destination = f"{show}/Season {hint:02d}" if hint else show
    drive = GuangyaDirect(
        connection["config"],
        on_config_update=lambda changes: store.update_connection_config(connection["id"], changes),
    )
    try:
        mapping = organize_series(drive, source, destination, apply=apply, expected_paths=task["files"])
        if apply:
            parents = {posixpath.dirname(p) for p in mapping.values()}
            folder = next(iter(parents)) if len(parents) == 1 else show
            store.update_task(
                task["id"],
                folder=folder,
                files=list(mapping.values()),
                message="分季整理完成，文件名和目录已验证",
            )
        return mapping
    finally:
        drive.close()
