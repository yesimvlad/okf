#!/usr/bin/env python3
"""Report current publication eligibility without altering source verification dates."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
from export_public import exclusion_reasons
from okf import freshness, trust_tier
from validate import inspect


def report(root, now=None):
    now=now or datetime.now(timezone.utc)
    errors,warnings,records=inspect(root, now)
    eligible=[rel for rel,(m,_) in records.items() if not exclusion_reasons(m,now)]
    stale=[rel for rel,(m,_) in records.items() if m.get('audience')=='public' and m.get('status')=='stable' and freshness(m,now)=='stale']
    return {'checked_at':now.isoformat(),'okf_version':'0.3','ready':not errors and 'markets/en.md' in eligible,
            'eligible':eligible,'stable_public_needing_source_recheck':stale,
            'excluded':{rel:exclusion_reasons(m,now) for rel,(m,_) in records.items() if rel not in eligible},
            'trust_tiers':dict(Counter(trust_tier(m) for m,b in records.values())),
            'freshness':dict(Counter(freshness(m,now) for m,b in records.values())),
            'errors':errors,'warnings':warnings,'scope':'Technical eligibility report; not a new factual verification or an attestation receipt.'}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1]);p.add_argument('--report',type=Path,required=True);p.add_argument('--require-ready',action='store_true');args=p.parse_args()
    result=report(args.root);args.report.parent.mkdir(parents=True,exist_ok=True);args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'ready':result['ready'],'eligible':len(result['eligible']),'source_recheck_required':len(result['stable_public_needing_source_recheck'])}))
    return 1 if result['errors'] or args.require_ready and not result['ready'] else 0

if __name__=='__main__':raise SystemExit(main())
