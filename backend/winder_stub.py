"""外置卷绕仪空桩（壬班卷绕仪回零闸）。

主闸落在本服务：卷绕仪回零未完成禁记正式卷绕读数。
- 空桩未联机一律红灯，即使留有缓存转速也不得报 zero_ready；
- 回零回执只在联机后签发，未联机拒签（堵死假绿）。
"""
from __future__ import annotations

from datetime import datetime, timezone

from backend import store
from backend.policy import PolicyError


def ensure(conn) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO stub_winder_meter(id, linked, last_rpm, updated_at) VALUES (1,0,NULL,NULL)"
    )
    conn.commit()


def read(conn) -> dict:
    ensure(conn)
    row = store.fetchone(conn, "SELECT * FROM stub_winder_meter WHERE id=1")
    if not row:
        return {"linked": 0, "last_rpm": None, "zero_ready": False, "latest_zero": None}
    data = dict(row)
    # 回零闸：只有空桩联机且持有有效回零回执才亮绿灯；缓存转速不得刷成假绿
    latest = store.fetchone(
        conn,
        "SELECT * FROM wind_zero_receipts WHERE zeroed=1 ORDER BY id DESC LIMIT 1",
    )
    data["zero_ready"] = bool(data.get("linked")) and latest is not None
    data["latest_zero"] = latest if data.get("linked") else None
    return data


def is_linked(conn) -> bool:
    return bool(read(conn).get("linked"))


def patch(conn, *, linked: bool | None = None, last_rpm: float | None = None) -> dict:
    ensure(conn)
    row = _raw(conn)
    now = datetime.now(timezone.utc).isoformat()
    linked_v = int(linked) if linked is not None else int(row.get("linked", 0))
    rpm = last_rpm if last_rpm is not None else row.get("last_rpm")
    conn.execute(
        "UPDATE stub_winder_meter SET linked=?, last_rpm=?, updated_at=? WHERE id=1",
        (linked_v, rpm, now),
    )
    conn.commit()
    return read(conn)


def _raw(conn) -> dict:
    row = store.fetchone(conn, "SELECT * FROM stub_winder_meter WHERE id=1")
    return dict(row) if row else {"linked": 0, "last_rpm": None}


def pull_live(conn) -> float | None:
    row = _raw(conn)
    if not row.get("linked"):
        return None
    return row.get("last_rpm")


def mark_zero(conn, *, shift_code: str, actor: str) -> dict:
    # 回零闸：空桩未联机拒签回执，回执未落不得视为已回零
    if not is_linked(conn):
        raise PolicyError("卷绕仪空桩未联机，禁止签发回零回执")
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO wind_zero_receipts(shift_code, zeroed, operator, zeroed_at)
           VALUES (?, 1, ?, ?)
           ON CONFLICT(shift_code) DO UPDATE SET zeroed=1, operator=excluded.operator, zeroed_at=excluded.zeroed_at""",
        (shift_code, actor, now),
    )
    conn.commit()
    return store.fetchone(
        conn, "SELECT * FROM wind_zero_receipts WHERE shift_code=?", (shift_code,)
    )


def latest_receipt(conn, *, shift_code: str | None = None) -> dict | None:
    if shift_code is None:
        return store.fetchone(conn, "SELECT * FROM wind_zero_receipts ORDER BY id DESC LIMIT 1")
    return store.fetchone(
        conn, "SELECT * FROM wind_zero_receipts WHERE shift_code=? AND zeroed=1", (shift_code,)
    )
