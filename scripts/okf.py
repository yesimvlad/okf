"""OKF 0.3 consumer primitives. Publication policy is separate from conformance."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import os
import re
from urllib.parse import unquote, urlsplit

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.constructor import DuplicateKeyError

RESERVED = {'index.md', 'log.md'}
# Local build/cache directories are outside this repository's authored bundle scope.
BUILD_DIRS = {'dist', '__pycache__'}
ACTOR = re.compile(r'(?:[A-Za-z][A-Za-z0-9+.-]*:.+|[^/\s]+/[^\s]+)\Z')
RFC3339 = re.compile(r'\A(\d{4}-\d{2}-\d{2})(?:[Tt](\d{2}:\d{2}:)([0-5]\d|60)(\.\d+)?([Zz]|[+-]\d{2}:\d{2}))?\Z')


def load_yaml(text):
    parser = YAML(typ='safe', pure=True)
    parser.version = (1, 2)
    parser.allow_duplicate_keys = False
    try:
        return parser.load(text)
    except DuplicateKeyError as exc:
        raise ValueError(f'duplicate YAML key: {exc.problem}') from exc
    except YAMLError as exc:
        raise ValueError(f'invalid YAML 1.2: {exc}') from exc


def split_document(text):
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip('\r\n') != '---':
        return None, text
    end = next((i for i in range(1, len(lines)) if lines[i].rstrip('\r\n') == '---'), None)
    if end is None:
        raise ValueError('unterminated frontmatter')
    meta = load_yaml(''.join(lines[1:end]))
    if not isinstance(meta, dict):
        raise ValueError('frontmatter must be a YAML mapping')
    return meta, ''.join(lines[end + 1:])


def timestamp(value):
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError('timestamp requires an explicit UTC offset')
        return value.astimezone(timezone.utc)
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time(), timezone.utc)
    if not isinstance(value, str):
        raise ValueError('expected RFC 3339 date or date-time')
    match = RFC3339.fullmatch(value)
    if not match:
        raise ValueError('expected RFC 3339 date or date-time with explicit UTC offset')
    if match[2] is None:
        return datetime.combine(date.fromisoformat(value), datetime.min.time(), timezone.utc)
    sec = match[3]
    normalized = match[1] + 'T' + match[2] + ('59' if sec == '60' else sec) + (match[4] or '') + match[5].upper()
    result = datetime.fromisoformat(normalized.replace('Z', '+00:00')).astimezone(timezone.utc)
    return result + timedelta(seconds=1) if sec == '60' else result


def instant_key(value):
    """Keep sub-microsecond ordering when comparing verification and generation."""
    dt = timestamp(value)
    if isinstance(value, str):
        match = RFC3339.fullmatch(value)
        fraction = Decimal(match[4] or '0')
    else:
        fraction = Decimal(dt.microsecond) / Decimal(1000000)
    leap_order=-1 if isinstance(value,str) and RFC3339.fullmatch(value)[3]=='60' else 0
    return dt.replace(microsecond=0), leap_order, fraction


def items(value):
    if value is None or value == '' or value == []:
        return []
    return value if isinstance(value, list) else [value]


def current_verifications(meta):
    generated = meta.get('generated')
    try:
        changed = instant_key(generated['at']) if generated else None
    except (ValueError, KeyError, TypeError):
        return []  # Unknown generation time must never promote an older human check.
    result = []
    for event in items(meta.get('verified')):
        if not isinstance(event, dict) or not isinstance(event.get('by'), str) or not ACTOR.fullmatch(event['by']):
            continue
        try:
            if changed is None or instant_key(event.get('at')) >= changed:
                result.append(event)
        except (ValueError, TypeError):
            continue
    return result


def trust_tier(meta):
    events = current_verifications(meta)
    if not events:
        return 'unverified'
    return 'human-reviewed' if any(e['by'].startswith('human:') for e in events) else 'machine-confirmed'


def freshness(meta, now):
    value = meta.get('stale_after')
    if value is None or value == '' or value == []:
        return 'unknown'
    try:
        return 'stale' if instant_key(now) >= instant_key(value) else 'fresh'
    except (ValueError, TypeError):
        return 'malformed'


def markdown_files(root):
    root = Path(root).resolve()
    found = []
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d not in BUILD_DIRS and not (Path(directory) / d).is_symlink())
        for name in sorted(names):
            p = Path(directory) / name
            if name.startswith('.') or not name.endswith('.md'):
                continue
            if not p.resolve().is_relative_to(root):
                continue
            found.append(p)
    return sorted(found)


def link_target(root, source, value):
    """Resolve file-relative or bundle-relative URI references; never read outside root."""
    if not isinstance(value, str):
        raise ValueError('link target must be a string')
    parsed = urlsplit(value.strip().strip('<>'))
    if parsed.scheme or parsed.netloc or not parsed.path:
        return None
    decoded = unquote(parsed.path)
    if '\\' in decoded or '\x00' in decoded:
        raise ValueError('invalid path separator or NUL')
    path = (Path(root) / decoded.lstrip('/') if decoded.startswith('/') else Path(source).parent / decoded).resolve()
    if not path.is_relative_to(Path(root).resolve()):
        raise ValueError('link escapes bundle root')
    # Dot-paths are not part of an OKF bundle, even if a public concept points to them.
    if any(part.startswith('.') for part in path.relative_to(Path(root).resolve()).parts):
        raise ValueError('link points into excluded dot-path')
    return path


def path_fields(meta):
    for key in ('resource', 'computation', 'superseded_by'):
        if isinstance(meta.get(key), str):
            yield key, meta[key]
    for key in ('executor', 'attester'):
        if isinstance(meta.get(key), dict) and isinstance(meta[key].get('resource'), str):
            yield key + '.resource', meta[key]['resource']
    for i, source in enumerate(items(meta.get('sources'))):
        if isinstance(source, dict) and isinstance(source.get('resource'), str):
            yield f'sources[{i}].resource', source['resource']


def inspect_core(root):
    """Structural conformance errors, advisory warnings, and discovered concepts."""
    root = Path(root).resolve()
    errors, warnings, records = [], [], {}
    for p in markdown_files(root):
        rel = p.relative_to(root).as_posix()
        try:
            meta, body = split_document(p.read_text(encoding='utf-8'))
        except (ValueError, UnicodeError) as exc:
            errors.append(f'{rel}: {exc}')
            continue
        if p.name in RESERVED:
            if meta is not None and (p.name == 'log.md' or p.parent != root):
                errors.append(f'{rel}: reserved file must have no frontmatter')
            if p.name == 'log.md':
                for heading in re.findall(r'^## (.+)$', body, re.M):
                    try:
                        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', heading):
                            raise ValueError()
                        date.fromisoformat(heading)
                    except ValueError:
                        errors.append(f'{rel}: log date heading must be YYYY-MM-DD')
            continue
        if not meta or not isinstance(meta.get('type'), str) or not meta['type'].strip():
            warnings.append(f'{rel}: non-concept Markdown; skipped')
            continue
        records[rel] = (meta, body)
        if meta.get('status') not in (None, '', [], 'stable', 'draft', 'deprecated'):
            warnings.append(f'{rel}: unknown status; not current knowledge')
        if freshness(meta, datetime.now(timezone.utc)) == 'malformed':
            warnings.append(f'{rel}: malformed stale_after; never fresh')
        if meta.get('verified') and not current_verifications(meta):
            warnings.append(f'{rel}: no current verification of this content')
        if meta.get('type') == 'Attested Computation':
            if not meta.get('runtime') or not isinstance(meta.get('attester'), dict) or not meta['attester'].get('resource'):
                warnings.append(f'{rel}: not attestable; runtime and attester are required for an attestation claim')
            for parameter in items(meta.get('parameters')):
                if not isinstance(parameter, dict) or not parameter.get('name') or not parameter.get('type'):
                    warnings.append(f'{rel}: incomplete computation parameter')
        for field, value in path_fields(meta):
            # Population descriptions are valid sources, not fabricated local paths.
            if field.startswith('sources[') and ' ' in value and not urlsplit(value).scheme:
                continue
            try:
                target = link_target(root, p, value)
                if target is not None and not target.exists():
                    warnings.append(f'{rel}: unresolved {field}: {value}')
            except ValueError:
                warnings.append(f'{rel}: external/excluded {field}; not read locally')
    return errors, warnings, records
