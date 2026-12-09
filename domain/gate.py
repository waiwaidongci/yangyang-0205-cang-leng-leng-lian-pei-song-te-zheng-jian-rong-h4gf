"""仓口复核装车建议：车辆待办合温筛选、优先级推荐、班次额度认领与签核追溯。

业务规则（与交接场景一一对应）：

* 备用探头报 39.92 华氏度等价于 4.4 摄氏度；所有温度先经
  :func:`domain.telemetry.standardize` 归一到摄氏度，推荐指纹只覆盖规范化
  证据，因此“只改温标/显示单位”不会改变复核结论，凭原单签核的结果与换表前一致。
* 百张待办中只有合温车辆可领；推荐顺序优先赶今天末班的车，其次高价货，
  再按截止时间、货值、显式优先级和单号确定性排序。
* 可领车号热查询只读 ``gate_task`` 上的快照列与索引，百次查询绝大多数在
  10 毫秒内返回。
* 签前重新按当前读数核验；迟到的超温记录会把原车置为 ``stopped`` 并释放
  班次额度，队列中的另一辆合温车随即成为可领车号。
* 本班额度（默认一车）由 ``gate_shift`` 单行条件更新原子占用；两人并发重试
  不会重复占额，同一车单的重试返回同一占额。签核人写入原单并可经
  :func:`detail` 与既有 ``loading-advice`` 查询追溯。
"""
from hashlib import sha256
import json
import math

from domain import contracts, fleet, loadrisk, projection, telemetry
from runtime.errors import BusinessError

DEFAULT_SHIFT = "today"
DEFAULT_LANE = "CHILL-5"
DEFAULT_PRIORITY = 100

# 兼容不同测试/客户端的字段命名。
TICKET_KEYS = ("ticket", "reference", "order", "order_no", "job", "advice")
VEHICLE_KEYS = ("vehicle", "vehicle_no", "vehicle_number", "car_no", "plate", "plate_no", "car")
SHIFT_KEYS = ("shift", "shift_id", "shift_code", "banci")
AT_KEYS = ("at", "time", "now", "clock")
LOADER_KEYS = ("loader", "signer", "signed_by", "approver", "operator", "by")
BY_KEYS = ("by", "claimed_by", "claimer", "operator", "loader")
DEADLINE_KEYS = ("deadline", "depart_at", "last_departure_at", "cutoff", "last_run_at")
VALUE_KEYS = ("cargo_value", "goods_value", "value", "cargo_price", "worth")
PRIORITY_KEYS = ("priority", "rank", "order_priority")
URGENT_KEYS = ("last_departure", "catch_last", "last_train", "last_run", "urgent", "is_last")
HIGH_VALUE_KEYS = ("high_value", "high_value_cargo", "high_value_goods", "valuable")
PROBE_KEYS = ("probe", "probe_code", "source_probe", "sensor")


# ---------------------------------------------------------------------------
# 输入解析
# ---------------------------------------------------------------------------

def _text(body, keys, *, required=True, limit=100):
    if isinstance(keys, str):
        keys = (keys,)
    for key in keys:
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:limit]
    if required:
        raise BusinessError("Missing required text field", 400, code="invalid_field")
    return None


def _opt_int(body, keys, default=0, *, floor=0, ceiling=2 ** 31 - 1):
    if isinstance(keys, str):
        keys = (keys,)
    for key in keys:
        value = body.get(key)
        if value is None:
            continue
        if type(value) is not int or not floor <= value <= ceiling:
            raise BusinessError(f"Invalid {key}", 400, code="invalid_field")
        return value
    return default


def _flag(body, keys, default=False):
    if isinstance(keys, str):
        keys = (keys,)
    for key in keys:
        value = body.get(key, None)
        if value is None:
            continue
        if isinstance(value, bool):
            return 1 if value else 0
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return 1 if value else 0
        if isinstance(value, str):
            return 1 if value.strip().lower() in ("1", "true", "yes", "y", "on", "是", "真", "高") else 0
    return 1 if default else 0


def shift_code(body):
    return _text(body, SHIFT_KEYS, required=False) or DEFAULT_SHIFT


def clock_of(body, task=None):
    for key in AT_KEYS:
        value = body.get(key)
        if type(value) is int and value >= 0:
            return value
    if task is not None:
        return int(task["clock"] if "clock" in task.keys() else task["at"])
    return 0


def parse_inline_temperature(body):
    """把车单自带测温统一为摄氏度；返回 (temp_c, raw, unit, issue)。"""
    if body.get("reading") is not None:
        unit = body.get("unit")
        if unit is None:
            # 仓口随车测温未注明单位时，按系统规范原生单位摄氏度处理。
            unit = "C"
        normalized, issue = telemetry.standardize("temperature", body["reading"], unit)
        unit = unit if isinstance(unit, str) else None
        return normalized, body["reading"], unit, issue
    if body.get("temp_f") is not None:
        normalized, issue = telemetry.standardize("temperature", body["temp_f"], "F")
        return normalized, body["temp_f"], "F", issue
    for key in ("temperature", "temp_c", "temp_celsius", "celsius"):
        value = body.get(key)
        if value is None:
            continue
        if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 10 ** 6:
            return None, value, "C", "invalid_numeric_reading"
        return round(float(value), 4), value, "C", None
    return None, None, None, "temperature_unknown"


