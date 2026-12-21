#!/usr/bin/env python3
"""Pre-commit freshness check for character snapshots in daming-guianlu.

Compares active character snapshots in `追踪/_tracking-state.json` against:
  - `写作交接.md` (Section 1 current real-time snapshot)
  - `追踪/角色状态/*.md` (mirrored per-character markdown cards)
  - `追踪/上下文.md` (mirrored continuity context card)

Exits with status 0 when all checks pass, or non-zero with actionable errors
when stale locations, stale goals/deadlines, finished open threads, missing
protagonist inventory items, or JSON/Markdown drift are detected.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

STATIC_ALIASES: dict[str, list[str]] = {
    "赵御史": ["赵明诚"],
    "周德海": ["老周"],
}

SHICHEN_ORDER = {
    "子": 0,
    "丑": 1,
    "寅": 2,
    "卯": 3,
    "辰": 4,
    "巳": 5,
    "午": 6,
    "未": 7,
    "申": 8,
    "酉": 9,
    "戌": 10,
    "亥": 11,
}

CN_NUM_MAP = {
    "正": 1,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
    "廿": 20,
    "卅": 30,
}

CONCLUDED_SCENE_PATTERNS = [
    ("镇远侯府", "镇远侯府抄没完毕", "查抄"),
]


def cn_to_int(text: str) -> int | None:
    """Convert a simple classical Chinese day/month string (e.g., 初九, 二十七, 十一) to int."""
    s = text.strip().lstrip("初")
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s == "十":
        return 10
    if s == "二十":
        return 20
    if s == "三十":
        return 30
    if s.startswith("十") and len(s) == 2 and s[1] in CN_NUM_MAP:
        return 10 + CN_NUM_MAP[s[1]]
    if s.startswith("二十") and len(s) == 3 and s[2] in CN_NUM_MAP:
        return 20 + CN_NUM_MAP[s[2]]
    if s.startswith("廿") and len(s) == 2 and s[1] in CN_NUM_MAP:
        return 20 + CN_NUM_MAP[s[1]]
    if len(s) == 1 and s in CN_NUM_MAP:
        return CN_NUM_MAP[s]
    return None


def parse_story_time(text: str) -> tuple[int | None, int | None, int | None]:
    """Parse (month, day, shichen_idx) from a classical Chinese timestamp."""
    month = None
    day = None
    shichen = None

    day_text = text
    m_month = re.search(r"([正一二三四五六七八九十]{1,2})月", text)
    if m_month:
        month = cn_to_int(m_month.group(1))
        day_text = text[m_month.end() :]

    m_day = re.search(r"(初[一二三四五六七八九十]|二十[一二三四五六七八九]|十[一二三四五六七八九]|三十|二十|十)日?", day_text)
    if m_day:
        day = cn_to_int(m_day.group(1))

    m_sc = re.search(r"([子丑寅卯辰巳午未申酉戌亥])时", text)
    if m_sc:
        shichen = SHICHEN_ORDER[m_sc.group(1)]

    return month, day, shichen


def build_alias_map(characters: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Map canonical names and aliases (including names embedded in identity) to canonical JSON keys."""
    alias_to_canonical: dict[str, str] = {}
    for name, info in characters.items():
        alias_to_canonical[name] = name
        for alias in STATIC_ALIASES.get(name, []):
            alias_to_canonical[alias] = name
        identity = info.get("identity", "")
        # Extract trailing personal name before parenthesis, e.g. 都察院监察御史赵明诚（正七品，青袍）
        m = re.search(r"(?:御史|千户|指挥使|侍郎|寺丞|主事|书办|总旗)([\u4e00-\u9fff]{2,3})(?:[（(]|$)", identity)
        if m:
            alias_to_canonical[m.group(1)] = name
    return alias_to_canonical


def normalize_loc(text: str) -> str:
    """Normalize a location string for comparison."""
    s = re.sub(r"[（(][^）)]*[）)]", "", text)
    s = re.sub(r"[·・\s/、，,。；;：:\-]+", "", s)
    return s.strip()


