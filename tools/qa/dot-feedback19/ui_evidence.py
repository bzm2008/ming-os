"""Strict visible synthetic-UI evidence helpers. Never guess a click target."""
from collections import defaultdict
import re
from PIL import Image, ImageChops

FORMATS=('docx','xlsx','pptx')
TEXT={'docx':'新建 Word 文档','xlsx':'新建 Excel 表格','pptx':'新建 PowerPoint 演示文稿'}

def norm(value):
    return re.sub(r'[^\w]|_', '', value.casefold())

def menu_frame(before, shown):
    """Bound a new popup from changed SCREEN pixels, not GTK-local coordinates.

    The fixture uses 1280x800 and a single popup after a real right click.
    Tiny pointer/time/Dock changes are ignored. A large scene change, multiple
    plausible popups or no popup fails closed rather than guessing a target.
    """
    a=Image.open(before).convert('RGB') if not isinstance(before,Image.Image) else before.convert('RGB')
    b=Image.open(shown).convert('RGB') if not isinstance(shown,Image.Image) else shown.convert('RGB')
    if a.size!=b.size or a.size!=(1280,800):return None
    step=4; W,H=a.size; dw,dh=W//step,H//step
    # Screen-space difference mask; BOX downscaling filters thin strokes and
    # tiny focus/cursor flicker while preserving a solid menu/background layer.
    diff=ImageChops.difference(a,b).convert('L').resize((dw,dh),Image.Resampling.BOX)
    pixels=diff.load()
    hot={(x,y) for y in range(dh) for x in range(dw) if pixels[x,y]>=12}
    if len(hot)>dw*dh*.37:return None
    regions=[]
    while hot:
        x,y=hot.pop();todo=[(x,y)]; minx=maxx=x;miny=maxy=y;count=0
        while todo:
            x,y=todo.pop();count+=1;minx=min(minx,x);maxx=max(maxx,x);miny=min(miny,y);maxy=max(maxy,y)
            for dy in range(-2,3):
                for dx in range(-2,3):
                    if not (dx or dy): continue
                    q=(x+dx,y+dy)
                    if q in hot:hot.remove(q);todo.append(q)
        width=(maxx-minx+1)*step;height=(maxy-miny+1)*step
        if 120<=width<=370 and 120<=height<=450 and count>=380 and count/((maxx-minx+1)*(maxy-miny+1))>=.27:
            regions.append((max(0,minx*step-7),max(0,miny*step-7),min(W,(maxx+1)*step+7),min(H,(maxy+1)*step+7)))
    return regions[0] if len(regions)==1 else None

