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


SAMPLE_PROSE_93 = """# 第093章 弃车保帅，夹墙起银

景宁七年十一月初九日申时初，南京刑部大堂外的冷风卷着残叶掠过青石阶。

高禄盯着满地灰黑铅心，脸色惨白却仍咬牙推脱，声称皆是心腹总管高福私下欺瞒所为。

苏珩冷眼听完，抬手亮出天子虎符与乌金腰牌，命南京锦衣卫五百缇骑直扑守备府内库偏殿。

众人破开偏殿北墙双层夹壁，二十四万两真盐银与分赃真账册赫然在目，火折子离账册仅差半寸便被一箭钉死在梁柱上。
"""


def make_sample_delta_93() -> dict:
    return {
        "delta_version": 1,
        "chapter": 93,
        "title": "弃车保帅，夹墙起银",
        "story_time": "景宁七年十一月初九日申时初",
        "scene": "南京守备府内库偏殿",
        "summary": "高禄当堂嫁祸高福，苏珩率南京锦衣卫直扑守备府内库偏殿夹墙，抢在死士纵火前起出二十四万两真盐银与分赃真账册。",
        "next_chapter_commitment": "第94章清点真银真账，三司大堂终审定谳并在初十子时前解除十日死限。",
        "handover_row": {
            "facts": "十一月初九日申时初，高禄当堂嫁祸高福；苏珩率锦衣卫直扑守备府内库偏殿夹墙起出二十四万两真盐银与真账册。",
            "knowledge_boundary": "真银真账人赃俱获；高禄断尾彻底破产。",
            "foreshadow_hooks": "F014将于第95章回收；F015京城靠山与徽州线待续。",
        },
        "character_updates": {
            "苏珩": {
                "role_tier": "核心",
                "change_note": "识破高禄断尾后手，亲率锦衣卫于内库偏殿夹墙起出二十四万两真盐银与真账册",
                "location": "南京守备府内库偏殿",
                "state": "起获真银真账，胜局已定",
                "goal": "押解真银真账回三司大堂结案并在初十子时前解除十日死限",
            }
        },
        "timeline_events": [
            {
                "id": "E094",
                "story_time": "景宁七年十一月初九日申时初",
                "characters": ["苏珩", "周德海", "高禄"],
                "objective_fact": "苏珩截断高禄销赃后手，率南京锦衣卫从守备府内库偏殿夹墙起获二十四万两真盐银与分赃真账册。",
                "reader_knowledge": "读者已知真银真账已完好起获，高禄彻底无路可退。",
                "reveal_status": "已揭示",
                "reveal_chapter": 93,
            }
        ],
        "foreshadow_updates": [],
    }


