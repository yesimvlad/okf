#!/usr/bin/env python3
"""Export policy-filtered OKF 0.3; preview is explicitly not publishable."""
import argparse
from datetime import datetime, timezone
import json
import posixpath
from pathlib import Path, PurePosixPath
import shutil
import sys
import tempfile
from urllib.parse import quote, urlsplit

import yaml
from markdown_links import destinations, rewrite
from okf import current_verifications, freshness, items, path_fields, trust_tier
from validate import inspect, link_target, split_document, timestamp


def exclusion_reasons(meta, now, preview=False):
    reasons = []
    if meta.get('audience') != 'public': reasons.append('audience')
    if meta.get('status') != 'stable': reasons.append('status')
    if not current_verifications(meta): reasons.append('no-current-verification')
    if meta.get('review_required'): reasons.append('review-required')
    state = freshness(meta, now)
    if state != 'fresh' and not (preview and state == 'stale'): reasons.append(state)
    return reasons


def eligible(meta, now, preview=False):
    return not exclusion_reasons(meta, now, preview)


def relative_target(source_rel, target_rel, fragment='', query=''):
    value = quote(posixpath.relpath(target_rel, PurePosixPath(source_rel).parent.as_posix()), safe='/')
    if query: value += '?' + query
    if fragment: value += '#' + fragment
    return value


