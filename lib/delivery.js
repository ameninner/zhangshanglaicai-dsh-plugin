/** Outbound file inbox shared with the local bridge. No network, no credentials. */
import { randomBytes } from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

export const MAX_DELIVERY_BYTES = 128 * 1024 * 1024
const MIME = {
  '.pdf': 'application/pdf', '.txt': 'text/plain', '.md': 'text/markdown', '.csv': 'text/csv',
  '.json': 'application/json', '.zip': 'application/zip', '.doc': 'application/msword',
  '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  '.xls': 'application/vnd.ms-excel', '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  '.ppt': 'application/vnd.ms-powerpoint', '.pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
  '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.gif': 'image/gif',
  '.mp3': 'audio/mpeg', '.m4a': 'audio/mp4', '.wav': 'audio/wav', '.mp4': 'video/mp4', '.mov': 'video/quicktime',
}

export function dataDir(env = process.env) {
  return path.resolve(env.WANGCAI_DATA_DIR || path.join(os.homedir(), '.dsh', 'wangcai'))
}

export function safeName(input) {
  const base = String(input || '').replaceAll('\\', '/').split('/').pop() || '文件'
  // Keep the user's original name for display/download, but never control chars.
  const clean = base.replace(/[\u0000-\u001f\u007f]/g, '').trim().slice(0, 180)
  return clean || '文件'
}

export function createDelivery({ filePath, sessionId, env = process.env, now = Date.now() }) {
  if (typeof filePath !== 'string' || !filePath.trim()) throw new Error('filePath must be a non-empty string')
  if (typeof sessionId !== 'string' || !/^[A-Za-z0-9._:-]{1,180}$/.test(sessionId)) throw new Error('invalid session id')
  const requested = filePath.startsWith('~/') ? path.join(os.homedir(), filePath.slice(2)) : filePath
  const source = path.resolve(requested)
  const stat = fs.statSync(source)
  if (!stat.isFile()) throw new Error('only regular files can be sent')
  if (stat.size > MAX_DELIVERY_BYTES) throw new Error('file exceeds the 128 MB delivery limit')
  const id = 'wc_' + randomBytes(12).toString('hex')
  const inbox = path.join(dataDir(env), 'inbox')
  const files = path.join(inbox, 'files')
  fs.mkdirSync(files, { recursive: true, mode: 0o700 })
  try { fs.chmodSync(path.join(dataDir(env), 'inbox'), 0o700) } catch {}
  const target = path.join(files, id)
  const temp = `${target}.tmp-${process.pid}-${randomBytes(4).toString('hex')}`
  fs.copyFileSync(source, temp, fs.constants.COPYFILE_EXCL)
  try { fs.chmodSync(temp, 0o600) } catch {}
  fs.renameSync(temp, target)
  const created = new Date(now)
  const meta = {
    id, sessionId, name: safeName(source), bytes: stat.size,
    mediaType: MIME[path.extname(source).toLowerCase()] || 'application/octet-stream',
    createdAt: created.toISOString(), expiresAt: new Date(now + 30 * 86400_000).toISOString(),
  }
  const record = path.join(inbox, `${id}.json`)
  try {
    fs.writeFileSync(record, JSON.stringify(meta) + '\n', { encoding: 'utf8', mode: 0o600, flag: 'wx' })
  } catch (error) {
    try { fs.unlinkSync(target) } catch {}
    throw error
  }
  return meta
}
