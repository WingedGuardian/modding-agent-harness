// The agent mailbox inside OpenCode (V1 plugin). OpenCode opens no port and names no session to an MCP server, so this
// plugin does both halves from inside: it adds the session to each mailbox tool call, and gives sessions their mail with
// OpenCode's own promptAsync, which starts an idle session and joins a busy one at its next step (measured, 1.18.34).
// The store, the limits and the wording live in mailbox.py; see opencode_sessions.py for the lines exchanged with it.
//
// It runs the program that the mailbox's MCP entry names, with `carry` instead of `serve`: no entry, no mail.
import { spawn } from "node:child_process"

const RESTART_MS = 60_000
const ARRIVES_MS = 5_000

export function createMailbox({ server = "agent-mailbox", argv = process.argv, now = Date.now, arrivesMs = ARRIVES_MS } = {}) {
  // `opencode run` ends with its one turn: a message given to it could be lost, so it only names its session.
  const window = !argv.slice(1).includes("run")
  return async ({ client }) => {
    const sessions = new Map(), roots = new Map()
    let entry = null, child = null, started = -Infinity, closed = false
    let expected = null                                 // the message that is being given: { session, text, over }

    const tell = row => { try { child?.stdin.write(JSON.stringify(row) + "\n") } catch { /* its exit is handled below */ } }

    // A subagent's session belongs to the one that started it: that is the conversation the user sees. "": not known.
    async function root(id) {
      if (roots.has(id)) return roots.get(id)
      let at = id
      try {
        for (let up = 0; up < 8; up++) {
          const found = (await client.session.get({ path: { id: at } }))?.data
          if (!found) return ""                         // the next call asks again
          if (!found.parentID) { roots.set(id, at); return at }
          at = found.parentID
        }
      } catch { /* the next call asks again */ }
      return ""
    }

    // OpenCode answers "accepted" before it has looked at the prompt, and drops one for an agent that is gone (measured,
    // 1.18.34). So a message counts as given once it shows up in the session, as not given when the session reports an
    // error first, and otherwise as not known.
    async function give(row) {
      const known = sessions.get(row.session)
      if (!known) return tell({ ack: row.n, ok: false })
      let timer
      const seen = new Promise(over => {
        expected = { session: row.session, text: row.text, over }
        timer = setTimeout(over, arrivesMs, null)
      })
      let ok = false
      try {
        const answer = await client.session.promptAsync({
          path: { id: row.session },
          // A synthetic part is not shown: how to treat the message is for the agent, not for the user.
          body: { agent: known.agent, model: known.model,
                  parts: [{ type: "text", text: row.text }, { type: "text", text: row.rule, synthetic: true }] },
        })
        if (!answer?.error) ok = await seen
      } catch { /* not given */ }
      clearTimeout(timer)
      expected = null
      if (ok === false) known.agent = known.model = undefined   // perhaps gone: next time OpenCode's own choice
      tell({ ack: row.n, ok })
    }

    function start() {
      const at = entry?.command?.indexOf("serve") ?? -1
      if (!window || closed || child || at < 1 || now() - started < RESTART_MS) return
      started = now()
      let mine
      try {
        mine = spawn(entry.command[0], [...entry.command.slice(1, at), "carry"], {
          stdio: ["pipe", "pipe", "ignore"], windowsHide: true, env: { ...process.env, ...entry.environment },
        })
      } catch { return }                                // thrown from here it would stop the user's own message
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
          if (row && typeof row.session === "string" && typeof row.text === "string" && typeof row.rule === "string") give(row)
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
      "chat.message": async (input, output) => {
        const id = input.sessionID
        if (expected?.session === id && output?.parts?.some(part => part.text === expected.text)) expected.over(true)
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
        if (event.type === "session.error" && expected?.session === id) expected.over(false)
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
