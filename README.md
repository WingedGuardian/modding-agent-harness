# Modding agent harness

An offline Python 3.10–3.13 library shared by independently released game toolkits.
Game profiles own save membership, protected roots, rules and validators. Host
adapters own payload interpretation and transport. Neither belongs in preservation.

## Game launch consent

Agents must ask for fresh, launch-specific human approval immediately before each game run or restart, including headless and background tests. Reconfirm if preparation delays the launch. General testing approval, resource exemptions, prior sessions and generic continuation do not grant launch consent. State the game, mode, desktop and test profile/save; wait for the answer. See [AGENTS.md](AGENTS.md#game-launch-approval).

This is a host/agent behavior requirement. The current preservation API does not enforce game-process launch consent.

Toolkits that temporarily change game settings for an approved run can use the
[test context contract](docs/test-context.md) and its portable regression cases.

The v1 contracts distinguish policy, evaluation, preservation and validation.
Unknown tools warn and allow, with unguarded coverage. A profile that declares save
obligations must complete evaluation; an unguarded result refuses that work. Local
failed/partial restrictions also refuse, including permission prompts. Known malformed requests
must be reported as failed. Installation does not establish host hook trust.
`Dispatcher.pre` returns a deny immediately. An ask, from the profile or a local
restriction, can run on a human "yes", so it first passes the save-scope,
protected-store and typed-approval checks (any refusal wins over the ask) and has
its saves preserved; it is then returned with `preservation="verified"` and the
transaction ids in `Outcome.transactions`.
OpenCode profiles can supply `createGuard({isJudgedTool: tool => ...})` for
additional tools their adapter recognizes. It returns a boolean; classifier or
transport failure refuses those known calls. Other tools retain the unknown-tool
warning and allow behavior even when the receipt service is unavailable.

`SaveStore` records complete logical saves in immutable UUID transactions under
`.modding-agent-harness/backups/saves/`, retains backups permanently, verifies
source and stored bytes, and treats indexes as unnecessary. Directory fsync is
used on supporting POSIX filesystems; Windows CRT offers no directory equivalent.
Ordinary copying cannot atomically snapshot a concurrent native save writer.
Windows save and store comparisons recognize resolved extended drive and UNC
spellings; preservation retains the caller's physical path spelling for I/O.
Older transaction identity keys remain usable for selected recovery and source
revalidation; reading them never rewrites their immutable manifests.
In-place recovery requires a quiescent writer, backs up the complete current save,
and journals individual publications; publication of a pair is not atomic.
Entirely absent groups are rechecked independently of the pre-restore backup.
Every previously absent destination uses no-clobber publication; a counterpart
appearing during publication produces an accurately journalled partial failure.

Contributor resource limits are in [AGENTS.md](AGENTS.md): physical RAM is primary,
with a small fixed commit buffer. They govern agent development work, not the
library's callers, and are not propagated by runtime vendoring.

Run fixtures without installation or network:

    python -B -m unittest discover -s tests -v

Core fixtures do not certify host enforcement or native game round-trips.

The generic adapter contract works without `.claude`, `.codex`, or `.opencode`.
Run `python -B -m modding_harness.generic --workspace PATH capabilities` to see
its actual coverage. `toy-check --save-root PATH` reads a version 1 `Action`
JSON object on stdin and applies the toy third-game file policy. `--preview`
never preserves bytes or records an execution receipt. Game toolkits provide
their own policy callback to `generic.handle`; the toy policy is an example,
not a replacement for game rules. `examples/adapter.py` describes the host side.

## Starting an agent from the install folder

An agent loads its hooks and instructions from the folder it is started in. Started from the folder a terminal opens
in, it runs with no guards and none of the toolkit's text, and nothing inside the toolkit can notice. `modding_harness.launcher`
writes small scripts that change into the
install folder and then start an agent: `NAME` for bash and `NAME.ps1` run `NAME <agent> [args]` (or `NAME -- <command> [args]`
for any other command); `NAME.cmd` is plain cmd, with no PowerShell, and takes the program to run as its first word
(`NAME claude`). Microsoft documents `Restricted` as the default execution policy on Windows client PCs, which refuses every
`.ps1` (see `about_Execution_Policies`; not measured on a stock machine here), so the `.cmd` is the one that works there
without anyone loosening a setting; the `.ps1` needs PowerShell to allow local scripts (`RemoteSigned`).
The toolkit supplies the agent list (`write(workspace, out_dir, {"claude": "claude"})`, or the CLI with `--agent NAME=COMMAND`);
the core names none. It edits no PATH, no shell profile and no agent configuration, writes only the files it is asked for,
refuses to overwrite a file it did not write, and quotes the install path for each shell. Put the output folder on your
PATH yourself. If the install folder moves, the script says so and starts nothing; rewrite it.

`python -B -m modding_harness.charter [session-start|prompt] --workspace PATH` keeps a session's origin and its
ledger across context compaction for Claude Code and Codex, in `.agent-sessions/` (outside the guarded
`.modding-agent-harness/`; toolkits gitignore it). Register `prompt` on UserPromptSubmit: a session's first prompt
becomes `<session id>.md`, its origin (2 KiB cap, exclusive create), and every prompt then carries a one-line ledger
inventory plus the open rows (1.5 KiB; nothing at all while the ledger is empty). Register `session-start` on
SessionStart: both hosts run it with source `compact` after compaction, and it prints the origin and the whole open
ledger with the exact commands. The ledger (`modding_harness/ledger.py add|update|mission|list`, runnable as a plain
file) is an append-only `<session id>.ledger.jsonl`: one sentence per agreed item, an id, a status
(open/in_progress/done/absorbed/dropped) and evidence, which closing a row requires; a torn line is skipped and
counted. Give the hooks their own entries; on Codex set `additionalContextLimit` to about 4000. Only regular files
whose real path is inside the workspace are read or written. OpenCode is not covered yet.

`python -B modding_harness/find_session.py "<what was discussed>"` finds the past Claude Code or Codex session
where something was discussed, down to the passage. The search is obra/episodic-memory (MIT, local embeddings),
installed separately; this is the glue around it. It resolves the index directory itself (`EPISODIC_MEMORY_CONFIG_DIR`,
else `~/.local/share/episodic-memory-data`, else the tool's default), because the tool otherwise searches an empty
default index without saying so. It runs the incremental sync first, with summaries off, waits up to 240 s for it, and then searches
what is indexed. It never kills a slower sync, and starts it in its own process group, because a killed sync holds
its lock for ten minutes. A Windows SSH session still ends it with the session. A sync that is still running, skipped
or failed is reported on the first line as possibly stale. Then it runs a semantic search with subagent threads
excluded, shows an injected turn (instruction blocks, environment headers, task notifications) by the reply that followed it,
and groups the hits by session. Each session gets one block: date range, harness, project, first typed prompt, best passages with
transcript line ranges, and its resume command with the directory to run it from. When several sessions match, the output tells the agent to ask the
user for a separating detail rather than pick one. Use `--json` for data and `--no-sync` to skip the update. Exit codes
are 0 (found), 1 (none) and 2 (could not run, with the reason on stderr).

`coverage --session-id ID` reports receipt correlation and every unknown tool
occurrence. Commands, arguments, paths and environment are excluded; session
and call IDs are hashed. Missing/delayed post events, unsupported interception,
and unavailable logging remain distinct from successful checks. Source and
trust labels are caller declarations. Sparse repeat notices never discard the
underlying unknown occurrence count.

`upgrade.preview` compares a candidate hash inventory with installed bytes and
an optional verified previous inventory. It writes nothing: unchanged files and
verified owned replacements are distinguished from modified/unowned collisions,
local files are preserved, and retired files are retained. It never guesses which
notes belong to the toolkit. `merge_settings` prepares hook configuration while
retaining custom handlers and unrelated settings. Custom pre-tool handlers are
flagged for ordered-dispatch review; host hook-list order is not synchronization.

`stage_review_bundle` writes an independent private review directory containing
verified candidate bytes, installed rollback bytes, a conservative file plan and
merged Claude and Codex project settings. It also checks local settings for custom pre-handlers;
those restrictions cannot be overlooked just because project settings are clean.
Installed instructions and local notes remain unchanged. A bundle may contain
private settings and notes: keep it outside public artifacts. Its completion
marker proves staging finished; it grants no deployment, rollback or host trust.

`installation.apply` consumes the exact reviewed bundle hash and explicit
collision choices, preserves every replaced file in a permanent upgrade journal,
and publishes runtime files before hook definitions. Local configuration and
personal notes cannot be replaced; unresolved custom pre-handlers refuse the
entire upgrade. Late configuration changes invalidate the review. Knowledgebase
updates independently retain legacy notes before replacement.
Selected candidate modes without write permission refuse during preflight,
before any installed change; installing them would block the promised rollback.
Keeping an existing file does not require changing its candidate's permissions.
`installation.rollback` checks both bytes and publication identity, restores old
files and retains newly created files in its journal. Neither operation changes
host trust. Stop host/editor writers first: the upgrader lock coordinates other
upgraders, and expected-byte checks are not a portable atomic compare-and-swap
against arbitrary concurrent writers. New-file publication is no-clobber.
Read-only targets refuse the entire operation during preflight without lifting
their protection. A later permission or ACL change can still cause a journalled
partial failure; rollback must be reviewed against that retained evidence.

A profile may provide a qualified `review_builder` for `upgrade-stage
--integrate-local-policy`. It proposes narrowly scoped JSON settings edits,
retains exact original policy sources, and binds required candidate runtime
hashes. Staging never applies the proposal. Application reproduces it with the
profile validator and requires an explicit `reviewed_settings` choice for every
proposed file, in addition to the review hash and quiescence declaration. The
runtime is published before the local registration and hook settings. Complete
pre-tool groups must match the candidate; unknown handlers, changed matchers,
timeouts or async fields refuse. Other local configuration and notes remain
protected. Rollback refuses changed retained policy sources or runtime files.
These checks establish migration integrity, not policy equivalence or host trust;
each game profile must qualify its bridge before enabling this migration.

Profiles can supply `candidate_preparer` for `upgrade-stage --render-config FILE`
and `candidate_validator` for application. Preparation renders only independently
copied, inventoried candidate files, leaves the source and install unchanged, and
binds the resulting bytes to the preview and review hash. Unknown paths, oversized
outputs, changed inputs or failed readback leave no completion marker. Original
source hashes are retained separately. Application runs the profile validator
before its first installed write, so unresolved destination placeholders can
refuse cleanly. The core does not infer game paths or perform host configuration.

Profiles may explicitly declare generation of `.codex/hooks.json` when the
installer normally creates it from a source template. Its prior bytes, including
absence, are observed before rendering; new bytes enter the same review, collision
and rollback rules as copied files. This mechanism cannot generate local notes,
personal settings or recovery files. Existing Claude and Codex definitions use
`merged_settings`, retaining unrelated fields and post handlers. A retained custom
pre-tool handler in either file requires ordered integration, even when that file
is omitted from the requested update. A familiar POSIX command does not establish
ownership of a different `commandWindows` policy. Older bundles lacking the
combined observations must be staged again.

Pre-tool ownership compares complete, type-preserving JSON groups, including
matcher and handler options. Exact current candidate groups qualify on repeat;
an installed settings file matching its verified previous hash also qualifies
its complete old groups. Otherwise provide `--owned-pre-groups FILE`, containing
`{"v":1,"files":{".claude/settings.json":[...]}}` (or `.codex/hooks.json`), from a
verified prior definition. References apply only to their named host file.
`--owned-command` alone cannot retire a changed pre-tool group; it remains useful
for other lifecycle handlers. Unknown pre-tool policies require ordered review.

New metadata uses complete descriptor writes, fsync and independent size/hash
readback before no-clobber publication. Incomplete or corrupted transaction,
review and rollback-plan staging cannot become authoritative. Save preservation
also retains its separate final manifest/blob verification.

Core fixtures do not certify host enforcement or native game round-trips.

## Updates from GitHub

Users find a toolkit on Nexus and download it there the first time; later updates come from the toolkit's GitHub
releases, through the agent. `modding_harness.release` finds and fetches a release and never installs anything:
applying stays with the reviewed upgrade commands above, so the user sees their own changed files before anything is
replaced, and every applied update keeps its rollback journal.

A toolkit supplies a `ReleaseProfile(repo, asset, product, installed_version)`: its `owner/name` repository, its zip's
name with `{version}` in it, how the note names it, and a function that reads the installed version (a release zip's
`BUILD-INFO` is read by `release.build_info`). It wires `release.add_arguments` / `release.handle` into its own entry:

- `update-check [--now]` asks GitHub's API for the latest release at most once a day (`--now` asks anyway) and caches
  the answer in `.modding-agent-harness/update-check.json`. Drafts and prereleases are not offered; versions compare
  numerically. Offline or any bad answer is quiet and is retried the next day; `check` never raises.
- `release.note(root, profile)` reads only that cache and returns one line, once per new version, for the toolkit's
  session start to show. A session start never waits on the network: run `check` in a detached background helper.
- `update-fetch` downloads the release's zip into a per-user folder OUTSIDE the install (the reviewed upgrader
  refuses a bundle or source inside the root it upgrades): `release.updates_home`, under
  `%LOCALAPPDATA%/modding-agent-harness/updates/<install id>/<version>/` (Linux: `~/.local/share/...`), and refuses it unless:
  the asset's address is this repository's release download; its SHA-256 matches the digest GitHub publishes for the
  asset (no digest, no download); every entry sits under one folder with no link, absolute, drive or `..` name and no
  case-folded duplicate (the upgrader's own inventory rules); and the unpacked `BUILD-INFO` names the release's
  version and the commit its tag points at. It prints the `--source` and `--candidate` paths for `upgrade-preview` and
  `upgrade-stage`, and `--previous`: the installed release's own inventory, from that release's zip (digest-checked,
  hashed in memory, never unpacked), so files the user never touched are not shown as their changes. Without it the
  review just shows more files to choose on. Nothing installed changes. A refused release leaves nothing unpacked,
  and each fetch names a fresh `bundle-<id>` folder for `upgrade-stage`, so a second try at the same version works.

Checking is on by default. `{"v": 1, "check": false}` in `.modding-agent-harness/updates.json` (a protected local
file an upgrade never replaces) or `MODDING_HARNESS_UPDATE_CHECK=off` turns it off. The setting is deliberately not in
`config.json`, which an older core refuses unknown keys in: a rollback past this version would otherwise break the
save store.
The file is read as UTF-8 (with or without a BOM) or UTF-16, and `"check"` also takes `"false"`, `"off"` or `0`.
A settings file that exists but cannot be read turns checking OFF, and `update-check` reports why in `error`.

## Guarded updates

`modding_harness.guarded_update` is the apply half: it wraps `release.fetch` and the reviewed upgrader and replaces
neither. A toolkit adds `update_review.UpdatePolicy(guard_paths, policy_files, setup, canary, render_config)` next to
its `ReleaseProfile`, and wires `guarded_update.add_arguments` / `handle` / `exit_code` / `session_note` next to
`release.add_arguments`. It also supplies a candidate preparer and validator, so hook files are rendered for the install
before review (the apply validator refuses unrendered hook files). The profile, the policy and those hooks are code in
the INSTALLED toolkit; the downloaded release cannot choose its own repository, setup or canary. `handle` takes them as
keywords: `candidate_preparer`, `generated_paths` (stage) and `candidate_validator`, `new_policy`, `notes_files` (apply).
When a release changes one of the policy files, the toolkit must also pass `new_policy` (the candidate's setup and
canary, so the new and the old canary both run); without it `update-apply` refuses, so the first release that edits a
policy file stops there until the toolkit supplies it. `UpdatePolicy` refuses an empty `guard_paths` and any guard glob
or policy file that is not posix-relative (a backslash, a leading `/`, a drive or `..` would silently match nothing); the
review prints how many paths the guard globs matched and a WARNING for a glob that matched nothing in that release.

Two steps, and the second needs the user:

1. `update-stage` fetches the newest release and prints a review: guard, hook, settings and policy-file changes as
   unified diffs, everything else as a list, and the exact `update-apply` command (posix paths, quoted for a POSIX
   shell). It installs and authorizes nothing. Guard files the user changed locally and the release did not touch are
   shown with their diff under "Only if you choose `candidate`".
2. After the user says go, the agent writes the choices file the review names (`choices.json` beside the bundle) and
   runs that command: `update-apply --bundle DIR --review-sha256 SHA --choices FILE [--accept-guard-changes]
   --quiescent`. If the review changes guard code, a policy file or hook settings, apply also refuses without
   `--accept-guard-changes`: the user's SEPARATE go for those changes. Every collision needs a choice (`keep`,
   `candidate`, `merged_settings`) in the choices file. Choosing anything but `keep` for a file under "Only if you
   choose `candidate`" needs the same flag, and for a policy file also `new_policy` and both canaries.

Apply runs the toolkit's setup, then its canary (and the old canary too when a policy file changed), each an argv with no
shell, timeout 600 s; on a timeout the step's whole process tree is killed (`taskkill /T` on Windows, its process group
elsewhere), and output goes to temporary files, so a leftover grandchild cannot hold the wait open. A nonzero exit, a
timeout or a missing executable fails the step. A failure rolls the operation back automatically, re-runs the installed
setup on the restored files (so what setup deploys outside the install, a live guard copy for example, comes from the
restored toolkit again) and then runs the old canary. If that setup or that canary fails, the update fails closed. Exit codes (`exit_code`): 0 ok, 1 the update did
not succeed (rolled back, or failed closed), 2 a refusal before anything changed.

