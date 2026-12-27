// The agent mailbox inside OpenCode (V1 plugin). OpenCode opens no port and names no session to an MCP server, so this
// plugin does both halves from inside: it adds the session to each mailbox tool call, and gives sessions their mail with
// OpenCode's own promptAsync, which starts an idle session and joins a busy one at its next step (measured, 1.18.34).
// The store, the limits and the wording live in mailbox.py; see opencode_sessions.py for the lines exchanged with it.
//
// It runs the program that the mailbox's MCP entry names, with `carry` instead of `serve`: no entry, no mail.
import { spawn } from "node:child_process"

const RESTART_MS = 60_000

export function createMailbox({ server = "agent-mailbox", argv = process.argv, now = Date.now } = {}) {
  // `opencode run` ends with its one turn: a message given to it could be lost, so it only names its session.
  const window = !argv.slice(1).includes("run")
  return async ({ client }) => {
    const sessions = new Map(), roots = new Map()
    let entry = null, child = null, started = -Infinity, closed = false

    const tell = row => { try { child?.stdin.write(JSON.stringify(row) + "\n") } catch { /* its exit is handled below */ } }

    // A subagent's session belongs to the one that started it: that is the conversation the user sees.
    async function root(id) {
      if (roots.has(id)) return roots.get(id)
      let at = id
      try {
        for (let up = 0; up < 8; up++) {
          const parent = (await client.session.get({ path: { id: at } }))?.data?.parentID
          if (!parent) { roots.set(id, at); return at }
          at = parent
        }
      } catch { /* not known just now: the next call asks again */ }
      return at
    }

    async function give(row) {
      const known = sessions.get(row.session)
      let ok = false
      if (known) {
        try {
          const answer = await client.session.promptAsync({
            path: { id: row.session },
            body: { agent: known.agent, model: known.model, parts: [{ type: "text", text: row.text }] },
          })
          ok = !answer?.error
        } catch { ok = false }
      }
      tell({ ack: row.n, ok })
    }

    function start() {
      const at = entry?.command?.indexOf("serve") ?? -1
      if (!window || closed || child || at < 1 || now() - started < RESTART_MS) return
      started = now()
      const mine = spawn(entry.command[0], [...entry.command.slice(1, at), "carry"], {
        stdio: ["pipe", "pipe", "ignore"], windowsHide: true, env: { ...process.env, ...entry.environment },
      })
      child = mine
      const over = () => { if (child === mine) child = null }
      mine.on("error", over)
      mine.on("exit", over)
      mine.stdin.on("error", () => {})
      let rest = ""
      mine.stdout.setEncoding("utf8")
      mine.stdout.on("data", data => {
        const lines = (rest + data).split("\n")
        rest = lines.pop()
        for (const line of lines) {
          let row
          try { row = JSON.parse(line) } catch { continue }
          if (row && typeof row.session === "string" && typeof row.text === "string") give(row)
        }
      })
      mine.unref?.()
      for (const [id, s] of sessions) tell({ active: id, title: s.title, state: s.state })
    }

    return {
      config: async config => {
        const found = config?.mcp?.[server]
        entry = found?.enabled !== false && Array.isArray(found?.command) ? found : null
      },
      "chat.message": async input => {
        const id = input.sessionID
        if (await root(id) !== id) return
        const s = sessions.get(id) ?? { title: "" }
        sessions.delete(id)                             // the one in use is the last one in the map
        sessions.set(id, Object.assign(s, { agent: input.agent ?? s.agent, model: input.model ?? s.model, state: "busy" }))
        if (!s.title) {
          try { s.title = (await client.session.get({ path: { id } }))?.data?.title ?? "" } catch { /* later */ }
        }
        if (child) tell({ active: id, title: s.title, state: s.state })
        else start()
      },
      "tool.execute.before": async (input, output) => {
        if (!input.tool.startsWith(server + "_")) return
        output.args = Object.assign(output.args ?? {}, { _session: await root(input.sessionID) })
      },
      event: async ({ event }) => {
        const p = event.properties ?? {}, id = p.sessionID ?? p.info?.id, s = sessions.get(id)
        if (event.type === "session.deleted") {
          roots.delete(id)
          if (sessions.delete(id)) tell({ gone: id })
        } else if (s && (event.type === "session.updated" || event.type === "session.status")) {
          const title = p.info?.title ?? s.title
          const state = p.status ? (p.status.type === "idle" ? "idle" : "busy") : s.state
          if (title !== s.title || state !== s.state) {
            Object.assign(s, { title, state })
            tell({ session: id, title, state })
          }
        }
      },
      dispose: async () => {
        closed = true
        try { child?.stdin.end() } catch { /* already gone */ }
      },
    }
  }
}
