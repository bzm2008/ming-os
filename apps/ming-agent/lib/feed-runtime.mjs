import { EventEmitter } from 'node:events';
import { FeedStore } from './feed-store.mjs';
import { brokerHttpRequest, connectBroker, createScaAccount, ScaError } from './sca-account.mjs';

const newsSystemPrompt = [
  '你为用户编写个性化阅读版次，按用户长期覆盖主题提供 3 到 4 张有实际阅读价值的内容卡片。',
  '当前请求附有实时检索结果。优先使用这些资料说明近期新闻，并在相关卡片中给出来源 URL 和发布时间。',
  '不要把检索摘要当作来源，不要捏造来源、发布日期、引文或研究数据。材料不足时明确说明范围。来源必须从给定搜索结果中选择。',
  '每张卡片应有具体解释、背景或影响。只返回严格 JSON，不使用代码围栏。结构为 {"title":"本版标题","units":[{"title":"标题","summary":"一句摘要","content":"正文","sources":[{"title":"来源标题","url":"搜索结果 URL","publishedAt":"发布时间或省略"}],"kicker":"可选眉题","bodyMd":"可选 Markdown 正文","whyDidISeeThis":"可选推荐原因","emoji":"可选表情","category":"可选分类","connectorAttribution":"联网搜索","isReflective":false,"stats":[{"label":"来源","value":"2"}],"attachment":{"kind":"none"},"origin":"generated"}]}。',
  '使用简体中文，每张正文约 150 到 350 字。',
].join('\n');

export function requestsCurrentNews(prompt) {
  return typeof prompt === 'string' && /最新|近期|最近|当前|实时|时事|current|recent|latest|breaking|news\s+(?:updates?|brief|digest|today)|current\s+events/iu.test(prompt);
}

export async function generateFeedEdition({prompt, recentTitles = [], signal}, {connect = connectBroker, search, revision} = {}) {
  const timeout = AbortSignal.timeout(130_000);
  const requestSignal = signal ? AbortSignal.any([signal, timeout]) : timeout;
  const searchWeb = search ?? createScaAccount({connect}).searchWeb;
  const research = await searchWeb({query: prompt + ' 最新新闻', topic: 'news', depth: 'advanced'}, {signal: requestSignal, ...(revision ? {manualSearch:true, revision} : {})});
  const researchItems = (Array.isArray(research?.results) ? research.results : []).flatMap(result => {
    if (typeof result?.title !== 'string' || typeof result?.url !== 'string') return [];
    try {
      const url = new URL(result.url);
      if (url.protocol !== 'https:' || url.username || url.password) return [];
      const source = {title: result.title.slice(0, 240), url: url.href,
        ...(typeof result.published === 'string' && Number.isFinite(Date.parse(result.published)) ?
          {publishedAt: result.published.slice(0, 80)} : {})};
      return [{source, content: String(result.content || '').slice(0, 8_000)}];
    } catch { return []; }
  }).slice(0, 8);
  const sources = researchItems.map(item => item.source);
  const socket = await connect(requestSignal);
  try {
    const userContext = {coveragePrompt: prompt, recentEditionTitles: recentTitles.slice(0, 8),
      research: {answer: String(research?.answer || '').slice(0, 12_000), results: researchItems.map(item => ({
        ...item.source, content: item.content,
      }))}};
    const payload = Buffer.from(JSON.stringify({model: 'auto', stream: false, max_tokens: 3200, messages: [
      {role: 'system', content: newsSystemPrompt},
      {role: 'user', content: JSON.stringify(userContext)},
    ]}));
    const response = await brokerHttpRequest(socket, {method: 'POST', path: '/v1/chat/completions', body: payload, signal: requestSignal, revision});
    const chunks = [];
    let size = 0;
    for await (const chunk of response) {
      size += chunk.length;
      if (size > 512 * 1024) throw new Error('资讯版次响应过大。');
      chunks.push(chunk);
    }
    let value;
    try { value = JSON.parse(Buffer.concat(chunks).toString('utf8')); }
    catch { throw new Error('模型返回的资讯版次格式无效。'); }
    if (response.statusCode !== 200) {
      const code = value?.error?.code;
      if (['auth', 'expired'].includes(code)) throw new Error('请先登录 SCA 账户，再生成资讯。');
      if (code === 'quota') throw new Error('SCA 额度暂时不足，请检查账户后重试。');
      throw new Error('SCA 暂时无法生成资讯版次，请稍后重试。');
    }
    const content = value?.choices?.[0]?.message?.content;
    if (typeof content !== 'string') throw new Error('模型没有返回资讯版次内容。');
    try {
      const generated = JSON.parse(content.trim().replace(/^```(?:json)?\s*/u, '').replace(/\s*```$/u, ''));
      const byUrl = new Map(sources.map(source => [source.url, source]));
      generated.units = (Array.isArray(generated.units) ? generated.units : []).map(unit => {
        const requested = Array.isArray(unit.sources) ? unit.sources : [];
        const matched = requested.flatMap(source => byUrl.has(source?.url) ? [byUrl.get(source.url)] : []);
        return {...unit, sources: matched.length ? matched.slice(0, 8) : sources.slice(0, 3)};
      });
      return generated;
    }
    catch { throw new Error('模型返回的资讯版次格式无效。'); }
  } catch (error) {
    if (error instanceof ScaError) throw new Error(error.message);
    if (requestSignal.aborted) throw new Error(signal?.aborted ? '资讯生成已停止。' : '资讯生成超时，可以重新生成一版。');
    throw error;
  } finally {
    socket.destroy();
  }
}