def locations_compatible(json_loc: str, handover_loc: str) -> bool:
    """Check whether JSON location is consistent with the handover location."""
    norm_j = normalize_loc(json_loc)
    norm_h = normalize_loc(handover_loc)
    if not norm_j or not norm_h:
        return True
    if norm_j == norm_h or norm_j in norm_h or norm_h in norm_j:
        return True
    # Allow minor adjective differences like 南京城外古刹 vs 南京城外荒废古刹
    if len(norm_j) >= 4:
        # Check prefix + suffix overlap (e.g. 南京城外 + 古刹)
        if norm_j[:4] == norm_h[:4] and norm_j[-2:] == norm_h[-2:]:
            return True
    return False


def parse_character_card(path: Path) -> dict[str, Any]:
    """Parse a mirrored markdown card under `追踪/角色状态/*.md`."""
    text = path.read_text(encoding="utf-8")
    parsed: dict[str, Any] = {
        "state_revision": None,
        "last_committed_chapter": None,
        "identity": None,
        "location": None,
        "goal": None,
        "state": None,
        "abilities_resources": [],
        "relationships": [],
        "knowledge": [],
        "open_threads": [],
    }
    section_map = {
        "## 能力与资源": "abilities_resources",
        "## 关键关系": "relationships",
        "## 已知信息": "knowledge",
        "## 未结事项": "open_threads",
    }
    current_section: str | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line in section_map:
            current_section = section_map[line]
            continue
        if line.startswith("## "):
            current_section = None
            continue
        if current_section is None:
            if line.startswith("- 状态修订："):
                val = line.split("：", 1)[1].strip()
                if val.isdigit():
                    parsed["state_revision"] = int(val)
            elif line.startswith("- 截至章节："):
                m = re.search(r"第(\d+)章", line)
                if m:
                    parsed["last_committed_chapter"] = int(m.group(1))
            elif line.startswith("- 身份："):
                parsed["identity"] = line.split("：", 1)[1].strip()
            elif line.startswith("- 位置："):
                parsed["location"] = line.split("：", 1)[1].strip()
            elif line.startswith("- 当前目标："):
                parsed["goal"] = line.split("：", 1)[1].strip()
            elif line.startswith("- 身心状态："):
                parsed["state"] = line.split("：", 1)[1].strip()
        elif line.startswith("- "):
            parsed[current_section].append(line[2:].strip())

    return parsed


def extract_handover_section_one(handover_text: str) -> str:
    """Extract Section 1 (当前实时快照) from `写作交接.md`."""
    m = re.search(r"##\s*一、.*?(?=\n##\s*二、|\Z)", handover_text, flags=re.S)
    return m.group(0) if m else handover_text