- Run `update-apply` in the BACKGROUND: setup and canary may each take 600 s, and an agent's foreground command is
  killed at 10 minutes.
- Two files in `.modding-agent-harness/` fail closed; `session_note(root)` prints one line while either exists, and
  `update-stage` and `update-apply` refuse. `update-failed.json`: a rollback or the old canary failed afterwards, so the
  guards may be broken. `update-in-flight.json`: an apply is in progress or was interrupted (it names its pid and
  start time, and its operation or the journal holding its review), so an unverified guard set may be live. The user
  reads it, fixes the cause (roll back the named operation with `upgrade-rollback`, or run the canary), then
  `update-clear-failed` sets both aside, renamed and kept. It refuses while the recorded process is still alive or
  cannot be checked; `update-clear-failed --force` overrides that once the user is sure the apply has ended.
- A plain core `upgrade-apply` BYPASSES these markers and the canary: only the `update-*` commands honour them.
- There is no active-session registry, so the caller asserts `--quiescent` (host and editor writers stopped); the flag
  stops nothing. A running agent may keep the hooks it loaded until it restarts.
- Verification is GitHub's published digest and the release's `BUILD-INFO` only: an attacker holding the repository
  account controls both. The core cannot tell who typed the go; it checks the flags, never the person.

## No detached launches

