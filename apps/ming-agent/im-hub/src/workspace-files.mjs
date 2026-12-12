import { constantTimeEqual, validId } from './protocol.mjs';

export const filePathPattern = /^\/api\/files\/([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})$/u;
export const maxAttachmentBytes = 50 * 1024 * 1024;
const maxMessageFiles = 5;
const hostKeyPattern = /^[0-9a-f]{64}$/u;
const fileTypes = new Map(Object.entries({
  png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif', webp: 'image/webp',
  avif: 'image/avif', mp4: 'video/mp4', webm: 'video/webm', mov: 'video/quicktime',
  pdf: 'application/pdf', txt: 'text/plain', md: 'text/plain', csv: 'text/csv', json: 'application/json',
  tsv: 'text/plain', xml: 'text/plain', yaml: 'text/plain', yml: 'text/plain', toml: 'text/plain',
  log: 'text/plain', ini: 'text/plain', py: 'text/plain', js: 'text/plain', html: 'text/plain',
  css: 'text/plain', ts: 'text/plain', sh: 'text/plain',
  docx: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  pptx: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  xlsx: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
}));

export function attachmentIds(values) {
  if (!Array.isArray(values) || values.length > maxMessageFiles ||
      values.some(id => typeof id !== 'string' || !filePathPattern.test('/api/files/' + id)) ||
      new Set(values).size !== values.length) throw new Error('invalid_attachment');
  return values;
}

export function validHostKey(value) {
  return typeof value === 'string' && hostKeyPattern.test(value);
}

function error(status, code, message) {
  return Response.json({error: code, message}, {status, headers: {'Cache-Control': 'no-store'}});
}

function metadata(row) {
  return {id: row.id, name: row.name, mimeType: row.mime_type, size: row.size, hostId: row.host_id};
}

function requestedRange(header, size) {
  if (!header) return null;
  const range = /^bytes=(\d*)-(\d*)$/u.exec(header);
  if (!range || !range[1] && !range[2] || !size) return false;
  if (!range[1]) {
    const length = Math.min(Number(range[2]), size);
    return length > 0 ? {offset: size - length, length} : false;
  }
  const offset = Number(range[1]);
  const end = range[2] ? Math.min(Number(range[2]), size - 1) : size - 1;
  return offset <= end ? {offset, length: end - offset + 1} : false;
}

