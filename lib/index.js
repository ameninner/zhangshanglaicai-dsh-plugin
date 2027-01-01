/**
 * DSH adapter for the Zhangshang Laicai (旺财) phone bridge.
 *
 * The adapter deliberately contains no credentials and makes no outbound
 * requests. On activation it starts the bundled local bridge script; the
 * bridge talks to this DSH instance using its own local browser-session key.
 * Pairing credentials are created by the bridge in the user's private state
 * directory and are never shipped with this package.
 */
import { spawn, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createDelivery } from './delivery.js'

const PACKAGE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const ASSET_DIR = path.join(PACKAGE_ROOT, 'runtime')
const RUNTIME_FILES = ['remote_bridge.py', 'remote_pair.py', 'wangcai_ledger.py']
const SERVICE = 'zhangshanglaicai-remote'
const DEFAULT_PORT = 3000
const MAX_RESTARTS = 3

function positivePort(value) {
  const raw = value === undefined || value === null || value === '' ? DEFAULT_PORT : value
  if (!/^\d+$/.test(String(raw))) throw new Error('bridge port must be an integer between 1 and 65535')
  const port = Number(raw)
  if (port < 1 || port > 65535) throw new Error('bridge port must be an integer between 1 and 65535')
  return port
}

export function resolveStateDir(config = {}, env = process.env) {
  return path.resolve(config.stateDir || env.ZHANGSHANGLAICAI_STATE_DIR || path.join(os.homedir(), '.dsh', 'zhangshanglaicai'))
}

/** Copy executable assets out of the (possibly read-only) plugin store. */
export function prepareRuntime(stateDir) {
  const runtime = path.join(stateDir, 'runtime')
  fs.mkdirSync(runtime, { recursive: true, mode: 0o700 })
  if (process.platform !== 'win32') {
    try { fs.chmodSync(stateDir, 0o700) } catch {}
  }
  for (const name of RUNTIME_FILES) {
    const from = path.join(ASSET_DIR, name)
    const to = path.join(runtime, name)
    const temporary = `${to}.tmp-${process.pid}`
    fs.copyFileSync(from, temporary)
    if (process.platform !== 'win32') fs.chmodSync(temporary, 0o600)
    fs.renameSync(temporary, to)
  }
  return runtime
}

export function readBridgeHealth(port, timeoutMs = 1500) {
  return new Promise((resolve) => {
    let settled = false
    const finish = (value) => {
      if (settled) return
      settled = true
      resolve(value)
    }
    const request = http.get({ host: '127.0.0.1', port, path: '/health', timeout: timeoutMs }, (response) => {
      let body = ''
      response.setEncoding('utf8')
      response.on('data', (chunk) => {
        if (body.length < 65536) body += chunk
      })
      response.on('end', () => {
        if (response.statusCode !== 200) return finish(null)
        try {
          const json = JSON.parse(body)
          finish(json?.ok === true && json?.service === SERVICE ? json : null)
        } catch { finish(null) }
      })
    })
    request.on('timeout', () => { request.destroy(); finish(null) })
    request.on('error', () => finish(null))
  })
}

export async function isBridgeHealthy(port, timeoutMs = 1500) {
  return (await readBridgeHealth(port, timeoutMs)) !== null
}

function hasPython(command, prefix, env) {
  try {
    const result = spawnSync(command, [...prefix, '-c', 'import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)'], {
      env,
      stdio: 'ignore',
      timeout: 5000,
      windowsHide: true,
    })
    return !result.error && result.status === 0
  } catch { return false }
}

/** Locate Python without invoking a shell or downloading an interpreter. */
export function findPython(config = {}, env = process.env) {
  const requested = config.python || env.ZHANGSHANGLAICAI_PYTHON
  if (requested) return hasPython(requested, [], env) ? { command: requested, prefix: [] } : null
  const candidates = process.platform === 'win32'
    ? [{ command: 'py', prefix: ['-3'] }, { command: 'python', prefix: [] }, { command: 'python3', prefix: [] }]
    : [{ command: 'python3', prefix: [] }, { command: 'python', prefix: [] }]
  for (const item of candidates) {
    if (hasPython(item.command, item.prefix, env)) return item
  }
  return null
}

