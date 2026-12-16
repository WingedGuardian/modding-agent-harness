# Temporary game test contexts

A game test can temporarily change settings or install a fixture. Automatic
cleanup must preserve changes made by the user, an editor, an updater, or a
different runtime during that test. A launch queue coordinates cooperating
processes. The file publisher still has to establish ownership of each change.

## Lifecycle

1. Finish offline preparation and obtain the consent required by the game
   toolkit. Use its supported launch queue and claim protocol.
2. After taking the turn, establish that relevant game processes are cold,
   the claims belong to this turn, there is no active or incomplete
   transaction, and each declared target has its expected ordinary state.
   Check for pre-existing files at planned creation paths. Record the current
   state, including file identity, bytes and relevant metadata. An expected
   value for a setting must come from the test's normal-state policy.
3. Write a durable journal and active marker before publishing. Record the exact files the
   test will change and retain only the original payloads needed to restore
   those files. At publication, use a qualified compare-and-write or
   no-clobber operation and record verified evidence of the bytes, identity
   and metadata the test published. Publish a prepared receipt bound to the
   owner and run only after verification.
4. Immediately before the actual launch request, recheck the same turn,
   owner, run, prepared marker and watched inputs against the baseline plus
   those exact publications. On drift or uncertainty, refuse launch and
   run the same safe cleanup. Preserve the new edit that caused the refusal.
5. After confirmed exit, or after a definite pre-launch failure, restore
   each proven test publication. Compare the live path with the baseline
   and the publication. If it already has the original state, leave it
   alone. Otherwise perform the comparison and mutation under the same
   platform-qualified operation. A recreated same-byte file is a different
   identity. When someone else changed the content of a file the test
   edited, undo only the test's own lines (`text_merge.undo_test_edits`):
   lines the test changed return to the original and every other change
   stays. This works by line for any UTF-8 text (YAML, INI, XML, JSON) and
   needs the published bytes, which the journal keeps for each edited file.
   Edits on neighbouring lines merge. Both sides changing the same line, a
   line inserted at the edge of the other side's change, binary content, a
   deletion, a same-byte replacement, a metadata-only change, a file the test
   created, missing proof or an uncertain partial write stays live for
   reconciliation and is reported. The report lists merged files separately.
   Continue independent proven
   cleanup and record any unrelated creations, edits, removals, renames and
   metadata changes. The same rule applies to staging and cleanup.
6. Record verified completion before clearing the marker and releasing
   claims through the toolkit's supported mechanism. After a completed
   restore, recovery can finish bookkeeping without replaying the restore.
   An interrupted transaction stays visible. If an ownership slot is later
   released under the normal stale-claim policy, the outstanding journal
   still prevents a new prepared run from accepting that state as normal.

## Scope and qualification

Declare independently writable roots explicitly. A shared settings tree
may contain a file the test edits, but shared directory membership gives
the test no authority to restore other files. Whole-tree cleanup requires
an exclusive root reserved for the test and its runtime writers. Treat
generated caches according to their producer's disposal and rebuild rules.
Save Vault operations and explicitly requested historical restores have
their own preservation and approval contracts.

Inventory compares the net state at its checkpoints. A sequence of
observations cannot establish the history of intervening writes or make a
multi-file snapshot atomic. A file hash comparison followed by a separate
copy, remove or replace leaves a race. Windows share modes, POSIX advisory
locks, and atomic replacement have different guarantees. Qualify the actual
publication and cleanup primitive on each supported platform and filesystem.
When a primitive cannot establish ownership at the write boundary, retain
the live path and report the unresolved operation.

[Portable regression cases](../tests/fixtures/test_context_cases.json) give
a baseline, planned publications, actions and expected outcomes for toolkit
adapters. Each adapter maps the relative paths into temporary fixture roots,
then applies each case's actions at its named check point. File content is
UTF-8. An adapter chooses a valid local representation for setting values
and a stable metadata update for its filesystem. Cases use the adapter's own
queue, journal and file operations. Case outcomes alone do not qualify a
platform's file publication semantics.

`modding_harness.test_context.Journal` implements the reusable file lifecycle.
The adapter supplies an authoritative plan, a wider observation function and the
ownership and authorization callbacks. Keep the journal in the toolkit's own
state area, establish the launch fence before delegating to the game launcher,
and carry any recovery conflict into the toolkit's run status.

`modding_harness.context_windows.WindowsPublisher` provides publication for
regular single-link files on local Windows NTFS. It pins directory ancestors,
checks and writes through the exclusive handle, and uses no-clobber handle
renames to retain new fixtures in a same-volume journal. An interrupted write
without verified publication evidence may require operator reconciliation.
The portable lifecycle can be tested independently of the filesystem backend.

The launch queue's declared-file journal copies and verifies payloads in fixed-size
chunks. File size alone does not prevent backup, sealing, or byte-for-byte rollback.
Each journal version still takes disk space. When a separate writer has changed the
live file after sealing, automatic three-way text merging is limited to 64 MiB per
version. Larger conflicts keep the live file and the journal copies for recovery.
