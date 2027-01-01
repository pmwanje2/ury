"""A repeated round is recognised by its id; the same id with other items is refused by name."""
import json
import unittest

from ury.ury.doctype.ury_order import test_split_bill_release as fixtures


class RepeatedRound(unittest.TestCase):
    def setUp(self):
        harness = fixtures.TestSplitBillAndPrintRelease()
        harness.load_print_api = False
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        self.order = harness.order
        self.saved = fixtures.Doc(ury_applied_rounds=json.dumps({"round-1": "digest-1"}), ury_last_round_id="round-1")

    def test_the_same_round_with_the_same_items_is_already_applied(self):
        self.assertTrue(self.order._is_applied_round(self.saved, "round-1", "digest-1"))

    def test_the_same_round_with_other_items_is_refused_by_name(self):
        with self.assertRaisesRegex(ValueError, "URY_ROUND_PAYLOAD_MISMATCH: This round was already saved"):
            self.order._is_applied_round(self.saved, "round-1", "digest-2")

    def test_a_new_round_is_not_applied_yet(self):
        self.assertFalse(self.order._is_applied_round(self.saved, "round-2", "digest-2"))


if __name__ == "__main__":
    unittest.main()
