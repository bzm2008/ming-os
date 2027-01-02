"""Add per-vCPU flag evidence to the existing isolated X11 guest probe."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import time


def flags_per_cpu(content, allowed):
    records = []
    for block in content.strip().split('\n\n'):
        row = {key.strip(): value.strip() for key, value in
               (line.split(':', 1) for line in block.splitlines() if ':' in line)}
        if 'processor' in row:
            if not row.get('flags'):
                raise ValueError('missing x86 flags')
            records.append(sorted(set(row['flags'].split()) & allowed))
    if len(records) != 2:
        raise ValueError('unexpected vCPU count')
    return records


def main():
    spec = spec_from_file_location('compat_guest', '/usr/lib/ming-os/compat-check.py')
    guest = module_from_spec(spec)
    spec.loader.exec_module(guest)
    if not guest.private_desktop():
        return
    original = guest.cpu_observations

    def observations(content):
        row = original(content)
        row['flags_per_vcpu'] = flags_per_cpu(content, set(guest.CPU_FLAGS) | {'lm', 'svm'})
        return row

    guest.cpu_observations = observations
    result = {'phase': 'session'}
    try:
        time.sleep(8)
        # The existing guest's --tcg option selects extended observation
        # budgets and normal browser close. QMP, separately, proves KVM.
        guest.sample(result)
    except Exception:
        if not guest.OUT.exists():
            guest.write(result)


if __name__ == '__main__':
    main()
