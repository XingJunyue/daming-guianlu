#!/usr/bin/env python3
"""Zero-dependency incremental ledger sync & parity validator for daming-guianlu.

Usage:
    python3 scripts/ledger_sync.py validate [--repo-root PATH] [--allow-pending] [--json]
    python3 scripts/ledger_sync.py sync [--repo-root PATH] [--dry-run]
    python3 scripts/ledger_sync.py render [--repo-root PATH] [--dry-run]
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REQUIRED_TOP_LEVEL_KEYS = (
    "book_title",
    "characters",
    "context",
    "foreshadow",
    "imported_through_chapter",
    "last_committed_chapter",
    "schema_version",
    "state_revision",
    "timeline",
    "wordcount_records",
)

EXPECTED_SCHEMA_VERSION = 4
HANDOVER_TABLE_HEADING = "## 二、逐章演进与信息差明细表"

PROSE_RE = re.compile(r"^第(\d+)章_(.+)\.md$")
LOG_RE = re.compile(r"^第(\d+)章\.md$")
DELTA_RE = re.compile(r"^第(\d+)章\.json$")
HANDOVER_ROW_RE = re.compile(r"^\|\s*第(\d+)章\s*\|")
EVENT_ID_RE = re.compile(r"^E(\d{3,})$")
FORESHADOW_ID_RE = re.compile(r"^F(\d{3,})$")


def natural_id_key(item_id: str) -> Tuple[str, int, str]:
    m = re.match(r"^([A-Za-z]+)(\d+)$", item_id)
    if m:
        return (m.group(1), int(m.group(2)), item_id)
    return (item_id, 0, item_id)


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def compute_prose_metrics(prose_path: Path) -> Tuple[int, str]:
    raw = prose_path.read_text(encoding="utf-8")
    body_sha256 = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    body = re.sub(r"^#[^\n]*\n+", "", raw).strip()
    visible_chars = len(re.sub(r"\s+", "", body))
    return visible_chars, body_sha256


def discover_prose_files(repo_root: Path) -> Tuple[Dict[int, Path], List[str]]:
    prose_dir = repo_root / "正文"
    chapters: Dict[int, Path] = {}
    errors: List[str] = []
    if not prose_dir.is_dir():
        return chapters, [f"Missing prose directory: {prose_dir}"]
    for p in sorted(prose_dir.iterdir()):
        if not p.is_file() or p.suffix != ".md":
            continue
        m = PROSE_RE.match(p.name)
        if not m:
            continue
        ch = int(m.group(1))
        if ch in chapters:
            errors.append(
                f"Duplicate prose file for chapter {ch}: {chapters[ch].name} and {p.name}"
            )
        else:
            chapters[ch] = p
    return chapters, errors


def discover_chapter_logs(repo_root: Path) -> Tuple[Dict[int, Path], List[str]]:
    logs_dir = repo_root / "追踪" / "逐章记录"
    logs: Dict[int, Path] = {}
    errors: List[str] = []
    if not logs_dir.is_dir():
        return logs, [f"Missing chapter logs directory: {logs_dir}"]
    for p in sorted(logs_dir.iterdir()):
        if not p.is_file() or p.suffix != ".md":
            continue
        m = LOG_RE.match(p.name)
        if not m:
            continue
        ch = int(m.group(1))
        if ch in logs:
            errors.append(
                f"Duplicate chapter log for chapter {ch}: {logs[ch].name} and {p.name}"
            )
        else:
            logs[ch] = p
    return logs, errors


def discover_pending_deltas(repo_root: Path) -> Tuple[List[Tuple[int, Path]], List[str]]:
    pending_dir = repo_root / ".story" / "pending"
    deltas: List[Tuple[int, Path]] = []
    errors: List[str] = []
    if not pending_dir.is_dir():
        return deltas, errors
    seen: Dict[int, Path] = {}
    for p in sorted(pending_dir.iterdir()):
        if not p.is_file() or p.suffix != ".json":
            continue
        m = DELTA_RE.match(p.name)
        if not m:
            errors.append(
                f"Invalid pending delta filename (expected 第NNN章.json): {p.name}"
            )
            continue
        ch = int(m.group(1))
        if ch in seen:
            errors.append(
                f"Duplicate pending delta for chapter {ch}: {seen[ch].name} and {p.name}"
            )
        else:
            seen[ch] = p
            deltas.append((ch, p))
    deltas.sort(key=lambda item: item[0])
    return deltas, errors


def sanitize_cell(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("|", "｜")).strip()


def render_context_md(state: Dict[str, Any]) -> str:
    ctx = state["context"]
    pos = ctx["position"]
    rev = state["state_revision"]
    last_ch = state["last_committed_chapter"]
    lines: List[str] = [
        f"# 写作连续性上下文 — {state['book_title']}",
        "",
        f"> 状态修订：{rev}。截至当前章的续写状态卡，只放下一章真正需要的连续性状态。",
        "",
        "## 当前位置",
        f"- 当前章：第{last_ch}章",
        f"- 卷：{pos['volume']}（始于第{pos['volume_start_chapter']}章）",
        f"- 故事时间：{pos['story_time']}",
        f"- 场景：{pos['scene']}",
        "",
        "## 长期约束",
    ]
    for item in ctx.get("long_term_constraints") or ["无"]:
        lines.append(f"- {item}")

    lines.extend(["", "## 核心角色状态"])
    active_names = ctx.get("active_character_names") or []
    chars = state.get("characters") or {}
    if not active_names:
        lines.append("- 无")
    else:
        for name in active_names:
            c = chars.get(name)
            if not c:
                continue
            lines.append(
                f"- {name}｜{c['identity']}｜{c['state']}｜目标：{c['goal']}"
            )

    lines.extend(["", "## 活跃伏笔"])
    active_fs = [
        f
        for _, f in sorted(
            state.get("foreshadow", {}).items(), key=lambda kv: natural_id_key(kv[0])
        )
        if f.get("status") == "已埋"
    ]
    if not active_fs:
        lines.append("- 无")
    else:
        for f in active_fs:
            planned = (
                f"第{f['planned_resolution_chapter']}章"
                if f.get("planned_resolution_chapter") is not None
                else "-"
            )
            lines.append(
                f"- {f['id']}｜{f['summary']}｜埋第{f['planted_chapter']}章｜{planned}｜{f['importance']}"
            )

    lines.extend(["", "## 近三章速记"])
    recent = ctx.get("recent_chapters") or []
    if not recent:
        lines.append("- 无")
    else:
        for r in recent[-3:]:
            lines.append(f"- 第{r['chapter']}章｜{r['summary']}")

    lines.extend(["", "## 下一章承诺"])
    for item in ctx.get("next_chapter_commitments") or ["无"]:
        lines.append(f"- {item}")

    lines.extend(["", "## 连贯性风险"])
    for item in ctx.get("continuity_risks") or ["无"]:
        lines.append(f"- {item}")

    lines.append("")
    return "\n".join(lines)


def render_foreshadow_md(state: Dict[str, Any]) -> str:
    rev = state["state_revision"]
    lines: List[str] = [
        "# 伏笔当前状态",
        "",
        f"> 状态修订：{rev}。每个 ID 只保留一行当前状态；历史变化见 `逐章记录/`。",
        "",
        "| ID | 内容 | 埋设章 | 计划回收章 | 状态 | 重要度 | 最近变更章 |",
        "|---|---|---:|---:|---|---|---:|",
    ]
    for fid, f in sorted(
        state.get("foreshadow", {}).items(), key=lambda kv: natural_id_key(kv[0])
    ):
        planned = (
            f"第{f['planned_resolution_chapter']}章"
            if f.get("planned_resolution_chapter") is not None
            else "-"
        )
        lines.append(
            f"| {fid} | {sanitize_cell(f['summary'])} | 第{f['planted_chapter']}章 | "
            f"{planned} | {f['status']} | {f['importance']} | 第{f['updated_chapter']}章 |"
        )
    lines.append("")
    return "\n".join(lines)


def render_author_timeline_md(state: Dict[str, Any]) -> str:
    rev = state["state_revision"]
    lines: List[str] = [
        "# 作者真相时间线",
        "",
        f"> 状态修订：{rev}。客观事实与读者认知的权威对照；未来揭示计划仍留在大纲。",
        "",
        "| ID | 首次登记章 | 故事时间 | 客观事实 | 读者当前认知 | 揭示状态 | 实际揭示章 |",
        "|---|---:|---|---|---|---|---:|",
    ]
    for eid, ev in sorted(
        state.get("timeline", {}).items(), key=lambda kv: natural_id_key(kv[0])
    ):
        fact = sanitize_cell(ev["objective_fact"])
        chars = ev.get("characters") or []
        if chars:
            fact = f"{fact}（涉及：{'、'.join(chars)}）"
        reveal_ch = (
            f"第{ev['reveal_chapter']}章"
            if ev.get("reveal_chapter") is not None
            else "-"
        )
        lines.append(
            f"| {eid} | 第{ev['first_recorded_chapter']}章 | {sanitize_cell(ev['story_time'])} | "
            f"{fact} | {sanitize_cell(ev['reader_knowledge'])} | {ev['reveal_status']} | {reveal_ch} |"
        )
    lines.append("")
    return "\n".join(lines)


def render_reader_timeline_md(state: Dict[str, Any]) -> str:
    rev = state["state_revision"]
    lines: List[str] = [
        "# 读者已知时间线",
        "",
        f"> 状态修订：{rev}。只呈现读者截至当前章节已经知道或相信的内容，不泄露作者侧客观真相。",
        "",
        "| ID | 读者当前认知 | 认知截至章 |",
        "|---|---|---:|",
    ]
    for eid, ev in sorted(
        state.get("timeline", {}).items(), key=lambda kv: natural_id_key(kv[0])
    ):
        lines.append(
            f"| {eid} | {sanitize_cell(ev['reader_knowledge'])} | 第{ev['updated_chapter']}章 |"
        )
    lines.append("")
    return "\n".join(lines)


def render_character_md(state: Dict[str, Any], name: str) -> str:
    c = state["characters"][name]
    rev = state["state_revision"]
    last_ch = state["last_committed_chapter"]

    def _bullets(items: List[str]) -> List[str]:
        if not items:
            return ["- 无"]
        return [f"- {item}" for item in items]

    lines: List[str] = [
        f"# {name}｜当前状态",
        "",
        f"- 状态修订：{rev}",
        f"- 截至章节：第{last_ch}章",
        f"- 身份：{c['identity']}",
        f"- 位置：{c['location']}",
        f"- 当前目标：{c['goal']}",
        f"- 身心状态：{c['state']}",
        "",
        "## 能力与资源",
        *_bullets(c.get("abilities_resources") or []),
        "",
        "## 关键关系",
        *_bullets(c.get("relationships") or []),
        "",
        "## 已知信息",
        *_bullets(c.get("knowledge") or []),
        "",
        "## 未结事项",
        *_bullets(c.get("open_threads") or []),
        "",
    ]
    return "\n".join(lines)


def render_chapter_log_md(delta: Dict[str, Any]) -> str:
    ch = delta["chapter"]
    lines: List[str] = [
        f"# 第{ch:03d}章 · {delta['title']}",
        f"- 结果：{delta['summary']}",
        f"- 下一章承诺：{delta['next_chapter_commitment']}",
        "",
        "## 角色变化",
    ]
    char_updates = delta.get("character_updates") or {}
    if not char_updates:
        lines.append("- 无")
    else:
        for name, upd in char_updates.items():
            tier = upd.get("role_tier") or "核心"
            note = upd.get("change_note") or upd.get("state") or "状态更新"
            lines.append(f"- {name}｜{tier}｜{note}")

    lines.extend(["", "## 伏笔变化"])
    fs_updates = delta.get("foreshadow_updates") or []
    if not fs_updates:
        lines.append("- 无")
    else:
        for f in fs_updates:
            planned = (
                f"回收第{f['planned_resolution_chapter']}章"
                if f.get("planned_resolution_chapter") is not None
                else "待定"
            )
            lines.append(
                f"- {f['id']}｜{f['status']}｜{f['summary']}｜{planned}"
            )

    lines.extend(["", "## 时间与揭示"])
    t_events = delta.get("timeline_events") or []
    if not t_events:
        lines.append("- 无")
    else:
        for ev in t_events:
            rstatus = ev.get("reveal_status", "已揭示")
            lines.append(
                f"- {ev['id']}｜{ev['story_time']}｜事实：{ev['objective_fact']}｜"
                f"读者：{ev['reader_knowledge']}｜{rstatus}"
            )

    lines.extend(["", "## 连贯性约束"])
    c_logs = delta.get("continuity_constraints_log") or []
    if not c_logs:
        lines.append("- 无")
    else:
        for item in c_logs:
            lines.append(f"- {item}")

    retirements = list(delta.get("retirements_log") or [])
    for retired in delta.get("retired_characters") or []:
        entry = f"角色状态：{retired}"
        if entry not in retirements:
            retirements.append(entry)
    if retirements:
        lines.extend(["", "## 本章退役登记"])
        for item in retirements:
            lines.append(f"- {item}")

    lines.append("")
    return "\n".join(lines)


def update_handover_md(
    existing_text: str,
    delta: Dict[str, Any],
    state: Dict[str, Any],
) -> str:
    if HANDOVER_TABLE_HEADING not in existing_text:
        raise ValueError(
            f"写作交接.md missing required section heading: {HANDOVER_TABLE_HEADING}"
        )
    idx = existing_text.index(HANDOVER_TABLE_HEADING)
    header_part = existing_text[:idx]
    table_part = existing_text[idx:]

    ch = delta["chapter"]
    existing_rows = {
        int(m.group(1))
        for line in table_part.splitlines()
        for m in [HANDOVER_ROW_RE.match(line)]
        if m
    }
    if ch in existing_rows:
        raise ValueError(f"写作交接.md already contains row for chapter {ch}")

    # Update live snapshot bullets in header_part only; never touch table_part history.
    progress_note = delta.get("handover_progress_note")
    if progress_note:
        progress_val = f"第 {ch} 章《{delta['title']}》已定稿（{progress_note}）"
    else:
        progress_val = (
            f"第 {ch} 章《{delta['title']}》已复核定稿（双账本已同步至第 {ch} 章）"
        )
    header_part = re.sub(
        r"^(- \*\*当前进度\*\*：).*$",
        rf"\g<1>{progress_val}",
        header_part,
        count=1,
        flags=re.MULTILINE,
    )
    header_part = re.sub(
        r"^(- \*\*精确时间点\*\*：).*$",
        rf"\g<1>{delta['story_time']}",
        header_part,
        count=1,
        flags=re.MULTILINE,
    )
    header_part = re.sub(
        r"^(- \*\*主角所在地\*\*：).*$",
        rf"\g<1>{delta['scene']}",
        header_part,
        count=1,
        flags=re.MULTILINE,
    )
    header_part = re.sub(
        r"^(- \*\*下一章待接续钩子\*\*：).*$",
        rf"\g<1>{delta['next_chapter_commitment']}",
        header_part,
        count=1,
        flags=re.MULTILINE,
    )

    hr = delta["handover_row"]
    new_row = (
        f"| 第{ch:02d}章 | {sanitize_cell(hr['facts'])} | "
        f"{sanitize_cell(hr['knowledge_boundary'])} | "
        f"{sanitize_cell(hr['foreshadow_hooks'])} |"
    )
    table_clean = table_part.rstrip("\r\n")
    return f"{header_part}{table_clean}\n{new_row}\n"


def validate_delta_object(
    delta: Any, expected_chapter: Optional[int] = None, source_name: str = ""
) -> List[str]:
    errors: List[str] = []
    prefix = f"{source_name}: " if source_name else ""
    if not isinstance(delta, dict):
        return [f"{prefix}Delta root must be a JSON object"]

    allowed_keys = {
        "delta_version",
        "chapter",
        "title",
        "volume",
        "volume_start_chapter",
        "story_time",
        "scene",
        "summary",
        "next_chapter_commitment",
        "wordcount_target",
        "handover_row",
        "character_updates",
        "retired_characters",
        "timeline_events",
        "foreshadow_updates",
        "continuity_risks",
        "continuity_constraints_log",
        "retirements_log",
        "handover_progress_note",
    }
    unknown = set(delta.keys()) - allowed_keys
    if unknown:
        errors.append(f"{prefix}Unknown top-level keys: {sorted(unknown)}")

    required = (
        "delta_version",
        "chapter",
        "title",
        "story_time",
        "scene",
        "summary",
        "next_chapter_commitment",
        "handover_row",
    )
    for k in required:
        if k not in delta:
            errors.append(f"{prefix}Missing required key '{k}'")

    if delta.get("delta_version") != 1:
        errors.append(f"{prefix}delta_version must be 1")

    ch = delta.get("chapter")
    if not isinstance(ch, int) or isinstance(ch, bool) or ch < 1:
        errors.append(f"{prefix}chapter must be a positive integer")
    elif expected_chapter is not None and ch != expected_chapter:
        errors.append(
            f"{prefix}chapter ({ch}) does not match filename chapter ({expected_chapter})"
        )

    for str_key in ("title", "story_time", "scene", "summary", "next_chapter_commitment"):
        val = delta.get(str_key)
        if val is not None and (not isinstance(val, str) or not val.strip()):
            errors.append(f"{prefix}'{str_key}' must be a non-empty string")

    hr = delta.get("handover_row")
    if hr is not None:
        if not isinstance(hr, dict):
            errors.append(f"{prefix}handover_row must be an object")
        else:
            for hk in ("facts", "knowledge_boundary", "foreshadow_hooks"):
                hv = hr.get(hk)
                if not isinstance(hv, str) or not hv.strip():
                    errors.append(
                        f"{prefix}handover_row.{hk} must be a non-empty string"
                    )
            extra_hk = set(hr.keys()) - {"facts", "knowledge_boundary", "foreshadow_hooks"}
            if extra_hk:
                errors.append(f"{prefix}Unknown handover_row keys: {sorted(extra_hk)}")

    if "character_updates" in delta:
        cu = delta["character_updates"]
        if not isinstance(cu, dict):
            errors.append(f"{prefix}character_updates must be an object")
        else:
            allowed_ck = {
                "role_tier",
                "change_note",
                "identity",
                "location",
                "state",
                "goal",
                "abilities_resources",
                "relationships",
                "knowledge",
                "open_threads",
            }
            for cname, cobj in cu.items():
                if not isinstance(cobj, dict):
                    errors.append(f"{prefix}character_updates[{cname}] must be an object")
                    continue
                extra_ck = set(cobj.keys()) - allowed_ck
                if extra_ck:
                    errors.append(
                        f"{prefix}character_updates[{cname}] unknown keys: {sorted(extra_ck)}"
                    )
                for list_k in ("abilities_resources", "relationships", "knowledge", "open_threads"):
                    if list_k in cobj and (
                        not isinstance(cobj[list_k], list)
                        or not all(isinstance(x, str) for x in cobj[list_k])
                    ):
                        errors.append(
                            f"{prefix}character_updates[{cname}].{list_k} must be a list of strings"
                        )

    if "timeline_events" in delta:
        tevents = delta["timeline_events"]
        if not isinstance(tevents, list):
            errors.append(f"{prefix}timeline_events must be a list")
        else:
            for idx, ev in enumerate(tevents):
                if not isinstance(ev, dict):
                    errors.append(f"{prefix}timeline_events[{idx}] must be an object")
                    continue
                eid = ev.get("id")
                if not isinstance(eid, str) or not EVENT_ID_RE.match(eid):
                    errors.append(
                        f"{prefix}timeline_events[{idx}].id must match ^E\\d{{3,}}$"
                    )
                for req_ek in ("story_time", "objective_fact", "reader_knowledge"):
                    if not isinstance(ev.get(req_ek), str) or not ev[req_ek].strip():
                        errors.append(
                            f"{prefix}timeline_events[{idx}].{req_ek} must be a non-empty string"
                        )
                if "reveal_status" in ev and ev["reveal_status"] not in ("已揭示", "未揭示"):
                    errors.append(
                        f"{prefix}timeline_events[{idx}].reveal_status invalid"
                    )

    if "foreshadow_updates" in delta:
        fupdates = delta["foreshadow_updates"]
        if not isinstance(fupdates, list):
            errors.append(f"{prefix}foreshadow_updates must be a list")
        else:
            for idx, fu in enumerate(fupdates):
                if not isinstance(fu, dict):
                    errors.append(f"{prefix}foreshadow_updates[{idx}] must be an object")
                    continue
                fid = fu.get("id")
                if not isinstance(fid, str) or not FORESHADOW_ID_RE.match(fid):
                    errors.append(
                        f"{prefix}foreshadow_updates[{idx}].id must match ^F\\d{{3,}}$"
                    )
                if fu.get("status") not in ("已埋", "已回收", "已废弃"):
                    errors.append(f"{prefix}foreshadow_updates[{idx}].status invalid")
                if not isinstance(fu.get("summary"), str) or not fu["summary"].strip():
                    errors.append(
                        f"{prefix}foreshadow_updates[{idx}].summary must be a non-empty string"
                    )

    return errors


def apply_delta_to_state(
    state: Dict[str, Any],
    delta: Dict[str, Any],
    prose_path: Path,
) -> Dict[str, Any]:
    new_state = copy.deepcopy(state)
    ch = delta["chapter"]
    expected_next = new_state["last_committed_chapter"] + 1
    if ch != expected_next:
        raise ValueError(
            f"Delta chapter {ch} is not sequential (expected {expected_next})"
        )

    vis_chars, body_sha = compute_prose_metrics(prose_path)
    target = int(delta.get("wordcount_target") or 2200)
    new_state["wordcount_records"][str(ch)] = {
        "actual": vis_chars,
        "body_sha256": body_sha,
        "metric": "visible_chars_v1",
        "resolution": "within_user_band",
        "status": "internal_pass",
        "target": target,
    }

    new_state["last_committed_chapter"] = ch
    new_state["state_revision"] = int(new_state["state_revision"]) + 1

    # Context updates
    ctx = new_state["context"]
    pos = ctx["position"]
    if "volume" in delta:
        pos["volume"] = delta["volume"]
    if "volume_start_chapter" in delta:
        pos["volume_start_chapter"] = delta["volume_start_chapter"]
    pos["story_time"] = delta["story_time"]
    pos["scene"] = delta["scene"]

    recent = list(ctx.get("recent_chapters") or [])
    recent = [r for r in recent if r.get("chapter") != ch]
    recent.append({"chapter": ch, "summary": delta["summary"]})
    recent.sort(key=lambda r: r["chapter"])
    ctx["recent_chapters"] = recent[-3:]
    ctx["next_chapter_commitments"] = [delta["next_chapter_commitment"]]
    if "continuity_risks" in delta:
        ctx["continuity_risks"] = list(delta["continuity_risks"])

    # Character updates & retirements
    chars = new_state["characters"]
    active_names = list(ctx.get("active_character_names") or [])
    for cname, upd in (delta.get("character_updates") or {}).items():
        if cname in chars:
            rec = chars[cname]
        else:
            rec = {
                "abilities_resources": [],
                "goal": "",
                "identity": "",
                "knowledge": [],
                "location": "",
                "open_threads": [],
                "relationships": [],
                "state": "",
            }
            chars[cname] = rec
            if cname not in active_names:
                active_names.append(cname)
        prev_identity = rec.get("identity", "")
        for field in (
            "identity",
            "location",
            "state",
            "goal",
            "abilities_resources",
            "relationships",
            "knowledge",
            "open_threads",
        ):
            if field in upd:
                rec[field] = copy.deepcopy(upd[field])

        status_text = f"{upd.get('identity', '')} {upd.get('state', '')}"
        identity_changed = "identity" in upd and upd["identity"] != prev_identity
        major_transition = identity_changed or any(
            k in status_text for k in ("退场", "斩首", "伏法", "革职", "升任", "超擢", "擢升", "停职")
        )
        if major_transition and cname in chars:
            missing_deep = [
                f for f in ("abilities_resources", "open_threads") if f not in upd
            ]
            if missing_deep:
                print(
                    f"WARN: [stale-deep-fields] 第{ch}章更新了「{cname}」的身份/重大状态，"
                    f"但未同步刷新 {', '.join(missing_deep)}，请核查是否残留旧职或旧未结事项。",
                    file=sys.stderr,
                )

    for retired in delta.get("retired_characters") or []:
        chars.pop(retired, None)
        if retired in active_names:
            active_names.remove(retired)
    ctx["active_character_names"] = active_names

    # Timeline events
    timeline = new_state["timeline"]
    for ev in delta.get("timeline_events") or []:
        eid = ev["id"]
        existing = timeline.get(eid)
        rstatus = ev.get("reveal_status", "已揭示")
        rchap = ev.get("reveal_chapter", ch if rstatus == "已揭示" else None)
        timeline[eid] = {
            "characters": list(ev.get("characters") or []),
            "first_recorded_chapter": (
                existing["first_recorded_chapter"] if existing else ch
            ),
            "id": eid,
            "objective_fact": ev["objective_fact"],
            "reader_knowledge": ev["reader_knowledge"],
            "reveal_chapter": rchap,
            "reveal_status": rstatus,
            "story_time": ev["story_time"],
            "updated_chapter": ch,
        }

    # Foreshadow updates
    foreshadow = new_state["foreshadow"]
    for fu in delta.get("foreshadow_updates") or []:
        fid = fu["id"]
        existing = foreshadow.get(fid)
        foreshadow[fid] = {
            "id": fid,
            "importance": fu.get(
                "importance", existing["importance"] if existing else "高"
            ),
            "planned_resolution_chapter": fu.get(
                "planned_resolution_chapter",
                existing["planned_resolution_chapter"] if existing else ch,
            ),
            "planted_chapter": fu.get(
                "planted_chapter", existing["planted_chapter"] if existing else ch
            ),
            "status": fu["status"],
            "summary": fu["summary"],
            "updated_chapter": ch,
        }

    return new_state


def write_derived_markdowns(
    repo_root: Path, state: Dict[str, Any], dry_run: bool = False
) -> List[str]:
    written: List[str] = []
    tracking_dir = repo_root / "追踪"
    outputs: List[Tuple[Path, str]] = [
        (tracking_dir / "上下文.md", render_context_md(state)),
        (tracking_dir / "伏笔.md", render_foreshadow_md(state)),
        (tracking_dir / "时间线" / "作者真相.md", render_author_timeline_md(state)),
        (tracking_dir / "时间线" / "读者已知.md", render_reader_timeline_md(state)),
    ]
    char_dir = tracking_dir / "角色状态"
    active_char_files = set()
    for name in state.get("characters", {}):
        p = char_dir / f"{name}.md"
        active_char_files.add(p.name)
        outputs.append((p, render_character_md(state, name)))

    for path, content in outputs:
        if not dry_run:
            atomic_write_text(path, content)
        written.append(str(path.relative_to(repo_root)))

    if char_dir.is_dir():
        for existing in sorted(char_dir.glob("*.md")):
            if existing.name not in active_char_files:
                if not dry_run:
                    existing.unlink()
                written.append(f"DELETE {existing.relative_to(repo_root)}")

    return written


def validate_repo(
    repo_root: Path, allow_pending: bool = False
) -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []

    state_path = repo_root / "追踪" / "_tracking-state.json"
    if not state_path.is_file():
        return {
            "ok": False,
            "errors": [f"Missing state file: {state_path}"],
            "warnings": [],
            "summary": {},
        }

    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "ok": False,
            "errors": [f"Invalid JSON in {state_path}: {exc}"],
            "warnings": [],
            "summary": {},
        }

    # 1. Schema & top-level key checks
    if state.get("schema_version") != EXPECTED_SCHEMA_VERSION:
        errors.append(
            f"schema_version mismatch: expected {EXPECTED_SCHEMA_VERSION}, got {state.get('schema_version')}"
        )
    missing_keys = [k for k in REQUIRED_TOP_LEVEL_KEYS if k not in state]
    if missing_keys:
        errors.append(f"Missing top-level keys in _tracking-state.json: {missing_keys}")

    last_committed = state.get("last_committed_chapter")
    state_rev = state.get("state_revision")

    # 2. Prose files
    prose_map, prose_errs = discover_prose_files(repo_root)
    errors.extend(prose_errs)
    prose_count = len(prose_map)
    expected_set = set(range(1, prose_count + 1))
    if set(prose_map.keys()) != expected_set:
        missing_p = sorted(expected_set - set(prose_map.keys()))
        extra_p = sorted(set(prose_map.keys()) - expected_set)
        errors.append(
            f"Non-contiguous prose chapters (missing={missing_p}, extra={extra_p})"
        )

    if last_committed != prose_count:
        errors.append(
            f"Chapter count mismatch: 正文/ has {prose_count} chapters, "
            f"but _tracking-state.json last_committed_chapter is {last_committed}"
        )

    # 3. Chapter logs
    log_map, log_errs = discover_chapter_logs(repo_root)
    errors.extend(log_errs)
    if set(log_map.keys()) != expected_set:
        missing_l = sorted(expected_set - set(log_map.keys()))
        extra_l = sorted(set(log_map.keys()) - expected_set)
        errors.append(
            f"Chapter log mismatch in 追踪/逐章记录/ (count={len(log_map)}, missing={missing_l}, extra={extra_l})"
        )

    # 4. wordcount_records parity & checksums
    wc_records = state.get("wordcount_records") or {}
    wc_keys = {int(k) for k in wc_records.keys() if str(k).isdigit()}
    missing_wc = sorted(expected_set - wc_keys)
    extra_wc = sorted(wc_keys - expected_set)
    if missing_wc or extra_wc:
        errors.append(
            f"wordcount_records mismatch (count={len(wc_records)}, missing={missing_wc}, extra={extra_wc})"
        )
    wc_mismatch_count = 0
    sha_mismatch_count = 0
    for ch, ppath in sorted(prose_map.items()):
        rec = wc_records.get(str(ch))
        if not rec:
            continue
        vis, sha = compute_prose_metrics(ppath)
        if rec.get("actual") != vis:
            wc_mismatch_count += 1
            errors.append(
                f"Wordcount mismatch for chapter {ch}: recorded={rec.get('actual')} actual={vis}"
            )
        if rec.get("body_sha256") != sha:
            sha_mismatch_count += 1
            errors.append(
                f"SHA-256 mismatch for chapter {ch}: recorded={str(rec.get('body_sha256'))[:12]} actual={sha[:12]}"
            )

    # 5. Derived markdown files & character cards
    rev_pattern = re.compile(r"状态修订：(\d+)")
    derived_files = [
        repo_root / "追踪" / "上下文.md",
        repo_root / "追踪" / "伏笔.md",
        repo_root / "追踪" / "时间线" / "作者真相.md",
        repo_root / "追踪" / "时间线" / "读者已知.md",
    ]
    for df in derived_files:
        if not df.is_file():
            errors.append(f"Missing derived markdown: {df.relative_to(repo_root)}")
            continue
        txt = df.read_text(encoding="utf-8")
        m = rev_pattern.search(txt)
        if not m or int(m.group(1)) != state_rev:
            found = m.group(1) if m else "none"
            errors.append(
                f"Revision mismatch in {df.relative_to(repo_root)}: found {found}, expected {state_rev}"
            )
        if df.name == "上下文.md":
            cm = re.search(r"^- 当前章：第(\d+)章$", txt, re.MULTILINE)
            if not cm or int(cm.group(1)) != last_committed:
                errors.append(
                    f"追踪/上下文.md 当前章 mismatch: found {cm.group(1) if cm else 'none'}, expected {last_committed}"
                )

    char_dir = repo_root / "追踪" / "角色状态"
    state_chars = set((state.get("characters") or {}).keys())
    if not char_dir.is_dir():
        errors.append("Missing directory: 追踪/角色状态/")
    else:
        disk_chars = {p.stem for p in char_dir.glob("*.md")}
        if disk_chars != state_chars:
            errors.append(
                f"Character card mismatch: missing_on_disk={sorted(state_chars - disk_chars)}, "
                f"extra_on_disk={sorted(disk_chars - state_chars)}"
            )
        for cname in sorted(state_chars & disk_chars):
            ctxt = (char_dir / f"{cname}.md").read_text(encoding="utf-8")
            m = rev_pattern.search(ctxt)
            if not m or int(m.group(1)) != state_rev:
                errors.append(
                    f"Revision mismatch in 追踪/角色状态/{cname}.md: found {m.group(1) if m else 'none'}, expected {state_rev}"
                )

    # 6. 写作交接.md
    handover_path = repo_root / "写作交接.md"
    handover_rows: List[int] = []
    if not handover_path.is_file():
        errors.append("Missing 写作交接.md")
    else:
        htext = handover_path.read_text(encoding="utf-8")
        if not htext.strip():
            errors.append("写作交接.md is empty (0 bytes or whitespace only)")
        else:
            if HANDOVER_TABLE_HEADING not in htext:
                errors.append(f"写作交接.md missing section '{HANDOVER_TABLE_HEADING}'")
            else:
                table_section = htext[htext.index(HANDOVER_TABLE_HEADING) :]
                for line in table_section.splitlines():
                    m = HANDOVER_ROW_RE.match(line)
                    if m:
                        handover_rows.append(int(m.group(1)))
                if len(handover_rows) != len(set(handover_rows)):
                    errors.append("写作交接.md contains duplicate chapter rows")
                if set(handover_rows) != expected_set:
                    missing_h = sorted(expected_set - set(handover_rows))
                    extra_h = sorted(set(handover_rows) - expected_set)
                    errors.append(
                        f"写作交接.md row count mismatch (rows={len(handover_rows)}, missing={missing_h}, extra={extra_h})"
                    )
            pm = re.search(r"^- \*\*当前进度\*\*：第\s*(\d+)\s*章", htext, re.MULTILINE)
            if not pm or int(pm.group(1)) != last_committed:
                errors.append(
                    f"写作交接.md 当前进度 header mismatch: found {pm.group(1) if pm else 'none'}, expected {last_committed}"
                )

    # 7. Pending deltas
    pending_deltas, pending_errs = discover_pending_deltas(repo_root)
    errors.extend(pending_errs)
    if pending_deltas:
        msg = (
            f"Found {len(pending_deltas)} unsynced pending delta(s) in .story/pending/: "
            + ", ".join(p.name for _, p in pending_deltas)
        )
        if allow_pending:
            warnings.append(msg)
        else:
            errors.append(msg)

    unsynced_chapters = max(0, prose_count - (last_committed or 0))
    summary = {
        "prose_chapters": prose_count,
        "last_committed_chapter": last_committed,
        "state_revision": state_rev,
        "chapter_logs": len(log_map),
        "wordcount_records": len(wc_records),
        "missing_wordcount_records": len(missing_wc),
        "wordcount_mismatches": wc_mismatch_count,
        "sha256_mismatches": sha_mismatch_count,
        "handover_rows": len(handover_rows),
        "active_characters": len(state_chars),
        "pending_deltas": len(pending_deltas),
        "unsynced_chapters": unsynced_chapters,
    }
    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "summary": summary,
    }


def cmd_validate(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    result = validate_repo(repo_root, allow_pending=args.allow_pending)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        s = result["summary"]
        print(
            f"[validate] prose={s.get('prose_chapters', 0)} "
            f"committed={s.get('last_committed_chapter')} "
            f"logs={s.get('chapter_logs', 0)} "
            f"wordcounts={s.get('wordcount_records', 0)} "
            f"handover_rows={s.get('handover_rows', 0)} "
            f"rev={s.get('state_revision')} "
            f"pending={s.get('pending_deltas', 0)}"
        )
        for w in result["warnings"]:
            print(f"  WARN: {w}")
        for e in result["errors"]:
            print(f"  ERROR: {e}")
        if result["ok"]:
            print(
                "[validate] OK: 0 unsynced chapters, 0 missing word-count records, full parity verified."
            )
    return 0 if result["ok"] else 1


def cmd_render(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    state_path = repo_root / "追踪" / "_tracking-state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    written = write_derived_markdowns(repo_root, state, dry_run=args.dry_run)
    prefix = "[render --dry-run]" if args.dry_run else "[render]"
    print(f"{prefix} Rendered {len(written)} derived file(s) at state_revision={state['state_revision']}.")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    state_path = repo_root / "追踪" / "_tracking-state.json"
    handover_path = repo_root / "写作交接.md"
    archive_dir = repo_root / ".story" / "archive"

    pending_deltas, pending_errs = discover_pending_deltas(repo_root)
    if pending_errs:
        for e in pending_errs:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    if not pending_deltas:
        print("[sync] No pending deltas found in .story/pending/.")
        return 0

    prose_map, prose_errs = discover_prose_files(repo_root)
    if prose_errs:
        for e in prose_errs:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    state = json.loads(state_path.read_text(encoding="utf-8"))
    handover_text = handover_path.read_text(encoding="utf-8")
    if not handover_text.strip():
        print("ERROR: 写作交接.md is empty; restore it before syncing.", file=sys.stderr)
        return 1

    applied: List[Tuple[int, Path, Dict[str, Any]]] = []
    for file_ch, delta_path in pending_deltas:
        size_bytes = delta_path.stat().st_size
        if size_bytes > 5120:
            print(
                f"WARN: {delta_path.name} is {size_bytes} bytes (> 5 KB recommended limit)."
            )
        try:
            delta = json.loads(delta_path.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"ERROR: Invalid JSON in {delta_path.name}: {exc}", file=sys.stderr)
            return 1

        verrs = validate_delta_object(
            delta, expected_chapter=file_ch, source_name=delta_path.name
        )
        if verrs:
            for e in verrs:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1

        if file_ch not in prose_map:
            print(
                f"ERROR: Missing prose file in 正文/ for chapter {file_ch}",
                file=sys.stderr,
            )
            return 1

        try:
            state = apply_delta_to_state(state, delta, prose_map[file_ch])
            handover_text = update_handover_md(handover_text, delta, state)
        except Exception as exc:
            print(f"ERROR: Failed applying {delta_path.name}: {exc}", file=sys.stderr)
            return 1
        applied.append((file_ch, delta_path, delta))

    if args.dry_run:
        print(
            f"[sync --dry-run] Validated {len(applied)} delta(s): "
            + ", ".join(f"第{ch:03d}章" for ch, _, _ in applied)
        )
        print(
            f"[sync --dry-run] Target state: last_committed_chapter={state['last_committed_chapter']}, "
            f"state_revision={state['state_revision']}, wordcount_records={len(state['wordcount_records'])}"
        )
        print("[sync --dry-run] No files were modified.")
        return 0

    # Commit all mutations atomically
    state_json = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write_text(state_path, state_json)
    write_derived_markdowns(repo_root, state, dry_run=False)

    logs_dir = repo_root / "追踪" / "逐章记录"
    for ch, delta_path, delta in applied:
        atomic_write_text(logs_dir / f"第{ch:03d}章.md", render_chapter_log_md(delta))

    atomic_write_text(handover_path, handover_text)

    archive_dir.mkdir(parents=True, exist_ok=True)
    for _, delta_path, _ in applied:
        shutil.move(str(delta_path), str(archive_dir / delta_path.name))

    print(
        f"[sync] Committed {len(applied)} chapter(s) through 第{state['last_committed_chapter']}章 "
        f"(state_revision={state['state_revision']}) and archived pending delta(s) to .story/archive/."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Incremental ledger sync and parity validation CLI for daming-guianlu."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Read-only parity validation across all ledgers.")
    p_val.add_argument("--repo-root", default=".", help="Path to repository root.")
    p_val.add_argument(
        "--allow-pending",
        action="store_true",
        help="Warn instead of failing when .story/pending/ contains unsynced deltas.",
    )
    p_val.add_argument("--json", action="store_true", help="Output validation report as JSON.")
    p_val.set_defaults(func=cmd_validate)

    p_sync = sub.add_parser("sync", help="Merge .story/pending/第NNN章.json deltas into canonical ledgers.")
    p_sync.add_argument("--repo-root", default=".", help="Path to repository root.")
    p_sync.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and simulate delta merge without modifying any files.",
    )
    p_sync.set_defaults(func=cmd_sync)

    p_ren = sub.add_parser("render", help="Regenerate derived markdown views under 追踪/ from _tracking-state.json.")
    p_ren.add_argument("--repo-root", default=".", help="Path to repository root.")
    p_ren.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview render without writing files.",
    )
    p_ren.set_defaults(func=cmd_render)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
