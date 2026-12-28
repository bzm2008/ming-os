"""Independently verify the exported Ming 27 test media and four VM runs.

Python 3.11+ standard library only. Keep metrics.py next to this script.
Use --supplemental PATH to require all supplemental VM proofs.
"""
import argparse
import hashlib
import json
import math
import re
import runpy
import struct
from pathlib import Path

# The system monitor also has a metrics module. Load only the sibling shipped
# in this evidence pack, including when the verifier is embedded in tests.
evaluate_idle=runpy.run_path(str(Path(__file__).with_name("metrics.py")))["report"]

TARGETS = set("care monitor backup migrate reader share ime calculator checksum updates compat "
              "feedback mediaassist notes calendar photos video archive print".split())


def unique_object(pairs):
    result=dict(pairs)
    if len(result)!=len(pairs):
        raise ValueError("duplicate JSON field in test record")
    return result


def read(path):
    return json.loads(path.read_text(encoding="utf-8"),object_pairs_hook=unique_object)


def require(condition, message):
    if not condition:
        raise ValueError(str(message))


def picture(folder, name):
    path=folder/(name+".png")
    with path.open("rb") as stream:
        header=stream.read(24)
    require(header.startswith(b"\x89PNG\r\n\x1a\n") and header[12:16]==b'IHDR'
            and struct.unpack(">II",header[16:])==(1280,800) and path.stat().st_size>10000,path)


def check_boot(folder, name, firmware, memory, iso=None, network="none"):
    path = folder / (name + "-media.json")
    media = read(path)
    expected = [{"name": "disposable.qcow2", "type": "qcow2", "readonly": False}]
    if iso:
        expected.append({"name": iso.name, "type": "raw", "readonly": True})
    require(media["phase"] == name and media["firmware"] == firmware
            and media["network"] == network and media["memory_mib"] == memory
            and sorted(media["drives"], key=lambda item: item["name"]) == expected, path)


def check_action(folder, action, previous):
    reason = {"reboot": "guest-reset", "shutdown": "guest-shutdown"}[action]
    events = read(folder / (action + "-events.json"))
    stamps=[int(e["timestamp"]["seconds"])*1000000+int(e["timestamp"]["microseconds"])
            for e in events if e["event"] in ("SHUTDOWN","RESET")
            and e["data"].get("guest") is True and e["data"].get("reason")==reason]
    require(len(events)==len(stamps)==1 and stamps[0]>previous,
            f"{folder}: missing or repeated {reason}")
    timing = read(folder / (action + "-timing.json"))
    seconds = timing["seconds"]
    require(timing["action"] == action and type(seconds) in (int,float)
            and math.isfinite(seconds) and 0 < seconds <= 175
            and timing["slow"] is (seconds > 10), f"{folder}: bad timing")
    if timing["slow"]:
        require((folder/(action+"-slow.json")).is_file(),"missing stop diagnostics")
    return seconds,max(stamps)


