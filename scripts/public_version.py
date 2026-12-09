"""Deterministic public-input version, independent of build time and private drafts."""
import hashlib
import json
from pathlib import Path
import subprocess
from okf import current_verifications, inspect_core, split_document, link_target, path_fields
from markdown_links import destinations

BUILD_INPUTS = ('scripts/export_public.py', 'scripts/export_site.py', 'scripts/okf.py',
                'scripts/markdown_links.py', 'scripts/public_version.py',
                'scripts/site_labels.json', 'requirements.txt')


def public_content_version(root, records=None):
    root = Path(root).resolve()
    records = records if records is not None else inspect_core(root)[2]
    files = {path: hashlib.sha256((root / path).read_bytes()).hexdigest()
             for path, (meta, _) in records.items()
             if meta.get('audience') == 'public' and meta.get('status') == 'stable'
             and current_verifications(meta) and not meta.get('review_required')}
    # Asset changes also require a new release; private/draft dependencies do not.
    for path in list(files):
        meta, body = records[path]
        values = [value for _, value in path_fields(meta)] + [entry.target for entry in destinations(body)]
        for value in values:
            try:
                asset = link_target(root, root / path, value)
                rel = asset.relative_to(root.resolve()).as_posix() if asset is not None else ''
                if asset is not None and asset.is_file() and rel not in records and asset.name not in ('index.md', 'log.md') and rel.split('/')[0] not in {'docs', 'internal', 'competitors', 'governance', 'evaluations', 'scripts', 'tests'}:
                    files[rel] = hashlib.sha256(asset.read_bytes()).hexdigest()
            except ValueError:
                continue
    for path in BUILD_INPUTS:
        if (root / path).is_file():
            files[path] = hashlib.sha256((root / path).read_bytes()).hexdigest()
    if (root / 'index.md').is_file():
        meta, _ = split_document((root / 'index.md').read_text(encoding='utf-8'))
        files['index.md:metadata'] = hashlib.sha256(json.dumps(meta, sort_keys=True, default=str,
                                                              ensure_ascii=False).encode()).hexdigest()
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def source_commit(root):
    try:
        if subprocess.check_output(['git', '-C', str(root), 'status', '--porcelain', '--untracked-files=normal'],
                                   stderr=subprocess.DEVNULL, text=True).strip():
            return None  # A dirty worktree cannot claim that HEAD describes all build inputs.
        return subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'],
                                       stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return None
