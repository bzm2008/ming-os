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
        if not root.is_dir() or root.resolve()!=root or not root.is_relative_to(home) or root.stat().st_uid!=uid or stat.S_IMODE(root.stat().st_mode)!=0o700:return None
        if source.resolve()!=source or source.stat().st_uid!=uid or h(source)!=digest:return None
        folders=[p for p in root.iterdir() if re.fullmatch('[0-9a-f]{32}',p.name) and p.name not in previous]
        if len(folders)!=1:return None
        folder=folders[0];st=folder.lstat()
        if not stat.S_ISDIR(st.st_mode) or folder.resolve()!=folder or st.st_uid!=uid or stat.S_IMODE(st.st_mode)!=0o700:return None
        record=folder/'record.json';backup=folder/'original.docx';work=folder/(source.stem+' · 副本.docx')
        files=[record,backup,work];infos=[x.lstat() for x in files]
        if any(not stat.S_ISREG(i.st_mode) or i.st_uid!=uid or i.st_nlink!=1 or x.resolve()!=x or i.st_mode&0o022 for x,i in zip(files,infos)):return None
        if infos[0].st_size>2048 or stat.S_IMODE(infos[0].st_mode)!=0o600 or stat.S_IMODE(infos[1].st_mode)!=0o400 or stat.S_IMODE(infos[2].st_mode)!=0o600:return None
        if json.loads(record.read_text(encoding='utf-8'))!=[work.name,digest] or h(backup)!=digest or h(work)!=digest:return None
        si=source.stat();identities={(i.st_dev,i.st_ino) for i in (si,infos[1],infos[2])}
        if len(identities)!=3:return None
        return {'folder_relative':str(folder.relative_to(home)),'working_relative':str(work.relative_to(home)),'backup_relative':str(backup.relative_to(home)),
                'record_relative':str(record.relative_to(home)),'sha256':digest,'backup_mode':0o400,'work_mode':0o600,'record_mode':0o600,'distinct_inodes':True}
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


def scroll_decision(value,lower,upper,page,top,height):
    """Scroll the actual bounded Gtk adjustment until the exact row is visible."""
    import math
    if not all(isinstance(x,(float,int)) and math.isfinite(x) for x in (value,lower,upper,page,top,height)):return None
    if not lower<=value<=max(lower,upper-page) or page<=0 or not 0<height<=page-8:return None
    margin=4
    if top>=margin and top+height<=page-margin:return {'visible':True,'value':value}
    target=max(lower,min(max(lower,upper-page),value+top-(page-height)/2))
    if abs(target-value)<.5:return None
    return {'visible':False,'value':target}


def papyrus_copy_probe(home,root,previous,source,expected,uid):
    """Reason-rich bounded reads, never substitute for the strict copy gate."""
    import hashlib,json,stat
    from pathlib import Path
    home,root,source=map(Path,(home,root,source));result={'folders':[],'expected_sha256':expected}
    def h(path):return hashlib.sha256(path.read_bytes()).hexdigest()
    def info(path):
        try:
            st=path.lstat();safe=stat.S_ISREG(st.st_mode) and st.st_uid==uid and st.st_nlink==1 and path.resolve()==path and 0<st.st_size<=4*1024*1024
            return {'present':True,'safe':safe,'uid':st.st_uid,'mode':stat.S_IMODE(st.st_mode),'bytes':st.st_size,'device':st.st_dev,'inode':st.st_ino,'sha256':h(path) if safe else None}
        except (FileNotFoundError,NotADirectoryError):return {'present':False}
        except OSError as exc:return {'error_class':type(exc).__name__}
    if not root.is_absolute() or not root.is_relative_to(home) or root.name!='documents' or root.parent.name!='ming-papyrus':return {'stage':'root-scope'}
    result['root_relative']=str(root.relative_to(home));result['source']=info(source)
    try:
        st=root.lstat();safe=stat.S_ISDIR(st.st_mode) and root.resolve()==root and st.st_uid==uid and not st.st_mode&0o022
        result['root']={'safe':safe,'uid':st.st_uid,'mode':stat.S_IMODE(st.st_mode),'device':st.st_dev}
        if not safe:result['stage']='root-unsafe';return result
        folders=[p for p in root.iterdir() if re.fullmatch('[0-9a-f]{32}',p.name) and p.name not in previous]
        result['new_folder_count']=len(folders)
        if len(folders)!=1:result['stage']='new-folder-count';return result
        folder=folders[0];f=folder.lstat();safe=stat.S_ISDIR(f.st_mode) and folder.resolve()==folder and f.st_uid==uid and not f.st_mode&0o022
        item={'name':folder.name,'safe':safe,'uid':f.st_uid,'mode':stat.S_IMODE(f.st_mode),'device':f.st_dev};result['folders'].append(item)
        if not safe:result['stage']='folder-unsafe';return result
        work=folder/(source.stem+' · 副本.docx');backup=folder/'original.docx';record=folder/'record.json'
        item['working']=info(work);item['backup']=info(backup);item['record']=info(record)
        if item['record'].get('safe') and item['record']['bytes']<=2048:
            try:
                value=json.loads(record.read_text(encoding='utf-8'));item['record_name_matches']=isinstance(value,list) and len(value)==2 and value[0]==work.name;item['record_digest_matches']=isinstance(value,list) and len(value)==2 and value[1]==expected
            except (ValueError,UnicodeError):item['record_parse_error']=True
        result['stage']='components';return result
    except FileNotFoundError:result['stage']='missing';return result
    except (OSError,ValueError,TypeError) as exc:result['stage']='probe-error';result['error_class']=type(exc).__name__;return result


