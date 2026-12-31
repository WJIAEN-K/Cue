"""Read-only verification of the actual files under a completed Cue task."""

import posixpath
from collections import defaultdict
from urllib.parse import urlencode

from .core import Store
from .guangya import MEDIA_EXTS, SUBTITLE_EXTS, normalized_episode_name, normalized_media_name
from .media import MediaRoute, extract_seasons
from .patrol import episode_of, parse_show_folder
from .series_layout import canonical_destination, plan_series


def _browse(request, task):
    """Never use the saved list as a substitute for an incomplete remote listing."""
    pending = [(task["folder"], 0)]
    visited = set()
    files = {}
    root = None
    while pending:
        folder, depth = pending.pop()
        if folder in visited or depth > 5 or len(visited) >= 200:
            raise ValueError("目录过深、过多或重复，无法完整核验")
        visited.add(folder)
        listing = request(
            "/library/browse?" + urlencode({"connection_id": task["downloader_id"], "path": folder})
        )
        root = listing["root"]
        for entry in listing["items"]:
            path = entry["path"]
            if posixpath.dirname(path) != folder or entry["name"] in (".", ".."):
                raise ValueError("目录返回了异常路径，核验已停止")
            if entry["is_dir"]:
                pending.append((path, depth + 1))
            elif posixpath.splitext(path)[1].lower() in MEDIA_EXTS | SUBTITLE_EXTS:
                files[path] = entry["size"]
    return root, files


def audit_library(
    request, title, *, category=None, year=None, tmdb_id=None, season=None, episodes=None, resolve=None
):
    if episodes is not None and (not 1 <= episodes <= 9999 or season is None):
        raise ValueError("检查集数时请指定 --season 和 1 到 9999 之间的 --episodes")
    if season is not None and (season < 1 or category == "Movies"):
        raise ValueError("请为剧集指定正整数季号")
    tasks = []
    for task in request("/library"):
        folder = task["folder"]
        if "/TV/" in folder:
            parts = folder.rsplit("/TV/", 1)[1].split("/")
            info = parse_show_folder(parts[0])
            if title not in (task["title"], info["title"]):
                continue
            present_seasons = {
                ep[0] for path in task["files"] if (ep := episode_of(posixpath.basename(path), 0)) and ep[0]
            }
            if (
                season
                and len(parts) > 1
                and season not in present_seasons
                and extract_seasons(parts[1]) - {season}
            ):
                continue
        elif task["title"] != title:
            continue
        tasks.append(task)
    if not tasks:
        raise ValueError("找不到该片名的已完成任务")
    if len({(t["downloader_id"], t["folder"]) for t in tasks}) > 1:
        raise ValueError("该片名对应多个已完成目录，请用 --season 指定季号")
    task = tasks[0]
    root, files = _browse(request, task)
    folder = task["folder"]
    parts = folder.removeprefix(root.rstrip("/") + "/").split("/")
    metadata = parse_show_folder(parts[1]) if len(parts) > 1 else {}
    planned = {}
    plan_error = None
    if parts[0] == "TV" and category in (None, "TV"):
        tv_show, hint = canonical_destination(folder, files, resolve, year=year, tmdb_id=tmdb_id)
        canonical = parse_show_folder(posixpath.basename(tv_show))
        title, year = canonical["title"], canonical["year"]
        if season and len(parts) == 2 and any(p.startswith(f"{folder}/Season {season:02d}/") for p in files):
            prefix = f"{folder}/Season {season:02d}/"
            files = {path: size for path, size in files.items() if path.startswith(prefix)}
            task = dict(task, files=[p for p in task["files"] if isinstance(p, str) and p.startswith(prefix)])
        try:
            planned = plan_series(files, tv_show, hint, source=folder)
        except ValueError as exc:
            # Still report individual discrepancies when a whole folder cannot be planned.
            plan_error = str(exc)
    year = year or metadata.get("year")
    tmdb_id = tmdb_id or metadata.get("tmdb_id")
    has_episodes = any(episode_of(posixpath.basename(p)) for p in files)
    if not category:
        category = parts[0] if parts[0] in ("TV", "Anime") else "Movies"
        if category == "Movies" and (season or has_episodes):
            category = "TV"
    issues = []
    counts = defaultdict(set)
    targets = defaultdict(list)
    videos = names_ok = folders_ok = 0
    for path, size in sorted(files.items()):
        parent, name = posixpath.split(path)
        video = posixpath.splitext(name)[1].lower() in MEDIA_EXTS
        videos += int(video)
        hints = extract_seasons(parent.removeprefix(root))
        hint = next(iter(hints)) if len(hints) == 1 else season or 1
        ep = episode_of(posixpath.basename(planned.get(path, name)), hint)
        problems = []
        if size <= 0:
            problems.append("空文件")
        if ep and video and size > 0:
            counts[ep[0]].add(ep[1])
        if season and ep and season != ep[0]:
            problems.append("季号")
        if (category == "TV" or season) and not ep:
            problems.append("无法识别集号")
        if category == "Movies" and ep:
            problems.append("电影含季集标记")
        number = (season or (ep[0] if ep else None)) if category != "Movies" else None
        expected_folder = Store.media_folder(
            root, title, year, tmdb_id=tmdb_id, route=MediaRoute(category, number)
        )
        if path in planned:
            expected_folder = posixpath.dirname(planned[path])
        if parent != expected_folder:
            problems.append("目录层级")
        else:
            folders_ok += 1
        if path in planned:
            expected_name = posixpath.basename(planned[path])
        elif ep and category != "Movies":
            expected_name = normalized_episode_name(name, *ep)
        else:
            expected_name = normalized_media_name(title, year, name)
        if name != expected_name:
            problems.append("文件名")
        ambiguous = any(p in problems for p in ("无法识别集号", "电影含季集标记", "季号"))
        names_ok += int(name == expected_name and not ambiguous)
        expected = None if ambiguous else posixpath.join(expected_folder, expected_name)
        row = {"path": path, "expected": expected, "problems": problems}
        if expected:
            targets[expected.casefold()].append(row)
        if problems:
            issues.append(row)
    collisions = 0
    for group in targets.values():
        if len(group) > 1:
            collisions += 1
            for row in group:
                if not row["problems"]:
                    issues.append(row)
                row["problems"].append("目标路径冲突")
    missing = sorted(set(range(1, episodes + 1)) - counts[season]) if episodes else None
    unexpected = sorted(n for n in counts[season] if not 1 <= n <= episodes) if episodes else None
    recorded = {p for p in task["files"] if isinstance(p, str)}
    return {
        "ok": bool(videos and not issues and not missing and not unexpected and not plan_error),
        "plan_error": plan_error,
        "folder": folder,
        "videos": videos,
        "subtitles": len(files) - videos,
        "names_ok": names_ok,
        "folders_ok": folders_ok,
        "episode_counts": {f"S{s:02d}": len(eps) for s, eps in sorted(counts.items())},
        "missing": missing,
        "unexpected": unexpected,
        "collisions": collisions,
        "recorded_only": len(recorded - files.keys()),
        "remote_only": len(files.keys() - recorded),
        "issues": issues,
    }


