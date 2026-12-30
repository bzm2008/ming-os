"""Evidence-driven non-destructive selection and terminal/desktop gates."""
import re
import hashlib
from statistics import mean

from PIL import Image, ImageChops


def compact(text):
    return re.sub(r"\s+", "", text).casefold()


def words(text):
    return re.sub(r"[^a-z ]", "", text.casefold()).strip()


def blocking_setup(distro, text):
    c, t = compact(text), text.casefold()
    if "gnu grub" in t:
        return True
    if distro == "ming":
        return "安装向导" in c and ("选择安装方式" in c or "继续试用" in c)
    if distro == "lubuntu":
        return ("try lubuntu" in t and "install lubuntu" in t) or (
                "select your language" in t and "internet connection" in t)
    if distro == "ubuntu":
        return ("try ubuntu" in t and "install ubuntu" in t) or (
                "welcome to ubuntu" in t and ("select your language" in t or "choose your language" in t or "preparing ubuntu" in t))
    if distro == "deepin":
        return ("try deepin" in t and "install deepin" in t) or (
                "安装" in c and ("试用" in c or "选择语言" in c))
    return False


def safe_try_button(distro, text, lines):
    """Only verified stock Welcome buttons, never an install or generic Next."""
    if not blocking_setup(distro, text) or "grub" in text.casefold():
        return None
    if distro == "ming":
        # Exact candidate21 screenshot: wizard title plus explicit benign choice.
        return next(((x,y) for label,x,y in lines if compact(label)=="继续试用"),None)
    pairs={
        "lubuntu": (("try lubuntu","s try lubuntu"), "install lubuntu"),
        "ubuntu": (("try ubuntu",), "install ubuntu"),
        "deepin": (("try deepin","try deepin desktop"), "install deepin"),
    }
    if distro not in pairs:return None
    allowed, install=pairs[distro]
    # OCR sometimes reports the known left button's icon as an isolated "(S)".
    # It must still be a separate exact label left of the explicit Install button.
    for label,x,y in lines:
        n=words(label)
        if n not in allowed:continue
        for other,ix,iy in lines:
            if words(other)==install and ix-x>=100 and abs(y-iy)<=60:
                return x,y
    if distro=="deepin":
        # Only allow an explicitly labeled Chinese Try beside Install in this page.
        for label,x,y in lines:
            if compact(label) not in ("试用","试用deepin","试用深度"):continue
            if any(compact(l) in ("安装","安装deepin","安装深度") and ix-x>=100 and abs(y-iy)<=60
                   for l,ix,iy in lines):
                return x,y
    return None


def terminal_title(lines):
    """Locate a distinct window title, not a launcher search result or prompt."""
    for label,x,y in lines:
        c=compact(label)
        n=label.casefold().strip()
        if c=="ming终端":
            return x,y
        # Actual stock GNOME title is ubuntu@ubuntu: ~; unlike the prompt,
        # this title never ends in $/#. An independent shell marker follows.
        if re.fullmatch(r"(?:ubuntu@ubuntu|mint@mint|lubuntu@lubuntu|deepin@deepin)\s*:\s*~?",n):
            return x,y
        if n=="ubuntu@ubunti" and any(re.match(r"ubuntu@ubuntu:~\$",other.casefold().replace(" ","")) for other,_,_ in lines):
            return x,y
        if re.fullmatch(r"(?:qterminal|konsole|gnome terminal|terminal)(?:\s*[-—:]+\s*[^\n]{1,80})?",n):
            return x,y
    return None


def terminal_surface(path, point):
    """Require a continuous recognizable terminal interior below a window title."""
    x,y=point
    with Image.open(path) as im:
        w,h=im.size
        rect=(max(0,x-80),min(h,y+28),min(w,x+80),min(h,y+118))
        if rect[2]-rect[0]<100 or rect[3]-rect[1]<60:return False
        box=im.convert("L").crop(rect).resize((36,24))
        vals=list(box.getdata())
        # A dark terminal interior or uniform light terminal pane. A shell
        # response marker is mandatory even after this conservative screen test.
        return max(sum(v<85 for v in vals),sum(v>225 for v in vals))/len(vals)>=.75


def marker_command(token):
    if not re.fullmatch(r"BENCHREADY[A-HJ-NP-Z2-9]{6}",token):
        raise ValueError("invalid marker token")
    # The complete token cannot occur in the typed input line, even on echo.
    return "printf '%s%s\\n' BENCHREADY " + token[len("BENCHREADY"):]