def verify_media(media):
    receipt = read(media / "build.json")
    version=receipt["version"]
    require(version in {"27.0.0-beta.2","27.0.0-beta.3","27.0.0-rc.1","27.0.0-rc.2","27.0.0-rc.3"}, "unsupported lab version")
    channel=version.split("-")[1].replace(".", "")
    iso = media/f"ming-os-{version}-amd64.iso"
    with iso.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if version == '27.0.0-rc.3':
        guard=runpy.run_path(str(Path(__file__).with_name('candidate_identity.py')))
        require(guard['match'](receipt,receipt['source_commit']), "bad candidate identity")
        guard['verify_profile'](media,receipt)
    else:
        require(receipt["profile"] == "vm-test" and receipt["release_eligible"] is False,
                "old media is lab-only")
    require(receipt["iso_sha256"] == digest
            and receipt["iso_size"] == iso.stat().st_size and receipt["architecture"]=="amd64"
            and re.fullmatch("[0-9a-f]{40}",receipt["source_commit"])
            and re.fullmatch("2700-"+channel+"-"+receipt["source_commit"][:12]+r"-[0-9]{8}T[0-9]{6}Z",
                             receipt["build_id"]), "media identity")
    require((media / "SHA256SUMS").read_text().split() == [digest, iso.name], "checksum file")
    package = read(media / "package-check.json")
    require(package["removed"] and package["installed"]["installed"] and
            package["store_operations"] == ["succeeded"] * 3 and not package["index_refresh"]
            and package["target"]=="git="+package["installed"]["version"]
            and package["source"]=="squashfs" and package["launch"].startswith("git version "),
            "package transaction or launcher refresh failed")
    audit = read(media/"audit.json")
    require(audit["ok"] and not any(audit["rootfs"][k] for k in ("errors","packages","sessions")),
            "desktop audit")
    boot = (media/"boot.txt").read_text()
    for firmware in ("BIOS","UEFI"):
        require(re.search(r"El Torito boot img .+\b"+firmware+r"\s+y\s+none",boot),firmware)
    packages={line.split()[0].split(':')[0] for line in (media/'packages.txt').read_text().splitlines()}
    missing={"ming-recorder","ming-calculator","ming-tea","ming-checksum","ming-papyrus-workbench",
             "ming-search","ming-updates","ming-care","ming-backup","ming-reader","ming-share",
             "ming-tools","ming-media-assist","firefox-esr","network-manager","lightdm","clamav"}-packages
    require(not missing, "missing application: "+repr(sorted(missing)))
    require(not any(re.match("^(?:xfce4|xfwm4|xfdesktop4|thunar|plank|libxfce|libxfconf)",name)
                    for name in packages),"unexpected desktop package")
    if (media/'index-check.json').exists():
        metadata=read(media/'index-check.json')
        require(metadata['scope']=='unpacked-squashfs' and metadata['installed']>0
                and metadata['security_candidates']==0 and not any(r['security'] for r in metadata['upgradable']),
                'pending security candidate')
        require(set(metadata['indexes'])=={'trixie','trixie-updates','trixie-security'},'Debian metadata')
        for name,record in metadata['indexes'].items():
            require(record['verified'] is True and record['date']<=metadata['checked_at']+600
                    and (name=='trixie' or record['valid_until']>metadata['checked_at'])
                    and re.fullmatch('[a-f0-9]{64}',record['sha256']), name+' metadata')
    if (media/'verified.json').exists():
        inventory=read(media/'verified.json')
        require(inventory['receipt']==receipt and len(inventory['files'])>=180 and
                all(path in inventory['files'] for path in inventory['source_paths']), 'ISO inventory')
        repo=read(media/'image-repository.json')
        if version in ('27.0.0-rc.2','27.0.0-rc.3'):
            require(len(repo)==13 and 'ming-music' in repo, 'missing music or changed package count')
        else:
            require(len(repo)==12,'independent package count')
        for name,d in repo.items():
            entry=inventory['files']['usr/share/ming-os/packages/'+d['file']]
            require(entry['size']==d['size'] and entry['sha256']==d['sha256'],name)
            require(name in packages and d["file"]==f"{name}_{d['version']}_all.deb"
                    and re.fullmatch("[a-f0-9]{64}",d["sha256"]),name+" package identity")
    return receipt,iso,package


def check_timing(folder):
    data=read(folder/"window-timing.json")
    require(set(data)=={"files","settings"},"missing cold window observations")
    for name,d in data.items():
        points=d["observations"]
        require(points and points[0][0]==0 and d["initial_delta"]>=12
                and abs(d["tolerance"]-min(3.5,d["initial_delta"]*.1))<.001,name)
        require(all(type(t) is int and math.isfinite(x) and 0<=x<=255 for t,x in points)
                and all(a[0]<b[0] for a,b in zip(points,points[1:])),name)
        ready=next((a[0] for a,b in zip(points[1:],points[2:]) if
                    max(a[1],b[1]) <= d["tolerance"]+.0001),None)
        require(ready and ready==d["earliest_stable_ms"] and d["within_2s"] is (ready<=2000),name)
    return {name:d["earliest_stable_ms"] for name,d in data.items()}