def check_mirrored_markdown(
    repo_root: Path,
    state: dict[str, Any],
    errors: list[str],
) -> None:
    """Verify `追踪/角色状态/*.md` and `追踪/上下文.md` match `追踪/_tracking-state.json`."""
    rev = state.get("state_revision")
    ch = state.get("last_committed_chapter")
    characters: dict[str, dict[str, Any]] = state.get("characters", {})
    context: dict[str, Any] = state.get("context", {})
    active_names: list[str] = context.get("active_character_names", [])

    # 1. Check every active character exists in characters
    for name in active_names:
        if name not in characters:
            errors.append(f"[JSON] active_character_names 包含未定义角色：{name}")

    # 2. Check per-character mirrored markdown cards
    char_dir = repo_root / "追踪" / "角色状态"
    for name, cdata in characters.items():
        card_path = char_dir / f"{name}.md"
        if not card_path.exists():
            errors.append(f"[镜像缺失] 缺少角色状态卡：{card_path.relative_to(repo_root)}")
            continue
        card = parse_character_card(card_path)
        rel = card_path.relative_to(repo_root)
        if card["state_revision"] != rev:
            errors.append(
                f"[镜像漂移] {rel} 状态修订为 {card['state_revision']}，与 JSON state_revision={rev} 不一致"
            )
        if card["last_committed_chapter"] != ch:
            errors.append(
                f"[镜像漂移] {rel} 截至章节为 第{card['last_committed_chapter']}章，与 JSON last_committed_chapter={ch} 不一致"
            )
        for field, label in [
            ("identity", "身份"),
            ("location", "位置"),
            ("goal", "当前目标"),
            ("state", "身心状态"),
        ]:
            if card[field] != cdata.get(field):
                errors.append(
                    f"[镜像漂移] {rel} {label} 与 JSON 不一致：\n"
                    f"  JSON: {cdata.get(field)}\n"
                    f"  MD  : {card[field]}"
                )
        for list_field, label in [
            ("abilities_resources", "能力与资源"),
            ("relationships", "关键关系"),
            ("knowledge", "已知信息"),
            ("open_threads", "未结事项"),
        ]:
            if card[list_field] != cdata.get(list_field, []):
                errors.append(
                    f"[镜像漂移] {rel} 「{label}」列表与 JSON 不一致：\n"
                    f"  JSON: {cdata.get(list_field, [])}\n"
                    f"  MD  : {card[list_field]}"
                )

    # 3. Check 追踪/上下文.md
    ctx_path = repo_root / "追踪" / "上下文.md"
    if not ctx_path.exists():
        errors.append("[镜像缺失] 缺少 追踪/上下文.md")
        return

    ctx_text = ctx_path.read_text(encoding="utf-8")
    m_rev = re.search(r"状态修订：(\d+)", ctx_text)
    ctx_rev = int(m_rev.group(1)) if m_rev else None
    if ctx_rev != rev:
        errors.append(
            f"[镜像漂移] 追踪/上下文.md 状态修订为 {ctx_rev}，与 JSON state_revision={rev} 不一致"
        )

    m_ch = re.search(r"-\s*当前章：第(\d+)章", ctx_text)
    ctx_ch = int(m_ch.group(1)) if m_ch else None
    if ctx_ch != ch:
        errors.append(
            f"[镜像漂移] 追踪/上下文.md 当前章为 第{ctx_ch}章，与 JSON last_committed_chapter={ch} 不一致"
        )

    m_sec = re.search(r"##\s*核心角色状态\s*\n(.*?)(?=\n##\s|\Z)", ctx_text, flags=re.S)
    if not m_sec:
        errors.append("[镜像漂移] 追踪/上下文.md 缺少「## 核心角色状态」区块")
        return

    actual_lines = [
        line.strip()
        for line in m_sec.group(1).splitlines()
        if line.strip().startswith("- ")
    ]
    expected_lines = [
        f"- {name}｜{characters[name]['identity']}｜{characters[name]['state']}｜目标：{characters[name]['goal']}"
        for name in active_names
        if name in characters
    ]
    if actual_lines != expected_lines:
        actual_by_name = {
            line[2:].split("｜", 1)[0]: line for line in actual_lines if "｜" in line
        }
        expected_by_name = {
            line[2:].split("｜", 1)[0]: line for line in expected_lines if "｜" in line
        }
        for name in active_names:
            exp = expected_by_name.get(name)
            act = actual_by_name.get(name)
            if exp != act:
                errors.append(
                    f"[镜像漂移] 追踪/上下文.md 核心角色状态「{name}」与 JSON 不一致：\n"
                    f"  JSON: {exp}\n"
                    f"  MD  : {act}"
                )
        if len(actual_lines) != len(expected_lines) and not any(
            "追踪/上下文.md 核心角色状态" in e for e in errors
        ):
            errors.append("[镜像漂移] 追踪/上下文.md 核心角色状态条目数量或顺序与 active_character_names 不一致")


