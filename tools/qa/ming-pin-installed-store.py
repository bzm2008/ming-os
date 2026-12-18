#!/usr/bin/env python3
"""Only for a disposable QA home: append the installed Store's exact tile."""
import configparser,hashlib,json,pathlib,sys
d=pathlib.Path(sys.argv[1])
p=d/'installed-store.desktop'
cp=configparser.ConfigParser(interpolation=None,strict=True)
cp.read_string(p.read_text(encoding="utf-8"))
entry=cp["Desktop Entry"]
assert entry.get("Type")=="Application"
assert entry.get("Exec")=="/usr/local/bin/ming-store"
assert entry.get("Name")=="Ming 应用商店" and entry.get("Icon")=="ming-store"
assert not entry.getboolean("Hidden",fallback=False) and not entry.getboolean("NoDisplay",fallback=False)
dst="/usr/share/applications/ming-store.desktop"
layout_path=d/'prior-layout.json'
state=json.loads(layout_path.read_text()) if layout_path.exists() else dict(version=7,items=[])
assert state.get("version")==7 and isinstance(state.get("items"),list), "unknown installed layout version"
items=state["items"]
assert all(isinstance(i,dict) and i.get("id") for i in items), "invalid installed layout"
existing=[i for i in items if pathlib.Path(i.get("path") or "").name=="ming-store.desktop"]
assert len(existing)<=1, "refuse an ambiguous duplicate Store identity"
x,y=678,192
assert all(abs(int(i.get("x",-100))-x)>82 or abs(int(i.get("y",-100))-y)>96 for i in items if i not in existing), "pinned test tile collides"
item=dict(id="qa-pinned-ming-store",type="app",path=dst,name=entry["Name"],
    icon=entry["Icon"],basename="ming-store.desktop",pinned=True,x=x,y=y)
if existing:
    existing[0].update({k:v for k,v in item.items() if k!="id"})
else:
    items.append(item)
(d/'qa-layout.json').write_text(json.dumps(state,ensure_ascii=False)+"\n",encoding="utf-8")
print("QA_PINNED_STOCK_STORE_TILE",x,y,dst,hashlib.sha256(p.read_bytes()).hexdigest(),flush=True)