def verify(media, evidence, supplemental=None):
    receipt,iso,package=verify_media(media)
    result={"build":receipt,"package":package,"power_seconds":{},"machines":{}}
    tls = {}
    require_tls = receipt['version'] == '27.0.0-rc.3' and read(media / "profile.json").get(
        "default_tls_pair_embedded") is False
    for firmware in ("bios","uefi"):
        for memory in (2048,4096):
            group=firmware+"-"+str(memory)
            folder=evidence/("ming27-vm-"+group)
            require(read(folder/"build.json")==receipt and (folder/"passed.txt").is_file(),group)
            pairs=20 if memory==4096 else 1
            require(read(folder/"cycles.json")=={"pairs":pairs,"boots":pairs*2},group)
            require(not list(folder.rglob("*-slow.json")),group+" slow power transitions")
            for name in ("live","layout","summary","finished","greeter","welcome","desktop","files",
                         "store","settings","tea","recorder","papyrus","search","menu","tasks",
                         "greeter-again","desktop-again","reboot-confirmation","shutdown-confirmation"):
                picture(folder,name)
            slots=read(folder/"slot-rehearsal.json")
            require(slots["build_id"]==receipt["build_id"] and slots["distinct_filesystems"]==4 and
                    slots["decisions"]==dict(simulated=True,healthy="confirmed",failed="rollback_required",
                                             fallback="rolled_back",mismatched_build_rejected=True),"slot rehearsal")
            check_boot(folder,"live",firmware,memory,iso)
            check_boot(folder,"installed",firmware,memory)
            check_boot(folder,"restarted",firmware,memory)
            require(read(folder/"shortcut-counts.json")["errors"]==[],group+" unhandled errors")
            apps=read(folder/"app-launch.json")
            require(set(apps)==TARGETS and not list(folder.glob("shortcut-retry*")),group+" launcher")
            for key,item in apps.items():
                require(item["seen"] is True and item["trigger"]=="shortcut" and item["attempts"]==1
                        and 0<item["observed_after_seconds"]<30,key)
                picture(folder,"app-"+key)
            if receipt["version"] == "27.0.0-rc.3":
                require(read(folder/"external-sampler.json")==dict(phase="after-initial-reboot",
                        included_in_iso=False,build_id=receipt["build_id"],first_install_instrumented=False),
                        "missing isolated sampler provenance")
            if require_tls:
                report = read(folder / "installed-tls.json")
                require(report["locked_permissions"] is True and report["private_key_read"] is False
                        and re.fullmatch("[a-f0-9]{64}", report["public_key_sha256"]), group+" TLS")
                tls[group] = report["public_key_sha256"]
                cleanup=read(folder / "boot-cleanup.json")
                require(cleanup==dict(beta_scratch_removed=True, adjacent_controls_preserved=2,
                        build_id=receipt["build_id"], synthetic_files=True),group+" staging boundary")
            sample=read(folder/"idle-metrics.json")
            require(evaluate_idle(json.dumps(sample["counters"]).encode(),memory)==sample,group+" idle")
            result["machines"][group]={"pairs":pairs,"idle":sample,"extended_apps":sorted(apps),
                                       "window_ms":check_timing(folder)}
            previous=0
            for i in range(1,pairs+1):
                for action in ("reboot","shutdown"):
                    current=folder
                    if i>1:
                        label=f"cycle-{i:02d}-{action}"
                        current=folder/label
                        check_boot(current,label,firmware,memory)
                        if i==pairs:
                            picture(current,action+"-confirmation")
                    seconds,previous=check_action(current,action,previous)
                    result["power_seconds"].setdefault(group+"_"+action,[]).append(seconds)
    if require_tls:
        require(len(set(tls.values())) == len(tls) == 4, "reused default identity across fresh installs")
        result['first_boot_public_keys'] = tls
        result['boot_scratch_controls'] = dict(machines=len(tls),beta_reclaimed=True,neighbors_per_vm=2)
    if supplemental is not None:
        require(all((media/name).is_file() for name in
                    ("verified.json","archive-proof.json","image-repository.json","index-check.json")),
                "missing final image evidence")
        archive=read(media/"archive-proof.json")
        require(archive["source_commit"]==receipt["source_commit"]
                and archive["name"]==("ming27-beta-" if receipt["version"]=="27.0.0-rc.3" else "ming27-test-")+receipt["source_commit"]
                and archive["size"]>receipt["iso_size"]
                and re.fullmatch("[a-f0-9]{64}",archive["sha256"]),"archive identity")
        inventory=read(media/"verified.json")
        require(len(inventory["source_paths"])>=150 and len(inventory["files"])>=200,
                "incomplete final image inventory")
        for index in read(media/"index-check.json")["indexes"].values():
            require(inventory["files"]["var/lib/apt/lists/"+index["filename"]]["sha256"]==index["sha256"],
                    "index from different root image")
        result["specialized"]=verify_extras(supplemental,receipt,iso)
    return result


