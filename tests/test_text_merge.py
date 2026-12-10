"""Undo only a test's own line edits while keeping independent edits to the same file."""
import unittest

from modding_harness.text_merge import is_text, undo_test_edits

ORIGINAL = b"enabled: true\ncooldown: 60\nhistory: 35\ninline: false\n"
PUBLISHED = b"enabled: false\ncooldown: 60\nhistory: 35\ninline: false\n"   # the test turned it off


class UndoTestEdits(unittest.TestCase):
    def test_other_lines_stay_and_the_test_line_goes_back(self):
        current = PUBLISHED.replace(b"history: 35", b"history: 50")
        self.assertEqual(undo_test_edits(ORIGINAL, PUBLISHED, current),
                         b"enabled: true\ncooldown: 60\nhistory: 50\ninline: false\n")

    def test_lines_added_and_removed_elsewhere_are_kept(self):
        current = PUBLISHED.replace(b"history: 35\n", b"").replace(b"inline: false\n", b"inline: false\nnew: 1\n")
        self.assertEqual(undo_test_edits(ORIGINAL, PUBLISHED, current),
                         b"enabled: true\ncooldown: 60\ninline: false\nnew: 1\n")

    def test_the_same_line_edited_by_both_is_a_conflict(self):
        current = PUBLISHED.replace(b"enabled: false", b"enabled: maybe")
        self.assertIsNone(undo_test_edits(ORIGINAL, PUBLISHED, current))

    def test_an_edit_on_the_neighbouring_line_is_merged(self):
        # User ruling 2026-12-08: neighbours merge (flat key: value configs are line-independent).
        current = PUBLISHED.replace(b"cooldown: 60", b"cooldown: 30")
        self.assertEqual(undo_test_edits(ORIGINAL, PUBLISHED, current),
                         b"enabled: true\ncooldown: 30\nhistory: 35\ninline: false\n")
        current = PUBLISHED.replace(b"cooldown: 60\n", b"")
        self.assertEqual(undo_test_edits(ORIGINAL, PUBLISHED, current),
                         b"enabled: true\nhistory: 35\ninline: false\n")

    def test_a_three_line_file_edited_around_the_test_line_merges(self):
        original = b"enabled: true\nperNPCCooldownSeconds: 60\neventHistoryCount: 35\n"
        published = b"enabled: false\nperNPCCooldownSeconds: 60\neventHistoryCount: 35\n"
        current = b"enabled: false\nperNPCCooldownSeconds: 45\neventHistoryCount: 20\n"
        self.assertEqual(undo_test_edits(original, published, current),
                         b"enabled: true\nperNPCCooldownSeconds: 45\neventHistoryCount: 20\n")

    def test_an_insertion_at_the_edge_of_the_test_change_is_a_conflict(self):
        # The order of the inserted line and the restored line would be a guess.
        after = PUBLISHED.replace(b"enabled: false\n", b"enabled: false\nextra: 1\n")
        before = b"extra: 1\n" + PUBLISHED
        for current in (after, before):
            self.assertIsNone(undo_test_edits(ORIGINAL, PUBLISHED, current))

    def test_restoring_a_test_deleted_line_at_the_edge_of_another_edit_is_a_conflict(self):
        original = b"a\nb\nc\n"
        published = b"a\nc\n"                    # the test deleted b; undoing it re-inserts b
        self.assertIsNone(undo_test_edits(original, published, b"A\nc\n"))
        self.assertEqual(undo_test_edits(original, published, b"a\nc\nd\n"), b"a\nb\nc\nd\n")

    def test_removing_a_test_inserted_line_merges_with_edits_around_it(self):
        original = b"a\nb\nc\n"
        published = b"a\ntest\nb\nc\n"          # the test inserted a line between a and b
        self.assertEqual(undo_test_edits(original, published, b"A\ntest\nb\nc\n"), b"A\nb\nc\n")
        # Another session inserting next to the test's line still refuses: the order would be a guess.
        self.assertIsNone(undo_test_edits(original, published, b"a\ntest\nnew\nb\nc\n"))
        self.assertEqual(undo_test_edits(original, published, b"a\ntest\nb\nC\n"), b"a\nb\nC\n")

    def test_unchanged_by_others_restores_the_original_exactly(self):
        self.assertEqual(undo_test_edits(ORIGINAL, PUBLISHED, PUBLISHED), ORIGINAL)

    def test_crlf_and_a_missing_final_newline_survive(self):
        original = b"a: 1\r\nb: 2\r\nc: 3\r\nd: 4"
        published = b"a: 9\r\nb: 2\r\nc: 3\r\nd: 4"
        current = b"a: 9\r\nb: 2\r\nc: 3\r\nd: 5"
        self.assertEqual(undo_test_edits(original, published, current), b"a: 1\r\nb: 2\r\nc: 3\r\nd: 5")

    def test_several_test_edits_each_go_back(self):
        original = b"1\n2\n3\n4\n5\n6\n7\n"
        published = b"one\n2\n3\n4\n5\n6\nseven\n"
        current = b"one\n2\n3\nfour\n5\n6\nseven\n"
        self.assertEqual(undo_test_edits(original, published, current), b"1\n2\n3\nfour\n5\n6\n7\n")

    def test_binary_content_is_never_merged(self):
        self.assertIsNone(undo_test_edits(b"a\x00\n1\n2\n3\n", b"b\x00\n1\n2\n3\n", b"b\x00\n1\n2\n4\n"))

    def test_is_text_names_what_can_be_merged(self):
        self.assertTrue(is_text(b"a: 1\n"))
        self.assertFalse(is_text(b"MZ\x00\x01"))
        self.assertFalse(is_text(b"\xff\xfe"))

    def test_text_that_is_not_utf8_is_never_merged(self):
        self.assertIsNone(undo_test_edits(b"\xff\n1\n2\n3\n", b"\xfe\n1\n2\n3\n", b"\xfe\n1\n2\n4\n"))


if __name__ == "__main__":
    unittest.main()
