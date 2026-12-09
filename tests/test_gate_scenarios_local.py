"""仓口复核装车建议：交接场景六组验收行为（本地回归）。

对应任务描述：
1. 备用探头 39.92°F 与 4.4°C 等价，只改温标不改变原单签核结果；
2. 百张待办仅两车合温，末班车优先于高价货；
3. 连查百次待办，至少 95 次在 10ms 内报出可领车号；
4. 签前迟到超温记录使原车停装，另一车可领；
5. 两人并发重试不重复占额，原单可查到签核人。
"""
import json
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from domain import gate, telemetry, contracts, seed as seed_module, loadrisk, fleet
from runtime import dispatch, storage
from runtime.errors import BusinessError
from tests.setup_case import Scenario


class GateScenarioTests(Scenario):
    SHIFT = "2026-12-09-day"

    def enqueue(self, ticket, vehicle, **over):
        body = {"ticket": ticket, "vehicle": vehicle, "shift": self.SHIFT,
                "lane": "CHILL-5", "at": 100}
        body.update(over)
        return gate.add_task(self.conn, body, "operator")

    # -- 1. 温标等价 -------------------------------------------------------

    def _fresh_seeded_db(self):
        directory = tempfile.TemporaryDirectory()
        path = Path(directory.name) / "gate.sqlite3"
        conn = storage.connect(path)
        seed_module.seed(conn)
        conn.commit()
        self.addCleanup(directory.cleanup)
        self.addCleanup(conn.close)
        return conn, path

    def test_39_92f_and_4_4c_produce_identical_signoff(self):
        conn_f, _ = self._fresh_seeded_db()
        conn_c, _ = self._fresh_seeded_db()
        f = gate.add_task(conn_f, {"ticket": "G-F", "vehicle": "V-F", "shift": self.SHIFT,
                                   "lane": "CHILL-5", "at": 100, "reading": 39.92, "unit": "F"},
                          "operator")
        c = gate.add_task(conn_c, {"ticket": "G-C", "vehicle": "V-C", "shift": self.SHIFT,
                                   "lane": "CHILL-5", "at": 100, "reading": 4.4, "unit": "C"},
                          "operator")
        self.assertEqual(f["temperature_c"], 4.4)
        self.assertEqual(c["temperature_c"], 4.4)
        self.assertTrue(f["eligible"] and c["eligible"])
        self.assertEqual(f["temp_digest"], c["temp_digest"])
        sf = gate.confirm(conn_f, {"ticket": "G-F", "loader": "fang", "at": 101}, "admin")
        sc = gate.confirm(conn_c, {"ticket": "G-C", "loader": "fang", "at": 101}, "admin")
        self.assertEqual(sf["status"], sc["status"], "signed")
        self.assertEqual(sf["risk"], sc["risk"])
        self.assertEqual(sf["signed_by"], "fang")
        advice_f = loadrisk.inspect(conn_f, {"reference": "G-F"}, "operator")
        self.assertEqual(advice_f["signed_by"], "fang")
        self.assertEqual(advice_f["digest"], sf["temp_digest"])

    def test_backup_probe_fahrenheit_packet_is_clear_and_signable(self):
        # 主探头 TP-1 被错单位报文隔离，备用 TP-2 上报 39.92°F（=4.4°C）。
        telemetry.received(self.conn, self.data["bad"], "operator")  # TP-1 seq3 unit_mismatch
        telemetry.received(self.conn, {
            "probe": "TP-2", "sequence": 2, "observed": 88, "arrived": 88,
            "calibration": 1, "reading": 39.92, "unit": "F"}, "operator")
        task = gate.add_task(self.conn, {"ticket": "G-BACKUP", "vehicle": "V-BACKUP",
                                         "shift": self.SHIFT, "lane": "CHILL-5", "at": 90,
                                         "probe": "TP-2"}, "operator")
        self.assertTrue(task["eligible"], task["notes"])
        self.assertEqual(task["temperature_c"], 4.4)
        signed = gate.confirm(self.conn, {"ticket": "G-BACKUP", "loader": "lu", "at": 91}, "admin")
        self.assertEqual(signed["signed_by"], "lu")

    def test_unit_only_contract_scale_change_still_allows_original_order_signoff(self):
        task = self.enqueue("G-SCALE", "V-SCALE", reading=4.4, unit="C", at=90)
        self.assertTrue(task["eligible"])
        # 客户端契约从华氏显示切换为摄氏显示（只改温标/别名，新增湿度字段）。
        seed_module.install(self.conn, self.data["modern"], "Absolute temperatures")
        self.assertEqual(contracts.live(self.conn)["id"], 2)
        signed = gate.confirm(self.conn, {"ticket": "G-SCALE", "loader": "fang", "at": 92}, "admin")
        self.assertEqual(signed["status"], "signed")
        self.assertEqual(signed["signed_by"], "fang")
        # 同一原单在既有 loading 视图中仍可查到签核人。
        self.assertEqual(loadrisk.inspect(self.conn, {"reference": "G-SCALE"}, "operator")["signed_by"],
                         "fang")

    # -- 2/3. 百张待办、两车合温、优先级与性能 -----------------------------

    def _seed_hundred_queue(self):
        for i in range(98):
            reading = 24.0 if i % 2 == 0 else -8.0
            self.enqueue(f"G-BAD-{i:03d}", f"V-BAD-{i:03d}",
                         reading=reading, unit="C", at=100, priority=50)
        # 赶今天末班的车：备用探头口径 39.92°F，截止时间最早。
        self.enqueue("G-URGENT", "V-LAST-TRAIN", reading=39.92, unit="F",
                     last_departure=1, deadline=95, at=100)
        # 高价货车：温符合但不赶末班。
        self.enqueue("G-VALUE", "V-HIGH-VALUE", temperature=4.2,
                     high_value=1, cargo_value=800000, deadline=120, at=100)

    def test_only_two_match_and_last_departure_is_reported(self):
        self._seed_hundred_queue()
        inbox = gate.inbox(self.conn, {"shift": self.SHIFT, "at": 100}, "operator")
        self.assertEqual(inbox["total"], 100)
        eligible = [e["vehicle"] for e in inbox["entries"] if e["eligible"]]
        self.assertEqual(sorted(eligible), ["V-HIGH-VALUE", "V-LAST-TRAIN"])
        self.assertEqual(inbox["claimable"], "V-LAST-TRAIN")
        nxt = gate.next_claimable(self.conn, {"shift": self.SHIFT, "at": 100}, "operator")
        self.assertEqual(nxt["vehicle"], "V-LAST-TRAIN")
        self.assertEqual(nxt["ticket"], "G-URGENT")

    def test_hundred_repeated_queries_ninety_five_under_ten_millis(self):
        self._seed_hundred_queue()
        self.conn.commit()
        elapsed_ms = []
        result = None
        for _ in range(100):
            started = time.perf_counter()
            result = gate.next_claimable(self.conn, {"shift": self.SHIFT, "at": 100}, "operator")
            elapsed_ms.append((time.perf_counter() - started) * 1000.0)
        fast = sum(ms < 10.0 for ms in elapsed_ms)
        self.assertGreaterEqual(fast, 95, f"only {fast}/100 queries under 10ms; "
                                          f"p95={sorted(elapsed_ms)[94]:.3f}ms max={max(elapsed_ms):.3f}ms")
        self.assertEqual(result["vehicle"], "V-LAST-TRAIN")
        # 列表查询同样快。
        started = time.perf_counter()
        gate.inbox(self.conn, {"shift": self.SHIFT}, "operator")
        self.assertLess((time.perf_counter() - started) * 1000.0, 10.0)

    # -- 4. 迟到超温：原车停装，另一车可领 --------------------------------

    def test_late_overtemperature_stops_pick_and_other_vehicle_claims(self):
        # 原车走独立线路的探头证据；另一车走随车测温，互不影响。
        fleet.enroll_lane(self.conn, {"lane": "CHILL-6", "region": "滨东仓", "cargo": "fresh tofu",
                                      "min_c": 0, "max_c": 6}, "admin")
        fleet.add_sensor(self.conn, {"probe": "TP-6", "lane": "CHILL-6", "metric": "temperature",
                                      "priority": 1, "mount": "dock 6", "record": "S-601"}, "operator")
        telemetry.received(self.conn, {"probe": "TP-6", "sequence": 1, "observed": 80,
                                        "arrived": 80, "calibration": 1, "reading": 4.4, "unit": "C"},
                            "operator")
        gate.add_task(self.conn, {"ticket": "G-URGENT", "vehicle": "V-LAST-TRAIN",
                                  "shift": self.SHIFT, "lane": "CHILL-6", "at": 90,
                                  "probe": "TP-6", "last_departure": 1, "deadline": 95}, "operator")
        self.enqueue("G-VALUE", "V-HIGH-VALUE", temperature=4.2, high_value=1,
                     cargo_value=800000, at=90)
        self.assertEqual(gate.next_claimable(self.conn, {"shift": self.SHIFT, "at": 90}, "operator")["vehicle"],
                         "V-LAST-TRAIN")
        # 签前到达迟到的超温记录（12°C，超出 0..6）。
        telemetry.received(self.conn, {"probe": "TP-6", "sequence": 2, "observed": 95,
                                        "arrived": 95, "calibration": 1, "reading": 12, "unit": "C"},
                            "operator")
        again = gate.next_claimable(self.conn, {"shift": self.SHIFT, "at": 96}, "operator")
        self.assertEqual(again["vehicle"], "V-HIGH-VALUE")
        urgent = gate.detail(self.conn, {"ticket": "G-URGENT"}, "operator")
        self.assertEqual(urgent["status"], "stopped")
        self.assertEqual(urgent["stop_reason"], "outside_cargo_limits")
        # 原车签核被拒。
        with self.assertRaises(BusinessError) as caught:
            gate.confirm(self.conn, {"ticket": "G-URGENT", "loader": "fang", "at": 97}, "admin")
        self.assertEqual(caught.exception.code, "outside_cargo_limits")
        # 另一车可以完成认领与签核。
        claimed = gate.claim_next(self.conn, {"shift": self.SHIFT, "at": 96, "by": "op1"}, "operator")
        self.assertEqual(claimed["vehicle"], "V-HIGH-VALUE")
        signed = gate.confirm(self.conn, {"ticket": "G-VALUE", "loader": "lu", "at": 97}, "admin")
        self.assertEqual(signed["signed_by"], "lu")

    def test_late_gate_reading_switches_claimable_vehicle(self):
        self.enqueue("G-URGENT", "V-LAST-TRAIN", reading=4.4, last_departure=1, at=100)
        self.enqueue("G-VALUE", "V-HIGH-VALUE", reading=4.2, high_value=1, at=100)
        self.assertEqual(gate.next_claimable(self.conn, {"shift": self.SHIFT, "at": 100}, "operator")["vehicle"],
                         "V-LAST-TRAIN")
        gate.add_reading(self.conn, {"ticket": "G-URGENT", "sequence": 2, "observed": 105,
                                      "arrived": 105, "reading": 14, "unit": "C"}, "operator")
        self.assertEqual(gate.next_claimable(self.conn, {"shift": self.SHIFT, "at": 106}, "operator")["vehicle"],
                         "V-HIGH-VALUE")

    # -- 6. 并发占额与签核人追溯 ------------------------------------------

    def test_concurrent_claim_next_single_quota_and_signer_trace(self):
        self.enqueue("G-URGENT", "V-LAST-TRAIN", reading=4.4, last_departure=1, at=100)
        self.enqueue("G-VALUE", "V-HIGH-VALUE", reading=4.2, high_value=1, at=100)
        self.conn.commit()

        outcomes, errors = [], []

        def worker(index):
            try:
                result = dispatch.invoke(
                    "gate-claim-next",
                    {"shift": self.SHIFT, "at": 101, "by": f"op{index}"},
                    "operator", self.path)
                outcomes.append(result["vehicle"])
            except BusinessError as error:
                errors.append(error.code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(worker, range(2)))

        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0], "V-LAST-TRAIN")
        self.assertEqual(len(errors), 1)
        slot = self.conn.execute("SELECT * FROM gate_shift WHERE code=?", (self.SHIFT,)).fetchone()
        self.assertEqual(slot["occupied_ticket"], "G-URGENT")
        occupied = self.conn.execute(
            "SELECT count(*) AS n FROM gate_task WHERE shift=? AND status='claimed'",
            (self.SHIFT,)).fetchone()["n"]
        self.assertEqual(occupied, 1)
        signed = gate.confirm(self.conn, {"ticket": "G-URGENT", "loader": "wang", "at": 102}, "admin")
        self.assertEqual(signed["signed_by"], "wang")
        self.assertEqual(gate.detail(self.conn, {"ticket": "G-URGENT"}, "operator")["signed_by"], "wang")
        self.assertEqual(
            loadrisk.inspect(self.conn, {"reference": "G-URGENT"}, "operator")["signed_by"], "wang")
        register = gate.register(self.conn, {"shift": self.SHIFT}, "operator")
        row = next(c for c in register["checks"] if c["ticket"] == "G-URGENT")
        self.assertEqual(row["signed_by"], "wang")

    def test_two_concurrent_claims_for_different_vehicles_do_not_double_occupy(self):
        self.enqueue("G-1", "V-ONE", reading=4.4, last_departure=1, at=100)
        self.enqueue("G-2", "V-TWO", reading=4.2, at=100)
        self.conn.commit()
        results = {"ok": [], "err": []}

        def claim(ticket, who):
            try:
                with storage.transaction(self.path) as conn:
                    view = gate.claim(conn, {"ticket": ticket, "shift": self.SHIFT,
                                             "at": 101, "by": who}, "operator")
                results["ok"].append(view["ticket"])
            except BusinessError as error:
                results["err"].append(error.code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda args: claim(*args), [("G-1", "a"), ("G-2", "b")]))
        self.assertEqual(len(results["ok"]), 1)
        self.assertEqual(results["err"], ["quota_occupied"])
        winner = results["ok"][0]
        slot = self.conn.execute("SELECT occupied_ticket FROM gate_shift WHERE code=?",
                                 (self.SHIFT,)).fetchone()
        self.assertEqual(slot["occupied_ticket"], winner)
        status = self.conn.execute("SELECT status FROM gate_task WHERE ticket=?", (winner,)).fetchone()["status"]
        self.assertEqual(status, "claimed")

    def test_duplicate_retry_of_same_claim_keeps_one_occupation(self):
        self.enqueue("G-1", "V-ONE", reading=4.4, at=100)
        first = gate.claim(self.conn, {"ticket": "G-1", "shift": self.SHIFT, "at": 101, "by": "a"}, "operator")
        self.conn.commit()
        # 同一车单的超时重试：返回同一占额，不产生第二份额度占用。
        retry = gate.claim(self.conn, {"ticket": "G-1", "shift": self.SHIFT, "at": 102, "by": "a"}, "operator")
        self.assertEqual(retry["ticket"], first["ticket"])
        slots = self.conn.execute("SELECT count(*) AS n FROM gate_shift WHERE occupied_ticket IS NOT NULL").fetchone()["n"]
        self.assertEqual(slots, 1)

    def test_http_gate_flow_with_roles_and_concurrent_claims(self):
        import os
        from http.client import HTTPConnection
        from contextlib import closing
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from unittest.mock import patch
        from runtime import web

        self.enqueue("G-1", "V-ONE", reading=4.4, last_departure=1, at=100)
        self.enqueue("G-2", "V-TWO", reading=4.2, at=100)
        self.conn.commit()
        env = patch.dict(os.environ, {
            "SERVICE_DATABASE": str(self.path),
            "SERVICE_PASSWORD_OPERATOR": "op-pass",
            "SERVICE_PASSWORD_ADMIN": "ad-pass",
            "SERVICE_SECRET": "gate-http-secret",
        })
        env.start()
        self.addCleanup(env.stop)
        server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        self.addCleanup(server.server_close)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(server.shutdown)

        def session(role, password):
            with closing(HTTPConnection(*server.server_address, timeout=5)) as c:
                c.request("POST", "/session", body=json.dumps({"role": role, "password": password}),
                          headers={"Content-Type": "application/json"})
                reply = json.loads(c.getresponse().read())
            return "Bearer " + reply["token"]

        op = session("operator", "op-pass")
        admin = session("admin", "ad-pass")

        def post(command, body, token):
            with closing(HTTPConnection(*server.server_address, timeout=5)) as c:
                c.request("POST", f"/commands/{command}", body=json.dumps(body),
                          headers={"Content-Type": "application/json", "Authorization": token})
                r = c.getresponse()
                return r.status, json.loads(r.read())

        status, data = post("next-claimable-vehicle", {"shift": self.SHIFT, "at": 100}, op)
        self.assertEqual(status, 200)
        self.assertEqual(data["vehicle"], "V-ONE")
        # operator 不能执行 admin 专属签核。
        denied, _ = post("gate-confirm", {"ticket": "G-1", "loader": "x", "at": 101}, op)
        self.assertEqual(denied, 403)
        # 两个 HTTP 并发抢领，只有一个成功占额。
        outcomes = []
        def hit(i):
            status, data = post("gate-claim-next", {"shift": self.SHIFT, "at": 101, "by": f"h{i}"}, op)
            outcomes.append((status, data.get("vehicle") or data.get("error")))
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(hit, range(2)))
        wins = [o for o in outcomes if o[0] == 200]
        conflicts = [o for o in outcomes if o[0] == 409]
        self.assertEqual(len(wins), 1, outcomes)
        self.assertEqual(len(conflicts), 1, outcomes)
        winner = wins[0][1]
        ticket = "G-1" if winner == "V-ONE" else "G-2"
        status, signed = post("gate-confirm", {"ticket": ticket, "loader": "http-signer", "at": 102}, admin)
        self.assertEqual(status, 200, signed)
        self.assertEqual(signed["signed_by"], "http-signer")
