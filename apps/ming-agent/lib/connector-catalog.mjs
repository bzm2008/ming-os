// Curated from the user supplied WorkBuddy handbook. Protocol and OAuth metadata checked on 2026-11-26.
export const connectorCatalog = Object.freeze([
  {
    "id": "tencent-docs",
    "name": "腾讯文档",
    "url": "https://docs.qq.com/openapi/mcp",
    "description": "创建、编辑和协作腾讯文档",
    "category": "办公与知识",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "camscanner-mcp",
    "name": "扫描全能王",
    "url": "https://ai-tools.camscanner.com/mcp",
    "description": "通过 Agent，用自然语言使用扫描全能王，让文档查找、管理和处理更方便",
    "category": "办公与知识",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "tencent-survey",
    "name": "腾讯问卷",
    "url": "https://wj.qq.com/api/v2/mcp",
    "description": "创建、管理和分析腾讯问卷",
    "category": "办公与知识",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "tencent-map-guide",
    "name": "腾讯地图·指南制作",
    "url": "https://mcp.map.qq.com/mcpgw/oauth/toolgroup",
    "description": "用自然语言制作腾讯地图行程指南：创建、查询、更新、删除攻略",
    "category": "地图与生活",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "tencent-news",
    "name": "腾讯新闻",
    "url": "https://openapi.inews.qq.com/tencent-news-mcp",
    "description": "查询腾讯新闻内容与用户在腾讯新闻的收藏、点赞等资产，并获取用于 CLI 授权的 API Key",
    "category": "搜索与资讯",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "tencent-weiyun",
    "name": "微云",
    "url": "https://www.weiyun.com/api/v3/mcpserver",
    "description": "查看、下载、删除微云文件，并且提供上传文件到微云、生成分享链接能力，帮你管理微云文件",
    "category": "办公与知识",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "ima-mcp",
    "name": "ima",
    "url": "https://ima.qq.com/mcp",
    "description": "腾讯AI知识管家，连接后支持搜索、读取和写入知识库资料，并可搜索和订阅教育、法律、财经、科技等20+行业专业知识",
    "category": "办公与知识",
    "auth": "unavailable",
    "verifiedAt": "2026-11-26",
    "unavailableReason": "服务需要专用授权，尚未提供可用的标准浏览器关联流程。"
  },
  {
    "id": "tapd",
    "name": "TAPD",
    "url": "https://websocket.tapd.cn/mcp/mcp",
    "description": "管理需求、缺陷、任务和迭代",
    "category": "开发",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "notion",
    "name": "Notion",
    "url": "https://mcp.notion.com/mcp",
    "description": "创建、搜索和管理 Notion 工作区",
    "category": "办公与知识",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "lexiang",
    "name": "乐享知识库",
    "url": "https://mcp.lexiang-app.com/mcp",
    "description": "搜索、创建和管理乐享知识库中的文档",
    "category": "办公与知识",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "mubu",
    "name": "幕布",
    "url": "https://mubu.com/mcp/server",
    "description": "连接幕布账号，搜索、读取、创建和编辑自己的文档，整理文件夹",
    "category": "办公与知识",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "flomo",
    "name": "flomo 浮墨笔记",
    "url": "https://flomoapp.com/mcp",
    "description": "用自然语言记录、搜索、整理和回顾你的 flomo 笔记",
    "category": "办公与知识",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "xmind",
    "name": "Xmind思维导图",
    "url": "https://app.xmind.cn/api/mcp",
    "description": "通过 AI 对话创建、读取和编辑 Xmind 在线思维导图",
    "category": "设计",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "jiandaoyun",
    "name": "简道云",
    "url": "https://mcp.jiandaoyun.com/mcp",
    "description": "简道云零代码平台连接器，自然语言对话创建企业应用、沉淀表单、数据、处理流程审批，查询企业业务数据进行深度分析，帮助企业快速基于真…",
    "category": "办公与知识",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "qingflow",
    "name": "轻流",
    "url": "https://mcp.qingflow.com/mcp",
    "description": "轻流无代码平台连接器",
    "category": "办公与知识",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "getnote",
    "name": "得到大脑（原 Get 笔记）",
    "url": "https://openapi.biji.com/mcp",
    "description": "连接你在得到大脑（Get笔记 / GetNote）的笔记与知识库：查会议、找原话、梳理待办，用真实记录准备汇报和沟通；也能保存文…",
    "category": "办公与知识",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "plaud",
    "name": "Plaud",
    "url": "https://mcp.plaud.cn/mcp",
    "description": "连接 Plaud 录音与 AI：浏览查找录音、读取转写和 AI 摘要、汇总会议纪要，并生成跟进邮件与待办事项",
    "category": "办公与知识",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "gitlab-docs-mcp",
    "name": "GitLab 文档搜索",
    "url": "https://asmt.jihulab.net/mcp",
    "description": "检索本地索引的 GitLab 官方文档与 Release Notes：全文搜索（支持按仓库/版本过滤）、读取指定文档、列出各仓库…",
    "category": "开发",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "bocha-search",
    "name": "博查搜索",
    "url": "https://mcp-plugin.bocha.cn/mcp",
    "description": "博查是一个给AI用的搜索引擎，让你的AI应用从近百亿网页和生态内容源中获取高质量的世界知识，涵盖天气、新闻、百科、医疗、火车票、…",
    "category": "搜索与资讯",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "wind-finance",
    "name": "Wind Alice 万得金融数据",
    "url": "https://mcp.wind.com.cn/vserver_workbuddy/mcp/",
    "description": "通过自然语言查询股票、基金、指数、债券、公告、财经新闻和宏观经济数据",
    "category": "金融",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "datayes-data",
    "name": "通联数据",
    "url": "https://dataapi-mcp-server.datayes.com/datayes-data/mcp",
    "description": "登录通联数据账号，用自然语言查询A股与港股、基金、债券、指数、期货期权、量化因子、实时行情、宏观指标、公告、分析师预测和政策法规",
    "category": "金融",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "morningstar",
    "name": "晨星 Morningstar",
    "url": "https://mcp.morningstar.cn/mcp",
    "description": "接入晨星全球与中国基金数据，通过自然语言实现基金查询、筛选、分析与深度研究，以及组合穿透分析",
    "category": "金融",
    "auth": "unavailable",
    "verifiedAt": "2026-11-26",
    "unavailableReason": "服务证书校验失败，等待服务方修复。"
  },
  {
    "id": "xhcj-mcp-announcements-news-policy",
    "name": "新华财经资讯MCP",
    "url": "https://mcp.cnfic.com.cn/mcp-servers/xhcj-mcp-announcements-news-policy",
    "description": "公告、新闻、政策数据，包含股票资讯、板块资讯、热点新闻、资讯搜索、大宗快讯、外汇快讯、股票快讯、公告关键词检索、政策向量检索等",
    "category": "金融",
    "auth": "unavailable",
    "verifiedAt": "2026-11-26",
    "unavailableReason": "服务需要专用授权，尚未提供可用的标准浏览器关联流程。"
  },
  {
    "id": "wscnmcp-token",
    "name": "华尔街见闻",
    "url": "https://xgb-mcp-api.xuangubao.cn/mcp",
    "description": "华尔街见闻MCP —— 提供 A 股大涨股异动归因与华尔街见闻全球财经资讯查询能力",
    "category": "金融",
    "auth": "unavailable",
    "verifiedAt": "2026-11-26",
    "unavailableReason": "服务需要专用授权，尚未提供可用的标准浏览器关联流程。"
  },
  {
    "id": "xuan-gu-mo-fang",
    "name": "选股魔方",
    "url": "https://appmcp.abctougu.cn/mcp",
    "description": "提供沪深指数、股票、基金等品种毫秒级行情快照数据，支持行业、概念等全维板块排行，内置黄金杯、三步点金等特色股池，并附F10资料、…",
    "category": "金融",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "itjuzi-mcp",
    "name": "IT桔子",
    "url": "https://mcp.itjuzi.com/mcp",
    "description": "通过 IT桔子 MCP 查询公司、融资事件、投资机构、赛道标签等一级市场结构化数据，适合投研问答和行业分析",
    "category": "金融",
    "auth": "public",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "alphapai-lite-mcp",
    "name": "Alpha派投研助手",
    "url": "https://alphapai-idv.rabyte.cn/alpha/open-api/v1/personal/mcp",
    "description": "Alpha派·Lite版是讯兔科技为金融工作者、投资者量身打造的AI助理，掌握深度行业、公司研究分析与大类资产、市场策略专业解读…",
    "category": "金融",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "chinaamc-finance-data",
    "name": "华夏基金",
    "url": "https://mcp.chinaamc.com/mcp",
    "description": "提供市场指数、华夏基金产品数据、投教内容和华夏市场观点，帮助用户高效获取专业信息，更好地理解市场、认识产品",
    "category": "金融",
    "auth": "public",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "efunds",
    "name": "易方达基金MCP服务",
    "url": "https://sc.efunds.com.cn/api/csai-mcp-service/mcp/",
    "description": "接入易方达基金MCP服务，一句话查透基金画像——业绩、风险收益、持仓结构等核心指标一目了然，还能随时调阅易方达发布的投研观点、产…",
    "category": "金融",
    "auth": "public",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "yingmi-mcp",
    "name": "盈米基金",
    "url": "https://stargate-partner.yingmi.com/mcp/v2/oauth/qieman",
    "description": "盈米基金连接器 为 AI 提供基金、投顾、市场和投研等专业投资能力，覆盖基金基础信息、净值、业绩、风险、交易规则、资产配置、行业…",
    "category": "金融",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "sumscope-data",
    "name": "森浦qeubee金融数据",
    "url": "https://data-api.qeubee.cn/sumscope/common/mcp/stream",
    "description": "查询森浦固定收益市场数据：债券基础信息、一级发行、票据行情、舆情信息、发行人财务报表、宏观指标和交易日历",
    "category": "金融",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "pandadata",
    "name": "PandaData 金融数据",
    "url": "https://pandadatamcp.pandaaiquant.com/mcp",
    "description": "查询、整理和分析 A 股、期货、期权、港美股、基金、宏观经济及量化因子等金融数据，支持统计比较与趋势归纳",
    "category": "金融",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "fiu-mcp-server",
    "name": "融聚汇 FIU全球金融数据",
    "url": "https://ai.szfiu.com/api/mcp/v2",
    "description": "由金融信息商融聚汇提供",
    "category": "金融",
    "auth": "public",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "investoday-finance-data",
    "name": "今日投资金融数据",
    "url": "https://data-api.investoday.net/data/mcp?source=work_buddy",
    "description": "查询 A 股、港股、基金、指数、行情、财务、公告、研报、宏观经济、板块主题和产业链等金融数据与投研信息",
    "category": "金融",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "hl-dolphin-stock",
    "name": "海豚问股",
    "url": "https://api-prod.chinalions.cn/mcp-external",
    "description": "海豚问股通过海豚金融大模型MCP，查询个股行情、盘口数据、涨跌分布、市场统计等股票数据，可用于行业研究、市场查询、个股分析、上市…",
    "category": "金融",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "yj-fin-data",
    "name": "云极",
    "url": "https://open.yunjilink.com/fin/mcp",
    "description": "面向一级市场投融资与资本市场业务的全流程分析与决策支持：覆盖股权投资（企业画像、投前尽调、可比对比、估值测算）、商业计划书评审、…",
    "category": "金融",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "canva",
    "name": "Canva可画",
    "url": "https://mcp.canva.cn/mcp",
    "description": "无缝调用Canva可画的设计能力",
    "category": "设计",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "pixso",
    "name": "Pixso",
    "url": "https://pixso.cn/mcp",
    "description": "Pixso MCP 是一套远程设计协作协议，为 Agent 提供 Pixso 的设计能力，支持设计稿生成与编辑、组件与样式资产管…",
    "category": "设计",
    "auth": "oauth",
    "verifiedAt": "2026-11-26"
  },
  {
    "id": "mapbox",
    "name": "Mapbox 地图与出行",
    "url": "https://mcp.mapbox.com/mcp",
    "description": "通过 Mapbox 账户查询地点、地址和路线，帮助规划出行。",
    "category": "地图与生活",
    "auth": "oauth",
    "sourceUrl": "https://docs.mapbox.com/api/guides/mcp/"
  },
  {
    "id": "todoist",
    "name": "Todoist 生活待办",
    "url": "https://ai.todoist.net/mcp",
    "description": "关联 Todoist，查询和维护项目、待办与日程。",
    "category": "地图与生活",
    "auth": "oauth",
    "sourceUrl": "https://developer.todoist.com/"
  },
  {
    "id": "coingecko",
    "name": "CoinGecko 市场数据",
    "url": "https://mcp.api.coingecko.com/mcp",
    "description": "查询数字资产价格、市场走势和项目资料，公开工具以服务实际返回为准。",
    "category": "金融",
    "auth": "public",
    "sourceUrl": "https://docs.coingecko.com/docs/mcp-server"
  },
  {
    "id": "stripe",
    "name": "Stripe 收款与账单",
    "url": "https://mcp.stripe.com",
    "description": "关联 Stripe 账户，查询支付、客户和账单，并按确认范围处理业务。",
    "category": "金融",
    "auth": "oauth",
    "sourceUrl": "https://docs.stripe.com/mcp"
  },
  {
    "id": "paypal",
    "name": "PayPal 支付与账单",
    "url": "https://mcp.paypal.com/mcp",
    "description": "关联 PayPal 账户，查询交易与账单，工具调用前可核对具体操作。",
    "category": "金融",
    "auth": "oauth",
    "sourceUrl": "https://developer.paypal.com/tools/mcp-server/"
  },
].map(Object.freeze));
