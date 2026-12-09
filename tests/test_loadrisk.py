"""装车风险与复核记录验证。"""
from domain import fleet, telemetry, contracts, projection, loadrisk
from tests.setup_case import Scenario


class LoadriskTests(Scenario):
    def test_clean_loading_confirmation_preserves_projection_digest(self):
        body={**self.data["sample"],"reference":"JOB-9"}
        estimate=loadrisk.issue(self.conn,body,"operator")
        self.assertEqual(estimate["risk"],"clear")
        ticket=loadrisk.confirm(self.conn,{"reference":"JOB-9","at":85,"loader":"fang"},"admin")
        self.assertEqual(ticket["signed_by"],"fang")
        self.assertEqual(ticket["digest"],estimate["digest"])
        self.assertEqual(ticket["contract"],1)

    def test_requires_fresh_advice_after_contract_release(self):
        from domain.seed import install
        loadrisk.issue(self.conn,{**self.data["sample"],"reference":"JOB-9"},"operator")
        install(self.conn,self.data["modern"],"v2")
        self.assertEqual(self.rejects(loadrisk.confirm,{"reference":"JOB-9","at":85,"loader":"fang"},409),"contract_changed")
        self.assertIsNone(loadrisk.inspect(self.conn,{"reference":"JOB-9"},"operator")["signed_by"])

    def test_source_degradation_rejects_old_advice(self):
        old=loadrisk.issue(self.conn,{**self.data["sample"],"reference":"JOB-9"},"operator")
        telemetry.received(self.conn,self.data["bad"],"operator")
        self.assertEqual(self.rejects(loadrisk.confirm,{"reference":"JOB-9","at":87,"loader":"fang"},409),"features_changed")
        missed=loadrisk.inspect(self.conn,{"reference":"JOB-9"},"operator")
        self.assertEqual(missed["digest"],old["digest"])
        self.assertIsNone(missed["signed_at"])

    def test_alternate_source_requires_independent_clearance(self):
        telemetry.received(self.conn,self.data["bad"],"operator")
        request={"lane":"CHILL-5","at":86,"reference":"JOB-10"}
        value=loadrisk.issue(self.conn,request,"operator")
        self.assertEqual(value["risk"],"review")
        event={"reference":"JOB-10","at":87,"loader":"fang"}
        self.assertEqual(self.rejects(loadrisk.confirm,event,409),"supervisor_required")
        self.assertEqual(self.rejects(loadrisk.confirm,{**event,"overseen_by":"fang"},409),"self_review")
        signed=loadrisk.confirm(self.conn,{**event,"overseen_by":"lu"},"admin")
        self.assertEqual(signed["overseen_by"],"lu")

    def test_missing_temperature_blocks_even_when_counter_has_fallback(self):
        value=loadrisk.issue(self.conn,{"lane":"CHILL-5","at":110,"reference":"JOB-1"},"operator")
        self.assertEqual(value["risk"],"hold")
        self.assertEqual(value["notes"],["temperature_unknown"])
        self.assertEqual(value["features"]["door_events"]["quality"],"substitute")
        self.assertEqual(self.rejects(loadrisk.confirm,{"reference":"JOB-1","at":111,"loader":"lu"},409),
                         "temperature_unknown")

    def test_loading_register_and_explanation_retain_calibration_evidence(self):
        estimate=loadrisk.issue(self.conn,{**self.data["sample"],"reference":"JOB-9"},"operator")
        entry=loadrisk.explain(self.conn,{"reference":"JOB-9"},"operator")
        self.assertEqual(entry["sources"]["temp_f"]["contributors"],[2,1])
        self.assertEqual(entry["sources"]["temp_f"]["calibration"],1)
        self.assertEqual(entry["digest"],estimate["digest"])
        register=loadrisk.register(self.conn,{"lane":"CHILL-5","from":84,"through":84},"operator")
        self.assertEqual([entry["reference"] for entry in register["checks"]],["JOB-9"])
        self.assertEqual(register["checks"][0]["risk"],"clear")

    def test_a_short_temperature_spike_cannot_hide_behind_the_median(self):
        packets={**self.data["bad"],"unit":"C","reading":14}
        telemetry.received(self.conn,packets,"operator")
        risk=loadrisk.issue(self.conn,{"lane":"CHILL-5","reference":"M-1","at":86},"operator")
        self.assertEqual(risk["features"]["temp_f"]["normalized"],5)
        self.assertEqual(risk["features"]["temp_f"]["last_normalized"],14)
        self.assertEqual(risk["risk"],"hold")
        self.assertEqual(risk["notes"],["outside_cargo_limits"])
        items=loadrisk.pending_review(self.conn,{"lane":"CHILL-5"},"operator")
        self.assertEqual(items["entries"][0]["reference"],"M-1")
        self.assertTrue(items["entries"][0]["contract_current"])
