"""Open installed desktop entries through the same local search users see."""
import hashlib
import json
from pathlib import Path
import re
import time

TARGETS = (
    ('care','快速体检|开始体检|电脑体检|启动管理|缓存清理'),
    ('monitor','全部进程|进程名称|资源趋势|应用窗口|搜索进程|进程数'),
    ('backup','给重要文件留一份副本|预览文件|要备份的文件夹|备份与恢复|备份到'),
    ('migrate','Windows迁移|选择用户|Windows用户|迁移文件|只读迁移'),
    ('reader','打开PDF|PDF阅读器|批注|铭阅'),
    ('share','手机和电脑|开启互传|手机互传|选择电脑所在的局域网'),
    ('ime','铭言输入法|候选窗|试打框|拼音与中州韵'),
    ('calculator','计算器|本次计算记录|清除|退格'),
    ('checksum','文件校验|待校验文件|SHA-?256|校验值'),
    ('updates','软件与系统更新|检查更新|系统详情|软件源索引'),
    ('compat','Windows应用兼容|原生版本|使用Wine|兼容环境'),
    ('feedback','错误反馈|我的反馈|报告内容|保存到本机'),
    ('mediaassist','字幕与摘要|选择媒体|生成字幕|语音转写|字幕编辑|转写片段'),
    ('notes','全部便签|便签与待办|新建便签'),
    ('calendar','日历提醒|日历与提醒|添加提醒|新建提醒'),
    ('photos','照片|打开图片|图片文件夹'),
    ('video','本地播放|外挂字幕|尚未选择视频'),
    ('archive','压缩解压|压缩与解压|解压缩|新建压缩包|选择压缩包'),
    ('print','打印扫描|打印与扫描|打开打印机|扫描文档'),
)


MONITOR_QUERY='mingmonitor'
SEARCH_PATTERN=r'智能搜索|本机检索|搜索应用、文件|整理桌面图片|试试.*Wi-Fi|总结文档'
HEADER=(306,108,545,145)
QUERY=(353,157,820,200)
RESULT=(369,282,918,308)
PANEL=(306,105,970,349)



def monitor_query_without_caret(image):
    # Only the synthetic QA snapshot's fixed text strip. Exclude the right
    # clear button from OCR, preserve the entire real text area. Actual
    # candidate21 screenshot: 2-column, 25px caret at x464–465; the
    # letters are ~13px. A unique narrow, isolated long vertical line may
    # be the caret; anything else is left unchanged and must pass exact OCR.
    if image.size!=(1280,800):return image
    crop=image.crop(QUERY).convert('RGB');px=crop.load();groups=[];columns=[]
    for x in range(crop.width):
        run=best=end=0
        for y in range(4,39):
            if max(px[x,y])<160:
                run+=1
                if run>best:best=run;end=y
            else:run=0
        if 22<=best<=27 and end-best+1<=10 and end>=29:
            columns.append((x,end-best+1,end))
    for col in columns:
        if not groups or col[0]!=groups[-1][-1][0]+1:groups.append([])
        groups[-1].append(col)
    if len(groups)!=1 or not 1<=len(groups[0])<=2:return image
    group=groups[0];lo,hi=group[0][0],group[-1][0];y0=min(t[1] for t in group);y1=max(t[2] for t in group)
    # The adjacent columns must be blank across the span—do not delete
    # a connected glyph stem or long punctuation from the literal text.
    if not (1<=lo<=hi<crop.width-1 and all(sum(max(px[x,y])<160 for y in range(y0,y1+1))<=2 for x in (lo-1,hi+1))):return image
    for x in range(lo,hi+1):
        for y in range(y0,y1+1):px[x,y]=px[hi+1,y]
    result=image.convert('RGB');result.paste(crop,(QUERY[0],QUERY[1]));return result

def monitor_exact_query(value):
    # Only OCR whitespace is not data. Keep letters, punctuation and spelling
    # exact so 'mingmonitorx' or 'ming-monitor' cannot become this identifier.
    return re.sub(r'\s+','',value).casefold()==MONITOR_QUERY


def monitor_exact_result(value):
    # A title is one string, not two keyword sightings. The actual Gtk heading
    # contains a middle dot. Chinese OCR can render that one separator as a
    # full stop or omit it. Never remove punctuation inside either title word.
    title=re.sub(r'\s+','',value)
    return bool(re.fullmatch(r'铭察[·•・。.]?任务管理器',title))


