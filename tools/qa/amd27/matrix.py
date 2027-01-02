"""Frozen RC3 CPU and display matrix. Every row boots its own exact ISO."""
import argparse
import json


def row(profile, firmware, memory, accelerator, display='matrix'):
    return dict(profile=profile, firmware=firmware, memory=memory, accelerator=accelerator,
                display=display, id=f'{profile}-{firmware}-{memory}-{display}')


# Keep all twelve previous configurations, including the FX QXL third boot.
LEGACY = [row(profile, 'bios', 2048, 'kvm') for profile in
          ('core2', 'westmere', 'sandy', 'haswell', 'opteron')]
AMD = [
    row('amd-k8', 'bios', 2048, 'tcg'),
    row('amd-k8', 'uefi', 4096, 'tcg'),
    row('amd-k10', 'bios', 2048, 'tcg'),
    row('amd-bobcat', 'uefi', 2048, 'tcg'),
    row('amd-fx', 'bios', 4096, 'tcg'),
    row('amd-piledriver', 'uefi', 2048, 'tcg'),
    row('amd-zen', 'uefi', 4096, 'tcg'),
]
EXTRA = [row('amd-fx', 'bios', 4096, 'tcg', 'std'),
         row('amd-fx', 'bios', 4096, 'tcg', 'virgl'),
         row('amd-piledriver', 'uefi', 2048, 'tcg', 'virgl')]
FULL = LEGACY + AMD + EXTRA
FAMILY21 = [entry for entry in FULL if entry['profile'] in ('amd-fx', 'amd-piledriver')]
BASELINE = [entry for entry in FULL if entry not in FAMILY21]


def matrix(mode):
    groups = {'short': [AMD[0], AMD[-1]], 'full': FULL,
              'family21': FAMILY21, 'baseline': BASELINE}
    if mode in groups:
        return {'include': groups[mode]}
    single = [entry for entry in FULL if entry['id'] == mode]
    if len(single) == 1:
        return {'include': single}
    raise ValueError('unknown compatibility matrix')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('mode', choices=('short', 'full', 'family21', 'baseline',
                                    *(entry['id'] for entry in FULL)))
    print(json.dumps(matrix(ap.parse_args().mode), separators=(',', ':')))
