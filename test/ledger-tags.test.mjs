import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import { findPython } from '../lib/index.js'
import { makeFakeDshHome, pythonEnv } from './support.mjs'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

test('bundled ledger can rename a tag, reject duplicates, and remove a tag without touching amounts', (t) => {
  const home = makeFakeDshHome(t)
  const python = findPython({}, process.env)
  assert.ok(python, 'Python 3.8+ is required for bundled ledger tests')
  const env = pythonEnv(home, { WANGCAI_DATA_DIR: path.join(home, 'ledger-data'), PYTHONDONTWRITEBYTECODE: '1' })
  const script = [
    'import importlib.util, json, os, sys',
    'spec = importlib.util.spec_from_file_location("ledger", os.environ["LEDGER_UNDER_TEST"])',
    'ledger = importlib.util.module_from_spec(spec)',
    'spec.loader.exec_module(ledger)',
    'saved = ledger.save_transaction({"kind":"expense","amount":"128.50","categoryId":"food","tags":["出差","错拼标签","待定"],"occurredAt":"2026-12-31T12:00"})',
    'assert saved["ok"] and saved["transaction"]["amountCents"] == 12850',
    'before = ledger.state("2026-12")',
    'ids = {tag["name"]: tag["id"] for tag in before["tags"]}',
    'renamed = ledger.save_tag({"id": ids["错拼标签"], "name": "报销"})',
    'assert renamed["ok"] and renamed["tag"]["name"] == "报销" and renamed["tag"]["count"] == 1',
    'try:',
    '    ledger.save_tag({"id": ids["出差"], "name": "报销"})',
    '    raise AssertionError("duplicate rename was accepted")',
    'except ledger.LedgerError as error:',
    '    assert "同名" in str(error)',
    'deleted = ledger.delete_tag(ids["待定"])',
    'assert deleted["ok"] and deleted["unlinked"] == 1',
    'after = ledger.state("2026-12")',
    'tag_names = sorted(tag["name"] for tag in after["tags"])',
    'labels = sorted(name for item in after["transactions"] for name in item["tags"])',
    'report = after["report"]',
    'print(json.dumps({"ok": bool(saved["ok"] and renamed["ok"] and deleted["ok"]), "tags": tag_names, "labels": labels, "expense": report["expenseCents"], "count": report["transactionCount"], "byTag": sorted(item["name"] for item in report["byTag"])}))',
  ].join('\n')
  const result = spawnSync(python.command, [...python.prefix, '-c', script], {
    env: { ...env, LEDGER_UNDER_TEST: path.join(root, 'runtime', 'wangcai_ledger.py') },
    encoding: 'utf8',
  })
  assert.equal(result.status, 0, result.stderr || result.stdout)
  assert.deepEqual(JSON.parse(result.stdout), {
    ok: true,
    tags: ['出差', '报销'],
    labels: ['出差', '报销'],
    expense: 12850,
    count: 1,
    byTag: ['出差', '报销'],
  })
})
