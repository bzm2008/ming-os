"""在本机回环服务上，从首页完成真实 UI 测试。"""
import json, os, tempfile, threading
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
from engine import Studio
from serve import OpenDesignCatalog, local_server

def run(out):
 with tempfile.TemporaryDirectory(prefix='papyrus-ui-') as t:
  studio=Studio(Path(t)/'store');studio.seed()
  def fixture(method, route, request):
   return {'choices':[{'message':{'content':json.dumps({'reply':'这是测试用建议。','proposal':{'kind':'poster','title':'晓风市集','sub':'春日创意手作','theme':'ming'}},ensure_ascii=False)}}]}
  upstream=os.getenv('OD_TEST_BASE')
  server,url=local_server(studio,0,catalog=OpenDesignCatalog(upstream) if upstream else None,transport=fixture)
  t1=threading.Thread(target=server.serve_forever,daemon=True);t1.start()
  try:
   with sync_playwright() as p:
    bare=os.getenv('PAPYRUS_TEST_CHROMIUM')
    browser=p.chromium.launch(executable_path=bare or None,headless=True,args=['--disable-gpu','--disable-dev-shm-usage','--no-zygote','--disable-background-networking'])
    try:
     page=browser.new_page(viewport={'width':1440,'height':930}, accept_downloads=True)
     errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
     page.goto(url,wait_until='networkidle')
     expect(page.locator('#projects .card')).to_have_count(3)
     expect(page.locator('#office-quick button')).to_have_count(4)
     for title in ('文字（Word）','表格（Excel）','演示（PPT）','PDF'):
      expect(page.locator('#office-quick').get_by_role('button',name=title,exact=False)).to_be_visible()
     page.evaluate('Promise.all([...document.images].map(i=>i.decode().catch(()=>{})))')
     page.screenshot(path=str(out/'01-Papyrus 新首页.png'),full_page=True,animations='disabled')
     page.evaluate('''async ()=>{for(const img of document.images){const blob=await (await fetch(img.src)).blob();img.src=await new Promise(resolve=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.readAsDataURL(blob);});} const iconDoc=await(await fetch('icons.svg')).text();const parser=new DOMParser();const standalone=parser.parseFromString(iconDoc,'image/svg+xml').documentElement;standalone.setAttribute('style','display:none');document.body.prepend(document.importNode(standalone,true));for(const e of document.querySelectorAll('use')) e.setAttribute('href',e.getAttribute('href').replace('icons.svg',''));}''')
     import re
     snapshot=re.sub(r'<script\b[^>]*src="studio.js"[^>]*>s*</script>','',page.content())
     snapshot=snapshot.replace('本地验证版','静态设计稿（功能请在应用内试用）')
     (out/'首页导出中间稿.html').write_text(snapshot,encoding='utf-8')
     page.reload(wait_until='networkidle')
     page.locator('#home-prompt').fill('帮我做一张市集海报')
     page.locator('#home-chat button').click()
     expect(page.get_by_role('button',name='确认新建设计')).to_be_visible()
     assert len(studio.list('project'))==3
     page.get_by_role('button',name='确认新建设计').click()
     expect(page.get_by_role('heading',name='晓风市集')).to_be_visible()
     page.get_by_label('标题',exact=True).fill('晓风春日市集')
     page.get_by_role('button',name='保存改动').click()
     expect(page.get_by_role('heading',name='晓风春日市集')).to_be_visible()
     page.get_by_role('button',name='收起').click()
     page.locator('#art').evaluate('i=>i.decode()')
     page.screenshot(path=str(out/'02-编辑设计与导出.png'),full_page=True,animations='disabled')
     page.get_by_role('button',name='保存到素材库').click()
     page.get_by_role('button',name='素材库',exact=True).click()
     expect(page.locator('#asset-cards .card')).to_have_count(1)
     page.get_by_role('button',name='晓风春日市集',exact=False).click()
     expect(page.get_by_role('heading',name='晓风春日市集 · 副本')).to_be_visible()
     with page.expect_download() as info:page.get_by_role('link',name='HTML ↓').click()
     assert '<svg' in Path(info.value.path()).read_text()
     assert not errors, errors
     page.reload(wait_until='networkidle')
     page.get_by_role('button',name='素材库',exact=True).click()
     expect(page.locator('#asset-cards .card')).to_have_count(1)
     if upstream:
      page.get_by_role('button',name='设计系统',exact=True).click()
      page.get_by_role('button',name='查看本机 OpenDesign 设计系统').click()
      page.get_by_role('button',name='Notion',exact=True).click()
      expect(page.locator('#primary-field')).to_have_value('#0075de')
      print('通过：浏览器连接真实 OpenDesign 服务、读取上游设计系统、创建带该配色的可编辑项目')
     print('通过：首页，聊天建议，确认新建，编辑，存入素材库，创建副本，导出，刷新后仍在')
    finally:browser.close()
  finally:server.shutdown();server.server_close()
if __name__=='__main__':
 import sys
 run(Path(sys.argv[1]))