class LedgerSyncTestCase(unittest.TestCase):
    def _copy_repo_to_temp(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="daming_ledger_test_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        for sub in ("正文", "追踪", ".story"):
            shutil.copytree(REPO_ROOT / sub, tmp / sub)
        shutil.copy2(REPO_ROOT / "写作交接.md", tmp / "写作交接.md")
        return tmp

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
        self.assertEqual(s["prose_chapters"], 92)
        self.assertEqual(s["last_committed_chapter"], 92)
        self.assertEqual(s["chapter_logs"], 92)
        self.assertEqual(s["wordcount_records"], 92)
        self.assertEqual(s["handover_rows"], 92)
        self.assertEqual(s["unsynced_chapters"], 0)
        self.assertEqual(s["missing_wordcount_records"], 0)
        self.assertEqual(s["wordcount_mismatches"], 0)
        self.assertEqual(s["sha256_mismatches"], 0)

    def test_sample_delta_under_5kb_and_dry_run_preserves_disk(self) -> None:
        tmp = self._copy_repo_to_temp()
        prose_93 = tmp / "正文" / "第093章_弃车保帅，夹墙起银.md"
        prose_93.write_text(SAMPLE_PROSE_93, encoding="utf-8")

        delta_path = tmp / ".story" / "pending" / "第093章.json"
        delta_payload = json.dumps(
            make_sample_delta_93(), ensure_ascii=False, indent=2
        )
        self.assertLess(len(delta_payload.encode("utf-8")), 5120)
        delta_path.write_text(delta_payload, encoding="utf-8")

        state_before = (tmp / "追踪" / "_tracking-state.json").read_text(
            encoding="utf-8"
        )
        handover_before = (tmp / "写作交接.md").read_text(encoding="utf-8")

        proc = self._run_cli("sync", "--repo-root", str(tmp), "--dry-run")
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertIn("last_committed_chapter=93", proc.stdout)
        self.assertIn("state_revision=181", proc.stdout)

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
        self.assertFalse((tmp / "追踪" / "逐章记录" / "第093章.md").exists())

    def test_full_sync_commits_chapter_preserves_history_and_validates(self) -> None:
        tmp = self._copy_repo_to_temp()
        prose_93 = tmp / "正文" / "第093章_弃车保帅，夹墙起银.md"
        prose_93.write_text(SAMPLE_PROSE_93, encoding="utf-8")

        delta_obj = make_sample_delta_93()
        delta_obj["retired_characters"] = ["陆秉谦"]
        delta_path = tmp / ".story" / "pending" / "第093章.json"
        delta_path.write_text(
            json.dumps(delta_obj, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # Capture historical handover table rows 1..92 before sync
        handover_before = (tmp / "写作交接.md").read_text(encoding="utf-8")
        table_idx = handover_before.index(ledger_sync.HANDOVER_TABLE_HEADING)
        historical_table_before = handover_before[table_idx:].rstrip("\r\n")

        proc = self._run_cli("sync", "--repo-root", str(tmp))
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)

        # 1. Verify _tracking-state.json preserves schema_version 4 & top-level keys
        state = json.loads(
            (tmp / "追踪" / "_tracking-state.json").read_text(encoding="utf-8")
        )
        self.assertEqual(state["schema_version"], 4)
        for key in ledger_sync.REQUIRED_TOP_LEVEL_KEYS:
            self.assertIn(key, state)
        self.assertEqual(state["last_committed_chapter"], 93)
        self.assertEqual(state["state_revision"], 181)
        self.assertIn("93", state["wordcount_records"])
        self.assertIn("E094", state["timeline"])
        self.assertNotIn("陆秉谦", state["characters"])
        self.assertFalse((tmp / "追踪" / "角色状态" / "陆秉谦.md").exists())

        # 2. Verify chapter log generated
        log_93 = tmp / "追踪" / "逐章记录" / "第093章.md"
        self.assertTrue(log_93.is_file())
        self.assertIn("# 第093章 · 弃车保帅，夹墙起银", log_93.read_text(encoding="utf-8"))

        # 3. Verify 写作交接.md historical rows 1..92 are untouched byte-for-byte
        handover_after = (tmp / "写作交接.md").read_text(encoding="utf-8")
        after_idx = handover_after.index(ledger_sync.HANDOVER_TABLE_HEADING)
        after_table = handover_after[after_idx:].rstrip("\r\n")
        self.assertTrue(after_table.startswith(historical_table_before + "\n| 第93章 |"))

        # 4. Verify delta archived
        self.assertFalse(delta_path.exists())
        self.assertTrue((tmp / ".story" / "archive" / "第093章.json").is_file())

        # 5. Verify full parity validation passes at chapter 93
        val = self._run_cli("validate", "--repo-root", str(tmp), "--json")
        self.assertEqual(val.returncode, 0, msg=val.stdout + val.stderr)
        report = json.loads(val.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["last_committed_chapter"], 93)
        self.assertEqual(report["summary"]["handover_rows"], 93)

    def test_validate_catches_truncated_handover_and_missing_wordcount(self) -> None:
        tmp = self._copy_repo_to_temp()
        # Simulate the exact 0-byte truncation failure
        (tmp / "写作交接.md").write_text("", encoding="utf-8")
        # Remove wordcount record for chapter 92
        state_path = tmp / "追踪" / "_tracking-state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        del state["wordcount_records"]["92"]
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
        bad_delta = make_sample_delta_93()
        bad_delta["chapter"] = 95
        delta_path = tmp / ".story" / "pending" / "第095章.json"
        delta_path.write_text(json.dumps(bad_delta, ensure_ascii=False), encoding="utf-8")

        proc = self._run_cli("sync", "--repo-root", str(tmp))
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
