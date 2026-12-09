"""Validate sensor packets with immutable event-time evidence."""
from hashlib import sha256
import json
import math

from domain import fleet
from runtime.errors import BusinessError

UNITS={"temperature":{"C","F","K"},"door_count":{"count"},"humidity":{"percent","ratio"}}
BOUNDS={"temperature":(-80,70),"door_count":(0,500),"humidity":(0,100)}

def standardize(metric,amount,unit):
    if not isinstance(unit,str) or unit not in UNITS[metric]:
        return None,"unit_mismatch"
    if type(amount) not in (int,float) or abs(amount)>10**6 or not math.isfinite(amount):
        return None,"invalid_numeric_reading"
    if unit=="F":
        amount=(amount-32)*5/9
    elif unit=="K":
        amount-=273.15
    elif unit=="ratio":
        amount*=100
    if metric=="door_count" and int(amount)!=amount:
        return None,"fractional_counter"
    floor,limit=BOUNDS[metric]
    if not floor<=amount<=limit:
        return None,"outside_probe_range"
    return round(amount,4),None

def received(conn,body,role):
    probe=fleet.sensor(conn,fleet.text(body,"probe"))
    sequence=fleet.integer(body,"sequence",1)
    observed=fleet.integer(body,"observed")
    arrival=fleet.integer(body,"arrived")
    version=fleet.integer(body,"calibration",1)
    checksum=sha256(json.dumps(body,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    old=conn.execute("SELECT * FROM observation WHERE probe=? AND sequence=?",(probe["code"],sequence)).fetchone()
    if old:
        if old["checksum"]!=checksum:
            raise BusinessError("Sequence carried different content",code="probe_sequence_conflict")
        return dict(old)
    reference=fleet.calibration(conn,probe["code"],version)
    normalized,issue=standardize(probe["metric"],body.get("reading"),body.get("unit"))
    if not probe["enabled"]:
        issue="probe_retired"
    elif not reference or version!=probe["revision"]:
        issue="calibration_mismatch"
    elif reference["effective"]>observed:
        issue="reading_precedes_calibration"
    elif arrival<observed:
        issue="arrival_precedes_observation"
    if issue:
        normalized=None
    else:
        normalized=round(normalized+reference["offset_milli"]/1000,4)
    conn.execute(
        """
        INSERT INTO observation(probe,sequence,observed,arrived,calibration,checksum,normalized,quarantine)
        VALUES (?,?,?,?,?,?,?,?)
        """,
        (probe["code"],sequence,observed,arrival,version,checksum,normalized,issue),
    )
    stored = conn.execute("SELECT * FROM observation WHERE probe=? AND sequence=?",(probe["code"],sequence)).fetchone()
    # 仓口复核队列订阅观测落库：迟到的超温记录可即时改变可领车建议。
    from domain import gate
    gate.on_observation(conn, stored)
    return dict(stored)

def latest(conn,key,at):
    return conn.execute(
        """
        SELECT * FROM observation WHERE probe=? AND observed<=? AND arrived<=?
        ORDER BY observed DESC,sequence DESC LIMIT 1
        """,
        (key,at,at),
    ).fetchone()

def window(conn,probe,version,at,age):
    return conn.execute(
        """
        SELECT normalized,observed,sequence FROM observation
        WHERE probe=? AND calibration=? AND observed BETWEEN ? AND ? AND arrived<=?
          AND quarantine IS NULL
        ORDER BY observed DESC,sequence DESC LIMIT 5
        """,
        (probe,version,max(0,at-age),at,at),
    ).fetchall()

def pending(conn,body,role):
    probe=fleet.sensor(conn,fleet.text(body,"probe"))
    threshold=fleet.integer(body,"after")
    rows=conn.execute(
        """
        SELECT sequence,observed,arrived,calibration,quarantine FROM observation
        WHERE probe=? AND sequence>? AND quarantine IS NOT NULL ORDER BY sequence LIMIT 100
        """,
        (probe["code"],threshold),
    )
    return {"probe":probe["code"],"issues":[dict(row) for row in rows]}

def timeline(conn,body,role):
    probe=fleet.sensor(conn,fleet.text(body,"probe"))
    start=fleet.integer(body,"start")
    end=fleet.integer(body,"through",start)
    rows=conn.execute(
        """
        SELECT sequence,observed,arrived,calibration,normalized,quarantine FROM observation
        WHERE probe=? AND observed>=? AND observed<=? AND arrived<=?
        ORDER BY observed,sequence LIMIT 100
        """,
        (probe["code"],start,end,end),
    )
    return {"probe":probe["code"],"observations":[dict(row) for row in rows]}


def rejected_by_reason(conn,body,role):
    area=fleet.lane(conn,fleet.text(body,"lane"))
    rows=conn.execute(
        """
        SELECT q.probe,q.quarantine,q.packets,q.first_time,q.last_time
        FROM observed_quarantine_summary q JOIN probe p ON p.code=q.probe
        WHERE p.lane=? ORDER BY q.first_time,q.probe,q.quarantine
        """,
        (area["code"],),
    )
    return {"lane":area["code"],"issues":[dict(row) for row in rows]}
