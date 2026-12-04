"""GUI policy loading and comparison (D2)."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from advisor.gui_policy import GuiPolicy, load_gui_policy, parse_version


def write_policy(directory, text):
    path = Path(directory) / 'pyproject.toml'
    path.write_text(text, encoding='utf-8')
    return path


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


class LoadPolicyTests(unittest.TestCase):
    def test_none_path_means_no_gate(self):
        self.assertIsNone(load_gui_policy(None))

    def test_reads_min_supported(self):
        with TemporaryDirectory() as tmp:
            path = write_policy(tmp, '[tool.gui.release]\n'
                                     'min_supported = "0.1.6"\n')
            policy = load_gui_policy(path)
        self.assertIsNotNone(policy)
        self.assertEqual(policy.min_supported, '0.1.6')

    def test_missing_section_means_no_gate(self):
        with TemporaryDirectory() as tmp:
            path = write_policy(tmp, '[project]\nname = "x"\n')
            self.assertIsNone(load_gui_policy(path))

    def test_empty_min_supported_means_no_gate(self):
        with TemporaryDirectory() as tmp:
            path = write_policy(tmp, '[tool.gui.release]\nmin_supported = ""\n')
            self.assertIsNone(load_gui_policy(path))

    def test_missing_file_is_an_error(self):
        with TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                load_gui_policy(Path(tmp) / 'nope.toml')

    def test_invalid_version_is_an_error(self):
        with TemporaryDirectory() as tmp:
            path = write_policy(tmp, '[tool.gui.release]\n'
                                     'min_supported = "latest"\n')
            with self.assertRaises(ValueError):
                load_gui_policy(path)

    def test_unparseable_client_is_treated_as_zero(self):
        policy = GuiPolicy('0.1.6')
        self.assertEqual(policy.check(None), '0.0.0')
        self.assertEqual(policy.check('dev-build'), '0.0.0')


if __name__ == '__main__':
    unittest.main()
