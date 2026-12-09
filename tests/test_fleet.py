"""冷藏线路与传感设备验证。"""
from domain import fleet, telemetry, contracts, projection, loadrisk
from tests.setup_case import Scenario


class FleetTests(Scenario):
    def test_lane_profile_propagates_probe_version_and_units(self):
        profile=fleet.route_profile(self.conn,{"lane":"CHILL-5"},"viewer")
        self.assertEqual(profile["lane"]["cargo"],"fresh tofu")
        self.assertEqual([p["code"] for p in profile["probes"]],["DR-1","TP-1","TP-2"])
        self.assertEqual(profile["probes"][1]["effective"],0)
        self.assertEqual(profile["probes"][1]["revision"],1)

    def test_calibration_history_remains_available(self):
        result=fleet.calibrate(self.conn,{"probe":"TP-1","expected":1,"offset_milli":350,"at":85,"record":"S-009"},"admin")
        self.assertEqual(result["revision"],2)
        trace=fleet.certifications(self.conn,{"probe":"TP-1"},"operator")
        self.assertEqual(trace["history"][1]["offset_milli"],350)
        self.assertEqual(trace["history"][0]["certificate"],"S-101")
        self.assertEqual(trace["active"],2)

    def test_forbids_offset_of_door_counter(self):
        body={"probe":"DR-1","expected":1,"offset_milli":20,"at":88,"record":"S-17"}
        self.assertEqual(self.rejects(fleet.calibrate,body,422),"nonzero_counter_offset")
        self.assertEqual(fleet.sensor(self.conn,"DR-1")["revision"],1)
        self.assertEqual(fleet.certifications(self.conn,{"probe":"DR-1"},"operator")["active"],1)

    def test_old_calibration_cannot_overwrite_current_sensor(self):
        query={"probe":"TP-2","expected":1,"offset_milli":100,"at":85,"record":"S-20"}
        fleet.calibrate(self.conn,query,"admin")
        self.assertEqual(self.rejects(fleet.calibrate,{**query,"at":89,"record":"S-21"},409),"probe_revision")
        self.assertEqual(fleet.sensor(self.conn,"TP-2")["revision"],2)
        self.assertEqual(fleet.calibration(self.conn,"TP-2",2)["effective"],85)

    def test_retired_probe_is_reported_but_not_used(self):
        result=fleet.retire(self.conn,{"probe":"TP-1","expected":1,"reason":"broken connector"},"admin")
        self.assertEqual(result["retired_reason"],"broken connector")
        self.assertEqual(result["enabled"],0)
        placed=projection.read(self.conn,self.data["sample"],"viewer")["features"]["temp_f"]
        self.assertEqual((placed["quality"],placed["source"]),("alternate","TP-2"))

    def test_retroactive_calibration_stays_out_of_history(self):
        payload={"probe":"TP-2","expected":1,"offset_milli":120,"at":0,"record":"PAST"}
        self.assertEqual(self.rejects(fleet.calibrate,payload,422),"retroactive_calibration")
        history=fleet.certifications(self.conn,{"probe":"TP-2"},"operator")
        self.assertEqual(len(history["history"]),1)
        self.assertEqual(history["history"][0]["effective"],0)

    def test_lane_alternates_report_remaining_temperatures(self):
        nav=fleet.lanes_by_cargo(self.conn,{"cargo":"fresh tofu"},"viewer")
        self.assertEqual(nav["lanes"][0]["live_temperature_probes"],2)
        fleet.retire(self.conn,{"probe":"TP-1","expected":1,"reason":"unplugged"},"admin")
        update=fleet.lanes_by_cargo(self.conn,{"cargo":"fresh tofu"},"viewer")
        self.assertEqual(update["lanes"][0]["live_temperature_probes"],1)
        self.assertEqual(update["lanes"][0]["max_c"],6)
