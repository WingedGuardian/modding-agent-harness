# Shared harness roadmap

## Skyrim and X4 4.4 support

| Work | Acceptance |
| --- | --- |
| Release pre-push development tooling | Use the focused local gate for branch pushes, and allow a single new release tag to reuse exact-commit GitHub qualification. Protect X4's identifier scans. Apply a measured RAM budget to the gate with the machine reserve intact. |
| [#30 Recycler batch deadline](https://github.com/WingedGuardian/modding-agent-harness/issues/30) | Take an optional absolute monotonic deadline, cap each worker's wait by the remaining time, retain completed outcomes, and identify untouched paths. Keep process cleanup and verification of an attempted move. |
| [#28 Launcher paths](https://github.com/WingedGuardian/modding-agent-harness/issues/28) | Qualify non-ASCII install paths in the bundled Windows launchers, including Windows PowerShell 5.1. Preserve user execution policy. |
| [#29 Guarded-update candidate selection](https://github.com/WingedGuardian/modding-agent-harness/issues/29) | Let the caller restrict staged candidate paths and include those exclusions in the review. Verify actual consuming installers, including machine-local path preservation. |
| Release ZIP verification | Allow a toolkit to set the first attested version. Bind verified provenance to its repository, signer workflow, tag and source digest. Keep the digest and build information checks. |

Skyrim requires the qualified recycler and release-preparation batch. Launcher and candidate-filter compatibility can land in the same pin if independently qualified in time.

## Open issues by consuming release

Core has no releases of its own; a change ships with the toolkit release that pins it. Every open issue is listed once.

| With | Work | Acceptance |
| --- | --- | --- |
| Skyrim 4.7 | Messages between agent sessions: [#51](https://github.com/WingedGuardian/modding-agent-harness/issues/51), and addressing by name or title from [#46](https://github.com/WingedGuardian/modding-agent-harness/issues/46) | Claude Code, Codex and Antigravity are built on `feat/agent-mailbox`; OpenCode follows. #51 closes when it lands. #46 stays open for role names and native messaging. |
| Skyrim 4.7 | Every session starts its task list: [#61](https://github.com/WingedGuardian/modding-agent-harness/issues/61) | A new session is asked for its mission at the first prompt; an open row is never silently forgotten. |
| Skyrim 4.7 | Streamed declared-file backups: [#53](https://github.com/WingedGuardian/modding-agent-harness/issues/53), pull request 56 | A file above 64 MiB is backed up and restored; a journal written before the change still restores. |
| Skyrim 4.8 | Housekeep: [#35](https://github.com/WingedGuardian/modding-agent-harness/issues/35), [#50](https://github.com/WingedGuardian/modding-agent-harness/issues/50), [#54](https://github.com/WingedGuardian/modding-agent-harness/issues/54) | Consent, size limit, old builds, archive place and pace are one copy for both toolkits, moved after the first real cleanup on a live install went well. Evidence links are found without refusing a large status log. |
| Skyrim 4.8 | Unattended helpers and save reports: [#47](https://github.com/WingedGuardian/modding-agent-harness/issues/47), [#55](https://github.com/WingedGuardian/modding-agent-harness/issues/55) | One helper starts processes with no window, no inherited input and a time limit. A save report says what was seen since the last scan, not more. |
| Skyrim 4.8 | Updates: [#38](https://github.com/WingedGuardian/modding-agent-harness/issues/38) | A missing `gh` never lowers the promised check without saying so and asking. |
| Skyrim 4.9 | Meshes: [#42](https://github.com/WingedGuardian/modding-agent-harness/issues/42), [#57](https://github.com/WingedGuardian/modding-agent-harness/issues/57), [#58](https://github.com/WingedGuardian/modding-agent-harness/issues/58) | One headless Blender step runner for both toolkits before any prompt-driven editing. Generated and third-party assets carry their origin into the release check. |
| Skyrim 5.0 | Guards and agent hosts: [#37](https://github.com/WingedGuardian/modding-agent-harness/issues/37), [#39](https://github.com/WingedGuardian/modding-agent-harness/issues/39), [#59](https://github.com/WingedGuardian/modding-agent-harness/issues/59), [#60](https://github.com/WingedGuardian/modding-agent-harness/issues/60) | One list of commands both toolkits must refuse and must allow. Trust reader and conformance harness live here. The OpenCode guard is qualified on its version 2. |
| Skyrim 5.0 | Launches, builds and own installs: [#41](https://github.com/WingedGuardian/modding-agent-harness/issues/41), [#48](https://github.com/WingedGuardian/modding-agent-harness/issues/48), [#52](https://github.com/WingedGuardian/modding-agent-harness/issues/52) | Decide on hosting the launch queue here first; build admission and keeping the author's install current build on it. |
| Unscheduled | [#36](https://github.com/WingedGuardian/modding-agent-harness/issues/36), [#40](https://github.com/WingedGuardian/modding-agent-harness/issues/40), [#49](https://github.com/WingedGuardian/modding-agent-harness/issues/49) | A shared scanner, the find-session text and a wiring map. Each needs a second consumer or an evaluation first. |

## Next recovery and compatibility milestone

- [#32 Shared run recovery](https://github.com/WingedGuardian/modding-agent-harness/issues/32). Share manifests, verified copies and interrupted-run recovery with the Skyrim and X4 callers. Leave save-pair rules, consistent SQLite copying and running-process ownership to the toolkit adapters. Qualify the replacement before either toolkit migrates.
- [#31 Typed grants](https://github.com/WingedGuardian/modding-agent-harness/issues/31). Define and test grant lifetime and consumption with the affected toolkit policies. Check that Skyrim's save-vault path retains its current behavior.
- [#33 Windows compatibility measurements](https://github.com/WingedGuardian/modding-agent-harness/issues/33). Measure Restricted PowerShell and folder-mounted volumes. Add direct recycler coverage for policy, volume, move confirmation and zero file IDs. Record results even if a lead does not reproduce.
- Reconcile the local self-update design branch and older CI guidance with current implementation. Keep useful design history and record which items are superseded. Preserve the existing launch-consent contracts.

Assign an owner, milestone and verification evidence to open issues, PRs and unresolved branch work. Record exact CI revision and downstream pins for shared features. Treat development tooling and vendored runtime files as separate release inputs.