def verify_extras(base,receipt,iso):
    for name in ("usb","network","legacy","wifi","application","interaction","input","storage"):
        require(read(base/name/"build.json")==receipt, name+" ISO mismatch")
    usb=base/"usb"
    details=read(usb/"usb.json")
    status=(usb/"gui-passed.txt").read_text()
    require(details["readonly"] is True and re.fullmatch("[a-f0-9]{64}",details["sha256"])
            and "Package: mingcheck" in status and "Version: 1.0" in status
            and "Status: install ok installed" in status,"local DEB")
    for name in ("usb-folder","usb-review","usb-auth"):
        picture(usb,name)
    net=base/"network"
    check_boot(net,"live","bios",4096,iso)
    check_boot(net,"installed","bios",4096,network="user-nat")
    download=read(net/"network-install.json")
    require(download["package"]=="filezilla" and download["build_id"]==receipt["build_id"]
            and download["version"] and download["store"]=="ming-store"
            and all(download[k] is True for k in ("installed","launcher","launch_observed")),"online APT")
    for name in ("online-detail","online-plan","online-auth","online-install","online-app"):
        picture(net,name)
    require(any(e["data"].get("guest") and e["data"].get("reason")=="guest-shutdown"
                for e in read(net/"shutdown-events.json")),"network guest shutdown")
    old=base/"legacy"
    require((old/"legacy.sha256").read_text().split()[0]==
            "b81e2ffc02336b297a2a470df57dfd4f315a985325ee6ebaf645c51ac78c629c","Preview baseline")
    require(read(old/"stage-markers.json")==["fixture","stage","receipt","staged"]
            and (old/"passed.txt").is_file(),"upgrade staging")
    document=None
    transactions=[]
    for name,state,default,once in (
            ("pending","pending",None,"B"), ("rollback-requested","rollback_required","A","A"),
            ("rollback-complete","rolled_back","A",None), ("confirmed","confirmed","B",None)):
        row=read(old/(name+".json"))
        digest=row["document_sha256"]
        require(row["state"]==state and row["build"]==receipt["build_id"]
                and (not default or row["default"]==default) and row["next"]==once
                and re.fullmatch("[0-9a-f]{64}",digest) and (not document or digest==document), name)
        document=digest
        transactions.append(row)
    for name in ("old-finished","old-session","recovered-preview","upgrade-login","upgrade-desktop"):
        picture(old,name)
    require(read(old/"persisted.json")==transactions[-1], "rollback or unconfirmed second boot")
    check_boot(old,"confirmed-return","uefi",4096)
    picture(old,"confirmed-desktop")
    previous=0
    for action in ("reboot","shutdown"):
        seconds,previous=check_action(old,action,previous)
        require(seconds<=10,"upgraded desktop exceeded the power budget")
    stages=read(old/"readiness.json")
    require(any(r["transaction"]=="confirmed" and all(r[k] for k in ("display_manager","listed",
                "session","wm","shell","files","network_manager","migrated")) for r in stages),
            "missing desktop health confirmation")
    result={"usb":details,"network":download,"legacy":transactions}
    for directory,filename in (("wifi","wifi-proof.json"),("application","update-proof.json")):
        path=base/directory
        require(read(path/"build.json")==receipt,directory+" digest")
        proof=read(path/filename)
        require((path/"passed.txt").is_file(),directory+" incomplete")
        if directory=="wifi":
            check_boot(path,"wifi-local","bios",4096)
            require(proof["build_id"]==receipt["build_id"] and proof["qemu_nic"]=="none" and
                    proof["events"]==["password_prompt_presented","connect_started","connected"] and
                    proof["security"]=="WPA2" and proof["driver"]=="mac80211_hwsim" and
                    proof["radios"]==2 and proof["ap_authorized"] and proof["station_associated"]
                    and proof["nm_state"]==100 and proof["prompt_visible"] and proof["connected_label"],
                    "Wi-Fi readback")
            picture(path,"wifi-prompt")
        else:
            check_boot(path,"update-check","bios",4096,network="restricted")
            before=proof["before"]
            after=proof["after"]
            require(proof["source"]=="signed-local-file" and before["build_id"]==receipt["build_id"]
                    and before["installed"]=="0.1.0" and after["installed"]==before["candidate"]=="0.1.0+lab1"
                    and before["package"]=="ming-checksum" and after["apt_transaction"] and
                    after["history"]=="ok" and proof["badge_cleared"] and not after["restart_required"]
                    and after["count"]==0,"application readback")
            picture(path,"update-popover")
        result[directory]=proof
    sessions=base/'interaction'
    if sessions.is_dir():
        require(read(sessions/'build.json')==receipt and (sessions/'passed.txt').is_file(),'desktop identity')
        check_boot(sessions,'live','bios',4096,iso)
        check_boot(sessions,'installed','bios',4096)
        check_boot(sessions,'restarted','bios',4096)
        records=read(sessions/'interaction-stages.json')
        require([r['stage'] for r in records]==['desktop','group-launched-files','first-unlock','group-persisted',
                'fullscreen-complete','unlock-complete','passed'], 'desktop interactions incomplete')
        require(records[3]['folder_delta']<3 and records[3]['cover_delta']<6,'folder persistence')
        fullscreen=records[4]
        require(set(fullscreen['dock_pixels']) == {'windowed','fullscreen','overlay','dismissed',
                'edge','auto-hidden','restored'}, 'missing desktop edge checks')
        require(len(fullscreen['page_deltas']) == 4 and max(fullscreen['page_deltas']) < 1.5,
                'fullscreen content moved')
        require(300<=fullscreen['edge_seen_ms']<5500 and 800<=fullscreen['auto_hidden_ms']<6500,
                'unconfirmed hover or idle detection')
        for name,values in fullscreen['dock_pixels'].items():
            if name in ('fullscreen','dismissed','auto-hidden'):
                require(max(values)<24,'unexpected Dock in fullscreen')
            else:
                require(all(value>lower for value,lower in zip(values,[160,75,95])),name+' Dock missing')
        last=0
        for suffix in ('first-shutdown','final-shutdown'):
            events=read(sessions/('interaction-'+suffix+'-events.json'))
            event=next(e for e in events if e['data'].get('guest') is True and e['data']['reason']=='guest-shutdown')
            require(event['timestamp']['seconds']>last,suffix)
            last=event['timestamp']['seconds']
        for name in ('group','expanded','files','reopened','persisted','fullscreen','overlay',
                     'dismissed','edge','auto-hidden','restored','minimized','first-locked','first-unlocked','locked','unlocked'):
            picture(sessions,'interaction-'+name)
        result['interactions']=records
    for memory in (2048,4096):
        path=base/('light-'+str(memory))
        require(read(path/'build.json')==receipt and (path/'passed.txt').is_file(),path)
        for phase in ('live','installed','restarted'):
            check_boot(path,phase,'bios',memory,iso if phase=='live' else None)
        proof=read(path/'light-proof.json')
        require(proof['enabled'] is True and read(path/'light-settings.json')=={'enabled':True}
                and 0<=proof['normal_icon_pixels']<350 and proof['after_icon_pixels']>1200
                and proof['cold_icon_pixels']>1200 and proof['toggle_delta']>1,'lightweight mode')
        sample=read(path/'idle-metrics.json')
        require(evaluate_idle(json.dumps(sample["counters"]).encode(),memory)==sample,path)
        for name in ('normal-tasks','light-off','light-on','light-tasks','light-cold-tasks'):
            picture(path,name)
        prev=0
        for action in ('reboot','shutdown'):
            seconds,prev=check_action(path,action,prev)
            require(seconds<=10,'lightweight power budget')
        result[path.name]={'idle':sample,'proof':proof}
    for name in ("input","storage"):
        path=base/name
        require((path/"passed.txt").is_file(),name)
        check_boot(path,"live","bios",4096,iso)
        check_boot(path,"installed","bios",4096)
        seconds,_=check_action(path,"shutdown",0)
        require(seconds<=10,name+" power budget")
    path=base/"input"
    proof=read(path/"input-proof.json")
    require(proof==dict(offline=True,shortcut=True,typed="wangluo",converted="网络",
                        opened="network",method="ctrl+space"),"Chinese input readback")
    for name in ("search","candidates","result","settings"):
        picture(path,"input-"+name)
    result["pinyin"]=proof
    result["volumes"]=volume_receipts(base/"storage")
    if (base/"defer").is_dir():
        result["defer"]=verify_defer(base/"defer",receipt,iso)
    if (base/"player").is_dir():
        result["installed_playback"]=verify_playback(base/"player",receipt,iso)
    if (base/"boot-tree").is_dir():
        result["experimental_boot"]=verify_boot_tree(base/"boot-tree",receipt)
    return result


