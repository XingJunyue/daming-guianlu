#!/usr/bin/env python3
"""只读静态同步校验门禁：检查正文、主账本、写作交接与入口文档是否一致。

用法：
    python3 scripts/check_ledger_sync.py
    python3 scripts/check_ledger_sync.py --root /path/to/repo

可选本地 pre-commit 启用方式：
    git config core.hooksPath .githooks

本脚本仅执行只读校验，绝不修改任何仓库文件。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

CHINESE_DIGITS: Dict[str, int] = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}

CHINESE_UNITS: Dict[str, int] = {
    "十": 10,
    "百": 100,
    "千": 1000,
    "万": 10000,
}


def parse_chinese_int(text: str) -> Optional[int]:
    """将常见中文整数（如 '一百三十一'、'二十'、'七'）转换为 int。"""
    s = text.strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)

    total = 0
    section = 0
    number = 0
    seen_any = False

    for ch in s:
        if ch in CHINESE_DIGITS:
            number = CHINESE_DIGITS[ch]
            seen_any = True
        elif ch in CHINESE_UNITS:
            unit = CHINESE_UNITS[ch]
            seen_any = True
            if unit == 10000:
                section = (section + number) * unit
                total += section
                section = 0
                number = 0
            else:
                if number == 0:
                    number = 1
                section += number * unit
                number = 0
        else:
            return None

    if not seen_any:
        return None
    return total + section + number


def parse_silver_taels(text: str) -> Optional[float]:
    """从文本中解析现银数值（统一折算为两，保留两位小数）。

    支持格式：
    - '实存现银约一百三十一两七钱' -> 131.7
    - '实存现银：**约一百三十一两七钱**' -> 131.7
    - '实存现银：131.7两' / '现银 131.7 两' -> 131.7
    - '实存现银：131两7钱' -> 131.7
    - '实存现银：一百两' -> 100.0
    """
    # 1. 优先匹配“现银”上下文片段，避免误匹配剧情中其他银两（如“二十四万两盐银”）
    silver_clause = re.search(r"现银[^。；;\n]{0,40}", text)
    target = silver_clause.group(0) if silver_clause else text

    # 2. 阿拉伯小数：131.7两 / 131.7 两
    m_dec = re.search(r"(\d+(?:\.\d+)?)\s*两(?:\s*(\d+)\s*钱)?", target)
    if m_dec:
        taels = float(m_dec.group(1))
        if m_dec.group(2):
            taels += int(m_dec.group(2)) / 10.0
        return round(taels, 2)

    # 3. 中文数字：一百三十一两七钱 / 一百零五两 / 二十两零五钱
    m_cn = re.search(
        r"([零〇一二两三四五六七八九十百千万]+)两(?:零?([零〇一二两三四五六七八九十])钱)?",
        target,
    )
    if m_cn:
        whole = parse_chinese_int(m_cn.group(1))
        if whole is None:
            return None
        qian = 0
        if m_cn.group(2):
            parsed_qian = parse_chinese_int(m_cn.group(2))
            if parsed_qian is None:
                return None
            qian = parsed_qian
        return round(whole + qian / 10.0, 2)

    return None


def read_text_or_error(path: Path, errors: List[str], label: str) -> Optional[str]:
    if not path.is_file():
        errors.append(f"[缺失文件] 未找到 {label}：{path}")
        return None
    content = path.read_text(encoding="utf-8")
    if not content.strip():
        errors.append(f"[空文件] {label} 内容为空：{path}")
        return None
    return content


def scan_prose_chapters(root: Path, errors: List[str]) -> Tuple[Optional[int], int]:
    prose_dir = root / "正文"
    if not prose_dir.is_dir():
        errors.append(f"[缺失目录] 未找到正文目录：{prose_dir}")
        return None, 0

    chapter_nums: List[int] = []
    pattern = re.compile(r"^第0*(\d+)章_.*\.md$")
    for entry in sorted(prose_dir.iterdir()):
        if entry.is_file() and entry.suffix == ".md":
            m = pattern.match(entry.name)
            if m:
                chapter_nums.append(int(m.group(1)))

    if not chapter_nums:
        errors.append(f"[正文为空] 正文目录下未找到符合 '第XXX章_<章名>.md' 命名的章节文件：{prose_dir}")
        return None, 0

    max_ch = max(chapter_nums)
    if len(set(chapter_nums)) != len(chapter_nums):
        errors.append("[正文重复] 正文目录存在重复章号文件。")
    if len(chapter_nums) != max_ch:
        missing = sorted(set(range(1, max_ch + 1)) - set(chapter_nums))
        errors.append(f"[正文缺章] 正文最大章号为第 {max_ch} 章，但仅有 {len(chapter_nums)} 篇，缺失章号：{missing}")

    return max_ch, len(chapter_nums)


def scan_chapter_records(root: Path, errors: List[str]) -> Tuple[Optional[int], int]:
    rec_dir = root / "追踪" / "逐章记录"
    if not rec_dir.is_dir():
        errors.append(f"[缺失目录] 未找到逐章记录目录：{rec_dir}")
        return None, 0

    pattern = re.compile(r"^第0*(\d+)章\.md$")
    nums: List[int] = []
    for entry in sorted(rec_dir.iterdir()):
        if entry.is_file() and entry.suffix == ".md":
            m = pattern.match(entry.name)
            if m:
                nums.append(int(m.group(1)))

    if not nums:
        errors.append(f"[逐章记录为空] {rec_dir} 下未找到任何 '第XXX章.md' 记录文件。")
        return None, 0

    return max(nums), len(nums)


def parse_context_md(text: str, errors: List[str]) -> Tuple[Optional[int], Optional[float], Set[str]]:
    ch_match = re.search(r"^-\s*当前章：第\s*0*(\d+)\s*章", text, re.MULTILINE)
    ctx_chapter: Optional[int] = int(ch_match.group(1)) if ch_match else None
    if ctx_chapter is None:
        errors.append("[追踪/上下文.md] 无法解析 '- 当前章：第XX章'。")

    silver = parse_silver_taels(text)
    if silver is None:
        errors.append("[追踪/上下文.md] 无法解析主角实存现银数值。")

    active_ids: Set[str] = set()
    sec_match = re.search(r"^##\s*活跃伏笔\s*$(.*?)(?=^##\s|\Z)", text, re.MULTILINE | re.DOTALL)
    if sec_match:
        for line in sec_match.group(1).splitlines():
            m = re.match(r"^\s*-\s*(F\d+)\b", line)
            if m:
                active_ids.add(m.group(1))
    else:
        errors.append("[追踪/上下文.md] 未找到 '## 活跃伏笔' 章节。")

    return ctx_chapter, silver, active_ids


def parse_foreshadow_md(text: str, errors: List[str]) -> Set[str]:
    active_ids: Set[str] = set()
    found_table = False
    for line in text.splitlines():
        m = re.match(r"^\|\s*(F\d+)\s*\|(.*)\|\s*$", line)
        if not m:
            continue
        found_table = True
        fid = m.group(1)
        cols = [c.strip() for c in m.group(2).split("|")]
        # 列顺序：内容 | 埋设章 | 计划回收章 | 状态 | 重要度 | 最近变更章
        status = cols[3] if len(cols) >= 4 else ""
        if status != "已回收":
            active_ids.add(fid)

    if not found_table:
        errors.append("[追踪/伏笔.md] 未解析到伏笔状态表格行。")
    return active_ids


def parse_handover_md(
    text: str, errors: List[str]
) -> Tuple[Optional[int], Optional[int], int, Optional[float], Set[str]]:
    # 1. 上半区实时快照当前章号
    snap_match = re.search(r"-\s*\*\*当前进度\*\*：第\s*0*(\d+)\s*章", text)
    snap_chapter: Optional[int] = int(snap_match.group(1)) if snap_match else None
    if snap_chapter is None:
        errors.append("[写作交接.md] 无法从上半区实时快照解析 '- **当前进度**：第 XX 章'。")

    # 2. 下半区逐章明细表行
    row_chapters: List[int] = []
    for line in text.splitlines():
        m = re.match(r"^\|\s*第0*(\d+)章\s*\|", line)
        if m:
            row_chapters.append(int(m.group(1)))

    table_last_chapter: Optional[int] = row_chapters[-1] if row_chapters else None
    if table_last_chapter is None:
        errors.append("[写作交接.md] 未在下半区逐章明细表中找到任何章节行。")

    # 3. 上半区实存现银
    top_section = text.split("## 二、", 1)[0]
    silver = parse_silver_taels(top_section)
    if silver is None:
        errors.append("[写作交接.md] 无法从上半区实时快照解析主角实存现银数值。")

    # 4. 上半区活跃伏笔 ID
    active_ids: Set[str] = set()
    lines = top_section.splitlines()
    in_active_block = False
    active_indent = 0
    found_active_header = False

    for line in lines:
        if not in_active_block:
            m_hdr = re.match(r"^(\s*)-\s*\*\*活跃[^*]*伏笔\*\*：?(.*)$", line)
            if m_hdr:
                found_active_header = True
                in_active_block = True
                active_indent = len(m_hdr.group(1))
                inline_rest = m_hdr.group(2).strip()
                if inline_rest:
                    active_ids.update(re.findall(r"\bF\d+\b", inline_rest))
        else:
            if not line.strip():
                continue
            if line.strip().startswith("---") or line.strip().startswith("#"):
                break
            cur_indent = len(line) - len(line.lstrip(" "))
            if cur_indent <= active_indent and line.lstrip(" ").startswith("-"):
                break
            m_item = re.match(r"^\s*-\s*\*{0,2}(F\d+)\*{0,2}", line)
            if m_item:
                active_ids.add(m_item.group(1))

    if not found_active_header:
        errors.append("[写作交接.md] 未在上半区找到 '活跃...伏笔' 区块。")

    return snap_chapter, table_last_chapter, len(row_chapters), silver, active_ids


def check_story_memos(root: Path, errors: List[str]) -> None:
    story_dir = root / ".story"
    if not story_dir.is_dir():
        return
    memos = sorted(
        p.relative_to(root).as_posix()
        for p in story_dir.rglob("*.md")
        if "本地同步备忘" in p.name
    )
    if memos:
        errors.append(
            "[未合入临时备忘] .story/ 下存在未清理的本地同步备忘文件："
            + ", ".join(memos)
        )


def check_gemini_md(root: Path, errors: List[str]) -> None:
    gemini_path = root / "GEMINI.md"
    content = read_text_or_error(gemini_path, errors, "GEMINI.md")
    if content is None:
        return

    if re.search(r"\.txt\b", content, re.IGNORECASE):
        errors.append("[GEMINI.md] 仍包含过时的 '.txt' 扩展名指引，应统一为 '.md'。")

    if not re.search(r"正文/第[X\d]+章_[^\s`]*\.md", content):
        errors.append("[GEMINI.md] 未声明 './正文/第XXX章_<章名>.md' 正文同步路径。")

    if "追踪/_tracking-state.json" not in content:
        errors.append("[GEMINI.md] 未补充 '追踪/_tracking-state.json' 作为单源追踪路径。")

    if "我的判官簿专挑铁案翻" in content:
        errors.append("[GEMINI.md] 仍沿用旧书名《大明诡案录：我的判官簿专挑铁案翻》，应统一为《大明诡案录：判官簿专翻铁案》。")


def run_checks(root: Path) -> Tuple[List[str], Dict[str, object]]:
    errors: List[str] = []
    summary: Dict[str, object] = {}

    # 规则 1：正文最大章号与逐章记录数量
    prose_max, prose_count = scan_prose_chapters(root, errors)
    rec_max, rec_count = scan_chapter_records(root, errors)

    # 读取 _tracking-state.json（唯一事实源）
    state_path = root / "追踪" / "_tracking-state.json"
    state_text = read_text_or_error(state_path, errors, "追踪/_tracking-state.json")
    state: Optional[dict] = None
    state_chapter: Optional[int] = None
    state_silver: Optional[float] = None
    state_active_foreshadows: Set[str] = set()

    if state_text is not None:
        try:
            state = json.loads(state_text)
        except json.JSONDecodeError as exc:
            errors.append(f"[追踪/_tracking-state.json] JSON 解析失败：{exc}")

    if state is not None:
        state_chapter = state.get("last_committed_chapter")
        if not isinstance(state_chapter, int):
            errors.append("[追踪/_tracking-state.json] 缺少合法整数类型的 'last_committed_chapter'。")
            state_chapter = None

        wc_records = state.get("wordcount_records")
        if isinstance(wc_records, dict) and wc_records:
            wc_keys = [int(k) for k in wc_records.keys() if str(k).isdigit()]
            if state_chapter is not None and (len(wc_keys) != state_chapter or max(wc_keys) != state_chapter):
                errors.append(
                    f"[追踪/_tracking-state.json] wordcount_records 数量({len(wc_keys)})或最大章号({max(wc_keys)})"
                    f"与 last_committed_chapter({state_chapter}) 不一致。"
                )

        # 解析现银（优先从 context.continuity_risks 查找，再回退到 characters['苏珩']）
        risks = state.get("context", {}).get("continuity_risks", [])
        for item in risks:
            if isinstance(item, str) and "现银" in item:
                state_silver = parse_silver_taels(item)
                if state_silver is not None:
                    break
        if state_silver is None:
            su_heng = state.get("characters", {}).get("苏珩", {})
            state_silver = parse_silver_taels(json.dumps(su_heng, ensure_ascii=False))
        if state_silver is None:
            errors.append("[追踪/_tracking-state.json] 无法解析苏珩实存现银数值。")

        # 解析活跃伏笔 ID
        foreshadow = state.get("foreshadow", {})
        if isinstance(foreshadow, dict):
            state_active_foreshadows = {
                fid for fid, info in foreshadow.items()
                if isinstance(info, dict) and info.get("status") != "已回收"
            }

    # 读取追踪/上下文.md、追踪/伏笔.md、写作交接.md
    ctx_text = read_text_or_error(root / "追踪" / "上下文.md", errors, "追踪/上下文.md")
    ctx_chapter: Optional[int] = None
    ctx_silver: Optional[float] = None
    ctx_active_foreshadows: Set[str] = set()
    if ctx_text is not None:
        ctx_chapter, ctx_silver, ctx_active_foreshadows = parse_context_md(ctx_text, errors)

    fs_text = read_text_or_error(root / "追踪" / "伏笔.md", errors, "追踪/伏笔.md")
    fs_active_foreshadows: Set[str] = set()
    if fs_text is not None:
        fs_active_foreshadows = parse_foreshadow_md(fs_text, errors)

    handover_text = read_text_or_error(root / "写作交接.md", errors, "写作交接.md")
    ho_snap_ch: Optional[int] = None
    ho_table_ch: Optional[int] = None
    ho_table_count = 0
    ho_silver: Optional[float] = None
    ho_active_foreshadows: Set[str] = set()
    if handover_text is not None:
        ho_snap_ch, ho_table_ch, ho_table_count, ho_silver, ho_active_foreshadows = parse_handover_md(
            handover_text, errors
        )

    # 规则 1 & 4a：跨源章号对齐检查
    if prose_max is not None:
        if state_chapter is not None and state_chapter != prose_max:
            errors.append(
                f"[章号漂移] 正文最大章号为第 {prose_max} 章，但追踪/_tracking-state.json 为第 {state_chapter} 章。"
            )
        if ctx_chapter is not None and ctx_chapter != prose_max:
            errors.append(
                f"[章号漂移] 正文最大章号为第 {prose_max} 章，但追踪/上下文.md 为第 {ctx_chapter} 章。"
            )
        if ho_snap_ch is not None and ho_snap_ch != prose_max:
            errors.append(
                f"[章号漂移] 正文最大章号为第 {prose_max} 章，但写作交接.md 上半区快照为第 {ho_snap_ch} 章。"
            )
        if ho_table_ch is not None and ho_table_ch != prose_max:
            errors.append(
                f"[章号漂移] 正文最大章号为第 {prose_max} 章，但写作交接.md 明细表末行为第 {ho_table_ch} 章。"
            )
        if ho_table_count and ho_table_count != prose_max:
            errors.append(
                f"[章号漂移] 写作交接.md 明细表共有 {ho_table_count} 行，与正文第 {prose_max} 章不匹配。"
            )
        if rec_count != prose_count or (rec_max is not None and rec_max != prose_max):
            errors.append(
                f"[章号漂移] 追踪/逐章记录/ 有 {rec_count} 篇（最大第 {rec_max} 章），"
                f"与正文 {prose_count} 篇（最大第 {prose_max} 章）不一致。"
            )

    # 规则 2：.story/ 不存在未合入本地同步备忘
    check_story_memos(root, errors)

    # 规则 3：GEMINI.md 路径与书名校验
    check_gemini_md(root, errors)

    # 规则 4b：现银数值跨源一致性
    if state_silver is not None:
        if ctx_silver is not None and abs(ctx_silver - state_silver) > 1e-6:
            errors.append(
                f"[现银冲突] 追踪/_tracking-state.json 现银为 {state_silver} 两，"
                f"但追踪/上下文.md 为 {ctx_silver} 两。"
            )
        if ho_silver is not None and abs(ho_silver - state_silver) > 1e-6:
            errors.append(
                f"[现银冲突] 追踪/_tracking-state.json 现银为 {state_silver} 两，"
                f"但写作交接.md 为 {ho_silver} 两。"
            )

    # 规则 4c：活跃伏笔 ID 跨源一致性
    if state is not None:
        if fs_text is not None and fs_active_foreshadows != state_active_foreshadows:
            errors.append(
                f"[伏笔冲突] 追踪/_tracking-state.json 活跃伏笔为 {sorted(state_active_foreshadows)}，"
                f"但追踪/伏笔.md 为 {sorted(fs_active_foreshadows)}。"
            )
        if ctx_text is not None and ctx_active_foreshadows != state_active_foreshadows:
            errors.append(
                f"[伏笔冲突] 追踪/_tracking-state.json 活跃伏笔为 {sorted(state_active_foreshadows)}，"
                f"但追踪/上下文.md 为 {sorted(ctx_active_foreshadows)}。"
            )
        if handover_text is not None and ho_active_foreshadows != state_active_foreshadows:
            errors.append(
                f"[伏笔冲突] 追踪/_tracking-state.json 活跃伏笔为 {sorted(state_active_foreshadows)}，"
                f"但写作交接.md 为 {sorted(ho_active_foreshadows)}。"
            )

    summary = {
        "prose_max_chapter": prose_max,
        "state_chapter": state_chapter,
        "chapter_records_count": rec_count,
        "silver_taels": state_silver,
        "active_foreshadows": sorted(state_active_foreshadows),
    }
    return errors, summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="大明诡案录双账本只读同步校验门禁")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="仓库根目录路径（默认自动定位为本脚本上级目录）",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()

    errors, summary = run_checks(root)
    if errors:
        print(f"同步校验失败（共 {len(errors)} 项问题）：", file=sys.stderr)
        for idx, err in enumerate(errors, start=1):
            print(f"  {idx}. {err}", file=sys.stderr)
        return 1

    print(
        "同步校验通过："
        f"正文/双账本/逐章记录均对齐至第 {summary['prose_max_chapter']} 章"
        f"（逐章记录 {summary['chapter_records_count']} 篇），"
        f"苏珩实存现银 {summary['silver_taels']} 两，"
        f"活跃伏笔 {summary['active_foreshadows']}，"
        "无未合入本地同步备忘，GEMINI.md 路径规范。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
