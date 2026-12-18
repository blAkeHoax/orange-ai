"""
test_stage5h_hardening_rpc.py - RPC-level unit tests for v2.1.4 hardening.
"""

import os
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

# Ensure paths
tauri_runtime_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "runtime"))
desktop_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "Orange AI Desktop"))
if tauri_runtime_dir not in sys.path:
    sys.path.insert(0, tauri_runtime_dir)
if desktop_dir not in sys.path:
    sys.path.insert(0, desktop_dir)

import runtime_adapter as ra
from tools.permissions import RiskLevel


class TestStage5HardeningRPC(unittest.TestCase):
    def test_confirmation_cancellation_on_new_session(self):
        conf_id = "test_conf_123"
        conf_event = threading.Event()
        container = {
            "decision": None,
            "event": conf_event,
            "params": {"action": "test"},
        }

        with ra._confirmations_lock:
            ra._pending_confirmations[conf_id] = container

        # Advance session
        res = ra.handle_chat_new_session({})
        self.assertTrue(res.get("success"))

        # Pending confirmation should be cleanly cancelled and event signaled
        self.assertEqual(container["decision"], "no")
        self.assertTrue(conf_event.is_set())
        with ra._confirmations_lock:
            self.assertNotIn(conf_id, ra._pending_confirmations)

    def test_web_search_and_fetch_url_risk_level(self):
        self.assertEqual(ra.get_tool_risk("web_search"), RiskLevel.SAFE)
        self.assertEqual(ra.get_tool_risk("fetch_url"), RiskLevel.SAFE)
        self.assertEqual(ra.get_tool_risk("google"), RiskLevel.SAFE)
        self.assertEqual(ra.get_tool_risk("read_url"), RiskLevel.SAFE)

    def test_web_search_and_url_query_routing(self):
        mock_client = MagicMock()
        mock_client.assist.return_value = {"reply": "Done"}

        # 1. Web search query auto-routing ("search the web for ...")
        with patch.object(ra.main, "api_client", mock_client):
            with patch("runtime_adapter.main.process_user_turn"):
                with patch("runtime_adapter._synthesize_safe_tool_response", return_value="Here is what I found"):
                    with patch("tools.registry.registry.execute", return_value={"ok": True, "results": [{"title": "Rust 2024", "url": "https://rust-lang.org", "snippet": "Edition 2024"}]}) as mock_exec:
                        res = ra.process_user_turn("search the web for latest Rust 2024 features")
                        self.assertIn("reply", res)
                        mock_exec.assert_called()
                        call_name = mock_exec.call_args[0][0]
                        self.assertEqual(call_name, "web_search")
                        self.assertEqual(mock_exec.call_args[1].get("query"), "latest Rust 2024 features")
                        self.assertTrue(res.get("tool_steps"))
                        self.assertEqual(res["tool_steps"][0]["tool"], "web_search")
                        self.assertIn("Live web search results have already been fetched", mock_client.assist.call_args[1]["message"])

        # 2. Natural phrasings: "run a web search about doomsday" & "search in the internet for ..."
        for prompt_text, expected_q in (
            ("run a web search about doomsday", "doomsday"),
            ("search in the internet for Python 3.13 release", "Python 3.13 release"),
            ("google Avengers Doomsday", "Avengers Doomsday"),
        ):
            mock_client.reset_mock()
            with patch.object(ra.main, "api_client", mock_client):
                with patch("runtime_adapter.main.process_user_turn"):
                    with patch("tools.registry.registry.execute", return_value={"ok": True, "results": [{"title": expected_q, "url": "https://example.com", "snippet": "Details"}]}) as mock_exec:
                        res = ra.process_user_turn(prompt_text)
                        self.assertEqual(mock_exec.call_args[0][0], "web_search")
                        self.assertEqual(mock_exec.call_args[1].get("query"), expected_q)
                        self.assertEqual(res["tool_steps"][0]["tool"], "web_search")

        # 3. Pure capability question does NOT hijack into web_search and SYSTEM_PROMPT confirms capability
        from brain.personality import SYSTEM_PROMPT
        self.assertIn("web_search", SYSTEM_PROMPT)
        self.assertIn("fetch_url", SYSTEM_PROMPT)
        self.assertIsNone(ra._detect_web_intent("can you search the internet?"))

        # 4. URL fetch auto-routing (any pasted http/https URL)
        with patch.object(ra.main, "api_client", mock_client):
            with patch("runtime_adapter.main.process_user_turn"):
                with patch("runtime_adapter._synthesize_safe_tool_response", return_value="Here is page summary"):
                    with patch("tools.registry.registry.execute", return_value={"ok": True, "title": "Test", "content": "Hello"}) as mock_exec:
                        res = ra.process_user_turn("summarize this page: https://example.com/blog")
                        self.assertIn("reply", res)
                        mock_exec.assert_called()
                        call_name = mock_exec.call_args[0][0]
                        self.assertEqual(call_name, "fetch_url")

        with patch.object(ra.main, "api_client", mock_client):
            with patch("runtime_adapter.main.process_user_turn"):
                with patch("tools.registry.registry.execute", return_value={"ok": True, "title": "Bare", "content": "Body"}) as mock_exec:
                    res = ra.process_user_turn("https://example.com/bare-url")
                    self.assertEqual(mock_exec.call_args[0][0], "fetch_url")
                    self.assertEqual(mock_exec.call_args[1].get("url"), "https://example.com/bare-url")

    def test_analyze_folder_risk_intent_and_routing(self):
        self.assertEqual(ra.get_tool_risk("analyze_folder"), RiskLevel.SAFE)

        # Intent detection on natural folder analysis phrasings (pure string parsing, no disk access)
        self.assertEqual(
            ra._detect_folder_analysis_intent(r"run a analysis of the folder D:\AlgoBot"),
            ("analyze_folder", {"path": r"D:\AlgoBot"}),
        )
        self.assertEqual(
            ra._detect_folder_analysis_intent(r"analyze D:\CreatorPulse"),
            ("analyze_folder", {"path": r"D:\CreatorPulse"}),
        )
        self.assertEqual(
            ra._detect_folder_analysis_intent(r'inspect folder "D:\Orange AI\Orange AI Desktop"'),
            ("analyze_folder", {"path": r"D:\Orange AI\Orange AI Desktop"}),
        )
        self.assertIsNone(ra._detect_folder_analysis_intent(r"delete folder D:\Temp\old"))

        mock_client = MagicMock()
        mock_client.assist.return_value = {"reply": "AlgoBot is a trading automation project."}
        fake_analysis = {
            "ok": True,
            "path": r"D:\AlgoBot",
            "name": "AlgoBot",
            "total_files": 12,
            "total_dirs": 3,
            "total_size_bytes": 4096,
            "skipped_noise_dirs": [".venv"],
            "tree": ["main.py", "README.md"],
            "tree_truncated": False,
            "stack": ["Python", "Git"],
            "key_files": {"README.md": "# AlgoBot"},
            "git": {"is_git": True, "status_short": "", "last_commit": "abc1234 init"},
        }
        with patch.object(ra.main, "api_client", mock_client):
            with patch("runtime_adapter.main.process_user_turn"):
                with patch("tools.registry.registry.execute", return_value=fake_analysis) as mock_exec:
                    res = ra.process_user_turn(r"run a analysis of the folder D:\AlgoBot")
                    self.assertEqual(mock_exec.call_args[0][0], "analyze_folder")
                    self.assertEqual(mock_exec.call_args[1].get("path"), r"D:\AlgoBot")
                    self.assertTrue(res.get("tool_steps"))
                    self.assertEqual(res["tool_steps"][0]["tool"], "analyze_folder")
                    self.assertIn("A read-only folder analysis has already been executed", mock_client.assist.call_args[1]["message"])

        from brain.personality import SYSTEM_PROMPT
        self.assertIn("analyze_folder", SYSTEM_PROMPT)
        self.assertIn("without Windows", SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
