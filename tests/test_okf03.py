import copy
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import yaml
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from okf import (current_verifications, freshness, inspect_core, instant_key, link_target,
                 load_yaml, markdown_files, split_document, timestamp, trust_tier)
from validate import inspect
from export_public import export, eligible
from export_site import build, render, rewrite_html_links
from check_site import check_local, check_remote
from markdown_links import rewrite

NOW=datetime(2026,12,7,tzinfo=timezone.utc)

class OKF03Tests(unittest.TestCase):
    def put(self,root,name,meta,body):
        p=root/name;p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text('---\n'+yaml.safe_dump(meta,sort_keys=False,allow_unicode=True)+'---\n\n'+body)
        return p

    def bundle(self,root):
        root.mkdir(exist_ok=True)
        (root/'index.md').write_text('---\nokf_version: "0.3"\ntitle: Test bundle\nlicense: LicenseRef-Test\nx-org-owner: {name: Example, oncall: on}\n---\n\n# Index\n')
        meta={'type':'Market','id':'yesim:markets/en','title':'English','description':'Reviewed guidance.',
          'language':'en','audience':'public','status':'stable','sources':[{'id':'official','resource':'https://yesim.app/','x-audit':{'on':'yes'}}],
          'generated':{'by':'tool/1','at':'2026-12-01T00:00:00Z','x-model':'on'},
          'verified':[{'by':'team:product','at':'2026-12-02T00:00:00Z','x-ticket':'no'}],
          'stale_after':'2026-12-31','x-extra':{'flags':['yes','off']}}
        self.put(root,'markets/en.md',meta,'# English\n\nA supported fact.[^official]\n\n[^official]: https://yesim.app/\n')
        return meta

    def test_minimal_unknown_type_optional_families_and_nonconcept_docs(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t);(r/'thing.md').write_text('---\ntype: My Unknown Type\nx-example: on\n---\n\n# Concept\n')
            (r/'README.md').write_text('# Readme\n');(r/'note.md').write_text('---\ntitle: not a concept\n---\nText\n')
            errors,warnings,records=inspect_core(r)
            self.assertEqual(errors,[]);self.assertEqual(list(records),['thing.md'])
            self.assertEqual(len(warnings),2)

    def test_yaml12_core_scalar_semantics_and_nested_duplicate_rejection(self):
        data=load_yaml('yes: no\non: off\nboolean: true\ninteger: 010\noctal: 0o10\nsexagesimal: 1:20\nscientific: 1e3\n')
        self.assertEqual(data['yes'],'no');self.assertEqual(data['on'],'off');self.assertIs(data['boolean'],True)
        self.assertEqual(data['integer'],10);self.assertEqual(data['octal'],8);self.assertEqual(data['sexagesimal'],'1:20');self.assertEqual(data['scientific'],1000)
        with self.assertRaisesRegex(ValueError,'duplicate YAML key'):load_yaml('nested:\n  a: 1\n  a: 2\n')
        with self.assertRaises(ValueError):load_yaml('evil: !!python/object/apply:os.system [id]')

    def test_frontmatter_boundaries_and_mapping_shape(self):
        for value in ['---\ntype: Thing','---\n- list\n---\n']:
            with self.subTest(value=value),self.assertRaises(ValueError):split_document(value)
        self.assertIsNone(split_document('--- \ntype: text\n---\n')[0])
        self.assertEqual(split_document('---\r\ntype: Thing\r\n---\r\n# Body')[0]['type'],'Thing')

    def test_reserved_files_are_never_concepts_and_log_dates_are_exact(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t);(r/'index.md').write_text('---\nokf_version: "0.3"\ntype: Ignored\n---\n# Index\n')
            (r/'log.md').write_text('# Log\n\n## 2026-12-07\nEntry\n')
            self.assertEqual(inspect_core(r)[2],{})
            (r/'log.md').write_text('---\ntype: Wrong\n---\n# Log\n## 2026-12-07 — title\n')
            self.assertEqual(len(inspect_core(r)[0]),2)
            (r/'sub').mkdir();(r/'sub/index.md').write_text('---\ntitle: Wrong\n---\n# Index\n')
            self.assertTrue(any('sub/index.md' in e for e in inspect_core(r)[0]))

    def test_dates_offsets_native_values_and_invalid_dates(self):
        self.assertEqual(timestamp('2026-12-07'),NOW)
        self.assertEqual(timestamp(date(2026,12,7)),NOW)
        self.assertEqual(timestamp('2026-12-07T01:00:00+01:00'),NOW)
        self.assertEqual(timestamp('2016-12-31T23:59:60Z'),datetime(2017,1,1,tzinfo=timezone.utc))
        for value in ['2026-12-07T00:00:00','2026-W50-1','2026-02-30','2026-12-07 00:00:00Z','2026-12-07T00:00:00+24:00',False]:
            with self.subTest(value=value),self.assertRaises(ValueError):timestamp(value)

    def test_old_human_review_cannot_promote_rewritten_content(self):
        meta={'generated':{'by':'agent/2','at':'2026-12-05'},'verified':[{'by':'human:old','at':'2026-12-04'},{'by':'team:reviewers','at':'2026-12-06'}]}
        self.assertEqual(trust_tier(meta),'machine-confirmed')
        meta['verified'].append({'by':'human:new','at':'2026-12-05'})
        self.assertEqual(trust_tier(meta),'human-reviewed')
        meta['generated']['at']='2026-12-07';self.assertEqual(trust_tier(meta),'unverified')

    def test_precise_submicrosecond_ordering_and_nonhuman_actor_schemes(self):
        meta={'generated':{'by':'agent/1','at':'2026-12-07T00:00:00.0000002Z'},'verified':{'by':'human:a','at':'2026-12-07T00:00:00.0000001Z'}}
        self.assertEqual(trust_tier(meta),'unverified')
        meta['verified']={'by':'service:custom','at':'2026-12-07T00:00:01Z'}
        self.assertEqual(trust_tier(meta),'machine-confirmed')
        meta['verified']=[{'by':'human:'},{'at':'2026-12-08'}];self.assertEqual(trust_tier(meta),'unverified')

    def test_malformed_freshness_is_never_fresh_and_status_is_not_guessed(self):
        for value in ['tomorrow','2026-02-30',False,{}]:
            self.assertEqual(freshness({'stale_after':value},NOW),'malformed')
        self.assertEqual(freshness({},NOW),'unknown')
        self.assertEqual(freshness({'stale_after':'2026-12-07'},NOW),'stale')
        with tempfile.TemporaryDirectory() as t:
            r=Path(t);m=self.bundle(r);m['status']='approved-by-someone'
            self.assertFalse(eligible(m,NOW));self.assertEqual(inspect_core(r)[0],[])

    def test_paths_are_relative_encoded_case_sensitive_and_confined(self):
        with tempfile.TemporaryDirectory() as t:
            r=(Path(t)/'bundle').resolve();r.mkdir();(r/'a').mkdir();p=r/'a/concept.md'
            self.assertEqual(link_target(r,p,'../asset%20name.json#x'),r/'asset name.json')
            self.assertEqual(link_target(r,p,'/asset.json'),r/'asset.json')
            self.assertEqual(link_target(r,p,'target.md'),r/'a/target.md')
            self.assertIsNone(link_target(r,p,'https://example.com/file'))
            for target in ['../../secret','/%2e%2e/secret','/.private/key','..%5csecret']:
                with self.subTest(target=target),self.assertRaises(ValueError):link_target(r,p,target)
            outside=Path(t)/'outside.md';outside.write_text('SECRET')
            (r/'escape.md').symlink_to(outside)
            self.assertNotIn(r/'escape.md',markdown_files(r))
            with self.assertRaises(ValueError):link_target(r,p,'/escape.md')

    def test_hidden_paths_are_not_part_of_the_bundle(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t);(r/'.hidden').mkdir();(r/'.hidden/a.md').write_text('---\nbad: [\n')
            (r/'.secret.md').write_text('---\nbad: [\n')
            self.assertEqual(inspect_core(r),( [], [], {}))

    def test_metadata_and_nested_unknown_extensions_survive_export(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t)/'source';m=self.bundle(r);m['sources']=m['sources'][0];m['verified']=m['verified'][0]
            self.put(r,'markets/en.md',m,'# English\n');out=Path(t)/'pack';export(r,out,NOW)
            index,_=split_document((out/'index.md').read_text());result,_=split_document((out/'markets/en.md').read_text())
            self.assertEqual(index['okf_version'],'0.3');self.assertEqual(index['license'],'LicenseRef-Test');self.assertEqual(index['x-org-owner']['oncall'],'on')
            self.assertEqual(result,m)

    def test_superseded_concept_links_follow_replacement_without_publishing_old(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t)/'source';m=self.bundle(r)
            self.put(r,'new.md',dict(m,id='new'),'# New\n')
            self.put(r,'old.md',dict(m,id='old',status='deprecated',superseded_by='/new.md'),'# Old\n')
            self.put(r,'markets/en.md',m,'# English\n\n[Previous](/old.md)\n')
            out=Path(t)/'pack';export(r,out,NOW)
            self.assertIn('../new.md',(out/'markets/en.md').read_text());self.assertFalse((out/'old.md').exists())

    def test_reference_links_parentheses_and_code_examples_are_handled(self):
        body='[Example](/dir/a(b).md#heading)\n\n[More][ref]\n\n[ref]: /dir/file.md "Title"\n\n`[Code](/keep.md)`\n~~~md\n[Code](/keep.md)\n~~~\n'
        changed=rewrite_html_links(body,'markets/en.md')
        self.assertIn('../dir/a%28b%29.html#heading',changed)
        self.assertIn('[ref]: ../dir/file.html "Title"',changed)
        self.assertEqual(changed.count('[Code](/keep.md)'),2)

    def test_export_copies_referenced_assets_for_html_and_machine_bundle(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t)/'source';m=self.bundle(r);(r/'images').mkdir();(r/'images/a.png').write_bytes(b'fake image bytes')
            self.put(r,'markets/en.md',m,'# English\n\n![Device](/images/a.png)\n')
            out=Path(t)/'site';build(r,out,'https://yesim.app/knowledge/',NOW)
            self.assertEqual((out/'images/a.png').read_bytes(),b'fake image bytes')
            self.assertEqual(check_local(out,now=NOW)[0],[])

    def test_preview_is_noindex_has_no_sitemap_entries_and_is_not_a_release(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t)/'source';m=self.bundle(r);m['stale_after']='2026-12-01';self.put(r,'markets/en.md',m,'# English\n')
            out=Path(t)/'preview';build(r,out,'https://yesim.app/knowledge/',NOW,preview=True)
            manifest=json.loads((out/'manifest.json').read_text())
            self.assertEqual(manifest['publication_status'],'preview-not-for-publication');self.assertIn('noindex',(out/'markets/en.html').read_text());self.assertNotIn('<url>',(out/'sitemap.xml').read_text())
            self.assertIn('PREVIEW — NOT FOR PUBLICATION',(out/'markets/en.md').read_text());self.assertNotIn('contains fresh reviewed records',(out/'llms.txt').read_text())
            self.assertTrue(check_local(out,now=NOW)[0]);self.assertEqual(check_local(out,allow_preview=True,now=NOW)[0],[])
            with patch('check_site.request',side_effect=AssertionError('must not fetch')):
                self.assertTrue(check_remote(manifest)[0])

    def test_stale_only_export_is_atomic_and_does_not_change_freshness(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t)/'source';m=self.bundle(r);m['stale_after']='2026-12-01';self.put(r,'markets/en.md',m,'# English\n')
            out=Path(t)/'release'
            with self.assertRaisesRegex(ValueError,'no fresh'):export(r,out,NOW)
            self.assertFalse(out.exists());self.assertEqual(split_document((r/'markets/en.md').read_text())[0]['stale_after'],'2026-12-01')

    def test_checks_detect_checksum_tampering_and_expired_published_release(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t)/'source';self.bundle(r);out=Path(t)/'site';build(r,out,'https://yesim.app/knowledge/',NOW)
            (out/'markets/en.md').write_text('# Changed\n')
            self.assertTrue(any('checksum' in e for e in check_local(out,now=NOW)[0]))
            self.assertTrue(any('stale' in e for e in check_local(out,now=datetime(2027,1,1,tzinfo=timezone.utc))[0]))

    def test_active_svg_and_encoded_javascript_are_rejected(self):
        for body in ['<svg><animate /></svg>','<math>text</math>','<a href="jav&#x61;script:alert(1)">x</a>','<img src="x" onerror="alert(1)">']:
            with self.subTest(body=body),self.assertRaises(ValueError):render(body)

    def test_optional_computation_contract_is_advisory_not_fabricated_attestation(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t);self.put(r,'compute.md',{'type':'Attested Computation','parameters':[{'name':'year'}]},'# Computation\n\n```sql\nSELECT 1\n```\n')
            errors,warnings,records=inspect_core(r)
            self.assertEqual(errors,[]);self.assertEqual(len(warnings),2);self.assertIn('compute.md',records)

    def test_filtered_directory_indexes_do_not_leak_drafts_or_evaluations(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t)/'source';m=self.bundle(r)
            self.put(r,'products/current.md',dict(m,id='current'),'# Current\n')
            self.put(r,'products/private.md',dict(m,id='private',status='draft'),'# Secret draft\n')
            (r/'products/index.md').write_text('# Unsafe original index\n\n[Private](private.md)\n')
            (r/'evaluations').mkdir();(r/'evaluations/notes.json').write_text('PRIVATE EVALUATION DATA')
            self.put(r,'markets/en.md',m,'# English\n\n[Products](/products/index.md) [Notes](/evaluations/notes.json)\n')
            out=Path(t)/'site';build(r,out,'https://yesim.app/knowledge/',NOW)
            index=(out/'products/index.md').read_text()
            self.assertNotIn('private',index);self.assertNotIn('Unsafe original',index)
            self.assertFalse((out/'evaluations/notes.json').exists())
            self.assertEqual(check_local(out,now=NOW)[0],[])
            self.assertEqual(json.loads((out/'manifest.json').read_text())['records'][0]['concept_id'],'markets/en')

    def test_runtime_tier_labels_ignore_historical_human_checks(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t)/'source';m=self.bundle(r)
            m['generated']['at']='2026-12-05';m['verified']=[{'by':'human:old','at':'2026-12-01'},{'by':'team:product','at':'2026-12-06'}]
            self.put(r,'markets/en.md',m,'# English\n');out=Path(t)/'site';build(r,out,'https://yesim.app/knowledge/',NOW)
            self.assertNotIn('(Human source review)',(out/'markets/en.html').read_text())
            self.assertEqual(json.loads((out/'manifest.json').read_text())['records'][0]['trust_tier'],'machine-confirmed')

    def test_leap_second_cannot_elevate_an_older_human_review(self):
        m={'generated':{'by':'agent/1','at':'2017-01-01T00:00:00.1Z'},'verified':{'by':'human:a','at':'2016-12-31T23:59:60.9Z'}}
        self.assertEqual(trust_tier(m),'unverified')
        self.assertLess(instant_key('2016-12-31T23:59:60.9Z'),instant_key('2017-01-01T00:00:00.1Z'))

    def test_root_relative_license_asset_is_preserved(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t)/'source';self.bundle(r)
            meta,body=split_document((r/'index.md').read_text())
            meta['license']='LICENSE.txt';meta['x-yesim-existing']={'keep':'unchanged'}
            self.put(r,'index.md',meta,body);(r/'LICENSE.txt').write_text('Test content redistribution terms')
            out=Path(t)/'pack';export(r,out,NOW)
            self.assertEqual((out/'LICENSE.txt').read_text(),'Test content redistribution terms')
            result,_=split_document((out/'index.md').read_text())
            self.assertEqual(result['x-yesim-existing'],{'keep':'unchanged'})

    def test_readiness_uses_yesim_validation_not_only_core_syntax(self):
        from report_readiness import report
        with tempfile.TemporaryDirectory() as t:
            r=Path(t)/'source';m=self.bundle(r);m.pop('description')
            self.put(r,'markets/en.md',m,'# English\n')
            self.assertEqual(inspect_core(r)[0],[])
            self.assertFalse(report(r,NOW)['ready'])

    def test_bad_family_shapes_report_errors_instead_of_crashing(self):
        with tempfile.TemporaryDirectory() as t:
            r=Path(t)/'source';m=self.bundle(r);m.update(status={'unexpected':'shape'},sources=[{'id':{'bad':'id'},'resource':'https://yesim.app/'}])
            self.put(r,'markets/en.md',m,'# English\n')
            self.assertTrue(inspect(r,NOW)[0]);self.assertEqual(inspect_core(r)[0],[])

if __name__=='__main__':unittest.main()
