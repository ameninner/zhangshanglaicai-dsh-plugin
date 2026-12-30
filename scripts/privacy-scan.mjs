#!/usr/bin/env node
// Offline release gate: fail if the public package contains credentials,
// local account paths, device-specific identifiers, or private runtime state.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

// Optional target lets maintainers scan an extracted tarball or unpacked build.
const root = path.resolve(process.argv[2] || path.join(path.dirname(fileURLToPath(import.meta.url)), '..'))
const skipDirs = new Set(['.git', 'node_modules', 'coverage', '.plugin-market-cache'])
const runtimeState = new Set([
  '.DS_Store',
  '.env',
  '.credentials.yaml',
  'bridge_token.txt',
  'remote_devices.json',
  'remote_pairing.json',
  'bridge_identity.json',
  'bridge_name.txt',
])

const rules = [
  ['absolute user-home path', /(?:\/Users\/|\/home\/|[A-Za-z]:\\\\?Users\\\\?)[A-Za-z0-9._-]+[\\/]/, 'g'],
  ['WeChat account identifier', /\bwx_[0-9a-f]{16,}\b/g],
  ['GitHub access token', /\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b/g],
  ['API secret token', /\bsk-[A-Za-z0-9_-]{24,}\b/g],
  ['AWS access key', /\bAKIA[0-9A-Z]{16}\b/g],
  ['Slack token', /\bxox[baprs]-[A-Za-z0-9-]{12,}\b/g],
  ['private key block', new RegExp('-----BEGIN ' + '(?:[A-Z ]+ )?PRIVATE KEY-----')],
  ['email address', /\b[A-Za-z0-9._%+-]+@(?!example\.(?:com|org|net)\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g],
  ['RFC 1918 address', /\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b/g],
  ['concrete DSH session id', /\bsession-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b/g],
  ['embedded credential assignment', /\b(?:api[_-]?key|access[_-]?token|client[_-]?secret|password|passwd)\b\s*[:=]\s*["'][^"'\r\n]{12,}["']/gi],
]

function files(dir) {
  const out = []
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.isSymbolicLink()) continue
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      if (!skipDirs.has(entry.name)) out.push(...files(full))
    } else if (entry.isFile()) out.push(full)
  }
  return out
}

const findings = []
for (const file of files(root)) {
  const rel = path.relative(root, file).split(path.sep).join('/')
  const base = path.basename(file)
  if (runtimeState.has(base) || /\.(?:pem|key|p12|pfx|jks)$/i.test(base) || /^id_(?:rsa|dsa|ecdsa|ed25519)(?:\.pub)?$/.test(base)) {
    findings.push(`${rel}: private key, credential, or runtime-state filename`)
    continue
  }
  const text = fs.readFileSync(file).toString('latin1')
  const lines = text.split(/\r?\n/)
  for (const [name, pattern] of rules) {
    pattern.lastIndex = 0
    const hits = []
    for (let index = 0; index < lines.length; index++) {
      pattern.lastIndex = 0
      if (pattern.test(lines[index])) hits.push(index + 1)
    }
    if (hits.length) findings.push(`${rel}:${hits.slice(0, 8).join(',')}${hits.length > 8 ? ',…' : ''}: ${name}`)
  }
}

if (findings.length) {
  console.error(`隐私扫描失败：发现 ${findings.length} 处待处理项。扫描器不打印匹配到的敏感值。`)
  for (const finding of findings) console.error(`  ${finding}`)
  process.exit(1)
}
console.log(`隐私扫描通过：已检查 ${files(root).length} 个文件，未发现凭证、个人路径、私网地址或私有运行状态。`)
