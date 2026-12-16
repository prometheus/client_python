import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class TestPackaging(unittest.TestCase):
    def test_pyproject_uses_normalized_package_name(self):
        pyproject = ROOT / 'pyproject.toml'
        if not pyproject.is_file():
            self.skipTest('pyproject.toml not present in test environment')
        content = pyproject.read_text(encoding='utf-8')
        in_project = False
        name = None
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith('['):
                if in_project:
                    break
                in_project = stripped == '[project]'
                continue
            if in_project:
                match = re.match(r'^name\s*=\s*["\']([^"\']+)["\']', stripped)
                if match is not None:
                    name = match.group(1)
                    break
        self.assertEqual(name, 'prometheus-client')

    def test_readme_uses_normalized_pypi_links(self):
        readme = ROOT / 'README.md'
        if not readme.is_file():
            self.skipTest('README.md not present in test environment')
        content = readme.read_text(encoding='utf-8')
        self.assertIn('pip install prometheus-client', content)
        self.assertNotIn('pypi.python.org/pypi/prometheus_client', content)
        self.assertNotIn('pypi.org/project/prometheus_client', content)
        self.assertIn('https://pypi.org/project/prometheus-client/', content)

    def test_docs_menu_uses_normalized_pypi_link(self):
        menu = ROOT / 'docs' / 'data' / 'menu' / 'more.yaml'
        if not menu.is_file():
            self.skipTest('docs/data/menu/more.yaml not present in test environment')
        content = menu.read_text(encoding='utf-8')
        self.assertNotIn('pypi.python.org/pypi/prometheus_client', content)
        self.assertNotIn('pypi.org/project/prometheus_client', content)
        self.assertIn('https://pypi.org/project/prometheus-client/', content)