def marker_observed(text, token):
    return any(line.strip()==token for line in text.splitlines())


def desktop_hint(distro,text,tried=False):
    if blocking_setup(distro,text):return False
    c,t=compact(text),text.casefold()
    if distro=="ming":
        return "我的存储" in c and ("应用商店" in c or "浏览器" in c)
    if distro in ("mint","lubuntu","ubuntu"):
        brand={"mint":"installlinuxmint","lubuntu":"installlubuntu","ubuntu":"installubuntu"}[distro]
        if brand in c:return True
        if distro=="ubuntu" and ("activities" in t or "applications" in t):return True
    if distro=="deepin" and (any(v in c for v in ("应用商店","计算机","此电脑","我的电脑","文件管理器","回收站","控制中心","启动器"))
                              or any(v in t for v in ("computer","file manager","app store","trash (empty)"))):return True
    # Trying the Live option is not by itself proof the next graphical page
    # is the real desktop: insist on recognizable desktop evidence and never
    # accept a merely colorful onboarding/installation screen.
    if tried and distro in ("mint","lubuntu","ubuntu"):
        if re.search(r"select your language|installation type|welcome to|install now|keyboard layout|internet connection",t):
            return False
        return any(word in t for word in ("desktop","trash","computer","home folder","file manager","activities"))
    return False


def populated_scene(path):
    with Image.open(path) as im:
        if im.size!=(1280,800):return False
        colors=list(im.convert("RGB").resize((80,50)).getdata())
    # Exclude black boot screen, isolated logo and mostly blank text console.
    return sum(max(p)>50 for p in colors)/len(colors)>.35 and len(set(colors))>100


def same_desktop(reference, candidate):
    with Image.open(reference) as a, Image.open(candidate) as b:
        if a.size!=b.size or a.size!=(1280,800):return False
        w,h=a.size
        # Exclude the common clock, panel and edges; a terminal/installer window
        # must still alter the center substantially.
        rect=(int(w*.12),int(h*.14),int(w*.86),int(h*.84))
        aa=a.convert("RGB").crop(rect).resize((160,100))
        bb=b.convert("RGB").crop(rect).resize((160,100))
        delta=list(ImageChops.difference(aa,bb).getdata())
    return (mean(max(p) for p in delta)<=8 and sum(max(p)>28 for p in delta)/len(delta)<=.075)


def ubuntu_initial_close(path, text):
    """Only close the screenshot-confirmed pre-install Welcome language page."""
    t=text.casefold()
    if not ("welcome to ubuntu" in t and "choose your language" in t and "next" in t
            and not re.search(r"partition|erase disk|installing|write changes|install now",t)):
        return None
    with Image.open(path) as im:
        if im.size!=(1280,800):return None
        rgb=im.convert("RGB")
        # Real candidate screenshot: white welcome window, red first-progress
        # dot, gray second dot, and actual round X in the titlebar.
        panel=rgb.getpixel((200,130)); first=rgb.getpixel((512,715)); second=rgb.getpixel((530,715))
        dark=sum(max(v)<160 for v in rgb.crop((1093,94,1103,104)).getdata())
        center=list(rgb.crop((200,155,1060,700)).resize((86,54)).getdata())
        bright=sum(min(v)>225 for v in center)/len(center)
        if bright>.84 and min(panel)>235 and first[0]>180 and first[1]<145 and first[2]<135 and max(second)-min(second)<25 and dark>=8:
            return (1098,99)
    return None


def ubuntu_shell_visible(path):
    """Known stock Ubuntu wallpaper/panel evidence before its Welcome opens."""
    with Image.open(path) as im:
        if im.size!=(1280,800):return False
        rgb=im.convert("RGB")
        center=list(rgb.crop((160,155,1100,695)).resize((50,38)).getdata())
        purple=sum(r>g*1.25 and b>g*1.08 and r>36 and max(r,g,b)<220 for r,g,b in center)/len(center)
        left=list(rgb.crop((0,35,65,755)).resize((10,80)).getdata())
        colors=len(set(left))
        top=list(rgb.crop((0,0,1280,28)).resize((90,3)).getdata())
        dark=sum(max(p)<70 for p in top)/len(top)
        return purple>.6 and colors>70 and dark>.65