def check_handover_alignment(
    handover_text: str,
    state: dict[str, Any],
    errors: list[str],
) -> None:
    """Compare JSON character snapshots against `写作交接.md` Section 1."""
    if not handover_text.strip():
        errors.append("[交接缺失] 写作交接.md 为空，无法校验角色快照新鲜度")
        return

    sec1 = extract_handover_section_one(handover_text)
    ch = state.get("last_committed_chapter")
    characters: dict[str, dict[str, Any]] = state.get("characters", {})
    alias_map = build_alias_map(characters)

    # 1. Chapter alignment
    m_prog = re.search(r"当前进度[^\n]*?第\s*(\d+)\s*章", sec1)
    if m_prog:
        handover_ch = int(m_prog.group(1))
        if handover_ch != ch:
            errors.append(
                f"[进度漂移] 写作交接.md 当前进度为 第{handover_ch}章，与 JSON last_committed_chapter={ch} 不一致"
            )

    # 2. Protagonist inventory / key items check (苏珩)
    if "苏珩" in characters:
        su = characters["苏珩"]
        resources_text = " ".join(su.get("abilities_resources", []))
        # Extract protagonist resource lines from Section 1
        inv_block_match = re.search(
            r"-\s*\*\*主角官职与实存资源\*\*：(.*?)(?=\n-\s*\*\*关键角色|\Z)",
            sec1,
            flags=re.S,
        )
        inv_block = inv_block_match.group(1) if inv_block_match else sec1

        # Required key items when explicitly listed in 写作交接.md protagonist inventory
        key_item_rules = [
            (r"云纹精铁鱼符|精铁鱼符", r"鱼符", "北镇抚司云纹精铁鱼符"),
            (r"乌金腰牌", r"腰牌", "御前查案乌金腰牌"),
            (r"青铜范模", r"范模", "青铜范模"),
            (r"过关勘合|F014", r"勘合|F014", "F014龙江关过关勘合"),
            (r"双道朱笔密谕|天子双道朱笔密谕", r"密谕", "天子双道密谕"),
            (
                r"(?:南京[^。\n；;）)]*?(?:暗桩|死桩)[^。\n；;）)]*(?:未动用|尚未使用|可用|待后续启用|未启用)|未动用[^。\n；;）)]*南京[^。\n；;）)]*(?:暗桩|死桩)|可调[^。\n；;）)]*南京[^。\n；;）)]*(?:暗桩|死桩))",
                r"南京.*(?:暗桩|死桩)|(?:暗桩|死桩).*南京",
                "未动用的南京暗桩/死桩",
            ),
        ]
        for handover_pat, json_pat, label in key_item_rules:
            if re.search(handover_pat, inv_block) and not re.search(json_pat, resources_text):
                errors.append(
                    f"[物品漏记] 写作交接.md 记录苏珩持有「{label}」，但 JSON 苏珩.abilities_resources 中缺失"
                )

        # Check silver amount consistency if both specify 现银
        m_h_silver = re.search(r"实存现银[^：\n]*：\s*\*{0,2}(?:约)?([一二三四五六七八九十百千万两钱文0-9.]+)", inv_block)
        if m_h_silver and "现银" not in resources_text:
            errors.append(
                f"[物品漏记] 写作交接.md 记录苏珩实存现银（{m_h_silver.group(1)}），但 JSON 苏珩.abilities_resources 中缺失现银记录"
            )

    # 3. Character location & rear-guard drift against 写作交接.md
    m_chars = re.search(
        r"-\s*\*\*关键角色最新位置与状态\*\*：(.*?)(?=\n-\s*\*\*核心伏笔|\n-\s*\*\*下一章|\Z)",
        sec1,
        flags=re.S,
    )
    if m_chars:
        char_block = m_chars.group(1)
        for line in char_block.splitlines():
            stripped = line.strip()
            if not stripped.startswith("- "):
                continue

            # Case A: Rear-guard grouped lines (e.g. 京城留守线 / 扬州留守线 / 留都与扬州留守线)
            if "留守线" in stripped:
                header = stripped.split("：", 1)[0] if "：" in stripped else stripped
                is_beijing = "京城" in header
                is_nanjing = ("留都" in header) or ("南京" in header)
                is_yangzhou = "扬州" in header
                for m_entry in re.finditer(r"\*\*([^*]+)\*\*(?:（([^）]*)）)?", stripped):
                    raw_name = m_entry.group(1).strip()
                    paren = (m_entry.group(2) or "").strip()
                    canonical = alias_map.get(raw_name)
                    if not canonical or canonical not in characters:
                        continue
                    c = characters[canonical]
                    j_loc = c.get("location", "")
                    if is_beijing and not (is_nanjing or is_yangzhou) and "京城" not in j_loc:
                        errors.append(
                            f"[位置漂移] 写作交接.md 将「{canonical}({raw_name})」归入京城留守线，但 JSON 位置为「{j_loc}」"
                        )
                    elif is_nanjing and is_yangzhou:
                        if not any(k in j_loc for k in ("南京", "留都", "扬州", "两淮", "仪真")):
                            errors.append(
                                f"[位置漂移] 写作交接.md 将「{canonical}({raw_name})」归入留都与扬州留守线，但 JSON 位置为「{j_loc}」"
                            )
                    elif is_nanjing and not any(k in j_loc for k in ("南京", "留都")):
                        errors.append(
                            f"[位置漂移] 写作交接.md 将「{canonical}({raw_name})」归入留都留守线，但 JSON 位置为「{j_loc}」"
                        )
                    elif is_yangzhou and not any(k in j_loc for k in ("扬州", "两淮", "仪真")):
                        errors.append(
                            f"[位置漂移] 写作交接.md 将「{canonical}({raw_name})」归入扬州留守线，但 JSON 位置为「{j_loc}」"
                        )
                    # Check if rear-guard character is stuck at a concluded raid/action location
                    # while 写作交接.md lists their standing office (e.g. 都察院)
                    for office in ("都察院", "大理寺", "刑部", "北镇抚司", "松云斋", "扬州卫", "盐运司"):
                        if office in paren and "镇远侯府" in j_loc:
                            errors.append(
                                f"[位置过期] 写作交接.md 将「{canonical}({raw_name})」归入留守线（{office}），但 JSON 仍停留在已结案现场「{j_loc}」"
                            )
                continue

            # Case B: Explicit per-character bullet: - **角色名（说明）**：位置；状态...
            m_single = re.match(r"-\s*\*\*([^*（(]+)(?:（[^）]*）)?\*\*\s*：\s*(.+)", stripped)
            if not m_single:
                continue
            raw_name = m_single.group(1).strip()
            body = m_single.group(2).strip()
            if any(k in raw_name for k in ("留守线", "已退场", "人犯", "配角", "伏笔", "官职", "实存", "信物", "专精")):
                continue
            canonical = alias_map.get(raw_name)
            if not canonical or canonical not in characters:
                errors.append(
                    f"[角色缺档] 写作交接.md 实时快照列出了角色「{raw_name}」，但 追踪/_tracking-state.json 中尚未建档"
                )
                continue

            # Extract location before first Chinese semicolon
            if "；" in body:
                handover_loc = body.split("；", 1)[0].strip()
                # Only treat short place-like prefixes as explicit locations (not narrative sentences)
                if len(handover_loc) <= 24 and not any(
                    v in handover_loc for v in ("已", "正", "被", "将", "于第")
                ):
                    j_loc = characters[canonical].get("location", "")
                    if not locations_compatible(j_loc, handover_loc):
                        errors.append(
                            f"[位置漂移] 「{canonical}」在写作交接.md 中位置为「{handover_loc}」，但 JSON 位置为「{j_loc}」"
                        )


