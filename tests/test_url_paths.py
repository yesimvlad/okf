"""Regression coverage for Windows paths leaking into public web resources."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from check_site import Page, check_local
from export_public import relative_target
from export_site import base_url, build, page_name, render
from markdown_links import destinations, has_backslash_path
from okf import split_document

NOW = datetime(2026, 12, 18, tzinfo=timezone.utc)
BASE = 'https://yesim.app/knowledge/'


def fixture(root):
    root.mkdir()
    (root/'index.md').write_text('---\nokf_version: "0.3"\n---\n# Index\n', encoding='utf-8')
    (root/'products/data').mkdir(parents=True)
    (root/'products/data/index.md').write_text('# Data products\n', encoding='utf-8')
    for path, lang, title in [('markets/en.md', 'en', 'English'), ('markets/pl.md', 'pl', 'Polski'),
                              ('markets/ro.md', 'ro', 'Română'), ('markets/ar.md', 'ar', 'العربية'),
                              ('brand/company.md', 'en', 'Company'), ('products/data/mobile.md', 'en', 'Mobile')]:
        meta = {'type': 'Market' if path.startswith('markets/') else 'Product', 'id': 'yesim:'+path[:-3],
                'title': title, 'description': 'Test guidance.', 'language': lang, 'audience': 'public',
                'status': 'stable', 'sources': [{'id': 'official', 'resource': 'https://yesim.app/'}],
                'generated': {'by': 'test/1', 'at': '2026-12-01T00:00:00Z'},
                'verified': {'by': 'team:test', 'at': '2026-12-02T00:00:00Z'}, 'stale_after': '2026-12-31'}
        if path.startswith('markets/'):meta['translation_group'] = 'test-market'
        body = '# '+title+'\n\n[Company](/brand/company.md#company) [Directory](/products/data/index.md)\n\n'
        body += '[Reference][company]\n\n[company]: /brand/company.md\n\n'
        # Backslashes in examples are content; no global replacement is acceptable.
        body += '`C:\\Users\\traveler` and `[Example](brand\\company.md)`\n\n```text\nbrand\\company.md\n```\n'
        target = root/path;target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('---\n'+yaml.safe_dump(meta, sort_keys=False, allow_unicode=True)+'---\n\n'+body, encoding='utf-8')


class WebPathTests(unittest.TestCase):
    def test_url_serialization_does_not_use_windows_filesystem_paths(self):
        # Reproduce the original str(Path(...)) bug on Linux too.
        with patch('export_site.Path', PureWindowsPath):
            self.assertEqual(page_name('brand/company.md'), 'brand/company.html')
        self.assertEqual(relative_target('markets/en.md', 'brand/company.md', 'company', 'view=full'),
                         '../brand/company.md?view=full#company')
        self.assertEqual(relative_target('products/data/mobile.md', 'assets/device guide.png'),
                         '../../assets/device%20guide.png')

    def test_multilingual_nested_build_has_portable_urls_utf8_and_checksums(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)/'source';fixture(root);out = Path(temp)/'site'
            build(root, out, BASE, NOW)
            errors, manifest, count = check_local(out, now=NOW)
            self.assertEqual(errors, []);self.assertEqual(count, 11)
            self.assertIn('products/data/index.md', [x['path'] for x in manifest['index_pages']])
            for record in manifest['records']:
                self.assertEqual(record['concept_id'], record['path'][:-3])
                self.assertEqual(record['html_url'], BASE+record['path'][:-3]+'.html')
                self.assertEqual(record['sha256'], hashlib.sha256((out/record['path']).read_bytes()).hexdigest())
            for html in out.rglob('*.html'):
                text = html.read_text(encoding='utf-8');page = Page();page.feed(text)
                self.assertEqual(page.invalid_urls, [])
                graph = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', text, re.S)[1])
                self.assertFalse(has_backslash_path(graph['@id']));self.assertFalse(has_backslash_path(graph['url']))
            for path in out.rglob('*'):
                if path.is_file() and path.suffix in {'.md', '.html', '.json', '.txt', '.xml'}:
                    self.assertNotIn(b'\r\n', path.read_bytes(), str(path))
                if path.suffix == '.md':
                    _, body = split_document(path.read_text(encoding='utf-8'))
                    self.assertFalse(any(has_backslash_path(x.target) for x in destinations(body)))
            for prefix in ['', 'okf/']:
                text = (out/(prefix+'markets/ro.md')).read_text(encoding='utf-8')
                self.assertIn('Română', text);self.assertIn('`C:\\Users\\traveler`', text)
                self.assertIn('`[Example](brand\\company.md)`', text)
            self.assertIn('dir="rtl"', (out/'markets/ar.html').read_text(encoding='utf-8'))

    def test_checker_rejects_bad_urls_in_each_export_format(self):
        cases = [('brand/company.html', 'href="'+BASE+'brand/company.html"', 'href="'+BASE+'brand\\company.html"'),
                 ('markets/en.html', 'hreflang="pl" href="'+BASE+'markets/pl.html"', 'hreflang="pl" href="'+BASE+'markets%5Cpl.html"'),
                 ('markets/en.html', 'href="../brand/company.html#company"', 'href="../brand\\company.html#company"'),
                 ('products/data/index.md', '(mobile.md)', '(..\\data\\mobile.md)'),
                 ('okf/markets/en.md', '(../brand/company.md#company)', '(../brand\\company.md#company)'),
                 ('llms.txt', BASE+'markets/en.md', BASE+'markets\\en.md'),
                 ('sitemap.xml', BASE+'brand/company.html', BASE+'brand%5Ccompany.html'),
                 ('manifest.json', '"concept_id": "brand/company"', '"concept_id": "brand\\\\company"'),
                 ('okf/manifest.json', '"concept_id": "brand/company"', '"concept_id": "brand\\\\company"')]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)/'source';fixture(root);out = Path(temp)/'site';build(root, out, BASE, NOW)
            for rel, before, after in cases:
                with self.subTest(file=rel, value=after):
                    path = out/rel;original = path.read_bytes();text = original.decode('utf-8')
                    self.assertIn(before, text)
                    path.write_text(text.replace(before, after, 1), encoding='utf-8', newline='\n')
                    try:self.assertTrue(any('backslash' in x for x in check_local(out, now=NOW)[0]))
                    finally:path.write_bytes(original)

    def test_bad_base_urls_and_content_links_are_rejected(self):
        for value in [BASE+'brand\\', BASE+'brand%5c/', 'https://yesim.app\\example.com/knowledge/']:
            with self.subTest(value=value), self.assertRaises(ValueError):base_url(value)
        for body in ['<a href="brand\\company.html">Company</a>', '[Company](brand%5Ccompany.html)']:
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, 'backslash'):render(body)

    def test_backslash_query_values_and_code_are_preserved(self):
        self.assertFalse(has_backslash_path('https://example.com/search?q=a%5Cb'))
        self.assertIn('C:\\Users', render('`C:\\Users`'))


if __name__ == '__main__':unittest.main()
