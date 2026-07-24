from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "flutter" / "apps" / "web"


class WebRuntimeCompositionTests(unittest.TestCase):
    def test_production_chat_uses_shared_state_machine_and_port(self) -> None:
        providers = (
            WEB / "lib" / "features" / "chat" / "presentation" / "chat_providers.dart"
        ).read_text(encoding="utf-8")
        outbox = (
            WEB / "lib" / "features" / "chat" / "data" / "outbox_provider.dart"
        ).read_text(encoding="utf-8")

        self.assertIn("shared.ChatNotifier", providers)
        self.assertIn("webOutboxPortProvider", providers)
        self.assertIn("WebOutboxPort", outbox)
        self.assertNotIn("MessageOutbox", outbox)

    def test_retired_web_chat_implementations_cannot_return(self) -> None:
        retired = [
            WEB
            / "lib"
            / "features"
            / "chat"
            / "presentation"
            / "chat_provider_with_outbox.dart",
            WEB / "lib" / "features" / "chat" / "data" / "message_outbox.dart",
            WEB / "lib" / "features" / "chat" / "presentation" / "chat_state.dart",
            WEB / "lib" / "features" / "chat" / "data" / "message_api.dart",
            WEB / "lib" / "features" / "chat" / "data" / "message_pipeline.dart",
            WEB / "lib" / "features" / "chat" / "data" / "message_config.dart",
            WEB / "lib" / "features" / "chat" / "data" / "file_api.dart",
            WEB
            / "lib"
            / "features"
            / "chat"
            / "presentation"
            / "widgets"
            / "message_input.dart",
        ]
        self.assertEqual([path for path in retired if path.exists()], [])

        forbidden = ("ChatNotifierWithOutbox", "MessageOutbox")
        offenders: list[str] = []
        for source_root in (WEB / "lib", WEB / "test"):
            for path in source_root.rglob("*.dart"):
                text = path.read_text(encoding="utf-8")
                if any(symbol in text for symbol in forbidden):
                    offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
