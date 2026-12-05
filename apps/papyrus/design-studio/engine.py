"""本地设计工件；只接受结构化内容，不执行模型生成的代码。"""
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
KINDS = {'poster':'图形设计','brand':'品牌物料','slide':'演示文稿','motion':'动态视频'}
SYSTEMS = {'ming': ('铭纸 · 浅绿暖白','#285f47','#76ae91'), 'orchid': ('兰灰 · 编辑排版','#4b4772','#a59abb'), 'dusk': ('暮光 · 暖色发布','#794230','#d28662')}
HEX = re.compile(r'^#[\da-fA-F]{6}$')
ID = re.compile(r'^[\da-f]{32}$')
FIELDS = ('kind','theme','title','sub','primary','accent','art_scale','art_shift','motion_strength')
MARK = {'poster':'图形设计','brand':'品牌物料','slide':'演示文稿','motion':'动态封面'}


def text_field(data, name, length):
    value = data.get(name, '')
    if not isinstance(value, str) or len(value) > length or any(ord(c)<32 and c!='\n' or 0xd800 <= ord(c)<=0xdfff for c in value):
        raise ValueError('内容格式不正确或超出长度限制。')
    return value.strip()


def import_design(text):
    """Read both OpenDesign-style loose Markdown and ROLE: #hex token lines."""
    if not isinstance(text, str) or len(text.encode()) > 180000:
        raise ValueError('设计系统文件过大。')
    aliases = {
        'primary': r'primary(?!\s*(?:background|text))|brand\s+primary|主色',
        'accent': r'accent|highlight|强调色',
    }
    result = {}
    for role, pattern in aliases.items():
        for line in text.splitlines():
            values = re.findall(r'#[0-9a-fA-F]{6}\b', line)
            if values and re.search(r'(?<![\w-])(?:'+pattern+r')(?![\w-])',line,re.I):
                result[role] = values[0].lower()
                break
    if not result:
        raise ValueError('找不到可导入的主色或强调色，请在设计系统里标注颜色角色。')
    if 'primary' not in result:
        result['primary']=result['accent']
    result.setdefault('accent',result['primary'])
    return result


def model_fields(data, base=None):
    if not isinstance(data, dict) or set(data)-set(FIELDS):
        raise ValueError('只接受已登记的设计属性。')
    v={**(base or {}),**data}
    kind=v.get('kind')
    theme=v.get('theme','ming')
    if kind not in KINDS or not isinstance(theme,str) or theme not in SYSTEMS:
        raise ValueError('请选择支持的设计类型和风格。')
    if base and 'theme' in data and data['theme']!=base.get('theme'):
        v={**v,'primary':data.get('primary',SYSTEMS[theme][1]),'accent':data.get('accent',SYSTEMS[theme][2])}
    colors=(v.get('primary',SYSTEMS[theme][1]),v.get('accent',SYSTEMS[theme][2]))
    if any(not isinstance(c,str) or not HEX.fullmatch(c) for c in colors):
        raise ValueError('颜色须为六位色值。')
    bounds=((65,135,100),(-145,145,0),(0,25,13))
    tuning={}
    for key,(low,high,default) in zip(FIELDS[6:],bounds):
        val=v.get(key,default)
        if type(val) is not int or not low<=val<=high:
            raise ValueError('图形尺寸、位置或动效强度超出范围。')
        tuning[key]=val
    return dict(kind=kind,theme=theme,title=text_field(v,'title',42) or KINDS[kind]+'草稿',sub=text_field(v,'sub',120),primary=colors[0],accent=colors[1],**tuning)


