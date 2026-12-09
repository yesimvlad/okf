import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from knowledge_monitor import (MainText, SafeRedirect, allowed_url, collect_sources, digest,
                               due_for_full, monitor, notify, observe, restore_run_id, slack_message)
from public_version import public_content_version, source_commit
from export_site import build
from okf import load_yaml

NOW = datetime(2026, 12, 9, 10, tzinfo=timezone.utc)
CONFIG = {'schema_version': 1, 'interval_days': 14, 'timezone': 'Europe/Paris', 'workers': 2,
          'allowed_hosts': ['yesim.app', 'yesim.tech', 'help.yesim.tech'],
          'site_base': 'https://yesim.app/knowledge/'}
HOOK = 'https://hooks.slack.com/services/TEST/TEST/NOT-A-REAL-WEBHOOK'


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'source'; self.root.mkdir()
        (self.root / 'index.md').write_text('---\nokf_version: "0.3"\n---\n# Index\n')
        self.meta = {'type': 'Market', 'title': 'English', 'description': 'English product reference',
                     'resource': 'https://yesim.app/', 'sources': [{'id': 's', 'resource': 'https://yesim.app/'}],
                     'status': 'stable', 'audience': 'public', 'language': 'en',
                     'generated': {'by': 'agent/1', 'at': '2026-12-01'},
                     'verified': {'by': 'agent/2', 'at': '2026-12-02'}, 'stale_after': '2027-01-30'}
        self.put('markets/en.md', self.meta, '# English\n\nUseful content.\n')

    def tearDown(self): self.temp.cleanup()

    def put(self, rel, meta, body):
        p = self.root / rel; p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('---\n' + yaml.safe_dump(meta, sort_keys=False) + '---\n' + body)

    @staticmethod
    def observer(url, config):
        text = 'Plan starts on first network connection. ' * 6
        return {'ok': True, 'status': 200, 'final_url': url, 'canonical': [url], 'language': 'en',
                'text': text, 'fingerprint': digest({'text': text}), 'raw_sha256': hashlib.sha256(text.encode()).hexdigest()}

    @staticmethod
    def missing(url, config): return {'ok': False, 'status': 404}

    def run_monitor(self, previous=None, **kw):
        return monitor(self.root, CONFIG, previous, now=kw.pop('now', NOW),
                       observer=kw.pop('observer', self.observer), fetcher=kw.pop('fetcher', self.missing), **kw)

    def test_calendar_interval_is_fourteen_days_including_dst(self):
        s = {'last_full_check_at': '2026-03-16T08:17:00Z'}
        self.assertFalse(due_for_full(s, CONFIG, datetime(2026, 3, 29, 7, 17, tzinfo=timezone.utc)))
        self.assertTrue(due_for_full(s, CONFIG, datetime(2026, 3, 30, 7, 17, tzinfo=timezone.utc)))
        self.assertTrue(due_for_full({}, CONFIG, NOW))
        self.assertTrue(due_for_full({'last_full_check_at': 'tomorrow'}, CONFIG, NOW))
        self.assertTrue(due_for_full({'last_full_check_at': '2027-01-01'}, CONFIG, NOW))

    def test_first_snapshot_is_observation_not_approval(self):
        before = (self.root / 'markets/en.md').read_bytes()
        r, s = self.run_monitor()
        self.assertEqual(len(r['baseline_created']), 1); self.assertFalse(r['pending_source_changes'])
        self.assertTrue(r['full_check_complete']); self.assertTrue(r['actions']['website_update_required'])
        self.assertEqual(before, (self.root / 'markets/en.md').read_bytes())
        self.assertNotIn('verified', s)

    def test_daily_run_does_not_fetch_all_sources_but_detects_expiry(self):
        r, s = self.run_monitor()
        self.meta['stale_after'] = '2026-12-10'; self.put('markets/en.md', self.meta, '# English\n')
        with patch('knowledge_monitor.observe', side_effect=AssertionError('source crawl not due')):
            r, _ = self.run_monitor(s, now=NOW + timedelta(days=1), observer=lambda *a: self.fail('unexpected source crawl'))
        self.assertFalse(r['full_check']); self.assertIn('markets/en.md', r['stale_records'])
        self.assertTrue(r['publication_blocked']); self.assertFalse(r['actions']['website_update_required'])

    def test_new_source_forces_scan_before_fourteen_days(self):
        _, s = self.run_monitor()
        self.meta['sources'].append({'resource': 'https://help.yesim.tech/new-guide/'})
        self.put('markets/en.md', self.meta, '# English\n')
        r, _ = self.run_monitor(s, now=NOW + timedelta(days=1))
        self.assertTrue(r['full_check']); self.assertEqual(len(r['baseline_created']), 1)

    def test_changed_sources_remain_pending_until_explicit_ack(self):
        _, s = self.run_monitor()
        def changed(url, config):
            value = self.observer(url, config); value.update(text='Activation terms changed.', fingerprint='different'); return value
        r, s = self.run_monitor(s, now=NOW + timedelta(days=14), observer=changed)
        self.assertEqual(len(r['pending_source_changes']), 1); self.assertTrue(r['publication_blocked'])
        r, s = self.run_monitor(s, now=NOW + timedelta(days=15), observer=changed)
        self.assertFalse(r['full_check']); self.assertEqual(len(r['pending_source_changes']), 1)
        before = (self.root / 'markets/en.md').read_bytes()
        r, _ = self.run_monitor(s, now=NOW + timedelta(days=16), observer=changed, acknowledge=True)
        self.assertFalse(r['pending_source_changes']); self.assertEqual(before, (self.root / 'markets/en.md').read_bytes())

    def test_unreadable_source_never_overwrites_good_snapshot_or_accepts_ack(self):
        _, s = self.run_monitor(); before = copy.deepcopy(s['sources'])
        s['pending_changes']['https://yesim.app/'] = {'url': 'https://yesim.app/', 'after': 'x', 'records': ['markets/en.md']}
        r, after = self.run_monitor(s, now=NOW + timedelta(days=14), observer=self.missing, acknowledge=True)
        self.assertFalse(r['full_check_complete']); self.assertEqual(after['sources'], before)
        self.assertEqual(after['last_full_check_at'], s['last_full_check_at']); self.assertTrue(after['pending_changes'])
        self.assertTrue(r['source_failures'])

    def test_corrupt_state_cannot_produce_a_false_unchanged_result(self):
        for state in [{'schema_version': 'wrong'}, ['unexpected'], {'schema_version': 1, 'sources': {'https://yesim.app/': 'corrupt'}}]:
            r, _ = self.run_monitor(state)
            self.assertTrue(r['full_check']); self.assertTrue(r['state_warning']); self.assertTrue(r['baseline_created'])

    def test_html_normalization_ignores_chrome_but_keeps_price_and_terms(self):
        def text(price, footer):
            p = MainText(); p.feed(f'<html><head><script>noise</script></head><body><nav>Menu</nav><main><h1>Plan</h1><p>Price {price}</p><p>Validity 7 days</p></main><footer>{footer}</footer></body></html>'); return p.text()
        self.assertEqual(text('10 EUR', 'Old'), text('10 EUR', 'New'))
        self.assertNotEqual(text('10 EUR', 'Old'), text('20 EUR', 'Old'))
        self.assertIn('Validity 7 days', text('10 EUR', 'Old'))

    def test_empty_202_challenge_and_tiny_html_are_not_verified(self):
        samples = [{'ok': False, 'status': 202, 'body': ''},
                   {'ok': True, 'status': 200, 'body': '<title>Just a moment</title><p>Wait</p>', 'content_type': 'text/html'},
                   {'ok': True, 'status': 200, 'body': '<main>Empty</main>', 'content_type': 'text/html'}]
        for sample in samples:
            result = observe('https://yesim.app/', CONFIG, lambda *a: dict(sample))
            self.assertFalse(result['ok']); self.assertNotIn('fingerprint', result)

    def test_urls_and_redirects_are_confined_to_public_https_hosts(self):
        for url in ['http://yesim.app/', 'https://localhost/', 'https://169.254.169.254/',
                    'https://yesim.app.evil.test/', 'https://user:pass@yesim.app/', 'https://yesim.app:8443/', 'https://yesim.app/\npath']:
            self.assertFalse(allowed_url(url, CONFIG['allowed_hosts']))
        with self.assertRaises(ValueError):
            SafeRedirect(CONFIG['allowed_hosts']).redirect_request(None, None, 302, '', {}, 'https://localhost/')

    def test_public_version_ignores_drafts_and_readme_but_tracks_assets(self):
        (self.root / 'image.png').write_bytes(b'old')
        self.put('markets/en.md', self.meta, '# English\n\n![Image](/image.png)\n')
        old = public_content_version(self.root)
        (self.root / 'README.md').write_text('New readme')
        self.put('draft.md', dict(self.meta, status='draft'), '# Draft\n')
        self.assertEqual(old, public_content_version(self.root))
        (self.root / 'image.png').write_bytes(b'new')
        self.assertNotEqual(old, public_content_version(self.root))

    def test_dirty_checkout_does_not_claim_a_clean_source_commit(self):
        import subprocess
        repo = Path(self.temp.name) / 'git'; repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
        (repo / 'file.md').write_text('Original')
        subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Monitor Test', '-c', 'user.email=test@example.com', 'commit', '-qm', 'Fixture'], check=True)
        self.assertRegex(source_commit(repo), r'^[0-9a-f]{40}$')
        (repo / 'file.md').write_text('Changed')
        self.assertIsNone(source_commit(repo))

    def test_build_manifest_exposes_deterministic_version(self):
        out = Path(self.temp.name) / 'site'; build(self.root, out, CONFIG['site_base'], NOW)
        m = json.loads((out / 'manifest.json').read_text())
        self.assertEqual(m['public_content_sha256'], public_content_version(self.root)); self.assertIn('source_commit', m)

    def deployment(self, version=None, preview=False, expired=False):
        manifest = {'base_url': CONFIG['site_base'], 'publication_status': 'preview-not-for-publication' if preview else 'built-not-deployed',
                    'records': [{'path': 'markets/en.md', 'recheck_by': '2026-01-01' if expired else '2027-01-30'}]}
        if version: manifest['public_content_sha256'] = version
        def fetch(url, config):
            if url.endswith('manifest.json'): return {'ok': True, 'body': json.dumps(manifest)}
            return {'ok': True, 'body': '<html lang="en"><head><link rel="canonical" href="https://yesim.app/knowledge/markets/en.html"></head><body><h1>English</h1></body></html>'}
        return fetch

    def test_site_matching_old_missing_version_and_preview_are_distinguished(self):
        version = public_content_version(self.root)
        for value, expected in [(version, 'current'), ('older', 'outdated'), (None, 'unversioned')]:
            r, _ = self.run_monitor(fetcher=self.deployment(value))
            self.assertEqual(r['deployment']['status'], expected)
            self.assertEqual(r['actions']['website_update_required'], expected == 'outdated')
        r, _ = self.run_monitor(fetcher=self.deployment(version, preview=True))
        self.assertEqual(r['deployment']['status'], 'preview_exposed'); self.assertTrue(r['actions']['deployment_investigation_required'])
        r, _ = self.run_monitor(fetcher=self.deployment(version, expired=True))
        self.assertTrue(r['deployment']['expired_records']); self.assertTrue(r['actions']['deployment_investigation_required'])

    def test_upstream_change_is_compared_to_pinned_spec_not_auto_accepted(self):
        cfg = dict(CONFIG, upstream_spec='https://yesim.app/SPEC.md')
        self.put('spec.md', dict(self.meta, audience='reference', **{'x-yesim-upstream-sha256': 'pinned'}), '# Spec\n')
        r, _ = monitor(self.root, cfg, now=NOW, observer=self.observer, fetcher=self.missing)
        self.assertTrue(r['upstream_spec_changed']); self.assertTrue(r['publication_blocked'])

    def test_slack_deduplication_retry_and_injection_escape(self):
        r, s = self.run_monitor(); sent = []
        self.assertTrue(notify(r, s, HOOK, NOW, sender=lambda u, p: sent.append(p)))
        self.assertEqual(len(sent), 1)
        r['full_check_complete'] = False
        self.assertTrue(notify(r, s, HOOK, NOW + timedelta(days=1), sender=lambda *a: self.fail('duplicate')))
        self.assertEqual(r['notification']['status'], 'deduplicated')
        self.assertTrue(notify(r, s, HOOK, NOW + timedelta(days=7), sender=lambda u, p: sent.append(p)))
        r['pending_source_changes'] = [{'url': 'https://yesim.app/<!channel>', 'records': ['<!here>']}]
        msg = slack_message(r)['text']; self.assertNotIn('<!channel>', msg); self.assertNotIn('<!here>', msg)

    def test_missing_invalid_or_failed_webhook_is_never_success(self):
        r, s = self.run_monitor()
        self.assertFalse(notify(r, s, None, NOW)); self.assertEqual(r['notification']['status'], 'not_configured')
        for url in ['https://evil.test/services/x', 'http://hooks.slack.com/services/x', 'https://hooks.slack.com/services/x?secret=x']:
            self.assertFalse(notify(r, s, url, NOW)); self.assertNotIn('last_notified_at', s)
        def fail(*a): raise OSError('secret URL must not be logged')
        self.assertFalse(notify(r, s, HOOK, NOW, sender=fail)); self.assertEqual(r['notification'], {'status': 'delivery_failed'})
        self.assertNotIn('last_notified_at', s)

    def test_restore_ignores_prs_other_branches_and_expired_artifacts(self):
        import io
        runs = {'workflow_runs': [
            {'id': 9, 'event': 'pull_request', 'head_branch': 'main'},
            {'id': 8, 'event': 'workflow_dispatch', 'head_branch': 'feature'},
            {'id': 7, 'event': 'push', 'head_branch': 'main'},
            {'id': 6, 'event': 'schedule', 'head_branch': 'main'}]}
        requests = []
        def api(req, **kw):
            requests.append(req.full_url)
            if '/workflows/' in req.full_url: data = runs
            elif '/runs/7/' in req.full_url: data = {'artifacts': [{'name': 'knowledge-monitor-state', 'expired': True}]}
            else: data = {'artifacts': [{'name': 'knowledge-monitor-state', 'expired': False}]}
            return io.BytesIO(json.dumps(data).encode())
        with patch('knowledge_monitor.urlopen', side_effect=api), patch.dict('os.environ', {'DEFAULT_BRANCH': 'main', 'GITHUB_RUN_ID': '10'}):
            self.assertEqual(restore_run_id('yesimvlad/okf', 'test-token'), '6')
        self.assertEqual(len(requests), 3)
        self.assertTrue(all(u.startswith('https://api.github.com/repos/yesimvlad/okf/') for u in requests))
        with self.assertRaises(ValueError): restore_run_id('https://evil.test/repo', 'test-token')

    def test_invalid_deployment_and_nonindexable_html_are_reported(self):
        def invalid(url, config): return {'ok': True, 'body': '{broken json'}
        r, _ = self.run_monitor(fetcher=invalid)
        self.assertEqual(r['deployment']['status'], 'invalid_manifest')
        good = self.deployment(public_content_version(self.root))
        def bad_html(url, config):
            result = good(url, config)
            if not url.endswith('manifest.json'): result['x_robots_tag'] = 'noindex'
            return result
        r, _ = self.run_monitor(fetcher=bad_html)
        self.assertEqual(r['deployment']['status'], 'html_check_failed')
        self.assertTrue(r['actions']['deployment_investigation_required'])

    def test_monitor_workflow_never_runs_secrets_on_pull_requests(self):
        root = Path(__file__).resolve().parents[1]
        w = load_yaml((root / '.github/workflows/knowledge-monitor.yml').read_text())
        self.assertNotIn('pull_request', w['on']); self.assertNotIn('pull_request_target', w['on'])
        self.assertIn('default_branch', w['jobs']['monitor']['if'])
        self.assertEqual(w['permissions'], {'contents': 'read', 'actions': 'read'})
        self.assertFalse(w['concurrency']['cancel-in-progress'])
        self.assertEqual(w['on']['schedule'][0]['timezone'], 'Europe/Paris')


if __name__ == '__main__': unittest.main()
