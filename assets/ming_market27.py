"""Offline store presentation. These hints never supply products, sources or permissions."""

import functools
import re
import unicodedata


OFFICE = "办公文档"
CHAT = "聊天社交"
TEAM = "会议协作"
AI = "AI效率"
REMOTE = "远程控制"
CLOUD = "网盘与下载"
MEDIA = "影音娱乐"
BROWSER = "浏览器"
TOOLS = "输入法与系统工具"
LEARN = "学习教育"
DESIGN = "创作设计"
DEV = "开发编程"
GAME = "游戏"
FINANCE = "财经行情"
OTHER = "其他"
CATEGORIES = (OFFICE, CHAT, TEAM, AI, REMOTE, CLOUD, MEDIA, BROWSER, TOOLS, LEARN, DESIGN, DEV, GAME, FINANCE, OTHER)

# Only editorial order. Never infer popularity, availability or trust from membership.
DAILY = (
    "wechat", "qq", "wps", "uuyc", "workbuddy", "tencent-meeting", "feishu", "dingtalk",
    "baidunetdisk", "todesk", "sunlogin", "wecom", "qqmusic", "netease-cloud-music",
    "tencent-docs", "quark", "alipan", "youdao-note", "youdao-dict", "nutstore", "xmind",
    "tianyi-cloud", "foxit", "sogou-pinyin", "thunder", "bilibili", "codebuddy", "trae",
    "qwenwork", "kimi", "doubao", "deepseek", "qianwen", "ima", "youku", "iqiyi",
    "tencent-video", "douyin", "steam-installer", "blender", "meitu", "pixso", "zwcad", "vscode",
    "seewo", "chaoxing", "zhihuishu", "jianying",
    "quark-browser", "qq-browser", "360-secure-browser", "uc-browser", "uc-drive", "weiyun", "115life",
    "china-mobile-cloud", "123-cloud",
)
_PRIORITY = {key: n for n, key in enumerate(DAILY)}

# Explicit, local vocabulary instead of sending queries to a transliteration service.
_GROUP_WORDS = {
    OFFICE: "办公 office bangong bangongwendang bgwd wendang",
    CHAT: "聊天 社交 即时通讯 chat liaotian shejiao ltsj",
    TEAM: "会议 协作 协同 办公 视频会议 meeting huiyi xiezuo hyxz",
    AI: "人工智能 智能助手 助理 ai助手 aixiaolv rengongzhineng",
    REMOTE: "远程桌面 远控 远程协助 remote desktop yuancheng yuanchengkongzhi yckz",
    CLOUD: "wangpanyuxiazai xiazai download",
    MEDIA: "影音 媒体 娱乐 media yingyin yule yyyl",
    BROWSER: "浏览器 上网 网页 browser liulanqi llq",
    TOOLS: "工具 系统工具 utility gongju xitonggongju xtgj",
    LEARN: "学习 教育 education xuexi jiaoyu xxjy",
    DESIGN: "设计 创作 图形 design sheji chuangzuo czsj",
    DEV: "开发 编程 coding development kaifa biancheng kfbc",
    GAME: "游戏 game youxi yx",
    FINANCE: "财经 金融 股票 行情 资讯 finance caijing jinrong gupiao hangqing",
}
# Don't make every utility match 输入法 or every downloader match 网盘.
_TOPIC_WORDS = {
    "输入法": "输入法 拼音 键盘输入 shurufa srf pinyin",
    "网盘": "网盘 云盘 云存储 云空间 网盘同步 wangpan yunpan wp yp cloud drive",
    "音乐": "音乐 听歌 歌曲 播放器 yinyue tingge music",
    "视频": "视频 影视 电影 shipin video",
}

# Each row describes a purpose, never an endorsement. The catalog's actual name is
# retained, including Wine/third-party qualifiers and original capitalization.
_INFO = {}


def _add(groups, rows):
    for key, purpose, aliases in rows:
        _INFO[key] = (groups, purpose, aliases)


