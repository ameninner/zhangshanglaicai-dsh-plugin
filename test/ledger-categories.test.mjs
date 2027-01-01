import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import { findPython } from '../lib/index.js'
import { makeFakeDshHome, pythonEnv } from './support.mjs'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

test('bundled ledger adds and archives categories while preserving balances, labels and historical reports', (t) => {
  const home = makeFakeDshHome(t)
  const python = findPython({}, process.env)
  assert.ok(python, 'Python 3.8+ is required for bundled ledger tests')
  const env = pythonEnv(home, { WANGCAI_DATA_DIR: path.join(home, 'ledger-data'), PYTHONDONTWRITEBYTECODE: '1' })
  const script = [
    'import importlib.util, json, os, sqlite3',
    'spec = importlib.util.spec_from_file_location("ledger", os.environ["LEDGER_UNDER_TEST"])',
    'ledger = importlib.util.module_from_spec(spec); spec.loader.exec_module(ledger)',
    'fresh = ledger.state("2027-01")',
    'assert fresh["archivedCategories"] == [] and len(fresh["categories"]) == 17',
    'pet = "cat_0123456789abcdef"',
    'saved = ledger.save_category({"id":pet,"name":"  宠物  ","icon":"🐾","kind":"expense"})',
    'assert saved["ok"] and saved["category"]["name"] == "宠物" and saved["category"]["kind"] == "expense" and saved["category"]["builtin"] == 0',
    'def rejected(label, fn):',
    '    try: fn()',
    '    except ledger.LedgerError: return label',
    '    raise AssertionError("accepted "+label)',
    'errors = [rejected("同名支出分类", lambda: ledger.save_category({"id":"cat_0123456789abcdea","name":"  宠物  ","kind":"expense","icon":"🐶"})), rejected("空名称", lambda: ledger.save_category({"name":"   ","kind":"expense"})), rejected("错误类型", lambda: ledger.save_category({"name":"理财","kind":"equity"}))]',
    'income = ledger.save_category({"id":"cat_0123456789abcdeb","name":"宠物","icon":"💰","kind":"income"})',
    'assert income["ok"] and income["category"]["kind"] == "income"',
    'ledger.save_transaction({"id":"txn_0123456789abcdef","kind":"expense","amount":"88.80","categoryId":pet,"note":"猫粮","occurredAt":"2027-01-05T12:00"})',
    'ledger.save_transaction({"kind":"expense","amount":"20","categoryId":"food","occurredAt":"2027-01-06T12:00"})',
    'before = ledger.state("2027-01")',
    'assert any(c["id"] == pet and c["name"] == "宠物" for c in before["categories"])',
    'assert before["report"]["expenseCents"] == 10880 and before["report"]["byCategory"][0]["name"] == "宠物" and before["report"]["byCategory"][0]["amountCents"] == 8880',
    'deleted = ledger.delete_category(pet)',
    'assert deleted["ok"] and not deleted["alreadyDeleted"] and deleted["keptTransactions"] == 1',
    'errors.append(rejected("已删除分类不能再记账", lambda: ledger.save_transaction({"kind":"expense","amount":"1","categoryId":pet,"occurredAt":"2027-01-07T12:00"})))',
    'after = ledger.state("2027-01")',
    'assert all(c["id"] != pet for c in after["categories"])',
    'assert any(c["id"] == pet and c["name"] == "宠物" and c["icon"] == "🐾" for c in after["archivedCategories"])',
    'assert len(after["transactions"]) == 2 and [t for t in after["transactions"] if t["id"] == "txn_0123456789abcdef"][0]["categoryId"] == pet',
    'assert after["report"]["expenseCents"] == 10880 and after["report"]["transactionCount"] == 2',
    'assert after["report"]["byCategory"][0]["name"] == "宠物" and "宠物 ¥88.80" in after["report"]["aiBrief"]',
    'again = ledger.delete_category(pet)',
    'assert again["ok"] and again["alreadyDeleted"] is True and again["keptTransactions"] == 0',
    'restored = ledger.state("2027-01")',
    'assert len(restored["archivedCategories"]) == 1 and all(c["id"] != pet for c in restored["categories"])',
    'ledger.save_transaction({"kind":"expense","amount":"12","categoryId":"food","occurredAt":"2027-01-08T12:00"})',
    'income_ids = [c["id"] for c in restored["categories"] if c["kind"] == "income"]',
    'for cid in income_ids[:-1]: assert ledger.delete_category(cid)["keptTransactions"] == 0',
    'errors.append(rejected("最后一个收入分类", lambda: ledger.delete_category(income_ids[-1])))',
    'conn = sqlite3.connect(os.path.join(os.environ["WANGCAI_DATA_DIR"], "wangcai.db"))',
    'version = conn.execute("SELECT value FROM meta WHERE key=\'schema_version\'").fetchone()[0]',
    'columns = [r[1] for r in conn.execute("PRAGMA table_info(categories)")]',
    'conn.close()',
    'final = ledger.state("2027-01")',
    'print(json.dumps({"version":version,"hasArchivedColumn":"deleted_at" in columns,"errors":errors,"activeIncome":len([c for c in final["categories"] if c["kind"]=="income"]),"archivedCount":len(final["archivedCategories"]),"expense":final["report"]["expenseCents"],"reportNames":[c["name"] for c in final["report"]["byCategory"]],"aiBrief":final["report"]["aiBrief"]},ensure_ascii=False))',
  ].join('\n')
  const result = spawnSync(python.command, [...python.prefix, '-c', script], {
    env: { ...env, LEDGER_UNDER_TEST: path.join(root, 'runtime', 'wangcai_ledger.py') },
    encoding: 'utf8',
  })
  assert.equal(result.status, 0, result.stderr || result.stdout)
  const got = JSON.parse(result.stdout)
  assert.equal(got.version, '5')
  assert.equal(got.hasArchivedColumn, true)
  assert.deepEqual(got.errors, ['同名支出分类', '空名称', '错误类型', '已删除分类不能再记账', '最后一个收入分类'])
  assert.equal(got.activeIncome, 1)
  assert.equal(got.archivedCount, 7)
  assert.equal(got.expense, 12080)
  assert.deepEqual(got.reportNames, ['宠物', '餐饮'])
  assert.ok(got.aiBrief.includes('宠物 ¥88.80'))
  assert.ok(fs.existsSync(path.join(root, 'runtime', 'wangcai_ledger.py')))
})
