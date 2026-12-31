"""Adding one stdio MCP server to a project for Claude Code and Codex (modding_harness.mcp_registration)."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from modding_harness import mcp_registration as reg

CMD = "C:\\Python\\python.exe"
ARGS = ["-B", "C:\\core\\modding_harness\\mailbox.py", "serve", "--label", "skyrim"]


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "game"
        self.root.mkdir()
        self.state = Path(self._tmp.name) / "state"

    def add(self, agent):
        return reg.add(self.root, agent, "agent-mailbox", CMD, ARGS, self.state)

    def remove(self, agent):
        return reg.remove(self.root, agent, "agent-mailbox", CMD, ARGS, self.state)


class Claude(Base):
    def test_a_new_project_gets_the_server_enabled_and_its_tools_allowed(self):
        self.add("claude")
        servers = json.loads((self.root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(servers["agent-mailbox"], {"type": "stdio", "command": CMD, "args": ARGS})
        local = json.loads((self.root / ".claude/settings.local.json").read_text(encoding="utf-8"))
        self.assertIn("agent-mailbox", local["enabledMcpjsonServers"])
        self.assertIn("mcp__agent-mailbox", local["permissions"]["allow"])
        self.assertEqual(reg.check(self.root, "claude", "agent-mailbox", CMD, ARGS), "ok")

    def test_other_servers_and_settings_are_kept(self):
        (self.root / ".mcp.json").write_text(json.dumps({"mcpServers": {"housecarl": {"type": "stdio",
                                                                                     "command": "x"}}}))
        (self.root / ".claude").mkdir()
        (self.root / ".claude/settings.local.json").write_text(json.dumps(
            {"enabledMcpjsonServers": ["housecarl"], "permissions": {"allow": ["Bash(git status)"]}, "model": "opus"}))
        self.add("claude")
        servers = json.loads((self.root / ".mcp.json").read_text())["mcpServers"]
        self.assertEqual(sorted(servers), ["agent-mailbox", "housecarl"])
        local = json.loads((self.root / ".claude/settings.local.json").read_text())
        self.assertEqual(local["model"], "opus")
        self.assertEqual(local["enabledMcpjsonServers"], ["housecarl", "agent-mailbox"])
        self.assertEqual(local["permissions"]["allow"], ["Bash(git status)", "mcp__agent-mailbox"])

    def test_adding_twice_changes_nothing_the_second_time(self):
        self.add("claude")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(self.add("claude"), [])
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_a_different_entry_of_the_same_name_is_refused_and_left_alone(self):
        (self.root / ".mcp.json").write_text(json.dumps({"mcpServers": {"agent-mailbox": {"command": "other"}}}))
        before = (self.root / ".mcp.json").read_bytes()
        with self.assertRaises(reg.Refused):
            self.add("claude")
        self.assertEqual((self.root / ".mcp.json").read_bytes(), before)
        self.assertEqual(reg.check(self.root, "claude", "agent-mailbox", CMD, ARGS), "different")

    def test_removal_restores_the_original_bytes(self):
        original = b'{\n    "mcpServers": {"housecarl": {"command": "x"}}\n}\n'
        (self.root / ".mcp.json").write_bytes(original)
        self.add("claude")
        self.remove("claude")
        self.assertEqual((self.root / ".mcp.json").read_bytes(), original)
        self.assertFalse((self.root / ".claude/settings.local.json").exists())

    def test_removal_after_other_edits_takes_out_only_this_entry(self):
        self.add("claude")
        path = self.root / ".mcp.json"
        data = json.loads(path.read_text())
        data["mcpServers"]["later"] = {"command": "y"}
        path.write_text(json.dumps(data))
        self.remove("claude")
        self.assertEqual(sorted(json.loads(path.read_text())["mcpServers"]), ["later"])

    def test_removing_an_entry_this_tool_does_not_own_is_refused(self):
        (self.root / ".mcp.json").write_text(json.dumps({"mcpServers": {"agent-mailbox": {"command": "other"}}}))
        with self.assertRaises(reg.Refused):
            self.remove("claude")

    def test_a_file_that_is_not_json_is_refused_and_left_alone(self):
        (self.root / ".mcp.json").write_text("{ broken")
        with self.assertRaises(reg.Refused):
            self.add("claude")
        self.assertEqual((self.root / ".mcp.json").read_text(), "{ broken")

    def test_crlf_files_stay_crlf(self):
        (self.root / ".mcp.json").write_bytes(b'{\r\n  "mcpServers": {}\r\n}\r\n')
        self.add("claude")
        data = (self.root / ".mcp.json").read_bytes()
        self.assertIn(b"\r\n", data)
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))

    def test_a_backup_of_each_changed_file_is_kept(self):
        (self.root / ".mcp.json").write_text('{"mcpServers": {}}')
        self.add("claude")
        backups = list((self.state / "config-backups").glob("*.mcp.json*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), '{"mcpServers": {}}')


class FileModes(Base):
    @unittest.skipUnless(os.name == "nt", "Windows does not replace a read-only file")
    def test_a_read_only_settings_file_is_left_alone_and_no_copy_stays_beside_it(self):
        config = self.root / ".mcp.json"
        config.write_text("{}\n", encoding="utf-8")
        config.chmod(0o444)
        self.addCleanup(config.chmod, 0o666)
        with self.assertRaises(OSError):
            self.add("claude")
        self.assertEqual(config.read_text(encoding="utf-8"), "{}\n")
        self.assertEqual([p.name for p in self.root.iterdir() if "part" in p.name], [])

    @unittest.skipIf(os.name == "nt", "file modes and plain links are POSIX here")
    def test_a_private_settings_file_stays_private_and_a_linked_one_stays_a_link(self):
        real = self.root / "kept-elsewhere.json"
        real.write_text('{"env": {"KEY": "value"}}\n', encoding="utf-8")
        real.chmod(0o600)
        local = self.root / ".claude/settings.local.json"
        local.parent.mkdir()
        local.symlink_to(real)
        self.add("claude")
        backups = [p for p in self.state.rglob("*settings.local.json") if "config-backups" in str(p)]
        self.assertTrue(local.is_symlink())
        self.assertIn("agent-mailbox", real.read_text(encoding="utf-8"))
        self.assertEqual({p.stat().st_mode & 0o777 for p in (real, *backups)}, {0o600})
        self.remove("claude")
        self.assertTrue(local.is_symlink())
        self.assertEqual(real.stat().st_mode & 0o777, 0o600)


class Antigravity(Base):
    FILE = ".agents/mcp_config.json"

    def servers(self):
        return json.loads((self.root / self.FILE).read_text(encoding="utf-8"))["mcpServers"]

    def test_the_server_is_added_beside_the_others_and_nothing_else_is_touched(self):
        (self.root / ".agents").mkdir()
        (self.root / self.FILE).write_text(json.dumps({"mcpServers": {"housecarl": {"command": "x"}}, "other": 1}))
        changed = self.add("antigravity")
        self.assertEqual(changed, [str(self.root / self.FILE)])
        self.assertEqual(self.servers(), {"housecarl": {"command": "x"},
                                          "agent-mailbox": {"command": CMD, "args": ARGS}})
        self.assertEqual(json.loads((self.root / self.FILE).read_text())["other"], 1)
        self.assertEqual([p.name for p in self.root.iterdir()], [".agents"])
        self.assertEqual(reg.check(self.root, "antigravity", "agent-mailbox", CMD, ARGS), "ok")

    def test_adding_twice_changes_nothing_and_a_new_interpreter_updates_its_own_entry(self):
        self.assertEqual(reg.check(self.root, "antigravity", "agent-mailbox", CMD, ARGS, self.state), "missing")
        self.add("antigravity")
        self.assertEqual(self.add("antigravity"), [])
        self.assertEqual(reg.check(self.root, "antigravity", "agent-mailbox", "new", ARGS, self.state), "outdated")
        reg.add(self.root, "antigravity", "agent-mailbox", "new", ARGS, self.state)
        self.assertEqual(self.servers()["agent-mailbox"]["command"], "new")

    def test_an_entry_or_a_file_it_did_not_write_is_refused_and_left_alone(self):
        (self.root / ".agents").mkdir()
        for text in (json.dumps({"mcpServers": {"agent-mailbox": {"command": "other"}}}), "{ // a comment\n}",
                     '{"mcpServers": []}'):
            with self.subTest(text):
                (self.root / self.FILE).write_text(text)
                for act in (self.add, self.remove):
                    with self.assertRaises(reg.Refused):
                        act("antigravity")
                self.assertEqual((self.root / self.FILE).read_text(), text)

    def test_removal_restores_the_original_bytes_or_takes_out_only_this_entry(self):
        (self.root / ".agents").mkdir()
        original = b'{\r\n    "mcpServers": {"housecarl": {"command": "x"}}\r\n}\r\n'
        (self.root / self.FILE).write_bytes(original)
        self.add("antigravity")
        self.assertEqual(self.remove("antigravity"), [str(self.root / self.FILE)])
        self.assertEqual((self.root / self.FILE).read_bytes(), original)
        self.add("antigravity")
        data = json.loads((self.root / self.FILE).read_text())
        data["mcpServers"]["later"] = {"command": "y"}
        (self.root / self.FILE).write_text(json.dumps(data))
        self.remove("antigravity")
        self.assertEqual(sorted(self.servers()), ["housecarl", "later"])
        self.assertEqual(self.remove("antigravity"), [])


class OpenCode(Base):
    """One JSON file as well (see Antigravity), in OpenCode's own shape and beside the project's opencode.json."""
    FILE = ".opencode/opencode.json"

    def test_the_server_is_added_updated_and_taken_out_again(self):
        (self.root / "opencode.json").write_text('{"model": "x"}')
        self.assertEqual(self.add("opencode"), [str(self.root / self.FILE)])
        self.assertEqual(json.loads((self.root / self.FILE).read_text(encoding="utf-8")),
                         {"$schema": "https://opencode.ai/config.json",
                          "mcp": {"agent-mailbox": {"type": "local", "command": [CMD] + ARGS, "enabled": True}}})
        self.assertTrue((self.root / self.FILE).read_text(encoding="utf-8").startswith('{\n  "$schema"'))   # as OpenCode puts it
        self.assertEqual(self.add("opencode"), [])
        self.assertEqual(reg.check(self.root, "opencode", "agent-mailbox", "new", ARGS, self.state), "outdated")
        self.remove("opencode")
        self.assertFalse((self.root / self.FILE).exists())
        self.assertEqual((self.root / "opencode.json").read_text(), '{"model": "x"}')

    def test_an_entry_it_did_not_write_is_left_alone(self):
        (self.root / ".opencode").mkdir()
        text = json.dumps({"mcp": {"agent-mailbox": {"type": "remote", "url": "x"}}})
        (self.root / self.FILE).write_text(text)
        for act in (self.add, self.remove):
            with self.assertRaises(reg.Refused):
                act("opencode")
        self.assertEqual((self.root / self.FILE).read_text(), text)

    def test_switched_off_the_way_opencode_does_it_stays_off_and_can_be_taken_out(self):
        self.add("opencode")
        data = json.loads((self.root / self.FILE).read_text(encoding="utf-8"))
        data["mcp"]["agent-mailbox"]["enabled"] = False
        (self.root / self.FILE).write_text(json.dumps(data))
        self.assertEqual(reg.check(self.root, "opencode", "agent-mailbox", CMD, ARGS, self.state), "ok")
        self.assertEqual(self.add("opencode"), [])
        self.assertIs(json.loads((self.root / self.FILE).read_text())["mcp"]["agent-mailbox"]["enabled"], False)
        self.assertEqual(reg.add(self.root, "opencode", "agent-mailbox", "new", ARGS, self.state), [str(self.root / self.FILE)])
        entry = json.loads((self.root / self.FILE).read_text())["mcp"]["agent-mailbox"]
        self.assertEqual((entry["command"][0], entry["enabled"]), ("new", False))       # brought up to date, still off
        for number, switch in enumerate((True, None)):                                  # on again, or the switch taken out
            data = json.loads((self.root / self.FILE).read_text())
            data["mcp"]["agent-mailbox"].pop("enabled")
            data["mcp"]["agent-mailbox"].update({} if switch is None else {"enabled": switch})
            (self.root / self.FILE).write_text(json.dumps(data))
            command = "newer{}".format(number)
            self.assertEqual(reg.add(self.root, "opencode", "agent-mailbox", command, ARGS, self.state), [str(self.root / self.FILE)])
            entry = json.loads((self.root / self.FILE).read_text())["mcp"]["agent-mailbox"]
            self.assertEqual((entry["command"][0], entry["enabled"]), (command, True))
        self.remove("opencode")
        self.assertNotIn("agent-mailbox", (self.root / self.FILE).read_text() if (self.root / self.FILE).exists() else "")


class EveryHost(Base):
    def test_removed_after_an_edit_of_the_users_and_an_update_leaves_the_edit_and_no_entry(self):
        """The file as it was before the update holds this tool's own entry: it is no original to go back to."""
        files = {"claude": ".mcp.json", "antigravity": ".agents/mcp_config.json", "opencode": ".opencode/opencode.json",
                 "codex": ".codex/config.toml"}
        for host, rel in files.items():
            with self.subTest(host):
                self.add(host)
                path = self.root / rel
                if host == "codex":
                    path.write_text(path.read_text(encoding="utf-8") + '\n[mcp_servers.mine]\ncommand = "x"\n', encoding="utf-8")
                else:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    data["mcp" if host == "opencode" else "mcpServers"]["mine"] = {"command": "x"}
                    path.write_text(json.dumps(data), encoding="utf-8")
                reg.add(self.root, host, "agent-mailbox", "new", ARGS, self.state)
                self.assertIn("new", path.read_text(encoding="utf-8"))
                reg.remove(self.root, host, "agent-mailbox", "new", ARGS, self.state)
                text = path.read_text(encoding="utf-8")
                self.assertIn("mine", text)
                self.assertNotIn("agent-mailbox", text)