export function createFeedRuntime({generate = generateFeedEdition, scheduleDaily = true,
  scheduleIntervalMs = 60_000, clock = Date.now, ...storeOptions} = {}) {
  const store = new FeedStore({...storeOptions, clock});
  const runtime = new EventEmitter();
  let pending;
  let currentAbort;
  let closed = false;
  store.on('changed', () => runtime.emit('changed', {scope: 'feed'}));
  for (const method of ['preferences', 'setPrompt', 'list', 'snapshot', 'getEdition', 'markRead', 'react', 'recordSeen', 'recordTap']) {
    runtime[method] = (...args) => store[method](...args);
  }
  runtime.startGeneration = () => {
    if (closed) throw new Error('资讯工作区已关闭。');
    const started = store.startEdition();
    if (!started.created) return started.edition;
    currentAbort = new AbortController();
    pending = Promise.resolve().then(() => generate({prompt: started.edition.prompt, promptId: started.edition.promptId,
      recentTitles: store.list({limit: 8}).editions.filter(item => item.status === 'completed').map(item => item.title),
      signal: currentAbort.signal})).then(value => store.complete(started.edition.id, value), error => {
        store.fail(started.edition.id, error instanceof Error ? error.message : '资讯生成失败，可以重新生成一版。');
        throw error;
      }).catch(error => {
        if (store.getEdition(started.edition.id).status === 'writing') store.fail(started.edition.id, error.message);
        throw error;
      }).finally(() => { pending = undefined; currentAbort = undefined; });
    // startGeneration returns immediately while generate exposes the same operation to callers that await completion.
    void pending.catch(() => {});
    return started.edition;
  };
  runtime.generate = async () => {
    const started = runtime.startGeneration();
    if (pending) return pending;
    return started;
  };
  runtime.checkDaily = async () => {
    if (closed || pending) return null;
    const date = new Intl.DateTimeFormat('sv-SE').format(new Date(clock()));
    if (!store.preferences().prompt || store.hasEditionForDate(date)) return null;
    const started = runtime.startGeneration();
    if (!pending) return started;
    return pending;
  };
  let dailyTimer;
  if (scheduleDaily) {
    dailyTimer = setInterval(() => { void runtime.checkDaily().catch(() => {}); }, scheduleIntervalMs);
    dailyTimer.unref?.();
    void runtime.checkDaily().catch(() => {});
  }
  runtime.close = async () => {
    closed = true;
    if (dailyTimer) clearInterval(dailyTimer);
    currentAbort?.abort();
    try { await pending; } catch { /* The failed edition is already persisted. */ }
    store.close();
  };
  return runtime;
}
