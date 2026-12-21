#!/usr/bin/env python3
"""Unit tests for scripts/check_ledger_sync.py (read-only ledger sync gate)."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_ledger_sync as checker

REPO_ROOT = Path(__file__).resolve().parent.parent


class ParseSilverTests(unittest.TestCase):
    def test_chinese_numerals(self) -> None:
        self.assertEqual(checker.parse_silver_taels("实存现银约一百三十一两七钱"), 131.7)
        self.assertEqual(checker.parse_silver_taels("实存现银：**约一百四十一两七钱**"), 141.7)
        self.assertEqual(checker.parse_silver_taels("实存现银：一百两"), 100.0)
        self.assertEqual(checker.parse_silver_taels("实存现银：一百零五两三钱"), 105.3)
        self.assertEqual(checker.parse_silver_taels("实存现银：二十两零五钱"), 20.5)

    def test_arabic_numerals(self) -> None:
        self.assertEqual(checker.parse_silver_taels("实存现银：131.7两"), 131.7)
        self.assertEqual(checker.parse_silver_taels("现银 131两7钱"), 131.7)


class LedgerSyncGateTests(unittest.TestCase):
    def _make_temp_repo(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="ledger_sync_test_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        for rel in ("GEMINI.md", "写作交接.md"):
            shutil.copy2(REPO_ROOT / rel, tmp / rel)
        for rel_dir in ("正文", "追踪", ".story"):
            shutil.copytree(REPO_ROOT / rel_dir, tmp / rel_dir)
        return tmp

    def test_real_repo_passes(self) -> None:
        errors, summary = checker.run_checks(REPO_ROOT)
        self.assertEqual(errors, [])
        self.assertIsNotNone(summary["silver_taels"])
        self.assertGreaterEqual(summary["silver_taels"], 0.0)
        self.assertTrue(len(summary["active_foreshadows"]) >= 1)
        self.assertEqual(summary["prose_max_chapter"], summary["state_chapter"])

    def test_detects_lagging_tracking_state(self) -> None:
        tmp = self._make_temp_repo()
        state_path = tmp / "追踪" / "_tracking-state.json"
        data = json.loads(state_path.read_text(encoding="utf-8"))
        data["last_committed_chapter"] -= 1
        state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

        errors, _ = checker.run_checks(tmp)
        self.assertTrue(any("章号漂移" in e and "_tracking-state.json" in e for e in errors))

    def test_detects_empty_handover(self) -> None:
        tmp = self._make_temp_repo()
        (tmp / "写作交接.md").write_text("", encoding="utf-8")

        errors, _ = checker.run_checks(tmp)
        self.assertTrue(any("空文件" in e and "写作交接.md" in e for e in errors))

    def test_detects_unmerged_local_sync_memo(self) -> None:
        tmp = self._make_temp_repo()
        memo = tmp / ".story" / "第093章_本地同步备忘.md"
        memo.write_text("# 临时备忘\n", encoding="utf-8")

        errors, _ = checker.run_checks(tmp)
        self.assertTrue(any("未合入临时备忘" in e for e in errors))

    def test_detects_stale_txt_in_gemini(self) -> None:
        tmp = self._make_temp_repo()
        gemini = tmp / "GEMINI.md"
        text = gemini.read_text(encoding="utf-8").replace(".md", ".txt")
        gemini.write_text(text, encoding="utf-8")

        errors, _ = checker.run_checks(tmp)
        self.assertTrue(any("GEMINI.md" in e and ".txt" in e for e in errors))

    def test_detects_silver_mismatch(self) -> None:
        import re

        tmp = self._make_temp_repo()
        ho = tmp / "写作交接.md"
        text = re.sub(
            r"(实存现银：)[^\n]+",
            r"\g<1>**999.5两**",
            ho.read_text(encoding="utf-8"),
            count=1,
        )
        ho.write_text(text, encoding="utf-8")

        errors, _ = checker.run_checks(tmp)
        self.assertTrue(any("现银冲突" in e and "999.5" in e for e in errors))

    def test_detects_active_foreshadow_mismatch(self) -> None:
        tmp = self._make_temp_repo()
        _, summary = checker.run_checks(tmp)
        active_fid = summary["active_foreshadows"][0]
        ho = tmp / "写作交接.md"
        text = ho.read_text(encoding="utf-8").replace(f"    - **{active_fid}**", "    - **F999**", 1)
        ho.write_text(text, encoding="utf-8")

        errors, _ = checker.run_checks(tmp)
        self.assertTrue(any("伏笔冲突" in e and "写作交接.md" in e for e in errors))

    def test_detects_missing_chapter_record(self) -> None:
        tmp = self._make_temp_repo()
        records = sorted((tmp / "追踪" / "逐章记录").glob("第*章.md"))
        records[-1].unlink()

        errors, _ = checker.run_checks(tmp)
        self.assertTrue(any("逐章记录" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