def ubuntu_quit_confirmation(text,lines):
    t=text.casefold()
    if not ("quit" in t and ("installer" in t or "installation" in t)
            and ("sure" in t or "cancel" in t)
            and not re.search(r"partition|erase disk|installing|write changes|install now",t)):
        return None
    # Accept only a standalone explicit quit/exit, never a generic Yes or Next.
    for label,x,y in lines:
        if words(label) in ("quit","quit installer","quit installation","exit installer"):
            return x,y
    return None

# These are low-resolution perceptual QA signatures, not reference screenshots.
# They compare stock wallpaper/panel structures and deliberately do not use
# absolute brightness. Screenshots remain separately in the original evidence.
_DESKTOP_ANCHORS={
    "ming":((0,0,125,620),(0,700,1010,800)),
    "mint":((0,0,110,150),(0,752,800,800)),
    "lubuntu":((0,0,125,650),(0,735,850,800)),
    "ubuntu":((0,35,67,755),(0,0,1050,30)),
    "deepin":((0,0,125,650),(0,710,1000,800)),
}

def desktop_signature(distro,path):
    """Low-resolution color layout/edge panels from an actual verified desktop."""
    anchors=_DESKTOP_ANCHORS.get(distro)
    if not anchors:return None
    with Image.open(path) as im:
        if im.size!=(1280,800):return None
        rgb=im.convert("RGB")
        regions=[((160,140,1090,665),(40,24)),*((rect,(24,12)) for rect in anchors)]
        return {"schema":1,"distro":distro,"regions":[
            [list(p) for p in rgb.crop(rect).resize(size).getdata()] for rect,size in regions]}

def desktop_signature_matches(distro,path,expected):
    candidate=desktop_signature(distro,path)
    if (not candidate or not isinstance(expected,dict) or expected.get("schema")!=1
            or expected.get("distro")!=distro):return False
    a,b=candidate["regions"],expected.get("regions")
    if not isinstance(b,list) or len(a)!=len(b):return False
    for i,(one,two) in enumerate(zip(a,b)):
        if not isinstance(two,list) or len(one)!=len(two):return False
        try:delta=[max(abs(x-y) for x,y in zip(p,q)) for p,q in zip(one,two)]
        except (TypeError,ValueError):return False
        # Different panel loading states and large foreground windows must fail.
        if mean(delta)>(8 if i==0 else 11):return False
        if sum(d>28 for d in delta)/len(delta)>(.075 if i==0 else .15):return False
    return True

# Exact ROI signatures observed in both 2/4 GiB third-run real screenshots.
# These benign, fixed control locations are used only from a verified reference
# desktop or actual terminal candidate. ANSI proof is still mandatory.
def _exact_control(path,rect,sha):
    with Image.open(path) as im:
        return im.size==(1280,800) and hashlib.sha256(im.convert("RGB").crop(rect).tobytes()).hexdigest()==sha


def ming_terminal_dock_point(path):
    if _exact_control(path,(720,740,749,769),"716be1e9acefed03901fe8648aa110b18220d74a6f5df420bb96d373f8a8b0f1"):
        return (734,754)
    return None


def ubuntu_terminal_focus_point(path):
    title=(585,176,760,206)
    if _exact_control(path,title,"2ff90b8862cf1b123e9c489d569f37572555f2ceef41c42f445a156c10a7921c"):
        return (672,188)
    # Fourth-run 2 GiB: asynchronous GNOME desktop icon loading dimmed an
    # actual terminal title and stole keyboard focus. Exact title AND blank
    # interior identify that harmless target but reject Find Files overlay.
    if (_exact_control(path,title,"a197956f27c13754fb97506972a60ca281c938ed0aff3b52ca5bd4986c64da46")
            and _exact_control(path,(440,230,870,345),"7d89249e5effd1ee5df3f74328627c943890171b7265df96e09d56db63b22272")):
        return (672,188)
    return None


def lubuntu_terminal_window(path):
    if _exact_control(path,(550,70,730,96),"f6ad3e7554eddc6877041bd52052770690bf1e4f1b032d3917ceb1d011321210"):
        return (238,67,1042,701)
    return None


