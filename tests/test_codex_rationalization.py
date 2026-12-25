"""Dedicated subscription transport. All process and login fixtures are synthetic."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import _llm  # noqa: E402


class CodexRationalization(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.profile = Path(folder.name)
        self.login = self.profile / "auth.json"
        self.login.write_text("{}")
        self.enterContext(mock.patch.dict(os.environ, CODEX_HOME=str(self.profile),
                                          OPENAI_API_KEY="unused", CODEX_THREAD_ID="unused",
                                          EDGE_HOME="unused", EDGE_NEO4J_PASSWORD="unused"))
        self.enterContext(mock.patch("shutil.which", side_effect=lambda name: f"/opt/{name}"))
        self.process = self.enterContext(mock.patch("subprocess.run", side_effect=self.answer))

    @staticmethod
    def answer(cmd, **options):
        Path(options["cwd"], "answer").write_text('{"summary":"no decision"}\n')
        return subprocess.CompletedProcess(cmd, 0)

    @staticmethod
    def complete():
        return _llm.CodexClient.rationalize_exec("synthetic conversation", "demo-model", 400)

    def test_only_login_and_runtime_are_mounted_and_prompt_goes_to_stdin(self):
        self.assertEqual(self.complete(), '{"summary":"no decision"}')
        cmd, options = self.process.call_args.args[0], self.process.call_args.kwargs
        self.assertEqual(cmd[0], "/opt/bwrap")
        self.assertEqual(cmd[cmd.index("--") + 1:][:2], ["/bin/codex", "exec"])
        self.assertEqual(cmd[cmd.index("-m") + 1], "demo-model")
        self.assertEqual(cmd[cmd.index("-s") + 1], "read-only")
        self.assertEqual(cmd[-1], "-")
        self.assertNotIn("synthetic conversation", " ".join(cmd))
        self.assertEqual(options["input"], "synthetic conversation")
        self.assertEqual(options["stderr"], subprocess.DEVNULL)
        self.assertEqual(options["stdout"], subprocess.DEVNULL)
        self.assertFalse({"OPENAI_API_KEY", "EDGE_HOME", "EDGE_NEO4J_PASSWORD",
                          "CODEX_THREAD_ID"}.intersection(options["env"]))
        self.assertNotIn(str(self.profile), cmd)
        self.assertNotIn("/", cmd)
        index = cmd.index(str(self.login))
        self.assertEqual(cmd[index-1], "--ro-bind")
        self.assertEqual(cmd[index+1], options["env"]["CODEX_HOME"] + "/auth.json")
        self.assertFalse(Path(options["cwd"]).exists())
        self.assertEqual(self.login.read_text(), "{}")
        for flag in ("--ephemeral", "--ignore-user-config", "--unshare-pid",
                     'forced_login_method="chatgpt"', 'web_search="disabled"'):
            self.assertIn(flag, cmd)
        disabled = {cmd[i+1] for i, arg in enumerate(cmd) if arg == "--disable"}
        self.assertTrue({"shell_tool", "apps", "plugins", "hooks", "multi_agent"} <= disabled)

    def test_missing_and_linked_logins_never_start_the_cli(self):
        self.login.unlink()
        with self.assertRaises(_llm.LLMTransportError):
            self.complete()
        target = self.profile / "elsewhere"
        target.write_text("{}")
        self.login.symlink_to(target)
        with self.assertRaises(_llm.LLMTransportError):
            self.complete()
        self.process.assert_not_called()

    def test_missing_executables_cannot_fall_back_to_general_codex(self):
        for missing in ("bwrap", "codex"):
            with self.subTest(missing=missing), mock.patch(
                    "shutil.which", side_effect=lambda name: None if name == missing else name):
                with self.assertRaises(_llm.LLMTransportError):
                    self.complete()
        self.process.assert_not_called()

    def test_transport_errors_hide_diagnostics_and_discard_output(self):
        private = "PRIVATE_TRANSCRIPT"
        for failure in (subprocess.CompletedProcess([], 1, private, private),
                        subprocess.CompletedProcess([], 0),  # no answer
                        FileNotFoundError(private), subprocess.TimeoutExpired(private, 600)):
            with self.subTest(failure=failure):
                self.process.side_effect = [failure]
                with self.assertRaises(_llm.LLMTransportError) as caught:
                    self.complete()
                self.assertNotIn(private, str(caught.exception))
                self.assertFalse(Path(self.process.call_args.kwargs["cwd"]).exists())

    def test_ordinary_codex_still_uses_the_existing_transport(self):
        self.assertIs(_llm.CodexClient().exec_fn, _llm._codex_exec)
        self.assertIsNot(_llm.CodexClient.rationalize_exec, _llm._codex_exec)

    def test_only_valid_attributed_output_can_checkpoint_and_replay_is_free(self):
        import eventlog
        import racionalizador

        turns = [{"role": "human", "text": "Compare times. No approval yet."},
                 {"role": "edge", "text": "I suggested Saturday morning."}]
        attribution = {"human_purpose": "Compare times", "human_turn_indexes": [0],
                       "edge_execution": "Suggested morning", "shared_outcome": "No approval",
                       "activity_relevant": True}
        assumptions = ["Morning is convenient"]
        log = self.profile / "events.jsonl"

        def answer(cmd, **options):
            self.assertEqual(json.loads(options["input"])["stage"], "session")
            for field in ("texto", "confirmaria", "refutaria"):
                self.assertIn(field, " ".join(cmd))
            Path(options["cwd"], "answer").write_text(json.dumps({
                "operacoes": ["library"], "stitch": {"attribution": attribution, "entidades": []},
                "epistemico": {"presuncoes": assumptions}, "organizacional": {"enderecos": []},
                "derived_events": [],
            }))
            return subprocess.CompletedProcess(cmd, 0)

        self.process.side_effect = answer
        client = _llm.CodexClient(exec_fn=_llm.CodexClient.rationalize_exec)

        def process():
            return racionalizador.rationalize(
                "library", turns, lambda prompt: _llm.complete(client, "demo", prompt), log,
                surface="codex")

        self.assertIn("presuncoes", process()["error"])
        assumptions[:] = [{"texto": "Morning is convenient", "confirmaria": "Positive poll",
                           "refutaria": "Negative poll"}]
        attribution["human_turn_indexes"] = [1]
        self.assertIn("human_turn_indexes", process()["error"])
        self.assertEqual(eventlog.read(log=log), [])
        attribution["human_turn_indexes"] = [0]
        process()
        self.assertEqual(eventlog.read(log=log)[0]["payload"]["epistemico"]["presuncoes"],
                         assumptions)
        before = log.read_bytes()
        self.assertEqual(process()["skipped_reason"], "already_rationalized")
        self.assertEqual(log.read_bytes(), before)
        self.assertEqual(self.process.call_count, 3)
