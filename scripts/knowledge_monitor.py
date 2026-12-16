#!/usr/bin/env python3
"""Observe public sources and deployment; never rewrite or re-verify product facts."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timedelta, timezone
import difflib
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from zoneinfo import ZoneInfo

from okf import current_verifications, freshness, items, timestamp
from public_version import public_content_version, source_commit
from validate import inspect

SCHEMA = 1
USER_AGENT = 'Mozilla/5.0 (compatible; YesimKnowledgeMonitor/1.0; public source review)'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     default=str, separators=(',', ':')).encode()).hexdigest()


def allowed_url(url, hosts):
    try:
        u = urlsplit(url)
        return not any(c.isspace() for c in url) and u.scheme == 'https' and u.hostname in hosts and u.port in (None, 443) and not u.username and not u.password
    except (ValueError, TypeError):
        return False


class SafeRedirect(HTTPRedirectHandler):
    def __init__(self, hosts):
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_url(newurl, self.hosts):
            raise ValueError('redirect outside monitored public hosts')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_url(url, config):
    """No credentials; redirects must remain within the explicit public host allowlist."""
    if not allowed_url(url, config['allowed_hosts']):
        return {'ok': False, 'error': 'URL outside allowed HTTPS hosts', 'status': None}
    try:
        opener = build_opener(SafeRedirect(config['allowed_hosts']))
        with opener.open(Request(url, headers={'User-Agent': USER_AGENT}),
                         timeout=config.get('timeout_seconds', 20)) as r:
            data = r.read(config.get('max_response_bytes', 4000000) + 1)
            if len(data) > config.get('max_response_bytes', 4000000):
                raise ValueError('response exceeds size limit')
            result = {'status': r.status, 'final_url': r.url,
                      'content_type': r.headers.get('Content-Type', ''),
                      'x_robots_tag': r.headers.get('X-Robots-Tag', ''),
                      'body': data.decode(r.headers.get_content_charset() or 'utf-8'),
                      'raw_sha256': hashlib.sha256(data).hexdigest()}
        result['ok'] = result['status'] == 200 and bool(result['body'].strip())
        if not result['ok']:
            result['error'] = 'non-200 or empty response; comparison is incomplete'
        return result
    except (HTTPError, URLError, TimeoutError, ValueError, UnicodeError, LookupError) as exc:
        return {'ok': False, 'status': getattr(exc, 'code', None), 'error': type(exc).__name__}


class MainText(HTMLParser):
    """Conservative main/article text extraction; no execution of remote content."""
    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}
    IGNORE = {'script', 'style', 'noscript', 'svg', 'iframe', 'nav', 'header', 'footer', 'head'}
    BLOCK = {'p', 'div', 'section', 'article', 'main', 'li', 'tr', 'td', 'th', 'h1', 'h2', 'h3', 'h4', 'br'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.buffers = {'main': [], 'article': [], 'body': []}
        self.seen = set()
        self.canonical = []
        self.lang = None

    def add(self, text):
        if any(ignored for _, ignored in self.stack):
            return
        self.buffers['body'].append(text)
        for kind in ('main', 'article'):
            if any(tag == kind for tag, _ in self.stack):
                self.buffers[kind].append(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'html':
            self.lang = a.get('lang')
        if tag == 'link' and 'canonical' in a.get('rel', '').split():
            self.canonical.append(a.get('href'))
        ignored = tag in self.IGNORE or bool(re.search(r'cookie|consent-banner', a.get('id', '') + ' ' + a.get('class', ''), re.I))
        if tag not in self.VOID:
            self.stack.append((tag, ignored))
        if tag in ('main', 'article'):
            self.seen.add(tag)
        if tag in self.BLOCK:
            self.add('\n')

    def handle_endtag(self, tag):
        if tag in self.BLOCK:
            self.add('\n')
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                self.stack = self.stack[:i]
                break

    def handle_data(self, data):
        self.add(data)

    def text(self):
        kind = 'main' if 'main' in self.seen else 'article' if 'article' in self.seen else 'body'
        return '\n'.join(line for line in (re.sub(r'\s+', ' ', x).strip()
                                          for x in ''.join(self.buffers[kind]).splitlines()) if line)


def observe(url, config, fetcher=fetch_url):
    result = fetcher(url, config)
    if not result.get('ok'):
        return result
    body = result.pop('body')
    if 'html' in result.get('content_type', '').lower():
        title = re.search(r'<title[^>]*>(.*?)</title>', body, re.I | re.S)
        if title and re.search(r'just a moment|access denied|attention required|captcha', title[1], re.I):
            return {'ok': False, 'status': result.get('status'), 'error': 'challenge page; content not verified'}
        parser = MainText()
        parser.feed(body)
        text = parser.text()
        result.update(canonical=parser.canonical, language=parser.lang)
        if len(text) < 120:
            return {'ok': False, 'status': result.get('status'), 'error': 'insufficient extracted text'}
    else:
        text = '\n'.join(line.rstrip() for line in body.strip().splitlines())
        result.update(canonical=[], language=None)
    result['text'] = text
    result['fingerprint'] = digest({k: result.get(k) for k in ('text', 'canonical', 'language', 'final_url')})
    return result


def collect_sources(records, config):
    sources, excluded = {}, set()
    public = {p: m for p, (m, _) in records.items()
              if m.get('audience') == 'public' and m.get('status') == 'stable'}
    for path, meta in public.items():
        values = [meta.get('resource')] + [s.get('resource') for s in items(meta.get('sources')) if isinstance(s, dict)]
        for value in values:
            if not isinstance(value, str) or not value.startswith(('http:', 'https:')):
                continue
            if allowed_url(value, config['allowed_hosts']):
                sources.setdefault(value, set()).add(path)
            else:
                excluded.add(value)
    if config.get('upstream_spec'):
        if not allowed_url(config['upstream_spec'], config['allowed_hosts']):
            raise ValueError('upstream_spec is outside configured public hosts')
        sources.setdefault(config['upstream_spec'], set()).add('spec.md')
    return public, {u: sorted(paths) for u, paths in sorted(sources.items())}, sorted(excluded)


def deployment_status(root, config, expected, now, fetcher=fetch_url):
    base = config['site_base']
    raw = fetcher(base + 'manifest.json', config)
    if not raw.get('ok'):
        return {'status': 'not_deployed' if raw.get('status') == 404 else 'unavailable',
                'http_status': raw.get('status'), 'url': base + 'manifest.json'}
    try:
        manifest = json.loads(raw['body'])
        if not isinstance(manifest, dict) or manifest.get('base_url') != base or not isinstance(manifest.get('records'), list):
            raise ValueError('unexpected manifest shape or base URL')
        if manifest.get('publication_status') == 'preview-not-for-publication':
            return {'status': 'preview_exposed', 'url': base}
        expired = []
        for record in manifest['records']:
            if not isinstance(record, dict):
                raise ValueError('malformed manifest record')
            try:
                if timestamp(record.get('recheck_by')) <= now:
                    expired.append(record.get('path'))
            except (ValueError, TypeError):
                expired.append(record.get('path'))
        version = manifest.get('public_content_sha256')
        status = 'unversioned' if not version else 'current' if version == expected else 'outdated'
        page = fetcher(base + 'markets/en.html', config)
        from check_site import Page
        if page.get('ok'):
            parsed = Page(); parsed.feed(page['body'])
            if parsed.canonical != [base + 'markets/en.html'] or parsed.h1 != 1 or parsed.lang != 'en' or parsed.noindex or 'noindex' in page.get('x_robots_tag', '').lower():
                status = 'html_check_failed'
        else:
            status = 'html_check_failed'
        return {'status': status, 'source_commit': manifest.get('source_commit'),
                'public_content_sha256': version, 'expired_records': expired, 'url': base}
    except (ValueError, TypeError, KeyError):
        return {'status': 'invalid_manifest', 'url': base + 'manifest.json'}


def due_for_full(state, config, now):
    if not state.get('last_full_check_at'):
        return True
    try:
        previous = timestamp(state['last_full_check_at'])
        if previous > now:
            return True
        zone = ZoneInfo(config.get('timezone', 'Europe/Paris'))
        return (now.astimezone(zone).date() - previous.astimezone(zone).date()).days >= config.get('interval_days', 14)
    except (ValueError, TypeError, KeyError):
        return True


def monitor(root, config, previous=None, now=None, force_full=False, acknowledge=False,
            observer=observe, fetcher=fetch_url):
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    state = copy.deepcopy(previous or {})
    state_warning = None
    if state and (not isinstance(state, dict) or state.get('schema_version') != SCHEMA or not isinstance(state.get('sources'), dict)
                  or not isinstance(state.get('pending_changes', {}), dict)
                  or any(not isinstance(v, dict) for v in state.get('sources', {}).values())
                  or any(not isinstance(v, dict) for v in state.get('pending_changes', {}).values())):
        state = {}; state_warning = 'State unavailable or incompatible; historical comparison is incomplete.'
    state.setdefault('sources', {}); state.setdefault('pending_changes', {})
    errors, warnings, records = inspect(root, now)
    public, sources, excluded = collect_sources(records, config)
    source_set = digest(sources)
    full = force_full or acknowledge or due_for_full(state, config, now) or state.get('source_set') != source_set
    failures, baselines, changes = [], [], []
    if full:
        with ThreadPoolExecutor(max_workers=config.get('workers', 6)) as pool:
            observations = []
            for i, observation in enumerate(pool.map(lambda url: observer(url, config), sources), 1):
                observations.append(observation)
                if i % 50 == 0:
                    print(f'Observed {i}/{len(sources)} public source responses', flush=True)
        for url, result in zip(sources, observations):
            if not result.get('ok'):
                failures.append({'url': url, 'records': sources[url], 'status': result.get('status'), 'error': result.get('error', 'observation failed')})
                continue  # Failed/empty/challenge responses never replace a good snapshot.
            old = state['sources'].get(url)
            if not old:
                baselines.append(url)
            elif old.get('fingerprint') != result['fingerprint']:
                diff = '\n'.join(difflib.unified_diff(old.get('text', '').splitlines(), result['text'].splitlines(),
                                                       fromfile='previous observation', tofile='current observation', n=2))[:3500]
                change = {'url': url, 'first_seen': now.isoformat(), 'before': old.get('fingerprint'),
                          'after': result['fingerprint'], 'records': sources[url], 'diff': diff,
                          'metadata_changed': any(old.get(k) != result.get(k) for k in ('canonical', 'language', 'final_url'))}
                pending = state['pending_changes'].get(url, change)
                pending.update(after=result['fingerprint'], records=sources[url], latest_diff=diff)
                state['pending_changes'][url] = pending
                changes.append(url)
            state['sources'][url] = {**result, 'observed_at': now.isoformat()}
        state['last_full_attempt_at'] = now.isoformat()
        state['source_failures'] = failures
        if not failures:
            state['last_full_check_at'] = now.isoformat()
            state['source_set'] = source_set
        if acknowledge and not failures:
            state['pending_changes'] = {}
            state['last_acknowledged_at'] = now.isoformat()
    else:
        failures = state.get('source_failures', [])
    version = public_content_version(root, records)
    stale = sorted(p for p, m in public.items() if freshness(m, now) != 'fresh')
    unverified = sorted(p for p, m in public.items() if not current_verifications(m) or m.get('review_required'))
    soon = []
    for path, meta in public.items():
        try:
            if now < timestamp(meta.get('stale_after')) <= now + timedelta(days=1): soon.append(path)
        except (ValueError, TypeError): pass
    deployed = deployment_status(root, config, version, now, fetcher)
    spec_meta = records.get('spec.md', ({}, ''))[0]
    upstream = state['sources'].get(config.get('upstream_spec'), {})
    upstream_changed = bool(upstream and upstream.get('raw_sha256') != spec_meta.get('x-yesim-upstream-sha256'))
    pending = [{k: v for k, v in change.items() if k != 'text'}
               for url, change in state['pending_changes'].items() if url in sources]
    blocked = bool(errors or stale or unverified or pending or failures or upstream_changed or not public or 'markets/en.md' not in public)
    review = bool(errors or stale or unverified or pending or upstream_changed)
    report = {'schema_version': SCHEMA, 'checked_at': now.isoformat(), 'source_commit': source_commit(root),
              'scope': 'Automated observation, not factual verification, native review or attestation. First snapshots are observations, not approved facts.',
              'full_check': full, 'full_check_complete': full and not failures,
              'last_full_check_at': state.get('last_full_check_at'), 'state_warning': state_warning,
              'public_records': len(public), 'monitored_sources': len(sources), 'excluded_external_sources': excluded,
              'baseline_created': baselines, 'changed_this_run': changes, 'pending_source_changes': pending,
              'source_failures': failures, 'validation_errors': errors, 'stale_records': stale,
              'unverified_records': unverified, 'due_within_24h': sorted(soon),
              'upstream_spec_changed': upstream_changed, 'deployment': deployed,
              'public_content_sha256': version, 'publication_blocked': blocked,
              'actions': {'github_review_required': review,
                          'website_update_required': not blocked and deployed['status'] in ('not_deployed', 'outdated'),
                          'deployment_investigation_required': deployed['status'] not in ('current', 'not_deployed', 'outdated') or bool(deployed.get('expired_records'))},
              'acknowledgement': 'observed changes acknowledged; no fact dates changed' if acknowledge and not failures else None}
    alert = {k: report[k] for k in ('validation_errors', 'stale_records', 'unverified_records', 'due_within_24h',
                                   'upstream_spec_changed', 'publication_blocked', 'actions')}
    alert['pending'] = [(p['url'], p['after']) for p in pending]
    alert['failures'] = [(p['url'], p.get('status'), p.get('error')) for p in failures]
    alert['deployment'] = {k: deployed.get(k) for k in ('status', 'public_content_sha256', 'expired_records')}
    report['alert_fingerprint'] = digest(alert)
    state.update(schema_version=SCHEMA, last_check_at=now.isoformat())
    return report, state


def slack_message(report, run_url=''):
    def safe(value):
        return str(value).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    a = report['actions']
    status = 'требуется проверка' if report['publication_blocked'] or a['deployment_investigation_required'] or a['website_update_required'] else 'проверка завершена'
    lines = [f'*Yesim Knowledge: {status}*',
             f"Источники: {report['monitored_sources']}; ожидают ревью: {len(report['pending_source_changes'])}; недоступны: {len(report['source_failures'])}.",
             f"Срок проверки истёк/не задан: {len(report['stale_records'])}; истекает за сутки: {len(report['due_within_24h'])}.",
             f"GitHub: {'нужно проверить/обновить знания' if a['github_review_required'] else 'обновление фактов не выявлено этой проверкой'}.",
             f"Сайт: {safe(report['deployment']['status'])}; обновление: {'требуется' if a['website_update_required'] else 'сначала проверка фактов' if report['publication_blocked'] else 'не требуется по версии'}."]
    if report['baseline_created']: lines.append('Сняты первые наблюдения; это не подтверждает совпадение с прежними проверенными фактами.')
    if report['source_failures']: lines.append('Есть недоступные источники — сравнение неполное.')
    if report['upstream_spec_changed']: lines.append('Изменился upstream SPEC OKF — требуется техническое ревью.')
    for change in report['pending_source_changes'][:4]:
        lines.append('Изменён источник: ' + safe(change['url']) + '; файлы: ' + safe(', '.join(change['records'][:3])))
    if run_url: lines.append('Отчёт и артефакты: ' + safe(run_url))
    return {'text': '\n'.join(lines), 'unfurl_links': False, 'unfurl_media': False}


def notify(report, state, webhook, now=None, run_url='', sender=None, reminder_days=7):
    now = now or datetime.now(timezone.utc)
    if not webhook:
        report['notification'] = {'status': 'not_configured', 'required_secret': 'SLACK_WEBHOOK_URL'}
        return False
    try:
        u = urlsplit(webhook)
        valid = u.scheme == 'https' and u.hostname in ('hooks.slack.com', 'hooks.slack-gov.com') and not u.username and not u.password and u.port in (None, 443) and u.path.startswith('/services/') and not u.query and not u.fragment
        if not valid: raise ValueError('invalid webhook')
    except ValueError:
        report['notification'] = {'status': 'invalid_configuration'}; return False
    changed = report['alert_fingerprint'] != state.get('last_notified_fingerprint')
    try: reminder = now - timestamp(state['last_notified_at']) >= timedelta(days=reminder_days)
    except (KeyError, ValueError, TypeError): reminder = True
    if not (changed or reminder or report['full_check_complete']):
        report['notification'] = {'status': 'deduplicated'}; return True
    payload = slack_message(report, run_url)
    try:
        if sender:
            sender(webhook, payload)
        else:
            # Never follow redirects with the credential-bearing webhook path.
            class NoRedirect(HTTPRedirectHandler):
                def redirect_request(self, *args, **kwargs): return None
            with build_opener(NoRedirect()).open(Request(webhook, data=json.dumps(payload).encode(),
                                                          headers={'Content-Type': 'application/json'}, method='POST'), timeout=20) as r:
                if r.status != 200 or r.read(100).strip() != b'ok': raise ValueError('Slack rejected notification')
    except (OSError, ValueError):
        report['notification'] = {'status': 'delivery_failed'}; return False
    state.update(last_notified_fingerprint=report['alert_fingerprint'], last_notified_at=now.isoformat())
    report['notification'] = {'status': 'sent'}
    return True


def restore_run_id(repository, token):
    """Find state only from this workflow on the trusted default branch, never from PRs."""
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        raise ValueError('invalid repository')
    def get(path):
        req = Request('https://api.github.com/repos/' + repository + path,
                      headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json'})
        with urlopen(req, timeout=20) as r: return json.load(r)
    branch = os.environ.get('DEFAULT_BRANCH', 'main')
    from urllib.parse import quote
    runs = get('/actions/workflows/knowledge-monitor.yml/runs?status=completed&branch=' + quote(branch, safe='') + '&per_page=30')
    for run in runs.get('workflow_runs', []):
        if str(run['id']) == os.environ.get('GITHUB_RUN_ID') or run.get('head_branch') != branch or run.get('event') not in ('schedule', 'workflow_dispatch', 'push'):
            continue
        artifacts = get('/actions/runs/' + str(run['id']) + '/artifacts?name=knowledge-monitor-state')
        if any(a.get('name') == 'knowledge-monitor-state' and not a.get('expired') for a in artifacts.get('artifacts', [])):
            return str(run['id'])
    return ''


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument('--config', type=Path)
    p.add_argument('--state', type=Path)
    p.add_argument('--out', type=Path, default=Path('dist/monitor'))
    p.add_argument('--force-full', action='store_true')
    p.add_argument('--acknowledge-changes', action='store_true')
    p.add_argument('--notify', action='store_true')
    p.add_argument('--restore-run-id', action='store_true')
    args = p.parse_args()
    if args.restore_run_id:
        try: run_id = restore_run_id(os.environ['GITHUB_REPOSITORY'], os.environ['GH_TOKEN'])
        except (OSError, ValueError, KeyError):
            run_id = ''; print('::warning::Monitor state could not be restored; next scan will establish observations.')
        with open(os.environ['GITHUB_OUTPUT'], 'a') as f: f.write('run_id=' + run_id + '\n')
        return 0
    config = json.loads((args.config or args.root / 'monitoring/config.json').read_text())
    if args.notify:
        report = json.loads((args.out / 'report.json').read_text())
        state = json.loads((args.out / 'state.json').read_text())
        run_url = 'https://github.com/' + os.environ.get('GITHUB_REPOSITORY', 'yesimvlad/okf') + '/actions/runs/' + os.environ.get('GITHUB_RUN_ID', '')
        ok = notify(report, state, os.environ.get('SLACK_WEBHOOK_URL'), run_url=run_url,
                    reminder_days=config.get('reminder_days', 7))
        write_json(args.out / 'report.json', report); write_json(args.out / 'state.json', state)
        print(json.dumps(report['notification']))
        return 0 if ok else 1
    previous = None
    if args.state and args.state.is_file():
        try: previous = json.loads(args.state.read_text())
        except (ValueError, OSError): previous = {'schema_version': 'unreadable'}
    report, state = monitor(args.root, config, previous, force_full=args.force_full,
                            acknowledge=args.acknowledge_changes)
    write_json(args.out / 'report.json', report); write_json(args.out / 'state.json', state)
    summary = ['# Yesim Knowledge monitor', '', report['scope'], '',
               f"Full scan: {report['full_check']}; complete: {report['full_check_complete']}",
               f"Stale records: {len(report['stale_records'])}; pending source changes: {len(report['pending_source_changes'])}",
               f"Unreadable sources: {len(report['source_failures'])}; deployment: {report['deployment']['status']}",
               f"Publication blocked: {report['publication_blocked']}", '',
               'See report.json for affected paths/diffs. state.json is observation history, not approved knowledge.']
    (args.out / 'summary.md').write_text('\n'.join(summary) + '\n')
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as f: f.write('\n'.join(summary) + '\n')
    print(json.dumps({k: report[k] for k in ('public_records', 'monitored_sources', 'full_check', 'full_check_complete', 'publication_blocked', 'actions')}, ensure_ascii=False))
    return 0

if __name__ == '__main__': raise SystemExit(main())
