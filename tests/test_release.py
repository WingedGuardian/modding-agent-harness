"""Release check and fetch: nothing here may touch the real network, and nothing installed may change.

Every GitHub call goes through an injected fake; `urlopen` itself is replaced so a test that forgot the fake fails
instead of reaching GitHub.
"""
import hashlib
import io
import os
import json
import stat
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

from modding_harness import installation, release

REPO = "owner/toolkit"
COMMIT = "a" * 40


def profile(version="4.2.0"):
    return release.ReleaseProfile(REPO, "toolkit-{version}.zip", "the toolkit",
                                  lambda root: version)


def make_zip(version="4.3.0", commit=COMMIT, extra=None, root_name=None, info_version=None):
    buf = io.BytesIO()
    top = root_name or "toolkit-" + version
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(top + "/BUILD-INFO", "commit={}\nversion={}\nbuilt-from=git archive\n".format(commit, info_version or version))
        z.writestr(top + "/setup.sh", "echo setup\n")
        z.writestr(top + "/tools/a.py", "print(1)\n")
        for name, data in (extra or {}).items():
            if isinstance(data, zipfile.ZipInfo):
                z.writestr(data, b"x")
            else:
                z.writestr(name, data)
    return buf.getvalue()


class FakeGitHub:
    def __init__(self, version="4.3.0", body=None, digest=None, draft=False, prerelease=False, commit=COMMIT,
                 asset_name=None, url=None, fail=None, previous=True):
        self.body = make_zip(version) if body is None else body
        self.version, self.commit, self.fail = version, commit, fail
        self.digest = "sha256:" + hashlib.sha256(self.body).hexdigest() if digest is None else digest
        self.name = asset_name or "toolkit-{}.zip".format(version)
        self.url = url or "https://github.com/{}/releases/download/v{}/{}".format(REPO, version, self.name)
        self.draft, self.prerelease, self.calls = draft, prerelease, []
        self.previous = make_zip("4.2.0", commit="c" * 40) if previous is True else previous
        self.previous_url = "https://github.com/{}/releases/download/v4.2.0/toolkit-4.2.0.zip".format(REPO)

    def __call__(self, url, limit=release.MAX_META, accept=None, stream_to=None):
        self.calls.append(url)
        if self.fail:
            raise self.fail
        if url.endswith("/releases/latest"):
            return json.dumps({"tag_name": "v" + self.version, "draft": self.draft, "prerelease": self.prerelease,
                               "assets": [{"name": self.name, "size": len(self.body), "digest": self.digest,
                                           "browser_download_url": self.url}]}).encode()
        if "/commits/" in url:
            return json.dumps({"sha": self.commit}).encode()
        if "/releases/tags/" in url:
            if self.previous is None:
                raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
            version = url.rsplit("/v", 1)[1]
            return json.dumps({"tag_name": "v" + version, "assets": [
                {"name": "toolkit-{}.zip".format(version), "digest": "sha256:" + hashlib.sha256(self.previous).hexdigest(),
                 "browser_download_url": self.previous_url}]}).encode()
        if url == self.url or url == self.previous_url:
            body = self.body if url == self.url else self.previous
            stream_to.write(body)
            return hashlib.sha256(body).hexdigest(), len(body)
        raise AssertionError("unexpected URL " + url)


def _no_network(*args, **kwargs):
    raise AssertionError("a test reached for the real network")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "install"
        self.root.mkdir()
        (self.root / "setup.sh").write_text("old\n")
        patcher = mock.patch.object(urllib.request, "urlopen", _no_network)
        patcher.start()
        self.addCleanup(patcher.stop)
        updates = mock.patch.dict(os.environ, {"MODDING_HARNESS_UPDATES_DIR": str(Path(self.tmp.name) / "updates")})
        updates.start()
        self.addCleanup(updates.stop)
        self.env = {}

    def installed_bytes(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes() for p in self.root.rglob("*")
                if p.is_file() and ".modding-agent-harness" not in p.parts}


class VersionTests(unittest.TestCase):
    def test_versions_compare_numerically_not_as_text(self):
        self.assertTrue(release.newer("4.10.0", "4.9.0"))
        self.assertTrue(release.newer("v4.3", "4.2.0"))
        self.assertFalse(release.newer("4.2.0", "4.2"))
        self.assertFalse(release.newer("4.1.9", "4.2.0"))

    def test_an_unreadable_version_is_never_newer(self):
        self.assertFalse(release.newer("4.3.0-rc1", "4.2.0"))
        self.assertFalse(release.newer("4.3.0", None))
        self.assertFalse(release.newer(None, "4.2.0"))


