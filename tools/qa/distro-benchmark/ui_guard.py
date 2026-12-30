"""Evidence-driven non-destructive selection and terminal/desktop gates."""
import re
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
                "welcome to ubuntu" in t and "select your language" in t)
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
    if distro=="deepin" and ("应用商店" in c or "计算机" in c or "文件管理器" in c):return True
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
