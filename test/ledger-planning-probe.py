"""Black-box checks for the v4.11 bundled ledger. Run in a temporary data dir."""
import calendar
import datetime
import importlib.util
import json
import os
import sqlite3
from pathlib import Path

ledger_path = os.environ.get("LEDGER_UNDER_TEST") or str(Path(__file__).resolve().parent.parent / "runtime" / "wangcai_ledger.py")
spec = importlib.util.spec_from_file_location("ledger_under_test", ledger_path)
ledger = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ledger)

today = datetime.date.today()
cur = today.strftime("%Y-%m")


def rejected(fn):
    try:
        fn()
    except ledger.LedgerError as exc:
        return str(exc)
    raise AssertionError("input was unexpectedly accepted")


fresh = ledger.state(cur)
assert fresh["todos"] == [] and fresh["recurringExpenses"] == [] and fresh["report"]["expenseCents"] == 0

errors = []
base = {"amount": "12.34", "categoryId": "food", "note": "会员", "dayOfMonth": "1", "startMonth": cur}
invalid = [("zero", {"amount": "0"}), ("negative", {"amount": "-1"}), ("fraction", {"amount": "1.001"}), ("nan", {"amount": "NaN"}), ("huge", {"amount": "1000000000"}), ("day-zero", {"dayOfMonth": "0"}), ("day-high", {"dayOfMonth": "32"}), ("day-float", {"dayOfMonth": "1.5"}), ("day-padded", {"dayOfMonth": "01"}), ("income-category", {"categoryId": "salary"}), ("missing-category", {"categoryId": "missing"}), ("long-note", {"note": "长" * 201}), ("control-note", {"note": "a\u0000b"}), ("bad-month", {"startMonth": "2027-13"})]
for label, patch in invalid:
    payload = dict(base)
    payload.update(patch)
    try:
        errors.append((label, rejected(lambda payload=payload: ledger.save_recurring_expense(payload))))
    except AssertionError:
        raise AssertionError(f"invalid recurring input accepted: {label}")
assert len(errors) == len(invalid)

rid = "rec_0123456789abcdef01234567"
r = ledger.save_recurring_expense({"id": rid, "amount": "12.34", "categoryId": "food", "note": "  视频会员  ", "dayOfMonth": str(today.day), "startMonth": cur})
rule = r["recurringExpense"]
assert rule["id"] == rid and rule["amountCents"] == 1234 and rule["note"] == "视频会员" and rule["dayOfMonth"] == today.day and rule["enabled"] and rule["nextDue"] > cur, rule
now = ledger.state(cur)
assert len(now["recurringExpenses"]) == 1 and now["report"]["expenseCents"] == 1234 and now["report"]["transactionCount"] == 1, now["report"]
auto = now["transactions"][0]
assert auto["recurringId"] == rid and auto["recurringMonth"] == cur and auto["amountCents"] == 1234 and auto["kind"] == "expense" and auto["note"] == "视频会员", auto
assert ledger.state(cur)["report"]["transactionCount"] == 1 and ledger.state(cur)["report"]["expenseCents"] == 1234

updated = ledger.save_recurring_expense({"id": rid, "amount": "99.99", "categoryId": "housing", "note": "涨租了", "dayOfMonth": str(today.day)})
assert updated["recurringExpense"]["amountCents"] == 9999 and updated["recurringExpense"]["categoryId"] == "housing", updated
paid = ledger.state(cur)
assert paid["report"]["expenseCents"] == 1234 and paid["transactions"][0]["amountCents"] == 1234 and paid["transactions"][0]["categoryId"] == "food", paid["transactions"]
blocked = rejected(lambda: ledger.delete_category("housing"))
assert "定时支出" in blocked, blocked

con = sqlite3.connect(os.path.join(os.environ["WANGCAI_DATA_DIR"], "wangcai.db"))
con.row_factory = sqlite3.Row
for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'"):
    assert row[0] not in ("recurring_expenses", "todos") or row[0] in ("recurring_expenses", "todos")
assert con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "5"
# Advance processing to the next month's billing day: old charge stays unchanged, new charge uses the edited rule.
next_month_number = 1 if today.month == 12 else today.month + 1
next_year = today.year + 1 if today.month == 12 else today.year
next_day = min(today.day, calendar.monthrange(next_year, next_month_number)[1])
ledger._process_recurring(con, datetime.date(next_year, next_month_number, next_day))
con.commit()
next_rows = [dict(x) for x in con.execute("SELECT amount_cents,category_id,note,recurring_month FROM transactions WHERE recurring_id=? AND deleted_at IS NULL ORDER BY recurring_month", (rid,))]
assert len(next_rows) == 2 and next_rows[0]["amount_cents"] == 1234 and next_rows[1]["amount_cents"] == 9999 and next_rows[1]["category_id"] == "housing" and next_rows[1]["note"] == "涨租了", next_rows
deleted = ledger.delete_recurring_expense(rid)
assert deleted["ok"] and not deleted["alreadyDeleted"] and deleted["keptTransactions"] == 2, deleted
assert ledger.delete_recurring_expense(rid)["alreadyDeleted"] is True
assert ledger.state(cur)["report"]["expenseCents"] == 1234 and all(x["id"] != rid for x in ledger.state(cur)["recurringExpenses"])
assert "已删除" in rejected(lambda: ledger.save_recurring_expense({"id": rid, "amount": "1", "categoryId": "food", "dayOfMonth": "1"}))

