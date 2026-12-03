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

## Next recovery and compatibility milestone

- [#32 Shared run recovery](https://github.com/WingedGuardian/modding-agent-harness/issues/32). Share manifests, verified copies and interrupted-run recovery with the Skyrim and X4 callers. Leave save-pair rules, consistent SQLite copying and running-process ownership to the toolkit adapters. Qualify the replacement before either toolkit migrates.
- [#31 Typed grants](https://github.com/WingedGuardian/modding-agent-harness/issues/31). Define and test grant lifetime and consumption with the affected toolkit policies. Check that Skyrim's save-vault path retains its current behavior.
- [#33 Windows compatibility measurements](https://github.com/WingedGuardian/modding-agent-harness/issues/33). Measure Restricted PowerShell and folder-mounted volumes. Add direct recycler coverage for policy, volume, move confirmation and zero file IDs. Record results even if a lead does not reproduce.
- Reconcile the local self-update design branch and older CI guidance with current implementation. Keep useful design history and record which items are superseded. Preserve the existing launch-consent contracts.

Assign an owner, milestone and verification evidence to open issues, PRs and unresolved branch work. Record exact CI revision and downstream pins for shared features. Treat development tooling and vendored runtime files as separate release inputs.