class Codex(Base):
    def config(self):
        return (self.root / ".codex/config.toml").read_text(encoding="utf-8")

    def test_the_server_is_appended_with_its_tools_approved(self):
        (self.root / ".codex").mkdir()
        (self.root / ".codex/config.toml").write_text('[mcp_servers.housecarl]\ncommand = "x"\n')
        self.add("codex")
        text = self.config()
        self.assertTrue(text.startswith('[mcp_servers.housecarl]\ncommand = "x"\n'))
        self.assertIn('[mcp_servers.agent-mailbox]\n', text)
        self.assertIn('command = "C:\\\\Python\\\\python.exe"\n', text)
        self.assertIn('default_tools_approval_mode = "approve"\n', text)
        self.assertEqual(reg.check(self.root, "codex", "agent-mailbox", CMD, ARGS), "ok")

    def test_the_block_parses_as_toml_where_a_parser_exists(self):
        try:
            import tomllib
        except ImportError:
            self.skipTest("tomllib arrived in Python 3.11")
        self.add("codex")
        parsed = tomllib.loads(self.config())["mcp_servers"]["agent-mailbox"]
        self.assertEqual(parsed, {"command": CMD, "args": ARGS, "default_tools_approval_mode": "approve"})

    def test_adding_twice_changes_nothing_the_second_time(self):
        self.add("codex")
        before = self.config()
        self.assertEqual(self.add("codex"), [])
        self.assertEqual(self.config(), before)

    def test_a_table_of_the_same_name_written_by_someone_else_is_refused(self):
        (self.root / ".codex").mkdir()
        for text in ('[mcp_servers.agent-mailbox]\ncommand = "other"\n',
                     '[mcp_servers."agent-mailbox"]\ncommand = "other"\n',
                     '[mcp_servers]\nagent-mailbox = { command = "other" }\n'):
            (self.root / ".codex/config.toml").write_text(text)
            with self.assertRaises(reg.Refused, msg=text):
                self.add("codex")
            self.assertEqual(self.config(), text)

    def test_removal_restores_the_original_bytes(self):
        (self.root / ".codex").mkdir()
        original = b'model = "x"\r\n[mcp_servers.housecarl]\r\ncommand = "x"'          # CRLF, no final newline
        (self.root / ".codex/config.toml").write_bytes(original)
        self.add("codex")
        self.assertNotIn(b"\n", (self.root / ".codex/config.toml").read_bytes().replace(b"\r\n", b""))
        self.remove("codex")
        self.assertEqual((self.root / ".codex/config.toml").read_bytes(), original)

    def test_a_setting_the_user_added_to_the_server_stops_the_removal(self):
        """Without its header the setting would land in the table above, or a sub-table would be a server without a command."""
        (self.root / ".codex").mkdir()
        path = self.root / ".codex/config.toml"
        for added in ('env = { TOKEN = "t" }\n', '\n# mine\nstartup_timeout_sec = 20\n',
                      '\n[mcp_servers.agent-mailbox.env]\nTOKEN = "t"\n'):
            with self.subTest(added=added):
                path.write_text("[features]\nx = true\n", encoding="utf-8")
                self.add("codex")
                path.write_text(path.read_text(encoding="utf-8") + added, encoding="utf-8")
                before = path.read_bytes()
                with self.assertRaises(reg.Refused):
                    self.remove("codex")
                self.assertEqual(path.read_bytes(), before)

    def test_a_table_the_user_added_after_the_server_does_not_stop_the_removal(self):
        self.add("codex")
        path = self.root / ".codex/config.toml"
        path.write_text(path.read_text(encoding="utf-8") + "\n# mine\n[features]\nx = true\n", encoding="utf-8")
        self.remove("codex")
        self.assertEqual(path.read_text(encoding="utf-8").strip(), "# mine\n[features]\nx = true")

    def test_removal_after_other_edits_takes_out_only_the_block(self):
        self.add("codex")
        path = self.root / ".codex/config.toml"
        path.write_text(self.config() + '\n[mcp_servers.later]\ncommand = "y"\n')
        self.remove("codex")
        self.assertNotIn("agent-mailbox", self.config())
        self.assertIn("[mcp_servers.later]", self.config())

    def test_a_changed_block_is_not_removed(self):
        self.add("codex")
        path = self.root / ".codex/config.toml"
        path.write_text(self.config().replace("approve", "prompt"))
        with self.assertRaises(reg.Refused):
            self.remove("codex")