_add((OFFICE,), (
    ("onlyoffice", "文档套件", "ONLY OFFICE ONLYOFFICE Desktop Editors 文档套件 办公套件 办公文档 表格 演示"),
    ("shimo-office", "本地文档编辑", "石墨Office Shimo Office shimoffice 石墨办公 单机办公 Linux"),
    ("siyuan", "双链笔记与知识库", "思源笔记 思源 双链笔记 笔记管理 Markdown siyuan siyuanbiji sybj"),
    ("typora", "Markdown 编辑器", "Markdown 编辑器 文档编辑 文稿写作 Markdown 写作 typora"),
    ("wps", "金山办公", "WPS Office 办公 wps办公 金山WPS WPS金山 金山软件 金山文档 表格 演示 文字 jinshan jinshanbangong jsbg kingsoft"),
    ("papyrus", "文档工作台", "文档 表格 PDF 演示 文稿"),
    ("libreoffice", "开源办公套件", "文字 文档 表格 幻灯片 演示 Writer Calc Impress"),
    ("foxit", "PDF 阅读与处理", "福昕 阅读器 fuxin fx"),
    ("youdao-note", "云端笔记", "有道云笔记 网易 有道笔记 youdaoyunbiji ydybj ynote"),
    ("xmind", "思维导图", "脑图 mindmap siweidaotu swdt"),
    ("obsidian", "知识库与笔记", "双链笔记 Markdown"),
    ("yank-note", "Markdown 笔记", "文档编辑"),
    ("marktext", "Markdown 编辑器", "文本写作"),
    ("saber", "手写笔记", "手写 写字 手绘 手写板 课堂笔记 学习 作业 笔记 shouxie biji shouxie bi ji shouxiebiji"),
    ("note-gen", "笔记整理", "NoteGen 本地笔记 笔记整理 随手记 文档 写作 AI 笔记 biji bijizhengli suishouji note gen"),
    ("inknote", "Markdown 写作", "InkNote ink note 本地笔记 写作 文本编辑 作文 文稿 Markdown biji xiezuo wenben"),
    ("noteboard", "本地笔记", "NoteBoard note board 笔记 文档整理 资料管理 biji wendang ziliaozhengli"),
    ("simple-scan", "扫描文档与照片", "扫描仪 saomiaoyi"),
    ("io.github.mihnea_radulescu.quickpdfjoin", "PDF 合并", "合并 PDF 拼接"),
))
_add((OFFICE, TEAM), (
    ("tencent-docs", "在线协作文档", "腾讯文档 腾讯表格 tencent docs tengxunwendang txwd"),
    ("dingtalk-docs", "在线文档与团队知识库", "钉钉文档 钉钉表格 钉钉云文档 dingdingwendang ddwd"),
    ("feishu-docs", "在线文档与协作表格", "飞书文档 飞书云文档 飞书表格 feishuwendang fswd"),
    ("kingsoft-docs", "在线协作文档", "金山文档 WPS云文档 金山云文档 kdocs jinshanwendang jswd"),
    ("shimo-docs", "在线协作文档", "石墨文档 石墨表格 Shimo shimowendang smwd"),
    ("yuque", "文档与团队知识库", "语雀 蚂蚁知识库 Yuque yuque yq"),
    ("drawio-desktop", "流程图绘制", "流程图 思维导图 diagrams.net"),
))
_add((CHAT,), (
    ("wechat", "聊天与文件传输", "微信 腾讯 WeChat weixin wx"),
    ("qq", "腾讯聊天", "腾讯QQ 消息 群聊 好友 tencent tengxunqq"),
    ("telegram-desktop", "即时通信", "电报 Telegram"),
))
_add((TEAM, CHAT), (
    ("wecom", "企业通讯与协作", "企业微信 企微 企业沟通 qiyeweixin qywx qiwei wxwork"),
    ("feishu", "团队沟通与协作文档", "飞书 飞书Lark 字节跳动 Lark feishu fs"),
    ("dingtalk", "团队沟通与考勤", "钉钉 钉钉DingTalk 阿里 DingTalk dingding dd"),
))
_add((TEAM,), (
    ("tencent-meeting", "在线会议与屏幕共享", "腾讯会议 腾讯开会 VooV Meeting wemeet tengxunhuiyi txhy"),
    ("zoom", "视频会议", "在线会议 开会"),
))
_add((AI, OFFICE), (
    ("workbuddy", "腾讯 AI 办公助手", "腾讯 腾讯WorkBuddy tengxunworkbuddy 办公 智能助手 work buddy wb tengxun bangongzhushou"),
    ("qwenwork", "千问办公", "通义千问 阿里 qwen work qianwenbangong qwbg"),
    ("qwenwork-web", "云端 AI 办公", "千问办公网页 千问办公网页版 QwenWork web qwenworkweb"),
    ("ima", "腾讯智能知识库", "腾讯 知识库 ima.copilot"),
))
_add((AI,), (
    ("cherrystudio", "智能对话与AI工作台", "Cherry Studio CherryStudio 樱桃工作室 智能对话 AI助手 AI 对话 yingtaogongzuoshi"),
    ("ming-tea", "个人智能助理", "铭荼 mingtu mt ming tea"),
    ("kimi", "智能助手", "月之暗面 智能问答"),
    ("doubao", "智能助手", "豆包 字节跳动 doubao db"),
    ("deepseek", "智能问答", "深度求索 深度搜索 shenduqiusuo sdqs"),
    ("deepseek-harness", "智能任务与本地工作区", "DeepSeek Harness DSH 深度求索 Harness 智能任务 deepseekharness"),
    ("kimi-code", "智能编程", "Kimi Code Desktop 月之暗面 编程 AI 编程 kimicode"),
    ("qianwen", "智能问答", "千问 通义千问 qwen tongyiqianwen tyqw"),
))
_add((FINANCE,), (
    ("eastmoney", "公开行情与财经资讯", "东方财富 东财 Eastmoney dongfangcaifu dfcf 行情中心"),
    ("tonghuashun", "行情软件", "同花顺 10jqka tonghuashun ths"),
    ("tonghuashun-data", "公开行情与市场数据", "同花顺行情 同花顺数据中心 tonghuashunhangqing"),
    ("dazhihui", "金融信息软件", "大智慧 dazhihui DZH"),
    ("tongdaxin", "行情软件", "通达信 tongdaxin TDX"),
))
_add((REMOTE,), (
    ("uuyc", "网易远程控制", "网易UU远程 UU远控 网易远程 网易UU uuyuancheng wangyiuuyuancheng netease"),
    ("todesk", "远程桌面", "远程控制 ToDesk远程 to desk td"),
    ("sunlogin", "远程控制", "贝锐 向日葵 贝锐向日葵 xiangrikui xrk oray"),
    ("remmina", "远程桌面", "RDP VNC SSH"),
    ("x2goclient", "远程桌面", "X2Go Linux 桌面"),
    ("rustdesk", "远程桌面", "rust desk"),
    ("crossdesk", "远程桌面", "cross desk CrossDesk远程 CrossDesk远控"),
))
_add((CLOUD, CHAT), (
    ("localsend", "局域网互传", "局域网 互传 本地传输 文件传输 隔空投送 手机传文件 同网互传 local send juyuwang huchuan ju yu wang hu chuan jywhc"),
))
_add((CLOUD,), (
    ("baidunetdisk", "网盘存储与分享", "百度网盘 百度云 百度云盘 baiduwangpan bdwp baiduyun baidu netdisk"),
    ("alipan", "网盘存储与分享", "阿里云盘 阿里网盘 aliyundrive aliyunpan alyp 阿里巴巴"),
    ("quark", "网盘存储与分享", "夸克网盘 夸克云盘 kuake kuakewangpan quark drive quarkdrive kkwp kk"),
    ("uc-drive", "网盘存储与分享", "UC网盘 UC云盘 uc drive ucdrive ucwangpan ucwp"),
    ("weiyun", "网盘存储与分享", "腾讯微云 微云 腾讯网盘 微云网盘 weiyun tengxunweiyun txwy"),
    ("115life", "网盘存储与分享", "115生活 115网盘 115云盘 115life 115wangpan"),
    ("china-mobile-cloud", "网盘存储与分享", "中国移动 云盘 移动云盘 移动彩云 和彩云 139云盘 zhongguoyidongyunpan yidongyunpan ydcaiyun hecaiyun"),
    ("123-cloud", "网盘存储与分享", "123网盘 123云盘 一二三云盘 123pan 123wangpan 123yunpan yiersanyunpan"),
    ("nutstore", "网盘同步", "坚果云 坚果网盘 jianguoyun jgy"),
    ("tianyi-cloud", "网盘存储与分享", "中国电信 天翼云盘 tianyiyunpan tyyp cloud189"),
    ("thunder", "下载管理", "迅雷 xunlei xl"),
    ("motrix", "下载管理", "批量下载"),
    ("openlist-desktop", "文件列表管理", "网盘 多存储管理"),
    ("filezilla", "文件传输", "FTP SFTP 上传下载"),
    ("qbittorrent", "种子下载", "BT 下载 磁力"),
    ("biglybt", "种子下载", "BT 下载"),
    ("ming-share", "手机互传", "铭传 局域网传输 mingchuan"),
))
_add((TOOLS, AI), (
    ("handy", "语音输入", "Handy 听写 本地转写 口述 录音转文字 离线 输入法 yuyin yuyinshuru tingxie"),
))
_add((MEDIA, AI), (
    ("vibe", "录音转文字", "Vibe 语音 音频转写 会议 录音转文字 字幕 听写 视频 字幕整理 语音识别 zhuanxie luyin zimu"),
))
_add((MEDIA,), (
    ("ming-music", "本地音乐与歌单", "听岚音乐 听岚 tinglan tinglanyinyue tlyy"),
    ("cocomusic", "音乐播放器", "CoCo Music 本地歌曲"),
    ("qqmusic", "音乐播放", "QQ音乐 腾讯音乐 QQ music qqyinyue qqyy"),
    ("netease-cloud-music", "音乐播放", "网易云音乐 网易云 网易音乐 wangyiyun wangyiyunyinyue wyy wyyyy netease cloud music"),
    ("bilibili", "视频与动画", "哔哩哔哩 B站 哔站 bilibili bzhan blbl"),
    ("youku", "在线视频", "优酷 youku yk"),
    ("iqiyi", "在线视频", "爱奇艺 aiqiyi aqy"),
    ("tencent-video", "在线视频", "腾讯视频 腾讯影视 tengxunshipin txsp wetv"),
    ("douyin", "短视频", "抖音 抖音电脑版 短视频 douyin dy"),
    ("vlc", "影音播放器", "本地视频 音乐 播放器"),
    ("mpv", "视频播放器", "本地影音播放"),
    ("deepin-movie", "视频播放", "深度影院 shenduyingyuan sdyy"),
    ("kylin-video", "视频播放", "麒麟影音 qilinyingyin qlyy"),
))
_add((BROWSER,), (
    ("google-chrome", "谷歌浏览器", "谷歌 Google Chrome guge gugeliulanqi"),
    ("microsoft-edge", "微软浏览器", "微软 Microsoft Edge weiruan"),
    ("firefox-esr", "火狐浏览器", "Firefox 火狐 huohu hh"),
    ("ming-browser", "网页浏览", "若蘅 若衡 若恒 ruoheng rh"),
    ("quark-browser", "网页浏览", "夸克 夸克AI浏览器 kuake kuakeliulanqi quark quarkbrowser kuakebrowser"),
    ("qq-browser", "网页浏览", "QQ浏览器 腾讯浏览器 qqbrowser qqliulanqi"),
    ("360-secure-browser", "网页浏览", "360安全浏览器 360浏览器 360liulanqi 360anquanliulanqi"),
    ("uc-browser", "网页浏览", "UC浏览器 uc browser ucbrowser ucliulanqi"),
))
_add((TOOLS,), (
    ("sogou-pinyin", "拼音输入法", "搜狗输入法 搜狗拼音 sougou sougoushurufa sogoupinyin sogoushurufa sg sgsrf"),
    ("esearch", "截图与屏幕识字", "eSearch 截屏 截图 OCR 屏幕识字 文字识别 取色 贴图 jietu pingmushizi"),
    ("spark-store", "应用商店", "星火应用商店 xinghuo xh"),
    ("utools", "快捷启动工具", "启动器 工具箱"),
    ("rubick", "效率工具箱", "启动器 效率"),
    ("7zip", "文件压缩与解压", "7-Zip 压缩包 解压缩 yasuo jieya"),
    ("keepassxc", "密码管理", "密码库 密码保险箱 mima"),
    ("flameshot", "截图与标注", "截屏 jietu jt"),
    ("dupeguru", "重复文件清理", "重复文件清理 chongfuwenjianqingli cfwjql 文件去重 查重 重复文件 chongfuwenjian cfwj quchong qc"),
    ("ming-calculator", "日常计算", "铭算 计算器 mingsuan jisuanqi jsq"),
    ("ming-search", "智能搜索", "搜索 sousuo"),
    ("ming-updates", "系统与软件更新", "更新中心 gengxin"),
    ("ming-care", "系统检查与修复", "铭卫 mingwei"),
    ("ming-backup", "备份与恢复", "铭备 迁移 mingbei beifen"),
    ("deepin-calculator", "日常计算", "深度计算器 shendujisuanqi sdjsq jsq"),
    ("ukui-system-monitor", "进程与资源", "麒麟系统监视器 qilinxitongjianshiqi qlxtjsq"),
    ("peony", "文件管理", "麒麟文件管理器 qilinwenjianguanliqi qlwjglq"),
))
_add((OFFICE,), (
    ("ukui-notebook", "便签记录", "麒麟便签 qilinbianqian qlbq bianqian"),
    ("cherrytree", "树状笔记", "shuzhuangbiji szbj biji"),
    ("dde-calendar", "日历", "深度日历 shendurili sdrl rili"),
    ("ming-reader", "文档阅读", "铭阅 PDF mingyue"),
))
_add((LEARN,), (
    ("seewo", "交互教学", "希沃白板 希沃 xiwo xiwobaiban xwbb"),
    ("chaoxing", "课程学习", "超星学习通 学习通 xuexitong xxt"),
    ("zhihuishu", "在线课程", "智慧树 知到 zhs zhidao"),
    ("youdao-dict", "词典与翻译", "网易有道词典 有道翻译 youdaocidian ydcd fanyi"),
))
_add((LEARN, DEV), (
    ("thonny", "Python 编程入门", "Python 编程入门 Python 教学 入门编程 Python 编辑器"),
))
_add((DESIGN,), (
    ("meitu", "图片美化", "美图秀秀 美图 meituxiuxiu mtxx 修图"),
    ("blender", "三维建模与渲染", "Blender 三维建模 3D建模 三维动画 3D动画 渲染 sanweijianmo"),
    ("pixso", "协同设计", "Pixso 界面设计 UI设计 协同设计 原型设计"),
    ("zwcad", "工程制图", "中望CAD 中望 CAD 二维CAD 工程制图 图纸 DWG zhongwangcad zwcad"),
    ("jianying", "视频剪辑", "剪映 剪映专业版 jianying jy"),
    ("kdenlive", "视频剪辑", "非线性剪辑 多轨剪辑 剪辑视频 视频编辑 kdenlive"),
    ("librecad", "二维工程制图", "DXF 制图 二维CAD 工程制图 LibreCAD"),
    ("lceda-pro", "电子原理图与 PCB 设计", "嘉立创EDA 嘉立创EDA专业版 立创EDA LCEDA 板级设计 PCB"),
    ("audacity", "音频编辑", "录音 音乐剪辑"),
    ("obs-studio", "录屏与直播", "录制视频 直播推流 luping"),
    ("inkscape", "矢量绘图", "插画 SVG"),
    ("gimp", "图像编辑", "图片处理 修图"),
    ("picgo", "图片上传", "图床"),
    ("ming-recorder", "截图与录屏", "铭录 minglu 截图 录屏 jietu luping"),
    ("com.github.huluti.curtail", "图片压缩", "照片压缩"),
))
_add((DEV, AI), (
    ("codebuddy", "智能编程助手", "腾讯 CodeBuddy IDE WorkBuddy Code"),
    ("trae", "智能编程助手", "字节跳动 IDE"),
))
_add((DEV,), (
    ("vscode", "代码编辑器", "微软 Visual Studio Code VS Code vscode 微软编程 代码编辑 编程工具"),
    ("dbeaver", "数据库管理", "数据库 SQL"),
    ("tiny-rdm", "Redis 管理", "数据库"),
    ("switchhosts", "Hosts 管理", "域名解析"),
    ("git", "版本控制", "源码管理"),
    ("python3", "编程语言", "python"),
    ("notepad-plus-plus", "文本编辑器", "Notepad++ 记事本"),
))
_add((GAME,), (("steam-installer", "游戏平台安装器", "Steam 商店 游戏平台 游戏库 steam游戏 游戏启动器"),))

