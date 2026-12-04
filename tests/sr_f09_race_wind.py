"""silkreel-09 争用失败测：回零卷绕锁双成须红。

争用面钉死「回零卷绕锁」：锁被持有期间（含同账号并发）一律 409，落败方只记
lost 痕迹、不得写正式行；正常写口持锁—写入—释放，正式栏只落一行。
"""
from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest

LOCK_NAME = "回零卷绕锁"


def _ready_session_and_receipt(client, auth) -> tuple[int, dict]:
    client.patch(
        "/api/stubs/bath",
        headers=auth,
        json={"linked": True, "last_temp_c": 96.8},
    ).raise_for_status()
    client.post("/api/batches/3/lock", headers=auth).raise_for_status()
    s = client.post(
        "/api/cook-sessions",
        headers=auth,
        json={
            "session_code": "煮-壬班争用",
            "batch_id": 3,
            "bath_lane": "壬列",
            "target_cycles": 3,
            "note": "",
        },
    )
    s.raise_for_status()
    session_id = s.json()["id"]
    client.post(f"/api/cook-sessions/{session_id}/close", headers=auth).raise_for_status()
    client.patch(
        "/api/stubs/winder",
        headers=auth,
        json={"linked": True, "last_rpm": 133.0},
    ).raise_for_status()
    z = client.post(
        "/api/stubs/winder/zero",
        headers=auth,
        json={"shift_code": "壬班"},
    )
    z.raise_for_status()
    return session_id, z.json()


def _body(session_id: int, spool_code: str) -> dict:
    return {
        "spool_code": spool_code,
        "session_id": session_id,
        "shift_code": "壬班",
        "wind_rpm": 132.5,
        "tension_cn": 3.4,
        "length_m": 1280.0,
    }


def _hold_lock(db_path: str, holder: str = "在岗壬班") -> None:
    """预置一把持锁中的回零卷绕锁，模拟两路写口并发撞锁。"""
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """INSERT INTO mutex_holders(lock_name, holder, generation, expires_at)
               VALUES (?,?,?,?)
               ON CONFLICT(lock_name) DO UPDATE SET holder=excluded.holder,
                 generation=excluded.generation, expires_at=excluded.expires_at""",
            (LOCK_NAME, holder, 1, expires),
        )
        conn.commit()
    finally:
        conn.close()


def _traces(db_path: str) -> dict[str, int]:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT outcome, COUNT(*) FROM mutex_traces WHERE lock_name=? GROUP BY outcome",
            (LOCK_NAME,),
        ).fetchall()
        return {r[0]: r[1] for r in rows}
    finally:
        conn.close()


def test_wind_zero_lock_blocks_concurrent_writers(client, auth):
    db_path = os.environ["SILKREEL_DB"]
    session_id, _receipt = _ready_session_and_receipt(client, auth)
    _hold_lock(db_path)

    barrier = threading.Barrier(2)
    outcomes: list[int] = []
    out_lock = threading.Lock()

    def worker(spool_code: str) -> None:
        barrier.wait()
        r = client.post(
            "/api/wind-readings",
            headers=auth,
            json=_body(session_id, spool_code),
        )
        with out_lock:
            outcomes.append(r.status_code)

    t1 = threading.Thread(target=worker, args=("筒-争用-甲",))
    t2 = threading.Thread(target=worker, args=("筒-争用-乙",))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    # 双成都红：持锁期间两路皆须 409，正式区零新行
    assert outcomes == [409, 409], outcomes
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM wind_readings").fetchone()[0] == 0
    finally:
        conn.close()
    traces = _traces(db_path)
    assert traces.get("lost", 0) >= 2
    assert "won" not in traces


def test_single_winner_writes_and_releases_lock(client, auth):
    """无持锁时正常写口：持锁—写入—释放，正式栏一行，痕迹一胜且无残留持锁。"""
    db_path = os.environ["SILKREEL_DB"]
    session_id, receipt = _ready_session_and_receipt(client, auth)

    r = client.post(
        "/api/wind-readings",
        headers=auth,
        json=_body(session_id, "筒-胜-1"),
    )
    assert r.status_code == 200, r.text
    assert r.json()["zero_receipt_id"] == receipt["id"]

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM wind_readings").fetchone()[0] == 1
        holders = conn.execute(
            "SELECT COUNT(*) FROM mutex_holders WHERE lock_name=?", (LOCK_NAME,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert holders == 0  # 写完即释放
    traces = _traces(db_path)
    assert traces.get("won") == 1
