"""Shell scripts: syntax, and the deploy script against a pretend Kindle."""

import os
import re
import shutil
import subprocess
import unittest

from common import ROOT, TMP


@unittest.skipIf(os.name == "nt", "the shell scripts are for macOS and Linux")
class Scripts(unittest.TestCase):
    def setUp(self):
        self.kindle = TMP / self.id()
        (self.kindle / "documents").mkdir(parents=True)

    def deploy(self, **env):
        clean = {k: v for k, v in os.environ.items() if k not in ("SERVER_URL", "KD_TOKEN", "PORT")}
        return subprocess.run(["sh", str(ROOT / "deploy-to-kindle.sh"), "--no-eject"], capture_output=True, text=True, env={**clean, "KINDLE_MOUNT": str(self.kindle), **env}, timeout=40)

    def test_syntax(self):
        for script in [*ROOT.glob("*.sh"), *(ROOT / "kindle-client").glob("*.sh")]:
            self.assertEqual(subprocess.run(["sh", "-n", str(script)]).returncode, 0, script.name)
            self.assertTrue(os.access(script, os.X_OK), script.name)

    def test_fresh_install(self):
        plugins = self.kindle / "koreader/plugins"
        (plugins / "other.koplugin").mkdir(parents=True)
        (plugins / "other.koplugin/main.lua").write_text("keep")
        (plugins / "._other.koplugin").write_text("junk")
        done = self.deploy(SERVER_URL="http://127.0.0.1:9")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(p.name for p in plugins.iterdir()), ["kindledash.koplugin", "other.koplugin"])
        self.assertEqual((plugins / "other.koplugin/main.lua").read_text(), "keep")
        for f in (ROOT / "kindle-client/kindledash.koplugin").iterdir():
            self.assertEqual((plugins / "kindledash.koplugin" / f.name).read_bytes(), f.read_bytes())
        self.assertIn('SERVER_URL="http://127.0.0.1:9"\n', (self.kindle / "kindle-dash.conf").read_text())

    def test_update_keeps_settings_and_replaces_old_plugin(self):
        old = self.kindle / "koreader/plugins/kindledash.koplugin"
        old.mkdir(parents=True)
        (old / "stale.lua").write_text("x")
        conf = self.kindle / "kindle-dash.conf"
        conf.write_text('# mine\nSERVER_URL="http://127.0.0.1:9"\nREFRESH_SECONDS=300\nMY_SETTING=1\n')
        done = self.deploy(SERVER_URL="http://10.0.0.5:8080", KD_TOKEN="tok")
        self.assertEqual(done.returncode, 0, done.stderr)
        text = conf.read_text()
        for line in ("# mine", 'SERVER_URL="http://10.0.0.5:8080"', "REFRESH_SECONDS=300", "MY_SETTING=1", 'TOKEN="tok"'):
            self.assertIn(line, text)
        self.assertEqual(text.count("SERVER_URL"), 1)
        self.assertFalse((old / "stale.lua").exists())

    def test_refuses_the_wrong_disk_and_odd_addresses(self):
        self.assertNotEqual(self.deploy(SERVER_URL='http://x"; reboot; "').returncode, 0)
        shutil.rmtree(self.kindle / "documents")
        self.assertNotEqual(self.deploy(SERVER_URL="http://127.0.0.1:9").returncode, 0)
        self.assertEqual(list(self.kindle.glob("*.conf")), [])

    def test_lessons_that_must_not_regress(self):
        plugin = ROOT / "kindle-client/kindledash.koplugin"
        lua = "\n".join(p.read_text() for p in plugin.glob("*.lua"))
        self.assertIn('require("ui/gesturerange")', lua)
        self.assertNotIn("ui/widget/gesturerange", lua)
        self.assertNotRegex((plugin / "_meta.lua").read_text(), r"\bname\s*=")
        self.assertNotIn('require("socket.http")', lua)  # blocking
        self.assertNotIn("dismiss_callback", lua)        # ButtonDialog never calls it
        self.assertEqual((lua.count(":preventStandby("), lua.count(":allowStandby(")), (1, 1))
        page = (ROOT / "web/index.html").read_text()
        for name in ("pexels_api_key", "unsplash_access_key"):
            self.assertRegex(page, rf'name:"{name}",autocomplete:"new-password"')
        self.assertFalse(re.search(r"\.innerHTML\s*=\s*[^';]*\$\{", page), "user text must never become HTML")

    def test_every_module_ships_in_the_container(self):
        docker = (ROOT / "Dockerfile").read_text()
        for part in ("COPY *.py", "COPY web", "COPY kindle-client", "requirements.txt"):
            self.assertIn(part, docker)


if __name__ == "__main__":
    unittest.main()
