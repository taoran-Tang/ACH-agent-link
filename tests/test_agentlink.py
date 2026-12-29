from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import install as installer  # noqa: E402
from agentlink import __version__, cli, providers, runner, store  # noqa: E402
from agentlink.errors import LinkError  # noqa: E402

FAKE = Path(__file__).resolve().parent / "fake_cli.py"
warnings.filterwarnings("ignore", category=ResourceWarning)
CX_HELP = (
    "--sandbox --json --ephemeral --skip-git-repo-check "
    "--model --config --ignore-user-config"
)
AGY_HELP = (
    "--sandbox --mode --output-format --disable-slash-commands "
    "--input-format stream-json --effort --model --project --conversation "
    "--print-timeout --version"
)
LEGACY_AGY_HELP = "--sandbox --mode --output-format --disable-slash-commands --print"


def prompt_from_record(entry: dict) -> str:
    stdin = entry.get("stdin", "")
    if entry["target"] == "agy" and stdin.strip().startswith("{"):
        payload = json.loads(stdin)
        return payload["message"]["content"][0]["text"]
    if stdin:
        return stdin
    return " ".join(entry["args"])


class LinkTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.actual_locate = providers.locate
        self.temp = tempfile.TemporaryDirectory(prefix="ach-link-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.workspace = self.root / "project"
        self.workspace.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.state_home = self.root / "state"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.fake_codex = self._make_fake("codex")
        self.fake_agy = self._make_fake("agy")
        self.record = self.root / "calls.jsonl"
        self.original_cwd = Path.cwd()
        os.chdir(self.workspace)
        self.addCleanup(os.chdir, self.original_cwd)
        env_patcher = patch.dict(
            os.environ,
            {
                "ACH_LINK_HOME": str(self.state_home),
                "ACH_LINK_CODEX": "",
                "ACH_LINK_AGY": "",
                "FAKE_AGENT_RECORD": str(self.record),
            },
        )
        env_patcher.start()
        self.addCleanup(env_patcher.stop)
        for name in (
            "ACH_LINK_CHILD",
            "ACH_LINK_INDEX",
            "FAKE_AGENT_SCENARIO",
            "FAKE_AGENT_LEGACY",
            "FAKE_AGENT_SESSION",
            "FAKE_AGENT_ANSWER",
        ):
            os.environ.pop(name, None)
        home_patcher = patch.object(Path, "home", return_value=self.home)
        home_patcher.start()
        self.addCleanup(home_patcher.stop)
        ws_patcher = patch.object(store, "workspace_root", return_value=self.workspace)
        ws_patcher.start()
        self.addCleanup(ws_patcher.stop)
        locate_patcher = patch.object(providers, "locate", side_effect=self._fake_locate)
        locate_patcher.start()
        self.addCleanup(locate_patcher.stop)
        self.worker_entry = self.root / "worker_entry.py"
        self.worker_entry.write_text(
            "import os\n"
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from unittest.mock import patch\n"
            "from agentlink import cli, providers\n"
            f"FAKE_DIR = {str(self.bin)!r}\n"
            "def locate(target):\n"
            "    return [sys.executable, os.path.join(FAKE_DIR, target)]\n"
            "with patch.object(providers, 'locate', side_effect=locate):\n"
            "    raise SystemExit(cli.main(sys.argv[1:]))\n",
            encoding="utf-8",
        )

    def _make_fake(self, name: str) -> Path:
        target = self.bin / name
        shutil.copyfile(FAKE, target)
        target.chmod(0o700)
        return target

    def _fake_locate(self, target: str) -> list[str]:
        if target == "codex":
            return [sys.executable, str(self.fake_codex)]
        if target == "agy":
            return [sys.executable, str(self.fake_agy)]
        raise LinkError("Unknown provider target")

    def run_cli(self, args: list[str], stdin: bytes | None = None):
        output = io.StringIO()
        old_stdin = sys.stdin
        if stdin is not None:
            sys.stdin = cli._PipeInput(stdin)
        try:
            with warnings.catch_warnings(), contextlib.redirect_stdout(output):
                warnings.simplefilter("ignore", ResourceWarning)
                code = cli.main(args)
        finally:
            sys.stdin = old_stdin
        raw = output.getvalue().strip()
        payload = json.loads(raw.splitlines()[-1]) if raw else None
        return code, payload, raw

    def recorded(self) -> list[dict]:
        if not self.record.exists():
            return []
        lines = self.record.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def task_calls(self, target: str | None = None) -> list[dict]:
        calls = []
        for entry in self.recorded():
            if entry["target"] == "codex":
                actual = bool(entry["args"]) and entry["args"][0] == "exec" and "--help" not in entry["args"]
            else:
                actual = (
                    "--help" not in entry["args"]
                    and "--version" not in entry["args"]
                    and not (entry["args"] and entry["args"][0] == "models")
                )
            if actual and (target is None or entry["target"] == target):
                calls.append(entry)
        return calls

    def _make_index(self, rows: list[tuple]) -> Path:
        index = self.root / "index.db"
        connection = sqlite3.connect(index)
        connection.execute(
            "CREATE TABLE conversation_summaries ("
            "conversation_id TEXT, status TEXT, step_count INTEGER, "
            "last_modified_time INTEGER, not_fully_idle INTEGER, killed INTEGER, "
            "project_id TEXT, title TEXT)"
        )
        connection.executemany(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows
        )
        connection.commit()
        connection.close()
        return index


class DiscoveryTests(LinkTestCase):
    def test_known_dirs_include_macos_locations(self) -> None:
        with patch.object(providers, "IS_WINDOWS", False):
            dirs = providers._known_dirs("codex")
            agy_dirs = providers._known_dirs("agy")
        self.assertIn(self.home / ".gemini" / "bin", dirs)
        self.assertIn(Path("/Applications/ChatGPT.app") / providers.CODEX_BUNDLE_SUBDIR, dirs)
        self.assertIn(
            self.home / "Applications" / "Codex.app" / providers.CODEX_BUNDLE_SUBDIR, dirs
        )
        self.assertNotIn(
            self.home / "Applications" / "Codex.app" / providers.CODEX_BUNDLE_SUBDIR, agy_dirs
        )

    def test_find_executable_prefers_path_and_skips_cwd(self) -> None:
        on_path = self.root / "onpath"
        known = self.root / "known"
        on_path.mkdir()
        known.mkdir()
        for folder in (on_path, known, self.workspace):
            candidate = folder / "agy"
            candidate.write_bytes(b"#!/bin/sh\n")
            candidate.chmod(0o700)
        with (
            patch.object(providers, "IS_WINDOWS", False),
            patch.object(providers, "_known_dirs", return_value=[known]),
            patch.dict(os.environ, {"PATH": str(self.workspace)}),
        ):
            found = providers.find_executable("agy", "agy")
        self.assertEqual(found, known / "agy")
        with (
            patch.object(providers, "IS_WINDOWS", False),
            patch.object(providers, "_known_dirs", return_value=[known]),
            patch.dict(os.environ, {"PATH": str(on_path)}),
        ):
            found = providers.find_executable("agy", "agy")
        self.assertEqual(found, on_path / "agy")

    def test_find_executable_discovers_known_locations(self) -> None:
        gemini_bin = self.home / ".gemini" / "bin"
        app_bin = self.home / "Applications" / "ChatGPT.app" / providers.CODEX_BUNDLE_SUBDIR
        for path in (gemini_bin / "agy", app_bin / "codex"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"#!/bin/sh\n")
            path.chmod(0o700)
        with (
            patch.object(providers, "IS_WINDOWS", False),
            patch.object(providers, "_known_dirs", return_value=[gemini_bin, app_bin]),
            patch.dict(os.environ, {"PATH": ""}),
        ):
            self.assertEqual(providers.find_executable("agy", "agy"), gemini_bin / "agy")
            self.assertEqual(providers.find_executable("codex", "codex"), app_bin / "codex")

    def test_nvm_bin_dirs_sorted_numerically_newest_first(self) -> None:
        root = self.home / ".nvm" / "versions" / "node"
        for version in ("v18.20.4", "v22.11.0", "v9.9.9", "not-a-version"):
            (root / version).mkdir(parents=True)
        self.assertEqual(
            providers.nvm_bin_dirs(),
            [
                root / "v22.11.0" / "bin",
                root / "v18.20.4" / "bin",
                root / "v9.9.9" / "bin",
                root / "not-a-version" / "bin",
            ],
        )

    def test_node_shim_uses_sibling_node_then_path_node(self) -> None:
        shim_dir = self.root / "shim"
        shim_dir.mkdir()
        shim = shim_dir / "codex"
        shim.write_bytes(b"#!/usr/bin/env node\n")
        shim.chmod(0o700)
        sibling = shim_dir / "node"
        sibling.write_bytes(b"#!/bin/sh\n")
        sibling.chmod(0o700)
        with (
            patch.object(providers, "IS_WINDOWS", False),
            patch.dict(os.environ, {"ACH_LINK_CODEX": str(shim)}),
        ):
            self.assertEqual(self.actual_locate("codex"), [str(sibling), str(shim)])
        sibling.unlink()
        path_node = self.bin / "node"
        path_node.write_bytes(b"#!/bin/sh\n")
        path_node.chmod(0o700)
        with (
            patch.object(providers, "IS_WINDOWS", False),
            patch.object(providers, "_known_dirs", return_value=[]),
            patch.dict(
                os.environ,
                {"ACH_LINK_CODEX": str(shim), "PATH": str(self.bin)},
            ),
        ):
            self.assertEqual(self.actual_locate("codex"), [str(path_node), str(shim)])

    def test_shell_wrapper_is_not_treated_as_node_shim(self) -> None:
        wrapper = self.root / "codex-wrapper"
        wrapper.write_bytes(b"#!/bin/sh\nexec codex \"$@\"\n")
        wrapper.chmod(0o700)
        with (
            patch.object(providers, "IS_WINDOWS", False),
            patch.dict(os.environ, {"ACH_LINK_CODEX": str(wrapper)}),
        ):
            self.assertEqual(self.actual_locate("codex"), [str(wrapper)])

    def test_explicit_path_must_be_absolute_and_exist(self) -> None:
        with patch.dict(os.environ, {"ACH_LINK_AGY": "relative/agy"}):
            with self.assertRaises(LinkError):
                self.actual_locate("agy")
        missing = self.root / "missing-agy"
        with patch.dict(os.environ, {"ACH_LINK_AGY": str(missing)}):
            with self.assertRaises(LinkError):
                self.actual_locate("agy")

    def test_windows_npm_layout_invokes_node_directly(self) -> None:
        npm_dir = self.root / "npm"
        npm_dir.mkdir()
        cmd = npm_dir / "codex.cmd"
        cmd.write_text("@echo off\n", encoding="utf-8")
        cmd.chmod(0o700)
        node_exe = npm_dir / "node.exe"
        node_exe.write_bytes(b"fake node")
        node_exe.chmod(0o700)
        script = npm_dir / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
        script.parent.mkdir(parents=True)
        script.write_text("// fake", encoding="utf-8")
        with (
            patch.object(providers, "IS_WINDOWS", True),
            patch.object(providers, "_known_dirs", return_value=[]),
            patch.dict(
                os.environ,
                {"ACH_LINK_CODEX": "", "PATH": str(npm_dir)},
            ),
        ):
            self.assertEqual(self.actual_locate("codex"), [str(node_exe), str(script)])

    def test_child_env_prepends_dirs_and_strips_host_variables(self) -> None:
        base_path = str(self.root / "base-bin")
        with patch.dict(
            os.environ,
            {
                "PATH": base_path,
                "CODEX_THREAD_ID": "thread",
                "ANTIGRAVITY_LS_CSRF_TOKEN": "token",
            },
        ):
            env = providers.child_env([str(self.bin / "codex")])
        self.assertEqual(env["PATH"], str(self.bin) + os.pathsep + base_path)
        self.assertEqual(env["ACH_LINK_CHILD"], "1")
        self.assertNotIn("CODEX_THREAD_ID", env)
        self.assertNotIn("ANTIGRAVITY_LS_CSRF_TOKEN", env)


class ProviderTests(LinkTestCase):
    def test_check_capabilities_transports_and_missing_flags(self) -> None:
        codex_info = providers.check_capabilities("codex", CX_HELP)
        self.assertEqual(codex_info["transport"], "stdin")
        self.assertIn("--json", codex_info["flags"])
        agy_info = providers.check_capabilities("agy", AGY_HELP)
        self.assertEqual(agy_info["transport"], "stream-json")
        legacy_info = providers.check_capabilities("agy", LEGACY_AGY_HELP)
        self.assertEqual(legacy_info["transport"], "argv-opt-in")
        with self.assertRaises(LinkError):
            providers.check_capabilities("codex", "--sandbox --json")
        with self.assertRaises(LinkError):
            providers.check_capabilities("agy", "--sandbox --mode --output-format")

    def test_probe_and_describe_with_fake_cli(self) -> None:
        codex = providers.describe("codex", self.workspace)
        self.assertTrue(codex["ready"])
        self.assertEqual(codex["version"], "9.9.9")
        self.assertEqual(codex["transport"], "stdin")
        self.assertTrue(codex["model"])
        self.assertTrue(codex["effort"])
        agy = providers.describe("agy", self.workspace)
        self.assertTrue(agy["ready"])
        self.assertEqual(agy["version"], "1.2.3")
        self.assertEqual(agy["transport"], "stream-json")
        self.assertTrue(agy["resume"])
        self.assertTrue(agy["project"])

    def test_list_models_parses_agy_output_and_handles_codex(self) -> None:
        agy = providers.list_models("agy", self.workspace)
        self.assertTrue(agy["available"])
        self.assertEqual([model["id"] for model in agy["models"]], ["model-a", "model-b"])
        self.assertEqual(agy["models"][0]["label"], "Model A")
        codex = providers.list_models("codex", self.workspace)
        self.assertTrue(codex["available"])
        self.assertEqual(codex["models"], [])
        with patch.object(providers, "locate", side_effect=LinkError("missing")):
            unavailable = providers.list_models("agy", self.workspace)
        self.assertFalse(unavailable["available"])
        self.assertEqual(unavailable["error"], "missing")

    def test_build_codex_command_read_only_and_edit(self) -> None:
        info = providers.check_capabilities("codex", CX_HELP)
        request = {
            "to": "codex",
            "text": "do it",
            "role": "review",
            "model": "gpt-x",
            "effort": "high",
            "edit": False,
            "timeout": 60,
        }
        command, payload = providers.build_command("codex", request, ["/opt/codex"], info)
        self.assertEqual(command[0], "/opt/codex")
        self.assertIn("exec", command)
        sandbox_index = command.index("--sandbox")
        self.assertEqual(command[sandbox_index + 1], "read-only")
        self.assertIn("--ignore-user-config", command)
        self.assertEqual(command[command.index("--model") + 1], "gpt-x")
        self.assertIn("model_reasoning_effort=high", command)
        self.assertEqual(command[-1], "-")
        prompt = payload.decode("utf-8")
        self.assertIn("APPROVE", prompt)
        self.assertIn("NEEDS_CHANGES", prompt)
        self.assertIn("Do not delegate", prompt)
        self.assertIn("do it", prompt)
        request["role"] = "execute"
        request["edit"] = True
        command, payload = providers.build_command("codex", request, ["/opt/codex"], info)
        sandbox_index = command.index("--sandbox")
        self.assertEqual(command[sandbox_index + 1], "workspace-write")
        self.assertIn("Changed files", payload.decode("utf-8"))

    def test_build_agy_stream_json_command(self) -> None:
        info = providers.check_capabilities("agy", AGY_HELP)
        request = {
            "to": "agy",
            "text": "implement it",
            "role": "execute",
            "edit": True,
            "model": "model-a",
            "effort": "medium",
            "timeout": 45,
        }
        command, payload = providers.build_command("agy", request, ["/opt/agy"], info)
        self.assertIn("--sandbox", command)
        self.assertEqual(command[command.index("--mode") + 1], "accept-edits")
        self.assertEqual(command[command.index("--model") + 1], "model-a")
        self.assertEqual(command[command.index("--effort") + 1], "medium")
        self.assertEqual(command[command.index("--print-timeout") + 1], "45s")
        self.assertEqual(command[-2:], ["--output-format", "stream-json"])
        self.assertIn("--input-format", command)
        event = json.loads(payload.decode("utf-8"))
        prompt = event["message"]["content"][0]["text"]
        self.assertIn("implement it", prompt)
        self.assertIn("Scoped execution task", prompt)
        request.update({"edit": False, "role": "ask", "session": "conv_1", "project": "proj_1"})
        command, _ = providers.build_command("agy", request, ["/opt/agy"], info)
        self.assertEqual(command[command.index("--mode") + 1], "plan")
        self.assertEqual(command[command.index("--conversation") + 1], "conv_1")
        self.assertEqual(command[command.index("--project") + 1], "proj_1")

    def test_legacy_agy_requires_explicit_allow_argv(self) -> None:
        info = providers.check_capabilities("agy", LEGACY_AGY_HELP)
        request = {"to": "agy", "text": "hello", "role": "ask", "edit": False, "timeout": 30}
        with self.assertRaises(LinkError):
            providers.build_command("agy", request, ["/opt/agy"], info)
        request["allow_argv"] = True
        command, payload = providers.build_command("agy", request, ["/opt/agy"], info)
        self.assertEqual(payload, b"")
        self.assertEqual(command[-4:-1], ["--output-format", "json", "--print"])
        self.assertIn("hello", command[-1])

    def test_build_command_rejects_unsupported_model_flag(self) -> None:
        info = providers.check_capabilities("codex", "--sandbox --json --ephemeral --skip-git-repo-check")
        request = {
            "to": "codex",
            "text": "hi",
            "role": "ask",
            "model": "gpt-x",
            "edit": False,
            "timeout": 30,
        }
        with self.assertRaises(LinkError):
            providers.build_command("codex", request, ["/opt/codex"], info)

    def test_parse_codex_response(self) -> None:
        raw = (
            '{"type":"item.completed","item":{"type":"agent_message","text":"first"}}\n'
            '{"type":"item.completed","item":{"type":"agent_message","text":"final"}}\n'
            '{"type":"turn.completed","usage":{}}\n'
        ).encode()
        self.assertEqual(providers.parse_response("codex", raw), ("final", None))
        with self.assertRaises(LinkError):
            providers.parse_response("codex", b'{"type":"item.completed","item":{"type":"agent_message","text":"x"}}\n')
        with self.assertRaises(LinkError):
            providers.parse_response(
                "codex",
                b'{"type":"turn.failed"}\n{"type":"turn.completed"}\n',
            )
        with self.assertRaises(LinkError):
            providers.parse_response("codex", b'{"type":"turn.completed"}\n')
        with self.assertRaises(LinkError):
            providers.parse_response("codex", b"not-json")

    def test_parse_agy_response(self) -> None:
        stream = (
            '{"event":"assistant","text":"working"}\n'
            '{"event":"result","result":{"status":"SUCCESS","response":"done","conversation_id":"conv_1"}}\n'
        ).encode()
        self.assertEqual(providers.parse_response("agy", stream), ("done", "conv_1"))
        single = b'{"status":"SUCCESS","response":"done","conversation_id":"conv_2"}'
        self.assertEqual(providers.parse_response("agy", single), ("done", "conv_2"))
        for raw in (
            b'{"event":"result","result":{"status":"ERROR","response":"x","conversation_id":"conv_1"}}\n',
            b'{"event":"result","result":{"status":"SUCCESS","response":"  ","conversation_id":"conv_1"}}\n',
            b'{"event":"result","result":{"status":"SUCCESS","response":"x","conversation_id":"bad id"}}\n',
            b'{"event":"result","result":{"status":"SUCCESS","response":"x","conversation_id":"conv_1"}}\n{"event":"other"}\n',
            b"",
        ):
            with self.assertRaises(LinkError):
                providers.parse_response("agy", raw)

    def test_classify_failure(self) -> None:
        self.assertEqual(providers.classify_failure(b"Quota exceeded"), "QUOTA")
        self.assertEqual(providers.classify_failure(b"permission denied"), "PERMISSION")
        self.assertEqual(providers.classify_failure(b"unknown flag --x"), "INCOMPATIBLE_CLI")
        self.assertEqual(providers.classify_failure(b"plain crash"), "")


class StoreTests(LinkTestCase):
    def base_request(self, **overrides):
        request = {"to": "codex", "text": "hello", "role": "ask", "edit": False, "timeout": 60}
        request.update(overrides)
        return request

    def test_validate_request_rules(self) -> None:
        runner.validate_request(self.base_request())
        self.assertEqual(runner.validate_request(self.base_request(text="你好😀")), None)
        with patch.dict(os.environ, {"ACH_LINK_CHILD": "1"}):
            with self.assertRaises(LinkError):
                runner.validate_request(self.base_request())
        for bad_text in ("", "   ", "a\0b", "a" * 20001):
            with self.assertRaises(LinkError):
                runner.validate_request(self.base_request(text=bad_text))
        for bad_timeout in (4, 3601, True):
            with self.assertRaises(LinkError):
                runner.validate_request(self.base_request(timeout=bad_timeout))
        with self.assertRaises(LinkError):
            runner.validate_request(self.base_request(role="invalid"))
        with self.assertRaises(LinkError):
            runner.validate_request(self.base_request(role="review", edit=True))
        with self.assertRaises(LinkError):
            runner.validate_request(self.base_request(edit=True))
        with self.assertRaises(LinkError):
            runner.validate_request(self.base_request(model="-bad"))
        with self.assertRaises(LinkError):
            runner.validate_request(self.base_request(effort="extreme"))
        with self.assertRaises(LinkError):
            runner.validate_request(self.base_request(session="conv_1"))
        with self.assertRaises(LinkError):
            runner.validate_request(
                self.base_request(to="agy", session="conv_1", cwd=".")
            )
        with self.assertRaises(LinkError):
            runner.validate_request(
                self.base_request(to="agy", session="invalid id")
            )
        runner.validate_request(
            self.base_request(to="agy", session="conv_1", project="proj_1")
        )
        outside = self.root / "outside"
        outside.mkdir(exist_ok=True)
        with self.assertRaises(LinkError):
            runner.validate_request(self.base_request(cwd="../outside"))
        (self.workspace / ".agents").mkdir()
        with self.assertRaises(LinkError):
            runner.validate_request(self.base_request(cwd=".agents"))
        source = self.workspace / "src"
        source.mkdir()
        runner.validate_request(self.base_request(cwd="src"))

    def test_private_dir_atomic_json_and_job_state(self) -> None:
        private = self.state_home / "private"
        store.ensure_private_dir(private)
        if os.name != "nt":
            self.assertEqual(private.stat().st_mode & 0o077, 0)
        path = private / "data.json"
        store.write_json(path, {"value": 1})
        self.assertEqual(store.read_json(path), {"value": 1})
        folder = store.create_job_dir()
        self.assertRegex(folder.name, r"^[0-9a-f]{12}$")
        meta = {"id": folder.name, "to": "codex", "status": "running", "edit": False}
        store.save_state(folder, meta)
        self.assertEqual(store.job_dir(folder.name), folder)
        old = time.time() - 120
        os.utime(folder / "state.json", (old, old))
        self.assertEqual(store.read_state(folder)["status"], "interrupted")
        store.save_answer(folder, "answer")
        meta.update(status="done")
        store.save_state(folder, meta)
        shown = store.show_job(folder)
        self.assertEqual(shown["answer"], "answer")
        with self.assertRaises(LinkError):
            store.job_dir("not-an-id")

    @unittest.skipIf(os.name == "nt", "symlink semantics differ on Windows")
    def test_symlinks_are_rejected(self) -> None:
        target = self.state_home / "real"
        target.mkdir(parents=True)
        link = self.state_home / "link"
        link.symlink_to(target, target_is_directory=True)
        with self.assertRaises(LinkError):
            store.ensure_private_dir(link)
        file_target = target / "state.json"
        store.write_json(file_target, {"ok": True})
        file_link = target / "linked.json"
        file_link.symlink_to(file_target)
        with self.assertRaises(LinkError):
            store.read_json(file_link)
        with self.assertRaises(LinkError):
            store.write_json(file_link, {"ok": False})

    def test_mail_leave_inbox_seen(self) -> None:
        with self.assertRaises(LinkError):
            store.mail_command("leave", "   ")
        with self.assertRaises(LinkError):
            store.mail_command("leave", "x" * 6001)
        first = store.mail_command("leave", "hello")
        self.assertRegex(first["id"], r"^[0-9a-f]{12}$")
        second = store.mail_command("leave", "world")
        inbox = store.mail_command("inbox")
        self.assertEqual({item["id"] for item in inbox}, {first["id"], second["id"]})
        self.assertEqual(store.mail_command("seen", "", first["id"])["status"], "seen")
        remaining = store.mail_command("inbox")
        self.assertEqual([item["id"] for item in remaining], [second["id"]])
        with self.assertRaises(LinkError):
            store.mail_command("seen", "", "deadbeefdead")
        self.assertEqual(store.mail_command("inbox")[0]["id"], second["id"])

    @unittest.skipIf(os.name == "nt", "advisory flock semantics differ on Windows")
    def test_exclusive_lock_rejects_concurrent_holder(self) -> None:
        with store.exclusive_lock("workspace-edit"):
            with self.assertRaises(LinkError):
                with store.exclusive_lock("workspace-edit"):
                    pass
            with store.exclusive_lock("session:conv_1"):
                pass

    def test_desktop_rows_and_resume_validation(self) -> None:
        index = self._make_index(
            [
                (
                    "conv_1",
                    "CASCADE_RUN_STATUS_IDLE",
                    3,
                    100,
                    0,
                    0,
                    "proj-1",
                    "First Title",
                ),
                (
                    "conv_2",
                    "CASCADE_RUN_STATUS_RUNNING",
                    1,
                    50,
                    1,
                    0,
                    "proj-2",
                    "Second",
                ),
                (
                    "conv_3",
                    "CASCADE_RUN_STATUS_IDLE",
                    1,
                    25,
                    0,
                    0,
                    "default-cli-project",
                    "Third",
                ),
            ]
        )
        with patch.dict(os.environ, {"ACH_LINK_INDEX": str(index)}):
            rows = store.desktop_rows()
            self.assertEqual([row["conversation_id"] for row in rows], ["conv_1", "conv_2", "conv_3"])
            self.assertNotIn("title", rows[0])
            titled = store.desktop_rows(include_titles=True, limit=1)
            self.assertEqual(titled[0]["title"], "First Title")
            self.assertEqual(len(store.desktop_rows(session_id="conv_1")), 1)
            folder = store.create_job_dir()
            store.save_state(
                folder,
                {"id": folder.name, "to": "agy", "session": "conv_1", "status": "running"},
            )
            busy = store.desktop_rows(session_id="conv_1")[0]
            self.assertEqual(busy["status"], "BRIDGE_BUSY")
            self.assertEqual(busy["active_jobs"], [folder.name])
            with self.assertRaises(LinkError):
                store.resume_session("conv_1", "proj-1", "other-job")
            store.save_state(
                folder,
                {"id": folder.name, "to": "agy", "session": "conv_1", "status": "done"},
            )
            self.assertEqual(store.resume_session("conv_1", None, "other-job"), "proj-1")
            with self.assertRaises(LinkError):
                store.resume_session("conv_1", "wrong", "other-job")
            self.assertEqual(store.resume_session("conv_1", "proj-1", "other-job"), "proj-1")
            with self.assertRaises(LinkError):
                store.resume_session("conv_2", "proj-2", "other-job")
            self.assertIsNone(store.resume_session("conv_3", "default-cli-project", "other-job"))
            with self.assertRaises(LinkError):
                store.resume_session("unknown_conv", "proj-1", "other-job")
        with patch.dict(os.environ, {"ACH_LINK_INDEX": str(self.root / "missing.db")}):
            with self.assertRaises(LinkError):
                store.desktop_rows()
        broken = self.root / "broken.db"
        connection = sqlite3.connect(broken)
        connection.execute("CREATE TABLE other (id TEXT)")
        connection.commit()
        connection.close()
        with patch.dict(os.environ, {"ACH_LINK_INDEX": str(broken)}):
            with self.assertRaises(LinkError):
                store.desktop_rows()


class RunnerCliTests(LinkTestCase):
    def test_doctor_and_models_commands(self) -> None:
        code, report, _ = self.run_cli(["doctor"])
        self.assertEqual(code, 0)
        self.assertEqual(report["name"], "ACH-agent-link")
        self.assertEqual(report["version"], __version__)
        self.assertTrue(report["providers"]["codex"]["ready"])
        self.assertEqual(report["providers"]["codex"]["version"], "9.9.9")
        self.assertTrue(report["providers"]["agy"]["ready"])
        self.assertEqual(report["providers"]["agy"]["version"], "1.2.3")
        self.assertIn("desktop", report)
        code, agy_models, _ = self.run_cli(["models", "agy"])
        self.assertEqual(code, 0)
        self.assertEqual([item["id"] for item in agy_models["models"]], ["model-a", "model-b"])
        code, both, _ = self.run_cli(["models"])
        self.assertEqual(code, 0)
        self.assertEqual(set(both), {"codex", "agy"})
        self.assertTrue(both["codex"]["available"])

    def test_ask_codex_foreground(self) -> None:
        code, payload, _ = self.run_cli(["ask", "codex", "hello"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "done")
        self.assertEqual(payload["answer"], "OK:codex")
        self.assertRegex(payload["id"], r"^[0-9a-f]{12}$")
        calls = self.task_calls("codex")
        self.assertEqual(len(calls), 1)
        args = calls[0]["args"]
        for flag in ("--sandbox", "--json", "--ephemeral", "--skip-git-repo-check"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        prompt = prompt_from_record(calls[0])
        self.assertIn("Read-only task", prompt)
        self.assertIn("hello", prompt)

    def test_ask_agy_foreground_from_stdin(self) -> None:
        code, payload, _ = self.run_cli(["ask", "agy"], stdin=b"hello from stdin")
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "done")
        self.assertEqual(payload["answer"], "OK:agy")
        self.assertEqual(payload["session"], "conv_123")
        calls = self.task_calls("agy")
        self.assertEqual(len(calls), 1)
        args = calls[0]["args"]
        self.assertIn("--input-format", args)
        self.assertIn("--output-format", args)
        self.assertEqual(args[args.index("--mode") + 1], "plan")
        self.assertIn("hello from stdin", prompt_from_record(calls[0]))

    def test_review_is_read_only_and_rejects_edit(self) -> None:
        code, payload, _ = self.run_cli(["ask", "codex", "review this", "--role", "review"])
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "done")
        calls = self.task_calls("codex")
        args = calls[-1]["args"]
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        prompt = prompt_from_record(calls[-1])
        self.assertIn("APPROVE", prompt)
        self.assertIn("NEEDS_CHANGES", prompt)
        recorded_before = len(self.recorded())
        code, failed, _ = self.run_cli(
            ["ask", "codex", "x", "--role", "review", "--edit", "--cwd", "src"]
        )
        self.assertEqual(code, 1)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("read-only", failed["error"])
        self.assertEqual(len(self.recorded()), recorded_before)

    def test_execute_edit_runs_in_requested_cwd(self) -> None:
        source = self.workspace / "src"
        source.mkdir()
        with patch.dict(os.environ, {"FAKE_AGENT_SCENARIO": "echo_cwd"}):
            code, payload, _ = self.run_cli(
                ["ask", "agy", "edit it", "--role", "execute", "--cwd", "src", "--edit"]
            )
        self.assertEqual(code, 0)
        self.assertEqual(payload["status"], "done")
        self.assertEqual(payload["answer"], f"cwd={source.resolve()}")
        calls = self.task_calls("agy")
        args = calls[-1]["args"]
        self.assertEqual(args[args.index("--mode") + 1], "accept-edits")
        self.assertEqual(calls[-1]["cwd"], str(source.resolve()))

    def test_timeout_marks_task_timeout(self) -> None:
        with patch.dict(os.environ, {"FAKE_AGENT_SCENARIO": "timeout"}):
            started = time.monotonic()
            code, payload, _ = self.run_cli(["ask", "codex", "slow", "--timeout", "5"])
            elapsed = time.monotonic() - started
        self.assertEqual(code, 2)
        self.assertEqual(payload["status"], "timeout")
        self.assertLess(elapsed, 12)
        self.assertIn("finished", payload)

    def test_background_wait_list_get(self) -> None:
        with patch.object(runner, "_entry_script", return_value=self.worker_entry):
            code, queued, _ = self.run_cli(["ask", "codex", "background task", "--background"])
            self.assertEqual(code, 0)
            job_id = queued["id"]
            self.assertRegex(job_id, r"^[0-9a-f]{12}$")
            code, waited, _ = self.run_cli(["wait", job_id, "--seconds", "15"])
            self.assertEqual(code, 0)
            self.assertEqual(waited["status"], "done")
            self.assertEqual(waited["answer"], "OK:codex")
            code, listing, _ = self.run_cli(["list"])
            self.assertEqual(code, 0)
            self.assertTrue(any(item["id"] == job_id for item in listing))
            code, fetched, _ = self.run_cli(["get", job_id])
            self.assertEqual(code, 0)
            self.assertEqual(fetched["answer"], "OK:codex")

    def test_background_stop_cancels_running_task(self) -> None:
        with (
            patch.object(runner, "_entry_script", return_value=self.worker_entry),
            patch.dict(os.environ, {"FAKE_AGENT_SCENARIO": "timeout"}),
        ):
            code, queued, _ = self.run_cli(
                ["ask", "agy", "long task", "--background", "--timeout", "60"]
            )
            self.assertEqual(code, 0)
            job_id = queued["id"]
            deadline = time.monotonic() + 10
            current = store.read_state(store.job_dir(job_id))
            while current["status"] == "queued" and time.monotonic() < deadline:
                time.sleep(0.1)
                current = store.read_state(store.job_dir(job_id))
            self.assertEqual(current["status"], "running")
            code, stopped, _ = self.run_cli(["stop", job_id])
            self.assertEqual(code, 0)
            self.assertEqual(stopped["status"], "cancelled")
            self.assertTrue((store.job_dir(job_id) / "cancel").exists())

    def test_provider_failures_and_partial_output(self) -> None:
        with patch.dict(os.environ, {"FAKE_AGENT_SCENARIO": "fail_quota"}):
            code, payload, _ = self.run_cli(["ask", "agy", "x"])
        self.assertEqual(code, 1)
        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["error"], "QUOTA")
        with patch.dict(os.environ, {"FAKE_AGENT_SCENARIO": "partial"}):
            code, payload, _ = self.run_cli(["ask", "codex", "x"])
        self.assertEqual(code, 1)
        self.assertIn("did not complete", payload["error"])
        with patch.dict(os.environ, {"FAKE_AGENT_SCENARIO": "empty"}):
            code, payload, _ = self.run_cli(["ask", "agy", "x"])
        self.assertEqual(code, 1)
        self.assertIn("empty", payload["error"].lower())
        with patch.dict(os.environ, {"FAKE_AGENT_SCENARIO": "partial"}):
            code, payload, _ = self.run_cli(["ask", "agy", "x"])
        self.assertEqual(code, 1)
        self.assertIn("complete turn", payload["error"])

    def test_recursion_and_invalid_requests_do_not_call_provider(self) -> None:
        with patch.dict(os.environ, {"ACH_LINK_CHILD": "1"}):
            code, payload, _ = self.run_cli(["ask", "codex", "x"])
        self.assertEqual(code, 1)
        self.assertIn("Recursive", payload["error"])
        self.assertEqual(self.task_calls(), [])
        outside = self.root / "outside"
        outside.mkdir()
        code, payload, _ = self.run_cli(["ask", "codex", "x", "--cwd", "../outside"])
        self.assertEqual(code, 1)
        self.assertEqual(payload["status"], "failed")
        code, payload, _ = self.run_cli(["ask", "codex", "x", "--edit"])
        self.assertEqual(code, 1)
        self.assertIn("--cwd", payload["error"])
        self.assertEqual(self.task_calls(), [])

    def test_session_routing(self) -> None:
        index = self._make_index(
            [
                ("conv_1", "CASCADE_RUN_STATUS_IDLE", 2, 100, 0, 0, "proj-1", "One"),
                ("conv_2", "CASCADE_RUN_STATUS_RUNNING", 2, 50, 1, 0, "proj-2", "Two"),
            ]
        )
        with patch.dict(
            os.environ,
            {"ACH_LINK_INDEX": str(index), "FAKE_AGENT_SESSION": "conv_1"},
        ):
            code, payload, _ = self.run_cli(
                ["ask", "agy", "x", "--session", "conv_1", "--project", "wrong"]
            )
            self.assertEqual(code, 1)
            self.assertIn("Project ID", payload["error"])
            code, payload, _ = self.run_cli(["ask", "agy", "x", "--session", "conv_1"])
            self.assertEqual(code, 1)
            self.assertIn("Unlinked conversation", payload["error"])
            code, payload, _ = self.run_cli(
                ["ask", "agy", "x", "--session", "conv_2", "--project", "proj-2"]
            )
            self.assertEqual(code, 1)
            self.assertIn("not confirmed idle", payload["error"])
        with patch.dict(
            os.environ,
            {"ACH_LINK_INDEX": str(index), "FAKE_AGENT_SESSION": "other_conv"},
        ):
            code, payload, _ = self.run_cli(
                ["ask", "agy", "x", "--session", "conv_1", "--project", "proj-1"]
            )
            self.assertEqual(code, 1)
            self.assertIn("different session", payload["error"])
        with patch.dict(
            os.environ,
            {"ACH_LINK_INDEX": str(index), "FAKE_AGENT_SESSION": "conv_1"},
        ):
            code, payload, _ = self.run_cli(
                ["ask", "agy", "continue this", "--session", "conv_1", "--project", "proj-1"]
            )
            self.assertEqual(code, 0)
            self.assertEqual(payload["status"], "done")
            self.assertEqual(payload["session"], "conv_1")
            args = self.task_calls("agy")[-1]["args"]
            self.assertEqual(args[args.index("--conversation") + 1], "conv_1")
            self.assertEqual(args[args.index("--project") + 1], "proj-1")
            self.assertIn("continue this", prompt_from_record(self.task_calls("agy")[-1]))

    def test_notes_commands(self) -> None:
        code, stored, _ = self.run_cli(["leave", "remember this"])
        self.assertEqual(code, 0)
        self.assertEqual(stored["status"], "stored")
        code, inbox, _ = self.run_cli(["inbox"])
        self.assertEqual(code, 0)
        self.assertEqual(inbox[0]["message"], "remember this")
        code, seen, _ = self.run_cli(["seen", stored["id"]])
        self.assertEqual(code, 0)
        self.assertEqual(seen["status"], "seen")
        code, empty, _ = self.run_cli(["inbox"])
        self.assertEqual(code, 0)
        self.assertEqual(empty, [])

    def test_desktop_command(self) -> None:
        index = self._make_index(
            [("conv_1", "CASCADE_RUN_STATUS_IDLE", 1, 10, 0, 0, "proj-1", "Title")]
        )
        with patch.dict(os.environ, {"ACH_LINK_INDEX": str(index)}):
            code, rows, _ = self.run_cli(["desktop"])
        self.assertEqual(code, 0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["conversation_id"], "conv_1")
        self.assertNotIn("title", rows[0])


class InstallPackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="ach-link-install-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()

    def test_install_is_idempotent_and_refuses_overwrite(self) -> None:
        workspace = self.root / "workspace"
        workspace.mkdir()
        installed = installer.install(workspace)
        self.assertEqual(installed, workspace / ".agents" / "skills" / "agent-link")
        self.assertTrue((installed / "SKILL.md").is_file())
        self.assertTrue((installed / "bin" / "agent_link.py").is_file())
        self.assertEqual(installer.install(workspace, check=True), installed)
        with self.assertRaises(ValueError):
            installer.install(workspace / "missing")
        (installed / "SKILL.md").write_text("changed", encoding="utf-8")
        with self.assertRaises(ValueError):
            installer.install(workspace)
        other = self.root / "other"
        other.mkdir()
        with self.assertRaises(ValueError):
            installer.install(other, check=True)

    def test_package_builds_verified_archives(self) -> None:
        copy = self.root / "repo"
        shutil.copytree(
            ROOT,
            copy,
            ignore=shutil.ignore_patterns(".git", "dist", "__pycache__", "*.pyc"),
        )
        completed = subprocess.run(
            [sys.executable, str(copy / "tools" / "package.py")],
            cwd=copy,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        dist = copy / "dist" / __version__
        skill_zip = dist / f"agent-link-skill-{__version__}.zip"
        source_zip = dist / f"agent-link-source-{__version__}.zip"
        self.assertTrue(skill_zip.is_file())
        self.assertTrue(source_zip.is_file())
        checksums = (dist / "SHA256SUMS").read_text(encoding="ascii").splitlines()
        self.assertEqual(len(checksums), 2)
        for line in checksums:
            digest, filename = line.split("  ", 1)
            data = (dist / filename).read_bytes()
            self.assertEqual(digest, hashlib.sha256(data).hexdigest())
        with zipfile.ZipFile(skill_zip) as archive:
            names = set(archive.namelist())
            self.assertIn("agent-link/SKILL.md", names)
            self.assertIn("agent-link/agentlink/cli.py", names)
            self.assertIn("agent-link/bin/agent_link.py", names)
        with zipfile.ZipFile(source_zip) as archive:
            self.assertIn("agent-link/tests/test_agentlink.py", archive.namelist())


if __name__ == "__main__":
    unittest.main()
