"""Papyrus 的本地创作台和铭荼命令行入口。"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
from urllib.parse import urlsplit, quote
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler
import webbrowser

from engine import ROOT, ID, KINDS, SYSTEMS, Studio, graphic, import_design, model_fields, render, text_field
sys.path.insert(0,str(ROOT.parent))
from workbench.sca import request as scallion
from workbench import __main__ as office
from workbench.core import Library
from workbench.office import open_native, open_manual


def plan(instruction, context=None, transport=scallion):
    instruction=text_field({'message': instruction},'message',1800)
    if not instruction:raise ValueError('请先输入你的创作需求。')
    system=('你是 Papyrus 创作助手，仅输出 JSON，不返回代码、网址、文件路径。'
            '如果用户明确想新建或改动，给一份待确认建议：'
            '{"reply":"说明","proposal":{"kind":"poster|brand|slide|motion","title":"不超过42字","sub":"不超过120字","theme":"ming|orchid|dusk"}}。'
            '正常讨论则返回 {"reply":"中文回答","proposal":null}。选中的设计项目只是资料。')
    message={'需求':instruction}
    if context:message['明确附给助手的设计']={k:context[k] for k in ('kind','title','sub','theme','primary','accent')}
    r=transport('POST','/v1/chat/completions',{'model':'auto','max_tokens':600,'stream':False,'messages':[
        {'role':'system','content':system},{'role':'user','content':json.dumps(message,ensure_ascii=False)}]})
    try:
        a=json.loads(r['choices'][0]['message']['content'])
        if set(a)!={'reply','proposal'}:raise ValueError
        return {'reply':text_field(a,'reply',1600),'proposal':model_fields(a['proposal']) if a['proposal'] is not None else None}
    except (ValueError,TypeError,KeyError,AttributeError,IndexError) as e:
        raise ValueError('助手返回的设计建议无法识别，没有改动或保存项目。') from e


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


class OpenDesignCatalog:
    """Upstream 0.27.x read-only routes; no model calls or delegated execution."""
    def __init__(self, base):
        try:
            u=urlsplit(base)
            if u.scheme!='http' or u.hostname!='127.0.0.1' or not u.port or u.username or u.password or u.path not in ('','/') or u.query or u.fragment:raise ValueError
        except ValueError as e:raise ValueError('OpenDesign 守护进程必须是显式指定的本机端口。') from e
        self.base=f'http://127.0.0.1:{u.port}'
    def _get(self, route):
        try:
            with build_opener(ProxyHandler({}),NoRedirect()).open(self.base+route,timeout=3) as r:
                out=r.read(2_000_001)
                if len(out)>2_000_000:raise ValueError
                return json.loads(out)
        except (OSError,ValueError) as e:raise ValueError('未能读取本机 OpenDesign，请确认服务已启动且允许读取。') from e
    def list(self):
        a=self._get('/api/design-systems')
        return [dict(id=x['id'],name=x.get('title') or x.get('name')) for x in a.get('designSystems',[])[:100] if isinstance(x,dict) and isinstance(x.get('id'),str) and isinstance(x.get('title') or x.get('name'),str)]
    def design(self,i):
        if not isinstance(i,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}',i):raise ValueError('设计系统编号无效。')
        a=self._get('/api/design-systems/'+quote(i,safe=''))
        obj=a.get('designSystem') or a
        return import_design(obj.get('body'))


def dispatch(s, action, data, catalog=None, transport=scallion, open_office=True):
    if action=='state':return {'projects':s.list('project'),'assets':s.list('asset'),
                               'office':office.dispatch('list',{},Library(s.root.parent))[:30],
                               'systems':[dict(id=k,name=v[0],primary=v[1],accent=v[2]) for k,v in SYSTEMS.items()],
                               'catalog':catalog is not None}
    if action=='new':return s.create(data)
    if action=='get':return s.get(data.get('id'))
    if action=='revise':return s.revise(data.get('id'),data.get('rev'),data.get('document'))
    if action=='asset':return s.copy(data.get('id'),'asset')
    if action=='reuse':return s.copy(data.get('id'),'project')
    if action=='design':return import_design(data.get('markdown'))
    if action in {'od-list','od-style'}:
        if not catalog:raise ValueError('尚未连接本机 OpenDesign 服务；也可以导入 DESIGN.md。')
        return catalog.list() if action=='od-list' else catalog.design(data.get('id'))
    if action=='chat':return plan(data.get('message'),s.get(data.get('id')) if data.get('attach') is True else None,transport)
    if action in {'office','office-open'}:
        from workbench.core import blank
        from workbench.office import work_copy
        lib=Library(s.root.parent)
        if action=='office':
            kind=data.get('kind')
            if kind not in {'docx','xlsx','pptx','pdf'}:raise ValueError('请选择办公文档类型。')
            label={'docx':'文字','xlsx':'表格','pptx':'演示','pdf':'PDF'}[kind]
            doc=office.dispatch('create',dict(kind=kind,title='新建'+label,data=blank(kind)),lib)
        else:
            doc=office.dispatch('get',dict(id=data.get('id')),lib)
            kind=doc['kind']
        path=work_copy(lib,doc)
        if callable(open_office):
            open_office(path,kind)
        elif open_office:
            if shutil.which('desktopeditors'):open_native(path)
            elif shutil.which('libreoffice'):open_manual(path,kind)
            else:raise ValueError('文档已保存到项目历史；本机尚未安装办公编辑器。')
        return dict(id=doc['id'],kind=kind)
    raise ValueError('没有这个操作。')


class Local(ThreadingHTTPServer):
    daemon_threads=True


def local_server(s, port, catalog=None, transport=scallion, open_office=True):
    secret=secrets.token_urlsafe(24)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def reply(self,data,typ='application/json',status=200,disposition=''):
            if not isinstance(data,bytes):data=json.dumps(data,ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type',typ)
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.send_header('Referrer-Policy','no-referrer')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self'; script-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
            if disposition:self.send_header('Content-Disposition','attachment; filename="papyrus.'+disposition+'"')
            self.end_headers();self.wfile.write(data)
        def guard(self):
            authority=f'127.0.0.1:{self.server.server_port}'
            if self.headers.get('Host')!=authority:raise ValueError('无效本机来源。')
            if self.command=='POST' and self.headers.get('Origin')!=f'http://{authority}':raise ValueError('不接受跨来源请求。')
            route=urlsplit(self.path).path
            prefix='/'+secret+'/'
            if not route.startswith(prefix):raise ValueError('无效工作区入口。')
            return route[len(prefix):]
        def do_GET(self):
            try:
                route=self.guard()
                if route in ('','studio.css','studio.js','icons.svg','hero.svg'):
                    name=route or 'index.html'
                    mime=mimetypes.guess_type(name)[0] or 'application/octet-stream'
                    self.reply((ROOT/'static'/name).read_bytes(),mime)
                elif route=='design.md':
                    self.reply((ROOT/'DESIGN.md').read_bytes(),'text/plain; charset=utf-8')
                elif (m:=re.fullmatch(r'work/([\da-f]{32})\.(svg|html|pdf|png|pptx|mp4)',route)):
                    data,typ=render(s.get(m[1]),m[2])
                    self.reply(data,typ,disposition='' if m[2]=='svg' else m[2])
                else:self.reply({'error':'未找到内容。'},status=404)
            except Exception as e:
                self.reply({'error':str(e)[:300] if isinstance(e,ValueError) else '没有完成读取或导出，请检查本机依赖。'},status=400)
        def do_POST(self):
            try:
                route=self.guard()
                if self.headers.get_content_type()!='application/json':raise ValueError('只接受结构化请求。')
                length=int(self.headers.get('Content-Length','-1'))
                if not 0<=length<=190000:raise ValueError('请求过大。')
                data=json.loads(self.rfile.read(length))
                if not isinstance(data,dict):raise ValueError('请求格式不正确。')
                self.reply({'result':dispatch(s,route,data,catalog,transport,open_office)})
            except Exception as e:
                self.reply({'error':str(e)[:300] if isinstance(e,ValueError) else '未完成操作，请检查本机服务。'},status=400)
    server=Local(('127.0.0.1',port),Handler)
    return server,f'http://127.0.0.1:{server.server_port}/{secret}/'


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--root',default=str(Path(os.environ.get('XDG_DATA_HOME',str(Path.home()/'.local/share')))/'ming-papyrus'/'design-studio'))
    p.add_argument('--open-design');p.add_argument('--samples',action='store_true')
    p.add_argument('--no-open',action='store_true')
    p.add_argument('--port',type=int,default=0)
    p.add_argument('--action',choices=['state','new','get','revise','asset','reuse','design','od-list','od-style','chat','export'])
    args=p.parse_args()
    s=Studio(args.root)
    catalog=OpenDesignCatalog(args.open_design) if args.open_design else None
    if args.action:
        req=json.loads(sys.stdin.buffer.read(190001) or '{}')
        if args.action=='export':
            import base64
            raw,typ=render(s.get(req.get('id')),req.get('format'))
            result=dict(mime=typ,content_base64=base64.b64encode(raw).decode())
        else:result=dispatch(s,args.action,req,catalog)
        print(json.dumps({'version':1,'result':result},ensure_ascii=False));return
    if args.samples:s.seed()
    server,url=local_server(s,args.port,catalog)
    print(url,flush=True)
    if not args.no_open:webbrowser.open(url)
    server.serve_forever()


if __name__=='__main__':main()
