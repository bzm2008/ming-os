"""Evaluate genuine events with the inherited verifier, holding all promotion."""
import json
from pathlib import Path
import sys

import pin
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/'tools/qa/publisher27'))
import summary
import groups


def verify(out):
    summary.channel.APPLICATIONS = groups.APPLICATIONS = pin.fixture_catalog(summary.channel.APPLICATIONS)
    result = summary.summarize(out)
    pin.require(result['selected'] == [pin.APP], 'fixture selected wrong app')
    for stage in ('prepare', 'upgrade'):
        rows = [json.loads(line) for line in (out/(stage+'.jsonl')).read_text().splitlines()]
        for row in rows:
            if row['event'] == 'review' and row.get('app_id') == pin.APP and row['action'] in ('install','update'):
                target = row['target']
                pin.require(target['ref'] == pin.REF and target['commit'] == pin.CURRENT, 'unreviewed candidate')
                pin.require_policy(target['metadata'])
                if stage == 'upgrade':
                    pin.require(target['old'] in pin.OLD, 'unreviewed predecessor')
    if result['upgraded']:
        seed = next(r for r in map(json.loads, (out/'prepare.jsonl').read_text().splitlines()) if r['event']=='seeded')
        pin.require(seed['record']['commit'] in pin.OLD, 'prior commit evidence')
    # Keep signed transaction evidence separate from a very low-information
    # window. A raw process/window match and >0.05 entropy missed an actual
    # pixel-format error in the manually reviewed 52733946621 receipt.
    from PIL import Image
    result['transaction_current'] = list(result['current'])
    result['transaction_upgraded'] = list(result['upgraded'])
    rejected = []
    for phase in ('old','large','small'):
        img = out / (pin.APP+'-'+phase+'.png')
        if img.is_file():
            with Image.open(img) as picture:
                if pin.low_information(picture.convert('L').histogram()):
                    rejected.append(phase)
    result['visual_rejected_phases'] = rejected
    if rejected:
        result['current'] = []
        result['upgraded'] = []
        result['failures'].append(dict(app_id=pin.APP, phase='visual-review', reason='near-blank window'))
    result.update(candidate_source=pin.SOURCE, readback_scope='unchanged candidate Store GTK action handlers in Debian KVM; QA-only catalog entry',
                  stock_catalog_entry=False, source_permissions_reviewed=True, remote_session_tested=False,
                  release_approved=False, new_application_count=0)
    return result


if __name__ == '__main__':
    out = Path(sys.argv[1])
    try:
        result = verify(out)
    except Exception as exc:
        result = dict(stage='incomplete-evidence', error=type(exc).__name__, detail=str(exc)[:180],
                      current=[], upgraded=[], new_application_count=0, release_approved=False)
    (out/'summary.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result, indent=2))
    sys.exit(int(result['upgraded'] != [pin.APP] or bool(result.get('failures'))))
