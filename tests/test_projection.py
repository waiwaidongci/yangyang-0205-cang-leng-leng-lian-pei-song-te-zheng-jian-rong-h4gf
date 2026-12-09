"""在线特征与来源退化验证。"""
from domain import fleet, telemetry, contracts, projection, loadrisk
from tests.setup_case import Scenario


class ProjectionTests(Scenario):
    def test_temperature_window_is_median_with_explicit_contributors(self):
        result=projection.read(self.conn,self.data["sample"],"viewer")
        feature=result["features"]["temp_f"]
        self.assertEqual(feature["normalized"],4.5)
        self.assertEqual(feature["value"],40.1)
        self.assertEqual(feature["contributors"],[2,1])
        self.assertEqual(feature["quality"],"measured")
        self.assertEqual(len(result["signature"]),64)

    def test_dirty_primary_reaches_backup_not_stale_success(self):
        telemetry.received(self.conn,self.data["bad"],"operator")
        result=projection.read(self.conn,{"lane":"CHILL-5","at":86},"viewer")
        value=result["features"]["temp_f"]
        self.assertEqual(value["source"],"TP-2")
        self.assertEqual(value["quality"],"alternate")
        self.assertEqual(value["suppressed"],[{"probe":"TP-1","reason":"unit_mismatch"}])
        self.assertNotEqual(value["normalized"],4.5)

    def test_stale_inputs_distinguish_unknown_and_contract_default(self):
        report=projection.read(self.conn,{"lane":"CHILL-5","at":120},"viewer")
        self.assertEqual(report["features"]["temp_f"]["quality"],"missing")
        self.assertIsNone(report["features"]["temp_f"]["value"])
        self.assertEqual(report["features"]["door_events"]["quality"],"substitute")
        self.assertEqual(report["features"]["door_events"]["value"],6)
        self.assertEqual(projection.missing_report(self.conn,{"lane":"CHILL-5","at":120},"viewer")["available"],0)

    def test_change_in_units_shows_value_and_source_separately(self):
        from domain.seed import install
        install(self.conn,self.data["modern"],"v2")
        result=projection.compare(self.conn,{"lane":"CHILL-5","at":84,"old":1,"new":2},"viewer")
        temp=result["changed"]["temperature"]
        self.assertEqual(temp["previous"]["result"]["value"],40.1)
        self.assertEqual(temp["current"]["result"]["value"],4.5)
        self.assertEqual(temp["current"]["result"]["source"],"TP-1")
        self.assertIsNone(result["changed"]["humidity"]["previous"])

    def test_calibration_revision_fences_old_packet(self):
        fleet.calibrate(self.conn,{"probe":"TP-1","expected":1,"offset_milli":350,"at":85,"record":"CERT2"},"admin")
        frame=projection.read(self.conn,{"lane":"CHILL-5","at":87},"viewer")
        temp=frame["features"]["temp_f"]
        self.assertEqual(temp["source"],"TP-2")
        self.assertEqual(temp["suppressed"][0]["reason"],"calibration_superseded")
        self.assertEqual(temp["calibration"],1)

    def test_newer_as_of_time_cannot_reveal_future_arrival(self):
        packet={**self.data["bad"],"arrived":91}
        telemetry.received(self.conn,packet,"operator")
        earlier=projection.read(self.conn,{"lane":"CHILL-5","at":88},"viewer")
        later=projection.read(self.conn,{"lane":"CHILL-5","at":92},"viewer")
        self.assertEqual(earlier["features"]["temp_f"]["source"],"TP-1")
        self.assertEqual(later["features"]["temp_f"]["source"],"TP-2")
        self.assertNotEqual(earlier["signature"],later["signature"])

    def test_operator_trace_explains_order_of_fallback(self):
        telemetry.received(self.conn,self.data["bad"],"operator")
        report=projection.freshness_explanation(
            self.conn,{"lane":"CHILL-5","at":86,"metric":"temperature"},"viewer")
        self.assertEqual(report["max_age"],15)
        self.assertEqual([row["in_scope"] for row in report["probes"]],[False,True])
        self.assertEqual(report["probes"][0]["reason"],"unit_mismatch")
        self.assertEqual(report["selected"]["source"],"TP-2")
        self.assertEqual(report["selected"]["contributors"],[1])

    def test_alternate_lane_transfer_continues_to_require_measurement(self):
        fleet.enroll_lane(self.conn,{**self.data["lane"],"lane":"CHILL-7"},"admin")
        request={"lane":"CHILL-5","alternate":"CHILL-7","at":84}
        report=projection.transfer_check(self.conn,request,"operator")
        self.assertEqual(report["contract"],1)
        self.assertTrue(report["options"][0]["inside_original_limits"])
        self.assertFalse(report["options"][1]["inside_original_limits"])
        self.assertEqual(report["options"][1]["quality"],"missing")
