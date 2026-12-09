"""载入现场样例并在独立数据库重放业务。"""
import json
from pathlib import Path

from domain import fleet, telemetry, contracts, projection, loadrisk
from runtime import dispatch
from runtime.errors import BusinessError

DATA = Path(__file__).resolve().parents[1] / "fixtures" / "coldlane.json"

def samples():
    return json.loads(DATA.read_text(encoding="utf-8"))


def install(conn,spec,note):
    draft=contracts.draft(conn,{"note":note},"operator")
    for feature in spec:
        contracts.field(conn,{**feature,"contract":draft["id"]},"operator")
    return contracts.publish(conn,{"contract":draft["id"],"signer":"loading-lead"},"admin")

def seed(conn):
    if contracts.live(conn):
        return {"lane":"CHILL-5","first_contract":1}
    sample=samples()
    fleet.enroll_lane(conn,sample["lane"],"admin")
    for sensor in sample["probes"]:
        fleet.add_sensor(conn,sensor,"operator")
    for packet in sample["packets"]:
        telemetry.received(conn,packet,"operator")
    install(conn,sample["fields"],"Legacy dispatch display")
    return {"lane":"CHILL-5","first_contract":1}

def demo(conn):
    sample=samples()
    legacy=projection.read(conn,sample["sample"],"viewer")
    opened=loadrisk.issue(conn,{**sample["sample"],"reference":"LOAD-203"},"operator")
    issue=telemetry.received(conn,sample["bad"],"operator")
    edition=install(conn,sample["modern"],"Absolute temperatures for the yard")
    current=projection.read(conn,{"lane":"CHILL-5","at":87},"viewer")
    modern=loadrisk.issue(conn,{"lane":"CHILL-5","at":87,"reference":"LOAD-204"},"operator")
    return {"legacy":legacy,"advice":opened,"quarantine":issue,"active":edition["id"],
            "degraded_projection":current,"new_advice":modern}
