"""A private Herdr Core for tests, isolated from the user's Core, config and Git identity."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from uuid import uuid4


@unittest.skipUnless(os.environ.get("SIMURGH_HC"), "Set SIMURGH_HC to run with real Herdr Core")
class IsolatedCoreTest(unittest.TestCase):
    notes = False  # Whether Core tells parents when a child exits.

    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="sd-e2e-", dir="/tmp")
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.core = shutil.which(os.environ["SIMURGH_HC"])
        self.assertIsNotNone(self.core, "SIMURGH_HC must point to an executable")
        self.socket = self.root / "core.sock"
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("HC_", "GIT_", "GH_", "CODEX_", "SIMURGH_HANDOVER"))
        }
        for kind in ("CONFIG_HOME", "CACHE_HOME", "DATA_HOME", "STATE_HOME", "RUNTIME_DIR"):
            directory = self.root / kind.lower()
            directory.mkdir(mode=0o700)
            self.env[f"XDG_{kind}"] = str(directory)
        config = Path(self.env["XDG_CONFIG_HOME"]) / "herdr-core"
        config.mkdir()
        (config / "config.toml").write_text(f"notes = {str(self.notes).lower()}\n", encoding="utf-8")
        self.bin_path = self.root / "bin"
        self.bin_path.mkdir()
        self.env.update(
            HC_SESSION=f"simurgh-e2e-{uuid4().hex}", HC_SOCKET=str(self.socket),
            PATH=f"{self.bin_path}{os.pathsep}{Path(self.core).parent}{os.pathsep}{os.environ['PATH']}",
            SIMURGH_FIXTURE_GIT=shutil.which("git"),
            GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
            GIT_ALLOW_PROTOCOL="file", GIT_AUTHOR_NAME="Simurgh Fixture",
            GIT_COMMITTER_NAME="Simurgh Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
            GIT_COMMITTER_EMAIL="fixture@example.invalid",
        )
        self.addCleanup(self.stop_core)

    def start_core(self):
        self.hc("server", "start")
        self.assertTrue(self.socket.exists(), "Test Core did not use the private socket")

    def stop_core(self):
        if self.socket.exists():
            self.hc("server", "stop")

    def run_command(self, *args, cwd=None, reject=None, timeout=40):
        result = subprocess.run(args, cwd=cwd, env=self.env, capture_output=True, text=True, timeout=timeout)
        if reject:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertIn(reject, result.stderr)
        else:
            label = " ".join(map(str, args[:4]))
            self.assertEqual(result.returncode, 0, f"{label}: {result.stderr}\n{result.stdout}")
        return result.stdout.strip()

    def hc(self, *args):
        boundary = args.index("--") if "--" in args else len(args)
        return json.loads(self.run_command(self.core, *args[:boundary], "--json", *args[boundary:]))
