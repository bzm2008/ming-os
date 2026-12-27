"""Construct only the explicit short probe or complete RC2 VM matrix."""
import argparse
import json


def row(profile, firmware, memory, accelerator):
    return dict(profile=profile, firmware=firmware, memory=memory, accelerator=accelerator)


# Retain the five previous virtual configurations as a regression set.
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


def matrix(mode):
    if mode == 'short':
        # Exercise no-AVX low-memory BIOS and AVX2 UEFI before the full matrix.
        return {'include': [AMD[0], AMD[-1]]}
    if mode == 'full':
        return {'include': LEGACY + AMD}
    raise ValueError('unknown compatibility matrix')


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('mode', choices=('short','full'))
    print(json.dumps(matrix(ap.parse_args().mode), separators=(',', ':')))