def verify_defer(path,receipt,iso):
    require(read(path/"build.json")==receipt and (path/"passed.txt").is_file(),"defer identity")
    for name in ("live","installed","update-check","deferred"):
        check_boot(path,name,"bios",4096,iso if name=="live" else None,
                   "restricted" if name=="update-check" else "none")
    data=read(path/"snooze-proof.json")
    first,second=data["before"],data["after"]
    require(abs(data["requested_seconds"]-14400)<=3
            and first["deadline"]-first["written"]==data["requested_seconds"]
            and first["installed"]==second["installed"]=="0.1.0"
            and first["pending"]==second["pending"]=="0.1.0+lab1"
            and first["deadline"]==second["deadline"]
            and data["observed_seconds"]>=180 and data["observations"]>=30
            and data["reminder_absent_after_login"] is True, "inconsistent deferral")
    for shot in ("update-badge","update-options","update-cleared","update-postponed"):
        picture(path,shot)
    previous=0
    for folder in (path/"before-update",path/"after-snooze",path):
        seconds,previous=check_action(folder,"shutdown",previous)
        require(seconds<=10,"defer session shutdown")
    return data


def verify_playback(base,receipt,iso):
    # A service limitation or missing player is an explicit failed channel
    # observation. Never count the synthetic fixture as a live result.
    observations={}
    for name in ("cctv1","cctv13"):
        path=base/name
        require(read(path/"build.json")==receipt,name+" playback identity")
        check_boot(path,"live","bios",4096,iso)
        check_boot(path,"installed","bios",4096)
        check_boot(path,"playing","bios",4096,network="user-nat")
        result=read(path/"media.json")
        require(result["ruoheng_active"] is True and result["policy_present"] is True
                and result["fixture"]["status"]=="passed", name+" installed playback baseline")
        record=result[name]
        passed=record["status"]=="passed"
        require(result["passed"] is passed and (path/"passed.txt").exists() is passed,
                name+" invalid live status")
        if passed:
            require(record["live_timeline"] is True and record["audio_track"] is True
                    and record["elapsed_s"]>=1800 and record["progress_s"]>=1800
                    and record["samples"]>0 and record["output_samples"]>=.95*record["samples"]
                    and record["progressing_samples"]>=.95*record["samples"]
                    and record["frames"]-record["dropped"]>=18000
                    and 0<=record["dropped"]<record["frames"]*.1,name+" incomplete live evidence")
        observations[name]=dict(passed=passed,observation=record)
    return observations


