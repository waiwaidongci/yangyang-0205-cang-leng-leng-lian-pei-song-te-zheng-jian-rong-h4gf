"""时点观测和数据隔离验证。"""
from domain import fleet, telemetry, contracts, projection, loadrisk
from tests.setup_case import Scenario


class TelemetryTests(Scenario):
    def test_heterogeneous_units_converge_to_canonical_measurements(self):
        self.assertEqual(telemetry.standardize("temperature",39.2,"F"),(4.0,None))
        self.assertEqual(telemetry.standardize("temperature",277.15,"K"),(4.0,None))
        self.assertEqual(telemetry.standardize("humidity",0.66,"ratio"),(66.0,None))
        self.assertEqual(telemetry.standardize("door_count",2.5,"count"),(None,"fractional_counter"))

    def test_invalid_sensor_unit_is_quarantined_and_preserves_reference(self):
        packet=telemetry.received(self.conn,self.data["bad"],"operator")
        self.assertEqual(packet["quarantine"],"unit_mismatch")
        self.assertIsNone(packet["normalized"])
        inbox=telemetry.pending(self.conn,{"probe":"TP-1","after":2},"operator")
        self.assertEqual(inbox["issues"][0]["sequence"],3)

    def test_same_sequence_different_reading_is_rejected(self):
        request=self.data["packets"][0]
        existing=telemetry.received(self.conn,request,"operator")
        self.assertEqual(existing["normalized"],4)
        wrong={**request,"reading":45}
        self.assertEqual(self.rejects(telemetry.received,wrong,409),"probe_sequence_conflict")
        self.assertEqual(telemetry.received(self.conn,request,"operator")["checksum"],existing["checksum"])

    def test_future_arrival_never_leaks_into_point_in_time_feature(self):
        delayed={**self.data["packets"][0],"sequence":9,"observed":80,"arrived":100}
        telemetry.received(self.conn,delayed,"operator")
        item=telemetry.latest(self.conn,"TP-1",81)
        self.assertEqual(item["sequence"],1)
        report=telemetry.timeline(self.conn,{"probe":"TP-1","start":80,"through":86},"operator")
        self.assertEqual([r["sequence"] for r in report["observations"]],[2])

    def test_unknown_calibration_can_be_quarantined_without_foreign_key_trap(self):
        contaminated={**self.data["bad"],"calibration":19,"unit":"C"}
        packet=telemetry.received(self.conn,contaminated,"operator")
        self.assertEqual(packet["quarantine"],"calibration_mismatch")
        self.assertEqual(packet["sequence"],3)
        self.assertEqual(telemetry.latest(self.conn,"TP-1",85)["calibration"],19)

    def test_offset_applies_to_current_calibration_only(self):
        fleet.calibrate(self.conn,{"probe":"TP-1","expected":1,"offset_milli":500,"at":84,"record":"NEW"},"admin")
        packet=telemetry.received(self.conn,{**self.data["bad"],"calibration":2,"unit":"C"},"operator")
        self.assertIsNone(packet["quarantine"])
        self.assertEqual(packet["normalized"],4.5)
        readings=telemetry.window(self.conn,"TP-1",2,86,50)
        self.assertEqual([row["sequence"] for row in readings],[3])

    def test_arrival_before_sample_is_distinct_from_bad_units(self):
        request={**self.data["bad"],"unit":"C","arrived":80}
        stored=telemetry.received(self.conn,request,"operator")
        self.assertEqual(stored["quarantine"],"arrival_precedes_observation")
        self.assertIsNone(stored["normalized"])
        self.assertEqual(telemetry.latest(self.conn,"TP-1",85)["sequence"],3)

    def test_quarantine_reason_aggregate_is_lane_scoped(self):
        telemetry.received(self.conn,self.data["bad"],"operator")
        wrong={**self.data["bad"],"sequence":4,"observed":86,"arrived":88}
        telemetry.received(self.conn,wrong,"operator")
        report=telemetry.rejected_by_reason(self.conn,{"lane":"CHILL-5"},"operator")
        self.assertEqual(report["issues"],[{"probe":"TP-1","quarantine":"unit_mismatch",
                                             "packets":2,"first_time":85,"last_time":88}])
