import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from modding_harness import windows_recycle


class WindowsRecycleTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="recycle-receipt-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.original = self.root / "file.txt"
        self.original.write_bytes(b"scratch fixture")

    @unittest.skipUnless(os.name == "nt", "Windows Shell integration")
    def test_windows_recycles_a_file_and_a_directory_and_reports_missing_items(self):
        folder = self.root / "directory"
        folder.mkdir()
        (folder / "nested.txt").write_bytes(b"nested fixture")
        missing = self.root / "missing"
        result = windows_recycle.recycle([self.original, folder, missing])
        self.assertIsNone(result[str(self.original)])
        self.assertIsNone(result[str(folder)])
        self.assertFalse(self.original.exists())
        self.assertFalse(folder.exists())
        self.assertTrue(result[str(missing)])

    def test_rejected_volume_does_not_call_the_move(self):
        shell = Mock()
        shell.check_volume.side_effect = OSError("The source volume disables recycling")
        with self.assertRaisesRegex(OSError, "disables recycling"):
            windows_recycle._recycle_one(shell, self.original, object())
        shell.recycle_item.assert_not_called()
        self.assertEqual(self.original.read_bytes(), b"scratch fixture")

    def test_receipt_outside_the_bin_is_refused(self):
        with self.assertRaisesRegex(OSError, "outside the Recycle Bin"):
            windows_recycle._confirmed_move(self.original, self.original.lstat(), self.original)

    def test_receipt_for_different_bytes_is_refused(self):
        destination = Mock(parts=("C:\\", "$Recycle.Bin", "sid", "fixture"))
        prior = self.original.lstat()
        destination.lstat.return_value = Mock(st_dev=prior.st_dev, st_ino=prior.st_ino + 1)
        with self.assertRaisesRegex(OSError, "does not match"):
            windows_recycle._confirmed_move(self.original, prior, destination)

    def test_receipt_does_not_hide_an_existing_source(self):
        destination = Mock(parts=("C:\\", "$Recycle.Bin", "sid", "fixture"))
        prior = self.original.lstat()
        destination.lstat.return_value = prior
        with self.assertRaisesRegex(OSError, "source path still exists"):
            windows_recycle._confirmed_move(self.original, prior, destination)


class _Stop(Exception):
    pass


def _short_name(path):
    import ctypes
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
    return Path(buf.value) if n else None


@unittest.skipUnless(os.name == "nt", "8.3 short names and junctions are Windows-only")
class WindowsRecycleLandingTests(unittest.TestCase):
    """GitHub's runner profile is RUNNER~1 (an 8.3 short name): a short name spells the same place, a junction does not."""

    def setUp(self):
        folder = TemporaryDirectory(prefix="recycle-landing-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.shell = Mock()
        self.shell.recycle_item.side_effect = _Stop

    def test_an_8dot3_short_name_reaches_the_move(self):
        long_dir = self.root / "a long folder name"
        long_dir.mkdir()
        (long_dir / "file.txt").write_bytes(b"fixture")
        short = _short_name(long_dir)
        if short is None or short.name.casefold() == long_dir.name.casefold():
            self.skipTest("8.3 short names are disabled on this volume")
        with self.assertRaises(_Stop):
            windows_recycle._recycle_one(self.shell, short / "file.txt", object())
        self.shell.recycle_item.assert_called_once()

    def test_a_case_difference_reaches_the_move(self):
        (self.root / "File.txt").write_bytes(b"fixture")
        with self.assertRaises(_Stop):
            windows_recycle._recycle_one(self.shell, self.root / "FILE.TXT", object())

    def test_a_junction_above_the_item_is_still_refused(self):
        import _winapi
        real = self.root / "real"
        real.mkdir()
        (real / "file.txt").write_bytes(b"fixture")
        link = self.root / "link"
        _winapi.CreateJunction(str(real), str(link))
        self.addCleanup(os.rmdir, link)
        with self.assertRaisesRegex(OSError, "link or mount"):
            windows_recycle._recycle_one(self.shell, link / "file.txt", object())
        self.shell.recycle_item.assert_not_called()
        self.assertEqual((real / "file.txt").read_bytes(), b"fixture")

    def test_an_unexpandable_path_is_refused(self):
        (self.root / "file.txt").write_bytes(b"fixture")
        original = windows_recycle._long_path if hasattr(windows_recycle, "_long_path") else None
        self.assertIsNotNone(original, "windows_recycle._long_path is missing")
        windows_recycle._long_path = Mock(side_effect=OSError("GetLongPathNameW failed"))
        self.addCleanup(setattr, windows_recycle, "_long_path", original)
        with self.assertRaisesRegex(OSError, "GetLongPathNameW"):
            windows_recycle._recycle_one(self.shell, self.root / "file.txt", object())
        self.shell.recycle_item.assert_not_called()