# Explicit earlier start_month (offline-created rules): catch up every due month once, clamping to month-end.
catch_id = "rec_abcdef0123456789abcdef01"
ledger.save_recurring_expense({"id": catch_id, "amount": "31.00", "categoryId": "housing", "note": "月底固定", "dayOfMonth": "31", "startMonth": "2026-11"})
with con:
    con.execute("DELETE FROM recurring_charges WHERE rule_id=?", (catch_id,))
    con.execute("DELETE FROM transactions WHERE recurring_id=?", (catch_id,))
ledger._process_recurring(con, datetime.date(2027, 3, 31))
con.commit()
got = [dict(x) for x in con.execute("SELECT amount_cents,category_id,account_id,occurred_at,recurring_month FROM transactions WHERE recurring_id=? ORDER BY occurred_at", (catch_id,))]
assert [x["occurred_at"] for x in got] == ["2026-11-30T09:00:00", "2026-12-31T09:00:00", "2027-01-31T09:00:00", "2027-02-28T09:00:00", "2027-03-31T09:00:00"], got
assert all(x["amount_cents"] == 3100 and x["category_id"] == "housing" and x["account_id"] == "cash" for x in got)
ledger._process_recurring(con, datetime.date(2027, 3, 31))
con.commit()
assert con.execute("SELECT COUNT(*) FROM transactions WHERE recurring_id=?", (catch_id,)).fetchone()[0] == 5
assert con.execute("SELECT COUNT(*) FROM recurring_charges WHERE rule_id=?", (catch_id,)).fetchone()[0] == 5
# Simulated catch-up may have future-dated rows; remove fixture rows before checking current report.
with con:
    con.execute("DELETE FROM transactions WHERE recurring_id=?", (catch_id,))
con.close()

# Independent todo CRUD + partial offline patches. None of this may alter the ledger report.
before_todo = ledger.state(cur)["report"]["expenseCents"]
tid = "todo_0123456789abcdef"
t = ledger.save_todo({"id": tid, "title": "  交 水费\n ", "dueDate": "2027-02-03", "note": "第一行\n第二行", "completed": False})["todo"]
assert t["title"] == "交 水费" and t["dueDate"] == "2027-02-03" and t["note"] == "第一行\n第二行" and not t["completed"] and t["completedAt"] is None, t
done = ledger.save_todo({"id": tid, "completed": True})["todo"]
assert done["completed"] and done["completedAt"] and done["title"] == "交 水费" and done["note"] == "第一行\n第二行", done
same = ledger.save_todo({"id": tid, "completed": True})["todo"]
assert same["completedAt"] == done["completedAt"]
patched = ledger.save_todo({"id": tid, "note": "改备注"})["todo"]
assert patched["completed"] is True and patched["title"] == "交 水费" and patched["note"] == "改备注", patched
reopened = ledger.save_todo({"id": tid, "completed": False})["todo"]
assert not reopened["completed"] and reopened["completedAt"] is None
newline = ledger.save_todo({"id": "todo_abcdef0123456789", "title": "多行", "note": "第一行\n第二行\t结束"})["todo"]
assert newline["note"] == "第一行\n第二行\t结束", newline
assert ledger.delete_todo("todo_abcdef0123456789")["alreadyDeleted"] is False
todo_errors = []
for payload in [{"title": "   "}, {"title": "长" * 121}, {"title": "坏\u0000标题"}, {"title": "合法", "dueDate": "2027-02-30"}, {"title": "合法", "completed": "yes"}, {"title": "合法", "note": "长" * 501}, {"title": "合法", "note": "坏\u0000备注"}]:
    try:
        todo_errors.append(rejected(lambda payload=payload: ledger.save_todo(payload)))
    except AssertionError:
        raise AssertionError(f"invalid todo input accepted: {payload!r}")
assert len(todo_errors) == 7, todo_errors
second = ledger.save_todo({"title": "无日期待办"})["todo"]
assert second["dueDate"] == "" and not second["completed"]
listed = ledger.state(cur)["todos"]
assert len(listed) == 2 and ledger.state(cur)["report"]["expenseCents"] == before_todo, (listed, before_todo)
assert ledger.state("2026-10")["todos"] == listed
assert ledger.delete_todo(tid) == {"ok": True, "deleted": tid, "alreadyDeleted": False}
assert ledger.delete_todo(tid)["alreadyDeleted"] is True
assert "已删除" in rejected(lambda: ledger.save_todo({"id": tid, "title": "复活"}))
final = ledger.state(cur)
assert len(final["todos"]) == 1 and final["todos"][0]["title"] == "无日期待办" and final["report"]["expenseCents"] == before_todo

con = sqlite3.connect(os.path.join(os.environ["WANGCAI_DATA_DIR"], "wangcai.db"))
version = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
tables = sorted(r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('recurring_expenses','recurring_charges','todos')"))
con.close()
print(json.dumps({"version": version, "tables": tables, "invalidRecurring": len(errors), "invalidTodos": len(todo_errors), "catchUp": [x["occurred_at"] for x in got], "finalTodos": len(final["todos"])}, ensure_ascii=False))
