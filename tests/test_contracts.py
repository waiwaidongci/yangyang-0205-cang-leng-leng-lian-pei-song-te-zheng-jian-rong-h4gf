"""特征版本兼容契约验证。"""
from domain import fleet, telemetry, contracts, projection, loadrisk
from tests.setup_case import Scenario


class ContractsTests(Scenario):
    def test_published_contracts_offer_old_and_new_clients_different_units(self):
        from domain.seed import install
        active=install(self.conn,self.data["modern"],"warehouse terminal")
        self.assertEqual(active["parent"],1)
        legacy=contracts.inspect(self.conn,{"contract":1},"viewer")
        recent=contracts.inspect(self.conn,{},"viewer")
        self.assertEqual(legacy["latest"],2)
        self.assertEqual({f["alias"] for f in legacy["fields"]},{"temp_f","door_events"})
        self.assertEqual({f["alias"] for f in recent["fields"]},{"cold_c","door_count","humidity_pct"})

    def test_unknown_feature_unit_is_refused(self):
        draft=contracts.draft(self.conn,{"note":"bad field definition"},"operator")
        body={"contract":draft["id"],"metric":"temperature","alias":"temperature","unit":"litres","max_age":15}
        self.assertEqual(self.rejects(contracts.field,body,422),"feature_unit")
        self.assertEqual(contracts.fields(self.conn,draft["id"]),[])

    def test_cannot_default_temperature_in_signed_loading_contract(self):
        draft=contracts.draft(self.conn,{"note":"wrong default"},"operator")
        for field in self.data["fields"]:
            proposed={**field,"contract":draft["id"]}
            if field["metric"]=="temperature":
                proposed["fallback"]=6
            contracts.field(self.conn,proposed,"operator")
        response=self.rejects(contracts.publish,{"contract":draft["id"],"signer":"lead"},422)
        self.assertEqual(response,"temperature_default")
        self.assertEqual(contracts.live(self.conn)["id"],1)

    def test_older_contract_requests_never_read_unsigned_draft(self):
        draft=contracts.draft(self.conn,{"note":"separate test"},"operator")
        self.assertEqual(self.rejects(contracts.inspect,{"contract":draft["id"]},422),"draft_contract")
        self.assertEqual(contracts.inspect(self.conn,{},"viewer")["contract"],1)
        self.assertEqual(contracts.get(self.conn,draft["id"])["parent"],1)

    def test_ambiguous_parent_signing_is_denied(self):
        specs=self.data["fields"]
        drafts=[contracts.draft(self.conn,{"note":note},"operator") for note in ("a","b")]
        for draft in drafts:
            for field in specs:
                contracts.field(self.conn,{**field,"contract":draft["id"]},"operator")
        contracts.publish(self.conn,{"contract":drafts[0]["id"],"signer":"lead"},"admin")
        self.assertEqual(self.rejects(contracts.publish,{"contract":drafts[1]["id"],"signer":"other"},409),"contract_changed")
        self.assertEqual(contracts.live(self.conn)["id"],drafts[0]["id"])

    def test_rejects_partial_or_unbounded_door_defaults(self):
        draft=contracts.draft(self.conn,{"note":"bad defaults"},"operator")
        bad={**self.data["fields"][1],"contract":draft["id"],"fallback":1.25}
        self.assertEqual(self.rejects(contracts.field,bad,422),"invalid_fallback")
        self.assertEqual(self.rejects(contracts.field,{**bad,"fallback":501},422),"invalid_fallback")
        self.assertEqual(contracts.fields(self.conn,draft["id"]),[])

    def test_contract_change_review_distinguishes_added_field_from_renames(self):
        from domain.seed import install
        install(self.conn,self.data["modern"],"layout")
        report=contracts.diff(self.conn,{"old":1,"new":2},"viewer")
        self.assertEqual(report["introduced"],["humidity"])
        self.assertEqual(report["removed"],[])
        temp=next(entry for entry in report["changed"] if entry["metric"]=="temperature")
        self.assertEqual(temp["edits"]["unit"],{"old":"F","new":"C"})
        self.assertEqual(temp["edits"]["alias"],{"old":"temp_f","new":"cold_c"})
