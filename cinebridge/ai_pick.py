"""Optional AI candidate selection (borrowed idea: Mediary Scout agent).

When configured with an OpenAI-compatible endpoint, automatic ingest
paths (Douban waiting / patrol) ask the model to pick among the
house-rule-compliant candidates. Any failure falls back to the
rule-based choice; the model can only pick from the given list or
decline, never invent a source.
"""

from __future__ import annotations

import json
import re

import httpx

_SYSTEM = (
    "你是媒体库选源助手。从候选资源里选最适合入库的一个，或拒绝全部。"
    "硬规则：必须有中文字幕；不要杜比视界(Dolby Vision/DoVi/DV)；"
    "画质优先 4K HDR 10bit > 4K HDR > 4K > 1080p；"
    "标题与目标作品明显不符、短剧合集、更新目录、广告合集一律拒绝；"
    "补缺集时优先能覆盖缺失集数的整季/合集。"
    '只输出 JSON：{"index": 候选编号或 null, "reason": "一句话理由"}'
)


def ai_pick(base_url: str, api_key: str, model: str, context: str, candidates: list):
    """Return the chosen candidate dict or None (decline/failure)."""
    if not (base_url and model and candidates):
        return None
    lines = []
    for i, c in enumerate(candidates[:30]):
        lines.append(
            f"{i}. [{c.get('format') or 'magnet'}"
            f"{'/' + c['share_brand'] if c.get('share_brand') else ''}] "
            f"{c.get('name') or c.get('title') or ''}"
        )
    try:
        r = httpx.post(
            base_url.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": _SYSTEM},
                    {"role": "user", "content": context + "\n候选：\n" + "\n".join(lines)},
                ],
                "temperature": 0,
            },
            timeout=60.0,
            trust_env=False,
        )
        r.raise_for_status()
        text = r.json()["choices"][0]["message"]["content"]
        m = re.search(r"\{.*\}", text, re.S)
        verdict = json.loads(m.group(0)) if m else {}
        idx = verdict.get("index")
        if isinstance(idx, int) and 0 <= idx < min(len(candidates), 30):
            return candidates[idx]
    except Exception:
        return None
    return None
