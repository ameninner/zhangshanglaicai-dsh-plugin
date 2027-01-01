#!/usr/bin/env python3
"""旺财本地账本：电脑上的单文件 SQLite，金额一律以整数分存储。"""
import datetime
import os
import re
import sqlite3
import threading
import unicodedata
import uuid
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

ROOT = os.path.abspath(os.environ.get("WANGCAI_DATA_DIR") or os.path.join(os.path.expanduser("~"), ".dsh", "wangcai"))
DB_PATH = os.path.join(ROOT, "wangcai.db")
MAX_CENTS = 999_999_999_99
SCHEMA_VERSION = 4
MAX_TAGS = 8
DEFAULT_ACCOUNT_ID = "cash"
_lock = threading.RLock()
_ready = set()


class LedgerError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


CATEGORIES = [
    ("food", "餐饮", "🍜", "expense", 10), ("transport", "交通", "🚇", "expense", 20),
    ("shopping", "购物", "🛍️", "expense", 30), ("daily", "日用", "🧴", "expense", 40),
    ("housing", "住房", "🏠", "expense", 50), ("telecom", "通讯", "📱", "expense", 60),
    ("entertainment", "娱乐", "🎮", "expense", 70), ("medical", "医疗", "💊", "expense", 80),
    ("education", "学习", "📚", "expense", 90), ("social", "人情", "🎁", "expense", 100),
    ("other", "其他", "📦", "expense", 110),
    ("salary", "工资", "💼", "income", 10), ("bonus", "奖金", "🏆", "income", 20),
    ("sidejob", "副业", "💡", "income", 30), ("invest", "理财", "📈", "income", 40),
    ("gift_income", "红包", "🧧", "income", 50), ("other_income", "其他收入", "💰", "income", 110),
]
ACCOUNTS = [
    ("cash", "现金", "cash", 0, 10), ("wechat", "微信", "wallet", 0, 20),
    ("alipay", "支付宝", "wallet", 0, 30), ("bank", "银行卡", "bank", 0, 40),
    ("credit", "信用卡", "credit", 0, 50),
]