def verify_boot_tree(base,receipt):
    # Distinguish the original ISO from the separate read-only lab medium.
    # These receipts confirm a live boot, not production bootloader support.
    bundle=base/"boot-bundle"
    records=base/"tree-observation"
    data=read(bundle/"compose.json")
    independent=read(base/"original-roots.json")
    boots=read(records/"observations.json")
    sums={row.split()[1]:row.split()[0] for row in (bundle/"SHA256SUMS").read_text().splitlines()}
    require(data["scope"]=="full-root" and data["repo_mode"]=="bare" and
            all(data["verified"][k] is True for k in ("signatures","fsck","checkouts","parent"))
            and data["beta"]["parent"]==data["alpha"]["commit"] and data["shared_regular_paths"]>0,
            "invalid deployment pair")
    require((records/"passed.txt").is_file() and boots["mode"]=="isolated-direct-kernel-squashfs"
            and not any(boots[k] for k in ("same_physical_install","persistent_home","native_ostree_admin",
                                           "iso_replaced"))
            and sums["trees.iso"]==boots["transport_sha256"]!=receipt["iso_sha256"]
            and len(boots["starts"])==3,"invalid experimental medium")
    pinned={"alpha":"ff474c230333b429d7b7cf0e692c0fef7691067ac17287bf87673eb8da2dd27a",
            "beta":receipt["iso_sha256"]}
    for row,(phase,label) in zip(boots["starts"],(("first","alpha"),("upgrade","beta"),("return","alpha"))):
        root=data[label]
        reference=independent[label]
        markers=(bundle/(label+"-root.sha256")).read_text().splitlines()
        require(root["signature_verified"] is True and root["checkout_verified"] is True
                and root["identity"]["iso_sha256"]==pinned[label]==row["iso_sha256"]==reference["iso_sha256"]
                and sums[label+"-kernel"]==reference["kernel"] and row["root_sha256"]==reference["root_sha256"]
                and [row["root_sha256"][k] for k in ("etc/ming-os-build.json","usr/bin/ming-wm",
                                                     "usr/local/bin/ming-files")]==markers,phase+" root mismatch")
        require(row["phase"]==phase and row["deployment"]==label and row["commit"]==root["commit"]
                and row["files_opened"] is True and row["disks"]==1 and row["readonly"] is True
                and row["network"] is False and 0<row["boot_to_live_observed_seconds"]<120,
                phase+" incomplete boot")
        for suffix in ("live","desktop","files"):
            picture(records,phase+"-"+suffix)
    require(boots["starts"][0]["root_sha256"]!=boots["starts"][1]["root_sha256"]
            and boots["starts"][0]["root_sha256"]==boots["starts"][2]["root_sha256"],
            "deployment did not change and return")
    return dict(observations=boots,shared_regular_paths=data["shared_regular_paths"],disk=data["disk"])


