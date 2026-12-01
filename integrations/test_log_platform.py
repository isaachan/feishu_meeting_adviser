"""Log platform guards: one byte-identical jsonlog per service, wired into every CLI."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SERVICES = {'advisor': 'advisor', 'bot': 'bot', 'auth': 'auth', 'stt-server': 'stt_server',
            'llm-gateway': 'llm_gateway', 'admin-site': 'admin_site'}


class JsonLogParityTests(unittest.TestCase):
    def test_every_service_ships_the_same_jsonlog(self):
        sources = {name: (ROOT / name / 'src' / package / 'jsonlog.py').read_bytes()
                   for name, package in SERVICES.items()}
        self.assertEqual(len(set(sources.values())), 1, 'jsonlog.py copies drifted apart')

    def test_every_service_wires_setup_logging(self):
        for name, package in SERVICES.items():
            main = (ROOT / name / 'src' / package / '__main__.py').read_text()
            normalized = main.replace('"', "'")
            self.assertIn(f"setup_logging('{name}', version=__version__)", normalized, name)
            self.assertNotIn('basicConfig', main, name)


if __name__ == '__main__':
    unittest.main()