def check_stale_goals_and_threads(
    state: dict[str, Any],
    handover_text: str,
    errors: list[str],
) -> None:
    """Detect stale chapter references, passed shichen deadlines, and completed goals/threads."""
    ch = state.get("last_committed_chapter", 0)
    context = state.get("context", {})
    story_time = context.get("position", {}).get("story_time", "")
    cur_month, cur_day, cur_sc = parse_story_time(story_time)
    recent_text = " ".join(rc.get("summary", "") for rc in context.get("recent_chapters", []))

    for name, c in state.get("characters", {}).items():
        goal = c.get("goal", "")
        char_state = c.get("state", "")
        knowledge_text = " ".join(c.get("knowledge", []))
        open_threads = c.get("open_threads", [])
        location = c.get("location", "")

        fields_to_check: list[tuple[str, str]] = [("goal", goal)] + [
            (f"open_threads[{i}]", t) for i, t in enumerate(open_threads)
        ]

        for field_name, text in fields_to_check:
            # 1. Explicit past chapter reference in goal/open_threads (e.g. 第63章算账 at ch 65)
            for m_ch in re.finditer(r"第\s*(\d+)\s*章", text):
                ref_ch = int(m_ch.group(1))
                # Allow historical parentheticals like （第86章耗尽） or 已于第X章
                ctx_before = text[max(0, m_ch.start() - 4) : m_ch.start()]
                ctx_after = text[m_ch.end() : m_ch.end() + 4]
                if any(k in ctx_before + ctx_after for k in ("已", "耗尽", "埋", "自")):
                    continue
                if ref_ch <= ch:
                    errors.append(
                        f"[目标/事项过期] 「{name}」的 {field_name} 引用了已提交章节 第{ref_ch}章（当前第{ch}章）：「{text}」"
                    )

            # 2. Passed classical Chinese day+shichen deadline (e.g. 初九辰时前 at 十一月初九日未时末)
            if cur_day is not None and cur_sc is not None:
                for m_dl in re.finditer(
                    r"(初[一二三四五六七八九十]|二十[一二三四五六七八九]|十[一二三四五六七八九]|三十|二十|十)日?([子丑寅卯辰巳午未申酉戌亥])时",
                    text,
                ):
                    dl_day = cn_to_int(m_dl.group(1))
                    dl_sc = SHICHEN_ORDER[m_dl.group(2)]
                    # Only compare within the same month window (avoid cross-month wrap like 十月三十 vs 十一月初十)
                    if dl_day is not None and abs(dl_day - cur_day) <= 10:
                        if (dl_day, dl_sc) < (cur_day, cur_sc):
                            errors.append(
                                f"[时限已过] 「{name}」的 {field_name} 仍含已过时限「{m_dl.group(0)}」（当前故事时间：{story_time}）：「{text}」"
                            )

                # Bare same-day shichen task (e.g. 协助未时算账与并案 at 申时末)
                if not re.search(
                    r"(初[一二三四五六七八九十]|二十[一二三四五六七八九]|十[一二三四五六七八九]|三十|二十|十)日?[子丑寅卯辰巳午未申酉戌亥]时",
                    text,
                ) and not re.search(r"明日|次日|明早|明晚", text):
                    for m_sc in re.finditer(r"([子丑寅卯辰巳午未申酉戌亥])时", text):
                        task_sc = SHICHEN_ORDER[m_sc.group(1)]
                        if task_sc < cur_sc:
                            errors.append(
                                f"[时辰已过] 「{name}」的 {field_name} 仍含已过时辰任务「{m_sc.group(0)}」（当前故事时间：{story_time}）：「{text}」"
                            )

            # 3. Self-contradiction: goal/open_thread asks to do something already completed
            # 3a. 镇远侯府查抄造册复命 when knowledge says 镇远侯府抄没完毕
            if "镇远侯府抄没完毕" in knowledge_text and ("查抄" in text or "镇远侯府" in location):
                errors.append(
                    f"[已完成事项未清] 「{name}」knowledge 已记录「镇远侯府抄没完毕」，但 {field_name}/location 仍停留在「{text} / {location}」"
                )

            # 3b. 公堂作证 / 在公堂指证 when state already records 当堂指证
            if "当堂指证" in char_state and any(k in text for k in ("公堂作证", "在公堂指证")):
                errors.append(
                    f"[已完成事项未清] 「{name}」state 已记录「当堂指证」，但 {field_name} 仍保留未完成表述「{text}」"
                )

            # 3c. 三司公审验鞘验尸 / 三司大堂公审 after ch 92 already split the sheaths
            if "劈开四口" in recent_text and any(k in text for k in ("三司公审验鞘", "三司大堂公审")):
                errors.append(
                    f"[已完成事项未清] 近章记录已完成当堂劈鞘公审，但「{name}」的 {field_name} 仍停留在「{text}」"
                )

            # 3d. 算账与并案 after ch 64-65 accounting & case merge completed
            if ("并案" in handover_text and "正式回收F005" in handover_text) and (
                "算账" in text and "并案" in text
            ):
                errors.append(
                    f"[已完成事项未清] 写作交接.md 已记录公堂算账与并案完成，但「{name}」的 {field_name} 仍停留在「{text}」"
                )


