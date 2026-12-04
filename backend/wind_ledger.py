"""卷绕台账（壬班卷绕读数）。

口径只走甲路径：回零完成闸与正式卷绕读数写入进入同一数据库事务，
任一失败即回滚，正式区保持无新行；争用面钉死「回零卷绕锁」，双成须红。
未回零读数只许沉影子匣，壬班禁抄昨班读数。
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone

from backend import mutex, store, winder_stub
from backend.policy import PolicyError

LOCK_NAME = "回零卷绕锁"

# 全局单 sqlite 连接跨线程写口串行化，杜绝并发下隐式事务交错（cannot start a
# transaction within a transaction）；争用胜负仍由 DB 层「回零卷绕锁」判定。
_WRITE_SERIAL = threading.Lock()


def list_formal(conn) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT w.*, s.session_code
        FROM wind_readings w
        JOIN cook_sessions s ON s.id=w.session_id
        ORDER BY w.id DESC
        """,
    )


def list_shadow(conn) -> list[dict]:
    return store.fetchall(
        conn, "SELECT * FROM wind_shadow_box ORDER BY id DESC"
    )


def _validate_session(conn, session_id: int) -> dict:
    session = store.fetchone(conn, "SELECT * FROM cook_sessions WHERE id=?", (session_id,))
    if not session:
        raise LookupError("场次不存在")
    if not session.get("closed"):
        raise PolicyError("场次未收锅，禁止卷绕读数入正式栏")
    return session


def record_formal(
    conn,
    *,
    spool_code: str,
    session_id: int,
    shift_code: str,
    wind_rpm: float,
    tension_cn: float,
    length_m: float,
    actor: str,
) -> dict:
    _validate_session(conn, session_id)
    with _WRITE_SERIAL:
        return _record_formal_locked(
            conn,
            spool_code=spool_code,
            session_id=session_id,
            shift_code=shift_code,
            wind_rpm=wind_rpm,
            tension_cn=tension_cn,
            length_m=length_m,
            actor=actor,
        )


def _record_formal_locked(
    conn,
    *,
    spool_code: str,
    session_id: int,
    shift_code: str,
    wind_rpm: float,
    tension_cn: float,
    length_m: float,
    actor: str,
) -> dict:
    # 争用面钉死回零卷绕锁：持锁期间（含同账号并发）一律 409，落败方只记 lost、不得写正式行
    mutex.acquire(conn, LOCK_NAME, actor)
    txn_started = False
    try:
        # 甲路径：回零完成闸与正式写入同一事务，回执缺失/班次不符即整体回滚
        if not winder_stub.is_linked(conn):
            raise PolicyError("卷绕仪空桩未联机，回零未完成禁记正式卷绕读数")
        receipt = winder_stub.latest_receipt(conn, shift_code=shift_code)
        if not receipt:
            raise PolicyError(
                f"卷绕仪回零回执未落或班次不符（{shift_code}），禁抬正式卷绕栏"
            )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO wind_readings(
                 spool_code, session_id, shift_code, zero_receipt_id,
                 wind_rpm, tension_cn, length_m, is_formal, recorded_at, operator)
               VALUES (?,?,?,?,?,?,?,1,?,?)""",
            (
                spool_code,
                session_id,
                shift_code,
                receipt["id"],
                wind_rpm,
                tension_cn,
                length_m,
                now,
                actor,
            ),
        )
        txn_started = True
        wid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        store.write_journal(
            conn,
            actor,
            "wind.formal",
            f"wind:{wid}",
            {
                "spool_code": spool_code,
                "shift_code": shift_code,
                "zero_receipt_id": receipt["id"],
                "length_m": length_m,
            },
        )
        conn.commit()
        return store.fetchone(conn, "SELECT * FROM wind_readings WHERE id=?", (wid,))
    except Exception:
        # 落库边界可断言：闸失败则本事务回滚，正式区无新行
        if txn_started and conn.in_transaction:
            conn.rollback()
        raise
    finally:
        mutex.release(conn, LOCK_NAME, actor)


def record_shadow(
    conn,
    *,
    spool_code: str,
    session_id: int,
    shift_code: str,
    wind_rpm: float,
    tension_cn: float,
    length_m: float,
    actor: str,
    reason: str = "回零未完",
) -> dict:
    _validate_session(conn, session_id)
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """INSERT INTO wind_shadow_box(
             spool_code, session_id, shift_code, wind_rpm, tension_cn,
             length_m, reason, is_shadow, recorded_at, operator)
           VALUES (?,?,?,?,?,?,?,1,?,?)""",
        (
            spool_code,
            session_id,
            shift_code,
            wind_rpm,
            tension_cn,
            length_m,
            reason,
            now,
            actor,
        ),
    )
    sid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    store.write_journal(
        conn,
        actor,
        "wind.shadow",
        f"wind_shadow:{sid}",
        {"spool_code": spool_code, "reason": reason},
    )
    conn.commit()
    return store.fetchone(conn, "SELECT * FROM wind_shadow_box WHERE id=?", (sid,))


def wind_board(conn) -> dict:
    formal = list_formal(conn)
    shadow = list_shadow(conn)
    return {
        "formal_count": len(formal),
        "shadow_count": len(shadow),
        "formal_length_m": round(sum(r["length_m"] for r in formal), 1),
        "rows": formal[:40],
    }