`modding_harness/detached.py` finds code or commands that start a process DETACHED (Windows `DETACHED_PROCESS`,
0x8). A detached process has no console, so every console program it starts gets its own visible window: measured,
a helper polling through `powershell.exe` once a second gave the user a pop-up every second. `CREATE_NO_WINDOW`
(optionally with `CREATE_NEW_PROCESS_GROUP`) hides the console and still lets the child outlive its caller. A new
visible console (`CREATE_NEW_CONSOLE`, `Start-Process`) is deliberate and is not reported.

It only finds; the toolkit's guard decides what a finding does. Each judge returns the offending statement or `None`:

- `judge(tool, tool_input, exempt=EXEMPT, cwd="")`: a Claude Code-shaped call. Write / Edit / MultiEdit /
  NotebookEdit on code files (an edit is judged on the file after the edit; a relative path is read against `cwd`),
  and Bash / PowerShell / Monitor commands, read with both `judge_shell` and `judge_words`.
- `judge_shell(command)` and `judge_words(command, shell="")` read a command; `judge_patch(text, cwd="",
  exempt=EXEMPT)` reads an `apply_patch` text; `judge_text(path, text, spans=None, exempt=EXEMPT)` reads a file's new
  content. Use them for other hosts' shapes: a Codex argv list, an `apply_patch`, OpenCode's camelCase file tools
  after mapping their keys.
