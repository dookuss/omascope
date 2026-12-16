"""Safe packaging smoke: isolated HOME, fictional module, no shell or SSH IPC."""

import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]


class PluginTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="omascope-proof-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.repo = self.base / "checkout with 'quotes'"
        self.repo.mkdir()
        shutil.copytree(REPO / "scripts", self.repo / "scripts")
        self.launcher = self.repo / "scripts" / "omascope-stdio"
        self.helper = self.repo / "scripts" / "scope-config.py"
        self.config = self.home / ".config" / "omascope" / "config.json"
        self.env = {**os.environ, "HOME": str(self.home), "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]}
        for key in ("XDG_CONFIG_HOME", "OMASCOPE_PYTHON", "PYTHONPATH", "PYTHONHOME"):
            self.env.pop(key, None)

    def helper_call(self, *args, expected=0):
        proc = subprocess.run([sys.executable, str(self.helper), *args], env=self.env,
                              capture_output=True, text=True, timeout=5)
        self.assertEqual(proc.returncode, expected, proc.stderr + proc.stdout)
        self.assertEqual(proc.stderr, "")
        return json.loads(proc.stdout)

    def save(self, roots, revision, *, expected=0):
        return self.helper_call("save", json.dumps({"roots": roots, "revision": revision}), expected=expected)

    def test_scopes(self):
        initial = self.helper_call("status")
        self.assertEqual(initial["roots"], [str(self.home)])
        self.assertFalse(initial["explicit"])
        self.assertFalse(self.config.exists())

        chosen = self.home / "project docs"
        chosen.mkdir()
        saved = self.save([str(chosen), str(chosen)], initial["revision"])
        self.assertEqual(saved["roots"], [str(chosen)])
        self.assertTrue(saved["explicit"])
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.assertEqual(json.loads(self.config.read_text()), {"roots": [str(chosen)]})
        self.assertEqual(self.helper_call("status")["revision"], saved["revision"])

        for bad in (["relative"], ["/"], [str(chosen / "missing")], ["/invalid\tpath"]):
            self.assertIn("error", self.save(bad, saved["revision"], expected=1))
        self.assertIn("changed elsewhere", self.save([], initial["revision"], expected=1)["error"])
        self.assertEqual(json.loads(self.config.read_text()), {"roots": [str(chosen)]})

        emptied = self.save([], saved["revision"])
        self.assertTrue(emptied["explicit"])
        self.assertEqual(self.helper_call("status")["roots"], [])
        self.config.write_text("{broken")
        broken = self.helper_call("status", expected=1)
        self.assertIn("error", broken)
        self.assertNotIn("roots", broken)
        self.assertEqual(self.config.read_text(), "{broken")
        self.assertEqual(set(self.home.iterdir()), {self.home / ".config", chosen})
        self.assertEqual(set(self.config.parent.parent.iterdir()), {self.config.parent})

    def test_xdg(self):
        self.env["XDG_CONFIG_HOME"] = str(self.base / "isolated xdg")
        before = self.helper_call("status")
        saved = self.save([str(self.home)], before["revision"])
        path = Path(saved["path"])
        self.assertTrue(path.is_relative_to(self.env["XDG_CONFIG_HOME"]))
        self.assertEqual(json.loads(path.read_text()), {"roots": [str(self.home)]})
        self.assertFalse(self.config.exists())

    def test_connection_and_stdio(self):
        package = self.repo / "omascope"
        package.mkdir()
        (package / "__main__.py").write_text(
            "from pathlib import Path\nimport sys\n"
            "sys.stderr.write(str(Path.cwd()))\n"
            "sys.stdout.buffer.write(sys.stdin.buffer.read())\n"
        )
        details = self.helper_call("status")
        local = json.loads(details["local"])["omascope"]
        ssh = json.loads(details["ssh"])["omascope"]
        self.assertEqual(local, {"command": str(self.launcher), "args": []})
        self.assertEqual(ssh["command"], "ssh")
        self.assertEqual(ssh["args"][:4], ["-T", "-o", "BatchMode=yes", "search-host"])
        self.assertEqual(shlex.split(ssh["args"][-1]), ["exec", "/absolute/path/on/remote/repo/scripts/omascope-stdio"])
        input_line = b'{"jsonrpc":"2.0","id":1,"method":"initialize"}\n'

        def assert_stdio(argv, env):
            result = subprocess.run(argv, cwd=self.home, env=env, input=input_line,
                                    capture_output=True, timeout=5, check=True)
            self.assertEqual(result.stdout, input_line)
            self.assertEqual(result.stderr.decode(), str(self.repo))

        assert_stdio([local["command"], *local["args"]], self.env)
        # Run only the command body that ssh would pass to the remote shell; no SSH connection.
        assert_stdio(["bash", "-c", "exec " + shlex.quote(str(self.launcher))],
                     {**self.env, "OMASCOPE_PYTHON": sys.executable})
        venv_python = self.home / ".local/share/omascope/venv/bin/python"
        venv_python.parent.mkdir(parents=True)
        marker = self.base / "used-venv"
        venv_python.write_text(f"#!/bin/bash\ntouch {shlex.quote(str(marker))}\nexec {shlex.quote(sys.executable)} \"$@\"\n")
        venv_python.chmod(0o700)
        assert_stdio([str(self.launcher)], {**self.env, "PATH": "/usr/bin:/bin"})
        self.assertTrue(marker.is_file())

    def test_repo_toggles_custom_and_clear(self):
        shutil.copytree(REPO / "omascope", self.repo / "omascope")
        projects = self.home / "Projects"
        alpha = projects / "alpha"
        (alpha / ".git").mkdir(parents=True)
        private_dir = projects / "Private-Vault"
        private_dir.mkdir(parents=True)
        docs = self.home / "Documents"
        docs.mkdir()

        initial = self.helper_call("status")
        by_name = {item["name"]: item for item in initial["repos"]}
        self.assertIn("alpha", by_name)
        self.assertTrue(by_name["alpha"]["isGit"])
        self.assertFalse(by_name["alpha"]["enabled"])
        self.assertFalse(by_name["alpha"]["blocked"])
        self.assertTrue(by_name["Private-Vault"]["blocked"])

        # Toggling ON a repo narrows from unscoped default Home to just that repo.
        toggled_on = self.helper_call(
            "toggle",
            json.dumps({"path": str(alpha), "enabled": True, "revision": initial["revision"]}),
        )
        self.assertTrue(toggled_on["explicit"])
        self.assertEqual(toggled_on["roots"], [str(alpha)])
        self.assertEqual(json.loads(self.config.read_text()), {"roots": [str(alpha)]})

        # Backend-excluded folders cannot be toggled on.
        blocked_err = self.helper_call(
            "toggle",
            json.dumps({"path": str(private_dir), "enabled": True, "revision": toggled_on["revision"]}),
            expected=1,
        )
        self.assertIn("privacy policy", blocked_err["error"])

        # Adding a custom ~/Documents folder enables it and pins it in ui.json.
        added = self.helper_call(
            "add-custom",
            json.dumps({"path": "~/Documents", "revision": toggled_on["revision"]}),
        )
        self.assertEqual(added["roots"], [str(alpha), str(docs)])
        self.assertTrue((self.config.parent / "ui.json").is_file())

        # Unchecking alpha keeps Documents enabled; clear disables all.
        toggled_off = self.helper_call(
            "toggle",
            json.dumps({"path": str(alpha), "enabled": False, "revision": added["revision"]}),
        )
        self.assertEqual(toggled_off["roots"], [str(docs)])

        cleared = self.helper_call("clear", json.dumps({"revision": toggled_off["revision"]}))
        self.assertTrue(cleared["explicit"])
        self.assertEqual(cleared["roots"], [])
        self.assertIn(str(docs), [item["path"] for item in cleared["repos"]])

        # Capability toggles default to safe least-privilege values and persist atomically.
        self.assertFalse(cleared["capabilities"]["health"])
        self.assertFalse(cleared["capabilities"]["clipboard"])
        self.assertTrue(cleared["capabilities"]["git"])
        enabled_health = self.helper_call(
            "set-capability",
            json.dumps({"key": "health", "enabled": True}),
        )
        self.assertTrue(enabled_health["capabilities"]["health"])
        self.assertFalse(enabled_health["capabilities"]["clipboard"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
