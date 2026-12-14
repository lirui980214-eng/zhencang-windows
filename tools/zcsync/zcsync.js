'use strict';
/*
 * 帧藏「标签即文件夹」本机同步服务（Node.js 版）
 * 仅监听 127.0.0.1:8951，带 X-ZCSync-Token 校验。数据库与库根都取自程序安装目录，
 * 不依赖固定盘符或开发机路径。Node 22+ 自带 node:sqlite。
 */
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');

const APP_DIR = process.env.ZCSYNC_APP_DIR || path.resolve(__dirname, '..', '..');
const DB_PATH = process.env.ZCSYNC_DB || path.join(APP_DIR, 'data_home', 'gallery.db');
const TOKEN = 'zc-sync-2026-local';
const PORT = Number(process.env.ZCSYNC_PORT || 8951);
const KIND_FALLBACK = { image: '图片', video: '参考视频', audio: '音乐', doc: '文档', link: '链接', skill: 'skill' };

function db() {
  const conn = new DatabaseSync(DB_PATH);
  conn.exec('PRAGMA busy_timeout=15000');
  return conn;
}

function readLibraryRoot() {
  try {
    const f = path.join(APP_DIR, 'data_home', 'library_root.txt');
    const line = fs.readFileSync(f, 'utf8').split(/\r?\n/).map(s => s.trim()).find(Boolean);
    if (line) return line;
  } catch (_) {}
  return '';
}

function storageRoot() {
  const configured = readLibraryRoot();
  if (configured) return configured;
  try {
    const conn = db();
    const row = conn.prepare("select dir, count(*) c from items where kind='image' and dir <> '' group by dir order by c desc limit 1").get();
    conn.close();
    if (row && row.dir) return path.dirname(row.dir.replace(/[\\/]+$/, ''));
  } catch (_) {}
  return path.join(process.env.USERPROFILE || process.cwd(), 'Documents', '帧藏素材');
}

function kindDir(kind) {
  try {
    const conn = db();
    const row = conn.prepare("select dir, count(*) c from items where kind=? and dir <> '' group by dir order by c desc limit 1").get(kind);
    conn.close();
    if (row && row.dir) return row.dir.replace(/[\\/]+$/, '');
  } catch (_) {}
  return path.join(storageRoot(), KIND_FALLBACK[kind] || kind);
}

function safeJoin(base, ...parts) {
  const root = path.resolve(storageRoot());
  const p = path.resolve(base, ...parts.filter(Boolean));
  if (!(p === root || p.startsWith(root + path.sep))) throw new Error('路径越界：' + p);
  return p;
}

function targetDir(kind, type, tag) {
  const parts = [String(type || '').trim(), String(tag || '').trim()].filter(Boolean);
  return safeJoin(kindDir(kind), ...parts);
}

function uniquePath(destDir, filename) {
  let p = path.join(destDir, filename);
  if (!fs.existsSync(p)) return p;
  const ext = path.extname(filename);
  const stem = path.basename(filename, ext);
  let n = 1;
  for (;;) {
    p = path.join(destDir, `${stem} (${n})${ext}`);
    if (!fs.existsSync(p)) return p;
    n++;
  }
}

function moveFile(src, dest) {
  try { fs.renameSync(src, dest); }
  catch (e) {
    if (e && e.code !== 'EXDEV') throw e;
    fs.copyFileSync(src, dest);
    fs.unlinkSync(src);
  }
}

function opEnsure(kind, type, tag) {
  const d = targetDir(kind, type, tag);
  const created = !fs.existsSync(d);
  fs.mkdirSync(d, { recursive: true });
  return { ok: true, path: d, created };
}

function walkCount(dir) {
  let n = 0;
  for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
    if (ent.isDirectory()) n += walkCount(path.join(dir, ent.name));
    else n++;
  }
  return n;
}

function opPreview(kind, type, tag) {
  const d = targetDir(kind, type, tag);
  const exists = fs.existsSync(d);
  return { ok: true, path: d, exists, files: exists ? walkCount(d) : 0 };
}

function opMove(ids, kind, type, tag) {
  const d = targetDir(kind, type, tag);
  fs.mkdirSync(d, { recursive: true });
  const moved = [], skipped = [], failed = [];
  const conn = db();
  try {
    for (const i of ids) {
      const row = conn.prepare('select id,path,dir,filename from items where id=?').get(Number(i));
      if (!row) { failed.push({ id: i, why: '库里没有这条' }); continue; }
      const src = row.path;
      if (!src || !fs.existsSync(src) || !fs.statSync(src).isFile()) {
        failed.push({ id: i, why: '源文件不存在' }); continue;
      }
      if (path.resolve(path.dirname(src)) === d) { skipped.push({ id: i, why: '已经在目标目录' }); continue; }
      const name = row.filename || path.basename(src);
      const dest = uniquePath(d, name);
      try { moveFile(src, dest); }
      catch (e) { failed.push({ id: i, why: '移动失败：' + e.message }); continue; }
      try {
        conn.prepare("update items set path=?, dir=?, filename=?, mtime=?, updated_at=datetime('now','localtime') where id=?")
          .run(dest, d, path.basename(dest), Math.floor(fs.statSync(dest).mtimeMs / 1000), Number(i));
        moved.push({ id: i, from: src, to: dest });
      } catch (e) {
        try { moveFile(dest, src); } catch (_) {}
        failed.push({ id: i, why: '改库失败已回滚：' + e.message });
      }
    }
  } finally { conn.close(); }
  return { ok: true, dir: d, moved, skipped, failed };
}