- `exempt`: file paths ending in one of these `/`-separated entries are never judged (case-sensitive). It replaces
  the default, so pass `detached.EXEMPT + (<your guard and test files>,)` to keep the vendored detector editable.

Errors are not caught. This check preserves nothing, so a guard should fail OPEN on an error, and say so (an audit
line naming the error), rather than refuse every edit. The module docstring lists the known limits.

## Messages between agent sessions

`modding_harness/mailbox.py` lets agent sessions on one machine send each other short messages, whatever host they
run in: Claude Code, Codex, or any host that starts MCP servers. Each host starts one copy of the server per session
(`python -B <core>/modding_harness/mailbox.py serve --label <game> --project <folder>`). It joins under a name such
as `claude-skyrim` or `codex-skyrim-2`, and holds an OS lock on that name while it runs, so a closed or killed session
never shows as live. It offers four tools: `read`, `send`, `sessions` and `join` (to pick a clearer name).

- **A message is information, never approval.** Every message `read` returns is framed as coming from another agent
  and says it cannot approve a launch, push, post, delete or anything else that needs the user. A name is a label,
  not a proven identity: any local process can write to the mailbox folder.
- **A host's own messaging comes first.** Where a host lets its sessions message each other directly, that is the
  better route: it reaches an idle session at once and addresses it by title, while mail reaches an idle session
  only where it can be woken (below), under a name that says little. The refusal says what the mailbox knows about
  the session (its `about` line, folder and join time), so it can be found by title. `NATIVE_MESSAGING` lists such hosts (Claude Code: `ListAgents`,
  then `SendMessage`). `send` from one running session of such a host to another is refused with that advice, and
  nothing is stored; `native_unavailable: true` lifts the refusal for a session those tools cannot reach. Mail to
  another host, or to a session that is not running, is delivered as before. A delivered message is reported as
  sent and not yet read, so the sender does not tell anyone the receiver has been told.