class CheckTests(Base):
    def test_a_newer_release_is_found_cached_and_named_once(self):
        gh = FakeGitHub()
        state = release.check(self.root, profile(), gh, now=1000, environ=self.env)
        self.assertEqual((state["status"], state["latest"]), ("checked", "4.3.0"))
        line = release.note(self.root, profile(), environ=self.env)
        self.assertIn("4.3.0 is out (you have 4.2.0)", line)
        self.assertEqual(release.note(self.root, profile(), environ=self.env), "")   # once per version

    def test_the_note_reads_only_the_cache(self):
        release.check(self.root, profile(), FakeGitHub(), now=1000, environ=self.env)
        with mock.patch.object(release, "http_get", side_effect=AssertionError("network")):
            self.assertTrue(release.note(self.root, profile(), environ=self.env))

    def test_github_is_asked_at_most_once_a_day_unless_forced(self):
        gh = FakeGitHub()
        release.check(self.root, profile(), gh, now=1000, environ=self.env)
        release.check(self.root, profile(), gh, now=1000 + release.INTERVAL - 1, environ=self.env)
        self.assertEqual(len(gh.calls), 1)
        release.check(self.root, profile(), gh, now=1000 + release.INTERVAL, environ=self.env)
        self.assertEqual(len(gh.calls), 2)
        release.check(self.root, profile(), gh, now=1000 + release.INTERVAL, force=True, environ=self.env)
        self.assertEqual(len(gh.calls), 3)

    def test_the_same_or_an_older_release_says_nothing(self):
        for version in ("4.2.0", "4.1.0"):
            with self.subTest(version=version):
                release.check(self.root, profile(), FakeGitHub(version), force=True, environ=self.env)
                self.assertEqual(release.note(self.root, profile(), environ=self.env), "")

    def test_drafts_and_prereleases_are_not_offered(self):
        for gh in (FakeGitHub(draft=True), FakeGitHub(prerelease=True)):
            release.check(self.root, profile(), gh, force=True, environ=self.env)
            self.assertEqual(release.note(self.root, profile(), environ=self.env), "")

    def test_offline_and_bad_answers_are_silent_and_never_raise(self):
        for gh in (FakeGitHub(fail=OSError("offline")), FakeGitHub(fail=ValueError("bad json")),
                   lambda *a, **k: b"not json", lambda *a, **k: b"[]"):
            state = release.check(self.root, profile(), gh, force=True, environ=self.env)
            self.assertEqual(state["status"], "unreachable")
            self.assertEqual(release.note(self.root, profile(), environ=self.env), "")

    def test_turned_off_by_setting_or_environment_asks_nothing(self):
        gh = FakeGitHub()
        self.assertEqual(release.check(self.root, profile(), gh, force=True,
                                       environ={"MODDING_HARNESS_UPDATE_CHECK": "off"})["status"], "off")
        settings = self.root / release.SETTINGS
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text('{"v": 1, "check": false}')
        self.assertEqual(release.check(self.root, profile(), gh, force=True, environ=self.env)["status"], "off")
        self.assertEqual(gh.calls, [])

    def test_the_setting_is_read_in_every_encoding_windows_writes(self):
        """Release review 4.3 I5: PowerShell 5 writes a UTF-8 BOM (Set-Content -Encoding UTF8) or UTF-16 (`>`)."""
        settings = self.root / release.SETTINGS
        settings.parent.mkdir(parents=True, exist_ok=True)
        body = '{"v": 1, "check": false}'
        for raw in (body.encode("utf-8-sig"), body.encode("utf-16"), bytes([0xFE, 0xFF]) + body.encode("utf-16-be"),
                    b'{"v": 1, "check": "false"}', b'{"v": 1, "check": "off"}', b'{"v": 1, "check": 0}'):
            with self.subTest(raw[:12]):
                settings.write_bytes(raw)
                self.assertEqual(release.settings(self.root, self.env), (False, ""))

    def test_a_settings_file_that_cannot_be_read_is_off_and_says_why(self):
        settings = self.root / release.SETTINGS
        settings.parent.mkdir(parents=True, exist_ok=True)
        gh = FakeGitHub()
        for raw in (b"{not json", b"[1, 2]"):
            with self.subTest(raw):
                settings.write_bytes(raw)
                on, problem = release.settings(self.root, self.env)
                self.assertFalse(on)
                self.assertIn("update checks are off", problem)
                self.assertEqual(release.check(self.root, profile(), gh, force=True, environ=self.env)["status"], "off")
        self.assertEqual(gh.calls, [])

    def test_checking_stays_on_without_an_opt_out(self):
        settings = self.root / release.SETTINGS
        settings.parent.mkdir(parents=True, exist_ok=True)
        for raw in (b'{"v": 1}', b'{"v": 1, "check": true}', '{"v": 1, "check": true}'.encode("utf-8-sig")):
            settings.write_bytes(raw)
            self.assertEqual(release.settings(self.root, self.env), (True, ""))

    def test_the_setting_is_a_protected_local_file(self):
        self.assertIn(release.SETTINGS, installation.LOCAL_ONLY)