def monitor_window_text_ok(value):
    # OCR is visual corroboration only. The narrow QA witness also requires a
    # separately owned, focused monitor window observed after the real Enter.
    return bool(re.search(dict(TARGETS)['monitor'],value,re.I)) and not (
        '智能搜索' in value and '本机检索' in value
    )


def monitor_match_frame(image, read_ocr=None, selected_count=None):
    # Diagnostic *before* Enter. A returned desktop frame or a stale result
    # isn't a launched-monitor failure. Match the exact ordinary UI identity.
    if image.size != (1280,800):
        return 'geometry'
    if read_ocr is None:
        from update_gui import ocr as read_ocr
    if selected_count is None:
        from update_gui import color
        # Normal light-theme selected results use the shipped #daf2e9.
        selected_count=lambda im:color(im,(307,270,973,336),(218,242,233),tolerance=14)[1]
    header=read_ocr(image,HEADER,lang='chi_sim+eng',mode=7,scale=2)
    if '智能搜索' not in header or '本机检索' not in header:
        return 'search-not-visible'
    query=read_ocr(monitor_query_without_caret(image),QUERY,lang='eng',mode=7,scale=3)
    if not monitor_exact_query(query):
        return 'query-not-exact'
    result=read_ocr(image,RESULT,lang='chi_sim+eng',mode=7,scale=3)
    if not monitor_exact_result(result):
        return 'different-result'
    if selected_count(image)<6500:
        return 'result-not-selected'
    return 'ready'


def monitor_same_surface(before, after):
    from PIL import ImageChops
    if before.size!=after.size or before.size!=(1280,800):
        return False
    a,b=(im.crop(PANEL).convert('RGB') for im in (before,after))
    # Permit only small caret/paint transitions, not a lost/moved search panel.
    delta=ImageChops.difference(a,b).convert('L')
    changed=sum(delta.histogram()[12:])
    return changed<=int(a.width*a.height*.005)



def monitor_header_same(before,after):
    from PIL import ImageChops
    if before.size!=after.size or before.size!=(1280,800):return False
    a,b=(x.crop(HEADER).convert('RGB') for x in (before,after))
    delta=ImageChops.difference(a,b).convert('L')
    # The header has no caret or query text. A moving/closed search panel is
    # diagnostic even when a later screenshot happens to land on the desktop.
    return sum(delta.histogram()[14:])<=int(a.width*a.height*.025)

def monitor_input_trace(vm,number,header_same=None):
    from PIL import Image
    if number not in (1,2):raise ValueError('invalid monitor trace attempt')
    header_same=header_same or monitor_header_same
    prefix='monitor-input-'+str(number)+'-'
    start=vm.capture(prefix+'00-before')
    record=[dict(stage='before',sha256=hashlib.sha256(start.read_bytes()).hexdigest(),same_header=True)]
    with Image.open(start) as first:
        for index,key in enumerate(('ctrl+a',*MONITOR_QUERY),1):
            stage='select' if index==1 else 'key-%02d'%(index-1)
            vm.key(key)
            frame=vm.capture(prefix+'%02d-'%index+stage)
            with Image.open(frame) as now: same=header_same(first,now)
            record.append(dict(stage=stage,sha256=hashlib.sha256(frame.read_bytes()).hexdigest(),same_header=same))
            # Avoid typing further into an unknown surface; never turn an
            # early disappearance into a later successful first pass.
            if not same:break
    return record