class Studio:
    def __init__(self, root):
        self.root=Path(root)
        self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        if self.root.is_symlink() or self.root.stat().st_uid!=os.getuid() or self.root.stat().st_mode & 0o077:
            raise ValueError('工作室数据目录必须是用户自己的私有目录。')
        self.db=self.root/'studio.sqlite'
        with self.connect() as c:
            c.execute('CREATE TABLE IF NOT EXISTS item (id TEXT PRIMARY KEY, type TEXT NOT NULL, rev INTEGER NOT NULL, body TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP)')
            c.execute('CREATE TABLE IF NOT EXISTS initial (id INTEGER PRIMARY KEY)')
    def connect(self):
        c=sqlite3.connect(self.db,timeout=8)
        c.row_factory=sqlite3.Row
        return c
    @staticmethod
    def row(r):
        if not r: raise ValueError('找不到这个项目或素材。')
        return dict(id=r['id'],type=r['type'],rev=r['rev'],created=r['created'],**json.loads(r['body']))
    def list(self,kind):
        with self.connect() as c:
            return [self.row(r) for r in c.execute('SELECT * FROM item WHERE type=? ORDER BY rowid DESC LIMIT 100',(kind,))]
    def get(self,i):
        if not isinstance(i,str) or not ID.fullmatch(i):raise ValueError('项目编号无效。')
        with self.connect() as c:return self.row(c.execute('SELECT * FROM item WHERE id=?',(i,)).fetchone())
    def create(self,data,kind='project'):
        d=model_fields(data)
        i=uuid.uuid4().hex
        with self.connect() as c:c.execute('INSERT INTO item(id,type,rev,body) VALUES(?,?,1,?)',(i,kind,json.dumps(d,ensure_ascii=False)))
        return self.get(i)
    def revise(self,i,rev,data):
        old=self.get(i)
        if old['type']!='project' or type(rev) is not int:raise ValueError('只能更新可编辑项目。')
        d=model_fields(data,{k:old[k] for k in FIELDS if k in old})
        with self.connect() as c:
            if not c.execute('UPDATE item SET body=?,rev=rev+1 WHERE id=? AND rev=?',(json.dumps(d,ensure_ascii=False),i,rev)).rowcount:
                raise ValueError('项目已在别处更新，请重开后再改。')
        return self.get(i)
    def copy(self,i,verb):
        old=self.get(i)
        if (old['type'],verb) not in {('project','asset'),('asset','project')}:raise ValueError('操作对象不匹配。')
        fields={k:old[k] for k in FIELDS if k in old}
        if verb=='project':fields['title']=(fields['title'][:39]+' · 副本')[:42]
        return self.create(fields,verb)
    def seed(self):
        with self.connect() as c:
            if not c.execute('INSERT OR IGNORE INTO initial VALUES(1)').rowcount:return
        for kind,title,sub,theme in [('slide','铭系统产品发布会','品牌叙事 · 演示封面','orchid'),('brand','山茶工作室品牌套件','配色 · 主视觉 · 社媒封面','dusk'),('poster','春谷创作节','图形设计 · 活动主视觉','ming')]:
            self.create(dict(kind=kind,title=title,sub=sub,theme=theme))


