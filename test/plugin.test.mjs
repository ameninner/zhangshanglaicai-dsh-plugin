import assert from 'node:assert/strict'
import fs from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import { apply, findPython, isBridgeHealthy, prepareRuntime, resolveStateDir } from '../lib/index.js'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, '..')
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

function freePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer()
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address()
      server.close((error) => error ? reject(error) : resolve(port))
    })
  })
}

async function waitFor(predicate, timeoutMs = 12_000) {
  const until = Date.now() + timeoutMs
  while (Date.now() < until) {
    if (await predicate()) return true
    await delay(100)
  }
  return false
}

function harness(port, stateDir, extra = {}) {
  const logs = []
  const cleanups = []
  const logger = {
    info(line) { logs.push(['info', line]) },
    warn(line) { logs.push(['warn', line]) },
    error(line) { logs.push(['error', line]) },
  }
  // Model Cordis's service methods as context-sensitive.
  for (const method of ['info', 'warn', 'error']) {
    const original = logger[method]
    logger[method] = function (...args) {
      if (this !== logger) throw new TypeError('LoggerService method called without context')
      return original.apply(this, args)
    }
  }
  const ctx = {
    logger,
    effect(factory) { cleanups.push(factory()) },
  }
  apply(ctx, { port, stateDir, ...extra })
  return {
    logs,
    async dispose() { for (const cleanup of cleanups.reverse()) await cleanup() },
  }
}

test('manifest is an installable DSH bundle with no runtime dependencies', () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8'))
  assert.equal(pkg.dsh.bundle.patch, './cordis.patch.yml')
  assert.equal(pkg.dependencies, undefined)
  assert.equal(pkg.private, undefined)
  assert.equal(pkg.bin['zhangshanglaicai-pair'], './bin/pair.mjs')
  assert.ok(pkg.files.includes('runtime/remote_bridge.py'))
  assert.ok(pkg.files.includes('bin/pair.mjs'))
  const patch = fs.readFileSync(path.join(root, 'cordis.patch.yml'), 'utf8')
  assert.match(patch, /id: zhangshanglaicai-remote/)
  assert.match(patch, /name: dsh-zhangshanglaicai/)
})

test('state directory can be redirected for isolated profiles and tests', () => {
  assert.equal(resolveStateDir({ stateDir: '/tmp/example' }, {}), path.resolve('/tmp/example'))
  assert.equal(resolveStateDir({}, { ZHANGSHANGLAICAI_STATE_DIR: '/tmp/from-env' }), path.resolve('/tmp/from-env'))
  assert.match(resolveStateDir({}, {}), /\.dsh[/\\]zhangshanglaicai$/)
})

test('runtime preparation copies only code and pair helper, never credentials', () => {
  const stateDir = fs.mkdtempSync(path.join(os.tmpdir(), 'zlc-plugin-copy-'))
  try {
    const runtime = prepareRuntime(stateDir)
    assert.deepEqual(fs.readdirSync(runtime).sort(), ['remote_bridge.py', 'remote_pair.py', 'wangcai_ledger.py'])
    assert.ok(fs.statSync(stateDir).isDirectory())
    for (const name of ['remote_bridge.py', 'remote_pair.py', 'wangcai_ledger.py']) {
      assert.deepEqual(fs.readFileSync(path.join(runtime, name)), fs.readFileSync(path.join(root, 'runtime', name)))
      if (process.platform !== 'win32') assert.equal(fs.statSync(path.join(runtime, name)).mode & 0o777, 0o600)
    }
    if (process.platform !== 'win32') assert.equal(fs.statSync(stateDir).mode & 0o777, 0o700)
  } finally {
    fs.rmSync(stateDir, { recursive: true, force: true })
  }
})

test('missing Python is reported as unavailable without running a shell', () => {
  assert.equal(findPython({ python: path.join(os.tmpdir(), 'definitely-not-a-python-binary') }, process.env), null)
})

test('bundled bridge starts on an isolated port, survives a second plugin instance, and stops on dispose', { timeout: 30_000 }, async (t) => {
  const port = await freePort()
  const fakeDshHome = fs.mkdtempSync(path.join(os.tmpdir(), 'zlc-plugin-host-'))
  // Synthetic credential only: tests must work on a clean machine with no DSH profile.
  fs.writeFileSync(path.join(fakeDshHome, '.credentials.yaml'), [
    'records:',
    '  client-connection/browser-session:',
    '    payload:',
    `      secret: ${Buffer.alloc(32, 7).toString('base64url')}`,
    '',
  ].join('\n'), { mode: 0o600 })
  const previousDshHome = process.env.DSH_HOME
  process.env.DSH_HOME = fakeDshHome
  const primaryState = fs.mkdtempSync(path.join(os.tmpdir(), 'zlc-plugin-primary-'))
  const secondaryState = fs.mkdtempSync(path.join(os.tmpdir(), 'zlc-plugin-secondary-'))
  const primary = harness(port, primaryState)
  let secondary
  t.after(async () => {
    if (secondary) await secondary.dispose()
    await primary.dispose()
    if (previousDshHome === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = previousDshHome
    fs.rmSync(fakeDshHome, { recursive: true, force: true })
    fs.rmSync(primaryState, { recursive: true, force: true })
    fs.rmSync(secondaryState, { recursive: true, force: true })
  })
  assert.ok(await waitFor(() => isBridgeHealthy(port)), `bridge did not become healthy: ${JSON.stringify(primary.logs)}`)
  const health = await (await fetch(`http://127.0.0.1:${port}/health`)).json()
  assert.equal(health.service, 'zhangshanglaicai-remote')
  assert.equal(health.version, '1.5.0')
  assert.equal(health.computerName, '我的电脑')
  secondary = harness(port, secondaryState)
  assert.ok(await waitFor(() => secondary.logs.some(([, line]) => line.includes('already in use by another bridge process'))))
  assert.ok(await waitFor(() => isBridgeHealthy(port)))
  const runtime = path.join(primaryState, 'runtime')
  assert.ok(fs.statSync(path.join(runtime, 'bridge_identity.json')).isFile())
  assert.equal(fs.existsSync(path.join(secondaryState, 'runtime', 'bridge_identity.json')), false)
  assert.equal(fs.existsSync(path.join(runtime, 'bridge_token.txt')), false)
  assert.equal(fs.existsSync(path.join(runtime, 'remote_devices.json')), false)
  await secondary.dispose()
  await delay(300)
  assert.ok(await waitFor(() => isBridgeHealthy(port)), 'secondary teardown must not stop the externally owned bridge')
  await primary.dispose()
  assert.ok(await waitFor(async () => !(await isBridgeHealthy(port, 250))), 'primary bridge still listens after teardown')
})