# Short descriptions for the shipped community catalog. Explicit purpose labels
# avoid truncating sentences or mangling upstream names to manufacture a brand.
_PURPOSE = {
    "noblenote": "分类笔记", "tomboy-ng": "链接便签", "treesheets": "树形表格",
    "zanshin": "待办清单", "pdf-presenter-console": "双屏演示", "dspdfviewer": "PDF 演示",
    "mupdf": "文档阅读", "viewpdf.app": "PDF 查看", "equalx": "数学公式编辑",
    "itinerary": "行程管理", "claws-mail": "邮件客户端", "gnumail.app": "电子邮件",
    "neochat": "即时通信", "strawberry": "音乐管理", "gmerlin": "音视频播放",
    "mp3diags": "音频检查", "ripperx": "音轨提取", "xcfa": "音频转换",
    "transcriber": "录音转写", "kwave": "音频编辑", "freewheeling": "声音循环录制",
    "ams": "声音合成", "gmidimonitor": "音乐设备监视", "stopmotion": "定格动画",
    "darktable": "照片暗房", "kphotoalbum": "照片整理", "phototonic": "图片浏览",
    "lazpaint-qt5": "分层绘图", "pikopixel.app": "像素画", "rgbpaint": "位图绘画",
    "pixelize": "照片拼接", "grafx2": "像素画", "nip2": "图像处理",
    "simple-image-filter": "图像滤镜", "feh": "图片查看", "nsxiv": "图片浏览",
    "wings3d": "三维建模", "colmap": "三维重建", "prusa-slicer": "打印切片",
    "qosmic": "分形绘图", "fracplanet": "分形地形", "evolvotron": "纹理生成",
    "codelite": "集成开发环境", "nedit": "文本编辑", "efte": "代码编辑",
    "zeal": "离线开发文档", "hexwalk": "二进制查看", "ansifilter-gui": "终端文本转换",
    "fldiff": "文件对比", "bdbvu": "数据库查看", "umbrello": "软件建模",
    "seergdb": "图形调试", "kernelshark": "内核跟踪", "massif-visualizer": "内存分析",
    "apitrace-gui": "图形调用分析", "vite": "事件时间线", "traceshark": "性能跟踪",
    "bossa": "微控制器编程", "gtkterm": "串口终端", "tkgate": "数字电路仿真",
    "wiredpanda": "逻辑电路仿真", "qgis": "地理信息系统", "qmapshack": "路线规划",
    "cantor": "数学计算", "euler": "数值计算", "xmaxima": "代数计算",
    "coqide": "数学证明", "minizinc-ide": "约束规划", "racket": "编程教学",
    "notedeln": "实验笔记", "easychem": "化学结构图", "golly": "细胞自动机",
    "kst": "科学绘图", "littlewizard": "儿童编程", "minuet": "音乐听力训练",
    "prerex": "课程关系图", "gcompris-qt": "儿童学习", "tuxmath": "算术练习",
    "tuxpaint": "儿童绘画", "ucblogo": "编程绘图", "xoscope": "数字示波器",
    "clustalx": "序列比对", "xcrysden": "晶体结构查看", "treeviewx": "进化树查看",
    "mah-jong": "麻将", "brutalchess": "国际象棋", "scid": "国际象棋棋谱",
    "ace-of-penguins": "纸牌游戏", "kcheckers": "跳棋", "2048-qt": "数字拼图",
    "warmux": "回合制投射", "boswars": "即时战略", "torcs": "赛车模拟",
    "trigger-rally": "拉力赛车", "xmoto": "摩托闯关", "xshisen": "连连看",
    "jigzo": "照片拼图", "qdirstat": "磁盘占用分析", "searchmonkey": "文件搜索",
    "spacefm": "文件管理", "krusader": "双面板文件管理", "caja": "文件管理",
    "cpu-x": "硬件信息", "mate-system-monitor": "系统监视", "gwaterfall": "字体预览",
    "vmg": "屏幕放大", "gpsbabel-gui": "轨迹转换", "zbarcam-qt": "条码识别",
    "brightnesspicker": "亮度调节", "projecteur": "演示指针", "qnetstatview": "网络连接查看",
    "deskflow": "键鼠共享", "espeakedit": "语音编辑", "paje.app": "事件分析",
    "gargoyle-free": "互动小说", "qttools5-dev-tools": "界面设计", "bomberclone": "炸弹迷宫",
    "mancala": "播棋", "imview": "图像分析", "gkrellm": "资源监视",
    "xtrkcad": "轨道设计", "yasw": "扫描文档整理", "dlt-viewer": "设备日志分析",
    "faustworks": "音频编程", "iannix": "数字艺术创作", "pyzo": "科学计算",
    "idle-python3.13": "编程学习", "jedit": "代码编辑", "jaxe": "文档编辑",
    "jxplorer": "目录管理", "secpanel": "远程连接", "seascope": "源码浏览",
    "wxglade": "界面设计", "xdot": "关系图查看", "openmcdf": "文档结构查看",
    "bkchem": "分子结构绘图", "weka": "机器学习", "fastqc": "测序数据检查",
    "pymol": "分子建模", "vitables": "科学数据查看", "arandr": "显示器布局",
    "linux-show-player": "演出音频管理", "wavesurfer": "音频分析", "songwrite": "乐谱编辑",
    "mapivi": "照片整理", "javamorph": "图像变形", "pysatellites": "卫星轨道模拟",
    "pycode-browser": "编程示例", "tkabber": "即时通信",
    "telegram": "即时通信", "typora": "文档写作", "jetbrains toolbox": "开发工具管理",
    "xshell": "远程终端", "navicat": "数据库管理", "postman": "接口测试",
    "docker desktop": "容器管理", "everything": "文件搜索", "wegame": "游戏平台",
}