def check_deep_field_consistency(
    state: dict[str, Any],
    errors: list[str],
) -> None:
    """Detect retired/demoted characters retaining active powers and identity vs abilities_resources drift."""
    # Known promotion transitions: (new_identity_marker, stale_abilities_marker)
    promotion_conflicts: list[tuple[str, str]] = [
        ("员外郎", "提牢司职权"),
        ("指挥佥事", "正五品千户"),
        ("指挥佥事", "千户官职"),
        ("正七品左评事", "从九品司务"),
        ("掌道", "普通监察御史"),
    ]
    removed_markers = ("已退场", "斩首退场", "伏法退场", "已革职", "革职剥袍", "已伏法")
    active_power_markers = ("权柄", "职权", "实权", "渠道", "暗线")
    qualified_loss_markers = ("无（", "无(", "已革职", "已失去", "仅存", "剥夺")

    for name, c in state.get("characters", {}).items():
        identity = c.get("identity", "")
        char_state = c.get("state", "")
        abilities = c.get("abilities_resources", [])
        knowledge = c.get("knowledge", [])
        combined_status = f"{identity} {char_state}"

        # 1. Removed/executed/dismissed characters must not retain unqualified active powers
        if any(m in combined_status for m in removed_markers):
            for idx, item in enumerate(abilities):
                if any(p in item for p in active_power_markers) and not any(
                    q in item for q in qualified_loss_markers
                ):
                    errors.append(
                        f"[权柄过期] 「{name}」已革职/退场（{identity}），但 abilities_resources[{idx}] 仍保留在职权柄：「{item}」"
                    )

        # 2. Suspended characters must not simultaneously claim unrestricted active office power without note
        if "停职" in combined_status and "复职" not in combined_status:
            for idx, item in enumerate(abilities):
                if "理刑实权" in item and "停职" not in item:
                    errors.append(
                        f"[身份冲突] 「{name}」处于停职状态（{combined_status}），但 abilities_resources[{idx}] 仍标注「{item}」"
                    )

        # 3. Promoted identity vs stale former-office abilities_resources
        for new_marker, old_marker in promotion_conflicts:
            if new_marker in identity:
                for idx, item in enumerate(abilities):
                    if old_marker in item and "旧部" not in item:
                        errors.append(
                            f"[职权滞后] 「{name}」身份已更新为「{identity}」，但 abilities_resources[{idx}] 仍保留旧职「{item}」"
                        )

        # 4. Stale knowledge referencing concluded first-arc departure when story is past Ch.100
        ch = state.get("last_committed_chapter", 0)
        if ch >= 100:
            for idx, k_item in enumerate(knowledge):
                if any(stale in k_item for stale in ("明日离京南下", "另有秘差离京")):
                    errors.append(
                        f"[认知过期] 「{name}」knowledge[{idx}] 仍停留在早期离京阶段（当前第{ch}章）：「{k_item}」"
                    )


