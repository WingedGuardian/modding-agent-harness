"""The minimal MCP stdio server (modding_harness.mcp_stdio): JSON-RPC 2.0, one message per line."""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from modding_harness import mcp_stdio

ROOT = Path(__file__).resolve().parents[1]
TOOLS = [{"name": n, "description": n, "inputSchema": {"type": "object"}} for n in ("echo", "refuse", "crash")]


class Refused(Exception):
    pass


def call(tool, args):
    if tool == "echo":
        return "ECHO:" + str(args.get("text"))
    if tool == "refuse":
        raise Refused("not today")
    raise RuntimeError("boom")


def run(*messages, on_initialize=None):
    raw = b"".join((m if isinstance(m, bytes) else json.dumps(m).encode()) + b"\n" for m in messages)
    out = io.BytesIO()
    code = mcp_stdio.run({"name": "t", "version": "1"}, TOOLS, call, on_initialize=on_initialize,
                         refused=(Refused,), stdin=io.BytesIO(raw), stdout=out)
    replies = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
    return code, replies


def init(rid=1, version="2025-06-18"):
    return {"jsonrpc": "2.0", "id": rid, "method": "initialize",
            "params": {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "x", "version": "0"}}}


class Protocol(unittest.TestCase):
    def test_initialize_answers_the_clients_version_tools_capability_and_instructions(self):
        _, [reply] = run(init(), on_initialize=lambda params: "be nice")
        result = reply["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(result["serverInfo"]["name"], "t")
        self.assertEqual(result["instructions"], "be nice")

    def test_an_unknown_protocol_version_gets_the_newest_supported_one(self):
        _, [reply] = run(init(version="1999-01-01"))
        self.assertEqual(reply["result"]["protocolVersion"], mcp_stdio.VERSIONS[0])

    def test_tools_list_and_call_round_trip(self):
        _, replies = run(init(), {"jsonrpc": "2.0", "method": "notifications/initialized"},
                         {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                         {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                          "params": {"name": "echo", "arguments": {"text": "hi"}}})
        self.assertEqual([r["id"] for r in replies], [1, 2, 3])        # a notification gets no reply
        self.assertEqual(replies[1]["result"]["tools"], TOOLS)
        self.assertEqual(replies[2]["result"], {"content": [{"type": "text", "text": "ECHO:hi"}], "isError": False})

    def test_a_server_that_asks_for_it_gets_the_requests_meta(self):
        """Codex names the conversation in `_meta` of every tools/call; a server opts in to see it."""
        seen = []

        def call_with_meta(tool, args, meta):
            seen.append(meta)
            return "ok"

        import io as _io
        stdin = _io.BytesIO((json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "echo", "arguments": {}, "_meta": {"threadId": "t-1"}}}) + "\n" + json.dumps(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "echo", "_meta": "bad"}}) +
            "\n").encode())
        mcp_stdio.run({"name": "t", "version": "0"}, TOOLS, call_with_meta, stdin=stdin, stdout=_io.BytesIO(),
                      pass_meta=True)
        self.assertEqual(seen, [{"threadId": "t-1"}, {}])

    def test_a_refusal_is_a_tool_error_the_model_can_read(self):
        _, replies = run(init(), {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                  "params": {"name": "refuse", "arguments": {}}})
        self.assertTrue(replies[1]["result"]["isError"])
        self.assertIn("not today", replies[1]["result"]["content"][0]["text"])

    def test_an_unexpected_error_is_reported_without_killing_the_server(self):
        _, replies = run(init(), {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                  "params": {"name": "crash", "arguments": {}}},
                         {"jsonrpc": "2.0", "id": 3, "method": "ping"})
        self.assertTrue(replies[1]["result"]["isError"])
        self.assertEqual(replies[2], {"jsonrpc": "2.0", "id": 3, "result": {}})

    def test_an_unknown_tool_is_refused_as_invalid_params(self):
        _, replies = run(init(), {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                  "params": {"name": "nope", "arguments": {}}})
        self.assertEqual(replies[1]["error"]["code"], -32602)

    def test_an_unknown_method_gets_method_not_found(self):
        _, replies = run(init(), {"jsonrpc": "2.0", "id": 9, "method": "resources/list"})
        self.assertEqual(replies[1]["error"]["code"], -32601)

    def test_a_line_that_is_not_json_gets_a_parse_error_and_the_server_goes_on(self):
        _, replies = run(b"{not json", init(rid=2))
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertIsNone(replies[0]["id"])
        self.assertEqual(replies[1]["id"], 2)

    def test_arguments_that_are_not_an_object_are_refused(self):
        _, replies = run(init(), {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                  "params": {"name": "echo", "arguments": "text"}})
        self.assertEqual(replies[1]["error"]["code"], -32602)

    def test_the_server_ends_cleanly_when_its_input_closes(self):
        code, _ = run(init())
        self.assertEqual(code, 0)

    def test_a_null_id_is_treated_as_a_notification(self):
        _, replies = run(init(), {"jsonrpc": "2.0", "id": None, "method": "ping"})
        self.assertEqual([r["id"] for r in replies], [1])

    def test_a_batch_gets_one_array_of_replies(self):
        raw = json.dumps([{"jsonrpc": "2.0", "id": 2, "method": "ping"},
                          {"jsonrpc": "2.0", "method": "notifications/initialized"},
                          {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}]).encode()
        out = io.BytesIO()
        mcp_stdio.run({"name": "t", "version": "1"}, TOOLS, call, stdin=io.BytesIO(raw + b"\n"), stdout=out)
        reply = json.loads(out.getvalue())
        self.assertEqual([r["id"] for r in reply], [2, 3])

    def test_a_tool_name_that_is_not_a_string_is_invalid_params(self):
        _, replies = run(init(), {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                  "params": {"name": ["echo"], "arguments": {}}})
        self.assertEqual(replies[1]["error"]["code"], -32602)

    def test_a_lone_surrogate_in_a_result_does_not_kill_the_server(self):
        out = io.BytesIO()
        raw = (json.dumps(init()) + "\n" + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
               "params": {"name": "echo", "arguments": {"text": "\ud800"}}}) + "\n").encode()
        mcp_stdio.run({"name": "t", "version": "1"}, TOOLS, call, stdin=io.BytesIO(raw), stdout=out)
        self.assertEqual(len(out.getvalue().splitlines()), 2)

    def test_a_closed_stdout_ends_the_server_quietly(self):
        class Closed(io.BytesIO):
            def write(self, data):
                raise BrokenPipeError()
        code = mcp_stdio.run({"name": "t", "version": "1"}, TOOLS, call,
                             stdin=io.BytesIO(json.dumps(init()).encode() + b"\n"), stdout=Closed())
        self.assertEqual(code, 0)


