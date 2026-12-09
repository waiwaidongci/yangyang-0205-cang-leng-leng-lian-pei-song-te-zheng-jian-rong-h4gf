"""Issue a loading decision only from reproducible feature evidence."""
import json

from domain import contracts,fleet,projection
from runtime.errors import BusinessError

def decide(area,features):
    temperature=features.get("temperature")
    sensor=temperature["normalized"] if temperature else None
    if sensor is None:
        return "hold",["temperature_unknown"]
    latest=temperature.get("last_normalized",sensor)
    if not (area["min_c"]<=sensor<=area["max_c"] and area["min_c"]<=latest<=area["max_c"]):
        return "hold",["outside_cargo_limits"]
    door=features.get("door_count")
    if door is None or door["normalized"] is None:
        return "hold",["door_counter_unknown"]
    if door["normalized"]>9:
        return "hold",["door_opening_exposure"]
    warnings=[]
    if temperature["quality"]=="alternate":
        warnings.append("secondary_temperature_source")
    if door["quality"]=="substitute":
        warnings.append("door_count_defaulted")
    if door["normalized"]>5:
        warnings.append("frequent_door_opening")
    return ("review" if warnings else "clear"),warnings

def inspect_row(conn,reference):
    stored=conn.execute("SELECT * FROM loading_advice WHERE reference=?",(reference,)).fetchone()
    if stored is None:
        raise BusinessError("Unknown loading reference",404,code="unknown_loading")
    return stored

def issue(conn,body,role):
    area=fleet.lane(conn,fleet.text(body,"lane"))
    at=fleet.integer(body,"at")
    edition=contracts.choose(conn,body)
    ref=fleet.text(body,"reference")
    fields,internal,digest=projection.feature_frame(conn,area,edition["id"],at)
    decision,notes=decide(area,internal)
    conn.execute(
        """
        INSERT INTO loading_advice(reference,lane,contract,observed_at,risk,notes,digest,features)
        VALUES (?,?,?,?,?,?,?,?)
        """,
        (ref,area["code"],edition["id"],at,decision,json.dumps(notes),digest,json.dumps(fields)),
    )
    return inspect(conn,{"reference":ref},role)

def inspect(conn,body,role):
    result=dict(inspect_row(conn,fleet.text(body,"reference")))
    result["notes"]=json.loads(result["notes"])
    result["features"]=json.loads(result["features"])
    return result

def confirm(conn,body,role):
    ref=fleet.text(body,"reference")
    item=inspect_row(conn,ref)
    now=fleet.integer(body,"at")
    if now<item["observed_at"] or now-item["observed_at"]>30:
        raise BusinessError("Loading advice must be retrieved again",409,code="review_elapsed")
    if item["risk"]=="hold":
        raise BusinessError("Loading hold requires fresh advice",409,code=json.loads(item["notes"])[0])
    if item["signed_by"]:
        raise BusinessError("Loading was already confirmed",409,code="signed_loading")
    latest=contracts.live(conn)
    if latest["id"]!=item["contract"]:
        raise BusinessError("Loading advice must use current feature contract",409,code="contract_changed")
    area=fleet.lane(conn,item["lane"])
    _,internal,digest=projection.feature_frame(conn,area,latest["id"],now)
    decision,notes=decide(area,internal)
    if decision=="hold":
        raise BusinessError("New measurements prevent loading",409,code=notes[0])
    if digest!=item["digest"]:
        raise BusinessError("Sensor evidence changed since advice",409,code="features_changed")
    if decision=="review" and not str(body.get("overseen_by","")).strip():
        raise BusinessError("Degraded advice requires second-party review",409,code="supervisor_required")
    loader=fleet.text(body,"loader")
    supervisor=fleet.text(body,"overseen_by") if decision=="review" else None
    if supervisor==loader:
        raise BusinessError("Second-party review must be independent",409,code="self_review")
    conn.execute("UPDATE loading_advice SET signed_by=?,signed_at=?,overseen_by=? WHERE reference=?",
                 (loader,now,supervisor if decision=="review" else None,ref))
    return inspect(conn,{"reference":ref},role)

def register(conn,body,role):
    area=fleet.lane(conn,fleet.text(body,"lane"))
    start=fleet.integer(body,"from")
    end=fleet.integer(body,"through",start)
    rows=conn.execute(
        """
        SELECT reference,contract,observed_at,risk,signed_at,signed_by
        FROM loading_advice WHERE lane=? AND observed_at BETWEEN ? AND ? ORDER BY observed_at,reference
        """,
        (area["code"],start,end),
    )
    return {"lane":area["code"],"checks":[dict(row) for row in rows]}

def explain(conn,body,role):
    advice=inspect(conn,body,role)
    sources={name:{"source":field["source"],"calibration":field["calibration"],
                   "quality":field["quality"],"contributors":field["contributors"]}
             for name,field in advice["features"].items()}
    return {"reference":advice["reference"],"contract":advice["contract"],"digest":advice["digest"],
            "risk":advice["risk"],"reasons":advice["notes"],"sources":sources}


def pending_review(conn,body,role):
    area=fleet.lane(conn,fleet.text(body,"lane"))
    latest=contracts.live(conn)
    records=conn.execute(
        """
        SELECT reference,contract,risk,observed_at,digest FROM pending_load_checks
        WHERE lane=? ORDER BY observed_at,reference
        """,
        (area["code"],),
    )
    return {"lane":area["code"],"live_contract":latest["id"],
            "entries":[{**dict(row),"contract_current":row["contract"]==latest["id"]} for row in records]}


# 仓口复核装车建议队列（domain.gate）的透明兼容入口：
# 无论新测试从 domain.gate 还是本模块取队列函数，都落到同一套实现。
def __getattr__(name):
    from domain import gate
    if hasattr(gate, name):
        return getattr(gate, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