class FetchTests(Base):
    def test_new_release_verifies_the_tag_commit_and_workflow(self):
        policy = release.ReleaseProfile(REPO, "toolkit-{version}.zip", "toolkit", lambda root: "4.2.0",
                                        attest_from="4.4.0")
        with mock.patch.object(release.shutil, "which", return_value="gh"), \
             mock.patch.object(release.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            out = release.fetch(self.root, policy, FakeGitHub(version="4.4.0"))
        command = run.call_args.args[0]
        self.assertEqual(command[1:3], ["attestation", "verify"])
        self.assertEqual(command[4:], ["--repo", REPO, "--signer-workflow", f"{REPO}/.github/workflows/release.yml",
                                       "--source-ref", "refs/tags/v4.4.0", "--source-digest", COMMIT,
                                       "--deny-self-hosted-runners"])
        self.assertIn("GitHub attestation", out["provenance"])

    def test_bad_attestation_leaves_no_candidate(self):
        policy = release.ReleaseProfile(REPO, "toolkit-{version}.zip", "toolkit", lambda root: "4.2.0",
                                        attest_from="4.4.0")
        with mock.patch.object(release.shutil, "which", return_value="gh"), \
             mock.patch.object(release.subprocess, "run", return_value=mock.Mock(returncode=1)):
            with self.assertRaisesRegex(ValueError, "attestation verification failed"):
                release.fetch(self.root, policy, FakeGitHub(version="4.4.0"))
        self.assertFalse(list(release.updates_home(self.root).rglob("candidate.json")))
        self.assertFalse(list(release.updates_home(self.root).rglob("*.part")))

    def _fetch_with_gh_result(self, returncode, stderr=b""):
        policy = release.ReleaseProfile(REPO, "toolkit-{version}.zip", "toolkit", lambda root: "4.2.0",
                                        attest_from="4.4.0")
        with mock.patch.object(release.shutil, "which", return_value="gh"), \
             mock.patch.object(release.subprocess, "run", return_value=mock.Mock(returncode=returncode, stderr=stderr)):
            return release.fetch(self.root, policy, FakeGitHub(version="4.4.0"))

    def test_gh_that_is_not_signed_in_is_reported_not_treated_as_a_forgery(self):
        out = self._fetch_with_gh_result(4, b"To get started with GitHub CLI, please run:  gh auth login\n")
        self.assertIn("gh not signed in", out["provenance"])
        self.assertNotIn("build info and GitHub attestation", out["provenance"])

    # Shaped like real gh 2.102 output (MEASURED 2026-12-03): the parse error is the FIRST line, then the usage text.
    GH_USAGE_TAIL = (b"\nVerify the integrity and provenance of an artifact using its associated\n"
                     b"cryptographically signed attestations.\n\nUSAGE\n  gh attestation verify [<file-path>] [flags]\n\n"
                     b"LEARN MORE\n  Learn about exit codes using `gh help exit-codes`\n"
                     b"  Learn about accessibility experiences using `gh help accessibility`\n\n")

    def test_gh_too_old_for_a_flag_is_reported_not_treated_as_a_forgery(self):
        out = self._fetch_with_gh_result(1, b"unknown flag: --source-digest\n" + self.GH_USAGE_TAIL)
        self.assertIn("gh too old", out["provenance"])
        self.assertIn("--source-digest", out["provenance"])

    def test_gh_without_the_attestation_command_is_reported_not_treated_as_a_forgery(self):
        out = self._fetch_with_gh_result(1, b'unknown command "attestation" for "gh"\n\nUsage:  gh <command>\n')
        self.assertIn("gh too old", out["provenance"])

    def test_an_unknown_flag_this_code_does_not_pass_still_refuses(self):
        with self.assertRaises(ValueError):
            self._fetch_with_gh_result(1, b"unknown flag: --something-else\n" + self.GH_USAGE_TAIL)

    def test_too_old_words_after_the_first_line_still_refuse(self):
        with self.assertRaises(ValueError):
            self._fetch_with_gh_result(1, b"Error: verification failed\nunknown flag: --source-digest\n")

    def test_a_missing_attestation_refuses_and_names_gh_s_error_line(self):
        with self.assertRaisesRegex(ValueError, "verification failed.*HTTP 404"):
            self._fetch_with_gh_result(1, b"\nError: HTTP 404: Not Found (https://api.github.com/repos/x/y/attestations/z)\n")

    def test_a_failed_verification_refuses_and_names_gh_s_reason(self):
        with self.assertRaisesRegex(ValueError, "attestation verification failed.*no matching attestations"):
            self._fetch_with_gh_result(1, b"Loaded 1 attestation\nError: no matching attestations found\n")
        self.assertFalse(list(release.updates_home(self.root).rglob("candidate.json")))

    def test_another_exit_code_with_an_auth_word_still_refuses(self):
        with self.assertRaises(ValueError):
            self._fetch_with_gh_result(1, b"gh auth login required for this subject\n")

    def test_legacy_version_and_missing_gh_report_verification_level(self):
        policy = release.ReleaseProfile(REPO, "toolkit-{version}.zip", "toolkit", lambda root: "4.2.0",
                                        attest_from="4.4.0")
        with mock.patch.object(release.shutil, "which", return_value=None), \
             mock.patch.object(release.subprocess, "run") as run:
            legacy = release.fetch(self.root, policy, FakeGitHub(version="4.3.2"))
            current = release.fetch(self.root, policy, FakeGitHub(version="4.4.0"))
        self.assertIn("not required", legacy["provenance"])
        self.assertIn("gh unavailable", current["provenance"])
        run.assert_not_called()

    def test_fetch_restores_only_the_executable_bits_of_unix_members(self):
        members = {}
        for name, system, mode in (("executable", 3, 0o4710), ("ordinary", 3, 0o644), ("dos", 0, 0o755)):
            item = zipfile.ZipInfo("toolkit-4.3.0/bin/" + name)
            item.create_system = system
            item.external_attr = (stat.S_IFREG | mode) << 16
            members[name] = item
        changed = {}
        chmod = Path.chmod

        def remember(path, mode):
            changed[path.name] = mode
            chmod(path, mode)

        with mock.patch.object(Path, "chmod", remember):
            result = release.fetch(self.root, profile(), FakeGitHub(body=make_zip(extra=members)), environ=self.env)
        self.assertEqual(set(changed), {"executable"})
        self.assertEqual(changed["executable"] & 0o7111, 0o110)
        if os.name != "nt":
            executable = Path(result["source"]) / "bin" / "executable"
            self.assertEqual(executable.stat().st_mode & 0o7111, 0o110)

    def test_a_verified_release_is_unpacked_aside_and_nothing_installed_changes(self):
        before = self.installed_bytes()
        out = release.fetch(self.root, profile(), FakeGitHub())
        self.assertEqual(self.installed_bytes(), before)
        self.assertFalse(out["installed_changed"])
        candidate = json.loads(Path(out["candidate"]).read_text())
        self.assertEqual(set(candidate["files"]), {"BUILD-INFO", "setup.sh", "tools/a.py"})
        self.assertEqual(candidate["files"]["setup.sh"], hashlib.sha256(b"echo setup\n").hexdigest())
        self.assertTrue((Path(out["source"]) / "tools/a.py").is_file())

    def test_downloads_and_the_review_bundle_live_outside_the_install(self):
        """The reviewed upgrader refuses a bundle or source inside the root it upgrades (found by the E2E run)."""
        out = release.fetch(self.root, profile(), FakeGitHub())
        for key in ("zip", "source", "candidate", "bundle"):
            self.assertNotIn(self.root.resolve(), Path(out[key]).resolve().parents, key)

    def test_two_installs_never_share_an_update_folder(self):
        other = Path(self.tmp.name) / "other install"
        other.mkdir()
        self.assertNotEqual(release.updates_home(self.root), release.updates_home(other))

    def test_an_update_folder_inside_the_install_refuses(self):
        with self.assertRaisesRegex(ValueError, "outside the install"):
            release.updates_home(self.root, {"MODDING_HARNESS_UPDATES_DIR": str(self.root / "updates")})

    def test_the_installed_release_s_own_inventory_becomes_previous(self):
        out = release.fetch(self.root, profile(), FakeGitHub())
        previous = json.loads(Path(out["previous"]).read_text())
        self.assertEqual(previous["files"]["setup.sh"], hashlib.sha256(b"echo setup\n").hexdigest())
        self.assertIn("BUILD-INFO", previous["files"])
        self.assertEqual(list(Path(out["candidate"]).parent.glob("previous-*.part")), [])   # never left behind

    def test_no_installed_release_still_fetches_without_previous(self):
        for gh in (FakeGitHub(previous=None), FakeGitHub(previous=b"not the published bytes")):
            out = release.fetch(self.root, profile(), gh)
            self.assertIsNone(out["previous"])
            self.assertTrue(out["previous_note"])
            self.assertTrue(Path(out["candidate"]).is_file())

    def test_a_digest_mismatch_refuses_and_keeps_no_zip(self):
        gh = FakeGitHub(digest="sha256:" + "0" * 64)
        with self.assertRaisesRegex(ValueError, "SHA-256 does not match"):
            release.fetch(self.root, profile(), gh)
        self.assertEqual(list(release.updates_home(self.root).rglob("*.zip")), [])

    def test_no_published_digest_refuses(self):
        with self.assertRaisesRegex(ValueError, "no SHA-256 digest"):
            release.fetch(self.root, profile(), FakeGitHub(digest=""))

    def test_a_download_address_outside_the_repository_refuses(self):
        with self.assertRaisesRegex(ValueError, "not this repository"):
            release.fetch(self.root, profile(), FakeGitHub(url="https://example.invalid/toolkit-4.3.0.zip"))

    def test_a_download_address_with_dot_segments_or_extras_refuses(self):
        base = "https://github.com/{}/releases/download/".format(REPO)
        for url in (base + "v4.3.0/../../../evil/releases/download/v1/toolkit-4.3.0.zip",
                    base + "v4.3.0/%2e%2e/toolkit-4.3.0.zip", base + "v4.3.0/toolkit-4.3.0.zip?x=1",
                    "https://user@github.com/{}/releases/download/v4.3.0/toolkit-4.3.0.zip".format(REPO),
                    "http://github.com/{}/releases/download/v4.3.0/toolkit-4.3.0.zip".format(REPO)):
            with self.subTest(url):
                with self.assertRaisesRegex(ValueError, "not this repository"):
                    release.fetch(self.root, profile(), FakeGitHub(url=url))

    def test_each_fetch_names_a_fresh_review_bundle(self):
        """Release review 4.3 I6: the upgrader refuses an existing bundle folder, so a retry needs a new one."""
        first = release.fetch(self.root, profile(), FakeGitHub())
        Path(first["bundle"]).mkdir(parents=True)                    # as upgrade-stage would leave it
        second = release.fetch(self.root, profile(), FakeGitHub())
        self.assertNotEqual(first["bundle"], second["bundle"])
        self.assertFalse(Path(second["bundle"]).exists())

    def test_a_refused_release_leaves_nothing_unpacked(self):
        release.fetch(self.root, profile(), FakeGitHub())          # an earlier good fetch of the same version
        work = release.updates_home(self.root) / "4.3.0"
        with self.assertRaisesRegex(ValueError, "BUILD-INFO"):
            release.fetch(self.root, profile(), FakeGitHub(body=make_zip(commit="b" * 40)))
        self.assertFalse((work / "unpacked").exists())
        self.assertFalse((work / "candidate.json").exists())
        self.assertEqual(list(work.glob("*.zip")), [])

    def test_nothing_newer_refuses(self):
        with self.assertRaisesRegex(ValueError, "no newer release"):
            release.fetch(self.root, profile("4.3.0"), FakeGitHub())

    def test_build_info_must_name_the_release_and_its_commit(self):
        cases = {"version": make_zip(info_version="4.2.9"),
                 "commit": make_zip(commit="b" * 40)}
        for label, body in cases.items():
            with self.subTest(label):
                with self.assertRaisesRegex(ValueError, "BUILD-INFO"):
                    release.fetch(self.root, profile(), FakeGitHub(body=body))

    def test_a_damaged_zip_refuses_cleanly(self):
        body = bytearray(make_zip())
        body[40] ^= 0xFF                                  # inside the first member's data: its CRC no longer matches
        with self.assertRaisesRegex(ValueError, "damaged"):
            release.fetch(self.root, profile(), FakeGitHub(body=bytes(body)))

    @unittest.skipUnless(os.name == "nt", "Windows filename rules")
    def test_windows_names_that_cannot_be_preserved_refuse_before_unpacking(self):
        work = release.updates_home(self.root) / "4.3.0"
        for name in ("ordinary.txt.", "nested /notes.txt", "AUX.txt", "file?.txt"):
            with self.subTest(name):
                body = make_zip(extra={"toolkit-4.3.0/" + name: b"fixture"})
                before = self.installed_bytes()
                with self.assertRaisesRegex(ValueError, "Windows release ZIP name"):
                    release.fetch(self.root, profile(), FakeGitHub(body=body))
                self.assertFalse((work / "unpacked").exists())
                self.assertFalse((work / "candidate.json").exists())
                self.assertEqual(self.installed_bytes(), before)

    def test_ordinary_nested_release_name_survives_extraction_and_inventory(self):
        rel = "nested folder/ordinary.txt"
        body = make_zip(extra={"toolkit-4.3.0/" + rel: b"fixture"})
        result = release.fetch(self.root, profile(), FakeGitHub(body=body))
        self.assertEqual((Path(result["source"]) / rel).read_bytes(), b"fixture")
        inventory = json.loads(Path(result["candidate"]).read_text(encoding="utf-8"))
        self.assertEqual(inventory["files"][rel], hashlib.sha256(b"fixture").hexdigest())

    def test_a_member_name_shortened_by_the_zip_reader_is_refused(self):
        name = b"toolkit-4.3.0/ordinary.txt_"
        body = make_zip(extra={name.decode("ascii"): b"fixture"})
        self.assertEqual(body.count(name), 2, "the name is in the local and central headers")
        body = body.replace(name, name[:-1] + bytes(1))
        with self.assertRaisesRegex(ValueError, "ZIP member name changed"):
            release.fetch(self.root, profile(), FakeGitHub(body=body))
        self.assertFalse((release.updates_home(self.root) / "4.3.0" / "unpacked").exists())

    @unittest.skipUnless(os.name == "nt", "case-insensitive Windows directory names")
    def test_differently_cased_directories_with_distinct_files_refuse(self):
        body = make_zip(extra={"toolkit-4.3.0/Examples/first.txt": b"first",
                              "toolkit-4.3.0/examples/second.txt": b"second"})
        with self.assertRaisesRegex(ValueError, "ambiguous Windows release ZIP path"):
            release.fetch(self.root, profile(), FakeGitHub(body=body))
        self.assertFalse((release.updates_home(self.root) / "4.3.0" / "unpacked").exists())

    def test_unsafe_zips_refuse(self):
        link = zipfile.ZipInfo("toolkit-4.3.0/link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        cases = {"dotdot": {"toolkit-4.3.0/../evil.py": "x"}, "absolute": {"/evil.py": "x"},
                 "drive": {"C:/evil.py": "x"}, "two roots": {"other/evil.py": "x"},
                 "case twins": {"toolkit-4.3.0/Setup.sh": "x"}, "link": {"toolkit-4.3.0/link": link}}
        for label, extra in cases.items():
            with self.subTest(label):
                before = self.installed_bytes()
                with self.assertRaises(ValueError):
                    release.fetch(self.root, profile(), FakeGitHub(body=make_zip(extra=extra)))
                self.assertEqual(self.installed_bytes(), before)
                self.assertFalse((self.root / "evil.py").exists())
                self.assertFalse((self.root.parent / "evil.py").exists())


if __name__ == "__main__":
    unittest.main()
