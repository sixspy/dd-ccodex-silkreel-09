"""silkreel-09 失败测甲：回零未完仍增正式卷绕读数。

夹具「回零未完却记卷绕读数」复现事故：卷绕仪回零未完成（未联机 / 无回零回执 /
班次不符）时，正式卷绕栏不得出现任何新行。口径只走甲路径——回零完成闸与正式
写入同一数据库事务，败则正式区保持无新行。
"""
from __future__ import annotations

import sqlite3

import pytest


def _closed_session(client, auth) -> int:
    """备一个已收锅场次作为卷绕台账的前置。"""
    client.patch(
        "/api/stubs/bath",
        headers=auth,
        json={"linked": True, "last_temp_c": 96.8},
    ).raise_for_status()
    client.post("/api/batches/3/lock", headers=auth).raise_for_status()
    r = client.post(
        "/api/cook-sessions",
        headers=auth,
        json={
            "session_code": "煮-壬班卷绕",
            "batch_id": 3,
            "bath_lane": "壬列",
            "target_cycles": 3,
            "note": "",
        },
    )
    r.raise_for_status()
    sid = r.json()["id"]
    client.post(f"/api/cook-sessions/{sid}/close", headers=auth).raise_for_status()
    return sid


def _formal_count(db_path: str) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("SELECT COUNT(*) FROM wind_readings").fetchone()[0]
    finally:
        conn.close()


def _shadow_count(db_path: str) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return conn.execute("SELECT COUNT(*) FROM wind_shadow_box").fetchone()[0]
    finally:
        conn.close()


def test_fixture_unzeroed_wind_keeps_formal_empty(client, auth, tmp_path, monkeypatch):
    """夹具「回零未完却记卷绕读数」：未回零刷正式读数必须被拒，正式区零新行。"""
    import os

    db_path = os.environ["SILKREEL_DB"]
    session_id = _closed_session(client, auth)
    before = _formal_count(db_path)

    # 卷绕仪空桩保持未联机，回零回执必然缺失
    stub = client.get("/api/stubs/winder", headers=auth)
    assert stub.status_code == 200
    assert stub.json()["linked"] == 0

    body = {
        "spool_code": "筒-壬班-未回零",
        "session_id": session_id,
        "shift_code": "壬班",
        "wind_rpm": 132.5,
        "tension_cn": 3.4,
        "length_m": 1280.0,
    }
    r = client.post("/api/wind-readings", headers=auth, json=body)
    assert r.status_code == 400, r.text
    assert "回零" in r.json()["detail"]

    # 甲路径断言：失败事务回滚，正式卷绕栏保持无新行
    assert _formal_count(db_path) == before

    # 未回零的读数只许进影子匣，不得抬正式栏
    r_shadow = client.post("/api/wind-readings/shadow", headers=auth, json=body)
    assert r_shadow.status_code == 200, r_shadow.text
    assert _shadow_count(db_path) == 1
    assert _formal_count(db_path) == before


def test_zero_receipt_required_from_linked_stub(client, auth):
    """未联机空桩不得签发回零回执（假绿源头必须在空桩服务侧堵死）。"""
    r = client.post(
        "/api/stubs/winder/zero",
        headers=auth,
        json={"shift_code": "壬班"},
    )
    assert r.status_code == 400, r.text
    assert "联机" in r.json()["detail"] or "空桩" in r.json()["detail"]
    rows = client.get("/api/wind-readings", headers=auth).json()
    assert rows == []


def test_formal_wind_allowed_only_after_zero_receipt(client, auth, tmp_path):
    """回零回执落账后，同一班次的正式读数方可写入，且与回执同事务边界。"""
    import os

    db_path = os.environ["SILKREEL_DB"]
    session_id = _closed_session(client, auth)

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
    assert z.status_code == 200, z.text
    receipt = z.json()
    assert receipt["shift_code"] == "壬班"
    assert receipt["zeroed"] == 1

    body = {
        "spool_code": "筒-壬班-已回零",
        "session_id": session_id,
        "shift_code": "壬班",
        "wind_rpm": 132.5,
        "tension_cn": 3.4,
        "length_m": 1280.0,
    }
    r = client.post("/api/wind-readings", headers=auth, json=body)
    assert r.status_code == 200, r.text
    row = r.json()
    assert row["is_formal"] == 1
    assert row["zero_receipt_id"] == receipt["id"]
    assert _formal_count(db_path) == 1


def test_shift_mismatch_rejected_and_no_carry_over(client, auth, tmp_path):
    """壬班禁抄昨班读数：回执班次与读数班次不符时正式区无新行。"""
    import os

    db_path = os.environ["SILKREEL_DB"]
    session_id = _closed_session(client, auth)
    client.patch(
        "/api/stubs/winder",
        headers=auth,
        json={"linked": True, "last_rpm": 133.0},
    ).raise_for_status()
    client.post(
        "/api/stubs/winder/zero",
        headers=auth,
        json={"shift_code": "昨班"},
    ).raise_for_status()

    body = {
        "spool_code": "筒-壬班-抄昨班",
        "session_id": session_id,
        "shift_code": "壬班",
        "wind_rpm": 132.5,
        "tension_cn": 3.4,
        "length_m": 1280.0,
    }
    r = client.post("/api/wind-readings", headers=auth, json=body)
    assert r.status_code == 400, r.text
    assert "班次" in r.json()["detail"]
    assert _formal_count(db_path) == 0
