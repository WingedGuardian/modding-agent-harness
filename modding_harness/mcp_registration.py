"""Add, check or remove one stdio MCP server in a project's agent configuration, standard library only.

Claude Code: `<root>/.mcp.json` (`mcpServers.<name>`) plus `<root>/.claude/settings.local.json`, which enables the
server (`enabledMcpjsonServers`) and allows its tools (`permissions.allow` gets `mcp__<name>`). Without those two,
Claude Code asks before starting a project server and again before each call.

Codex: `<root>/.codex/config.toml` gets one table, `[mcp_servers.<name>]`, appended as a marked block with
`default_tools_approval_mode = "approve"`. Without that, `codex exec` refuses every call to the server ("requires
approval, but approval policy is never"; measured on Codex 0.179). Python 3.10 has no TOML parser, so the file is
never re-serialised: the block is appended as text and recognised as text, and a table of the same name written by
anyone else is refused, never merged.

Every write keeps a backup of the file it changes and a receipt (the file's hash before and after). Removal puts the
original bytes back when the file is still exactly as this tool left it, and otherwise takes out only its own entry.
An entry of the same name that differs from the one asked for is never changed or removed. Line endings are kept.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

HOSTS = ("claude", "codex")
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MARK = "# {}: added by modding-agent-harness mcp_registration; remove it with the same tool"


class Refused(Exception):
    """The change is not made; the message says why."""


def _sha(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def _read(path: Path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _newline(data) -> bytes:
    return b"\r\n" if data and b"\r\n" in data else b"\n"


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(".part-" + uuid.uuid4().hex)
    with open(part, "xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(part, path)
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _receipt_path(state: Path, agent, name, rel) -> Path:
    return Path(state) / "receipts" / "{}-{}-{}.json".format(agent, name, re.sub(r"[^A-Za-z0-9._-]", "_", rel))


def _commit(root: Path, state: Path, agent, name, changes) -> list:
    """changes: [(rel, before bytes or None, after bytes)]. Back up, write, then record the receipt."""
    stamp = datetime.datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:6]
    done = []
    for rel, before, after in changes:
        path = root / rel
        backup = None
        if before is not None:
            backup = Path(state) / "config-backups" / "{}-{}".format(stamp, rel.replace("/", "_"))
            backup.parent.mkdir(parents=True, exist_ok=True)
            _write(backup, before)
        _write(path, after)
        receipt = _receipt_path(state, agent, name, rel)
        receipt.parent.mkdir(parents=True, exist_ok=True)
        _write(receipt, (json.dumps({"path": str(path), "before": _sha(before), "after": _sha(after),
                                      "backup": str(backup) if backup else None}, indent=1) + "\n").encode("utf-8"))
        done.append(str(path))
    return done


def _restore(root: Path, state: Path, agent, name, rel):
    """Put back the original bytes when the file is exactly as our write left it; True when that happened."""
    receipt = _receipt_path(state, agent, name, rel)
    try:
        rec = json.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    path = root / rel
    if _sha(_read(path)) != rec.get("after"):
        return False
    if rec.get("before") is None:
        path.unlink(missing_ok=True)
    else:
        original = _read(Path(rec["backup"])) if rec.get("backup") else None
        if original is None or _sha(original) != rec["before"]:
            return False
        _write(path, original)
    receipt.unlink(missing_ok=True)
    return True


# --------------------------------------------------------------------------- Claude Code (JSON)

def _load_json(data, rel):
    if data is None:
        return {}
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        raise Refused("{} is not valid JSON; fix it by hand first".format(rel)) from None
    if not isinstance(value, dict):
        raise Refused("{} does not hold a JSON object".format(rel))
    return value


def _dump_json(value, like) -> bytes:
    text = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    return text.encode("utf-8").replace(b"\n", _newline(like))


def _claude_plan(root: Path, name, entry):
    """-> (changes, state) where state is ok | missing | different."""
    mcp_rel, local_rel = ".mcp.json", ".claude/settings.local.json"
    mcp_raw, local_raw = _read(root / mcp_rel), _read(root / local_rel)
    mcp, local = _load_json(mcp_raw, mcp_rel), _load_json(local_raw, local_rel)
    servers = mcp.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise Refused("{} has an mcpServers value that is not an object".format(mcp_rel))
    present = servers.get(name)
    if present is not None and present != entry:
        return [], "different"
    changes = []
    if present is None:
        mcp.setdefault("mcpServers", {})[name] = entry
        changes.append((mcp_rel, mcp_raw, _dump_json(mcp, mcp_raw)))
    enabled = local.get("enabledMcpjsonServers", [])
    perms = local.get("permissions", {})
    allow = perms.get("allow", []) if isinstance(perms, dict) else None
    if not isinstance(enabled, list) or not isinstance(allow, list):
        raise Refused("{} has enabledMcpjsonServers or permissions.allow that is not a list".format(local_rel))
    tool = "mcp__" + name
    if name not in enabled or tool not in allow:
        if name not in enabled:
            local["enabledMcpjsonServers"] = enabled + [name]
        if tool not in allow:
            local.setdefault("permissions", {})["allow"] = allow + [tool]
        changes.append((local_rel, local_raw, _dump_json(local, local_raw)))
    return changes, "ok" if not changes else "missing"


def _claude_remove(root: Path, state: Path, name, entry) -> list:
    mcp_rel, local_rel = ".mcp.json", ".claude/settings.local.json"
    mcp_raw = _read(root / mcp_rel)
    mcp = _load_json(mcp_raw, mcp_rel)
    present = mcp.get("mcpServers", {}).get(name) if isinstance(mcp.get("mcpServers"), dict) else None
    if present is not None and present != entry:
        raise Refused("the {} entry in {} is not the one this tool wrote; not removed".format(name, mcp_rel))
    done = []
    if present is not None:
        if not _restore(root, state, "claude", name, mcp_rel):
            del mcp["mcpServers"][name]
            _write(root / mcp_rel, _dump_json(mcp, mcp_raw))
        done.append(str(root / mcp_rel))
    local_raw = _read(root / local_rel)
    if local_raw is not None and not _restore(root, state, "claude", name, local_rel):
        local = _load_json(local_raw, local_rel)
        changed = False
        if isinstance(local.get("enabledMcpjsonServers"), list) and name in local["enabledMcpjsonServers"]:
            local["enabledMcpjsonServers"] = [s for s in local["enabledMcpjsonServers"] if s != name]
            changed = True
        allow = local.get("permissions", {}).get("allow") if isinstance(local.get("permissions"), dict) else None
        if isinstance(allow, list) and "mcp__" + name in allow:
            local["permissions"]["allow"] = [a for a in allow if a != "mcp__" + name]
            changed = True
        if changed:
            _write(root / local_rel, _dump_json(local, local_raw))
            done.append(str(root / local_rel))
    elif local_raw is not None:
        done.append(str(root / local_rel))
    return done


# --------------------------------------------------------------------------- Codex (TOML text)

def _block(name, command, args, nl: bytes) -> bytes:
    lines = [MARK.format(name), "[mcp_servers.{}]".format(name), "command = " + json.dumps(command),
             "args = " + json.dumps(list(args)), 'default_tools_approval_mode = "approve"']
    return nl.join(line.encode("utf-8") for line in lines) + nl


def _foreign(text: str, name) -> bool:
    key = r'(?:"{0}"|\'{0}\'|{0})'.format(re.escape(name))
    header = re.compile(r"^\s*\[\s*mcp_servers\s*\.\s*" + key + r"\s*[\].]", re.M)
    assign = re.compile(r"^\s*(?:mcp_servers\s*\.\s*)?" + key + r"\s*[=.]", re.M)
    return bool(header.search(text) or assign.search(text))


def _codex_plan(root: Path, name, command, args):
    rel = ".codex/config.toml"
    raw = _read(root / rel)
    data = raw or b""
    block = _block(name, command, args, _newline(raw))
    if block in data:
        rest = data.replace(block, b"")
        return ([], "ok") if not _foreign(rest.decode("utf-8", "replace"), name) else ([], "different")
    if _foreign(data.decode("utf-8", "replace"), name):
        return [], "different"
    nl = _newline(raw)
    prefix = b"" if not data or data.endswith(b"\n") else nl
    sep = nl if data else b""
    return [(rel, raw, data + prefix + sep + block)], "missing"


def _codex_remove(root: Path, state: Path, name, command, args) -> list:
    rel = ".codex/config.toml"
    raw = _read(root / rel)
    if raw is None:
        return []
    if _restore(root, state, "codex", name, rel):
        return [str(root / rel)]
    nl = _newline(raw)
    block = _block(name, command, args, nl)
    if block not in raw:
        if _foreign(raw.decode("utf-8", "replace"), name):
            raise Refused("the {} table in {} is not the one this tool wrote; not removed".format(name, rel))
        return []
    start = raw.index(block)
    end = start + len(block)
    if raw[:start].endswith(nl + nl):                   # the blank line `add` put before the block
        start -= len(nl)
    _write(root / rel, raw[:start] + raw[end:])
    return [str(root / rel)]


# --------------------------------------------------------------------------- public

def _check_args(agent, name):
    if agent not in HOSTS:
        raise Refused("unknown host {!r}; this tool knows {}".format(agent, ", ".join(HOSTS)))
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise Refused("a server name is 1-64 characters of letters, digits, '_' and '-'")


def _entry(command, args):
    return {"type": "stdio", "command": str(command), "args": [str(a) for a in args]}


def check(root, agent, name, command, args) -> str:
    """ok (present and identical), missing, or different (an entry of that name this tool did not write)."""
    _check_args(agent, name)
    root = Path(root)
    if agent == "claude":
        return _claude_plan(root, name, _entry(command, args))[1]
    return _codex_plan(root, name, str(command), [str(a) for a in args])[1]


def add(root, agent, name, command, args, state) -> list:
    """Register the server; returns the files changed ([] when it was already there). Refuses a different entry."""
    _check_args(agent, name)
    root = Path(root)
    if agent == "claude":
        changes, status = _claude_plan(root, name, _entry(command, args))
    else:
        changes, status = _codex_plan(root, name, str(command), [str(a) for a in args])
    if status == "different":
        raise Refused("{} already has a {} server that this tool did not write; reconcile it by hand".format(
            agent, name))
    return _commit(root, Path(state), agent, name, changes) if changes else []


def remove(root, agent, name, command, args, state) -> list:
    """Take the server out again; returns the files changed. Refuses an entry this tool did not write."""
    _check_args(agent, name)
    root = Path(root)
    if agent == "claude":
        return _claude_remove(root, Path(state), name, _entry(command, args))
    return _codex_remove(root, Path(state), name, str(command), [str(a) for a in args])