function encodeFilename(name) {
  return encodeURIComponent(name).replace(/['()*]/gu, letter => '%' + letter.charCodeAt(0).toString(16).toUpperCase());
}

export class WorkspaceFiles {
  constructor(sql, bucket) {
    this.sql = sql;
    this.bucket = bucket;
    this.writing = new Set();
    sql.exec(`CREATE TABLE IF NOT EXISTS workspace_files (
      id TEXT PRIMARY KEY, session_id TEXT NOT NULL, host_id TEXT NOT NULL, sender TEXT NOT NULL,
      name TEXT NOT NULL, mime_type TEXT NOT NULL, size INTEGER NOT NULL,
      ready INTEGER NOT NULL DEFAULT 0, published_at INTEGER
    );
    CREATE INDEX IF NOT EXISTS workspace_files_published ON workspace_files(published_at DESC)`);
  }

  row(id) { return this.sql.exec('SELECT * FROM workspace_files WHERE id=?', id).toArray()[0]; }

  resolve(ids, sessionId, hostId, sender) {
    return attachmentIds(ids).map(id => {
      const row = this.row(id);
      if (!row?.ready || row.session_id !== sessionId || hostId && row.host_id !== hostId ||
          sender && row.sender !== sender) throw new Error('invalid_attachment');
      return metadata(row);
    });
  }

  publish(files, now = Date.now()) {
    for (const {id} of files) this.sql.exec(
      'UPDATE workspace_files SET published_at=COALESCE(published_at,?) WHERE id=?', now, id);
  }

  resources() {
    return this.sql.exec('SELECT * FROM workspace_files WHERE published_at IS NOT NULL ORDER BY published_at DESC LIMIT 100')
      .toArray().map(row => ({
        id: row.id, title: row.name, kind: 'file', attachment: metadata(row), hostId: row.host_id,
        sourceSessionId: row.session_id, updatedAt: new Date(row.published_at).toISOString(),
      }));
  }

  async request(request, {id, sessionId, hostId, userId, role}) {
    if (!this.bucket) return error(503, 'file_storage_unavailable', '附件存储暂不可用。');
    const row = this.row(id);
    if (!['GET', 'HEAD', 'POST'].includes(request.method)) return error(405, 'method_not_allowed', '请求方法不支持。');
    if (!validId(sessionId) || !validId(hostId)) return error(400, 'invalid_attachment', '附件或会话标识无效。');
    const key = `users/${userId}/${id}`;
    if (request.method !== 'POST') {
      if (!row?.ready || row.session_id !== sessionId || row.host_id !== hostId ||
          role === 'relay' && row.sender === 'user' && !row.published_at) return error(404, 'file_not_found', '找不到此附件。');
      return this.download(request, key, row);
    }
    return this.upload(request, key, row, {id, sessionId, hostId, role});
  }

  async upload(request, key, row, {id, sessionId, hostId, role}) {
    let name;
    try { name = decodeURIComponent(request.headers.get('X-Ming-Filename') || '').trim(); }
    catch { return error(400, 'invalid_attachment', '文件名无效。'); }
    if (!name || name.length > 180 || /^[. ]|[. ]$/u.test(name) || /[\\/:*?"<>|\x00-\x1f\x7f]/u.test(name)) {
      return error(400, 'invalid_attachment', '文件名无效。');
    }
    const length = request.headers.get('Content-Length');
    const declared = request.headers.get('X-Ming-File-Size') ?? length;
    const size = /^\d+$/u.test(declared || '') ? Number(declared) : -1;
    if (size > maxAttachmentBytes) return error(413, 'too_large', '单个附件最大 50 MB。');
    if (!Number.isSafeInteger(size) || size < 1 || length !== null && size !== Number(length) || !request.body) {
      return error(400, 'invalid_attachment', '文件大小无效。');
    }
    const suffix = name.lastIndexOf('.');
    const mimeType = (suffix > 0 && fileTypes.get(name.slice(suffix + 1).toLowerCase())) || 'application/octet-stream';
    if (row && (row.session_id !== sessionId || row.host_id !== hostId || row.sender !== role ||
        row.name !== name || row.size !== size || row.mime_type !== mimeType)) {
      return error(409, 'file_conflict', '附件标识已被使用，请重新选择文件。');
    }
    if (row?.ready) {
      void request.body?.cancel().catch(() => {});
      return Response.json(metadata(row), {headers: {'Cache-Control': 'no-store'}});
    }
    if (this.writing.has(id)) return error(409, 'file_upload_in_progress', '附件仍在上传，请稍后重试。');
    this.writing.add(id);
    try {
      if (!row) this.sql.exec(
        'INSERT INTO workspace_files(id,session_id,host_id,sender,name,mime_type,size) VALUES(?,?,?,?,?,?,?)',
        id, sessionId, hostId, role, name, mimeType, size);
      const stream = new FixedLengthStream(size);
      const piping = request.body.pipeTo(stream.writable).catch(() => {});
      let object;
      try {
        object = await this.bucket.put(key, stream.readable, {
          onlyIf: new Headers({'If-None-Match': '*'}),
        });
      } finally {
        // A failed conditional write does not consume the stream.
        if (!stream.readable.locked) void stream.readable.cancel().catch(() => {});
        await piping;
      }
      object ??= await this.bucket.head(key);
      if (object?.size !== size) throw new Error('upload_size_mismatch');
      this.sql.exec('UPDATE workspace_files SET ready=1 WHERE id=?', id);
      return Response.json(metadata(this.row(id)), {status: 201, headers: {'Cache-Control': 'no-store'}});
    } catch {
      return error(503, 'file_upload_failed', '上传中断，请重试。');
    } finally {
      this.writing.delete(id);
    }
  }

  async download(request, key, row) {
    const range = requestedRange(request.headers.get('Range'), row.size);
    if (range === false) return new Response(null, {status: 416, headers: {
      'Content-Range': `bytes */${row.size}`, 'Cache-Control': 'no-store', 'Accept-Ranges': 'bytes',
    }});
    let object;
    try { object = request.method === 'HEAD' ? await this.bucket.head(key) :
      await this.bucket.get(key, range ? {range} : undefined); }
    catch { return error(503, 'file_storage_unavailable', '附件暂不可读，请稍后重试。'); }
    if (!object) return error(404, 'file_not_found', '找不到此附件。');
    const headers = {
      'Content-Length': String(range?.length ?? row.size), 'Content-Type': row.mime_type,
      'Content-Disposition': `attachment; filename*=UTF-8''${encodeFilename(row.name)}`,
      'Cache-Control': 'private, no-store', 'Accept-Ranges': 'bytes', 'X-Content-Type-Options': 'nosniff',
      'Content-Security-Policy': "sandbox; default-src 'none'",
    };
    if (range) headers['Content-Range'] = `bytes ${range.offset}-${range.offset + range.length - 1}/${row.size}`;
    return new Response(object.body ?? null, {status: range ? 206 : 200, headers});
  }
}

export function ownsRelayHost({registered, official, ticketHost, requestedHost, key}) {
  if (ticketHost) return ticketHost === requestedHost && official;
  return !official && validHostKey(key) && validHostKey(registered) && constantTimeEqual(key, registered);
}
