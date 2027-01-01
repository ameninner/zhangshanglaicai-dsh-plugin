import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import { findPython, prepareRuntime } from '../lib/index.js'
import { makeFakeDshHome, pythonEnv } from './support.mjs'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, '..')

function run(command, args, env) {
  const result = spawnSync(command, args, { env, encoding: 'utf8' })
  assert.equal(result.status, 0, `command failed: ${result.stderr || result.stdout}`)
  return result.stdout
}

test('bundled privacy gate passes on the source tree', () => {
  const output = run(process.execPath, [path.join(root, 'scripts', 'privacy-scan.mjs')], process.env)
  assert.match(output, /隐私扫描通过/)
})

test('public metadata is present and matches the bridge version', () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8'))
  const bridge = fs.readFileSync(path.join(root, 'runtime', 'remote_bridge.py'), 'utf8')
  assert.equal(pkg.name, 'dsh-zhangshanglaicai')
  assert.equal(pkg.private, undefined)
  assert.equal(pkg.license, 'MIT')
  assert.equal(pkg.engines.dsh, '^0.4.0-rc.1')
  assert.equal(pkg.icon, 'assets/icon-192.png')
  assert.match(bridge, new RegExp(`^APP_VERSION = "${pkg.version.replaceAll('.', '\\.')}"$`, 'm'))
  for (const locale of ['zh', 'en']) {
    const text = fs.readFileSync(path.join(root, 'locale', `${locale}.json`), 'utf8')
    const messages = JSON.parse(text)
    assert.equal(typeof messages.meta.title, 'string')
    assert.equal(typeof messages.meta.description, 'string')
    assert.ok(messages.meta.description.length > 40)
    assert.doesNotMatch(text, /<[^>]+>|https?:\/\//)
  }
  const icon = fs.readFileSync(path.join(root, 'assets', 'icon-192.png'))
  assert.deepEqual([...icon.subarray(0, 8)], [137, 80, 78, 71, 13, 10, 26, 10])
  assert.ok(icon.length <= 32 * 1024, 'inline market icon should stay below 32 KiB')
})

test('fresh installation has neutral identity and creates sessions in the user home', (t) => {
  const home = makeFakeDshHome(t)
  const stateDir = path.join(home, 'zhangshanglaicai')
  const runtime = prepareRuntime(stateDir)
  const python = findPython({}, process.env)
  assert.ok(python, 'Python 3.8+ is required for bridge tests')
  const env = pythonEnv(home)

  const pairRun = run(python.command, [...python.prefix, path.join(runtime, 'remote_pair.py')], env)
  const code = /^PAIR_CODE=(\d{6})$/m.exec(pairRun)?.[1]
  assert.ok(code, 'pair helper should emit a one-time code')

  const script = [
    'import importlib.util, json, os',
    'spec = importlib.util.spec_from_file_location("bridge", os.environ["BRIDGE_UNDER_TEST"])',
    'm = importlib.util.module_from_spec(spec)',
    'spec.loader.exec_module(m)',
    'm.list_sessions = lambda: ([], [], [], [])',
    'm.model_catalog = lambda: []',
    'm.local_direct_candidates = lambda: []',
    'paired = m.pair_device(os.environ["PAIR_CODE"], "Test phone")',
    'boot = m.bootstrap()',
    'captured = {}',
    'def fake_rpc(method, args, *rest, **kw):',
    '    captured["method"] = method',
    '    captured["args"] = args',
    '    return {"sessionId": "test-session"}',
    'm.rpc = fake_rpc',
    'created = m.create_session()',
    'print(json.dumps({"pairHost": paired["host"], "pairComputer": paired["computerName"], "bootstrapHost": boot["host"], "bootstrapComputer": boot["computerName"], "version": paired["serverVersion"], "cwd": captured["args"]["cwd"], "home": m.HOME, "pairOk": paired["ok"] and bool(paired["token"]) }))',
  ].join('\n')
  const output = run(python.command, [...python.prefix, '-c', script], { ...env, BRIDGE_UNDER_TEST: path.join(runtime, 'remote_bridge.py'), PAIR_CODE: code })
  const result = JSON.parse(output)
  assert.equal(result.pairOk, true)
  assert.equal(result.version, '1.5.0')
  assert.equal(result.pairHost, '我的电脑')
  assert.equal(result.pairComputer, '我的电脑')
  assert.equal(result.bootstrapHost, '我的电脑')
  assert.equal(result.bootstrapComputer, '我的电脑')
  assert.equal(result.cwd, home)
  assert.equal(result.home, home)
  assert.equal(fs.existsSync(path.join(runtime, 'bridge_token.txt')), false)
})
