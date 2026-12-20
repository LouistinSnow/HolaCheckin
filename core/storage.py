"""SQLite 计划及订单存储，保留原有版本的就地迁移路径。"""

import sqlite3

from core.settings import ACTIVE_MAKEUP_RETRY


SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY,
    batch_id TEXT,
    kind TEXT NOT NULL,
    day TEXT NOT NULL,
    slot TEXT NOT NULL DEFAULT 'morning',
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    chosen_at TEXT NOT NULL,
    state TEXT NOT NULL,
    max_cost INTEGER,
    quoted_cost INTEGER,
    paid_cost INTEGER,
    http_status INTEGER,
    retry_of TEXT,
    order_id TEXT,
    origin TEXT,
    account_key TEXT,
    revision INTEGER NOT NULL DEFAULT 0,
    request_body TEXT,
    attempt_id TEXT,
    last_attempt TEXT,
    detail TEXT NOT NULL DEFAULT '',
    archived INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS makeup_batch ON plans(batch_id);
CREATE TABLE IF NOT EXISTS makeup_orders (
    id TEXT PRIMARY KEY,
    request_body TEXT NOT NULL,
    last_post TEXT NOT NULL,
    packing_fee INTEGER,
    total INTEGER
);
"""


def open_db(path):
    """打开计划库并建立表。path 为标量文件路径或 :memory:，返回 SQLite 连接，无物理单位。"""
    db = sqlite3.connect(path, timeout=25)
    db.row_factory = sqlite3.Row
    if db.execute("PRAGMA user_version").fetchone()[0] >= 7:
        return db
    db.executescript(SCHEMA)
    if db.execute("PRAGMA user_version").fetchone()[0] < 4:
        with db:
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(plans)")}
            if "slot" not in columns:
                db.execute("ALTER TABLE plans ADD COLUMN slot TEXT NOT NULL DEFAULT 'morning'")
                # 旧版任务仍使用原编号和触发时间，只按已抽中的北京时间补充早晚标记。
                db.execute("UPDATE plans SET slot='evening' WHERE substr(chosen_at, 12, 8) >= '12:00:00'")
            if "http_status" not in columns:
                db.execute("ALTER TABLE plans ADD COLUMN http_status INTEGER")
            if "retry_of" not in columns:
                db.execute("ALTER TABLE plans ADD COLUMN retry_of TEXT")
            if "order_id" not in columns:
                db.execute("ALTER TABLE plans ADD COLUMN order_id TEXT")
            db.execute("DROP INDEX IF EXISTS one_normal_plan_per_day")
            db.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS one_normal_plan_per_slot ON plans(day, slot)
                   WHERE kind='normal' AND state IN ('draft','scheduled','pending','succeeded')"""
            )
            db.execute(
                f"""CREATE UNIQUE INDEX IF NOT EXISTS one_active_makeup_retry ON plans(retry_of)
                    WHERE retry_of IS NOT NULL AND {ACTIVE_MAKEUP_RETRY}"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS plans_makeup_order ON plans(order_id)")
            db.execute("PRAGMA user_version = 4")
    if db.execute("PRAGMA user_version").fetchone()[0] < 5:
        with db:
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(plans)")}
            if "archived" not in columns:
                db.execute("ALTER TABLE plans ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
            db.execute("PRAGMA user_version = 5")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] < 6:
            # 为旧计划保留原编号和触发器。未绑定的旧草稿首次启用时才取得账号。
            for field in ("replaces_id", "replaces_state", "manual_at"):
                db.execute(f"ALTER TABLE plans ADD COLUMN {field} TEXT")
            db.execute("DROP INDEX IF EXISTS one_normal_plan_per_slot")
            db.execute(
                """CREATE UNIQUE INDEX one_normal_plan_per_slot
                          ON plans(IFNULL(origin,''), IFNULL(account_key,''), day, slot)
                          WHERE kind='normal' AND state IN ('draft','scheduled','pending','succeeded')"""
            )
            db.execute(
                """CREATE INDEX plans_display ON plans(kind,archived,day DESC,chosen_at)
                          WHERE state<>'cancelled'"""
            )
            db.execute("CREATE INDEX pending_orders ON plans(order_id) WHERE state='pending'")
            db.execute("PRAGMA user_version = 6")
        if db.execute("PRAGMA user_version").fetchone()[0] < 7:
            # 使用原 scheduled 状态和唯一索引。保留原抽签时刻，单独记录下次只读复查。
            db.execute("ALTER TABLE plans ADD COLUMN precheck_count INTEGER NOT NULL DEFAULT 0")
            db.execute("ALTER TABLE plans ADD COLUMN precheck_at TEXT")
            db.execute("PRAGMA user_version = 7")
    return db
