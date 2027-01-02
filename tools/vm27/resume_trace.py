"""Only for a disposable guest after a normal, clean poweroff.

Append console diagnostics to this guest's GRUB arguments. Never archive
kernel logs, arguments, identities, screenshots of text terminals or disk images.
"""
from pathlib import Path
import json
import os
import re
from update_fixture import appliance, require
from run import signin, normal_power


def stage(vm,secret):
    assert os.environ.get('CI')=='true' and vm.resume_check and os.environ.get('MING_SLEEP_TRACE')=='console'
    out=vm.out
    vm.out=out/'trace-before'
    vm.out.mkdir()
    try:
        normal_power(vm,'shutdown')
    finally:
        vm.out=out
    with appliance(vm,False) as (g,_):
        slots=json.loads(g.read_file('/etc/ming-update/slots.json'))
        partition=g.findfs_uuid(slots['boot']['uuid'])
        require(partition in g.list_partitions() and g.vfs_type(partition)=='ext4','unexpected boot partition')
        g.mount(partition,'/boot')
        path='/boot/grub/grub.cfg'
        require(g.is_file(path) and g.realpath(path)==path,'missing private boot config')
        text=g.read_file(path)
        command=rb'(?m)^([ \t]*linux(?:efi)?[ \t]+[^\n]*vmlinuz[^\n]*)$'
        require(0<len(re.findall(command,text))<32 and b'console=ttyS0' not in text,'unrecognized kernel entry')
        # Limit variations to diagnostic measurements on this short-lived disk.
        variant=os.environ.get('SLEEP_VARIANT')
        extra={'standard':b'', 'single':b' maxcpus=1','timers':b' clocksource=acpi_pm',
               'restore_sci':b' acpi_sleep=sci_force_enable', 'ordering':b' acpi_sleep=old_ordering',
               'legacy_pc':b'', 'firmware':b' acpi_sleep=s3_bios'}[variant]
        traced=re.sub(command,lambda m:m.group(1)+
                      b' console=tty0 console=ttyS0,115200 systemd.show_status=yes loglevel=7 printk.time=1'+extra,text)
        g.write(path,traced)
        require(g.read_file(path)==traced,'diagnostic copy not written')
    vm.boot('installed')
    signin(vm,secret,False)


# Match fixed event classes only. Report no paths, identifiers, kernel addresses or command lines.
CLASSES = {
    'kernel_boot': r'Linux version [0-9]',
    's3_entry': r'PM: suspend entry|preparing to enter system sleep state S3',
    's3_exit': r'PM: suspend exit|ACPI: Waking up from system sleep state S3',
    'graphics': r'fbcon:|drm:|drm_kms|drm_atomic|bochs_|simpledrm|drm_helper|drm_fb',
    'input': r'xhci.*(?:failed|timeout|error)|usb.*(?:disconnect|error|fail)',
    'disk': r'(?:virtio_blk|I/O error|Buffer I/O|blk_mq|blk_update_request|failed to flush)',
    'filesystems': r'(?:Unmounting|Unmounted|unmount.*file system|Syncing filesystems|Detaching loop)',
    'timer': r'(?:clocksource: .*unstable|watchdog on CPU|tsc: Marking|timer.*stuck)',
    'hang': r'(?:watchdog: BUG|blocked for more|task .*hung|lockup|rcu.*stall|rcu_sched|scheduling while atomic)',
    'kernel_fault': r'Oops|BUG: |general protection fault|kernel panic|RIP: |Call Trace:|WARNING: CPU:|panic - not syncing',
    'halt': r'power down|reboot: Power down|powering off|power-off.target|System Power Off',
    'poweroff': r'poweroff\.service|systemd-shutdown|Powering off|shutting down\.',
    'system': r'(stop job is running|timed out|Stopping |Stopped |Failed to stop|start job is running)',
    'acpi': r'(ACPI[^\n]*(?:error|failure|warning|S5)|acpi_power_off|ACPI BIOS Error)',
    'device_stop': r'(device_shutdown|kernel_shutdown_prepare|__device_release_driver|do_group_exit|pci_device_shutdown)',
    'smp': r'(smp_call|smp_stop|native_stop|smp_send_stop|stop_other_cpus|native_machine|lapic_shutdown|acpi_processor|cpu_down)',
}


def summarize(vm):
    serial=(vm.work/'installed.serial').read_bytes()[-2048000:].decode(errors='replace')
    events=[]
    for line in serial.splitlines():
        for code,expr in CLASSES.items():
            if re.search(expr,line,re.I):
                if not events or events[-1]['event']!=code:
                    events.append({'event':code,'n':1})
                else:
                    events[-1]['n']+=1
    pos=serial.lower().rfind('suspend exit')
    end_at=max(serial.lower().rfind('systemd-shutdown'),serial.lower().rfind('power down'))
    after=serial[(pos if pos>=0 else max(0,end_at-700)):]
    # A private VM can report kernel component names on shutdown. Keep only
    # function names with an explicit kernel trace offset. No arguments,
    # pointers, unrelated log lines, machine identity or user data.
    functions=[]
    footer=serial[max(0,end_at-900):] if end_at>=0 else serial[-5000:]
    for match in re.finditer(r'\b([A-Za-z_][A-Za-z_0-9]{2,61})(?:[.]\w+)*[+]0x[0-9a-f]+/0x[0-9a-f]+',footer):
        name=match.group(1)
        if name not in functions:
            functions.append(name)
    reasons=[item for item in ('soft lockup','hard LOCKUP','kernel NULL pointer','Call Trace:',
        'general protection fault','NMI watchdog','RCU stall','stuck for','blocked for',
        'unable to handle','kernel BUG at','panic - not syncing','RIP:','irq','kworker',
        'invalid opcode','task:systemd-shutdow','CPUs failed to stop','async','ACPICA',
        'BUG: sleeping function','SMP','KVM','Power down','BIOS','efivars','reboot:','BUG: workqueue')
        if item.lower() in footer.lower()]
    # Only identifiers of known kernel subsystems. No arbitrary tokens.
    terms=['cpu_idle','idle_inject','async_synchronize','smp_call_function','on_each_cpu',
           'ata_port','__schedule','acpi_enter_sleep_state','machine_power_off','kvm_para',
           'kernel_power_off','x86_platform','reboot','shutting down','synchronization',
           'powering off','power down','systemd-shutdown','EXT4-fs','S5','irq','watchdog',
           'irq_work','clocksource','sched_clock','buffer i/o error','HID','xhci','virtio',
           'fbcon','bochs','xhci_hcd','timeout','reset','fail','ata_piix','poweroff',
           'stop job','rcu','nmi','pci_pm','syscore_shutdown','__x64_sys_reboot','__do_sys_reboot',
           'futex','wait_for_completion','drm','Tainted:','stuck','blocked','panic','BUG:']
    result={'trace':True,'classes':events[-45:],
            'wake_marker':pos>=0,'variant':os.environ.get('SLEEP_VARIANT'),
            'subsystems':functions[:56],'kernel_messages':reasons,'terms':[term for term in terms if term.lower() in after.lower()],
            'bytes_after_wake':len(after)}
    (vm.out/'resume-serial-summary.json').write_text(json.dumps(result,indent=2))
    print('Terminal markers',result,flush=True)
