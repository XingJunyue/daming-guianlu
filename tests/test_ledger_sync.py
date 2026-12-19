#!/usr/bin/env python3
"""Zero-dependency unit & integration tests for scripts/ledger_sync.py."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "ledger_sync.py"

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import ledger_sync  # noqa: E402


def make_sample_prose(chapter: int, title: str) -> str:
    return (
        f"# 第{chapter:03d}章 {title}\n\n"
        "景宁七年冬月，京城大理寺东侧耳房外寒风呼啸，残雪压在青瓦檐角。\n\n"
        "苏珩伏案细检案卷与物证，逐条比对户部旧档、冰窖苔痕与端砚暗槽内的残片。\n\n"
        "沈砚秋与周德海并肩立于灯下，将三法司勘验录与供词逐项核对，确保人证物证环环相扣。\n\n"
        "谢骁按刀守在阶前，只待天明便持御前手谕直赴城西，将幕后黑手与私窖铁证一并掀翻。\n"
    )


def make_sample_delta(chapter: int, event_id: str, title: str = "暗槽取证，逆局翻盘") -> dict:
    return {
        "delta_version": 1,
        "chapter": chapter,
        "title": title,
        "story_time": "景宁七年十一月二十日巳时中",
        "scene": "京城西郊林宅书房",
        "summary": "苏珩自端砚暗槽取出沾血铜牌与账页残片，联手沈砚秋与谢骁锁定城西私冰窖线索，反击刑部栽赃阴谋。",
        "next_chapter_commitment": f"第{chapter + 1}章突查城西私冰窖并当堂质证赵廷弼。",
        "handover_row": {
            "facts": "十一月二十日巳时中，苏珩自端砚暗槽取出沾血铜牌，锁定城西私冰窖线索并封存铁证。",
            "knowledge_boundary": "端砚暗槽铁证已入卷封存；城西私冰窖幕后主使尚待当堂拆穿。",
            "foreshadow_hooks": "F015京城内廷幕后靠山线索继续推进。",
        },
        "character_updates": {
            "苏珩": {
                "role_tier": "核心",
                "change_note": "自端砚暗槽取得关键沾血铜牌，反客为主锁定城西私冰窖线索",
                "location": "京城西郊林宅书房",
                "state": "掌握端砚暗槽铁证，步步反击",
                "goal": "顺藤摸瓜查抄城西私冰窖，洗清血书嫁祸并解除十日死限",
            }
        },
        "timeline_events": [
            {
                "id": event_id,
                "story_time": "景宁七年十一月二十日巳时中",
                "characters": ["苏珩", "周德海", "谢骁"],
                "objective_fact": "苏珩从林敬之端砚暗槽起获沾血铜牌，坐实城西私冰窖藏尸与嫁祸链条。",
                "reader_knowledge": "读者已知端砚暗槽铁证到手，赵廷弼嫁祸杀局开始反噬。",
                "reveal_status": "已揭示",
                "reveal_chapter": chapter,
            }
        ],
        "foreshadow_updates": [],
    }


def _next_event_id(state: dict) -> str:
    max_num = 0
    for key in (state.get("timeline") or {}).keys():
        if key.startswith("E") and key[1:].isdigit():
            max_num = max(max_num, int(key[1:]))
    return f"E{max_num + 1:03d}"


class LedgerSyncTestCase(unittest.TestCase):
    def _copy_repo_to_temp(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="daming_ledger_test_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        for sub in ("正文", "追踪", ".story"):
            shutil.copytree(REPO_ROOT / sub, tmp / sub)
        shutil.copy2(REPO_ROOT / "写作交接.md", tmp / "写作交接.md")
        return tmp

    def _load_state(self, root: Path) -> dict:
        return json.loads((root / "追踪" / "_tracking-state.json").read_text(encoding="utf-8"))

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT_PATH), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_live_repo_passes_validate(self) -> None:
        proc = self._run_cli("validate", "--repo-root", str(REPO_ROOT), "--json")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertTrue(report["ok"])
        s = report["summary"]
        expected = s["last_committed_chapter"]
        self.assertGreaterEqual(expected, 100)
        self.assertEqual(s["prose_chapters"], expected)
        self.assertEqual(s["chapter_logs"], expected)
        self.assertEqual(s["wordcount_records"], expected)
        self.assertEqual(s["handover_rows"], expected)
        self.assertEqual(s["unsynced_chapters"], 0)
        self.assertEqual(s["missing_wordcount_records"], 0)
        self.assertEqual(s["wordcount_mismatches"], 0)
        self.assertEqual(s["sha256_mismatches"], 0)

    def test_sample_delta_under_5kb_and_dry_run_preserves_disk(self) -> None:
        tmp = self._copy_repo_to_temp()
        state_obj = self._load_state(tmp)
        next_ch = state_obj["last_committed_chapter"] + 1
        next_rev = state_obj["state_revision"] + 1
        next_eid = _next_event_id(state_obj)
        title = "暗槽取证，逆局翻盘"

        prose_next = tmp / "正文" / f"第{next_ch:03d}章_{title}.md"
        prose_next.write_text(make_sample_prose(next_ch, title), encoding="utf-8")

        delta_path = tmp / ".story" / "pending" / f"第{next_ch:03d}章.json"
        delta_payload = json.dumps(
            make_sample_delta(next_ch, next_eid, title), ensure_ascii=False, indent=2
        )
        self.assertLess(len(delta_payload.encode("utf-8")), 5120)
        delta_path.write_text(delta_payload, encoding="utf-8")

        state_before = (tmp / "追踪" / "_tracking-state.json").read_text(
            encoding="utf-8"
        )
        handover_before = (tmp / "写作交接.md").read_text(encoding="utf-8")

        proc = self._run_cli("sync", "--repo-root", str(tmp), "--dry-run")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertIn(f"last_committed_chapter={next_ch}", proc.stdout)
        self.assertIn(f"state_revision={next_rev}", proc.stdout)

        # Verify dry-run made zero mutations on disk
        self.assertEqual(
            (tmp / "追踪" / "_tracking-state.json").read_text(encoding="utf-8"),
            state_before,
        )
        self.assertEqual(
            (tmp / "写作交接.md").read_text(encoding="utf-8"),
            handover_before,
        )
        self.assertTrue(delta_path.is_file())
        self.assertFalse((tmp / "追踪" / "逐章记录" / f"第{next_ch:03d}章.md").exists())

    def test_full_sync_commits_chapter_preserves_history_and_validates(self) -> None:
        tmp = self._copy_repo_to_temp()
        state_obj = self._load_state(tmp)
        next_ch = state_obj["last_committed_chapter"] + 1
        next_rev = state_obj["state_revision"] + 1
        next_eid = _next_event_id(state_obj)
        title = "暗槽取证，逆局翻盘"
        retire_candidate = next(
            name for name in sorted(state_obj["characters"].keys()) if name != "苏珩"
        )

        prose_next = tmp / "正文" / f"第{next_ch:03d}章_{title}.md"
        prose_next.write_text(make_sample_prose(next_ch, title), encoding="utf-8")

        delta_obj = make_sample_delta(next_ch, next_eid, title)
        delta_obj["retired_characters"] = [retire_candidate]
        delta_path = tmp / ".story" / "pending" / f"第{next_ch:03d}章.json"
        delta_path.write_text(
            json.dumps(delta_obj, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # Capture historical handover table rows before sync
        handover_before = (tmp / "写作交接.md").read_text(encoding="utf-8")
        table_idx = handover_before.index(ledger_sync.HANDOVER_TABLE_HEADING)
        historical_table_before = handover_before[table_idx:].rstrip("\r\n")

        proc = self._run_cli("sync", "--repo-root", str(tmp))
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)

        # 1. Verify _tracking-state.json preserves schema_version 4 & top-level keys
        state = self._load_state(tmp)
        self.assertEqual(state["schema_version"], 4)
        for key in ledger_sync.REQUIRED_TOP_LEVEL_KEYS:
            self.assertIn(key, state)
        self.assertEqual(state["last_committed_chapter"], next_ch)
        self.assertEqual(state["state_revision"], next_rev)
        self.assertIn(str(next_ch), state["wordcount_records"])
        self.assertIn(next_eid, state["timeline"])
        self.assertNotIn(retire_candidate, state["characters"])
        self.assertFalse((tmp / "追踪" / "角色状态" / f"{retire_candidate}.md").exists())

        # 2. Verify chapter log generated
        log_next = tmp / "追踪" / "逐章记录" / f"第{next_ch:03d}章.md"
        self.assertTrue(log_next.is_file())
        self.assertIn(f"# 第{next_ch:03d}章 · {title}", log_next.read_text(encoding="utf-8"))

        # 3. Verify 写作交接.md historical rows are untouched byte-for-byte
        handover_after = (tmp / "写作交接.md").read_text(encoding="utf-8")
        after_idx = handover_after.index(ledger_sync.HANDOVER_TABLE_HEADING)
        after_table = handover_after[after_idx:].rstrip("\r\n")
        self.assertTrue(
            after_table.startswith(historical_table_before + f"\n| 第{next_ch}章 |")
        )

        # 4. Verify delta archived
        self.assertFalse(delta_path.exists())
        self.assertTrue((tmp / ".story" / "archive" / f"第{next_ch:03d}章.json").is_file())

        # 5. Verify full parity validation passes at next_ch
        val = self._run_cli("validate", "--repo-root", str(tmp), "--json")
        self.assertEqual(val.returncode, 0, msg=val.stdout + val.stderr)
        report = json.loads(val.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["last_committed_chapter"], next_ch)
        self.assertEqual(report["summary"]["handover_rows"], next_ch)

    def test_validate_catches_truncated_handover_and_missing_wordcount(self) -> None:
        tmp = self._copy_repo_to_temp()
        # Simulate the exact 0-byte truncation failure
        (tmp / "写作交接.md").write_text("", encoding="utf-8")
        # Remove wordcount record for latest chapter
        state_path = tmp / "追踪" / "_tracking-state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        latest_key = str(state["last_committed_chapter"])
        del state["wordcount_records"][latest_key]
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

        val = self._run_cli("validate", "--repo-root", str(tmp), "--json")
        self.assertNotEqual(val.returncode, 0)
        report = json.loads(val.stdout)
        self.assertFalse(report["ok"])
        joined = "\n".join(report["errors"])
        self.assertIn("写作交接.md is empty", joined)
        self.assertIn("wordcount_records mismatch", joined)

    def test_sync_rejects_invalid_or_non_sequential_delta(self) -> None:
        tmp = self._copy_repo_to_temp()
        state_obj = self._load_state(tmp)
        non_seq_ch = state_obj["last_committed_chapter"] + 3
        bad_delta = make_sample_delta(non_seq_ch, _next_event_id(state_obj))
        delta_path = tmp / ".story" / "pending" / f"第{non_seq_ch:03d}章.json"
        delta_path.write_text(json.dumps(bad_delta, ensure_ascii=False), encoding="utf-8")

        proc = self._run_cli("sync", "--repo-root", str(tmp))
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