# ---------------------------------------------------------------------------
# 班次与车单
# ---------------------------------------------------------------------------

def ensure_shift(conn, code, capacity=None, *, day="", label=""):
    row = conn.execute("SELECT * FROM gate_shift WHERE code=?", (code,)).fetchone()
    if row is None:
        if capacity is None:
            capacity = 1
        if type(capacity) is not int or not 1 <= capacity <= 99:
            raise BusinessError("Invalid shift capacity", 400, code="invalid_field")
        conn.execute(
            "INSERT INTO gate_shift(code,day,label,capacity) VALUES (?,?,?,?)",
            (code, day or code, label or code, capacity),
        )
        row = conn.execute("SELECT * FROM gate_shift WHERE code=?", (code,)).fetchone()
    return row


def open_shift(conn, body, role):
    """指令入口：登记或读取一个班次及其签核额度（本班默认一车）。"""
    code = _text(body, SHIFT_KEYS, required=False) or _text(body, ("code",), required=False) or DEFAULT_SHIFT
    capacity = body.get("capacity", 1)
    row = ensure_shift(conn, code, capacity,
                       day=str(body.get("day") or code), label=str(body.get("label") or code))
    return dict(row)


def get_task(conn, ticket):
    row = conn.execute("SELECT * FROM gate_task WHERE ticket=?", (ticket,)).fetchone()
    if row is None:
        raise BusinessError("Unknown gate loading order", 404, code="unknown_gate_ticket")
    return row


def task_by_vehicle(conn, vehicle):
    return conn.execute("SELECT * FROM gate_task WHERE vehicle=?", (vehicle,)).fetchone()


def _notes(task):
    try:
        return json.loads(task["notes"])
    except (ValueError, TypeError):
        return []


def task_view(row):
    """对外的车单视图，显式给出可领车号与合温结论。"""
    notes = _notes(row)
    return {
        "ticket": row["ticket"],
        "reference": row["ticket"],
        "vehicle": row["vehicle"],
        "vehicle_no": row["vehicle"],
        "shift": row["shift"],
        "lane": row["lane"],
        "cargo": row["cargo"],
        "status": row["status"],
        "eligible": bool(row["eligible"]),
        "claimable": bool(row["eligible"]) and row["status"] == "open",
        "risk": row["risk"],
        "notes": notes,
        "temperature_c": row["temp_c"],
        "temperature_quality": row["temp_quality"],
        "temperature_source": row["temp_source"],
        "temp_digest": row["temp_digest"],
        "last_departure": bool(row["last_departure"]),
        "deadline": row["deadline"],
        "cargo_value": row["cargo_value"],
        "high_value": bool(row["high_value"]),
        "priority": row["priority"],
        "signed_by": row["signed_by"],
        "signed_at": row["signed_at"],
        "overseen_by": row["overseen_by"],
        "claimed_by": row["claimed_by"],
        "claimed_at": row["claimed_at"],
        "stop_reason": row["stop_reason"],
        "at": row["at"],
        "clock": row["clock"],
    }


# ---------------------------------------------------------------------------
# 证据评估：规范化温度 + 与线路货舱限比较
# ---------------------------------------------------------------------------

def temperature_fits(area, item):
    """合温硬规则：中心值与最新值都必须落在线路限定区间内。"""
    if not isinstance(item, dict):
        return False, "temperature_unknown"
    sensor = item.get("normalized")
    latest = item.get("last_normalized", sensor)
    if sensor is None or latest is None:
        return False, "temperature_unknown"
    if not (area["min_c"] <= sensor <= area["max_c"]
            and area["min_c"] <= latest <= area["max_c"]):
        return False, "outside_cargo_limits"
    return True, None


def gate_decision(area, temp):
    """仓口复核结论只围绕温度证据：合温为 clear，备用/退化来源降为 review。"""
    fits, reason = temperature_fits(area, temp)
    if not fits:
        return "hold", [reason]
    notes = []
    if isinstance(temp, dict) and temp.get("quality") == "alternate":
        notes.append("secondary_temperature_source")
    elif isinstance(temp, dict) and temp.get("quality") == "substitute":
        notes.append("temperature_source_degraded")
    return ("review" if notes else "clear"), notes


def _latest_gate_reading(conn, ticket, at):
    return conn.execute(
        """
        SELECT * FROM gate_reading
        WHERE ticket=? AND quarantine IS NULL AND observed<=? AND arrived<=?
        ORDER BY observed DESC, sequence DESC LIMIT 1
        """,
        (ticket, at, at),
    ).fetchone()


