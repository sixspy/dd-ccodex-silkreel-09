#!/usr/bin/env python3
"""race_sr_f09_wind · silkreel-09 并发双请求脚本。

对真实运行的 silkreel 服务并发打两路正式卷绕写口，断言「回零卷绕锁」一胜一负：
- 一路 200、一路 409，禁止双成；
- 正式卷绕栏只新增一行；
- 互斥痕迹恰为一 won 一 lost。

用法：
  1. 起服务：SILKREEL_DB=/tmp/race_live.db uvicorn app:app --port 13340
  2. 另开终端：python3 scripts/race_sr_f09_wind.py [--base http://127.0.0.1:13340]

脚本自带前置准备（联机槽温/卷绕仪、锁批、开场收锅、回零回执），用标准库 urllib
发起并发，不依赖第三方包。
"""
from __future__ import annotations

import argparse
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
import sqlite3
import os
import sys
import time

LOCK_NAME = "回零卷绕锁"


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.token = ""

    def _req(self, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
        url = self.base + path
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8") or "{}")
            except json.JSONDecodeError:
                body = {}
            return e.code, body

    def login(self, name: str, password: str) -> None:
        code, body = self._req("POST", "/api/login", {"login_name": name, "password": password})
        assert code == 200, body
        self.token = body["token"]

    def need(self, code: int, ok: tuple[int, ...], where: str, body: dict) -> None:
        if code not in ok:
            raise SystemExit(f"[前置失败] {where} -> {code} {body}")


def prepare(c: Client) -> int:
    code, body = c._req("PATCH", "/api/stubs/bath", {"linked": True, "last_temp_c": 96.8})
    c.need(code, (200,), "槽温联机", body)
    code, body = c._req("POST", "/api/batches/3/lock", {})
    c.need(code, (200,), "锁批", body)
    code, body = c._req(
        "POST",
        "/api/cook-sessions",
        {
            "session_code": f"煮-并发-{int(time.time())}",
            "batch_id": 3,
            "bath_lane": "壬列",
            "target_cycles": 3,
            "note": "race_sr_f09_wind",
        },
    )
    c.need(code, (200,), "开场", body)
    session_id = body["id"]
    code, body = c._req("POST", f"/api/cook-sessions/{session_id}/close", {})
    c.need(code, (200,), "收锅", body)
    code, body = c._req("PATCH", "/api/stubs/winder", {"linked": True, "last_rpm": 133.0})
    c.need(code, (200,), "卷绕仪联机", body)
    code, body = c._req("POST", "/api/stubs/winder/zero", {"shift_code": "壬班"})
    c.need(code, (200,), "回零回执", body)
    return session_id


def hold_lock(db_path: str) -> None:
    """预置持锁中的回零卷绕锁，确保两路并发都撞上争用面（确定性 409）。"""
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """INSERT INTO mutex_holders(lock_name, holder, generation, expires_at)
               VALUES (?,?,?,?)
               ON CONFLICT(lock_name) DO UPDATE SET holder=excluded.holder,
                 generation=excluded.generation, expires_at=excluded.expires_at""",
            (LOCK_NAME, "在岗壬班-预置", 1, expires),
        )
        conn.commit()
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:13340")
    ap.add_argument("--db", default=os.environ.get("SILKREEL_DB", "/tmp/race_live.db"))
    args = ap.parse_args()

    c = Client(args.base)
    c.login("reeler", "silk-demo")
    session_id = prepare(c)
    hold_lock(args.db)

    barrier = threading.Barrier(2)
    results: list[tuple[int, dict]] = []
    out_guard = threading.Lock()

    def worker(spool_code: str) -> None:
        barrier.wait()
        code, body = c._req(
            "POST",
            "/api/wind-readings",
            {
                "spool_code": spool_code,
                "session_id": session_id,
                "shift_code": "壬班",
                "wind_rpm": 132.5,
                "tension_cn": 3.4,
                "length_m": 1280.0,
            },
        )
        with out_guard:
            results.append((code, body))

    t1 = threading.Thread(target=worker, args=(f"筒-并发甲-{int(time.time())}",))
    t2 = threading.Thread(target=worker, args=(f"筒-并发乙-{int(time.time())}",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    codes = sorted(code for code, _ in results)
    print("并发结果状态码：", codes)
    for code, body in results:
        print(f"  {code} {body.get('detail', '')}")

    conn = sqlite3.connect(args.db)
    try:
        formal_n = conn.execute(
            "SELECT COUNT(*) FROM wind_readings WHERE session_id=?", (session_id,)
        ).fetchone()[0]
        traces = dict(
            conn.execute(
                "SELECT outcome, COUNT(*) FROM mutex_traces WHERE lock_name=? GROUP BY outcome",
                (LOCK_NAME,),
            ).fetchall()
        )
    finally:
        conn.close()
    print("本场次正式卷绕行数：", formal_n)
    print("回零卷绕锁痕迹：", traces)

    ok = codes == [409, 409] and formal_n == 0 and traces.get("lost", 0) >= 2 and "won" not in traces
    if ok:
        print("PASS：回零卷绕锁争用一胜一负断言成立，无双成，正式区无新行。")
        return 0
    print("FAIL：争用面出现双成或痕迹不符。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