function pipeLines(stream, write) {
  let pending = ''
  stream.setEncoding('utf8')
  stream.on('data', (chunk) => {
    pending += chunk
    const lines = pending.split(/\r?\n/)
    pending = lines.pop() || ''
    for (const line of lines) if (line.trim()) write(line.slice(0, 1000))
    if (pending.length > 8192) { write(pending.slice(0, 1000)); pending = '' }
  })
  stream.on('end', () => { if (pending.trim()) write(pending.slice(0, 1000)) })
}

/**
 * Start and supervise only the bridge process owned by this plugin.
 * An already-running compatible bridge is reused and is never killed on
 * teardown. Crashes are retried up to three times, with bounded backoff.
 */
function supervise(ctx, config, env) {
  const logger = ctx.logger || console
  // Cordis logger methods are bound to the service instance. Keep that
  // context when wrapping them; a detached method call can throw at runtime.
  const emit = (level, message) => {
    const line = `[zhangshanglaicai] ${message}`
    const method = logger?.[level]
    try {
      if (typeof method === 'function') return method.call(logger, line)
      console[level](line)
    } catch {
      // Logging must never crash the DSH host.
      try { console[level](line) } catch {}
    }
  }
  const info = (message) => emit('info', message)
  const warn = (message) => emit('warn', message)
  const error = (message) => emit('error', message)
  const port = positivePort(config.port ?? env.ZHANGSHANGLAICAI_PORT)
  const stateDir = resolveStateDir(config, env)
  let disposed = false
  let child = null
  let retryTimer = null
  let crashes = 0

  function ownedInstanceId() {
    try {
      const identity = JSON.parse(fs.readFileSync(path.join(stateDir, 'runtime', 'bridge_identity.json'), 'utf8'))
      return typeof identity?.instanceId === 'string' ? identity.instanceId : null
    } catch { return null }
  }

  async function launch() {
    if (disposed) return
    const health = await readBridgeHealth(port)
    if (health) {
      if (!disposed && health.instanceId && health.instanceId === ownedInstanceId()) {
        info(`reusing this installation's bridge on 127.0.0.1:${port}`)
      } else if (!disposed) {
        error(`port ${port} is already in use by another bridge process; set config.port or stop that process, then reload DSH`)
      }
      return
    }
    if (disposed) return
    let runtime, python
    try {
      runtime = prepareRuntime(stateDir)
      python = findPython(config, env)
    } catch (cause) {
      error(`could not prepare bridge runtime: ${cause?.message || cause}`)
      return
    }
    if (!python) {
      error('Python 3.8 or newer was not found. Install Python 3, then reload DSH. Optional: set ZHANGSHANGLAICAI_PYTHON to its executable.')
      return
    }
    const childEnv = { ...env, BRIDGE_PORT: String(port) }
    // Prefer the live web server origin over scanning process tables. This
    // works both in the desktop app and in CLI/headless web launches.
    try {
      const webServer = typeof ctx.get === 'function' ? ctx.get('webServer') : null
      const origin = typeof webServer?.getOrigin === 'function' ? webServer.getOrigin() : null
      if (typeof origin === 'string' && /^https?:\/\//.test(origin)) childEnv.DSH_WEB_URL = origin.replace(/\/+$/, '')
    } catch {}
    if (config.name) childEnv.BRIDGE_NAME = String(config.name)
    const startedAt = Date.now()
    const proc = spawn(python.command, [...python.prefix, path.join(runtime, 'remote_bridge.py')], {
      cwd: runtime,
      env: childEnv,
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    })
    child = proc
    pipeLines(proc.stdout, info)
    pipeLines(proc.stderr, warn)
    proc.once('error', (cause) => error(`bridge process error: ${cause?.message || cause}`))
    proc.once('exit', (code, signal) => {
      if (child === proc) child = null
      if (disposed) return
      if (Date.now() - startedAt > 60_000) crashes = 0
      crashes += 1
      if (crashes > MAX_RESTARTS) {
        error(`bridge exited (${code ?? signal}); automatic restart limit reached`)
        return
      }
      const delay = 750 * 2 ** (crashes - 1)
      warn(`bridge exited (${code ?? signal}); retry ${crashes}/${MAX_RESTARTS} in ${delay}ms`)
      retryTimer = setTimeout(launch, delay)
      retryTimer.unref?.()
    })
  }

  function stopChild() {
    const proc = child
    child = null
    if (!proc || proc.exitCode !== null || proc.signalCode !== null) return Promise.resolve()
    return new Promise((resolve) => {
      let done = false
      let timer
      const finish = () => {
        if (done) return
        done = true
        clearTimeout(timer)
        resolve()
      }
      proc.once('exit', finish)
      try { proc.kill('SIGTERM') } catch { finish(); return }
      timer = setTimeout(() => {
        try { proc.kill('SIGKILL') } catch {}
        finish()
      }, 1500)
      timer.unref?.()
    })
  }

  const ready = launch().catch((cause) => error(`bridge startup failed: ${cause?.message || cause}`))
  return {
    ready,
    async dispose() {
      disposed = true
      if (retryTimer) clearTimeout(retryTimer)
      await stopChild()
    },
  }
}

export function apply(ctx, config = {}) {
  const supervisor = supervise(ctx, config, process.env)
  ctx.effect(() => () => supervisor.dispose())
  registerDeliveryTool(ctx)
}

/**
 * Let the agent attach a real file to its reply in the paired app. The file is
 * copied into the bridge's private inbox; DSH delivers it as an authenticated
 * download. Registration is best-effort so older hosts still run the bridge.
 */
function registerDeliveryTool(ctx) {
  const mount = (scoped) => {
    let live = true
    Promise.resolve().then(async () => {
      let defineTool
      try { ({ defineTool } = await import('@deepseek-ai/dsh-tools')) } catch (error) {
        try { ctx.logger?.warn?.('[zhangshanglaicai] file delivery tool unavailable: ' + (error?.message || error)) } catch {}
        return
      }
      if (!live || typeof scoped?.tools?.register !== 'function') return
      const tool = defineTool({
        name: 'wangcai_send_file',
        description: '把电脑上的一个真实文件作为附件发到当前会话对应的手机 App。用户要在 App 里收到报告、图片、文档或压缩包时，在文件生成完成后调用；附件会和本条最终回复一起显示，不需要把文件内容粘贴进回复。',
        parameters: {
          path: { type: 'string', required: true, description: '要发送的现有普通文件的绝对路径（支持 ~/）。单个文件不超过 128 MB。' },
        },
        output: {
          schema: {
            type: 'object', additionalProperties: false,
            properties: {
              ok: { type: 'boolean', required: true }, id: { type: 'string' }, name: { type: 'string' },
              bytes: { type: 'integer' }, error: { type: 'string' },
            },
          },
          render: (value) => value.ok
            ? `已加入旺财附件发件箱：${value.name}（${value.bytes} 字节）。它会随当前回复显示在 App 中。`
            : `附件未能发送：${value.error || '未知错误'}`,
        },
        timeoutMs: 30000,
        execute: async (args, exec) => {
          try {
            const sessionId = exec?.agent?.session?.id
            if (typeof sessionId !== 'string' || !sessionId) return { ok: false, error: '当前调用没有可用的会话，无法投递到 App' }
            const meta = createDelivery({ filePath: args.path, sessionId, now: Date.now() })
            return { ok: true, id: meta.id, name: meta.name, bytes: meta.bytes }
          } catch (error) {
            return { ok: false, error: String(error?.message || error).slice(0, 300) }
          }
        },
      })
      try {
        scoped.effect(() => {
          const dispose = scoped.tools.register(tool)
          return () => { live = false; if (typeof dispose === 'function') dispose() }
        })
      } catch (error) {
        try { ctx.logger?.warn?.('[zhangshanglaicai] could not register file delivery tool: ' + (error?.message || error)) } catch {}
      }
    }).catch(() => {})
    return () => { live = false }
  }
  try {
    if (typeof ctx.inject === 'function') ctx.inject(['tools'], mount)
    else if (typeof ctx.get === 'function' && ctx.get('tools')) mount(ctx)
  } catch (error) {
    try { ctx.logger?.warn?.('[zhangshanglaicai] file delivery tool not mounted: ' + (error?.message || error)) } catch {}
  }
}