def tsv_lines(raw,scale=1,offset=(0,0)):
    lines=defaultdict(list)
    for row in raw.splitlines()[1:]:
        f=row.split('\t')
        if len(f)!=12 or f[0]!='5' or not f[11].strip():continue
        try:x,y,w,h=map(int,f[6:10]);confidence=float(f[10])
        except (ValueError,TypeError):continue
        if w<=0 or h<=0 or confidence<0:continue
        key=tuple(f[1:5]); lines[key].append((x,y,w,h,f[11]))
    ret=[]
    for words in lines.values():
        words.sort(key=lambda x:x[0]); s=' '.join(q[4] for q in words)
        x=min(q[0] for q in words); y=min(q[1] for q in words)
        right=max(q[0]+q[2] for q in words); bottom=max(q[1]+q[3] for q in words)
        ret.append((norm(s),(offset[0]+x//scale,offset[1]+y//scale,offset[0]+(right+scale-1)//scale,offset[1]+(bottom+scale-1)//scale)))
    return ret

def visible_menu_target(kind, frame, lines, semantic_points):
    """One exact selected accessible control and three exact visible format rows.

    AT-SPI's screen origin may actually be popup-relative. Preserve its raw
    point for witness; do not click it unless independently visually grounded.
    """
    if kind not in FORMATS or not frame or len(semantic_points)!=1:return None
    x,y,right,bottom=frame
    if not (0<=x<right<=1280 and 0<=y<bottom<=800):return None
    found={}
    for label in FORMATS:
        hits=[r for t,r in lines if t==norm(TEXT[label]) and x<=r[0]<r[2]<=right and y<=r[1]<r[3]<=bottom]
        if len(hits)!=1:return None
        found[label]=hits[0]
    ys=[(found[k][1]+found[k][3])//2 for k in FORMATS]
    if not all(22<=b-a<=70 for a,b in zip(ys,ys[1:])):return None
    # All three rows really belong to the same visible popover column.
    if max(found[k][0] for k in FORMATS)-min(found[k][0] for k in FORMATS)>65:return None
    hit=found[kind];point=((hit[0]+hit[2])//2,(hit[1]+hit[3])//2)
    raw=tuple(semantic_points[0]);
    return {'frame':list(frame),'point':list(point),'visible_row':list(hit),'semantic_point':list(raw),'method':'atspi-unique+screen-popup-ocr','raw_atspi_inside_row':hit[0]<=raw[0]<=hit[2] and hit[1]<=raw[1]<=hit[3]}


def dual_menu_target(kind,frame,primary,second,semantic):
    if (not isinstance(semantic,list) or len(semantic)!=1 or type(semantic[0]) is not dict or
        semantic[0].get('name')!=TEXT.get(kind) or type(semantic[0].get('point')) is not list or
        len(semantic[0]['point'])!=2 or not all(type(x) is int for x in semantic[0]['point'])):return None
    points=[semantic[0]['point']]
    a=visible_menu_target(kind,frame,primary,points);b=visible_menu_target(kind,frame,second,points)
    if not a or not b or max(abs(x-y) for x,y in zip(a['point'],b['point']))>4:return None
    a['semantic_name']=semantic[0]['name'];a['second_point']=b['point'];a['second_row']=b['visible_row']
    return a

def stable_menu(before,opened,confirm,frame):
    f=menu_frame(before,confirm)
    if not f or not frame or max(abs(a-b) for a,b in zip(f,frame))>7:return False
    a=Image.open(opened).convert('L').crop(frame);b=Image.open(confirm).convert('L').crop(frame)
    # Same actual popup frame immediately before physical click. A moved menu,
    # closed popup, or changed row can't reuse stale coordinates.
    d=ImageChops.difference(a,b).histogram();return sum(d[13:])/(a.width*a.height)<.025

def menu_ocr(image,frame,run):
    """Same fixed 7%/2.5% inner-screen-frame crop independently replayed on old actual PNGs."""
    import io
    im=Image.open(image).convert('L').crop(frame);dx=round(im.width*.07);dy=round(im.height*.025)
    im=im.crop((dx,dy,im.width-dx,im.height-dy));answers=[]
    for scale in (1,2):
        resized=im.resize((im.width*scale,im.height*scale),Image.Resampling.BICUBIC)
        b=io.BytesIO();resized.save(b,format='PNG')
        raw=run(b.getvalue(),6)
        answers.append(tsv_lines(raw,scale,(frame[0]+dx,frame[1]+dy)))
    return answers


def papyrus_copy_record(home,root,previous,source,digest,uid):
    """Read only the new synthetic Papyrus original/working-copy pair.

    Both bytes, owner, modes and distinct inodes must agree with the exact
    input. A stale UUID, arbitrary path, symlink or changed original fails.
    """
    import hashlib,json,stat
    from pathlib import Path
    home,root,source=map(Path,(home,root,source))
    def h(path):return hashlib.sha256(path.read_bytes()).hexdigest()
    try:
        if not root.is_dir() or root.resolve()!=root or not root.is_relative_to(home) or root.stat().st_uid!=uid or root.stat().st_mode&0o022:return None
        if source.resolve()!=source or source.stat().st_uid!=uid or h(source)!=digest:return None
        folders=[p for p in root.iterdir() if re.fullmatch('[0-9a-f]{32}',p.name) and p.name not in previous]
        if len(folders)!=1:return None
        folder=folders[0];st=folder.lstat()
        if not stat.S_ISDIR(st.st_mode) or folder.resolve()!=folder or st.st_uid!=uid or st.st_mode&0o022:return None
        record=folder/'record.json';backup=folder/'original.docx';work=folder/(source.stem+' · 副本.docx')
        files=[record,backup,work];infos=[x.lstat() for x in files]
        if any(not stat.S_ISREG(i.st_mode) or i.st_uid!=uid or i.st_nlink!=1 or x.resolve()!=x or i.st_mode&0o022 for x,i in zip(files,infos)):return None
        if infos[0].st_size>2048 or stat.S_IMODE(infos[1].st_mode)!=0o400 or stat.S_IMODE(infos[2].st_mode)!=0o600:return None
        if json.loads(record.read_text(encoding='utf-8'))!=[work.name,digest] or h(backup)!=digest or h(work)!=digest:return None
        si=source.stat();identities={(i.st_dev,i.st_ino) for i in (si,infos[1],infos[2])}
        if len(identities)!=3:return None
        return {'folder_relative':str(folder.relative_to(home)),'working_relative':str(work.relative_to(home)),'backup_relative':str(backup.relative_to(home)),
                'record_relative':str(record.relative_to(home)),'sha256':digest,'backup_mode':0o400,'work_mode':0o600,'distinct_inodes':True}
    except (OSError,ValueError,TypeError,UnicodeError):return None


def writer_match(title,args,copy,profile):
    """A real Writer window opened with the exact private Papyrus copy/profile."""
    from pathlib import Path
    try:
        copy=Path(copy);profile=Path(profile)
        if not copy.is_absolute() or not profile.is_absolute():return False
        command={b'/usr/lib/libreoffice/program/soffice.bin',b'/usr/bin/libreoffice',b'/usr/lib/libreoffice/program/soffice',b'soffice.bin'}
        return (norm(title)==norm(copy.name+' LibreOffice Writer') and bool(set(args)&command) and
                str(copy).encode() in args and ('-env:UserInstallation='+profile.as_uri()).encode() in args)
    except (ValueError,TypeError):return False


def papyrus_safe_path(raw,home,kind):
    """Closed relative path contract for this one synthetic DOCX only."""
    from pathlib import Path
    if type(raw) is not str:return None
    p=Path(raw)
    if p.is_absolute() or any(x in ('','..','.') for x in p.parts):return None
    folder=p if kind=='folder_relative' else p.parent
    filenames={'working_relative':'合成中文工作稿 · 副本.docx','backup_relative':'original.docx','record_relative':'record.json'}
    if (kind not in (*filenames,'folder_relative') or len(folder.parts)<4 or not re.fullmatch('[0-9a-f]{32}',folder.name)
        or folder.parent.name!='documents' or folder.parent.parent.name!='ming-papyrus' or (kind in filenames and p.name!=filenames[kind])):return None
    return Path(home)/p