def format_audit(report):
    total = report["videos"] + report["subtitles"]
    lines = [
        report["folder"],
        f"视频 {report['videos']} 个，字幕 {report['subtitles']} 个，命名合规 {report['names_ok']}/{total}，层级合规 {report['folders_ok']}/{total}",
    ]
    if report["plan_error"]:
        lines.append(report["plan_error"])
    if not report["videos"]:
        lines.append("未找到视频，无法通过核验")
    for key, count in report["episode_counts"].items():
        lines.append(f"{key} 共 {count} 集（多版本只计一次）")
    if report["missing"] is not None:
        lines.append("缺集 " + (", ".join(map(str, report["missing"])) or "无"))
    if report["unexpected"]:
        lines.append("超出预期的集号 " + ", ".join(map(str, report["unexpected"])))
    if report["collisions"]:
        lines.append(f"有 {report['collisions']} 处目标路径冲突，请核实后再整理")
    if report["recorded_only"] or report["remote_only"]:
        lines.append(
            f"仅历史记录中有 {report['recorded_only']} 条路径，仅网盘中有 {report['remote_only']} 条路径"
        )
    for issue in report["issues"][:3]:
        lines.append(f"[{'、'.join(issue['problems'])}] {issue['path']}")
        if issue["expected"]:
            lines.append(f"  建议路径 {issue['expected']}")
    if len(report["issues"]) > 3:
        lines.append("使用 --json 查看所有差异")
    return "\n".join(lines)