class Hosts(Base):
    def test_an_equal_entry_the_user_already_had_is_not_removed(self):
        for host, file in reg.ONE_FILE.items() | {("claude", ".mcp.json")}:
            with self.subTest(host=host):
                self.add(host)
                path = self.root / file
                theirs = path.read_bytes()
                self.remove(host)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(theirs)
                self.add(host)
                self.assertNotIn(str(path), self.remove(host))
                self.assertEqual(path.read_bytes(), theirs)
                local = self.root / ".claude/settings.local.json"       # what this tool did add there still goes
                self.assertFalse(host == "claude" and local.exists() and b"agent-mailbox" in local.read_bytes())

    def test_an_unknown_host_is_refused(self):
        with self.assertRaises(reg.Refused):
            reg.add(self.root, "notepad", "agent-mailbox", CMD, ARGS, self.state)

    def test_a_name_that_is_not_a_plain_key_is_refused(self):
        with self.assertRaises(reg.Refused):
            reg.add(self.root, "codex", 'bad"]\n[x', CMD, ARGS, self.state)


class ReviewFixes(Base):
    def test_removal_keeps_settings_the_user_had_before(self):
        (self.root / ".claude").mkdir()
        (self.root / ".claude/settings.local.json").write_text(json.dumps(
            {"enabledMcpjsonServers": ["agent-mailbox"], "permissions": {"allow": ["mcp__agent-mailbox"]}}))
        self.add("claude")
        (self.root / ".mcp.json").write_text(json.dumps(json.loads((self.root / ".mcp.json").read_text())))
        self.remove("claude")
        local = json.loads((self.root / ".claude/settings.local.json").read_text())
        self.assertEqual(local["enabledMcpjsonServers"], ["agent-mailbox"])
        self.assertEqual(local["permissions"]["allow"], ["mcp__agent-mailbox"])

    def test_a_changed_interpreter_updates_this_tools_own_entry(self):
        for agent in ("claude", "codex"):
            self.add(agent)
            changed = reg.add(self.root, agent, "agent-mailbox", "D:\\Py\\python.exe", ARGS, self.state)
            self.assertTrue(changed, agent)
            self.assertEqual(reg.check(self.root, agent, "agent-mailbox", "D:\\Py\\python.exe", ARGS), "ok")

    def test_an_inline_mcp_servers_table_is_refused(self):
        (self.root / ".codex").mkdir()
        text = 'mcp_servers = { other = { command = "x" } }\n'
        (self.root / ".codex/config.toml").write_text(text)
        with self.assertRaises(reg.Refused):
            self.add("codex")
        self.assertEqual((self.root / ".codex/config.toml").read_text(), text)

    def test_unusual_characters_in_a_path_still_make_valid_toml(self):
        try:
            import tomllib
        except ImportError:
            self.skipTest("tomllib arrived in Python 3.11")
        odd = ["C:\\Users\\J\u00f6rg \"Q\"\\\U0001F600\\mailbox.py", "a\x7fb", "tab\there"]
        reg.add(self.root, "codex", "agent-mailbox", "C:\\P\u00fd\\python.exe", odd, self.state)
        parsed = tomllib.loads((self.root / ".codex/config.toml").read_text(encoding="utf-8"))
        self.assertEqual(parsed["mcp_servers"]["agent-mailbox"]["args"], odd)

    def test_a_block_the_user_extended_is_not_rewritten(self):
        self.add("codex")
        path = self.root / ".codex/config.toml"
        text = path.read_text().replace("args = ", 'env = { A = "1" }\nargs = ')
        path.write_text(text)
        with self.assertRaises(reg.Refused):
            reg.add(self.root, "codex", "agent-mailbox", "D:\\Py\\python.exe", ARGS, self.state)
        self.assertEqual(path.read_text(), text)

    def test_removal_after_two_adds_with_an_edit_between_takes_out_what_the_first_added(self):
        self.add("claude")
        local = self.root / ".claude/settings.local.json"
        data = json.loads(local.read_text())
        data["model"] = "opus"
        local.write_text(json.dumps(data))
        reg.add(self.root, "claude", "agent-mailbox", "D:\\Py\\python.exe", ARGS, self.state)
        reg.remove(self.root, "claude", "agent-mailbox", "D:\\Py\\python.exe", ARGS, self.state)
        data = json.loads(local.read_text())
        self.assertNotIn("agent-mailbox", data.get("enabledMcpjsonServers", []))
        self.assertNotIn("mcp__agent-mailbox", data.get("permissions", {}).get("allow", []))
        self.assertEqual(data["model"], "opus")

    def test_check_with_state_calls_this_tools_old_entry_outdated(self):
        self.add("claude")
        self.assertEqual(reg.check(self.root, "claude", "agent-mailbox", "D:\\new.exe", ARGS, self.state), "outdated")


if __name__ == "__main__":
    unittest.main()
