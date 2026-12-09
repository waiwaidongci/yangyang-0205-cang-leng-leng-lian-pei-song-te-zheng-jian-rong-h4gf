"""Cold-store equipment, route limits, and calibrated probe generations."""
from runtime.errors import BusinessError

METRICS={"temperature","door_count","humidity"}

def text(body,key,limit=100):
    value=body.get(key)
    if not isinstance(value,str) or not value.strip() or len(value.strip())>limit:
        raise BusinessError(f"Invalid {key}",400,code="invalid_field")
    return value.strip()

def integer(body,key,floor=0,ceiling=2**31-1):
    value=body.get(key)
    if type(value) is not int or not floor<=value<=ceiling:
        raise BusinessError(f"Invalid {key}",400,code="invalid_field")
    return value

def lane(conn,key):
    row=conn.execute("SELECT * FROM cold_lane WHERE code=?",(key,)).fetchone()
    if row is None:
        raise BusinessError("Unknown refrigeration route",404,code="unknown_lane")
    return row

def sensor(conn,key):
    row=conn.execute("SELECT * FROM probe WHERE code=?",(key,)).fetchone()
    if row is None:
        raise BusinessError("Sensor is not installed",404,code="unknown_probe")
    return row

def enroll_lane(conn,body,role):
    identifier=text(body,"lane")
    minimum=integer(body,"min_c",-60,35)
    maximum=integer(body,"max_c",minimum+1,40)
    conn.execute("INSERT INTO cold_lane(code,region,cargo,min_c,max_c) VALUES (?,?,?,?,?)",
                 (identifier,text(body,"region"),text(body,"cargo"),minimum,maximum))
    return dict(lane(conn,identifier))

def add_sensor(conn,body,role):
    assigned=lane(conn,text(body,"lane"))
    metric=text(body,"metric")
    if metric not in METRICS:
        raise BusinessError("Metric must be temperature, door count or humidity",422,code="unknown_metric")
    priority=integer(body,"priority",1,10)
    code=text(body,"probe")
    conn.execute("INSERT INTO probe(code,lane,metric,priority,mount) VALUES (?,?,?,?,?)",
                 (code,assigned["code"],metric,priority,text(body,"mount")))
    conn.execute("INSERT INTO calibration VALUES (?,1,0,0,?)",
                 (code,text(body,"record")))
    return dict(sensor(conn,code))

def calibrate(conn,body,role):
    source=sensor(conn,text(body,"probe"))
    revision=integer(body,"expected",1)
    if not source["enabled"] or source["revision"]!=revision:
        raise BusinessError("Probe no longer matches expected calibration",code="probe_revision")
    offset=integer(body,"offset_milli",-5000,5000)
    if source["metric"]=="door_count" and offset!=0:
        raise BusinessError("Discrete counters cannot be offset",422,code="nonzero_counter_offset")
    at=integer(body,"at")
    earlier=calibration(conn,source["code"],revision)
    if at<=earlier["effective"]:
        raise BusinessError("Replacement calibration must move forward in time",422,code="retroactive_calibration")
    conn.execute("INSERT INTO calibration VALUES (?,?,?,?,?)",
                 (source["code"],revision+1,offset,at,text(body,"record")))
    conn.execute("UPDATE probe SET revision=revision+1 WHERE code=?",(source["code"],))
    return dict(sensor(conn,source["code"]))

def calibration(conn,source,version):
    return conn.execute("SELECT * FROM calibration WHERE probe=? AND revision=?",(source,version)).fetchone()

def retire(conn,body,role):
    probe=sensor(conn,text(body,"probe"))
    if probe["revision"]!=integer(body,"expected",1) or not probe["enabled"]:
        raise BusinessError("Probe retirement needs its live version",code="probe_revision")
    conn.execute("UPDATE probe SET enabled=0,retired_reason=? WHERE code=?",
                 (text(body,"reason"),probe["code"]))
    return dict(sensor(conn,probe["code"]))

def route_profile(conn,body,role):
    area=lane(conn,text(body,"lane"))
    stream=conn.execute(
        """
        SELECT p.code,p.metric,p.priority,p.mount,p.enabled,p.revision,c.effective
        FROM probe p JOIN calibration c ON c.probe=p.code AND c.revision=p.revision
        WHERE p.lane=? ORDER BY p.metric,p.priority,p.code
        """,
        (area["code"],),
    )
    return {"lane":dict(area),"probes":[dict(row) for row in stream]}

def certifications(conn,body,role):
    probe=sensor(conn,text(body,"probe"))
    rows=conn.execute(
        "SELECT revision,effective,offset_milli,certificate FROM calibration WHERE probe=? ORDER BY revision",
        (probe["code"],),
    )
    return {"probe":probe["code"],"active":probe["revision"],"history":[dict(row) for row in rows]}


def lanes_by_cargo(conn,body,role):
    cargo=text(body,"cargo")
    rows=conn.execute(
        """
        SELECT l.code,l.region,l.min_c,l.max_c,
               sum(CASE WHEN p.metric='temperature' AND p.enabled=1 THEN 1 ELSE 0 END) AS live_temperature_probes
        FROM cold_lane l LEFT JOIN probe p ON p.lane=l.code
        WHERE l.cargo=? GROUP BY l.code ORDER BY l.region,l.code
        """,
        (cargo,),
    )
    return {"cargo":cargo,"lanes":[dict(row) for row in rows]}