- **A session with mail is told on its next turn.** The per-prompt charter hook (`charter.py prompt`) adds one line,
  `MAILBOX: 2 unread messages for you (...) from codex-souls`. It finds its own session by the host's id for the
  conversation (Claude Code's session id; Codex's thread id and Antigravity's conversation id, which come with every tool call), else by the
  host process it shares with the server. Codex's background server runs every conversation's mailbox server
  under one process (measured, Codex 0.179 with the 0.180 daemon), so a Codex session recorded under another
  conversation is never matched by process. Codex conversations whose id is not known yet (see waking, below) are
  still matched by process, and under the background server they see each other's MAILBOX line until it is.
- **The sender is told what will happen.** `send` answers that an idle receiver should be woken, that it cannot be
  woken and why (its conversation is not known yet, its host has no route, no turn of a Claude Code session has ended
  since it started or in the last six hours, waking is off, it reached its limit), or that it is closed, with its
  unread count, so that the sender can ask the user to open it. `sessions` marks each running session that cannot be
  woken, or only on a condition, and says how many of the asker's own messages are still unread. Both say what the
  mailbox can see: a Codex that refuses a wake, a turn-end hook taken out since it last ran, or waking switched off
  in the receiver's own environment is not noticed. Nor is a Claude Code session that lost its waiter to `wake off`
  and has not ended a turn since `wake on`, or, on macOS, one resumed within six hours of its last turn.
- **An idle session can be woken.** Mail then starts a turn in the receiving session (measured on Claude Code
  2.1.358 and codex-cli 0.179.0):
  - Claude Code: a turn-end (`Stop`) hook marked `asyncRewake`, with a `timeout` longer than six hours, runs
    `mailbox.py wait` in the background with the hook's JSON on stdin. `wait` prints the line and exits 10 when
    that session has mail. The project's hook wrapper turns exactly that into the host's signal (exit 2, the line
    on stderr) and every other outcome into exit 0. **Never register the Python command itself:** Python exits 2
    when it cannot open the script or parse its arguments, and the session would then be woken at every turn end,
    with none of the limits below able to act. The newest turn's waiter serves the session and earlier ones leave,
    since the host keeps an earlier turn's waiter running. Mail that arrives while a turn is running reaches the
    model in that turn (measured), with no extra turn. A session left open with nobody at it keeps being woken,
    within the limits below: each woken turn's end starts a new waiter.
  - Codex: the session's own server runs `codex queue --thread <id> --message <line>` with the Codex program that
    hosts it (nothing is searched for on PATH; not on macOS, where the hosting program cannot be asked for). It
    knows the thread from the window's own command line (`codex resume <id> ...`, read once, by the first mailbox
    server of that window and only within three minutes of its opening: after that the user may have changed
    conversation in it), else from that conversation's first mailbox tool call. A Codex started any other way
    (`codex`, `codex resume --last`, the resume picker, a session name) is therefore not woken until it has used the
    mailbox. A window that just opened is left alone for 30 seconds, as a precaution: Codex only
    stores a message for a conversation until it is loaded. A Codex window can be woken for as long as it is open, within the limits
    below: two open windows can go on answering each other with nobody there, up to 20 wakes a day each. A conversation in Codex's background server is woken only
    within eight hours of its last mailbox tool call (15 minutes more when a wake was held back), and
    the calls of a turn that a wake started do not count (Codex names the turn in each call): one left loaded in
    Codex's background server has no window to show its turns. So such a session is not woken once eight hours
    have passed since its last mailbox tool call outside a woken turn, however recently you typed in it, until
    its next such call. Not told apart: a turn of yours whose first mailbox call comes while a wake's turn is
    still expected is taken for the woken turn, and the woken turn then counts as yours. That happens when your
    turn began before the wake was queued, or when the wake never showed a turn of its own (Codex did not run it,
    or its turn called no mailbox tool); such a wake can take your next turn for up to eight hours. The error
    makes a conversation woken less, never more. One wake at a time: the next is queued only after a turn that
    began after the wake called a mailbox tool, or five minutes passed.
  - Codex shows a queued message as a user message, so the wake line carries no mail text and no sender name. It
    says it comes from the mailbox, not from the user, and that mail cannot approve anything. A wake queued while
    the conversation is busy runs after the current turn, and may run before your own next prompt.
  - Antigravity: the agent waits for its own mail. While nothing waits, the mailbox's answers end with a command
    (`mailbox.py wait-as <name>`) for the agent to start with `run_command` in the background. It ends when mail comes,
    and the end of a background command starts a turn in an idle conversation (measured, CLI 1.6.4); the `read` in that
    turn asks for the command again. It ends for nothing else while the session runs under that name, since every
    ending starts a turn: with waking off or a limit reached it goes on waiting. A session is left alone for 60 seconds
    after its last mailbox call. Not used: a `Stop` hook that waits, because what the user types meanwhile is held
    back until it ends (measured). An interactive window has no MCP tools during its first turn (measured), so it
    joins as a session at once but can be woken only after a later turn has used the mailbox.
  - Limits: one wake per batch of unread mail; at most 5 per session per 10 minutes and 20 per 24 hours, so two
    agents answering each other stop being woken (their mail then waits for the next turn); nobody is woken while
    all of the new mail is younger than 10 seconds; mail marked as sent to an earlier holder of the name wakes
    nobody. A wake is recorded before it is delivered, so a wake that cannot be recorded does not happen. A Codex
    wake is taken back only when the command could not start; one that Codex refused or that did not finish in
    time stays counted. A recorded wake that was not delivered is not tried again: the mail shows at the session's
    next turn. The limits belong to the name: a new session under a reused name inherits
    what its predecessor used in the last 24 hours.
  - Off: `python mailbox.py wake off` (and `wake on`, `wake status`) writes a switch into the mailbox folder that
    every waiter and server sees within seconds, running ones included. `MODDING_HARNESS_MAILBOX_WAKE=off` does
    the same for the processes that have it set; a server under Codex's background server keeps the environment
    that server started with, so use the command there. `wake on` is refused unless a person runs it at a
    terminal (pipes and the null device do not count): it stops an agent that runs the command because a message
    asked, and it is not a lock, since the switch is a file. After `wake on`, Codex servers wake again at their next
    look and a Claude Code session gets its waiter back at its next turn end. A wake Codex already queued is not
    taken back.
  - Empty wakes are avoided. A wake cannot be taken back, so a session that read its mail before the wake shows would
    be woken for nothing.
    Codex shows a wake only after the running turn, so a conversation that is working is left alone: until 60
    seconds after its last tool call or the last growth of its session log (Codex's own file, of which only the size
    is looked at, and of a long conversation's several files the newest; it is not found when Codex runs with a `CODEX_HOME` the server does not see). Mail that has waited 15 minutes wakes it all the same.
    Claude Code shows a wake within the running turn, so mail that arrives during a turn still reaches it there.
    Only mail that the turn's own prompt already announced is held back, until the turn ends or for 30 minutes.
    A wake can still come up empty, for example when a Codex turn writes nothing for over a minute; the line says to
    end that turn without a report.
  - Not covered: a host with neither route (told at its next turn, as before); a session idle for more than six
    hours after its last turn; a Claude Code session renamed with `join`, until its next turn end; a Codex
    conversation that changes thread on the same server before its next mailbox tool call; a Codex mailbox server
    restarted between a queued wake and its turn (that turn then counts as use), and a woken turn that starts more
    than eight hours after the newest wake. A message queued for a
    Codex conversation that is not loaded is stored by Codex and runs when the conversation is next resumed
    (measured), so a wake line can be the first thing a resumed conversation sees. The Codex route was measured
    on conversations loaded in Codex's background server and, on codex-cli 0.179.0, on two windows opened with
    `codex resume <id>` that had not had a turn yet: one idle for 40 seconds, one handed the message 2 seconds after
    it opened. Both ran it and showed the answer. A window started with `--no-daemon` was not measured.
  - A project's hook wrapper is a shell script: keep it LF (a CRLF copy makes bash exit 2, the same failure as
    passing Python's own exit code through), have it start Python directly (the waiter finds its session through
    its own parent processes), and test that it maps only exit 10 to the wake signal.