def graphic(d):
    p,a=d['primary'],d['accent']
    title=html.escape(d['title'])
    sub=html.escape(d['sub'])
    kind=d['kind']
    shapes={
        'poster': f'<circle cx="1035" cy="340" r="244" fill="{a}"/><circle cx="1035" cy="340" r="182" fill="none" stroke="#f4f6ed" stroke-width="3"/><circle cx="1125" cy="470" r="125" fill="{p}" opacity=".88"/><path d="M760 610Q925 195 1250 465" fill="none" stroke="#fff" stroke-width="4"/>',
        'brand': f'<rect x="800" y="117" width="365" height="440" rx="25" fill="{a}" transform="rotate(9 960 350)"/><rect x="785" y="119" width="350" height="440" rx="24" fill="{p}" transform="rotate(-10 960 350)"/><circle cx="963" cy="337" r="94" fill="none" stroke="#f6eee2" stroke-width="3"/><path d="M916 362L963 289l47 73z" fill="#f6eee2"/>',
        'slide': f'<path d="M680 640L990 122l295 518Z" fill="{a}"/><path d="M895 640l198-315 190 315Z" fill="{p}"/><circle cx="1110" cy="175" r="52" fill="#efceac"/>',
        'motion': f'<circle cx="1055" cy="340" r="239" fill="{p}"/><circle cx="1055" cy="340" r="170" fill="none" stroke="#f0f6ee" stroke-width="4"/><path d="M1020 266L1130 340l-110 74z" fill="{a}"/>'
    }[kind]
    factor=d.get('art_scale',100)/100
    shift=d.get('art_shift',0)
    transforms=f'translate({1000+shift} 340) scale({factor}) translate(-1000 -340)'
    first, second=title, ''
    if len(d['title'])>12:
        first,second=html.escape(d['title'][:12]),html.escape(d['title'][12:24])
    more= '…' if len(d['title'])>24 else ''
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720" width="1280" height="720" role="img" aria-label="{html.escape(d['title'],quote=True)}">
<rect width="1280" height="720" fill="#f4f5ee"/><rect x="30" y="30" width="1220" height="660" rx="22" fill="none" stroke="{a}" stroke-opacity=".55"/>
<path d="M85 591h623" stroke="{a}" stroke-width="2"/><g transform="{transforms}">{shapes}</g>
<g fill="{p}" font-family="Noto Sans CJK SC,sans-serif">
<text x="87" y="126" font-size="21" font-weight="700" letter-spacing="5">纸间工作室　/　{MARK[kind]}</text>
<text x="83" y="331" font-size="58" font-weight="750">{first}</text>
<text x="83" y="411" font-size="58" font-weight="750">{second}{more}</text>
<text x="86" y="518" font-size="25">{html.escape(d['sub'][:26])}{'…' if len(d['sub'])>26 else ''}</text>
<text x="87" y="639" font-size="19" letter-spacing="3">铭纸设计系统　　✦　　01</text>
</g></svg>'''


def render(d,format):
    svg=graphic(d)
    if format=='svg':return svg.encode(),'image/svg+xml'
    if format=='html':
        raw=f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{html.escape(d["title"])}</title><main style="max-width:1280px;margin:auto">{svg}</main></html>'
        return raw.encode(),'text/html'
    if format=='pptx':
        if d['kind']!='slide':raise ValueError('请从演示文稿项目导出。')
        from io import BytesIO
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE
        from pptx.dml.color import RGBColor
        from pptx.util import Inches, Pt
        from pptx.oxml.ns import qn
        from pptx.oxml.xmlchemy import OxmlElement
        r=Presentation();r.core_properties.language='zh-CN'
        style=r._element.find(qn('p:defaultTextStyle'))
        if style is not None:
            par=style.find(qn('a:defPPr'))
            if par is None:par=OxmlElement('a:defPPr');style.insert(0,par)
            run=par.find(qn('a:defRPr'))
            if run is None:run=OxmlElement('a:defRPr');par.append(run)
            run.set('lang','zh-CN')
        r.slide_width=Inches(13.333);r.slide_height=Inches(7.5)
        s=r.slides.add_slide(r.slide_layouts[6])
        s.background.fill.solid();s.background.fill.fore_color.rgb=RGBColor.from_string('F4F5EE')
        for x,y,w,h,shape,col in [(7.1,1.2,4.6,5.3,MSO_SHAPE.ISOSCELES_TRIANGLE,d['accent']), (9.4,3.2,3.35,3.3,MSO_SHAPE.ISOSCELES_TRIANGLE,d['primary'])]:
            factor=d.get("art_scale",100)/100; shift=d.get("art_shift",0)/96
            x=10.4+(x-10.4)*factor+shift;y=3.54+(y-3.54)*factor
            q=s.shapes.add_shape(shape,*map(Inches,[x,y,w*factor,h*factor]));q.fill.solid();q.fill.fore_color.rgb=RGBColor.from_string(col[1:]);q.line.fill.background()
        for txt,y,size in [(d['title'],2.3,37),(d['sub'],4.5,18)]:
            q=s.shapes.add_textbox(Inches(.8),Inches(y),Inches(6.2),Inches(1.6))
            q.text_frame.word_wrap=True;t=q.text_frame.paragraphs[0].add_run();t.text=txt;t._r.get_or_add_rPr().set('lang','zh-CN');t.font.name='Noto Sans CJK SC';t.font.size=Pt(size);t.font.color.rgb=RGBColor.from_string(d['primary'][1:])
        b=BytesIO();r.save(b);return b.getvalue(),'application/vnd.openxmlformats-officedocument.presentationml.presentation'
    if format not in {'png','pdf','mp4'}:
        raise ValueError('不支持这个导出格式。')
    if format=='mp4' and d['kind']!='motion':raise ValueError('请从动态视频项目导出。')
    if not shutil.which('inkscape') or format=='mp4' and not shutil.which('ffmpeg'):
        raise ValueError('导出需要本机安装 Inkscape，视频还需 FFmpeg。')
    with tempfile.TemporaryDirectory(prefix='papyrus-design-') as raw:
        p=Path(raw);src=p/'render.svg'; src.write_text(svg,encoding='utf-8')
        final=p/f'out.{format}'; target=p/'still.png' if format=='mp4' else final
        subprocess.run(['inkscape',str(src),f'--export-filename={target}'],check=True,capture_output=True,timeout=25)
        if format=='mp4':
            peak=1+d.get('motion_strength',13)/100
            subprocess.run(['ffmpeg','-nostdin','-v','error','-loop','1','-i',str(target),'-vf',f"zoompan=z='min(zoom+{(peak-1)/95:.7f},{peak:.2f})':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=96:s=1280x720:fps=24",'-frames:v','96','-threads','2','-pix_fmt','yuv420p','-c:v','libx264','-movflags','+faststart',str(final)],check=True,capture_output=True,timeout=35)
        return final.read_bytes(),{'png':'image/png','pdf':'application/pdf','mp4':'video/mp4'}[format]
