"""记账：SQLite 本地账本 + CSV 导出（带 BOM，Excel / Numbers 直接打开不乱码）。"""

from __future__ import annotations

import csv
import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from . import fees
from .paths import DB_PATH, EXPORTS, ensure_dirs

STATUSES = ["plan", "buy", "receive", "wait", "list", "confirm", "sell", "done"]
STATUS_ZH = {
    "plan": "选饰品",
    "buy": "下单",
    "receive": "收货",
    "wait": "交易保护期",
    "list": "上架",
    "confirm": "手机确认",
    "sell": "等待成交",
    "done": "已完成",
    "cancelled": "已取消",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  target_cny REAL NOT NULL,
  status TEXT NOT NULL,
  received_at TEXT,
  unlock_at TEXT,
  listed_at TEXT,
  done_at TEXT,
  inv_before TEXT,
  notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS lines (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id INTEGER NOT NULL REFERENCES batches(id),
  name TEXT NOT NULL,
  name_zh TEXT,
  platform TEXT,
  qty INTEGER NOT NULL,
  plan_buy_each REAL,
  plan_net_each REAL,
  plan_ratio REAL,
  bought_qty INTEGER DEFAULT 0,
  buy_each REAL,
  bought_at TEXT,
  received_qty INTEGER DEFAULT 0,
  list_price_each REAL,
  sold_qty INTEGER DEFAULT 0,
  sold_price_each REAL,
  net_total REAL,
  sold_at TEXT,
  notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  batch_id INTEGER,
  kind TEXT NOT NULL,
  detail TEXT
);
CREATE TABLE IF NOT EXISTS market_index (
  ts TEXT NOT NULL,
  n INTEGER,
  best REAL,
  p25 REAL,
  median REAL,
  source TEXT
);
CREATE TABLE IF NOT EXISTS blacklist (
  name TEXT PRIMARY KEY,
  name_zh TEXT,
  reason TEXT,
  added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watch_state (
  line_id INTEGER PRIMARY KEY,
  undercut INTEGER DEFAULT 0,
  in_inventory INTEGER DEFAULT 0,
  checked_at TEXT
);
CREATE TABLE IF NOT EXISTS price_history (
  appid INTEGER NOT NULL,
  ts TEXT NOT NULL,
  price REAL,
  initial REAL,
  discount INTEGER,
  source TEXT
);
CREATE INDEX IF NOT EXISTS idx_price_history ON price_history(appid, ts);
CREATE TABLE IF NOT EXISTS player_history (
  appid INTEGER NOT NULL,
  ts TEXT NOT NULL,
  players INTEGER
);
CREATE INDEX IF NOT EXISTS idx_player_history ON player_history(appid, ts);
CREATE TABLE IF NOT EXISTS sale_calendar (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  start TEXT NOT NULL,
  end TEXT NOT NULL,
  note TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS wishlist (
  appid INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  price REAL,
  initial REAL,
  discount INTEGER DEFAULT 0,
  updated_at TEXT,
  added_at TEXT NOT NULL
);
-- v0.8 阶段 3a：饰品价格历史（Steam 饰品页内嵌的公开数据，美元成交中位价 + 成交笔数，按天）
CREATE TABLE IF NOT EXISTS item_history (
  name TEXT NOT NULL,
  day TEXT NOT NULL,
  median_usd REAL,
  purchases INTEGER,
  PRIMARY KEY (name, day)
);
CREATE TABLE IF NOT EXISTS item_history_meta (
  name TEXT PRIMARY KEY,
  fetched_at TEXT,
  points INTEGER,
  first_day TEXT,
  error TEXT
);
-- 每次复核记下的人民币价格快照（以后估计“第三方价/Steam 价”的走势用）
CREATE TABLE IF NOT EXISTS item_prices (
  name TEXT NOT NULL,
  ts TEXT NOT NULL,
  buy_cny REAL,
  steam_low REAL,
  steam_median REAL,
  volume INTEGER,
  skinpan_ratio REAL,
  verified_ratio REAL,
  trend7 REAL
);
CREATE INDEX IF NOT EXISTS idx_item_prices_name ON item_prices(name, ts);
-- v0.9.2：后台队列的节奏和退避时间（重启 App 后接着用，不会一启动就再撞一次限流）
-- v0.15 CSQAQ：名字 → good_id（找不到的记 NULL，7 天后再查）
CREATE TABLE IF NOT EXISTS csqaq_ids (
  name TEXT PRIMARY KEY,
  good_id INTEGER,
  checked_at TEXT NOT NULL
);
-- v0.15 持仓估值：没完成的批次里每行饰品按现价估的到手（source = csqaq / snapshot）
CREATE TABLE IF NOT EXISTS line_marks (
  line_id INTEGER NOT NULL,
  ts TEXT NOT NULL,
  steam_price REAL,
  net_each REAL,
  source TEXT
);
CREATE INDEX IF NOT EXISTS idx_line_marks ON line_marks(line_id, ts);
CREATE TABLE IF NOT EXISTS bg_state (
  key TEXT PRIMARY KEY,
  value TEXT
);
"""


def get_state(key: str, default: Any = None) -> Any:
    """读后台状态（JSON）。读不到或坏了返回 default。"""
    try:
        r = connect().execute("SELECT value FROM bg_state WHERE key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default
    except (sqlite3.Error, ValueError, TypeError):
        return default


def set_state(key: str, value: Any) -> None:
    try:
        con = connect()
        con.execute("INSERT OR REPLACE INTO bg_state(key,value) VALUES (?,?)", (key, json.dumps(value)))
        con.commit()
    except sqlite3.Error:
        pass  # 只是节奏记录，写不进去不影响功能


def now() -> str:
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")


_initialized: set[str] = set()
_init_lock = threading.Lock()


def connect() -> sqlite3.Connection:
    """打开账本。建表、迁移、开启 WAL 每个数据库文件只做一次（不是每次连接都做）。
    WAL + busy timeout：后台线程写入时，界面的读写不容易遇到 database is locked。"""
    ensure_dirs()
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    key = str(DB_PATH)
    if key not in _initialized:
        with _init_lock:
            if key not in _initialized:
                con.execute("PRAGMA journal_mode=WAL")
                con.executescript(SCHEMA)
                _migrate(con)
                _initialized.add(key)
    con.execute("PRAGMA busy_timeout=15000")
    return con


MIGRATIONS = {
    "lines": {"sold_price_each": "REAL"},
    # v0.10：这批倒的是什么（skin/case/tf2key）；保护期结束时核对库存的结果（JSON）
    "batches": {"kind": "TEXT DEFAULT 'skin'", "inv_check": "TEXT"},
    # v0.7 活动日历：类型（sale/major/update/holiday/other）和风险窗口（开始前、结束后各几天）
    "sale_calendar": {"kind": "TEXT DEFAULT 'sale'", "risk_before": "INTEGER", "risk_after": "INTEGER"},
    # 愿望单 v0.4：史低（ITAD）、提醒、评测、在线人数、已购买
    "wishlist": {
        "itad_id": "TEXT", "low_price": "REAL", "low_regular": "REAL", "low_cut": "INTEGER", "low_ts": "TEXT",
        "low_updated": "TEXT", "target_price": "REAL", "alert_on_low": "INTEGER DEFAULT 0",
        "notified_discount": "INTEGER DEFAULT 0", "notified_target": "INTEGER DEFAULT 0", "notified_low": "INTEGER DEFAULT 0",
        "reviews_desc": "TEXT", "reviews_pct": "INTEGER", "reviews_total": "INTEGER", "reviews_updated": "TEXT",
        "players": "INTEGER", "players_ts": "TEXT",
        # v0.9.4：当前折扣预计结束时间（ITAD，本机时间）和上次查询时间；折扣结束或变化时清空
        "sale_ends": "TEXT", "sale_ends_checked": "TEXT",
        "purchased_at": "TEXT", "purchase_price": "REAL", "purchase_ratio": "REAL", "purchase_cash": "REAL",
        # v0.17：从哪来（steam = 从 Steam 愿望单导入，manual = 在 app 里搜索添加；旧数据为空，按 steam 处理）
        # 和 Steam 愿望单上没有了的时间（买了或在 Steam 上删了；保留 REMOVED_KEEP_DAYS 天，可以补记“已购买”）
        "source": "TEXT", "removed_at": "TEXT",
    },
}


def _migrate(con: sqlite3.Connection) -> None:
    """给旧账本补上后来新增的列。"""
    for table, cols in MIGRATIONS.items():
        have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols.items():
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    con.commit()


def log(con: sqlite3.Connection, batch_id: int | None, kind: str, detail: str = "") -> None:
    con.execute("INSERT INTO events(ts,batch_id,kind,detail) VALUES (?,?,?,?)", (now(), batch_id, kind, detail))
    con.commit()


# ---------- batches ----------

def new_batch(con: sqlite3.Connection, target: float, lines: Iterable[dict[str, Any]], kind: str = "skin") -> int:
    lines = list(lines)
    cur = con.execute("INSERT INTO batches(created_at,target_cny,status,kind) VALUES (?,?,?,?)", (now(), target, "buy", kind))
    bid = int(cur.lastrowid)
    for l in lines:
        con.execute(
            "INSERT INTO lines(batch_id,name,name_zh,platform,qty,plan_buy_each,plan_net_each,plan_ratio) VALUES (?,?,?,?,?,?,?,?)",
            (bid, l["name"], l.get("name_zh"), l.get("platform"), l["qty"], l.get("buy_each"), l.get("net_each"), l.get("ratio")),
        )
    con.commit()
    log(con, bid, "plan", f"目标 ¥{target:.2f}，{len(lines)} 种饰品")
    return bid


def active_batch(con: sqlite3.Connection) -> sqlite3.Row | None:
    return con.execute(
        "SELECT * FROM batches WHERE status NOT IN ('done','cancelled') ORDER BY id DESC LIMIT 1"
    ).fetchone()


def active_batches(con: sqlite3.Connection) -> list[sqlite3.Row]:
    """所有没完成的批次（v0.11 起可以几批同时进行），按批次号从小到大。"""
    return con.execute("SELECT * FROM batches WHERE status NOT IN ('done','cancelled') ORDER BY id").fetchall()


def get_batch(con: sqlite3.Connection, bid: int) -> sqlite3.Row | None:
    return con.execute("SELECT * FROM batches WHERE id=?", (bid,)).fetchone()


def batch_lines(con: sqlite3.Connection, bid: int) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM lines WHERE batch_id=? ORDER BY id", (bid,)).fetchall()


def set_status(con: sqlite3.Connection, bid: int, status: str, **cols: Any) -> None:
    sets = ["status=?"] + [f"{k}=?" for k in cols]
    con.execute(f"UPDATE batches SET {', '.join(sets)} WHERE id=?", (status, *cols.values(), bid))
    con.commit()
    log(con, bid, "status", STATUS_ZH.get(status, status))


def update_line(con: sqlite3.Connection, line_id: int, **cols: Any) -> None:
    if not cols:
        return
    sets = ", ".join(f"{k}=?" for k in cols)
    con.execute(f"UPDATE lines SET {sets} WHERE id=?", (*cols.values(), line_id))
    con.commit()


def unlock_time(received_at: str, days: int) -> str:
    t = datetime.fromisoformat(received_at) + timedelta(days=days, hours=1)
    return t.replace(microsecond=0).isoformat(sep=" ")


# ---------- 统计 ----------

def batch_summary(con: sqlite3.Connection, bid: int) -> dict[str, Any]:
    rows = batch_lines(con, bid)
    cash = sum((r["buy_each"] or 0) * (r["bought_qty"] or 0) for r in rows)
    net = sum(r["net_total"] or 0 for r in rows)
    sold_cost = sum((r["buy_each"] or 0) * (r["sold_qty"] or 0) for r in rows)
    unsold = sum(max(0, (r["bought_qty"] or 0) - (r["sold_qty"] or 0)) for r in rows)
    return {
        "cash": round(cash, 2),
        "net": round(net, 2),
        # 已卖部分的比例：卖掉的那些饰品的成本 ÷ 到手
        "ratio": round(sold_cost / net, 4) if net else None,
        "saved": round(net - sold_cost, 2) if net else None,
        # 全部现金 ÷ 到手：把没到货、没卖出的也算成本，批次结束后这才是真实花费
        "cash_ratio": round(cash / net, 4) if net else None,
        "unsold": unsold,
    }


def net_for_sale(price_each_cny: float, qty: int) -> float:
    return round(fees.net_from_price(round(price_each_cny * 100)) * qty / 100, 2)


# ---------- 导出 ----------

LINE_HEADERS = [
    "批次", "批次创建", "状态", "饰品", "英文名", "平台", "计划件数", "计划买入单价", "计划比例",
    "实际买入件数", "实际买入单价", "买入总额", "买入时间", "收货件数", "收货时间", "可出售时间",
    "Steam 挂单单价", "已卖件数", "成交单价（买家支付）", "Steam 到手总额", "实际比例", "卖出时间", "备注",
]


def export_csv(con: sqlite3.Connection, path: Path | None = None) -> Path:
    ensure_dirs()
    path = path or EXPORTS / "ledger.csv"
    rows = con.execute(
        "SELECT l.*, b.created_at AS b_created, b.status AS b_status, b.received_at, b.unlock_at "
        "FROM lines l JOIN batches b ON b.id=l.batch_id ORDER BY l.batch_id, l.id"
    ).fetchall()
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(LINE_HEADERS)
        for r in rows:
            spent = (r["buy_each"] or 0) * (r["bought_qty"] or 0)
            sold_cost = (r["buy_each"] or 0) * (r["sold_qty"] or 0)
            real_ratio = round(sold_cost / r["net_total"], 4) if r["net_total"] else ""
            w.writerow([
                r["batch_id"], r["b_created"], STATUS_ZH.get(r["b_status"], r["b_status"]), r["name_zh"], r["name"],
                r["platform"], r["qty"], r["plan_buy_each"], r["plan_ratio"], r["bought_qty"], r["buy_each"],
                round(spent, 2) if spent else "", r["bought_at"], r["received_qty"], r["received_at"], r["unlock_at"],
                r["list_price_each"], r["sold_qty"], r["sold_price_each"], r["net_total"], real_ratio, r["sold_at"], r["notes"],
            ])
    return path


def export_batches_csv(con: sqlite3.Connection, path: Path | None = None) -> Path:
    ensure_dirs()
    path = path or EXPORTS / "batches.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["批次", "创建", "目标余额", "状态", "收货", "可出售", "上架", "完成", "现金支出", "到手余额", "实际比例", "相当于省下"])
        for b in con.execute("SELECT * FROM batches ORDER BY id"):
            s = batch_summary(con, b["id"])
            w.writerow([b["id"], b["created_at"], b["target_cny"], STATUS_ZH.get(b["status"], b["status"]),
                        b["received_at"], b["unlock_at"], b["listed_at"], b["done_at"],
                        s["cash"], s["net"], s["ratio"] or "", s["saved"] or ""])
    return path


def export_xlsx(con: sqlite3.Connection, path: Path | None = None) -> Path:
    """导出带公式的 Excel：明细里的总额、比例、省下的钱都是公式，批次和汇总表用 SUMIF 汇总明细。"""
    from .xlsx import BOLD_MONEY, MONEY, RATIO, Formula, Sheet, write

    ensure_dirs()
    path = path or EXPORTS / "账本.xlsx"
    detail = Sheet(
        "明细",
        ["批次", "创建", "状态", "饰品", "平台", "买入件数", "买入单价", "买入总额", "收到", "挂单价",
         "已卖", "成交单价", "Steam 到手总额", "已卖部分成本", "实际比例", "相当于省下"],
        widths=[7, 18, 10, 34, 9, 9, 10, 11, 7, 10, 7, 11, 13, 13, 10, 11],
        styles=[0, 0, 0, 0, 0, 0, MONEY, MONEY, 0, MONEY, 0, MONEY, MONEY, MONEY, RATIO, MONEY],
    )
    rows = con.execute(
        "SELECT l.*, b.created_at AS b_created, b.status AS b_status FROM lines l "
        "JOIN batches b ON b.id=l.batch_id ORDER BY l.batch_id, l.id"
    ).fetchall()
    for r in rows:
        n = len(detail.rows) + 2
        detail.add([
            r["batch_id"], r["b_created"], STATUS_ZH.get(r["b_status"], r["b_status"]), r["name_zh"] or r["name"],
            r["platform"], r["bought_qty"] or 0, r["buy_each"], Formula(f"=F{n}*G{n}"), r["received_qty"] or 0,
            r["list_price_each"], r["sold_qty"] or 0, r["sold_price_each"], r["net_total"],
            Formula(f"=K{n}*G{n}"), Formula(f'=IF(M{n}>0,N{n}/M{n},"")'), Formula(f'=IF(M{n}>0,M{n}-N{n},"")'),
        ])
    last = max(2, len(detail.rows) + 1)

    batches = Sheet("批次", ["批次", "创建", "目标余额", "状态", "现金支出", "到手余额", "已卖部分成本", "实际比例", "相当于省下"],
                    widths=[7, 18, 11, 10, 11, 11, 13, 10, 11],
                    styles=[0, 0, MONEY, 0, MONEY, MONEY, MONEY, RATIO, MONEY])
    for b in con.execute("SELECT * FROM batches ORDER BY id"):
        n = len(batches.rows) + 2
        rng = lambda col: f"明细!${col}$2:${col}${last}"  # noqa: E731
        batches.add([
            b["id"], b["created_at"], b["target_cny"], STATUS_ZH.get(b["status"], b["status"]),
            Formula(f"=SUMIF({rng('A')},A{n},{rng('H')})"), Formula(f"=SUMIF({rng('A')},A{n},{rng('M')})"),
            Formula(f"=SUMIF({rng('A')},A{n},{rng('N')})"), Formula(f'=IF(F{n}>0,G{n}/F{n},"")'),
            Formula(f'=IF(F{n}>0,F{n}-G{n},"")'),
        ])
    blast = max(2, len(batches.rows) + 1)

    summary = Sheet("汇总", ["项目", "数值", "说明"], widths=[16, 14, 46], styles=[0, MONEY, 0])
    done = f'"{STATUS_ZH["done"]}"'
    summary.add(["完成批次", Formula(f"=COUNTIF(批次!$D$2:$D${blast},{done})"), "只统计已完成的批次"], [0, 0, 0])
    summary.add(["现金支出", Formula(f"=SUMIF(批次!$D$2:$D${blast},{done},批次!$E$2:$E${blast})"), ""])
    summary.add(["到手余额", Formula(f"=SUMIF(批次!$D$2:$D${blast},{done},批次!$F$2:$F${blast})"), ""])
    summary.add(["已卖部分成本", Formula(f"=SUMIF(批次!$D$2:$D${blast},{done},批次!$G$2:$G${blast})"), ""])
    summary.add(["综合比例", Formula('=IF(B4>0,B5/B4,"")'), "已卖部分成本 ÷ 到手余额，越低越划算"], [0, RATIO, 0])
    summary.add(["相当于省下", Formula('=IF(B4>0,B4-B5,"")'), "到手余额 − 已卖部分成本"], [0, BOLD_MONEY, 0])
    summary.add(["全部现金比例", Formula('=IF(B4>0,B3/B4,"")'), "现金支出 ÷ 到手余额：没卖掉、没到货的也算成本，这是真实花费"],
                [0, RATIO, 0])
    summary.add(["未卖出 / 没到货的成本", Formula("=B3-B5"), "现金支出 − 已卖部分成本"], [0, MONEY, 0])
    return write(path, [summary, batches, detail])


def record_index(con: sqlite3.Connection, ratios: list[float], source: str,
                 best_q: float = 0.0) -> dict[str, Any] | None:
    """best_q=0 时“最低比例”取最小值；市场基准用 0.1（第 10 百分位），不让单个异常行把它拉成 0.47。"""
    rs = sorted(r for r in ratios if r)
    if not rs:
        return None
    def q(p: float) -> float:
        return rs[min(len(rs) - 1, int(p * (len(rs) - 1) + 0.5))]
    row = {"ts": now(), "n": len(rs), "best": q(best_q), "p25": q(0.25), "median": q(0.5), "source": source}
    con.execute("INSERT INTO market_index(ts,n,best,p25,median,source) VALUES (:ts,:n,:best,:p25,:median,:source)", row)
    con.commit()
    return row