def run_checks(repo_root: Path) -> list[str]:
    """Run all character snapshot freshness and consistency checks."""
    errors: list[str] = []
    state_path = repo_root / "追踪" / "_tracking-state.json"
    handover_path = repo_root / "写作交接.md"

    if not state_path.exists():
        return [f"[文件缺失] 找不到 {state_path}"]

    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"[JSON损坏] 无法解析 {state_path}: {exc}"]

    if not handover_path.exists():
        errors.append(f"[文件缺失] 找不到 {handover_path}")
        handover_text = ""
    else:
        handover_text = handover_path.read_text(encoding="utf-8")

    check_mirrored_markdown(repo_root, state, errors)
    check_handover_alignment(handover_text, state, errors)
    check_stale_goals_and_threads(state, handover_text, errors)
    check_deep_field_consistency(state, errors)

    # Deduplicate while preserving order
    return list(dict.fromkeys(errors))


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parents[4]
    parser = argparse.ArgumentParser(
        description="Pre-commit freshness check for daming-guianlu character snapshots."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=default_root,
        help="Path to repository root (defaults to auto-detected root).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output results as JSON.",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    errors = run_checks(repo_root)

    if args.json:
        print(
            json.dumps(
                {
                    "ok": len(errors) == 0,
                    "repo_root": str(repo_root),
                    "error_count": len(errors),
                    "errors": errors,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        if errors:
            print(f"❌ 角色快照新鲜度门禁未通过（共 {len(errors)} 项问题）：", file=sys.stderr)
            for idx, err in enumerate(errors, 1):
                print(f"{idx}. {err}", file=sys.stderr)
        else:
            state = json.loads((repo_root / "追踪" / "_tracking-state.json").read_text(encoding="utf-8"))
            print(
                f"✅ 角色快照新鲜度门禁通过："
                f"第{state.get('last_committed_chapter')}章 / 修订 {state.get('state_revision')} / "
                f"{len(state.get('characters', {}))} 名角色全部同步且无漂移。"
            )

    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
