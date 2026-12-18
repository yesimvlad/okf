#!/usr/bin/env python3
"""Check a built site; --remote additionally checks its actual public deployment."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
import json
import hashlib
from datetime import datetime, timezone
from okf import freshness, inspect_core, path_fields, split_document, trust_tier
from pathlib import Path, PurePosixPath
from markdown_links import destinations, has_backslash_path
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from xml.etree import ElementTree


def manifest_path_errors(manifest, label):
    values = [manifest.get('base_url', ''), manifest.get('primary_reference', '')]
    values += manifest.get('included', []) + manifest.get('assets', [])
    values += list(manifest.get('excluded', {}))
    for record in manifest.get('records', []) + manifest.get('index_pages', []):
        values += [record.get(key, '') for key in ('path', 'concept_id', 'html_url', 'markdown_url', 'official_resource')]
    return [f'{label}: backslash in URL/path: {value}' for value in values if value and has_backslash_path(value)]


def text_url_errors(root):
    """Check actual link destinations, never prose, escaped text or code examples."""
    errors = []
    for path in sorted(root.rglob('*.md')) + [root/'llms.txt']:
        meta, body = split_document(path.read_text(encoding='utf-8'))
        values = [link.target for link in destinations(body)]
        if meta:
            values += [value for _, value in path_fields(meta)]
        errors += [f'{path.relative_to(root).as_posix()}: backslash in URL/path: {value}'
                   for value in values if has_backslash_path(value)]
    for loc in ElementTree.parse(root/'sitemap.xml').getroot().iter('{http://www.sitemaps.org/schemas/sitemap/0.9}loc'):
        if has_backslash_path(loc.text or ''):
            errors.append(f'sitemap.xml: backslash in URL/path: {loc.text}')
    errors += manifest_path_errors(json.loads((root/'okf/manifest.json').read_text(encoding='utf-8')), 'okf/manifest.json')
    return errors

class Page(HTMLParser):
    def __init__(self):
        super().__init__();self.links=[];self.invalid_urls=[];self.ids=set();self.duplicate_ids=set();self.canonical=[];self.alternates={};self.lang=None;self.h1=0;self.noindex=False
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        for key in ('href', 'src'):
            if a.get(key) and has_backslash_path(a[key]):self.invalid_urls.append(a[key])
        if a.get('id'):
            if a['id'] in self.ids:self.duplicate_ids.add(a['id'])
            self.ids.add(a['id'])
        if tag=='html':self.lang=a.get('lang')
        if tag=='h1':self.h1+=1
        if tag=='a' and a.get('href'):self.links.append(a['href'])
        if tag=='img' and a.get('src'):self.links.append(a['src'])
        if tag=='link' and a.get('rel')=='canonical':self.canonical.append(a.get('href'))
        if tag=='link' and a.get('hreflang'):self.alternates[a['hreflang']]=a.get('href')
        if tag=='meta' and a.get('name','').lower()=='robots' and 'noindex' in a.get('content','').lower():self.noindex=True

def check_local(root, allow_preview=False, now=None):
    root=root.resolve();manifest=json.loads((root/'manifest.json').read_text(encoding='utf-8'));base=manifest['base_url'];errors=manifest_path_errors(manifest, 'manifest.json');pages={}
    if errors:return errors,manifest,0  # Do not let Windows normalize malformed manifest paths.
    errors.extend(text_url_errors(root))
    preview=manifest.get('publication_status')=='preview-not-for-publication'
    now=now or datetime.now(timezone.utc)
    if preview and not allow_preview:errors.append('preview is not a publishable release; use --allow-preview only for local inspection')
    pack_errors,_,_=inspect_core(root/'okf')
    errors.extend('OKF: '+e for e in pack_errors)
    for record in manifest['records']:
        md=root/record['path']
        if not md.is_file() or hashlib.sha256(md.read_bytes()).hexdigest()!=record['sha256']:errors.append(record['path']+': Markdown checksum mismatch')
        meta,_=split_document((root/'okf'/record['path']).read_text(encoding='utf-8'))
        if record.get('trust_tier',record.get('trust_scope'))!=trust_tier(meta):errors.append(record['path']+': trust tier mismatch')
        if not preview and freshness(meta,now)!='fresh':errors.append(record['path']+': release is stale or freshness is unknown')
    expected={'index.html':base}
    expected.update({PurePosixPath(r['path']).with_suffix('.html').as_posix():r['html_url'] for r in manifest['records']+manifest.get('index_pages',[])})
    for rel,url in expected.items():
        p=root/rel;doc=Page();doc.feed(p.read_text(encoding='utf-8'));pages[rel]=doc
        errors.extend(f'{rel}: backslash in URL/path: {url}' for url in doc.invalid_urls)
        if doc.duplicate_ids:errors.append(f'{rel}: duplicate HTML IDs')
        if doc.canonical!=[url]:errors.append(f'{rel}: canonical mismatch')
        if doc.h1!=1:errors.append(f'{rel}: expected one visible H1')
        if doc.noindex!=preview:errors.append(f'{rel}: incorrect indexability for release mode')
    for rel,doc in pages.items():
        for href in doc.links:
            u=urlsplit(href)
            if href.startswith(base):
                u=urlsplit(href[len(base):]);path=root/unquote(u.path) if u.path else root/'index.html'
            elif u.scheme or u.netloc:continue
            else:path=(root/rel).parent/unquote(u.path) if u.path else root/rel
            path=path.resolve()
            if not path.is_relative_to(root):errors.append(f'{rel}: link escapes release: {href}');continue
            if not path.exists():errors.append(f'{rel}: missing link: {href}');continue
            dest=pages.get(path.relative_to(root).as_posix())
            if dest and u.fragment and unquote(u.fragment) not in dest.ids:errors.append(f'{rel}: missing anchor: {href}')
        for lang,url in doc.alternates.items():
            if not url.startswith(base):errors.append(f'{rel}: alternate outside release: {url}');continue
            target=url[len(base):];other=pages.get(target)
            if not other:errors.append(f'{rel}: missing alternate: {url}');continue
            if lang!='x-default' and other.lang.lower()!=lang.lower():errors.append(f'{rel}: alternate language mismatch')
            if lang!='x-default' and other.alternates.get(doc.lang)!=expected[rel]:errors.append(f'{rel}: nonreciprocal alternate')
    return errors,manifest,len(pages)

def request(url):
    result={'url':url}
    try:
        with urlopen(Request(url,headers={'User-Agent':'Yesim-knowledge-verification/1.0'}),timeout=20) as r:
            data=r.read();result.update(status=r.status,final_url=r.url,content_type=r.headers.get('Content-Type',''),x_robots_tag=r.headers.get('X-Robots-Tag',''))
        result['body']=data.decode('utf-8')
    except (HTTPError,URLError,TimeoutError,UnicodeError) as e:
        result.update(status=getattr(e,'code',None),error=str(e))
    return result

def check_remote(manifest):
    if manifest.get('publication_status')=='preview-not-for-publication':return ['preview must never be treated as a deployed release'],[]
    base=manifest['base_url'];primary=base+'markets/en.html';preflight=request(primary)
    if preflight.get('status')!=200:return [f'{primary}: HTTP {preflight.get("status")}; deployment not verified'],[preflight]
    checks=[(base,'text/html'),(base+'llms.txt','text/plain'),(base+'markets/en.md','text/'),(base+'manifest.json','application/json'),(base+'sitemap.xml','xml')]
    checks.extend((r['html_url'],'text/html') for r in manifest['records']+manifest.get('index_pages',[]))
    origin=urlsplit(base);checks.append((f'{origin.scheme}://{origin.netloc}/robots.txt','text/plain'))
    errors=[];results=[]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for (url,mime),result in zip(checks,pool.map(request,[x[0] for x in checks])):
            if result.get('status')!=200:errors.append(f'{url}: HTTP {result.get("status")}')
            elif mime not in result.get('content_type',''):errors.append(f'{url}: unexpected MIME {result.get("content_type")}')
            elif mime=='text/html' and 'noindex' in result.get('x_robots_tag','').lower():errors.append(f'{url}: X-Robots-Tag noindex')
            if result.get('status')==200 and mime=='text/html':
                page=Page();page.feed(result['body'])
                errors.extend(f'{url}: backslash in live URL/path: {href}' for href in page.invalid_urls)
                if page.canonical!=[url]:errors.append(f'{url}: live canonical mismatch')
                if page.h1!=1 or page.noindex:errors.append(f'{url}: live heading/indexability mismatch')
            # Robots/CDN rules and genuine crawler access still require separate monitoring.
            if url.endswith('/robots.txt'):result['robots_text']=result.get('body')
            result.pop('body',None);results.append(result)
    return errors,results

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('release',type=Path);parser.add_argument('--remote',action='store_true');parser.add_argument('--report',type=Path);parser.add_argument('--allow-preview',action='store_true');args=parser.parse_args()
    try: errors,manifest,count=check_local(args.release,args.allow_preview)
    except (OSError,ValueError,KeyError) as exc:
        print(json.dumps({'errors':[str(exc)]},ensure_ascii=False));return 1
    local_ok=not errors;remote=[]
    if args.remote and not errors:
        remote_errors,remote=check_remote(manifest);errors.extend(remote_errors)
    report={'html_pages':count,'local_checks':'passed' if local_ok else 'see errors','remote_requested':args.remote,'errors':errors,'remote':remote}
    if args.report:args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8',newline='\n')
    print(json.dumps({'html_pages':count,'errors':errors,'remote_requested':args.remote},ensure_ascii=False))
    return bool(errors)

if __name__=='__main__':raise SystemExit(main())
