from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from deploy_system.sync import sync_source_tree  # noqa: E402


class SyncIsolationTests(unittest.TestCase):
    def test_generated_directories_are_preserved_but_stale_source_files_are_removed(self) -> None:
        work = ROOT / "build" / "work"
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as name:
            root = Path(name)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            target.mkdir()
            (source / "main.dart").write_text("source", encoding="utf-8")
            (target / "main.dart").write_text("newer-but-stale", encoding="utf-8")
            (target / "stale.dart").write_text("stale", encoding="utf-8")
            generated = target / "build" / "locked.jar"
            generated.parent.mkdir()
            generated.write_text("generated", encoding="utf-8")
            sync_source_tree(source, target)
            self.assertTrue((target / "main.dart").is_file())
            self.assertEqual((target / "main.dart").read_text(encoding="utf-8"), "source")
            self.assertFalse((target / "stale.dart").exists())
            self.assertTrue(generated.is_file())


if __name__ == "__main__":
    unittest.main()