def changed_window(before,after,distro=None):
    """Geometry of a newly opened candidate window, independent of title/text.

    Only a harmless ANSI proof may be sent here; this geometry alone never
    authorizes mounting or running the benchmark. The known reference is a
    separately verified pure desktop.
    """
    with Image.open(before) as a, Image.open(after) as b:
        if a.size!=b.size or a.size!=(1280,800):return None
        aa=a.convert("RGB").resize((160,100))
        bb=b.convert("RGB").resize((160,100))
        delta=list(ImageChops.difference(aa,bb).getdata())
    mask=set()
    for y in range(96):
        for x in range(160):
            # Ignore the varying clock/corner and bottom tray. These cannot
            # identify a terminal by themselves.
            if x>=135 and y<=14:continue
            # Real Ubuntu frames add dock icons and removable-media desktop
            # icons asynchronously while the normal terminal opens. Exclude
            # those known edge-only regions, not the actual central terminal.
            if distro=="ubuntu" and (x<10 or (x>=143 and y>=65)):continue
            if max(delta[y*160+x])>15:mask.add((x,y))
    if len(mask)<100:return None
    rows=[sum((x,y) in mask for x in range(160)) for y in range(96)]
    cols=[sum((x,y) in mask for y in range(96)) for x in range(160)]
    ys=[y for y,n in enumerate(rows) if n>=5];xs=[x for x,n in enumerate(cols) if n>=5]
    if not xs or not ys:return None
    x0,y0,x1,y1=min(xs),min(ys),max(xs)+1,max(ys)+1
    width,height=x1-x0,y1-y0
    area=width*height/(160*100)
    if width<34 or height<22 or area<.075 or area>.72:
        # Third-run actual LXQt QTerminal was rejected at .7205 when the
        # lower-right removable-media notification disappeared. Accept only its
        # exact known terminal title pixels and actual observed window bounds;
        # other large foreground changes remain rejected.
        if distro=="lubuntu" and .72<area<=.76:
            return lubuntu_terminal_window(after)
        return None
    within=sum(x0<=x<x1 and y0<=y<y1 for x,y in mask)
    if within/(width*height)<.06:return None
    # Add a margin for compositor shadows and partially unchanged dark panes.
    return max(0,(x0-3)*8),max(0,(y0-3)*8),min(1280,(x1+3)*8),min(800,(y1+3)*8)

COLOR_CODES=(196,46,21,226,201,51)
_RGB_BITS={(1,0,0):196,(0,1,0):46,(0,0,1):21,(1,1,0):226,(1,0,1):201,(0,1,1):51}

def color_marker_command(order,define=False):
    """Encode a random permutation in real terminal background colors."""
    if len(order)!=6 or set(order)!=set(COLOR_CODES):
        raise ValueError("each approved ANSI color must occur exactly once")
    call="bmark "+" ".join(str(code) for code in order)
    if not define:return call
    return r"bmark() { for c; do printf '\033[48;5;%sm      ' \"$c\"; done; printf '\033[0m\n'; }; ".replace(r'\"','"')+call

def _color_id(pixel):
    if any(65<=v<=190 for v in pixel):return None
    return _RGB_BITS.get(tuple(int(v>190) for v in pixel))

def _marker_rows(path,order,box):
    x0,y0,x1,y1=box
    with Image.open(path) as im:
        if im.size!=(1280,800) or not (0<=x0<x1<=1280 and 0<=y0<y1<=800):return []
        img=im.convert("RGB").crop(box)
        pix=img.load()
        matches=[]
        for y in range(0,img.height,2):
            runs=[];previous=None;start=0
            for x in range(img.width+1):
                code=_color_id(pix[x,y]) if x<img.width else None
                if code!=previous:
                    if previous is not None:runs.append((previous,start,x))
                    previous=code;start=x
            for i in range(len(runs)-5):
                seq=runs[i:i+6]
                if [t[0] for t in seq]!=list(order):continue
                lengths=[end-start for _,start,end in seq]
                if min(lengths)<12 or max(lengths)>144 or max(lengths)>min(lengths)*1.8:continue
                if any(b[1]-a[2]>3 for a,b in zip(seq,seq[1:])):continue
                matches.append((x0+seq[0][1],y0+y,x0+seq[-1][2]))
        return matches

def _coherent_marker(path,order,box):
    rows=_marker_rows(path,order,box)
    for i,(x,y,r) in enumerate(rows):
        aligned=[yy for xx,yy,rr in rows[i:] if abs(xx-x)<=3 and abs(rr-r)<=3 and y<=yy<=y+14]
        if len(set(aligned))>=4:
            return (x,y,r,max(aligned)+1)
    return None

def new_color_marker(before,after,order,box):
    """A new solid, contiguous six-color band in the candidate window.

    A typed/echoed printf command, stale colors, arbitrary window structure,
    wrong order, or wallpaper outside the candidate all fail closed.
    """
    if len(order)!=6 or set(order)!=set(COLOR_CODES):return None
    if _coherent_marker(before,order,box):return None
    return _coherent_marker(after,order,box)

