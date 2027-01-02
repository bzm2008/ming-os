const idPattern = /^[A-Za-z0-9_-]{1,160}$/u;

function id(value) {
  if (typeof value !== 'string' || !idPattern.test(value)) throw new Error('invalid_relay');
  return value;
}

function text(value, limit) {
  if (typeof value !== 'string' || !value.trim() || value.length > limit) throw new Error('invalid_relay');
  return value;
}

export function validateRelayEnvelope(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('invalid_relay');
  if (value.type === 'command') return {
    type: 'command', clientMsgId: id(value.client_msg_id), sessionId: id(value.session_id), text: text(value.text, 16_000),
  };
  if (value.type === 'sessions') {
    if (!Array.isArray(value.items) || value.items.length > 500) throw new Error('invalid_relay');
    return {type: 'sessions', items: value.items.map(item => ({id: id(item?.id), title: text(item?.title, 160),
      ...(typeof item.updatedAt === 'string' ? {updatedAt: item.updatedAt} : {})}))};
  }
  if (value.type === 'event') {
    const event = value.event;
    if (!event || !idPattern.test(event.sessionId || '') || !idPattern.test(event.runId || '') ||
        !Number.isSafeInteger(event.seq) || event.seq < 1 || typeof event.kind !== 'string' || event.kind.length > 32) {
      throw new Error('invalid_relay');
    }
    return {type: 'event', event: structuredClone(event)};
  }
  if (value.type === 'ready') return {type: 'ready'};
  throw new Error('invalid_relay');
}

export function validateFeedEdition(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value) || !idPattern.test(value.id || '') ||
      typeof value.title !== 'string' || !value.title.trim() || value.title.length > 200 ||
      !Array.isArray(value.units) || value.units.length > 100) throw new Error('invalid_feed');
  return {
    id: value.id,
    title: value.title,
    ...(typeof value.description === 'string' ? {description: value.description.slice(0, 500)} : {}),
    units: value.units.map(unit => {
      if (!unit || !idPattern.test(unit.id || '') || typeof unit.title !== 'string' || !unit.title.trim() ||
          unit.title.length > 200 || typeof unit.summary !== 'string' || unit.summary.length > 1000 ||
          typeof unit.content !== 'string' || unit.content.length > 30_000) throw new Error('invalid_feed');
      const sources = unit.sources ?? [];
      if (!Array.isArray(sources) || sources.length > 8) throw new Error('invalid_feed');
      const normalizedSources = sources.map(source => {
        if (!source || typeof source !== 'object' || Array.isArray(source) ||
            typeof source.title !== 'string' || !source.title.trim() || source.title.length > 240 ||
            typeof source.url !== 'string' || source.url.length > 2048) throw new Error('invalid_feed');
        let url;
        try { url = new URL(source.url); } catch { throw new Error('invalid_feed'); }
        if (url.protocol !== 'https:' || url.username || url.password || source.publishedAt !== undefined &&
            (typeof source.publishedAt !== 'string' || source.publishedAt.length > 80 ||
              !Number.isFinite(Date.parse(source.publishedAt)))) throw new Error('invalid_feed');
        return {title: source.title.trim(), url: url.href,
          ...(source.publishedAt ? {publishedAt: source.publishedAt} : {})};
      });
      return {id: unit.id, title: unit.title, summary: unit.summary, content: unit.content,
        ...(typeof unit.publishedAt === 'string' ? {publishedAt: unit.publishedAt} : {}),
        sources: normalizedSources};
    }),
  };
}