def monitor_preflight(vm,trigger,check=None,stable=None,max_attempts=2,trace=None):
    from PIL import Image
    check=check or monitor_match_frame
    stable=stable or monitor_same_surface
    trace=trace or monitor_input_trace
    if max_attempts not in (1,2):raise ValueError('invalid monitor preflight budget')
    attempts=[]
    for number in range(1,max_attempts+1):
        if number==2:
            # If the first attempt still has the panel, close it with normal
            # Escape. If it disappeared, do not send unrelated keys.
            if attempts[0].get('panel_visible',False):
                vm.key('esc')
                time.sleep(.7)
            if trigger=='shortcut':vm.key('meta_l+spc')
            else:vm.click(103,vm.size[1]-46)
            try:
                vm.wait('finder-monitor-retry',SEARCH_PATTERN,10,1)
            except RuntimeError as err:
                if str(err)!='timed out at finder-monitor-retry':raise
                path=vm.capture('match-monitor-retry-absent')
                attempts.append(dict(attempt=number,state='retry-search-absent',
                                     frame_sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
                return False,attempts
        keys=trace(vm,number)
        time.sleep(.95)
        label='match-monitor' if number==1 else 'match-monitor-retry'
        path=vm.capture(label)
        with Image.open(path) as first:
            state=check(first)
            row=dict(attempt=number,state=state,frame_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                     panel_visible=state not in ('geometry','search-not-visible'),input_trace=keys)
            if keys and not keys[-1]['same_header']:
                row['state']='input-surface-lost'
            if row['state']=='ready':
                # The OCR can take seconds. Observe again immediately; never
                # type Return into the desktop if the panel disappeared.
                confirm=vm.capture(label+'-confirmed')
                row['confirm_sha256']=hashlib.sha256(confirm.read_bytes()).hexdigest()
                with Image.open(confirm) as last:
                    if not stable(first,last):
                        row['state']='focus-changed'
                        # Only a known still-visible search panel may be closed
                        # for the controlled next attempt.
                        row['panel_visible']=check(last) not in ('geometry','search-not-visible')
        attempts.append(row)
        if row['state']=='ready':return True,attempts
    return False,attempts


def verify_apps(vm):
    results={}
    # Use different order on UEFI to distinguish a broken preceding app from
    # a shortcut failing after a fixed number of invocations.
    ordered = TARGETS if vm.firmware=='bios' else TARGETS[7:]+TARGETS[:7]
    trigger='shortcut'
    monitor_recovered=False
    for name,pattern in ordered:
        # Distinguish a missed shortcut from a missing application. Record
        # every retry with the unmodified display; never start the app directly.
        for attempt in (1,2):
            if trigger=='shortcut':
                vm.key('meta_l+spc')
            else:
                vm.click(103,vm.size[1]-46)
            try:
                vm.wait('finder',r'智能搜索|本机检索|搜索应用、文件|整理桌面图片|试试.*Wi-Fi|总结文档',10,1)
                break
            except RuntimeError as err:
                if attempt==2 or str(err)!='timed out at finder':
                    raise
                vm.capture('shortcut-retry-'+name)
                print('No search after',trigger,name,flush=True)
                trigger='dock' if trigger=='shortcut' else 'shortcut'
        preflight=None
        if name=='monitor':
            verified,preflight=monitor_preflight(vm,trigger,max_attempts=3-attempt)
            if not verified:
                results[name]=dict(seen=False,trigger=trigger,attempts=attempt+len(preflight)-1,
                                   prelaunch=preflight,enter_sent=False)
                (vm.out/'app-launch.json').write_text(json.dumps(results,indent=2))
                # No application window has been authorized by the observed
                # query; avoid sending Return or Alt+F4 into an unknown surface.
                if preflight[-1].get('panel_visible',False):
                    vm.key('esc')
                time.sleep(1)
                continue
            monitor_recovered=len(preflight)>1
            attempt+=len(preflight)-1
        else:
            vm.key('ctrl+a')
            for letter in 'ming'+name:
                vm.key(letter)
            time.sleep(.95)
            vm.capture('match-'+name)
        vm.key('ret')
        start=time.monotonic()
        try:
            text=vm.wait('app-'+name,pattern,13,1.3)
            if '询问AI' in text and '本机检索' in text:
                raise RuntimeError('still in search')
            results[name]=dict(seen=True,trigger=trigger,attempts=attempt,observed_after_seconds=round(time.monotonic()-start,2))
        except RuntimeError:
            # finder.png will be overwritten by the next app. Preserve the
            # identified launcher *before* the synthetic query, alongside
            # match-<app> and app-<app>. No second launch or relaxed OCR.
            (vm.out / ('finder-before-' + name + '.png')).write_bytes((vm.out / 'finder.png').read_bytes())
            results[name]=dict(seen=False,trigger=trigger,attempts=attempt)
        if preflight is not None:results[name].update(prelaunch=preflight,enter_sent=True)
        (vm.out/'app-launch.json').write_text(json.dumps(results,indent=2))
        vm.key('alt+f4')
        time.sleep(2.5)
        if name=='care':vm.capture('monitor-before-search-care-dismissed')
    missing=[k for k,r in results.items() if not r['seen']]
    if missing:
        raise RuntimeError('unverified app windows: '+','.join(missing))
    if monitor_recovered:
        # Preserve strict first-pass baseline: a recovery is a useful
        # diagnosis, not permission to promote the initial failed check.
        raise RuntimeError('intermittent monitor search preflight recovered')