_CATEGORY_MAP = {
    word.casefold(): group for group, words in (
        (OFFICE, "办公 阅读 Office Reading WordProcessor Presentation Spreadsheet Publishing"),
        (CHAT, "社交 Chat InstantMessaging Email IRCClient"),
        (TEAM, "协作 会议 VideoConference"),
        (AI, "AI 人工智能"),
        (REMOTE, "远程 RemoteAccess"),
        (CLOUD, "网盘 下载 FileTransfer P2P"),
        (MEDIA, "影音 音乐 视频 AudioVideo Audio Video Music Player TV"),
        (BROWSER, "WebBrowser"),
        (TOOLS, "工具 网络 安全 系统 Utility System Settings Tools Themes Network Security"),
        (LEARN, "教育 学习 Education Science Math"),
        (DESIGN, "图像 设计 图形 Graphics Image_Graphics Photography Art"),
        (DEV, "开发 编程 Development IDE"),
        (GAME, "Game Games"),
        (FINANCE, "财经 金融 Finance"),
    ) for word in (group, *words.split())
}

# Some featured rows have no sources. Assigning presentation hints to their
# labels must never create a source or imply an available package.
_FEATURE_HINTS = {
    "企业微信": "wecom", "福昕阅读器": "foxit", "腾讯文档": "tencent-docs",
    "网易云音乐": "netease-cloud-music", "QQ 音乐": "qqmusic", "爱奇艺": "iqiyi",
    "腾讯视频": "tencent-video", "哔哩哔哩": "bilibili", "迅雷": "thunder",
}

