from __future__ import annotations

import secrets
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from deploy_system.backups import _decrypt_file, _encrypt_file  # noqa: E402


class BackupCryptoTests(unittest.TestCase):
    def test_chunked_aes_gcm_round_trip_and_corruption_detection(self) -> None:
        work = ROOT / "build" / "work"
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as name:
            root = Path(name)
            source = root / "source.bin"
            encrypted = root / "encrypted.bin"
            restored = root / "restored.bin"
            source.write_bytes(secrets.token_bytes(1024 * 1024 + 137))
            key = secrets.token_bytes(32)
            _encrypt_file(source, encrypted, key)
            _decrypt_file(encrypted, restored, key)
            self.assertEqual(restored.read_bytes(), source.read_bytes())
            damaged = bytearray(encrypted.read_bytes())
            damaged[-10] ^= 0xFF
            encrypted.write_bytes(damaged)
            with self.assertRaisesRegex(SystemExit, "wrong key|damaged"):
                _decrypt_file(encrypted, restored, key)


if __name__ == "__main__":
    unittest.main()