def managed_frame_from_xwininfo(raw):
    """Visible X11 client rectangle in absolute SCREEN coordinates."""
    if not isinstance(raw,str) or not re.search(r'(?m)^\s*Map State:\s*IsViewable\s*$',raw):return None
    result=[]
    for name in ('Absolute upper-left X','Absolute upper-left Y','Width','Height'):
        v=re.findall(r'(?m)^\s*'+name+r':\s*(-?\d+)\s*$',raw)
        if len(v)!=1:return None
        result.append(int(v[0]))
    x,y,w,h=result
    if not (0<=x<x+w<=1280 and 0<=y<y+h<=800 and 300<=w<=900 and 250<=h<=760):return None
    return [x,y,x+w,y+h]


def manager_button_regions(image,frame):
    """Derive visible broad rounded footer rows from screen pixels.

    No guessed button positions, color constants or label templates. Center
    text is deliberately excluded from the flat panel color measurement;
    the semantic button is independently bound via AT-SPI geometry below.
    """
    if not isinstance(frame,(tuple,list)) or len(frame)!=4 or not all(type(x) is int for x in frame):return []
    x0,y0,x1,y1=frame
    im=Image.open(image).convert('L') if not isinstance(image,Image.Image) else image.convert('L')
    if im.size!=(1280,800) or not (0<=x0<x1<=1280 and 0<=y0<y1<=800):return []
    im=im.crop(frame);w,h=im.size
    if w<300 or h<250:return []
    pix=im.load();lanes=[round(w*r) for r in (.14,.23,.33,.67,.77,.86)]
    margin=(max(1,round(w*.015)),w-1-max(1,round(w*.015)))
    rows=[]
    # Only broad flat fills bounded within the true visible client area.
    for y in range(8,h-8):
        values=[pix[x,y] for x in lanes];col=sorted(values)[len(values)//2]
        if max(values)-min(values)>4 or min(abs(col-pix[x,y]) for x in margin)<9:continue
        rows.append((y,col))
    runs=[]
    for y,c in rows:
        if runs and y==runs[-1][-1][0]+1 and abs(c-runs[-1][0][1])<=4:runs[-1].append((y,c))
        else:runs.append([(y,c)])
    output=[]
    for run in runs:
        if not 22<=len(run)<=65:continue
        ya,yb=run[0][0],run[-1][0]+1;y=(ya+yb)//2;c=run[len(run)//2][1]
        # Expand outward from clear left/right color lanes (not through the
        # label), and require that the shape is centered, bounded and wide.
        l=lanes[0];r=lanes[-1]
        while l>0 and abs(pix[l-1,y]-c)<=5:l-=1
        while r+1<w and abs(pix[r+1,y]-c)<=5:r+=1
        r+=1
        if not (0<l<r<w and r-l>=w*.7 and abs(l-(w-r))<=max(8,round(w*.035))):continue
        # Confirm a real text/label exists in center over the button fill.
        cx0,cx1=round(w*.36),round(w*.64)
        ink=[(x,y) for y in range(ya+3,yb-3) for x in range(cx0,cx1) if abs(pix[x,y]-c)>35]
        if not (18<=len(ink)<=w*.18*(yb-ya)):continue
        output.append([x0+l,y0+ya,x0+r,y0+yb])
    return output


MANAGER_LAYOUTS=(('打开','选择新版本…','卸载…','返回'),('移除应用','取消'))


def manager_button_target(image,frame,label,owner,semantic):
    """One actual visible label, owned window, and uniquely grounded button.

    Bind *every* footer control to an independently observed pixel row. A
    relative origin or erroneous button rectangle cannot silently select the
    neighboring button; the actual full layout must be complete and ordered.
    """
    if label not in ('卸载…','取消','移除应用') or not isinstance(owner,str) or not re.fullmatch('[0-9a-f]{64}',owner):return None
    expected=next((layout for layout in MANAGER_LAYOUTS if label in layout),None)
    if type(semantic) is not list or len(semantic)!=len(expected):return None
    if any(type(item) is not dict or set(item)!={'name','owner','visible','enabled','screen_rect','window_rect'} or type(item.get('name')) is not str or item['owner']!=owner or item['visible'] is not True or item['enabled'] is not True for item in semantic):return None
    if sorted(item['name'] for item in semantic)!=sorted(expected):return None
    if not frame or len(frame)!=4:return None
    regions=manager_button_regions(image,frame);fx,fy,_,_=frame
    if len(regions)!=len(expected):return None
    mapped={}
    for item in semantic:
        rects=[]
        for key,dx,dy in (('screen_rect',0,0),('screen_rect',fx,fy),('window_rect',fx,fy)):
            r=item[key]
            if type(r) is not list or len(r)!=4 or not all(type(x) is int for x in r):continue
            x,y,w,h=r
            if not (w>=150 and 15<=h<=75):continue
            a=[x+dx,y+dy,x+dx+w,y+dy+h]
            if a not in rects:rects.append(a)
        candidates=[reg for reg in regions if any(max(abs(a-b) for a,b in zip(reg,rect))<=9 for rect in rects)]
        if len(candidates)!=1:return None
        mapped[item['name']]=candidates[0]
    if [mapped[name] for name in expected]!=regions:return None
    hit=mapped[label];point=[(hit[0]+hit[2])//2,(hit[1]+hit[3])//2]
    return {'frame':list(frame),'label':label,'owner':owner,'semantic':sorted(semantic,key=lambda item:item['name']),'visible_region':hit,'point':point,'layout':list(expected),'regions':regions}


def stable_manager_button(before,after,a,b):
    if not a or not b or a!=b:return False
    aa=Image.open(before).convert('L') if not isinstance(before,Image.Image) else before.convert('L')
    bb=Image.open(after).convert('L') if not isinstance(after,Image.Image) else after.convert('L')
    if aa.size!=bb.size or aa.size!=(1280,800):return False
    rect=a['visible_region'];aa=aa.crop(rect);bb=bb.crop(rect)
    # No material shift or text/row substitution is permitted.
    from PIL import ImageStat
    diff=ImageChops.difference(aa,bb)
    return ImageStat.Stat(diff).mean[0]<=.7 and sum(diff.histogram()[12:])<=aa.width*aa.height*.008


def writer_frame_from_xwininfo(raw):
    if not isinstance(raw,str) or not re.search(r'(?m)^\s*Map State:\s*IsViewable\s*$',raw):return None
    result=[]
    for name in ('Absolute upper-left X','Absolute upper-left Y','Width','Height'):
        v=re.findall(r'(?m)^\s*'+name+r':\s*(-?\d+)\s*$',raw)
        if len(v)!=1:return None
        result.append(int(v[0]))
    x,y,w,h=result
    return [x,y,x+w,y+h] if 0<=x<x+w<=1280 and 0<=y<y+h<=800 and w>=650 and h>=450 else None


def writer_page_regions(image,frame):
    """Find the actual visible white document page, blue heading and body rows.

    This is only for the exact synthetic document's default style; no fixed
    screen position or arbitrary OCR of the toolbar/title bar is accepted.
    """
    from collections import Counter
    if not isinstance(frame,(list,tuple)) or len(frame)!=4 or not all(type(x) is int for x in frame):return None
    fx,fy,fr,fb=frame;w=fr-fx;h=fb-fy
    im=Image.open(image).convert('RGB') if not isinstance(image,Image.Image) else image.convert('RGB')
    if im.size!=(1280,800) or not (0<=fx<fr<=1280 and 0<=fy<fb<=800 and w>=650 and h>=450):return None
    p=im.load();white=lambda x,y:min(p[x,y])>=245 and max(p[x,y])-min(p[x,y])<=12
    runs=Counter()
    for y in range(fy+int(h*.22),fb-int(h*.05),2):
        start=None
        for x in range(fx,fr+1):
            ok=x<fr and white(x,y)
            if ok and start is None:start=x
            elif not ok and start is not None:
                if x-start>=w*.48 and start>fx+12 and x<fr-12 and start<fx+w*.5<x:runs[(start,x)]+=1
                start=None
    ranked=runs.most_common(2)
    if not ranked or ranked[0][1]<h*.08 or len(ranked)>1 and ranked[1][1]>=ranked[0][1]*.7:return None
    l,r=ranked[0][0];rows=[y for y in range(fy+int(h*.22),fb-int(h*.04)) if white(l+8,y) and white(r-9,y)]
    if len(rows)<h*.4 or max(rows)-min(rows)+1>len(rows)*1.04:return None
    top,bottom=min(rows),max(rows)+1
    blue=lambda x,y:(lambda a:a[2]>=a[0]+14 and a[1]>=a[0]+8 and a[2]<210)(p[x,y])
    dark=lambda x,y:max(p[x,y])<185 and max(p[x,y])-min(p[x,y])<50
    def bands(pred,start,end):
        ret=[]
        for y in range(start,end):
            xs=[x for x in range(l+10,r-10) if pred(x,y)]
            if len(xs)<5:continue
            if ret and y<=ret[-1][1]+3:
                ret[-1][1]=y;ret[-1][2]=min(ret[-1][2],min(xs));ret[-1][3]=max(ret[-1][3],max(xs))
            else:ret.append([y,y,min(xs),max(xs)])
        return ret
    hd=[q for q in bands(blue,top,bottom) if 17<=q[1]-q[0]+1<=70 and q[3]-q[2]>=(r-l)*.22]
    if len(hd)!=1:return None
    y0,y1,x0,x1=hd[0];lh=y1-y0+1
    body=[q for q in bands(dark,y1+10,bottom) if 7<=q[1]-q[0]+1<=30 and q[3]-q[2]>=(r-l)*.22]
    if len(body)<4:return None
    body=body[:4];hh=sorted(q[1]-q[0]+1 for q in body)[1]
    if not all(22<=b[0]-a[0]<=75 for a,b in zip(body,body[1:])):return None
    head=[max(l,x0-round(.6*lh)),max(top,y0-round(.45*lh)),min(r,x1+4*lh),min(bottom,y1+round(.67*lh))]
    bodyx=[max(l,min(q[2] for q in body)-round(1.1*hh)),max(top,body[0][0]-round(1.1*hh)),min(r,max(q[3] for q in body)+round(11.2*hh)),min(bottom,body[-1][1]+round(.75*hh))]
    if not head[1]<head[3]<bodyx[1]<bodyx[3]:return None
    return {'frame':list(frame),'page':[l,top,r,bottom],'heading':head,'body':bodyx,'body_rows':body}


def writer_without_red_marks(image):
    """Synthetic page OCR only. Never edit original doc, actual screenshot or
    normal dark-blue/black lettering. Suppress saturated red proofing marks."""
    im=image.convert('RGB').copy()
    im.putdata([(255,255,255) if r>=130 and r>=g+35 and r>=b+35 else (r,g,b) for r,g,b in im.getdata()])
    return im


def writer_text_exact(head1,head2,body):
    if not all(isinstance(s,str) and len(s)<=4096 for s in (head1,head2,body)):return False
    clean=lambda x:re.sub(r'\s+','',x)
    heading='中文日常办公验收';full='本地合成文字，仅用于检验浏览器与文档同时运行。'
    return (heading in clean(head1) and heading in clean(head2)
            and all(len(re.findall(r'第'+str(i)+r'段[:：]'+re.escape(full),clean(body)))==1 for i in (1,2)))


def writer_content_proof(image,frame,run):
    import io
    im=Image.open(image).convert('RGB') if not isinstance(image,Image.Image) else image.convert('RGB')
    regions=writer_page_regions(im,frame)
    if not regions:return None
    def read(key,scale,language):
        q=writer_without_red_marks(im.crop(regions[key]))
        q=q.resize((q.width*scale,q.height*scale),Image.Resampling.LANCZOS)
        blob=io.BytesIO();q.save(blob,'PNG')
        return run(blob.getvalue(),language,6)
    h1=read('heading',1,'chi_sim+eng');h2=read('heading',3,'chi_sim');body=read('body',1,'chi_sim+eng')
    if not writer_text_exact(h1,h2,body):return None
    return dict(regions,heading_exact_twice=True,body_exact_numbered=[1,2])


def stable_writer_content(before,after,evidence):
    if not evidence:return False
    a=Image.open(before).convert('RGB') if not isinstance(before,Image.Image) else before.convert('RGB')
    b=Image.open(after).convert('RGB') if not isinstance(after,Image.Image) else after.convert('RGB')
    q=writer_page_regions(b,evidence['frame']);base={k:v for k,v in evidence.items() if k not in ('heading_exact_twice','body_exact_numbered')}
    if q!=base:return False
    from PIL import ImageStat
    for key in ('heading','body'):
        r=evidence[key];aa=writer_without_red_marks(a.crop(r)).convert('L');bb=writer_without_red_marks(b.crop(r)).convert('L')
        diff=ImageChops.difference(aa,bb)
        # Allow only a blinking caret/small layout artifacts, not changed body.
        if ImageStat.Stat(diff).mean[0]>.8 or sum(diff.histogram()[12:])>aa.width*aa.height*.008:return False
    return True


def writer_warning_region(image,frame):
    """The actual wide yellow safety bar above the real white document page."""
    im=Image.open(image).convert('RGB') if not isinstance(image,Image.Image) else image.convert('RGB')
    q=writer_page_regions(im,frame)
    if not q:return None
    fx,fy,fr,_=frame;p=im.load()
    def yellow(a):
        r,g,b=a;return r>=230 and g>=200 and b<=200 and r-b>=40 and g-b>=25
    rows=[y for y in range(fy+20,q['page'][1]-2) if sum(yellow(p[x,y]) for x in range(fx,fr))>=(fr-fx)*.78]
    if not rows or len(rows)!=rows[-1]-rows[0]+1 or not 20<=len(rows)<=55:return dict(q,warning_band=None)
    y=(rows[0]+rows[-1])//2;xx=[x for x in range(fx,fr) if yellow(p[x,y])]
    if not xx or min(xx)>fx+15 or max(xx)-min(xx)<(fr-fx)*.78:return dict(q,warning_band=None)
    return dict(q,warning_band=[min(xx),rows[0],max(xx)+1,rows[-1]+1])


def writer_warning_text_exact(text):
    return isinstance(text,str) and '已禁用宏' in re.sub(r'\s+','',text) and '宏安全性' in re.sub(r'\s+','',text)


def writer_warned_content_proof(image,frame,run):
    import io
    im=Image.open(image).convert('RGB') if not isinstance(image,Image.Image) else image.convert('RGB')
    q=writer_warning_region(im,frame)
    if not q or not q['warning_band']:return None
    x,y,r,b=q['warning_band'];warning=[x+32,y,min(r,x+340),b]
    def read(rect,lang,psm,document=True):
        crop=im.crop(rect);crop=writer_without_red_marks(crop) if document else crop
        blob=io.BytesIO();crop.save(blob,'PNG');return run(blob.getvalue(),lang,psm)
    # Exact warning text, different OCR language/segmentation for the same
    # actual heading and two full separately numbered body paragraphs.
    if not writer_warning_text_exact(read(warning,'chi_sim',7,False)):return None
    if not writer_text_exact(read(q['heading'],'chi_sim+eng',6),read(q['heading'],'chi_sim',7),read(q['body'],'chi_sim+eng',6)):return None
    return dict(q,warning_exact=True,heading_exact_twice=True,body_exact_numbered=[1,2])


def writer_warned_stable(before,after,frame):
    """Reject any page/body displacement. Only a two-pixel heading *left
    edge* detector variation is allowed, with unchanged absolute pixel gate."""
    a=Image.open(before).convert('RGB') if not isinstance(before,Image.Image) else before.convert('RGB')
    b=Image.open(after).convert('RGB') if not isinstance(after,Image.Image) else after.convert('RGB')
    qa,qb=writer_warning_region(a,frame),writer_warning_region(b,frame)
    if not qa or not qb or not qa['warning_band'] or not qb['warning_band']:return False
    if any(qa[k]!=qb[k] for k in ('frame','page','body','body_rows','warning_band')):return False
    if qa['heading'][1:]!=qb['heading'][1:] or abs(qa['heading'][0]-qb['heading'][0])>2:return False
    from PIL import ImageStat
    for key in ('heading','body','warning_band'):
        rect=qa[key];aa=a.crop(rect);bb=b.crop(rect)
        if key!='warning_band':aa=writer_without_red_marks(aa);bb=writer_without_red_marks(bb)
        aa=aa.convert('L');bb=bb.convert('L');diff=ImageChops.difference(aa,bb)
        if ImageStat.Stat(diff).mean[0]>.8 or sum(diff.histogram()[12:])>aa.width*aa.height*.008:return False
    return True
