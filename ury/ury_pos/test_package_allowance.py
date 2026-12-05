import unittest


class TestPackageAllowance(unittest.TestCase):
    def validate(self, requested, covered, remaining, total, paid, ref="A"):
        from ury.ury_pos.package_allowance import validate_absorption

        validate_absorption(requested=requested, covered=covered, remaining=remaining,
                            total=total, paid=paid, allowance_ref=ref)

    def test_full_absorption(self):
        self.validate(40, 40, 60, 40, 40)

    def test_split_covers_excess(self):
        self.validate(40, 40, 40, 100, 100)

    def test_excess_requires_split(self):
        with self.assertRaisesRegex(ValueError, "split"):
            self.validate(40, 40, 40, 100, 40)

    def test_over_allowance_refused(self):
        with self.assertRaisesRegex(ValueError, "allowance"):
            self.validate(50, 40, 40, 50, 50)

    def test_ineligible_guest_refused(self):
        with self.assertRaisesRegex(ValueError, "eligible"):
            self.validate(40, 0, 0, 40, 40, ref=None)
