"""Project a signed feature schema over the current sensor history."""
from hashlib import sha256
import json
from statistics import median

from domain import contracts,fleet,telemetry
from runtime.errors import BusinessError

def sources(conn,lane,metric):
    return conn.execute("SELECT * FROM probe WHERE lane=? AND metric=? ORDER BY priority,code",
                        (lane,metric)).fetchall()

def evaluate(conn,probe,field,at):
    if not probe["enabled"]:
        return None,"retired_probe"
    last=telemetry.latest(conn,probe["code"],at)
    if last is None:
        return None,"no_reading"
    if last["quarantine"]:
        return None,last["quarantine"]
    if last["calibration"]!=probe["revision"]:
        return None,"calibration_superseded"
    if at-last["observed"]>field["max_age"]:
        return None,"stale_reading"
    values=telemetry.window(conn,probe["code"],probe["revision"],at,field["max_age"])
    if not values:
        return None,"no_calibrated_window"
    central=last["normalized"] if field["metric"]=="door_count" else median(r["normalized"] for r in values)
    return {"normalized":central,"last_normalized":last["normalized"],"observed":last["observed"],"source":probe["code"],
            "calibration":probe["revision"],"contributors":[r["sequence"] for r in values]},None

def outcome(conn,area,field,at):
    traces=[]
    for probe in sources(conn,area["code"],field["metric"]):
        chosen,reason=evaluate(conn,probe,field,at)
        if reason:
            traces.append({"probe":probe["code"],"reason":reason})
        else:
            return {**chosen,"quality":"alternate" if traces else "measured","suppressed":traces}
    fallback=field["fallback"]
    return {"normalized":fallback,"observed":None,"source":None,"calibration":None,"contributors":[],
            "quality":"substitute" if fallback is not None else "missing",
            "suppressed":traces if traces else [{"probe":None,"reason":"metric_not_installed"}]}

def feature_frame(conn,area,edition,at):
    features={}
    internal={}
    for field in contracts.fields(conn,edition):
        item=outcome(conn,area,field,at)
        native=item["normalized"]
        output=contracts.in_display_units(native,field["unit"]) if native is not None else None
        display={**item,"value":output,"unit":field["unit"],"metric":field["metric"]}
        features[field["alias"]]=display
        internal[field["metric"]]=item
    encoded=json.dumps(internal,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    return features,internal,sha256(encoded.encode()).hexdigest()

def read(conn,body,role):
    area=fleet.lane(conn,fleet.text(body,"lane"))
    at=fleet.integer(body,"at")
    contract=contracts.choose(conn,body)
    fields,_,signature=feature_frame(conn,area,contract["id"],at)
    return {"lane":area["code"],"client_contract":contract["id"],"latest_contract":contracts.live(conn)["id"],
            "at":at,"signature":signature,"features":fields}

def compare(conn,body,role):
    area=fleet.lane(conn,fleet.text(body,"lane"))
    at=fleet.integer(body,"at")
    old=contracts.choose(conn,{"contract":fleet.integer(body,"old",1)})
    new=contracts.choose(conn,{"contract":fleet.integer(body,"new",1)})
    a,_,_=feature_frame(conn,area,old["id"],at)
    b,_,_=feature_frame(conn,area,new["id"],at)
    before={item["metric"]:{"alias":key,"result":item} for key,item in a.items()}
    after={item["metric"]:{"alias":key,"result":item} for key,item in b.items()}
    changed={metric:{"previous":before.get(metric),"current":after.get(metric)}
             for metric in sorted(before.keys() | after.keys()) if before.get(metric)!=after.get(metric)}
    return {"lane":area["code"],"old":old["id"],"new":new["id"],"changed":changed}

def missing_report(conn,body,role):
    frame=read(conn,body,role)
    counts={"measured":0,"alternate":0,"substitute":0,"missing":0}
    for item in frame["features"].values():
        counts[item["quality"]]+=1
    return {"lane":frame["lane"],"contract":frame["client_contract"],"counts":counts,
            "available":counts["measured"]+counts["alternate"]}


def freshness_explanation(conn,body,role):
    area=fleet.lane(conn,fleet.text(body,"lane"))
    at=fleet.integer(body,"at")
    contract=contracts.choose(conn,body)
    metric=fleet.text(body,"metric")
    field=next((item for item in contracts.fields(conn,contract["id"]) if item["metric"]==metric),None)
    if field is None:
        raise BusinessError("Field is absent from this client version",404,code="metric_not_projected")
    trace=[]
    for probe in sources(conn,area["code"],metric):
        measured,problem=evaluate(conn,probe,field,at)
        packet=telemetry.latest(conn,probe["code"],at)
        trace.append({"probe":probe["code"],"current_revision":probe["revision"],
                      "observed":packet["observed"] if packet else None,
                      "in_scope":measured is not None,"reason":problem})
    return {"lane":area["code"],"contract":contract["id"],"metric":metric,"max_age":field["max_age"],
            "probes":trace,"selected":outcome(conn,area,field,at)}


def transfer_check(conn,body,role):
    lane=fleet.lane(conn,fleet.text(body,"lane"))
    alternate=fleet.lane(conn,fleet.text(body,"alternate"))
    if lane["cargo"]!=alternate["cargo"]:
        raise BusinessError("Alternate line is not approved for this cargo",422,code="cargo_mismatch")
    at=fleet.integer(body,"at")
    contract=contracts.choose(conn,body)
    values=[]
    for area in (lane,alternate):
        _,internal,digest=feature_frame(conn,area,contract["id"],at)
        temp=internal["temperature"]
        observed=temp.get("last_normalized")
        feasible=observed is not None and lane["min_c"]<=observed<=lane["max_c"]
        values.append({"lane":area["code"],"quality":temp["quality"],"temperature_c":observed,
                       "inside_original_limits":feasible,"signal_digest":digest})
    return {"contract":contract["id"],"cargo":lane["cargo"],"options":values}
