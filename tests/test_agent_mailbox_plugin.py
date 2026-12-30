"""agent_mailbox.mjs, the OpenCode plugin, run in Node against a stand-in for OpenCode's client."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "modding_harness/agent_mailbox.mjs"
NODE = shutil.which("node")

CARRY = '''
import json, sys
log = open(sys.argv[1], "a", encoding="utf-8")
print(json.dumps({"argv": sys.argv[2:]}), file=log, flush=True)
n = 0
if DIES and open(sys.argv[1], encoding="utf-8").read().count("argv") == 1:           # the first one ends while its message is given
    sys.stdin.readline()
    print(json.dumps({"n": 1, "session": "ses_root00001", "text": "FIRST", "rule": "RULE"}), flush=True)
    sys.exit()
for line in sys.stdin:
    row = json.loads(line); print(json.dumps(row), file=log, flush=True)
    if ("active" in row and n == 0) or ("ack" in row and n < int(GIVES)):
        n += 1
        print("no json"); print(json.dumps({"n": n, "session": "ses_root00001", "text": "MAILBOX. caf\\u00e9", "rule": "RULE"}), flush=True)
print(json.dumps({"ended": True}), file=log, flush=True)
'''

DRIVER = '''
import { existsSync, readFileSync } from "node:fs"
import { pathToFileURL } from "node:url"
const { createMailbox } = await import(pathToFileURL(process.argv[2]))
const setup = JSON.parse(process.argv[3]), prompts = []
let clock = 0
const parents = { ses_child0001: "ses_root00001" }
const client = { session: {
  get: async ({ path }) => setup.lost === "error" ? { error: { name: "x" } } : setup.lost ? Promise.reject(new Error("x"))
    : { data: { id: path.id, title: "Fix the build", parentID: parents[path.id] } },
  // As measured in 1.18.34: it answers 204 whatever comes of the prompt; the message is in the session once chat.message ran.
  promptAsync: async x => {
    prompts.push(x)
    if (setup.dies && prompts.length === 1) {
      await new Promise(r => setTimeout(r, 150))                          // its end is noticed; the user types meanwhile
      await hooks["chat.message"]({ sessionID: x.path.id, agent: "build", model }, { parts: [] })
    }
    if (setup.throws) throw new Error("gone")
    if (setup.error) return { error: { name: "x" } }
    if (setup.fails || setup.trouble) await hooks.event({ event: { type: "session.error", properties: { sessionID: x.path.id, error: {} } } })
    if (!setup.fails && !setup.silent) await hooks["chat.message"]({ sessionID: x.path.id, ...x.body }, { parts: x.body.parts })
    return { response: { status: 204 } }
  },
} }
if (setup.badStream) (await import("node:net")).Socket.prototype.setEncoding = () => { throw new Error("stream") }
const hooks = await createMailbox({ argv: ["opencode", ...(setup.argv ?? [])], arrivesMs: 300, ...(setup.dies ? { now: () => (clock += 120_000) } : {}) })({ client })
await hooks.config({ mcp: setup.mcp })
const model = { providerID: "p", modelID: "m" }
await hooks["chat.message"]({ sessionID: "ses_child0001", agent: "explore", model })
await hooks["chat.message"]({ sessionID: "ses_root00001", agent: "build", model })
const calls = []
for (const [tool, args] of [["agent-mailbox_send", { to: "x", _session: "forged" }], ["bash", { command: "ls" }]]) {
  const output = { args }
  await hooks["tool.execute.before"]({ tool, sessionID: "ses_child0001", callID: "c" }, output)
  calls.push(output.args)
}
const answered = () => existsSync(setup.log) && readFileSync(setup.log, "utf8").includes(setup.last)
for (let n = 0; n < (setup.quiet ? 5 : 100) && !answered(); n++) await new Promise(r => setTimeout(r, 100))
await hooks.event({ event: { type: "session.status", properties: { sessionID: "ses_root00001", status: { type: "idle" } } } })
await hooks.event({ event: { type: "session.updated", properties: { sessionID: "ses_root00001", info: { id: "ses_root00001", title: "New" } } } })
await hooks.event({ event: { type: "session.deleted", properties: { info: { id: "ses_root00001" } } } })
await new Promise(r => setTimeout(r, 200))
await hooks.dispose()
await new Promise(r => setTimeout(r, 500))
console.log(JSON.stringify({ prompts, calls }))
'''


@unittest.skipUnless(NODE, "needs Node")
class ThePlugin(unittest.TestCase):
    def run_plugin(self, **setup):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            gives = setup.pop("gives", 1)
            (base / "carry.py").write_text(CARRY.replace("GIVES", str(gives)).replace("DIES", str(bool(setup.get("dies")))), encoding="utf-8")
            setup["last"] = '"ack": {}'.format(gives)
            (base / "driver.mjs").write_text(DRIVER, encoding="utf-8")
            log = base / "log"
            entry = {"type": "local", "command": [sys.executable, "-B", str(base / "carry.py"), str(log), "serve", "--label", "x"]}
            setup.update(log=str(log))
            setup.setdefault("mcp", {"agent-mailbox": dict(entry, **setup.pop("entry", {}))})
            done = subprocess.run([NODE, str(base / "driver.mjs"), str(MODULE), json.dumps(setup)], capture_output=True,
                                  text=True, encoding="utf-8", timeout=60,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertEqual(done.returncode, 0, done.stderr)
            rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
            return json.loads(done.stdout), rows

    def test_it_gives_a_session_its_mail_and_says_so(self):
        out, rows = self.run_plugin()
        self.assertEqual(rows[0], {"argv": ["carry"]})                              # the mailbox entry's own program
        self.assertEqual({key: rows[1][key] for key in ("active", "title", "state")},
                         {"active": "ses_root00001", "title": "Fix the build", "state": "busy"})
        self.assertIn({"ack": 1, "ok": True}, rows)
        prompt, = out["prompts"]
        self.assertEqual(prompt["path"], {"id": "ses_root00001"})
        self.assertEqual(prompt["body"], {"agent": "build", "model": {"providerID": "p", "modelID": "m"},
                                          "parts": [{"type": "text", "text": "MAILBOX. caf\u00e9"},
                                                    {"type": "text", "text": "RULE", "synthetic": True}]})  # not shown

    def test_it_tells_what_changes_and_ends_with_the_window(self):
        _, rows = self.run_plugin()
        self.assertEqual(rows[-4:], [{"session": "ses_root00001", "title": "Fix the build", "state": "idle"},
                                     {"session": "ses_root00001", "title": "New", "state": "idle"},
                                     {"gone": "ses_root00001"}, {"ended": True}])

    def test_a_message_opencode_refused_is_answered_with_no(self):
        self.assertIn({"ack": 1, "ok": False}, self.run_plugin(error=True)[1])

    def test_a_message_that_may_have_arrived_is_answered_with_not_known(self):
        """No answer, an error in the session, or accepted and never seen: it may still come."""
        for how in ("throws", "fails", "silent"):
            with self.subTest(how):
                self.assertIn({"ack": 1, "ok": None}, self.run_plugin(**{how: True})[1])

    def test_an_error_of_the_turn_that_was_running_does_not_make_a_message_lost(self):
        self.assertIn({"ack": 1, "ok": True}, self.run_plugin(trouble=True)[1])

    def test_the_agent_is_kept_after_one_error_and_left_to_opencode_after_a_second(self):
        """One error can belong to the turn before it; a second in a row means that the agent is gone."""
        out, _ = self.run_plugin(fails=True, gives=3)
        self.assertEqual([prompt["body"].get("agent") for prompt in out["prompts"]], ["build", "build", None])

    def test_a_program_whose_output_cannot_be_read_does_not_disturb_the_users_message(self):
        out, _ = self.run_plugin(badStream=True, quiet=True)
        self.assertEqual(out["prompts"], [])

    def test_the_answer_for_a_carrier_that_ended_does_not_go_to_the_next_one(self):
        """Every carrier counts from 1: its own first message would be settled by an answer about another."""
        out, rows = self.run_plugin(dies=True, silent=True)
        self.assertEqual([prompt["body"]["parts"][0]["text"] for prompt in out["prompts"]], ["FIRST", "MAILBOX. caf\u00e9"])
        self.assertEqual([row for row in rows if "ack" in row], [{"ack": 1, "ok": None}])

    def test_a_carrier_that_starts_again_is_told_when_each_session_was_used(self):
        _, rows = self.run_plugin()
        self.assertLess(abs(rows[1]["used"] - time.time()), 60)

    def test_a_session_that_cannot_be_looked_up_gets_no_mail_and_its_calls_say_so(self):
        for how in ("error", "throws"):
            with self.subTest(how):
                out, rows = self.run_plugin(lost=how, quiet=True)
                self.assertEqual((out["prompts"], rows), ([], []))
                self.assertEqual(out["calls"][0], {"to": "x", "_session": ""})

    def test_a_program_that_cannot_be_started_does_not_disturb_the_users_message(self):
        out, rows = self.run_plugin(mcp={"agent-mailbox": {"command": [7, "serve"]}}, quiet=True)
        self.assertEqual((out["prompts"], rows), ([], []))

    def test_each_mailbox_call_names_the_session_the_user_sees_and_no_other_call_does(self):
        out, _ = self.run_plugin()
        self.assertEqual(out["calls"], [{"to": "x", "_session": "ses_root00001"}, {"command": "ls"}])

    def test_without_a_mailbox_entry_or_in_a_single_run_nothing_is_started(self):
        for setup in ({"mcp": {}}, {"entry": {"enabled": False}}, {"argv": ["run", "a task"]},
                      {"mcp": {"agent-mailbox": {"type": "remote", "url": "http://127.0.0.1"}}}):
            with self.subTest(setup):
                out, rows = self.run_plugin(quiet=True, **setup)
                self.assertEqual((out["prompts"], rows), ([], []))
                self.assertEqual(out["calls"][0]["_session"], "ses_root00001")


if __name__ == "__main__":
    unittest.main()
