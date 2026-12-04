"""GUI policy parsing and comparison (D2)."""
import unittest

from advisor.gui_policy import (GuiPolicy, parse_gui_min_supported,
                                parse_version)


class ParseVersionTests(unittest.TestCase):
    def test_valid_and_invalid(self):
        self.assertEqual(parse_version('1.2.3'), (1, 2, 3))
        self.assertEqual(parse_version(' 0.1.10 '), (0, 1, 10))
        for value in (None, '', 'v1.2.3', '1.2', '1.2.3.4', 'x.y.z', 3):
            self.assertIsNone(parse_version(value))

    def test_numeric_comparison_not_lexical(self):
        policy = GuiPolicy('0.1.6')
        self.assertIsNone(policy.check('0.1.10'))
        self.assertEqual(policy.check('0.1.5'), '0.1.5')
        self.assertIsNone(policy.check('0.1.6'))


class ParseConfigTests(unittest.TestCase):
    def test_empty_means_no_gate(self):
        self.assertIsNone(parse_gui_min_supported(None))
        self.assertIsNone(parse_gui_min_supported(''))
        self.assertIsNone(parse_gui_min_supported('   '))

    def test_reads_min_supported(self):
        policy = parse_gui_min_supported(' 0.1.6 ')
        self.assertIsNotNone(policy)
        self.assertEqual(policy.min_supported, '0.1.6')

    def test_invalid_version_is_an_error(self):
        for value in ('latest', '0.1', 3):
            with self.assertRaises(ValueError, msg=repr(value)):
                parse_gui_min_supported(value)

    def test_unparseable_client_is_treated_as_zero(self):
        policy = GuiPolicy('0.1.6')
        self.assertEqual(policy.check(None), '0.0.0')
        self.assertEqual(policy.check('dev-build'), '0.0.0')


if __name__ == '__main__':
    unittest.main()