- **A name stays with its conversation.** Senders remember names, so a name that has a session record is not
  handed to another session: a new session gets the next number.
  - **Coming back.** A Claude Code conversation takes a name of its own again at start (resume, `/mcp` reconnect),
    matched by the host's conversation id, with that name's `about` line and mail. It returns to a name it chose
    with `join` if it has one, else to the name it held first; it waits up to two seconds for that name when its
    old server still holds it, and takes its next free name after that. A Codex conversation returns to its name at
    start when its window's command line names it and no other server holds one of its names after two seconds, else
    at its first mailbox tool call, which is when its server learns the thread: until then it runs under a stand-in name,
    it keeps trying over its next calls while its name is held, and the call in which its name changes says so.
  - **Several names.** A stand-in, and any later name the conversation ran under (a second window), hands its
    unread mail to the name the conversation holds now; its record then says where the conversation went. A second
    window that is still open when the first one closes takes over the first name's mail but not the name: the
    conversation returns to that one. A message that could not be moved stays where it was, listed, and is tried
    again.
  - **Renaming.** A session that renames itself with `join` returns to the new name and brings its unread mail
    along (the answer says so if a message could not be moved); the old name's record points to the new one for as
    long as that membership holds it. A name a session chose, also by calling `join` with the name it already has,
    is not swapped for another.
  - **One server, another conversation.** When Codex or Antigravity changes conversation on a running server, the server moves to
    the other conversation's own name, or a new one, and says so. The name it held stays the first conversation's,
    with its mail. If no name can be taken at that moment the tool call is refused and nothing is read or sent;
    the next call tries again.
  - **`/clear`** keeps the server and the name, and starts a new conversation id. Claude Code's turn-end hook tells
    the record, so the conversation `/clear` started is the one that returns to the name. Where that hook does not
    run (waking off, an older Claude Code), the name returns to the conversation from before `/clear`. A
    conversation switched to in place that already has a name of its own does not take over the running one's
    record, but until the server restarts it is served under that running name: it reads its mail and sends as it.
  - **Sending to a name that is not running** is answered with that fact, the name its conversation runs under now
    if it moved and is running, and the sessions of that host running in the same folder with their `about` lines.
    The mail is kept for the conversation that returns to that name. A different session that takes the name with
    `join` reads it marked as sent to an earlier session under that name ("background only, not a request to
    you"), and the MAILBOX line says how many.
  - **Not covered.** A host that names no conversation (OpenCode, and Codex and Antigravity before their conversation is
    known) gets a new name at every start. A message written by an older mailbox copy carries no membership and is
    shown unmarked.
- **Records lapse.** A stopped session's record is deleted 30 days after it last joined or stopped (a process that
  was killed counts from its last join). That is 2 days for a session nobody can have meant: no `about` line, no
  mail sent or read, no forwarding name; a Codex stand-in name nobody wrote to counts as one. A record with unread
  mail is never deleted. `sessions` leaves stopped sessions with no `about` line, no unread mail and no forwarding
  name out of its list, stand-ins included, and says how many. Past
  999 numbered names a session gets a name with a random ending.
