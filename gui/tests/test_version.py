import unittest

from gui.version import compare, is_newer, parse


class ParseTests(unittest.TestCase):
    def test_accepts_plain_x_y_z(self):
        self.assertEqual(parse('0.1.6'), (0, 1, 6))
        self.assertEqual(parse('10.20.30'), (10, 20, 30))
        self.assertEqual(parse(' 0.1.6 '), (0, 1, 6))

    def test_rejects_other_shapes(self):
        for value in ('', 'v0.1.6', '0.1', '0.1.6.7', '0.1.6-beta',
                      'latest', None, 116, '0..1'):
            with self.subTest(value=value):
                self.assertIsNone(parse(value))


class CompareTests(unittest.TestCase):
    def test_orders_numerically_not_lexically(self):
        self.assertEqual(compare('0.1.10', '0.1.9'), 1)
        self.assertEqual(compare('0.1.9', '0.1.10'), -1)
        self.assertEqual(compare('0.2.0', '0.1.99'), 1)

    def test_equal_versions(self):
        self.assertEqual(compare('0.1.6', '0.1.6'), 0)

    def test_unparseable_is_not_comparable(self):
        self.assertIsNone(compare('0.1.6', 'v0.1.6'))
        self.assertIsNone(compare('bad', '0.1.6'))

    def test_is_newer(self):
        self.assertTrue(is_newer('0.1.7', '0.1.6'))
        self.assertFalse(is_newer('0.1.6', '0.1.6'))
        self.assertFalse(is_newer('0.1.5', '0.1.6'))
        self.assertFalse(is_newer('bad', '0.1.6'))


if __name__ == '__main__':
    unittest.main()