def export(root, out, now=None, preview=False):
    root, out = root.resolve(), out.resolve()
    now = now or datetime.now(timezone.utc)
    errors, _, records = inspect(root, now)
    if errors: raise ValueError('source validation failed: ' + '; '.join(errors))
    if out == root or root.is_relative_to(out): raise ValueError('unsafe export destination')
    if out.is_relative_to(root) and out.relative_to(root).parts[0] != 'dist':
        raise ValueError('in-source export must be under dist/')
    if out.exists() and any(out.iterdir()): raise ValueError('destination must be absent or empty')
    selected = {rel: (meta, body) for rel, (meta, body) in records.items() if eligible(meta, now, preview)}
    if not selected:
        raise ValueError('no fresh verified public concepts to export; recheck sources or use --preview for non-publishable inspection')
    assets = set()
    root_meta, _ = split_document((root / 'index.md').read_text(encoding='utf-8'))
    # A relative root license is a bundle asset, not a license for upstream spec only.
    license_value = (root_meta or {}).get('license')
    if isinstance(license_value, str):
        license_path = link_target(root, root / 'index.md', license_value)
        if license_path is not None and license_path.is_file():
            assets.add(license_path.relative_to(root).as_posix())
    directories = {PurePosixPath(rel).parent.as_posix() for rel in selected}
    for directory in list(directories):
        directories.update(p.as_posix() for p in PurePosixPath(directory).parents)
    index_paths = {(PurePosixPath(d)/'index.md').as_posix() for d in directories}

    def replacement(rel):
        seen = set()
        while rel in records and rel not in seen:
            seen.add(rel)
            meta = records[rel][0]
            if meta.get('status') != 'deprecated' or not meta.get('superseded_by'): break
            target = link_target(root, root / rel, meta['superseded_by'])
            if target is None: return meta['superseded_by']
            rel = target.relative_to(root).as_posix()
            if rel in selected: return rel
        return None

    def dependency(source_rel, value, metadata=False):
        target = link_target(root, root / source_rel, value)
        if target is None: return value
        rel = target.relative_to(root).as_posix()
        parsed = urlsplit(value)
        if rel in selected:
            return relative_target(source_rel, rel, parsed.fragment, parsed.query)
        moved = replacement(rel)
        if moved:
            return moved if urlsplit(moved).scheme else relative_target(source_rel, moved, parsed.fragment, parsed.query)
        resource = records.get(rel, ({}, ''))[0].get('resource')
        if isinstance(resource, str) and urlsplit(resource).scheme in {'http', 'https'}:
            return resource
        if rel in index_paths:
            return relative_target(source_rel,rel,parsed.fragment,parsed.query)
        if target.is_file() and target.name=='index.md': return None
        if target.is_file() and rel not in records:
            # Never turn the source repository into an unfiltered website directory.
            if rel.split('/')[0] in {'docs','internal','competitors','governance','evaluations','scripts','tests'}:
                if metadata: raise ValueError(f'{source_rel}: private/non-public source dependency {value}')
                return None
            assets.add(rel)
            return relative_target(source_rel, rel, parsed.fragment, parsed.query)
        if metadata: raise ValueError(f'{source_rel}: unresolved or excluded metadata dependency {value}')
        return None

    # Assemble atomically; failed dependency validation leaves no partial output.
    with tempfile.TemporaryDirectory() as temp:
        stage = Path(temp) / 'pack'; stage.mkdir()
        for rel, (meta, body) in selected.items():
            # Copy metadata, including arbitrary unknown nested extensions.
            import copy
            meta = copy.deepcopy(meta)
            for field, value in list(path_fields(meta)):
                if field == 'resource' and urlsplit(value).scheme: continue
                if field.startswith('sources[') and ' ' in value and not urlsplit(value).scheme: continue
                changed = dependency(rel, value, metadata=True)
                if field.startswith('sources['):
                    index = int(field.split('[')[1].split(']')[0])
                    sources = items(meta['sources']); sources[index]['resource'] = changed
                elif '.' in field:
                    parent, key = field.split('.', 1); meta[parent][key] = changed
                else: meta[field] = changed
            body = rewrite(body, lambda value: dependency(rel, value))
            target = stage / rel; target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('---\n' + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip() + '\n---\n' + body.strip() + '\n', encoding='utf-8',newline='\n')
        for index_rel in sorted(index_paths-{'index.md'}):
            directory=PurePosixPath(index_rel).parent
            entries=[(rel,m) for rel,(m,_) in selected.items() if PurePosixPath(rel).parent==directory]
            children=sorted({PurePosixPath(rel).relative_to(directory).parts[0] for rel in selected if PurePosixPath(rel).is_relative_to(directory) and len(PurePosixPath(rel).relative_to(directory).parts)>1})
            text='# '+directory.as_posix()+'\n\n'
            text+='\n'.join(f'- [{m["title"]}]({PurePosixPath(rel).name}): {m["description"]}' for rel,m in sorted(entries))+'\n'
            text+='\n'.join(f'- [{child}]({child}/index.md)' for child in children)+'\n'
            target=stage/index_rel;target.parent.mkdir(parents=True,exist_ok=True);target.write_text(text,encoding='utf-8',newline='\n')
        for rel in assets:
            target = stage / rel; target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root / rel, target)
        primary = 'markets/en.md' if 'markets/en.md' in selected else None
        index_meta = dict(root_meta or {})  # MUST preserve root metadata, including unknown extensions/license.
        index_meta['okf_version'] = '0.3'
        if primary:
            index_meta.update(primary_language='en', primary_reference=primary)
        label = 'PREVIEW — NOT FOR PUBLICATION' if preview else 'Yesim verified public consumer pack'
        index = '---\n' + yaml.safe_dump(index_meta, sort_keys=False, allow_unicode=True).strip() + '\n---\n\n# ' + label + '\n\n'
        index += ('Stale records are shown for inspection. This is not a current release.\n\n' if preview else 'Current official product terms control. Draft, internal, unverified and stale records are excluded.\n\n')
        if primary: index += '[Primary English reference](markets/en.md)\n\n'
        index += '\n'.join(f'- [{m["title"]}]({rel}): {m["description"]}' for rel, (m, _) in sorted(selected.items())) + '\n'
        (stage / 'index.md').write_text(index, encoding='utf-8',newline='\n')
        manifest = {'okf_version':'0.3','generated_at':now.isoformat(),'publication_status':'preview-not-for-publication' if preview else 'built-not-deployed','included':sorted(selected),'assets':sorted(assets),'excluded':{rel:exclusion_reasons(m,now,preview) for rel,(m,_) in records.items() if rel not in selected},'records':[{'path':rel,'concept_id':PurePosixPath(rel).with_suffix('').as_posix(),'record_id':m.get('id'),'trust_tier':trust_tier(m),'freshness':freshness(m,now)} for rel,(m,_) in selected.items()]}
        if primary: manifest.update(primary_language='en', primary_reference=primary)
        (stage / 'manifest.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + '\n', encoding='utf-8',newline='\n')
        # Structural/profile correctness is separate from preview's deliberate freshness override.
        errors, _, _ = inspect(stage, now)
        if errors: raise ValueError('export validation failed: ' + '; '.join(errors))
        out.mkdir(parents=True, exist_ok=True)
        shutil.copytree(stage, out, dirs_exist_ok=True)
    return len(selected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--out',required=True,type=Path)
    parser.add_argument('--now')
    parser.add_argument('--preview',action='store_true',help='Include stale stable records for inspection, never a release')
    args = parser.parse_args()
    try: count = export(args.root,args.out,timestamp(args.now) if args.now else None,args.preview)
    except (ValueError,OSError) as exc: print(str(exc),file=sys.stderr); return 1
    print(f'Exported {count} concepts; '+('PREVIEW, NOT FOR PUBLICATION' if args.preview else 'fresh public pack, not deployed'))
    return 0

if __name__ == '__main__': sys.exit(main())