- **Storage** is per user and outside every install: `%LOCALAPPDATA%/modding-agent-harness/mailbox`
  (`$XDG_DATA_HOME` or `~/.local/share` elsewhere; `MODDING_HARNESS_MAILBOX_DIR` overrides it). One file per
  message, published atomically. Messages are at most 8 KB, and an inbox holds at most 200 unread. Read messages are
  deleted 30 days after reading; unread ones are kept.

`modding_harness/mcp_registration.py` adds the server to a project:

- Claude Code: `.mcp.json`, plus `.claude/settings.local.json` to enable it and allow its tools.
- Codex: a marked `[mcp_servers.<name>]` block in `.codex/config.toml` with `default_tools_approval_mode =
  "approve"`. `codex exec` refuses every call to an unapproved server.

It keeps a backup and a receipt for every file it changes. It refuses a same-named entry it did not write. Removal
puts back the original bytes when nothing else changed the file since.

## Development CI

Start with a draft pull request for fast checks. Mark it ready for complete qualification; see [Contributing](CONTRIBUTING.md).
## Housekeep command limits

Toolkit Housekeep entry points run their commands through `modding_harness.housekeep_budget.run`.
It admits one command per toolkit root. Use it in a dedicated command process because it sets
process-level limits. The limits below bound the automatic background run only; a command the user
runs (`directed=True`) takes the same one-per-root slot and runs at below-normal priority with no
caps or pacing.

On Windows, the background process and its children share a hard CPU cap of 10% of the machine
and a 384 MiB committed-memory cap. Windows runs the worker at background priority.
Its own I/O is paced toward 4 MiB/s of reads and writes combined and 400 operations/s.
OS cache activity and individual native operations can burst between checkpoints.

On POSIX, the worker uses low scheduling priority, an address-space limit, and
cooperative CPU and metadata pacing. Linux also paces byte transfers using
`/proc/self/io`. These cooperative limits track the command process. Native calls
and subprocesses can perform work between checkpoints.
