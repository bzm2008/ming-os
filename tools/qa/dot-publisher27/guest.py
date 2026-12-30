"""Run the unchanged Ming Store GTK actions in a disposable named guest.

Only the fixture lists the candidate. No app/remote policy is changed on disk.
The inherited KVM runtime disconnects every NIC before running a vendor binary.
"""
import os
from pathlib import Path
import sys

import pin
import base_batch as lab
import groups
from pilot import channel, event, command, install

fp = channel.fp


def history_runtime(runtime, now):
    if runtime == now['runtime']:
        return now['runtime_commit']
    pin.require(runtime == pin.OLD_RUNTIME and
                channel._entry(pin.ANCHOR)['runtime'] == runtime[8:], 'historical runtime mismatch')
    plan = channel.review(pin.ANCHOR)
    pin.require(plan['runtime'] == runtime and plan['action'] in ('runtime', 'install'), 'historical runtime source')
    if plan['action'] == 'runtime':
        receipt = install(pin.ANCHOR, ['runtime'])
        pin.require(receipt['ref'] == runtime and receipt['commit'] == plan['target']['commit'], 'runtime changed')
    checked = channel.review(pin.ANCHOR)
    pin.require(checked['action'] == 'install' and checked['runtime'] == runtime and
                not any(r['app_id'] == pin.ANCHOR for r in fp.list_apps()), 'fixture must not install anchor')
    event('historical_runtime', app_id=pin.APP, anchor=pin.ANCHOR, runtime=runtime,
          commit=checked['runtime_commit'])
    return checked['runtime_commit']


def history(record):
    pin.require(record['app_id'] == pin.APP and record['commit'] == pin.CURRENT, 'current pin')
    ref, commit, original = record['ref'], record['commit'], record['version']
    now = channel.review(pin.APP)
    pin.require(now['action'] == 'current' and now['target']['commit'] == pin.CURRENT, 'latest changed')
    for depth in range(len(pin.OLD)):
        parent = command('flatpak', 'remote-info', '--user', '--show-parent', '--commit=' + commit,
                         channel.REMOTE, ref)
        pin.require(parent == pin.parent(commit), 'signed parent changed')
        metadata = command('flatpak', 'remote-info', '--user', '--show-metadata', '--commit=' + parent,
                           channel.REMOTE, ref)
        fields, runtime = fp.metadata_tuple(metadata, ref)
        pin.require_policy(fields)
        approved = history_runtime(runtime, now)
        with fp.operation(180) as (flatpak, _, user, cancel):
            pin.require(channel._source(user, cancel).get_name() == channel.REMOTE, 'source')
            tx = fp.transaction(flatpak, user, cancel)
            tx.add_update(ref, None, parent)
            review = fp.Review(pin.APP, 'isolated historical version', 'flatpak', '', ref, parent, fields,
                               runtime, approved, channel.REMOTE, channel.URL)
            fp.checked_transaction(flatpak, user, cancel, tx, review, flatpak.TransactionOperationType.UPDATE,
                                   expected_old=commit)
        readback = lab.before(pin.APP)
        pin.require(readback['commit'] == parent, 'ancestor readback')
        event('ancestor', app_id=pin.APP, depth=depth+1, commit=parent, version=readback['version'],
              current=record['commit'], current_version=original)
        if readback['version'] not in ('stable', original) and original != 'stable':
            return
        commit = parent
    raise ValueError('No distinct human version in two reviewed parents')


def main():
    pin.require(os.getuid() == os.geteuid() == 1000 and os.uname().nodename == 'publisher-lab' and
                Path.cwd() == Path('/lab') and Path.home() == Path('/home/testuser') and
                Path('/proc/1/cmdline').read_bytes().find(b'/init') >= 0 and
                len(sys.argv) == 3 and sys.argv[1] == 'fd25' and
                sys.argv[2] in ('prepare','old','upgrade','large','small'), 'isolated fixture only')
    # Give the actual Store widget a strictly fixed review candidate in process
    # memory only. The real stock catalog, UI and transaction modules are intact.
    channel.APPLICATIONS = groups.APPLICATIONS = pin.fixture_catalog(channel.APPLICATIONS)
    actual_review = channel.review
    def reviewed(app_id):
        pin.require(app_id in (pin.APP, pin.ANCHOR), 'unknown target')
        try:
            plan = actual_review(app_id)
        except Exception as exc:
            event('review_diagnostic', app_id=app_id, stage='native-review', outcome='rejected',
                  error=type(exc).__name__)
            raise
        if app_id == pin.APP:
            row = plan.get('app', {})
            event('review_diagnostic', app_id=app_id, stage='fixed-pin-before-apply', action=plan.get('action'),
                  ref=row.get('ref'), commit=row.get('commit'), runtime=plan.get('runtime'),
                  previous=row.get('old'), policy=pin.permission_hash(row.get('metadata', ())))
            try:
                pin.require_review(plan)
            except Exception as exc:
                event('review_diagnostic', app_id=app_id, stage='fixed-pin', outcome='rejected',
                      error=type(exc).__name__, reason=str(exc)[:120])
                raise
        return plan
    channel.review = reviewed
    lab.history = history
    lab.main(*sys.argv[1:])


if __name__ == '__main__':
    main()
