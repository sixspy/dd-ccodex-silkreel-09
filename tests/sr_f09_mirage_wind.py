"""silkreel-09 失败测乙：外设空桩页把未回零刷成可记假绿。

卷绕仪空桩未联机 / 未回零时，空桩服务对外呈现必须是「不可记」红灯：
- 未联机即使留有缓存转速，也不得报 zero_ready=真；
- 影子匣读数不得在正式卷绕栏/卷绕页冒头；
- 外设空桩页必须承载卷绕仪回零闸，禁止只改页面文案不改库。
"""
from __future__ import annotations


def test_unlinked_stub_never_shows_green_even_with_cached_rpm(client, auth):
    """空桩未联机却带缓存转速时，仍须报不可回零、无回执（假绿钉死在空桩服务）。"""
    # 先联机写一笔末读，再断联，模拟空桩页残留缓存读数
    client.patch(
        "/api/stubs/winder",
        headers=auth,
        json={"linked": True, "last_rpm": 133.2},
    ).raise_for_status()
    client.patch(
        "/api/stubs/winder",
        headers=auth,
        json={"linked": False},
    ).raise_for_status()

    r = client.get("/api/stubs/winder", headers=auth)
    assert r.status_code == 200
    state = r.json()
    assert state["linked"] == 0
    assert state["last_rpm"] == 133.2
    # 假绿断言：未联机不得呈现可回零/可记状态
    assert state["zero_ready"] is False
    assert state["latest_zero"] is None

    # 未联机直接打回零闸必须拒绝，不得补发回执
    z = client.post(
        "/api/stubs/winder/zero",
        headers=auth,
        json={"shift_code": "壬班"},
    )
    assert z.status_code == 400
    assert state["latest_zero"] is None


def test_shadow_reading_never_surfaces_as_formal(client, auth):
    """影子匣读数在卷绕页/正式接口必须静默，不得抬正式栏。"""
    # 复用甲测夹具：未回零先沉影子匣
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
            "session_code": "煮-壬班假绿",
            "batch_id": 3,
            "bath_lane": "壬列",
            "target_cycles": 3,
            "note": "",
        },
    )
    s.raise_for_status()
    session_id = s.json()["id"]
    client.post(f"/api/cook-sessions/{session_id}/close", headers=auth).raise_for_status()

    body = {
        "spool_code": "筒-壬班-影子",
        "session_id": session_id,
        "shift_code": "壬班",
        "wind_rpm": 131.0,
        "tension_cn": 3.1,
        "length_m": 980.0,
    }
    shadow = client.post("/api/wind-readings/shadow", headers=auth, json=body)
    assert shadow.status_code == 200, shadow.text
    assert shadow.json()["is_shadow"] == 1

    formal_rows = client.get("/api/wind-readings", headers=auth)
    assert formal_rows.status_code == 200
    assert formal_rows.json() == []

    shadow_rows = client.get("/api/wind-readings/shadow", headers=auth)
    assert shadow_rows.status_code == 200
    assert len(shadow_rows.json()) == 1
    assert shadow_rows.json()[0]["spool_code"] == "筒-壬班-影子"

    # 看板口径同样不得把影子计成正式
    board = client.get("/api/wind-readings/board", headers=auth).json()
    assert board["formal_count"] == 0
    assert board["shadow_count"] == 1


def test_stubs_page_hosts_winder_zero_gate(client, auth):
    """主闸外设空桩页管「卷绕仪回零未完成禁记」，卷绕页须存在。"""
    page = client.get("/stubs.html")
    assert page.status_code == 200
    assert "卷绕仪" in page.text
    assert "回零" in page.text

    wind_page = client.get("/wind.html")
    assert wind_page.status_code == 200
    assert "卷绕" in wind_page.text