def volume_receipts(path):
    expected=hashlib.sha256(bytes(range(256))*8192+b"ming-qa-storage").hexdigest()
    result={}
    for label,additional,required in (
            ("joined",["data.raw","usb.raw"],["usb_rejected","duplicate_rejected",
                "cross_device","kept_both","pending_after_exit"]),
            ("absent",[],["offline_rejected","pending_preserved"]),
            ("returned",["data.raw"],["uuid_rejoined","recovery_verified","leave_preserved"])):
        name="storage-"+label
        boot=read(path/(name+"-media.json"))
        disks=[dict(name="disposable.qcow2",readonly=False,type="qcow2")]
        disks.extend(dict(name=n,readonly=False,type="raw") for n in additional)
        require(boot==dict(phase=name,firmware="bios",memory_mib=4096,network="none",drives=disks),
                label+" disk topology")
        row=read(path/(name+".json"))
        require(row["phase"]==label and row["passed"] is True and row["source_sha256"]==expected
                and row["capacity_unique"] is True and all(row[k] is True for k in required)
                and row["eligible"]==(2 if additional else 1) and row["offline"]==(0 if additional else 1),
                label+" volume checks")
        if additional:
            require(row["copy_sha256"]==expected,label+" cross-volume copy")
        result[label]=row
    require(result["joined"]["migrated_files"]==result["joined"]["backup_files"]==1 and
            result["returned"]["restored_files"]==1 and result["returned"]["restored_sha256"]==expected,
            "incomplete backup and recovery")
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("media",type=Path)
    parser.add_argument("evidence",type=Path)
    parser.add_argument("--supplemental",type=Path)
    args=parser.parse_args()
    print(json.dumps(verify(args.media,args.evidence,args.supplemental),indent=2))