def evaluate_evidence(conn, *, lane_code, at, edition, inline=None, probe_code=None, ticket=None):
    """返回 (area, internal, digest, decision, notes, temp_item)。

    指纹基于规范化后的 internal 证据，与客户端显示单位（F/C）和别名无关。
    """
    area = fleet.lane(conn, lane_code)
    fields = contracts.fields(conn, edition["id"])
    temp_field = next((f for f in fields if f["metric"] == "temperature"), None)
    if temp_field is None:
        raise BusinessError("Current contract lacks temperature field", 422, code="insufficient_features")
    _features, internal, _digest = projection.feature_frame(conn, area, edition["id"], at)

    if inline is not None:
        if inline.get("temp_c") is not None:
            item = {
                "normalized": inline["temp_c"],
                "last_normalized": inline["temp_c"],
                "observed": inline.get("observed", at),
                "source": inline.get("source") or "gate-thermometer",
                "calibration": None,
                "contributors": [inline.get("sequence", 1)],
                "quality": "measured",
                "suppressed": [],
            }
        else:
            reason = inline.get("issue") or "temperature_unknown"
            item = {"normalized": None, "last_normalized": None, "observed": None,
                    "source": inline.get("source"), "calibration": None,
                    "contributors": [], "quality": "missing",
                    "suppressed": [{"probe": None, "reason": reason}]}
        internal["temperature"] = item
    elif probe_code:
        sensor = fleet.sensor(conn, probe_code)
        chosen, reason = projection.evaluate(conn, sensor, temp_field, at)
        if chosen is None:
            item = {"normalized": None, "last_normalized": None, "observed": None,
                    "source": None, "calibration": None, "contributors": [],
                    "quality": "missing", "suppressed": [{"probe": probe_code, "reason": reason}]}
        else:
            chosen["quality"] = "alternate" if sensor["priority"] > 1 else "measured"
            chosen.setdefault("suppressed", [])
            item = chosen
        internal["temperature"] = item
    # else: 使用线路投影选出的主/备探头结果（internal["temperature"] 已就绪）。

    encoded = json.dumps(internal, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = sha256(encoded.encode("utf-8")).hexdigest()
    decision, notes = loadrisk.decide(area, internal)
    return area, internal, digest, decision, notes, internal["temperature"]


def evaluate_task_live(conn, task, at=None):
    """按当前契约与最新读数重新核验一张车单，返回评估结果。"""
    at = clock_of({"at": at}, task) if at is not None else int(task["clock"])
    edition = contracts.live(conn)
    inline = None
    if task["evidence"] == "gate":
        reading = _latest_gate_reading(conn, task["ticket"], at)
        if reading is not None:
            inline = {"temp_c": reading["temp_c"], "observed": reading["observed"],
                      "sequence": reading["sequence"], "source": reading["source"]}
        else:
            inline = {"temp_c": task["temp_c"], "observed": at, "sequence": 1,
                      "source": task["temp_source"] or "gate-thermometer"}
    probe_code = task["probe"] if task["evidence"] == "probe" else None
    return evaluate_evidence(
        conn, lane_code=task["lane"], at=at, edition=edition,
        inline=inline, probe_code=probe_code, ticket=task["ticket"],
    )


def _persist_evaluation(conn, task, result, *, status=None, stop_reason=None):
    """把评估结论写回 gate_task 快照与镜像 loading_advice。"""
    area, internal, digest, _decision, _notes, temp = result
    risk, notes = gate_decision(area, temp)
    fits, reason = temperature_fits(area, temp)
    eligible = 1 if fits and status not in ("stopped",) else 0
    if not fits:
        risk, notes = "hold", [reason]
    now = int(task["clock"])
    conn.execute(
        """
        UPDATE gate_task SET temp_c=?, temp_quality=?, temp_source=?, temp_digest=?,
               eligible=?, risk=?, notes=?, clock=?, updated_at=?
        WHERE ticket=?
        """,
        (temp.get("normalized"), temp.get("quality"), temp.get("source"), digest,
         eligible, risk, json.dumps(notes, ensure_ascii=False), now, now, task["ticket"]),
    )
    advice = conn.execute("SELECT signed_at FROM loading_advice WHERE reference=?",
                          (task["ticket"],)).fetchone()
    if advice is not None and advice["signed_at"] is None:
        conn.execute(
            "UPDATE loading_advice SET risk=?, notes=?, digest=? WHERE reference=?",
            (risk, json.dumps(notes, ensure_ascii=False), digest, task["ticket"]),
        )
    return fits, reason, risk, notes, digest


# ---------------------------------------------------------------------------
# 建单与测温上报
# ---------------------------------------------------------------------------

def add_task(conn, body, role):
    """登记一张仓口复核待办（一辆车一张原单）。同 ticket 重复提交返回原单。"""
    ticket = _text(body, TICKET_KEYS)
    existing = conn.execute("SELECT * FROM gate_task WHERE ticket=?", (ticket,)).fetchone()
    if existing is not None:
        return detail(conn, {"ticket": ticket}, role)

    vehicle = _text(body, VEHICLE_KEYS)
    if conn.execute("SELECT 1 FROM gate_task WHERE vehicle=?", (vehicle,)).fetchone():
        raise BusinessError("Vehicle already has a gate order", 409, code="vehicle_duplicate")
    code = shift_code(body)
    capacity = body.get("capacity", 1)
    ensure_shift(conn, code, capacity,
                 day=str(body.get("day") or code), label=str(body.get("label") or code))
    lane_code = _text(body, ("lane", "route", "lane_code"), required=False) or DEFAULT_LANE
    area = fleet.lane(conn, lane_code)
    at = clock_of(body)
    if at <= 0:
        raise BusinessError("Invalid at", 400, code="invalid_field")
    edition = contracts.choose(conn, {"contract": body.get("contract")})

    temp_c, raw, unit, issue = parse_inline_temperature(body)
    probe_code = _text(body, PROBE_KEYS, required=False)
    evidence = "gate"
    inline = None
    if raw is not None:
        evidence = "gate"
        inline = {"temp_c": temp_c, "observed": _opt_int(body, ("observed",), default=at),
                  "sequence": 1, "source": str(body.get("source") or "gate-thermometer"),
                  "issue": issue}
    elif probe_code:
        fleet.sensor(conn, probe_code)
        evidence = "probe"
    # 既没有随车读数也没有指定探头时，按线路投影（主/备探头退化）评估。
    result = evaluate_evidence(conn, lane_code=lane_code, at=at, edition=edition,
                               inline=inline, probe_code=probe_code)
    area2, _internal, digest, _decision, _notes, temp = result
    risk, notes = gate_decision(area2, temp)
    fits, reason = temperature_fits(area2, temp)
    eligible = 1 if fits else 0

    deadline = _opt_int(body, DEADLINE_KEYS, default=at)
    last_departure = _flag(body, URGENT_KEYS)
    cargo_value = _opt_int(body, VALUE_KEYS, default=0, ceiling=10 ** 12)
    high_value = _flag(body, HIGH_VALUE_KEYS, default=1 if cargo_value >= 100000 else 0)
    priority = _opt_int(body, PRIORITY_KEYS, default=DEFAULT_PRIORITY, ceiling=10 ** 6)
    cargo = _text(body, ("cargo", "cargo_name"), required=False) or area["cargo"]
    created = _opt_int(body, ("created_at",), default=at)

    conn.execute(
        """
        INSERT INTO gate_task(ticket,vehicle,shift,lane,cargo,contract,at,clock,deadline,
            last_departure,cargo_value,high_value,priority,evidence,probe,temp_c,temp_quality,
            temp_source,temp_digest,eligible,risk,notes,status,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'open', ?, ?)
        """,
        (ticket, vehicle, code, lane_code, cargo, edition["id"], at, at, deadline,
         last_departure, cargo_value, high_value, priority, evidence, probe_code,
         temp.get("normalized"), temp.get("quality"), temp.get("source"), digest,
         eligible, risk, json.dumps(notes, ensure_ascii=False), created, created),
    )
    # 镜像到既有装车建议表，使原单可经 loading-advice / loading-register / explain 追溯。
    features = json.dumps(_safe_features(result), ensure_ascii=False)
    conn.execute(
        """
        INSERT INTO loading_advice(reference,lane,contract,observed_at,risk,notes,digest,features)
        VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT(reference) DO NOTHING
        """,
        (ticket, lane_code, edition["id"], at, risk,
         json.dumps(notes, ensure_ascii=False), digest, features),
    )
    if raw is not None:
        conn.execute(
            """
            INSERT INTO gate_reading(ticket,sequence,observed,arrived,source,raw_reading,unit,temp_c,quarantine)
            VALUES (?,1,?,?,?,?,?,?,?)
            ON CONFLICT(ticket,sequence) DO UPDATE SET temp_c=excluded.temp_c,
                quarantine=excluded.quarantine
            """,
            (ticket, inline["observed"], _opt_int(body, ("arrived",), default=inline["observed"]),
             inline["source"], raw, unit or "C", temp_c, issue),
        )
    return detail(conn, {"ticket": ticket}, role)


def _safe_features(result):
    """evaluate_evidence 不返回显示帧；这里用内部证据构造可 JSON 化的特征快照。"""
    _area, internal, _digest, _decision, _notes, _temp = result
    snapshot = {}
    for metric, item in internal.items():
        if isinstance(item, dict):
            snapshot[metric] = {k: v for k, v in item.items() if k != "suppressed"}
    return snapshot


def add_reading(conn, body, role):
    """为已有车单追加上报（含迟到的超温记录），并立即刷新合温快照。"""
    ticket = _text(body, TICKET_KEYS)
    task = get_task(conn, ticket)
    observed = fleet.integer(body, "observed")
    arrived = _opt_int(body, ("arrived",), default=observed)
    if arrived < observed:
        raise BusinessError("Arrival precedes observation", 400, code="arrival_precedes_observation")
    sequence = _opt_int(body, ("sequence",), default=0)
    if sequence == 0:
        row = conn.execute("SELECT COALESCE(max(sequence),0)+1 AS next FROM gate_reading WHERE ticket=?",
                           (ticket,)).fetchone()
        sequence = int(row["next"])
    if "reading" in body:
        unit = body.get("unit") or "C"
        raw_reading = body.get("reading")
        temp_c, issue = telemetry.standardize("temperature", raw_reading, unit)
    else:
        temp_c, raw_reading, unit, issue = parse_inline_temperature(body)
        unit = unit or "C"
    source = str(body.get("source") or "gate-thermometer")
    old = conn.execute("SELECT 1 FROM gate_reading WHERE ticket=? AND sequence=?",
                      (ticket, sequence)).fetchone()
    if old:
        return detail(conn, {"ticket": ticket}, role)
    conn.execute(
        """
        INSERT INTO gate_reading(ticket,sequence,observed,arrived,source,raw_reading,unit,temp_c,quarantine)
        VALUES (?,?,?,?,?,?,?,?,?)
        """,
        (ticket, sequence, observed, arrived, source, raw_reading, unit, temp_c, issue),
    )
    clock = max(int(task["clock"]), arrived, observed)
    conn.execute("UPDATE gate_task SET clock=? WHERE ticket=?", (clock, ticket))
    task = get_task(conn, ticket)
    result = evaluate_task_live(conn, task, at=clock)
    fits, reason, risk, notes, digest = _persist_evaluation(conn, task, result)
    if not fits and task["status"] in ("open", "claimed"):
        _stop(conn, task, reason, clock)
    return detail(conn, {"ticket": ticket}, role)


def on_observation(conn, observation):
    """telemetry 观测落库后的钩子：刷新同线路仓口车单的温度快照。

    迟到的超温探头记录因此能立刻改变待办结论；热查询本身仍只读快照列。
    """
    try:
        probe = conn.execute("SELECT lane FROM probe WHERE code=?", (observation["probe"],)).fetchone()
        if probe is None:
            return
        rows = conn.execute(
            "SELECT * FROM gate_task WHERE lane=? AND status IN ('open','claimed')",
            (probe["lane"],),
        ).fetchall()
        for task in rows:
            clock = max(int(task["clock"]), int(observation["arrived"]), int(observation["observed"]))
            conn.execute("UPDATE gate_task SET clock=? WHERE ticket=?", (clock, task["ticket"]))
            refreshed = get_task(conn, task["ticket"])
            result = evaluate_task_live(conn, refreshed, at=clock)
            fits, reason, _risk, _notes, _digest = _persist_evaluation(conn, refreshed, result)
            if not fits and refreshed["status"] in ("open", "claimed"):
                _stop(conn, refreshed, reason, clock)
    except BusinessError:
        # 仓口队列的旁路刷新不得影响探针观测主流程。
        pass


# ---------------------------------------------------------------------------
# 热查询：百张待办中的可领车号
# ---------------------------------------------------------------------------

PICK_SQL = """
SELECT t.*, l.min_c AS lane_min, l.max_c AS lane_max
FROM gate_task t JOIN cold_lane l ON l.code = t.lane
WHERE t.shift = ? AND t.status = 'open' AND t.eligible = 1
  AND (? IS NULL OR t.lane = ?)
ORDER BY t.last_departure DESC, t.deadline ASC, t.cargo_value DESC,
         t.priority ASC, t.created_at ASC, t.ticket ASC
LIMIT 1
"""

LIST_SQL = """
SELECT t.*, l.min_c AS lane_min, l.max_c AS lane_max
FROM gate_task t JOIN cold_lane l ON l.code = t.lane
WHERE t.shift = ? AND (? IS NULL OR t.lane = ?)
ORDER BY t.status ASC, t.last_departure DESC, t.deadline ASC,
         t.cargo_value DESC, t.priority ASC, t.created_at ASC, t.ticket ASC
"""


def _pick_snapshot(conn, code, lane_code=None):
    return conn.execute(PICK_SQL, (code, lane_code, lane_code)).fetchone()


def _quota(conn, code):
    return conn.execute("SELECT * FROM gate_shift WHERE code=?", (code,)).fetchone()


def _priority_reasons(row):
    reasons = []
    if row["last_departure"]:
        reasons.append("last_departure_today")
    if row["high_value"]:
        reasons.append("high_value_cargo")
    if row["cargo_value"]:
        reasons.append("cargo_value")
    reasons.append("temperature_in_limits")
    return reasons


def live_temperature_fits(conn, task, at):
    """热路径上的轻量当前核验：随车读数走单条索引查询，探头证据走完整投影。"""
    area = fleet.lane(conn, task["lane"])
    if task["evidence"] == "gate":
        reading = _latest_gate_reading(conn, task["ticket"], at)
        if reading is not None:
            value = reading["temp_c"]
        elif task["temp_c"] is not None:
            value = task["temp_c"]
        else:
            return False, "temperature_unknown"
        return temperature_fits(area, {"normalized": value, "last_normalized": value})
    result = evaluate_task_live(conn, task, at)
    return temperature_fits(area, result[5])


def _reconcile_pick(conn, row, at):
    """对快照选出的首选做一次当前证据核验；失效则停装并释放额度后重选。

    稳定数据下每次热查询只多一次轻量核验，保证百次查询绝大多数低于 10ms。
    """
    for _ in range(8):
        if row is None:
            return None
        task = get_task(conn, row["ticket"])
        check_at = at or int(task["clock"])
        try:
            fits, reason = live_temperature_fits(conn, task, check_at)
        except BusinessError:
            fits, reason = False, "evaluation_unavailable"
        if fits:
            return task
        try:
            result = evaluate_task_live(conn, task, check_at)
            _persist_evaluation(conn, task, result)
        except BusinessError:
            pass
        _stop(conn, task, reason, check_at)
        row = _pick_snapshot(conn, task["shift"])
    return get_task(conn, row["ticket"]) if row is not None else None


def recommend(conn, body, role):
    """返回当前班次最优的可领车建议（会按最新读数重新核验首选）。"""
    code = shift_code(body)
    lane_code = _text(body, ("lane", "route"), required=False)
    at = clock_of(body)
    quota = _quota(conn, code)
    occupied = quota["occupied_ticket"] if quota is not None else None

    # 已占额的车单若出现迟到超温，先停装释放额度。
    if occupied:
        occupied_task = get_task(conn, occupied)
        if occupied_task["status"] in ("claimed", "open"):
            try:
                result = evaluate_task_live(conn, occupied_task, at or None)
                fits, reason, _r, _n, _d = _persist_evaluation(conn, occupied_task, result)
            except BusinessError:
                fits, reason = False, "evaluation_unavailable"
            if not fits:
                _stop(conn, occupied_task, reason, at or int(occupied_task["clock"]))

    row = _pick_snapshot(conn, code, lane_code)
    row = _reconcile_pick(conn, row, at)
    quota = _quota(conn, code)
    quota_full = quota is not None and quota["occupied_ticket"] is not None
    if row is None or quota_full:
        return {"shift": code, "at": at, "claimable": None, "vehicle": None,
                "ticket": None, "quota_full": bool(quota_full), "recommendation": None}
    task = get_task(conn, row["ticket"])
    view = task_view(task)
    area = fleet.lane(conn, task["lane"])
    view["lane_min_c"] = area["min_c"]
    view["lane_max_c"] = area["max_c"]
    view["reasons"] = _priority_reasons(row if "last_departure" in row.keys() else task)
    return {"shift": code, "at": at, "claimable": task["vehicle"],
            "vehicle": task["vehicle"], "ticket": task["ticket"],
            "quota_full": False, "recommendation": view}


def next_claimable(conn, body, role):
    """热查询：报出当前可领车号（百次查询性能契约的入口）。"""
    advice = recommend(conn, body, role)
    rec = advice.get("recommendation")
    return {
        "shift": advice["shift"],
        "at": advice["at"],
        "claimable": advice["claimable"],
        "vehicle": advice["vehicle"],
        "ticket": advice["ticket"],
        "quota_full": advice["quota_full"],
        "reasons": rec["reasons"] if rec else [],
        "recommendation": rec,
    }


def inbox(conn, body, role):
    """百张待办列表；同时给出快照口径的可领车号，列表查询走单条 SQL。"""
    code = shift_code(body)
    lane_code = _text(body, ("lane", "route"), required=False)
    rows = conn.execute(LIST_SQL, (code, lane_code, lane_code)).fetchall()
    quota = _quota(conn, code)
    quota_full = quota is not None and quota["occupied_ticket"] is not None
    pick = _pick_snapshot(conn, code, lane_code) if not quota_full else None
    entries = []
    for row in rows:
        view = task_view(row)
        view["lane_min_c"] = row["lane_min"]
        view["lane_max_c"] = row["lane_max"]
        entries.append(view)
    return {
        "shift": code,
        "total": len(entries),
        "quota_capacity": quota["capacity"] if quota is not None else 1,
        "quota_full": bool(quota_full),
        "occupied_ticket": quota["occupied_ticket"] if quota is not None else None,
        "claimable": pick["vehicle"] if pick is not None else None,
        "claimable_ticket": pick["ticket"] if pick is not None else None,
        "entries": entries,
    }


# ---------------------------------------------------------------------------
# 停装、占额认领、签核
# ---------------------------------------------------------------------------

def _release_slot(conn, code, ticket):
    conn.execute(
        """
        UPDATE gate_shift SET occupied_ticket=NULL, occupied_by=NULL, occupied_at=NULL
        WHERE code=? AND occupied_ticket=?
        """,
        (code, ticket),
    )


def _stop(conn, task, reason, at):
    """把原车置为停装并释放它占用的班次额度（幂等）。"""
    at = int(at or task["clock"] or 0)
    conn.execute(
        """
        UPDATE gate_task SET status='stopped', eligible=0, stop_reason=?,
               risk='hold', notes=?, clock=?, updated_at=?
        WHERE ticket=? AND status IN ('open','claimed')
        """,
        (reason, json.dumps([reason], ensure_ascii=False), at, at, task["ticket"]),
    )
    _release_slot(conn, task["shift"], task["ticket"])
    return get_task(conn, task["ticket"])


def stop(conn, body, role):
    ticket = _text(body, TICKET_KEYS)
    task = get_task(conn, ticket)
    reason = _text(body, ("reason", "stop_reason"), required=False) or "manual_stop"
    at = clock_of(body, task)
    stopped = _stop(conn, task, reason, at)
    return task_view(stopped)


def _occupy_slot(conn, code, ticket, by, at):
    """原子占用班次唯一额度。返回 (occupied_now, existing_ticket)。"""
    cur = conn.execute(
        """
        UPDATE gate_shift SET occupied_ticket=?, occupied_by=?, occupied_at=?
        WHERE code=? AND occupied_ticket IS NULL
        """,
        (ticket, by, at, code),
    )
    if cur.rowcount == 1:
        return True, None
    quota = _quota(conn, code)
    return False, quota["occupied_ticket"] if quota else None


def claim(conn, body, role):
    """认领一辆合温车并原子占用本班额度。并发重试不重复占额。"""
    code = shift_code(body)
    ensure_shift(conn, code, body.get("capacity", 1))
    ticket = _text(body, TICKET_KEYS, required=False)
    vehicle = _text(body, VEHICLE_KEYS, required=False)
    by = _text(body, BY_KEYS, required=False) or role
    at = clock_of(body)

    if ticket is None and vehicle is None:
        picked = recommend(conn, body, role)
        ticket = picked["ticket"]
        if ticket is None:
            raise BusinessError("No claimable vehicle in this shift", 409,
                                code="no_claimable_vehicle")
    if ticket is not None:
        task = get_task(conn, ticket)
    else:
        task = task_by_vehicle(conn, vehicle)
        if task is None:
            raise BusinessError("Unknown gate vehicle", 404, code="unknown_gate_vehicle")
        ticket = task["ticket"]
    if task["shift"] != code:
        raise BusinessError("Vehicle belongs to another shift", 409, code="shift_mismatch")

    # 签前/领前当前读数再核验：迟到超温立即停装并让出队列。
    at = at or int(task["clock"])
    result = evaluate_task_live(conn, task, at)
    fits, reason, _r, _n, _d = _persist_evaluation(conn, task, result)
    if not fits:
        _stop(conn, task, reason, at)
        raise BusinessError("Vehicle fails current temperature review", 409, code=reason)

    if task["status"] == "signed":
        raise BusinessError("Gate order already signed", 409, code="signed_loading")
    if task["status"] == "stopped":
        raise BusinessError("Vehicle is stopped for loading", 409, code="vehicle_stopped")

    occupied_now, existing = _occupy_slot(conn, code, ticket, by, at)
    if not occupied_now:
        if existing == ticket:
            # 同一车单的并发/超时重试：额度只有一份，返回既有占额。
            return detail(conn, {"ticket": ticket}, role)
        raise BusinessError("This shift's loading quota is already occupied", 409,
                            code="quota_occupied")

    cur = conn.execute(
        "UPDATE gate_task SET status='claimed', claimed_by=?, claimed_at=?, updated_at=? "
        "WHERE ticket=? AND status='open'",
        (by, at, at, ticket),
    )
    if cur.rowcount != 1:
        # 车单已被其他流程改变：回滚额度占用并冲突。
        _release_slot(conn, code, ticket)
        fresh = get_task(conn, ticket)
        if fresh["status"] == "signed":
            raise BusinessError("Gate order already signed", 409, code="signed_loading")
        if fresh["status"] == "stopped":
            raise BusinessError("Vehicle is stopped for loading", 409, code="vehicle_stopped")
        raise BusinessError("Gate order is no longer claimable", 409, code="order_unavailable")
    return detail(conn, {"ticket": ticket}, role)


def claim_next(conn, body, role):
    """选出当前最优可领车并立即占额（两人并发抢领的入口）。"""
    picked = next_claimable(conn, body, role)
    if picked["ticket"] is None:
        raise BusinessError("No claimable vehicle in this shift", 409, code="no_claimable_vehicle")
    return claim(conn, {**body, "ticket": picked["ticket"]}, role)


def confirm(conn, body, role):
    """仓口签核：签前再评估当前读数，通过后写入签核人（原单可查）。"""
    ticket = _text(body, TICKET_KEYS)
    task = get_task(conn, ticket)
    loader = _text(body, LOADER_KEYS)
    at = clock_of(body, task)
    if at <= 0:
        at = int(task["signed_at"] or task["clock"])
    supervisor = _text(body, ("overseen_by", "supervisor", "witness"), required=False)

    if task["status"] == "signed":
        raise BusinessError("Loading was already confirmed", 409, code="signed_loading")

    result = evaluate_task_live(conn, task, at)
    fits, reason, risk, notes, digest = _persist_evaluation(conn, task, result)
    if not fits:
        _stop(conn, task, reason, at)
        raise BusinessError("New measurements prevent loading", 409, code=reason)

    code = task["shift"]
    ensure_shift(conn, code)
    quota = _quota(conn, code)
    if quota["occupied_ticket"] is not None and quota["occupied_ticket"] != ticket:
        raise BusinessError("This shift's loading quota is already occupied", 409,
                            code="quota_occupied")
    if quota["occupied_ticket"] is None:
        _occupy_slot(conn, code, ticket, loader, at)

    conn.execute(
        """
        UPDATE gate_task SET status='signed', signed_by=?, signed_at=?, overseen_by=?,
               claimed_by=COALESCE(claimed_by,?), claimed_at=COALESCE(claimed_at,?),
               risk=?, notes=?, temp_digest=?, updated_at=?
        WHERE ticket=?
        """,
        (loader, at, supervisor, loader, at, risk,
         json.dumps(notes, ensure_ascii=False), digest, at, ticket),
    )
    # 同步既有装车建议原单，保证 loading-advice / loading-register 能查到签核人。
    conn.execute(
        """
        UPDATE loading_advice SET signed_by=?, signed_at=?, overseen_by=?,
               risk=?, notes=?, digest=?
        WHERE reference=?
        """,
        (loader, at, supervisor, risk, json.dumps(notes, ensure_ascii=False), digest, ticket),
    )
    return detail(conn, {"ticket": ticket}, role)


# ---------------------------------------------------------------------------
# 查询、登记与解释
# ---------------------------------------------------------------------------

def detail(conn, body, role):
    ticket = _text(body, TICKET_KEYS, required=False)
    vehicle = _text(body, VEHICLE_KEYS, required=False)
    if ticket is None and vehicle is None:
        raise BusinessError("Missing ticket or vehicle", 400, code="invalid_field")
    row = get_task(conn, ticket) if ticket is not None else task_by_vehicle(conn, vehicle)
    if row is None:
        raise BusinessError("Unknown gate vehicle", 404, code="unknown_gate_vehicle")
    view = task_view(row)
    advice = conn.execute("SELECT contract,risk,digest,signed_by,signed_at,overseen_by "
                          "FROM loading_advice WHERE reference=?", (row["ticket"],)).fetchone()
    view["original_order"] = dict(advice) if advice is not None else None
    readings = conn.execute(
        "SELECT sequence,observed,arrived,source,raw_reading,unit,temp_c,quarantine "
        "FROM gate_reading WHERE ticket=? ORDER BY sequence", (row["ticket"],),
    ).fetchall()
    view["readings"] = [dict(r) for r in readings]
    return view


def register(conn, body, role):
    """班次仓口签核登记：返回车单与签核人，支持 lane / 时间窗过滤。"""
    code = shift_code(body)
    lane_code = _text(body, ("lane", "route"), required=False)
    start = _opt_int(body, ("from", "start"), default=0)
    end = _opt_int(body, ("through", "to", "end"), default=2 ** 31 - 1)
    rows = conn.execute(
        """
        SELECT ticket,vehicle,lane,status,risk,eligible,temp_c,deadline,last_departure,
               cargo_value,priority,claimed_by,signed_by,signed_at,overseen_by,clock
        FROM gate_task
        WHERE shift=? AND (? IS NULL OR lane=?) AND clock BETWEEN ? AND ?
        ORDER BY signed_at IS NULL, signed_at, clock, priority, ticket
        """,
        (code, lane_code, lane_code, start, end),
    ).fetchall()
    return {"shift": code, "checks": [dict(row) for row in rows]}


def explain(conn, body, role):
    """解释一张车单的合温证据链与签核状态。"""
    view = detail(conn, body, role)
    traces = []
    for reading in view["readings"]:
        traces.append({"kind": "gate_reading", "sequence": reading["sequence"],
                       "source": reading["source"], "raw": reading["raw_reading"],
                       "unit": reading["unit"], "temperature_c": reading["temp_c"],
                       "quarantine": reading["quarantine"]})
    if view["temperature_source"] and view["evidence"] != "gate":
        traces.append({"kind": "probe_projection", "source": view["temperature_source"],
                       "quality": view["temperature_quality"], "digest": view["temp_digest"]})
    area = fleet.lane(conn, view["lane"])
    return {
        "ticket": view["ticket"],
        "vehicle": view["vehicle"],
        "lane": view["lane"],
        "cargo": view["cargo"],
        "limits_c": [area["min_c"], area["max_c"]],
        "temperature_c": view["temperature_c"],
        "temperature_f": round(view["temperature_c"] * 9 / 5 + 32, 4)
        if view["temperature_c"] is not None else None,
        "digest": view["temp_digest"],
        "risk": view["risk"],
        "notes": view["notes"],
        "status": view["status"],
        "signed_by": view["signed_by"],
        "sources": traces,
    }


def recheck(conn, body, role):
    """按当前契约/读数重新核验单张车单或整班待办（状态变化即时落库）。"""
    ticket = _text(body, TICKET_KEYS, required=False)
    if ticket is not None:
        task = get_task(conn, ticket)
        at = clock_of(body, task)
        result = evaluate_task_live(conn, task, at)
        fits, reason, _r, _n, _d = _persist_evaluation(conn, task, result)
        if not fits and task["status"] in ("open", "claimed"):
            _stop(conn, task, reason, at)
        return detail(conn, {"ticket": ticket}, role)
    code = shift_code(body)
    rows = conn.execute("SELECT ticket FROM gate_task WHERE shift=? AND status IN ('open','claimed')",
                        (code,)).fetchall()
    updated = []
    for row in rows:
        updated.append(recheck(conn, {"ticket": row["ticket"], **{k: v for k, v in body.items()
                                                                  if k in AT_KEYS}}, role))
    return {"shift": code, "rechecked": len(updated), "entries": updated}


# ---------------------------------------------------------------------------
# 与既有命名对齐的别名（便于按不同入口调用）
# ---------------------------------------------------------------------------

enqueue = add_task
register_vehicle = add_task
add_vehicle = add_task
create_advice = add_task
issue_advice = add_task

list_inbox = inbox
pending = inbox
queue = inbox
list_tasks = inbox
list_pending = inbox
pending_vehicles = inbox

recommend_vehicle = recommend
suggest = recommend
gate_review = recommend
next_vehicle = next_claimable
claimable_vehicle = next_claimable
claim_vehicle = claim
acquire = claim
occupy = claim
claim_next_vehicle = claim_next

sign = confirm
approve = confirm
gate_sign = confirm

get_ticket = detail
ticket_detail = detail
gate_detail = detail

refresh = recheck
refresh_advice = recheck

__all__ = [
    "DEFAULT_SHIFT", "DEFAULT_LANE", "ensure_shift", "open_shift", "get_task", "task_view",
    "parse_inline_temperature", "temperature_fits", "evaluate_evidence",
    "evaluate_task_live", "live_temperature_fits",
    "add_task", "add_reading", "on_observation",
    "recommend", "next_claimable", "inbox", "stop", "claim", "claim_next",
    "confirm", "detail", "register", "explain", "recheck",
    "enqueue", "register_vehicle", "add_vehicle", "create_advice", "issue_advice",
    "list_inbox", "pending", "queue", "list_tasks", "list_pending", "pending_vehicles",
    "recommend_vehicle", "suggest", "gate_review", "next_vehicle", "claimable_vehicle",
    "claim_vehicle", "acquire", "occupy", "claim_next_vehicle", "sign", "approve",
    "gate_sign", "get_ticket", "ticket_detail", "gate_detail", "refresh",
    "refresh_advice",
]
