import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

import { findPython } from '../lib/index.js'
import { makeFakeDshHome, pythonEnv } from './support.mjs'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

test('bundled ledger records assets and liabilities, computes net worth, and keeps retries idempotent', (t) => {
  const home = makeFakeDshHome(t)
  const python = findPython({}, process.env)
  assert.ok(python, 'Python 3.8+ is required for bundled ledger tests')
  const env = pythonEnv(home, { WANGCAI_DATA_DIR: path.join(home, 'ledger-data'), PYTHONDONTWRITEBYTECODE: '1' })
  const script = [
    'import importlib.util, json, os, sqlite3',
    'spec = importlib.util.spec_from_file_location("ledger", os.environ["LEDGER_UNDER_TEST"])',
    'ledger = importlib.util.module_from_spec(spec); spec.loader.exec_module(ledger)',
    'fresh = ledger.state("2027-01")',
    'assert fresh["balanceItems"] == [] and fresh["netWorth"] == {"assetsCents":0,"liabilitiesCents":0,"netCents":0}',
    'stamp = "2027-01-01T13:00:00.000Z"',
    'cash = ledger.save_balance_item({"id":"bal_0123456789abcdef","kind":"asset","name":" 现金 ","amount":"1200.50","note":"钱包和活期"})',
    'assert cash["ok"] and cash["item"]["name"] == "现金" and cash["item"]["amountCents"] == 120050',
    'debt = ledger.save_balance_item({"id":"bal_0123456789abcdea","kind":"liability","name":"信用卡待还","amount":"250.5","note":"每月8日还款"})',
    'assert debt["ok"] and debt["item"]["amountCents"] == 25050',
    'mid = ledger.state("2027-01")',
    'assert mid["netWorth"] == {"assetsCents":120050,"liabilitiesCents":25050,"netCents":95000}',
    'assert "总资产 ¥1,200.50" in mid["report"]["aiBrief"] and "总负债 ¥250.50" in mid["report"]["aiBrief"] and "净资产 ¥950.00" in mid["report"]["aiBrief"]',
    'assert "钱包和活期" not in mid["report"]["aiBrief"] and "每月8日还款" not in mid["report"]["aiBrief"]',
    'again = ledger.save_balance_item({"id":"bal_0123456789abcdef","kind":"asset","name":"现金","amount":"1200.50","note":"钱包和活期"})',
    'assert again["ok"] and len(ledger.state("2027-01")["balanceItems"]) == 2',
    'edited = ledger.save_balance_item({"id":"bal_0123456789abcdef","kind":"liability","name":"现金周转","amount":"0","note":"改为负债，余额可为0"})',
    'assert edited["item"]["kind"] == "liability" and edited["netWorth"]["netCents"] == -25050',
    'removed = ledger.delete_balance_item("bal_0123456789abcdea")',
    'assert removed["ok"] and not removed["alreadyDeleted"] and removed["netWorth"]["liabilitiesCents"] == 0 and len(removed["items"] if "items" in removed else ledger.state("2027-01")["balanceItems"]) == 1',
    'removed_again = ledger.delete_balance_item("bal_0123456789abcdea")',
    'assert removed_again["ok"] and removed_again["alreadyDeleted"] is True',
    'removed_cash = ledger.delete_balance_item("bal_0123456789abcdef")',
    'assert removed_cash["netWorth"] == {"assetsCents":0,"liabilitiesCents":0,"netCents":0}',
    'invalid = {}',
    'for label, payload in [("负资产",{"kind":"asset","name":"测试","amount":"-1"}),("未知类型",{"kind":"equity","name":"测试","amount":"1"}),("空名",{"kind":"asset","name":"   ","amount":"1"}),("三位小数",{"kind":"asset","name":"测试","amount":"1.001"}),("超长备注",{"kind":"asset","name":"测试","amount":"1","note":"甲"*201})]:',
    '    try: ledger.save_balance_item(payload); raise AssertionError("accepted "+label)',
    '    except ledger.LedgerError as error: invalid[label] = str(error)',
    'conn = sqlite3.connect(os.path.join(os.environ["WANGCAI_DATA_DIR"], "wangcai.db"))',
    'version = conn.execute("SELECT value FROM meta WHERE key=\'schema_version\'").fetchone()[0]',
    'invalid_columns = [r[1] for r in conn.execute("PRAGMA table_info(balance_items)")]',
    'conn.close()',
    'print(json.dumps({"ok":True,"version":version,"columns":invalid_columns,"invalidCount":len(invalid),"finalNet":ledger.state("2027-01")["netWorth"]},ensure_ascii=False))',
  ].join('\n')
  const result = spawnSync(python.command, [...python.prefix, '-c', script], {
    env: { ...env, LEDGER_UNDER_TEST: path.join(root, 'runtime', 'wangcai_ledger.py') },
    encoding: 'utf8',
  })
  assert.equal(result.status, 0, result.stderr || result.stdout)
  const got = JSON.parse(result.stdout)
  assert.equal(got.ok, true)
  assert.equal(got.version, '5')
  assert.equal(got.invalidCount, 5)
  for (const col of ['id', 'name', 'kind', 'amount_cents', 'note', 'created_at', 'updated_at', 'deleted_at']) {
    assert.ok(got.columns.includes(col), `missing balance_items.${col}`)
  }
  assert.deepEqual(got.finalNet, { assetsCents: 0, liabilitiesCents: 0, netCents: 0 })
})
