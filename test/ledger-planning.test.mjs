import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import { findPython } from '../lib/index.js'
import { makeFakeDshHome, pythonEnv } from './support.mjs'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

test('monthly fixed expenses and todos stay isolated, validated, and idempotent', (t) => {
  const home = makeFakeDshHome(t)
  const python = findPython({}, process.env)
  assert.ok(python, 'Python 3.8+ is required')
  const result = spawnSync(python.command, [...python.prefix, path.join(root, 'test', 'ledger-planning-probe.py')], {
    env: pythonEnv(home, { WANGCAI_DATA_DIR: path.join(home, 'planning-data'), PYTHONDONTWRITEBYTECODE: '1' }),
    encoding: 'utf8',
  })
  assert.equal(result.status, 0, result.stderr || result.stdout)
  const got = JSON.parse(result.stdout)
  assert.equal(got.version, '5')
  assert.deepEqual(got.tables, ['recurring_charges', 'recurring_expenses', 'todos'])
  assert.equal(got.invalidRecurring, 14)
  assert.equal(got.invalidTodos, 7)
  assert.equal(got.finalTodos, 1)
  assert.equal(got.catchUp.length, 5)
})
