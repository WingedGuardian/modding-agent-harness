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