function opRmdir(kind, type, tag, mode) {
  const d = targetDir(kind, type, tag);
  if (!fs.existsSync(d)) return { ok: true, removed: false, why: '目录不存在' };
  const entries = fs.readdirSync(d);
  if (!entries.length) { fs.rmdirSync(d); return { ok: true, removed: true, moved_out: 0, lost: 0 }; }
  if (mode === 'empty') return { ok: false, removed: false, why: `目录里还有 ${entries.length} 项` };
  const parent = path.dirname(d);
  let moved_out = 0, lost = 0;
  const conn = db();
  try {
    for (const name of entries) {
      const src = path.join(d, name);
      if (fs.statSync(src).isDirectory()) {
        const destDir = uniquePath(parent, name);
        moveFile(src, destDir);
        for (const row of conn.prepare('select id,path,dir from items where path like ?').all(d + path.sep + name + path.sep + '%')) {
          const newp = path.join(destDir, path.relative(src, row.path));
          conn.prepare('update items set path=?, dir=? where id=?').run(newp, path.dirname(newp), row.id);
          moved_out++;
        }
      } else {
        const dest = uniquePath(parent, name);
        try { moveFile(src, dest); moved_out++; }
        catch (_) { lost++; continue; }
        const row = conn.prepare('select id from items where path=?').get(src);
        if (row) conn.prepare("update items set path=?, dir=?, updated_at=datetime('now','localtime') where id=?").run(dest, parent, row.id);
      }
    }
  } finally { conn.close(); }
  let removed = false;
  try { fs.rmdirSync(d); removed = true; } catch (_) {}
  return { ok: true, removed, moved_out, lost };
}

function opRelocateAll(preview) {
  const plan = [];
  const conn = db();
  try {
    const rows = conn.prepare("select id, kind, path, type, tags from items where kind in ('image','video','audio') order by kind, type").all();
    for (const r of rows) {
      let tags = [];
      try { tags = JSON.parse(r.tags || '[]'); } catch (_) {}
      const typ = String(r.type || '').trim();
      const tag = String(tags[0] || '').trim();
      const d = targetDir(r.kind, typ, tag);
      if (r.path && path.resolve(path.dirname(r.path)) === d) continue;
      plan.push({ id: r.id, kind: r.kind, type: typ, tag, from: r.path, to_dir: d, file: path.basename(r.path || '') });
    }
  } finally { conn.close(); }
  if (preview) {
    return { ok: true, preview: true, count: plan.length, dirs: [...new Set(plan.map(p => p.to_dir))].slice(0, 200), items: plan.slice(0, 50) };
  }
  const res = { ok: true, preview: false, count: plan.length, moved: [], failed: [] };
  for (const p of plan) {
    const r = opMove([p.id], p.kind, p.type, p.tag);
    res.moved.push(...r.moved); res.failed.push(...r.failed);
  }
  return res;
}

function send(res, code, obj) {
  const body = Buffer.from(JSON.stringify(obj), 'utf8');
  res.writeHead(code, {
    'Content-Type': 'application/json; charset=utf-8',
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Headers': 'Content-Type, X-ZCSync-Token',
    'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
    'Content-Length': body.length,
  });
  res.end(body);
}

const server = http.createServer((req, res) => {
  if (req.method === 'OPTIONS') {
    res.writeHead(204, { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': 'Content-Type, X-ZCSync-Token', 'Access-Control-Allow-Methods': 'GET, POST, OPTIONS' });
    return res.end();
  }
  const u = new URL(req.url, `http://127.0.0.1:${PORT}`);
  if (u.pathname === '/health') return send(res, 200, { ok: true, root: storageRoot(), db: DB_PATH, port: PORT });
  if (req.headers['x-zcsync-token'] !== TOKEN) return send(res, 403, { ok: false, error: 'token' });
  try {
    if (req.method === 'GET') {
      if (u.pathname === '/preview') return send(res, 200, opPreview(u.searchParams.get('kind') || 'image', u.searchParams.get('type') || '', u.searchParams.get('tag') || ''));
      if (u.pathname === '/relocate/preview') return send(res, 200, opRelocateAll(true));
      return send(res, 404, { ok: false, error: 'no such path' });
    }
    if (req.method === 'POST') {
      let raw = '';
      req.on('data', c => { raw += c; if (raw.length > 1e6) req.destroy(); });
      req.on('end', () => {
        try {
          const body = JSON.parse(raw || '{}');
          if (u.pathname === '/ensure') return send(res, 200, opEnsure(body.kind || 'image', body.type || '', body.tag || ''));
          if (u.pathname === '/move') return send(res, 200, opMove(body.ids || [], body.kind || 'image', body.type || '', body.tag || ''));
          if (u.pathname === '/rmdir') return send(res, 200, opRmdir(body.kind || 'image', body.type || '', body.tag || '', body.mode || 'merge'));
          if (u.pathname === '/relocate') return send(res, 200, opRelocateAll(false));
          return send(res, 404, { ok: false, error: 'no such path' });
        } catch (e) { send(res, 500, { ok: false, error: e.message }); }
      });
      return;
    }
    send(res, 405, { ok: false, error: 'method not allowed' });
  } catch (e) { send(res, 500, { ok: false, error: e.message }); }
});

server.listen(PORT, '127.0.0.1', () => {
  console.log(`[zcsync] listening on 127.0.0.1:${PORT} db=${DB_PATH}`);
});