class RealProcess(unittest.TestCase):
    def test_a_real_server_process_answers_over_pipes_without_hanging(self):
        """Popen with file output and wait(timeout): communicate() closes stdin first and hides pipe hangs."""
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, MODDING_HARNESS_MAILBOX_DIR=str(Path(tmp) / "mb"), PYTHONPATH=str(ROOT))
            out_path = Path(tmp) / "out.txt"
            with open(out_path, "wb") as out:
                proc = subprocess.Popen([sys.executable, "-B", str(ROOT / "modding_harness" / "mailbox.py"), "serve",
                                         "--label", "t", "--project", tmp], stdin=subprocess.PIPE, stdout=out,
                                        stderr=subprocess.DEVNULL, env=env)
                try:
                    proc.stdin.write(json.dumps(init()).encode() + b"\n")
                    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).encode() + b"\n")
                    proc.stdin.flush()
                    deadline = time.monotonic() + 20
                    while time.monotonic() < deadline and out_path.read_bytes().count(b"\n") < 2:
                        time.sleep(0.05)
                    proc.stdin.close()
                    self.assertEqual(proc.wait(timeout=20), 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=20)
            replies = [json.loads(line) for line in out_path.read_bytes().splitlines()]
            self.assertEqual([r["id"] for r in replies], [1, 2])
            self.assertEqual(sorted(t["name"] for t in replies[1]["result"]["tools"]),
                             ["join", "read", "send", "sessions"])


if __name__ == "__main__":
    unittest.main()
