"""Process-level transport controls without installing or trusting a host."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


class OpenCodeProcessTests(unittest.TestCase):
    def test_profile_known_tools_refuse_transport_failure_while_unknowns_warn_and_allow(self):
        node = shutil.which("node")
        if not node:
            if os.environ.get("CI"):
                self.fail("Node is required for process transport qualification")
            self.skipTest("Node unavailable; process transport was not tested")
        module = Path(__file__).resolve().parents[1] / "modding_harness/opencode_plugin.mjs"
        for failure in ("no-python", "no-adapter", "nonzero", "bad-json", "timeout", "healthy"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                adapter = root / "adapter.py"
                body = {"nonzero": "print('HARNESS_OK {\\\"decision\\\":\\\"allow\\\"}'); raise SystemExit(7)\n",
                        "bad-json": "print('HARNESS_OK broken')\n", "timeout": "import time; time.sleep(5)\n"}
                adapter.write_text(body.get(failure, "print('HARNESS_OK {\\\"decision\\\":\\\"allow\\\"}')\n"))
                if failure == "no-adapter":
                    adapter.unlink()
                driver = root / "driver.mjs"
                driver.write_text("import { createGuard } from " + json.dumps(module.as_uri()) + ";\n" +
                    "const hooks=await createGuard({adapter:" + json.dumps(str(adapter)) +
                    ",isJudgedTool:tool=>tool.startsWith('mcp__qualified__')})({directory:" + json.dumps(str(root)) + "});\n" +
                    "const rows=[]; for(const tool of ['write','mcp__qualified__save','mcp__future__tool','future-tool']) {\n"
                    " const input={tool,sessionID:'s',callID:tool}; let error=null;\n"
                    " try {await hooks['tool.execute.before'](input,{args:{filePath:'a'}})} catch(e){error=e.message}\n"
                    " const output={output:'done'}; await hooks['tool.execute.after']({...input,args:{}},output);\n"
                    " rows.push({tool,error,output:output.output}); } console.log(JSON.stringify(rows));\n")
                env = dict(os.environ, MODDING_HARNESS_PYTHON=(str(root / "missing-python") if failure == "no-python" else sys.executable),
                           MODDING_HARNESS_NO_PYTHON_FALLBACK="1", MODDING_HARNESS_OPENCODE_TIMEOUT_S="0.8")
                result = subprocess.run([node, str(driver)], capture_output=True, text=True, env=env, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                rows = json.loads(result.stdout)
                if failure == "healthy":
                    self.assertTrue(all(row["error"] is None for row in rows), rows)
                else:
                    for row in rows[:2]:
                        self.assertIn("GUARD INERT", row["error"] or "", row)
                        self.assertNotIn("WARN AND ALLOW", row["output"])
                    for row in rows[2:]:
                        self.assertIsNone(row["error"], row)
                        self.assertIn("WARN AND ALLOW", row["output"])
                        self.assertIn("coverage receipt unavailable", row["output"])

    def test_python_discovery_is_inside_the_total_transport_budget(self):
        node = shutil.which("node")
        if not node:
            if os.environ.get("CI"):
                self.fail("Node is required for process transport qualification")
            self.skipTest("Node unavailable; process transport was not tested")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # Python's own startup is delayed before the version probe completes.
            # There is no model, OpenCode host, game, or network call here. The plugin starts
            # Python isolated (-I), which ignores PYTHONPATH, so the delaying sitecustomize sits
            # in a throwaway venv's site-packages, which -I still imports.
            venv = root / "venv"
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=120)
            vpy = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            purelib = subprocess.run([str(vpy), "-I", "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                                     capture_output=True, text=True, check=True, timeout=60).stdout.strip()
            (Path(purelib) / "sitecustomize.py").write_text("import time; time.sleep(10)\n")
            adapter = root / "adapter.py"
            adapter.write_text("print('HARNESS_OK {\"decision\":\"allow\"}')\n")
            module = Path(__file__).resolve().parents[1] / "modding_harness/opencode_plugin.mjs"
            driver = root / "driver.mjs"
            driver.write_text("import { createGuard } from " + json.dumps(module.as_uri()) + ";\n" +
                              "const hooks = await createGuard({adapter:" + json.dumps(str(adapter)) +
                              "})({directory:" + json.dumps(str(root)) + "});\n" +
                              "try { await hooks['tool.execute.before']({tool:'write',callID:'c'}, {args:{filePath:'a'}});"
                              " console.log('unexpected allow'); } catch(e) { console.log(e.message); }\n")
            start = time.monotonic()
            result = subprocess.run([node, str(driver)], capture_output=True, text=True, timeout=20,
                                    env=dict(os.environ, MODDING_HARNESS_PYTHON=str(vpy),
                                             MODDING_HARNESS_NO_PYTHON_FALLBACK="1",
                                             MODDING_HARNESS_OPENCODE_TIMEOUT_S="2"))
            elapsed = time.monotonic() - start
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("GUARD INERT", result.stdout)
            self.assertLess(elapsed, 4, "Python discovery escaped the two-second transport budget")


class OpenCodeSessionNoticeTests(unittest.TestCase):
    """The toolkit's session notice (a newer release; a failed update) reaches OpenCode users: asked of the adapter once
    per session with its own event, kept for every later turn of that session, and never from an adapter without it."""

    def drive(self, adapter_body, sessions, together=False, python=None):
        node = shutil.which("node")
        if not node:
            if os.environ.get("CI"):
                self.fail("Node is required for process transport qualification")
            self.skipTest("Node unavailable; process transport was not tested")
        module = Path(__file__).resolve().parents[1] / "modding_harness/opencode_plugin.mjs"
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        root = Path(folder)
        adapter = root / "adapter.py"
        adapter.write_text("import json, sys\nfrom pathlib import Path\nevent = sys.argv[1]\n"
                           "with open(Path(__file__).with_name('calls.txt'), 'a') as f: f.write(event + '\\n')\n"
                           + adapter_body)
        driver = root / "driver.mjs"
        driver.write_text("import { createGuard } from " + json.dumps(module.as_uri()) + ";\n" +
                          "const hooks = await createGuard({adapter:" + json.dumps(str(adapter)) +
                          "})({directory:" + json.dumps(str(root)) + "});\nconst rows = [];\n" +
                          "const turn = async (s) => { const output = {system: []};\n" +
                          " await hooks['experimental.chat.system.transform'](s === null ? {} : {sessionID: s}, output);\n" +
                          " return output.system; };\nconst list = " + json.dumps(sessions) + ";\n" +
                          ("rows.push(...await Promise.all(list.map(turn)));\n" if together else
                           "for (const s of list) rows.push(await turn(s));\n") +
                          "console.log(JSON.stringify(rows));\n")
        env = dict(os.environ, MODDING_HARNESS_PYTHON=python or sys.executable, MODDING_HARNESS_NO_PYTHON_FALLBACK="1")
        result = subprocess.run([node, str(driver)], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = (root / "calls.txt").read_text().split() if (root / "calls.txt").exists() else []
        return json.loads(result.stdout), calls

    NOTICE = ("if event == 'notice':\n    print('HARNESS_OK ' + json.dumps({'decision': 'advise', 'context': 'NOTICE-4.9'}))\n"
              "else:\n    print('HARNESS_OK ' + json.dumps({'decision': 'allow'}))\n")

    def test_the_notice_is_asked_once_per_session_and_kept_for_every_turn(self):
        rows, calls = self.drive(self.NOTICE, ["a", "a", "a", "b"])
        for system in rows:
            self.assertIn("GUARDS LIVE", system[0])
            self.assertEqual(system.count("NOTICE-4.9"), 1, system)     # red if a later turn drops it or repeats it
        self.assertEqual(calls.count("notice"), 2, calls)              # red if it is asked every turn

    def test_an_adapter_without_the_notice_adds_nothing_and_keeps_the_banner(self):
        bodies = {"inert": "print('HARNESS_OK ' + json.dumps({'decision': 'deny', 'inert': True, 'context': 'X'}))\n",
                  "fails": "raise SystemExit(3)\n",
                  # an advice the adapter itself marks inert (X4 answers an event it does not know as inert)
                  "advise-inert": "print('HARNESS_OK ' + json.dumps({'decision': 'advise', 'inert': True, 'context': 'X'}))\n",
                  # an allow that carries text (an adapter answering any session-like event with its preferences)
                  "allow": "print('HARNESS_OK ' + json.dumps({'decision': 'allow', 'context': 'PREFS'}))\n"}
        for name, body in bodies.items():
            with self.subTest(adapter=name):
                rows, _ = self.drive(body, ["a", "a"])
                for system in rows:
                    self.assertEqual(len(system), 1, system)
                    self.assertIn("GUARDS LIVE", system[0])

    def test_no_python_for_the_notice_never_throws_out_of_the_hook(self):
        # ask throws before it has a promise when no Python is found: every turn must still get the banner (drive
        # asserts node exited 0, which an exception out of the hook would break).
        missing = str(Path(tempfile.gettempdir()) / "no-such-python-4c1" / "python.exe")
        rows, calls = self.drive(self.NOTICE, ["a", "a"], python=missing)
        self.assertEqual(calls, [])
        for system in rows:
            self.assertEqual(len(system), 1, system)
            self.assertIn("GUARDS LIVE", system[0])

    # The adapter hands a notice out ONCE (release.note marks the version as told): a second ask gets nothing.
    ONCE = ("told = Path(__file__).with_name('told')\n"
            "if event == 'notice' and not told.exists():\n    told.write_text('1')\n"
            "    print('HARNESS_OK ' + json.dumps({'decision': 'advise', 'context': 'NOTICE-4.9'}))\n"
            "else:\n    print('HARNESS_OK ' + json.dumps({'decision': 'allow'}))\n")

    def test_two_first_turns_at_once_share_one_ask(self):
        rows, calls = self.drive(self.ONCE, ["a", "a", "a"], together=True)
        self.assertEqual(calls.count("notice"), 1, calls)              # red if each turn asks for itself
        for system in rows:
            self.assertEqual(system.count("NOTICE-4.9"), 1, system)     # red if the empty second answer wins

    def test_a_call_with_no_session_gets_no_notice_and_does_not_use_up_one(self):
        rows, calls = self.drive(self.ONCE, [None, "a"])
        self.assertNotIn("NOTICE-4.9", rows[0])                          # red if a call outside a chat takes it
        self.assertEqual(rows[1].count("NOTICE-4.9"), 1, rows[1])
        self.assertEqual(calls.count("notice"), 1, calls)


if __name__ == "__main__":
    unittest.main()
