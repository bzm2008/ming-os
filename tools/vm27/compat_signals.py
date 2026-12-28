"""Check the installed boots' journals and all three serial traces for SIGILL.

Raw journal entries stay in the throwaway CI work directory. Only counters and
scope are reported. A missing or unreadable journal cannot pass the check.
"""
import json
from pathlib import Path
import re
import subprocess

from update_fixture import require

JOURNAL=re.compile(r'/var/log/journal/[a-f0-9]{32}/(?:system|user-[0-9]+)(?:@[a-f0-9-]+)?\.journal')
ILLEGAL=re.compile(r'\b(?:invalid opcode|illegal instruction|SIGILL|status=4/ILL)\b',re.I)
PHASES=('live','installed','compat-hardware')


def signal_count(entry):
    msg=entry.get('MESSAGE','')
    if isinstance(msg,list):
        msg=bytes(msg).decode('utf-8','replace')
    if not isinstance(msg,str):
        msg=''
    return bool(ILLEGAL.search(msg) or str(entry.get('COREDUMP_SIGNAL',''))=='4'
                or (str(entry.get('EXIT_STATUS',''))=='4'
                    and str(entry.get('EXIT_CODE','')).casefold() in ('killed','dumped')))


def read_journal(path):
    data=subprocess.check_output(['journalctl','--file',str(path),'--no-pager','-o','json',
                                 '--output-fields=MESSAGE,_BOOT_ID,_TRANSPORT,COREDUMP_SIGNAL,EXIT_CODE,EXIT_STATUS'],
                                 timeout=60,stderr=subprocess.DEVNULL)
    boots=set()
    count=0
    entries=0
    for raw in data.splitlines():
        entry=json.loads(raw)
        boot=entry.get('_BOOT_ID','')
        if isinstance(boot,str) and re.fullmatch(r'[a-f0-9]{32}',boot):
            boots.add(boot)
        entries+=1
        count+=signal_count(entry)
    return boots,count,entries


def observe_signals(vm,g):
    output=vm.out/'compat-signals.json'
    evidence=dict(passed=False, installed_journal_boots=0, journal_entries=0,
                  journal_files=0, journal_illegal_instruction_events=0,
                  serial_illegal_instruction_events={}, serial_bytes={}, physical_hardware_tested=False,
                  scope='installed persistent journals and Live/installed/compat-hardware virtual serial traces')
    try:
        boots=set()
        paths=g.glob_expand('/var/log/journal/*/*.journal')
        scoped=[path for path in paths if JOURNAL.fullmatch(path)]
        require(0<len(scoped)<=24 and sum(g.filesize(path) for path in scoped)<=64*1024**2,
                'unexpected installed journal inventory')
        for index,path in enumerate(scoped):
            require(g.is_file(path) and not g.is_symlink(path) and 0<g.filesize(path)<32*1024**2,
                    'unexpected installed journal')
            dest=vm.work/f'cpu-journal-{index}.journal'
            require(not dest.exists(), 'journal copy collision')
            g.download(path,str(dest))
            try:
                observed,count,entries=read_journal(dest)
            finally:
                dest.unlink(missing_ok=True)
            boots.update(observed)
            evidence['journal_illegal_instruction_events']+=count
            evidence['journal_entries']+=entries
            evidence['journal_files']+=1
        evidence['installed_journal_boots']=len(boots)
        for phase in PHASES:
            path=vm.work/(phase+'.serial')
            require(path.is_file() and not path.is_symlink() and path.stat().st_size<8*1024**2
                    and (phase=='installed' or path.stat().st_size>0), 'missing or unexpected serial trace')
            # Installed GRUB deliberately uses the ordinary graphical console.
            # Empty first installed serial is expected; the persistent journal
            # above remains mandatory for both installed boots.
            evidence['serial_bytes'][phase]=path.stat().st_size
            evidence['serial_illegal_instruction_events'][phase]=len(ILLEGAL.findall(path.read_text(errors='replace')))
        evidence['passed']=(len(boots)>=2 and evidence['journal_entries']>0
                            and not evidence['journal_illegal_instruction_events']
                            and not any(evidence['serial_illegal_instruction_events'].values()))
    except (OSError,RuntimeError,ValueError,TypeError,subprocess.SubprocessError) as error:
        evidence['error_type']=type(error).__name__
    output.write_text(json.dumps(evidence,indent=2))
    return evidence['passed']