# Community identities are search hints only. Never rebrand a fork as the vendor.
_SPARK_HINTS = {
    "com.qq.wecom.spark": "wecom", "awesun": "sunlogin", "sunloginremote": "sunlogin",
    "sunloginenterprise": "sunlogin", "todeskhost": "todesk", "tdappdesktop": "tencent-docs",
    "bytedance-feishu-stable": "feishu", "com.alibabainc.dingtalk": "dingtalk",
    "cn.quarkclouddrive.spark": "quark", "cn.quark.quark-cloud-drive": "quark",
    "quark-cloud-drive": "quark", "quark-drive-lite": "quark", "com.aliyundrive.spark": "alipan",
    "netease.cloud.music.otohime": "netease-cloud-music", "netease-cloud-music-gtk": "netease-cloud-music",
    "netease-music-qt": "netease-cloud-music", "com.qq.y.spark": "qqmusic", "com.qqmusic.deepin": "qqmusic",
    "qwen-work-cn": "qwenwork", "ynote-desktop": "youdao-note", "com.cloud.21cn": "tianyi-cloud",
    "cn.189.cloud.spark": "tianyi-cloud", "com.foxit.foxitpdfeditor": "foxit", "foxitreader": "foxit",
    "com.sogou.sogoupinyin-deepin": "sogou-pinyin", "com.sogou.sogoupinyin-uos": "sogou-pinyin",
    "com.sogou.ime.ng.fcitx5.deepin": "sogou-pinyin", "sogou-ime-ng-universal": "sogou-pinyin",
    "sogou-ime-ng-fcitx5-kylin-desktop": "sogou-pinyin", "com.xunlei.download": "thunder",
    "com.xunlei.spark": "thunder", "deepin.com.thunderspeed": "thunder", "codebuddy-cn": "codebuddy",
    "trae-cn": "trae", "io.github.msojocs.bilibili": "bilibili", "avalonia.bilibili": "bilibili",
}