def _connect():
    os.makedirs(ROOT, mode=0o700, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    if DB_PATH not in _ready:
        with _lock:
            if DB_PATH not in _ready:
                _init(conn)
                try:
                    os.chmod(DB_PATH, 0o600)
                except OSError:
                    pass
                _ready.add(DB_PATH)
    return conn


def _init(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS categories (
      id TEXT PRIMARY KEY, name TEXT NOT NULL, icon TEXT NOT NULL DEFAULT '',
      kind TEXT NOT NULL CHECK(kind IN ('expense','income')), builtin INTEGER NOT NULL DEFAULT 0,
      sort INTEGER NOT NULL DEFAULT 100, created_at TEXT NOT NULL, deleted_at TEXT
    );
    CREATE TABLE IF NOT EXISTS accounts (
      id TEXT PRIMARY KEY, name TEXT NOT NULL, icon TEXT NOT NULL DEFAULT 'wallet',
      kind TEXT NOT NULL DEFAULT 'asset', opening_cents INTEGER NOT NULL DEFAULT 0,
      builtin INTEGER NOT NULL DEFAULT 0, sort INTEGER NOT NULL DEFAULT 100, created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS transactions (
      id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('expense','income')),
      amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
      category_id TEXT NOT NULL REFERENCES categories(id), account_id TEXT NOT NULL REFERENCES accounts(id),
      note TEXT NOT NULL DEFAULT '', occurred_at TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      deleted_at TEXT, idempotency_key TEXT UNIQUE
    );
    CREATE TABLE IF NOT EXISTS tags (
      id TEXT PRIMARY KEY, name TEXT NOT NULL, normalized_name TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS transaction_tags (
      transaction_id TEXT NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
      tag_id TEXT NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
      created_at TEXT NOT NULL, PRIMARY KEY(transaction_id, tag_id)
    );
    CREATE TABLE IF NOT EXISTS balance_items (
      id TEXT PRIMARY KEY, name TEXT NOT NULL,
      kind TEXT NOT NULL CHECK(kind IN ('asset','liability')),
      amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
      note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      deleted_at TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_txn_occurred ON transactions(occurred_at) WHERE deleted_at IS NULL;
    CREATE INDEX IF NOT EXISTS idx_txn_category ON transactions(category_id) WHERE deleted_at IS NULL;
    CREATE INDEX IF NOT EXISTS idx_txn_tag ON transaction_tags(tag_id);
    CREATE INDEX IF NOT EXISTS idx_balance_active ON balance_items(kind,created_at) WHERE deleted_at IS NULL;
    """)
    category_columns = {row[1] for row in conn.execute("PRAGMA table_info(categories)")}
    if "deleted_at" not in category_columns:
        # v4: categories are archived instead of deleted, so old transactions keep their names/stats.
        conn.execute("ALTER TABLE categories ADD COLUMN deleted_at TEXT")
    now = _now()
    with conn:
        for cid, name, emoji, kind, order in CATEGORIES:
            conn.execute("INSERT OR IGNORE INTO categories(id,name,icon,kind,builtin,sort,created_at) VALUES(?,?,?,?,1,?,?)", (cid, name, emoji, kind, order, now))
        for aid, name, icon, opening, order in ACCOUNTS:
            conn.execute("INSERT OR IGNORE INTO accounts(id,name,icon,kind,opening_cents,builtin,sort,created_at) VALUES(?,?,?,'asset',?,1,?,?)", (aid, name, icon, opening, order, now))
        conn.execute("INSERT INTO meta(key,value) VALUES('schema_version',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(SCHEMA_VERSION),))


def _now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _month(value=None):
    if value is None or value == "":
        return datetime.date.today().strftime("%Y-%m")
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
        raise LedgerError("月份格式应为 YYYY-MM")
    return value


def _shift_month(month, delta):
    year, mon = map(int, month.split("-"))
    index = year * 12 + mon - 1 + delta
    return "%04d-%02d" % (index // 12, index % 12 + 1)


def _cents(value, opening=False):
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        raise LedgerError("金额格式不正确")
    if not dec.is_finite():
        raise LedgerError("金额格式不正确")
    if opening and value in ("", None):
        return 0
    scaled = dec * 100
    if scaled != scaled.to_integral_value():
        raise LedgerError("金额最多保留两位小数")
    cents = int(scaled)
    if (not opening and cents <= 0) or abs(cents) > MAX_CENTS:
        raise LedgerError("金额必须大于 0 且不超过 999,999,999.99")
    return cents


def _stamp_occurred(value):
    raw = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?", raw):
        raise LedgerError("记账时间格式应为 YYYY-MM-DDTHH:MM")
    try:
        dt = datetime.datetime.strptime(raw if len(raw) == 19 else raw + ":00", "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        raise LedgerError("记账时间无效")
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def _public_txn(row, tags=None):
    return {"id": row["id"], "kind": row["kind"], "amountCents": row["amount_cents"],
            "categoryId": row["category_id"], "accountId": row["account_id"], "note": row["note"],
            "tags": list(tags or []),
            "occurredAt": row["occurred_at"], "createdAt": row["created_at"], "updatedAt": row["updated_at"]}


def _category_rows(conn, archived=False):
    where = "deleted_at IS NOT NULL" if archived else "deleted_at IS NULL"
    order = "deleted_at,rowid" if archived else "sort,created_at,rowid"
    return [dict(r) for r in conn.execute(
        "SELECT id,name,icon,kind,builtin,sort FROM categories WHERE " + where + " ORDER BY " + order)]


def _clean_tags(value):
    """Normalize custom labels; names are unique case-insensitively, order follows the form."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise LedgerError("标签数据格式不正确")
    if len(value) > MAX_TAGS:
        raise LedgerError("每笔账最多添加 %d 个标签" % MAX_TAGS)
    result, seen = [], set()
    for raw in value:
        if not isinstance(raw, str):
            raise LedgerError("标签名称格式不正确")
        name = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", raw)).strip()
        name = re.sub(r"^#+", "", name).strip()
        if not name or len(name) > 16 or any(not ch.isprintable() for ch in name):
            raise LedgerError("每个标签需为 1–16 个可见字符")
        normalized = name.casefold()
        if normalized not in seen:
            result.append((name, normalized))
            seen.add(normalized)
    return result


def _tag_rows(conn):
    return [{"id": r["id"], "name": r["name"], "count": r["uses"]}
            for r in conn.execute("""SELECT t.id,t.name,COUNT(tr.id) AS uses FROM tags t
                LEFT JOIN transaction_tags tt ON tt.tag_id=t.id
                LEFT JOIN transactions tr ON tr.id=tt.transaction_id AND tr.deleted_at IS NULL
                GROUP BY t.id ORDER BY t.created_at,t.name""")]


def _txn_tag_map(conn):
    result = {}
    for r in conn.execute("""SELECT tt.transaction_id,t.name FROM transaction_tags tt
        JOIN tags t ON t.id=tt.tag_id JOIN transactions tr ON tr.id=tt.transaction_id
        WHERE tr.deleted_at IS NULL ORDER BY tt.created_at,t.name"""):
        result.setdefault(r["transaction_id"], []).append(r["name"])
    return result


def _sync_tags(conn, txn_id, tags, now):
    conn.execute("DELETE FROM transaction_tags WHERE transaction_id=?", (txn_id,))
    for name, normalized in tags:
        row = conn.execute("SELECT id FROM tags WHERE normalized_name=?", (normalized,)).fetchone()
        if row:
            tag_id = row["id"]
        else:
            tag_id = "tag_" + uuid.uuid4().hex[:20]
            conn.execute("INSERT INTO tags(id,name,normalized_name,created_at) VALUES(?,?,?,?)",
                         (tag_id, name, normalized, now))
        conn.execute("INSERT OR IGNORE INTO transaction_tags(transaction_id,tag_id,created_at) VALUES(?,?,?)",
                     (txn_id, tag_id, now))


def _account_rows(conn):
    rows = []
    for r in conn.execute("""SELECT a.id,a.name,a.icon,a.kind,a.opening_cents,a.builtin,a.sort,
        COALESCE(SUM(CASE WHEN t.kind='income' THEN t.amount_cents WHEN t.kind='expense' THEN -t.amount_cents ELSE 0 END),0) AS movement
        FROM accounts a LEFT JOIN transactions t ON t.account_id=a.id AND t.deleted_at IS NULL
        GROUP BY a.id ORDER BY a.sort,a.created_at"""):
        rows.append({"id": r["id"], "name": r["name"], "icon": r["icon"], "kind": r["kind"],
                     "openingCents": r["opening_cents"], "balanceCents": r["opening_cents"] + r["movement"], "builtin": bool(r["builtin"])})
    return rows


def _report(conn, month):
    def totals(m):
        r = conn.execute("""SELECT COALESCE(SUM(CASE WHEN kind='income' THEN amount_cents ELSE 0 END),0) AS income,
            COALESCE(SUM(CASE WHEN kind='expense' THEN amount_cents ELSE 0 END),0) AS expense, COUNT(*) AS count
            FROM transactions WHERE deleted_at IS NULL AND substr(occurred_at,1,7)=?""", (m,)).fetchone()
        return {"incomeCents": r["income"], "expenseCents": r["expense"], "balanceCents": r["income"] - r["expense"], "count": r["count"]}
    current, previous = totals(month), totals(_shift_month(month, -1))
    cats = []
    for r in conn.execute("""SELECT c.id,c.name,c.icon,SUM(t.amount_cents) AS cents,COUNT(*) AS count
        FROM transactions t JOIN categories c ON c.id=t.category_id
        WHERE t.deleted_at IS NULL AND t.kind='expense' AND substr(t.occurred_at,1,7)=?
        GROUP BY c.id ORDER BY cents DESC,c.sort""", (month,)):
        amount = r["cents"] or 0
        cats.append({"id": r["id"], "name": r["name"], "icon": r["icon"], "amountCents": amount, "count": r["count"],
                     "share": round(amount * 100.0 / current["expenseCents"], 1) if current["expenseCents"] else 0})
    daily = [dict(r) for r in conn.execute("""SELECT substr(occurred_at,1,10) AS day, SUM(amount_cents) AS cents, COUNT(*) AS count
        FROM transactions WHERE deleted_at IS NULL AND kind='expense' AND substr(occurred_at,1,7)=?
        GROUP BY day ORDER BY day""", (month,))]
    daily = [{"day": r["day"], "amountCents": r["cents"], "count": r["count"]} for r in daily]
    tags = []
    for r in conn.execute("""SELECT t.id,t.name,SUM(tr.amount_cents) AS cents,COUNT(*) AS count
        FROM transaction_tags tt JOIN tags t ON t.id=tt.tag_id JOIN transactions tr ON tr.id=tt.transaction_id
        WHERE tr.deleted_at IS NULL AND tr.kind='expense' AND substr(tr.occurred_at,1,7)=?
        GROUP BY t.id ORDER BY cents DESC,t.name""", (month,)):
        amount = r["cents"] or 0
        tags.append({"id": r["id"], "name": r["name"], "amountCents": amount, "count": r["count"],
                     "share": round(amount * 100.0 / current["expenseCents"], 1) if current["expenseCents"] else 0})
    trend = []
    for offset in range(-5, 1):
        m = _shift_month(month, offset)
        t = totals(m)
        trend.append({"month": m, "incomeCents": t["incomeCents"], "expenseCents": t["expenseCents"]})
    return {"month": month, "incomeCents": current["incomeCents"], "expenseCents": current["expenseCents"],
            "balanceCents": current["balanceCents"], "transactionCount": current["count"],
            "previous": previous, "byCategory": cats, "byTag": tags, "daily": daily, "trend": trend}


def _analysis_brief(report):
    def yuan(c):
        return ("-" if c < 0 else "") + "¥%s" % format(abs(c) / 100, ",.2f")
    lines = ["账本月份：%s（人民币）" % report["month"],
             "本月收入 %s，支出 %s，结余 %s，共 %d 笔。" % (yuan(report["incomeCents"]), yuan(report["expenseCents"]), yuan(report["balanceCents"]), report["transactionCount"]),
             "上月支出 %s，本月支出较上月 %s。" % (yuan(report["previous"]["expenseCents"]), ("增加 " + yuan(report["expenseCents"] - report["previous"]["expenseCents"])) if report["expenseCents"] >= report["previous"]["expenseCents"] else ("减少 " + yuan(report["previous"]["expenseCents"] - report["expenseCents"])))]
    if report["byCategory"]:
        lines.append("支出分类：" + "；".join("%s %s（%s，占 %.1f%%）" % (c["name"], yuan(c["amountCents"]), c["icon"], c["share"]) for c in report["byCategory"]) + "。")
    if report.get("byTag"):
        lines.append("支出标签（同一笔可带多个标签，标签金额不可直接相加）：" + "；".join("%s %s（%d 笔，占总支出的 %.1f%%）" % (t["name"], yuan(t["amountCents"]), t["count"], t["share"]) for t in report["byTag"]) + "。")
    if len(report["trend"]) > 1:
        lines.append("近六个月支出趋势：" + "；".join("%s %s" % (t["month"], yuan(t["expenseCents"])) for t in report["trend"]) + "。")
    return "\n".join(lines)


def _balance_rows(conn):
    rows = []
    for r in conn.execute("""SELECT id,name,kind,amount_cents,note,created_at,updated_at FROM balance_items
        WHERE deleted_at IS NULL ORDER BY CASE kind WHEN 'asset' THEN 0 ELSE 1 END,created_at,id"""):
        rows.append({"id": r["id"], "name": r["name"], "kind": r["kind"], "amountCents": r["amount_cents"],
                     "note": r["note"], "createdAt": r["created_at"], "updatedAt": r["updated_at"]})
    return rows


def _net_worth(items):
    assets = sum(item["amountCents"] for item in items if item["kind"] == "asset")
    liabilities = sum(item["amountCents"] for item in items if item["kind"] == "liability")
    return {"assetsCents": assets, "liabilitiesCents": liabilities, "netCents": assets - liabilities}


def state(month=None):
    month = _month(month)
    with _lock:
        conn = _connect()
        try:
            report = _report(conn, month)
            tag_map = _txn_tag_map(conn)
            txns = [_public_txn(r, tag_map.get(r["id"])) for r in conn.execute("""SELECT * FROM transactions WHERE deleted_at IS NULL
                AND substr(occurred_at,1,7)=? ORDER BY occurred_at DESC,created_at DESC LIMIT 1500""", (month,))]
            items = _balance_rows(conn)
            worth = _net_worth(items)
            brief = _analysis_brief(report)
            if items:
                def yuan(c):
                    return ("-" if c < 0 else "") + "¥%s" % format(abs(c) / 100, ",.2f")
                brief += "\n账本（按最新填写的余额，不随日常收支自动变动）：总资产 %s，总负债 %s，净资产 %s。" % (
                    yuan(worth["assetsCents"]), yuan(worth["liabilitiesCents"]), yuan(worth["netCents"]))
            report["aiBrief"] = brief
            return {"ok": True, "month": month, "categories": _category_rows(conn), "archivedCategories": _category_rows(conn, archived=True),
                    "accounts": _account_rows(conn),
                    "tags": _tag_rows(conn), "transactions": txns, "report": report, "balanceItems": items, "netWorth": worth}
        finally:
            conn.close()


def save_transaction(payload):
    if not isinstance(payload, dict):
        raise LedgerError("记账数据格式不正确")
    kind = payload.get("kind")
    if kind not in ("expense", "income"):
        raise LedgerError("请选择支出或收入")
    cents = _cents(payload.get("amount"))
    occurred = _stamp_occurred(payload.get("occurredAt"))
    note = str(payload.get("note") or "").strip()
    if len(note) > 500:
        raise LedgerError("备注不能超过 500 字")
    # An omitted tags field preserves labels on edit; an explicit list (including []) replaces them.
    tags = _clean_tags(payload.get("tags")) if "tags" in payload else None
    txn_id = payload.get("id")
    if txn_id is not None and (not isinstance(txn_id, str) or not re.fullmatch(r"txn_[0-9a-fA-Z_-]{8,64}", txn_id)):
        raise LedgerError("账目编号无效")
    key = payload.get("idempotencyKey")
    if key is not None:
        key = str(key).strip()[:160] or None
    now = _now()
    with _lock:
        conn = _connect()
        try:
            with conn:
                cat = conn.execute("SELECT id,kind,deleted_at FROM categories WHERE id=?", (str(payload.get("categoryId") or ""),)).fetchone()
                if not cat or cat["deleted_at"] is not None or cat["kind"] != kind:
                    raise LedgerError("请选择与收支类型匹配的分类")
                # The mobile form no longer asks for a payment account. Keep old clients working,
                # preserve an existing row's account on edit, and default new rows to one hidden account.
                requested_account = str(payload.get("accountId") or "").strip()
                existing = conn.execute("SELECT account_id FROM transactions WHERE id=?", (txn_id,)).fetchone() if txn_id else None
                if requested_account:
                    if not conn.execute("SELECT 1 FROM accounts WHERE id=?", (requested_account,)).fetchone():
                        raise LedgerError("所选账户不存在")
                    account_id = requested_account
                else:
                    account_id = existing["account_id"] if existing else DEFAULT_ACCOUNT_ID
                if not txn_id and key:
                    old = conn.execute("SELECT * FROM transactions WHERE idempotency_key=?", (key,)).fetchone()
                    if old:
                        return {"ok": True, "transaction": _public_txn(old, _txn_tag_map(conn).get(old["id"])), "duplicate": True}
                if txn_id and conn.execute("SELECT 1 FROM transactions WHERE id=?", (txn_id,)).fetchone():
                    conn.execute("""UPDATE transactions SET kind=?,amount_cents=?,category_id=?,account_id=?,note=?,occurred_at=?,updated_at=?,
                        deleted_at=NULL,idempotency_key=COALESCE(?,idempotency_key) WHERE id=?""",
                        (kind, cents, cat["id"], account_id, note, occurred, now, key, txn_id))
                else:
                    txn_id = txn_id or ("txn_" + uuid.uuid4().hex[:24])
                    conn.execute("""INSERT INTO transactions(id,kind,amount_cents,category_id,account_id,note,occurred_at,created_at,updated_at,idempotency_key)
                        VALUES(?,?,?,?,?,?,?,?,?,?)""", (txn_id, kind, cents, cat["id"], account_id, note, occurred, now, now, key))
                row = conn.execute("SELECT * FROM transactions WHERE id=?", (txn_id,)).fetchone()
                if tags is not None:
                    _sync_tags(conn, txn_id, tags, now)
            return {"ok": True, "transaction": _public_txn(row, _txn_tag_map(conn).get(txn_id))}
        except sqlite3.IntegrityError:
            raise LedgerError("这笔账已保存，请勿重复提交", 409)
        finally:
            conn.close()


def delete_transaction(txn_id):
    if not isinstance(txn_id, str) or not txn_id.startswith("txn_"):
        raise LedgerError("账目编号无效")
    with _lock:
        conn = _connect()
        try:
            with conn:
                cur = conn.execute("UPDATE transactions SET deleted_at=?,updated_at=? WHERE id=? AND deleted_at IS NULL", (_now(), _now(), txn_id))
            # Replaying an offline delete after a lost response is idempotent.
            return {"ok": True, "deleted": txn_id, "alreadyDeleted": cur.rowcount == 0}
        finally:
            conn.close()


def _category_name(value):
    name = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value or ""))).strip()
    if not name or len(name) > 12 or any(not ch.isprintable() for ch in name):
        raise LedgerError("分类名称需为 1–12 个可见字符")
    return name


def save_category(payload):
    if not isinstance(payload, dict):
        raise LedgerError("分类数据格式不正确")
    name = _category_name(payload.get("name"))
    kind = payload.get("kind")
    emoji = str(payload.get("icon") or "🏷️").strip()[:8] or "🏷️"
    cid = payload.get("id")
    if kind not in ("expense", "income"):
        raise LedgerError("请选择分类的收支类型")
    if cid is None:
        cid = "cat_" + uuid.uuid4().hex[:20]
    elif not isinstance(cid, str) or not re.fullmatch(r"(cat_[0-9a-f]{8,32}|[a-z_]+)", cid):
        raise LedgerError("分类编号无效")
    with _lock:
        conn = _connect()
        try:
            with conn:
                old = conn.execute("SELECT * FROM categories WHERE id=?", (cid,)).fetchone()
                if old and old["builtin"] and old["kind"] != kind:
                    raise LedgerError("内置分类不能更改收支类型")
                if old and old["deleted_at"] is not None:
                    raise LedgerError("分类已删除，请新建分类", 409)
                for row in conn.execute("SELECT id,name FROM categories WHERE deleted_at IS NULL AND kind=? AND id<>?", (kind, cid)):
                    if unicodedata.normalize("NFKC", row["name"]).casefold() == name.casefold():
                        raise LedgerError("已有同名分类")
                if old:
                    conn.execute("UPDATE categories SET name=?,icon=? WHERE id=?", (name, emoji, cid))
                else:
                    conn.execute("INSERT INTO categories(id,name,icon,kind,builtin,sort,created_at) VALUES(?,?,?,?,0,200,?)", (cid, name, emoji, kind, _now()))
            return {"ok": True, "category": dict(conn.execute("SELECT id,name,icon,kind,builtin,sort FROM categories WHERE id=?", (cid,)).fetchone())}
        finally:
            conn.close()


def delete_category(category_id):
    """Archive a category: hide it from new entries while preserving historical labels and reports."""
    if not isinstance(category_id, str) or not re.fullmatch(r"(cat_[0-9a-f]{8,32}|[a-z_]+)", category_id):
        raise LedgerError("分类编号无效")
    now = _now()
    with _lock:
        conn = _connect()
        try:
            with conn:
                old = conn.execute("SELECT id,kind,deleted_at FROM categories WHERE id=?", (category_id,)).fetchone()
                if not old or old["deleted_at"] is not None:
                    return {"ok": True, "deleted": category_id, "alreadyDeleted": True, "keptTransactions": 0}
                remaining = conn.execute("SELECT COUNT(*) AS n FROM categories WHERE kind=? AND deleted_at IS NULL", (old["kind"],)).fetchone()["n"]
                if remaining <= 1:
                    raise LedgerError("至少保留一个可用的%s分类" % ("支出" if old["kind"] == "expense" else "收入"))
                used = conn.execute("SELECT COUNT(*) AS n FROM transactions WHERE category_id=? AND deleted_at IS NULL", (category_id,)).fetchone()["n"]
                conn.execute("UPDATE categories SET deleted_at=? WHERE id=? AND deleted_at IS NULL", (now, category_id))
            return {"ok": True, "deleted": category_id, "alreadyDeleted": False, "keptTransactions": used}
        finally:
            conn.close()


def save_tag(payload):
    """Create a label or rename it in place; transaction links keep pointing at it."""
    if not isinstance(payload, dict):
        raise LedgerError("标签数据格式不正确")
    cleaned = _clean_tags([payload.get("name")])
    if not cleaned:
        raise LedgerError("标签名称不能为空")
    name, normalized = cleaned[0]
    tag_id = payload.get("id")
    raw_id = payload.get("id")
    if raw_id is not None and (not isinstance(raw_id, str) or not re.fullmatch(r"tag_[0-9a-f]{8,32}", raw_id)):
        raise LedgerError("标签编号无效")
    tag_id = tag_id or ("tag_" + uuid.uuid4().hex[:20])
    with _lock:
        conn = _connect()
        try:
            with conn:
                clash = conn.execute("SELECT 1 FROM tags WHERE normalized_name=? AND id<>?", (normalized, tag_id)).fetchone()
                if clash:
                    raise LedgerError("已有同名标签，请换一个名称")
                old = conn.execute("SELECT id FROM tags WHERE id=?", (tag_id,)).fetchone()
                if old:
                    conn.execute("UPDATE tags SET name=?,normalized_name=? WHERE id=?", (name, normalized, tag_id))
                else:
                    conn.execute("INSERT INTO tags(id,name,normalized_name,created_at) VALUES(?,?,?,?)", (tag_id, name, normalized, _now()))
            count = conn.execute("""SELECT COUNT(*) AS n FROM transaction_tags tt
                JOIN transactions tr ON tr.id=tt.transaction_id
                WHERE tt.tag_id=? AND tr.deleted_at IS NULL""", (tag_id,)).fetchone()["n"]
            return {"ok": True, "tag": {"id": tag_id, "name": name, "count": count}}
        finally:
            conn.close()


def delete_tag(tag_id):
    """Remove a label and its links only; never delete or alter any transaction."""
    if not isinstance(tag_id, str) or not re.fullmatch(r"tag_[0-9a-f]{8,32}", tag_id):
        raise LedgerError("标签编号无效")
    with _lock:
        conn = _connect()
        try:
            with conn:
                old = conn.execute("SELECT id FROM tags WHERE id=?", (tag_id,)).fetchone()
                if not old:
                    return {"ok": True, "deleted": tag_id, "unlinked": 0, "alreadyDeleted": True}
                count = conn.execute("""SELECT COUNT(*) AS n FROM transaction_tags tt
                    JOIN transactions tr ON tr.id=tt.transaction_id
                    WHERE tt.tag_id=? AND tr.deleted_at IS NULL""", (tag_id,)).fetchone()["n"]
                # The link table also cascades on tag deletion; explicit removal makes intent clear.
                conn.execute("DELETE FROM transaction_tags WHERE tag_id=?", (tag_id,))
                conn.execute("DELETE FROM tags WHERE id=?", (tag_id,))
            return {"ok": True, "deleted": tag_id, "unlinked": count}
        finally:
            conn.close()


def save_account(payload):
    if not isinstance(payload, dict):
        raise LedgerError("账户数据格式不正确")
    name = str(payload.get("name") or "").strip()
    aid = payload.get("id")
    opening = _cents(payload.get("openingBalance", 0), opening=True)
    icon = str(payload.get("icon") or "wallet")[:20]
    if not name or len(name) > 16:
        raise LedgerError("账户名称需为 1–16 个字")
    if aid is None:
        aid = "acct_" + uuid.uuid4().hex[:20]
    elif not isinstance(aid, str) or not re.fullmatch(r"(acct_[0-9a-f]{8,32}|[a-z_]+)", aid):
        raise LedgerError("账户编号无效")
    with _lock:
        conn = _connect()
        try:
            with conn:
                old = conn.execute("SELECT * FROM accounts WHERE id=?", (aid,)).fetchone()
                if conn.execute("SELECT 1 FROM accounts WHERE lower(name)=lower(?) AND id<>?", (name, aid)).fetchone():
                    raise LedgerError("已有同名账户")
                if old:
                    conn.execute("UPDATE accounts SET name=?,icon=?,opening_cents=? WHERE id=?", (name, icon, opening, aid))
                else:
                    conn.execute("INSERT INTO accounts(id,name,icon,kind,opening_cents,builtin,sort,created_at) VALUES(?,?,?,'asset',?,0,200,?)", (aid, name, icon, opening, _now()))
            return {"ok": True, "state": state()}
        finally:
            conn.close()


def _balance_text(value, label, limit, required=True):
    raw = str(value or "").strip()
    raw = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", raw)).strip()
    if (required and not raw) or len(raw) > limit or any(not ch.isprintable() for ch in raw):
        raise LedgerError("%s需为 1–%d 个可见字符" % (label, limit) if required else "%s不能超过 %d 个字符" % (label, limit))
    return raw


def save_balance_item(payload):
    """Create or edit a manually maintained balance-sheet item (asset or liability)."""
    if not isinstance(payload, dict):
        raise LedgerError("账本数据格式不正确")
    kind = payload.get("kind")
    if kind not in ("asset", "liability"):
        raise LedgerError("请选择资产或负债")
    name = _balance_text(payload.get("name"), "项目名称", 24)
    note = _balance_text(payload.get("note", ""), "备注", 200, required=False) if str(payload.get("note") or "").strip() else ""
    amount = _cents(payload.get("amount"), opening=True)
    if amount < 0:
        raise LedgerError("余额不能为负数，请按资产或负债类型填写")
    item_id = payload.get("id")
    if item_id is not None and (not isinstance(item_id, str) or not re.fullmatch(r"bal_[0-9a-f]{16,32}", item_id)):
        raise LedgerError("账本条目编号无效")
    item_id = item_id or ("bal_" + uuid.uuid4().hex[:24])
    now = _now()
    with _lock:
        conn = _connect()
        try:
            with conn:
                old = conn.execute("SELECT * FROM balance_items WHERE id=?", (item_id,)).fetchone()
                if old and old["deleted_at"] is not None:
                    raise LedgerError("账本条目已删除，请新建一条", 409)
                if old:
                    conn.execute("UPDATE balance_items SET name=?,kind=?,amount_cents=?,note=?,updated_at=? WHERE id=? AND deleted_at IS NULL",
                                 (name, kind, amount, note, now, item_id))
                else:
                    conn.execute("INSERT INTO balance_items(id,name,kind,amount_cents,note,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                                 (item_id, name, kind, amount, note, now, now))
                row = conn.execute("SELECT * FROM balance_items WHERE id=?", (item_id,)).fetchone()
            items = _balance_rows(conn)
            return {"ok": True, "item": {"id": row["id"], "name": row["name"], "kind": row["kind"],
                    "amountCents": row["amount_cents"], "note": row["note"], "createdAt": row["created_at"], "updatedAt": row["updated_at"]},
                    "netWorth": _net_worth(items)}
        finally:
            conn.close()


def delete_balance_item(item_id):
    if not isinstance(item_id, str) or not re.fullmatch(r"bal_[0-9a-f]{16,32}", item_id):
        raise LedgerError("账本条目编号无效")
    now = _now()
    with _lock:
        conn = _connect()
        try:
            with conn:
                cur = conn.execute("UPDATE balance_items SET deleted_at=?,updated_at=? WHERE id=? AND deleted_at IS NULL", (now, now, item_id))
            items = _balance_rows(conn)
            return {"ok": True, "deleted": item_id, "alreadyDeleted": cur.rowcount == 0, "netWorth": _net_worth(items)}
        finally:
            conn.close()
