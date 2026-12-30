"""Open installed desktop entries through the same local search users see."""
import json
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


def verify_apps(vm):
    results={}
    # Use different order on UEFI to distinguish a broken preceding app from
    # a shortcut failing after a fixed number of invocations.
    ordered = TARGETS if vm.firmware=='bios' else TARGETS[7:]+TARGETS[:7]
    trigger='shortcut'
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
        (vm.out/'app-launch.json').write_text(json.dumps(results,indent=2))
        vm.key('alt+f4')
        time.sleep(2.5)
    missing=[k for k,r in results.items() if not r['seen']]
    if missing:
        raise RuntimeError('unverified app windows: '+','.join(missing))