_HAN = re.compile(r"[\u3400-\u9fff]")


def _key(item):
    key = item.get("app_id", "")
    if not key:
        sources = item.get("sources")
        if sources:
            key = sources[0][1]
        else:
            name = item.get("name", "")
            key = _FEATURE_HINTS.get(name, name)
    if key.startswith("spark-") and item.get("source_id") == "spark-public":
        package = item.get("package_name") or key[6:]
        return _SPARK_HINTS.get(package, package)
    if key.endswith("-wine"):
        key = key[:-5]
    if key in ("ming-papyrus-workbench", "papyrus-workbench"):
        return "papyrus"
    return key.casefold()


def groups(item):
    info = _INFO.get(_key(item))
    if info:
        return info[0]
    categories = item.get("categories") or (item.get("category") or "",)
    mapped = [_CATEGORY_MAP.get(c.casefold()) for c in categories if isinstance(c, str)]
    result = tuple(dict.fromkeys(c for c in mapped if c))
    # DEP-11 often gives Network/System alongside a more specific subcategory.
    return tuple(c for c in result if c != TOOLS) or result or (OTHER,)


_GENERIC = {
    OFFICE: "办公与文档", CHAT: "聊天与社交", TEAM: "会议与协作", AI: "智能工具",
    REMOTE: "远程控制", CLOUD: "文件传输", MEDIA: "影音娱乐", BROWSER: "浏览器",
    TOOLS: "实用工具", LEARN: "学习教育", DESIGN: "创作设计", DEV: "开发工具",
    GAME: "游戏", FINANCE: "财经行情", OTHER: "其他应用",
}


