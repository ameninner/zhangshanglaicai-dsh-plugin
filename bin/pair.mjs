#!/usr/bin/env node
// Terminal helper for pairing, inspecting, and revoking phones.
// Pass --help for usage. This process never contacts the network.
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import { findPython, prepareRuntime, resolveStateDir } from '../lib/index.js'

const env = process.env
const config = {}
const python = findPython(config, env)
if (!python) {
  console.error('未找到 Python 3.8+。请安装 Python 3 后重试。')
  process.exit(1)
}
let runtime
try {
  runtime = prepareRuntime(resolveStateDir(config, env))
} catch (cause) {
  console.error(`无法准备运行目录：${cause?.message || cause}`)
  process.exit(1)
}
const args = process.argv.slice(2)
if (args[0] === '--help' || args[0] === '-h') {
  console.log('用法：zhangshanglaicai-pair [--ttl 秒数 | --list | --revoke 设备ID | --revoke all]')
  console.log('不带参数会生成一个默认 10 分钟有效的一次性配对码。')
  process.exit(0)
}
const script = path.join(runtime, 'remote_pair.py')
const result = spawnSync(python.command, [...python.prefix, script, ...args], {
  env: { ...env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' },
  stdio: 'inherit',
  windowsHide: false,
})
if (result.error) {
  console.error(`配对工具启动失败：${result.error.message}`)
  process.exit(1)
}
process.exit(result.status ?? 1)
