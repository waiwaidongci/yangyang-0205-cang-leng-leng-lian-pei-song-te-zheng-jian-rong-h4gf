"""Maintain field aliases, units, and ageing rules for client contracts."""
import math

from domain import fleet,telemetry
from runtime.errors import BusinessError

def get(conn,key):
    item=conn.execute("SELECT * FROM contract WHERE id=?",(key,)).fetchone()
    if item is None:
        raise BusinessError("No feature contract at requested revision",404,code="unknown_contract")
    return item

def live(conn):
    return conn.execute("SELECT c.* FROM contract c JOIN latest_contract a ON a.contract=c.id").fetchone()

def draft(conn,body,role):
    note=fleet.text(body,"note")
    parent=live(conn)
    identity=conn.execute("INSERT INTO contract(parent,note) VALUES (?,?)",
                          (parent["id"] if parent else None,note)).lastrowid
    return dict(get(conn,identity))

def field(conn,body,role):
    edition=get(conn,fleet.integer(body,"contract",1))
    if edition["signed_by"]:
        raise BusinessError("Published field contract is immutable",code="finished_contract")
    metric=fleet.text(body,"metric")
    unit=fleet.text(body,"unit")
    if metric not in fleet.METRICS or unit not in telemetry.UNITS[metric]:
        raise BusinessError("Feature unit incompatible with metric",422,code="feature_unit")
    age=fleet.integer(body,"max_age",1,720)
    fallback=body.get("fallback")
    if fallback is not None:
        if type(fallback) not in (int,float) or abs(fallback)>10**6 or not math.isfinite(fallback):
            raise BusinessError("Fallback must be a native measurement",422,code="invalid_fallback")
        low,high=telemetry.BOUNDS[metric]
        if not low<=fallback<=high or (metric=="door_count" and int(fallback)!=fallback):
            raise BusinessError("Fallback is outside calibrated range",422,code="invalid_fallback")
    name=fleet.text(body,"alias")
    conn.execute(
        """
        INSERT INTO feature_field VALUES (?,?,?,?,?,?)
        ON CONFLICT(contract,metric) DO UPDATE SET alias=excluded.alias,unit=excluded.unit,
             max_age=excluded.max_age,fallback=excluded.fallback
        """,
        (edition["id"],metric,name,unit,age,fallback),
    )
    return {"contract":edition["id"],"metric":metric,"alias":name,"unit":unit,"max_age":age,"fallback":fallback}

def fields(conn,edition):
    return conn.execute(
        "SELECT metric,alias,unit,max_age,fallback FROM feature_field WHERE contract=? ORDER BY metric",(edition,),
    ).fetchall()

def publish(conn,body,role):
    edition=get(conn,fleet.integer(body,"contract",1))
    old=live(conn)
    if edition["signed_by"] or edition["parent"]!=(old["id"] if old else None):
        raise BusinessError("Draft predecessor changed",code="contract_changed")
    specs={row["metric"]:row for row in fields(conn,edition["id"])}
    if "temperature" not in specs or "door_count" not in specs:
        raise BusinessError("Temperature and door counters are required",422,code="insufficient_features")
    if specs["temperature"]["fallback"] is not None:
        raise BusinessError("Temperature visibility cannot be fabricated for loading",422,code="temperature_default")
    conn.execute("UPDATE contract SET signed_by=? WHERE id=?",(fleet.text(body,"signer"),edition["id"]))
    conn.execute("INSERT INTO latest_contract VALUES (1,?) ON CONFLICT(slot) DO UPDATE SET contract=excluded.contract",
                 (edition["id"],))
    return dict(get(conn,edition["id"]))

def choose(conn,body):
    if body.get("contract") is None:
        chosen=live(conn)
        if chosen is None:
            raise BusinessError("No feature contract has been signed",503,code="contract_unavailable")
    else:
        chosen=get(conn,fleet.integer(body,"contract",1))
    if not chosen["signed_by"]:
        raise BusinessError("Client may only request a signed feature contract",422,code="draft_contract")
    return chosen

def inspect(conn,body,role):
    contract=choose(conn,body)
    current=live(conn)
    return {"contract":contract["id"],"latest":current["id"],"parent":contract["parent"],
            "fields":[dict(row) for row in fields(conn,contract["id"])]}

def in_display_units(value,unit):
    if unit=="F":
        return round(value*9/5+32,4)
    if unit=="K":
        return round(value+273.15,4)
    if unit=="ratio":
        return round(value/100,4)
    return value


def diff(conn,body,role):
    old=choose(conn,{"contract":fleet.integer(body,"old",1)})
    new=choose(conn,{"contract":fleet.integer(body,"new",1)})
    before={row["metric"]:dict(row) for row in fields(conn,old["id"])}
    after={row["metric"]:dict(row) for row in fields(conn,new["id"])}
    changed=[]
    for metric in sorted(before.keys() & after.keys()):
        prior,current=before[metric],after[metric]
        edits={key:{"old":prior[key],"new":current[key]} for key in current if prior[key]!=current[key]}
        if edits:
            changed.append({"metric":metric,"edits":edits})
    return {"old":old["id"],"new":new["id"],"introduced":sorted(after.keys()-before.keys()),
            "removed":sorted(before.keys()-after.keys()),"changed":changed}