def _purpose(item):
    key = _key(item)
    if item.get("source_id") == "spark-public":
        # A name match, even an exact package match, is not publisher evidence.
        category = (item.get("categories") or [""])[0]
        return _GENERIC[_CATEGORY_MAP.get(str(category).casefold(), groups(item)[0])]
    if key in _INFO:
        return _INFO[key][1]
    if key in _PURPOSE:
        return _PURPOSE[key]
    return _GENERIC[groups(item)[0]]


def title(item):
    name = item.get("name") or item.get("app_id") or "未知软件"
    if _HAN.search(name):
        return name
    return "%s（%s）" % (name, _purpose(item))


# Keep the purpose distinct from the label on cards that lack upstream copy.
_DESCRIPTIONS = {
    "wps": "编辑文档、表格和演示文稿",
    "workbuddy": "整理资料、分析文件与处理办公任务",
    "uuyc": "从另一台设备连接和操作电脑",
    "qq": "收发消息、群聊与传输文件",
    "feishu": "团队聊天、开会与共同编辑文档",
    "dingtalk": "团队沟通、会议与考勤",
    "wecom": "与同事和客户沟通",
    "tencent-docs": "多人共同编辑文档和表格",
    "todesk": "连接桌面与远程协助",
    "sunlogin": "连接和管理远端电脑",
    "baidunetdisk": "备份、下载与分享云端文件",
    "alipan": "管理、下载与分享云端文件",
    "nutstore": "在多台设备间同步文件夹",
    "quark": "存储、浏览与下载云端文件",
    "uc-drive": "管理云端文件与分享链接",
    "weiyun": "存储、预览和分享云端文件",
    "115life": "管理网盘文件与下载任务",
    "quark-browser": "浏览网页与搜索内容",
    "qq-browser": "浏览网页与管理标签页",
    "360-secure-browser": "面向办公和信创环境的浏览器",
    "uc-browser": "搜索内容与阅读网页",
    "xmind": "绘制思维导图，整理思路",
    "youdao-dict": "查词、翻译与语言学习",
    "cocomusic": "管理和播放本地音乐",
    "qqmusic": "浏览音乐与管理歌单",
    "netease-cloud-music": "搜索歌曲与浏览歌单",
    "douyin": "通过官方网页浏览短视频",
    "pixso": "在浏览器中进行协同界面与原型设计",
    "zwcad": "厂商提供工程制图与 DWG 编辑软件",
    "zoom": "参加和安排视频会议",
    "vscode": "编写、浏览和调试代码",
    "obsidian": "记录想法，关联笔记与资料",
    "dbeaver": "浏览数据表、编写和执行查询",
    "firefox-esr": "浏览网页，管理书签与标签页",
    "google-chrome": "浏览网页，管理书签和扩展",
    "microsoft-edge": "浏览网站与阅读网页资料",
}


