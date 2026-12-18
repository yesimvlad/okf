#!/usr/bin/env python3
"""Check OKF 0.3 structure or the stricter Yesim authoring/publication profile."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

import yaml

from okf import (ACTOR, current_verifications, inspect_core, items, link_target,
                 load_yaml, markdown_files, path_fields, split_document, timestamp)
from markdown_links import destinations, mask_code

def inspect(root, now=None):
    root = root.resolve()
    now = now or datetime.now(timezone.utc)
    errors, warnings, _ = inspect_core(root)
    records = {}
    record_ids = {}
    root_index = root/'index.md'
    if not root_index.exists():
        errors.append('index.md: missing bundle index')
    else:
        try:
            meta, _ = split_document(root_index.read_text(encoding='utf-8'))
            if not meta or str(meta.get('okf_version')) not in {'0.2', '0.3'}:
                errors.append('index.md: expected okf_version 0.2 or 0.3')
        except (ValueError, yaml.YAMLError) as exc:
            errors.append(f'index.md: {exc}')

    for p in markdown_files(root):
        rel = p.relative_to(root).as_posix()
        text = p.read_text(encoding='utf-8')
        if not text.strip():
            errors.append(f'{rel}: empty document')
            continue
        try:
            meta, body = split_document(text)
        except (ValueError, yaml.YAMLError) as exc:
            errors.append(f'{rel}: invalid YAML: {exc}')
            continue
        exempt = p.name in {'index.md','log.md'} or not meta or not isinstance(meta.get('type'), str) or not meta['type'].strip()
        if not exempt:
            if meta is None:
                errors.append(f'{rel}: missing concept frontmatter')
            else:
                for key in ('type','title','description','sources','generated','status','audience'):
                    if key not in meta:
                        errors.append(f'{rel}: missing publishing-profile field {key}')
                for key in ('type','title','description'):
                    if key in meta and (not isinstance(meta[key],str) or not meta[key].strip()):
                        errors.append(f'{rel}: {key} must be a nonempty string')
                if meta.get('id'):
                    key = meta['id']
                    if not isinstance(key,str): errors.append(f'{rel}: id must be a string')
                    elif key in record_ids: errors.append(f'{rel}: duplicate record id also in {record_ids[key]}')
                    else: record_ids[key] = rel
                if meta.get('status') not in ('draft','stable','deprecated'):
                    errors.append(f'{rel}: invalid status')
                if meta.get('audience') not in ('public','internal-editorial','reference'):
                    errors.append(f'{rel}: invalid audience')
                source_ids = set()
                sources = items(meta.get('sources'))
                if not isinstance(sources,list) or not sources:
                    errors.append(f'{rel}: sources must be a nonempty list')
                    sources = []
                for item in sources:
                    if not isinstance(item,dict) or not isinstance(item.get('resource'),str) or not item['resource']:
                        errors.append(f'{rel}: each source needs resource')
                        continue
                    key = item.get('id')
                    if key and not isinstance(key,str):
                        errors.append(f'{rel}: source ID must be a string')
                        continue
                    if key:
                        if key in source_ids:
                            errors.append(f'{rel}: duplicate source ID {key}')
                        source_ids.add(key)
                    try:
                        target = link_target(root,p,item['resource'])
                        if target is not None and not target.exists():
                            errors.append(f'{rel}: missing source artifact {item["resource"]}')
                    except ValueError as exc:
                        errors.append(f'{rel}: source: {exc}')
                generated = meta.get('generated')
                if not isinstance(generated,dict) or not ACTOR.fullmatch(str(generated.get('by',''))):
                    errors.append(f'{rel}: generated.by requires an actor')
                else:
                    try: timestamp(generated.get('at'))
                    except (ValueError,TypeError) as exc: errors.append(f'{rel}: generated.at: {exc}')
                verified = items(meta.get('verified'))
                if not isinstance(verified,list):
                    errors.append(f'{rel}: verified must be a mapping or list')
                    verified = []
                for event in verified:
                    if not isinstance(event,dict) or not ACTOR.fullmatch(str(event.get('by',''))):
                        errors.append(f'{rel}: invalid verification actor')
                        continue
                    try: timestamp(event.get('at'))
                    except (ValueError,TypeError) as exc: errors.append(f'{rel}: verified.at: {exc}')
                if meta.get('status') == 'stable' and meta.get('audience') == 'public':
                    if not current_verifications(meta): errors.append(f'{rel}: public stable record requires actual verification current for generated.at')
                    if not meta.get('stale_after'): errors.append(f'{rel}: public stable record requires recheck deadline')
                    if meta.get('review_required'): errors.append(f'{rel}: stable record still requires review')
                if meta.get('stale_after'):
                    try:
                        if timestamp(meta['stale_after']) <= now: warnings.append(f'{rel}: stale; excluded from consumer export')
                    except (ValueError,TypeError) as exc: errors.append(f'{rel}: stale_after: {exc}')
                if meta.get('status') == 'draft': warnings.append(f'{rel}: draft; excluded from consumer export')
                footnote_body = '' if rel == 'spec.md' else mask_code(body)
                for label in set(re.findall(r'\[\^([^\]]+)\]',footnote_body)):
                    if label not in source_ids: errors.append(f'{rel}: footnote {label} has no sources[].id')
                    if not re.search(r'^\[\^'+re.escape(label)+r'\]:',body,re.M):
                        errors.append(f'{rel}: missing footnote definition {label}')
                for source in sources:
                    if isinstance(source, dict) and source.get('last_modified'):
                        try: timestamp(source['last_modified'])
                        except (ValueError,TypeError) as exc: errors.append(f'{rel}: source last_modified: {exc}')
                window = meta.get('usage_window')
                if isinstance(window, dict):
                    for key in ('from','to'):
                        if window.get(key):
                            try: timestamp(window[key])
                            except (ValueError,TypeError) as exc: errors.append(f'{rel}: usage_window.{key}: {exc}')
                    if window.get('from') and window.get('to'):
                        try:
                            if timestamp(window['from']) > timestamp(window['to']): errors.append(f'{rel}: reversed usage_window')
                        except (ValueError,TypeError): pass
                for field,value in path_fields(meta):
                    if field == 'resource' or field.startswith('sources['): continue
                    try:
                        target=link_target(root,p,value)
                        if target is not None and not target.exists(): errors.append(f'{rel}: missing {field} artifact {value}')
                    except ValueError as exc: errors.append(f'{rel}: {field}: {exc}')
                records[rel] = (meta,body)
        # Specification examples refer to sample data outside this bundle.
        if rel == 'spec.md': continue
        for entry in destinations(body):
            value = entry.target
            try:
                target = link_target(root,p,value)
                if target is not None and not target.exists(): errors.append(f'{rel}: broken link {value}')
            except ValueError as exc: errors.append(f'{rel}: {value}: {exc}')
    # Authored evaluation cases are checked structurally, never reported as executed runs.
    case_ids = set()
    for p in sorted((root/'evaluations').glob('*cases.yaml')):
        rel=p.relative_to(root).as_posix()
        try:
            data=load_yaml(p.read_text(encoding='utf-8'))
            if not isinstance(data,dict) or not isinstance(data.get('cases'),list):
                raise ValueError('expected a mapping with cases list')
            for item in data['cases']:
                if not isinstance(item,dict): raise ValueError('case must be a mapping')
                for field in ('id','prompt','expected'):
                    if not isinstance(item.get(field),str) or not item[field].strip():
                        errors.append(f'{rel}: each case needs nonempty {field}')
                key=item.get('id')
                if isinstance(key,str):
                    if key in case_ids: errors.append(f'{rel}: duplicate evaluation id {key}')
                    case_ids.add(key)
                if not isinstance(item.get('critical'),bool):errors.append(f'{rel}: case {key} needs boolean critical')
                urls=item.get('sources')
                if not isinstance(urls,list) or not urls or any(not isinstance(u,str) or urlsplit(u).scheme not in {'http','https'} for u in urls):
                    errors.append(f'{rel}: case {key} needs official source URLs')
                if item.get('knowledge_record'):
                    target=link_target(root,root/'index.md',item['knowledge_record'])
                    if target is None or not target.exists(): errors.append(f'{rel}: case {key} has missing knowledge record')
        except (ValueError,TypeError,yaml.YAMLError) as exc:errors.append(f'{rel}: {exc}')
    return errors, warnings, records

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--now',help='ISO 8601 time for reproducible freshness checks')
    parser.add_argument('--profile', choices=('yesim','okf'), default='yesim')
    parser.add_argument('--report',type=Path)
    args = parser.parse_args()
    errors,warnings,records = (inspect_core(args.root) if args.profile=='okf' else inspect(args.root,timestamp(args.now) if args.now else None))
    if args.report:
        import json
        args.report.parent.mkdir(parents=True,exist_ok=True)
        args.report.write_text(json.dumps({'profile':args.profile,'concepts':len(records),'errors':errors,'warnings':warnings},ensure_ascii=False,indent=2)+'\n',encoding='utf-8',newline='\n')
    for item in errors: print('ERROR:',item)
    print(f'Validated {len(records)} concepts; {len(errors)} errors; {len(warnings)} advisory notices.')
    return 1 if errors else 0

if __name__ == '__main__': sys.exit(main())