def structured_desktop(path):
    """Fallback for an untemplated desktop, not an absolute-brightness test.

    Require spatial structure in many independent central tiles. Calling code
    must also have affirmative desktop semantics and no stock setup dialog.
    """
    with Image.open(path) as im:
        if im.size not in ((1280,800),(1920,1080)):return False
        w,h=im.size
        center=im.convert("RGB").crop((int(.10*w),int(.13*h),int(.906*w),int(.875*h))).resize((80,48))
        tiles=[]
        for y in range(0,48,8):
            for x in range(0,80,10):
                tile=center.crop((x,y,x+10,y+8))
                tiles.append(len(set(tile.getdata()))>=3)
        return sum(tiles)>=len(tiles)*.65 and len(set(center.getdata()))>=12

def deepin_menu_signature(path):
    """Signature of the verified stock deepin27 graphical GRUB first Try row."""
    with Image.open(path) as im:
        if im.size!=(1920,1080):return None
        rgb=im.convert("RGB")
        regions=[((0,0,1920,1080),(80,45)),((300,460,1690,750),(96,30)),
                 ((810,325,1110,420),(40,12)),((470,1000,1455,1045),(80,8))]
        return {"schema":1,"resolution":[1920,1080],
                "label_sha256":hashlib.sha256(rgb.crop((350,482,575,508)).tobytes()).hexdigest(),
                "regions":[[list(p) for p in rgb.crop(rect).resize(size).getdata()] for rect,size in regions]}


def deepin_try_selected(path,expected):
    """Only press Return when the actual pinned first Try selection is proven.

    The stock graphical GRUB has no readable GNU GRUB header and no countdown.
    Never infer the selection from OCR of an Install label or press a navigation
    key; the exact selected-label pixels plus a highlighted first row are
    independently required.
    """
    got=deepin_menu_signature(path)
    if (not got or not isinstance(expected,dict) or expected.get("schema")!=1
            or got["resolution"]!=expected.get("resolution")
            or got["label_sha256"]!=expected.get("label_sha256")):return False
    a,b=got["regions"],expected.get("regions")
    if not isinstance(b,list) or len(a)!=len(b):return False
    for one,two in zip(a,b):
        if len(one)!=len(two):return False
        delta=[max(abs(x-y) for x,y in zip(p,q)) for p,q in zip(one,two)]
        if mean(delta)>3 or sum(d>18 for d in delta)/len(delta)>.035:return False
    with Image.open(path) as im:
        rgb=im.convert("RGB")
        rows=[mean(max(rgb.getpixel((x,y))) for x in range(1150,1600,15))
              for y in (493,537,582,628,674,720)]
        return rows[0]-max(rows[1:])>=25


def desktop_edge_panel(path):
    """Non-OCR fallback evidence of repeated stock desktop dock structures.

    Used only after a separately proven deepin Try action; the actual shell
    color challenge and independent full-screen review are still mandatory.
    """
    with Image.open(path) as im:
        if im.size not in ((1280,800),(1920,1080)):return False
        pix=im.convert("RGB").resize((320,200)).load()
        def delta(a,b):return max(abs(x-y) for x,y in zip(a,b))
        good=[]
        for i in range(40):
            start=i*8
            def edges(y0,y1):
                return sum(delta(pix[x,y],pix[x+1,y])>20 or delta(pix[x,y],pix[x,y+1])>20
                           for x in range(start,min(start+8,319)) for y in range(y0,y1))
            lower,above=edges(180,199),edges(160,179)
            if lower>=15 and lower>=1.3*above:good.append(i)
        return len(good)>=6 and any(i+1 in good and i+2 in good for i in good)


def deepin_menu_visible(path,expected):
    """Recognize the pinned graphical menu even if another row is selected.

    Recognition is not authorization: only deepin_try_selected allows Return.
    The logo/help regions are unaffected by changing the highlighted entry.
    """
    got=deepin_menu_signature(path)
    if not got or not isinstance(expected,dict) or expected.get("resolution")!=got["resolution"]:return False
    a,b=got["regions"],expected.get("regions")
    if not isinstance(b,list) or len(a)!=len(b):return False
    for i in (2,3):
        if len(a[i])!=len(b[i]):return False
        d=[max(abs(x-y) for x,y in zip(one,two)) for one,two in zip(a[i],b[i])]
        if mean(d)>2 or sum(v>12 for v in d)/len(d)>.02:return False
    return True