def summary(item):
    original = item.get("summary") or item.get("description") or ""
    if _HAN.search(original):
        return original
    purpose = _purpose(item)
    if item.get("source_id") != "spark-public":
        purpose = _DESCRIPTIONS.get(_key(item), purpose)
    return purpose + (" · " + original if original else "")


def _fold(value):
    return unicodedata.normalize("NFKC", value).casefold().strip()


@functools.lru_cache(maxsize=8192)
def _words(key, name, app_id, package, categories, extra, source):
    # Only retain immutable display text. Do not cache package or trust state.
    group_names = []
    for group in categories:
        if group in (CLOUD, TOOLS):
            # Keep the exact category searchable without turning it into topic aliases.
            group_names.append("下载" if group == CLOUD else "系统工具")
        else:
            group_names.append(group)
        group_names.append(_GROUP_WORDS.get(group, ""))
    _, purpose, aliases = _INFO.get(key, ((), _PURPOSE.get(key, ""), ""))
    # Display captions such as “腾讯 AI 办公助手” are often typed without
    # spaces. Only collapse within one caption, never across fields or aliases.
    compact = ["".join(caption.split()) for caption in (name, purpose)
               if " " in caption and _HAN.search(caption)]
    text = " ".join((name, app_id, package, purpose, aliases, extra, *compact))
    topics = [words for topic, words in _TOPIC_WORDS.items() if topic in text]
    return _fold(" ".join((text, *topics, *group_names, source)))


def _fields(item):
    key = _key(item)
    cats = groups(item)
    sources = item.get("sources", ())
    extra = " ".join((*item.get("aliases", ()), *(app_id for _, app_id in sources),
                      *item.get("spark_tags", ()), *item.get("categories", ()),
                      item.get("category", ""), (item.get("summary") or "")[:500],
                      item.get("publisher", "")))
    source = {"publisher-flatpak":"Flatpak Flathub 个人应用",
              "publisher-appimage":"AppImage 个人应用 便携应用 用户安装"}.get(item.get("source_id"),"")
    return _words(key, item.get("name", ""), item.get("app_id", ""),
                  item.get("package_name", ""), cats, extra, source)


@functools.lru_cache(maxsize=32)
def _terms(query):
    return tuple(_fold(query).split())


def matches(item, query):
    terms = _terms(query or "")
    if not terms:
        return True
    if query in CATEGORIES:
        return query in groups(item)
    if terms == ("ai",):
        return AI in groups(item) or "ai" in _fold(item.get("name", "")).split()
    fields = _fields(item)
    return all(term in fields for term in terms)


def rank(item, query=""):
    """Match strength precedes editorial priorities. Use stable provider order on ties."""
    key = _key(item)
    app_id = item.get("app_id", "")
    name = item.get("name", "")
    q = _fold(query)
    direct = (_fold(name), _fold(app_id), _fold(item.get("package_name", "")))
    if not q or q in direct:
        match = 0
    elif q in _INFO.get(key, ((), "", ""))[2].casefold().split():
        match = 1
    elif q in key or any(q in value for value in direct):
        match = 2
    else:
        match = 3
    source = item.get("source_id")
    alternative = source in ("wine-official", "spark-public")
    tier = (0 if key in _PRIORITY and not alternative else
            1 if source == "desktop" or item.get("origin") == "ming-local" else
            2 if key in _INFO or key in _PRIORITY else
            3 if source == "vendor-official" else 4)
    return (match != 0, tier, match, _PRIORITY.get(key, len(DAILY)), alternative)
