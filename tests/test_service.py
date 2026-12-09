"""Run real CLI commands, HTTP requests, and SQLite transactions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Thread
import unittest
from unittest.mock import patch

import app
from domain import seed
from runtime import auth, dispatch, storage, web
from runtime.errors import BusinessError
from tests.setup_case import Scenario

READ = 'route-profile'
WRITE = 'enroll-cold-lane'
BODY = {'lane': 'CHILL-5'}


class RuntimeTests(Scenario):
    def request(self, method, path, value=None, token=None, headers=None):
        send = dict(headers or {})
        if token is not None:
            send["Authorization"] = token
        if value is not None and not isinstance(value, bytes):
            value = json.dumps(value).encode()
            send["Content-Type"] = "application/json"
        with closing(HTTPConnection(*self.server.server_address, timeout=3)) as client:
            client.request(method, path, body=value, headers=send)
            reply = client.getresponse()
            result = json.loads(reply.read())
            return reply.status, result, reply.headers

    def enable_http(self):
        environment = patch.dict(os.environ, {
            "SERVICE_DATABASE": str(self.path),
            "SERVICE_PASSWORD_VIEWER": "test-session",
            "SERVICE_SECRET": "transport-test-signing-key",
        })
        environment.start()
        self.addCleanup(environment.stop)
        server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        self.server = server
        self.addCleanup(server.server_close)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(server.shutdown)

    def run_cli(self, *args):
        result = subprocess.run(
            [sys.executable, "-m", "app", "--database", str(self.path), *args],
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def test_cli_seed_does_not_rewrite_business_rows(self):
        tables = [
            row["name"] for row in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if not row["name"].startswith(("service_", "sqlite_"))
        ]
        def state():
            return {
                name: sorted(
                    [tuple(row) for row in self.conn.execute(f'SELECT * FROM "{name}"')],
                    key=repr,
                )
                for name in tables
            }
        before = state()
        result = self.run_cli("seed")
        self.assertEqual(result["status"], "seeded")
        self.assertEqual(state(), before)

    def test_cli_demo_uses_temporary_database_and_preserves_working_state(self):
        before = self.conn.execute("SELECT count(*) FROM service_events").fetchone()[0]
        demo = self.run_cli("demo")
        self.assertIsInstance(demo, dict)
        self.assertGreaterEqual(len(demo), 2)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM service_events").fetchone()[0], before)

    def test_cli_lists_role_scoped_operations(self):
        viewer = self.run_cli("commands")["commands"]
        admin = self.run_cli("commands", "--role", "admin")["commands"]
        self.assertEqual(viewer, sorted(set(viewer)))
        self.assertIn(READ, viewer)
        self.assertNotIn(WRITE, viewer)
        self.assertIn(WRITE, admin)

    def test_sqlite_uses_wal_and_enforces_references(self):
        journal = self.conn.execute("PRAGMA journal_mode").fetchone()[0]
        references = self.conn.execute("PRAGMA foreign_keys").fetchone()[0]
        self.assertEqual(journal, "wal")
        self.assertEqual(references, 1)
        self.assertTrue(self.path.is_file())

    def test_http_query_agrees_with_cli_and_rejects_unauthenticated_access(self):
        self.enable_http()
        health, alive, head = self.request("GET", "/health")
        self.assertEqual((health, alive), (200, {"status": "ok"}))
        self.assertEqual(head["Cache-Control"], "no-store")
        denied, value, _ = self.request("GET", "/commands")
        self.assertEqual(denied, 401)
        self.assertEqual(value["error"], "authentication")
        login, session, _ = self.request("POST", "/session", {"role": "viewer", "password": "test-session"})
        self.assertEqual(login, 200)
        self.assertEqual(session["role"], "viewer")
        header = "Bearer " + session["token"]
        ok, catalog, _ = self.request("GET", "/commands", token=header)
        self.assertEqual(ok, 200)
        self.assertIn(READ, catalog["commands"])
        payload = json.dumps(BODY, ensure_ascii=False)
        cli = self.run_cli("call", READ, "--body", payload)
        status, data, headers = self.request("POST", "/commands/" + READ, BODY, header)
        self.assertEqual(status, 200)
        self.assertEqual(data, cli)
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")

    def test_http_denies_wrong_password_and_truncated_request(self):
        self.enable_http()
        status, value, _ = self.request("POST", "/session", {"role": "viewer", "password": "invalid"})
        self.assertEqual(status, 401)
        self.assertEqual(value["error"], "authentication")
        status, value, _ = self.request("POST", "/session", b"{]")
        self.assertEqual(status, 400)
        self.assertIn("Malformed JSON", value["detail"])
        status, value, _ = self.request("POST", "/session", ["viewer"])
        self.assertEqual(status, 400)
        self.assertIn("object", value["detail"])

    def test_auth_signed_claims_expire_even_with_correct_signature(self):
        with patch("runtime.auth.time.time", return_value=200000):
            token = auth.issue("operator")
        with patch("runtime.auth.time.time", return_value=200200):
            self.assertEqual(auth.identify("Bearer " + token), "operator")
        with patch("runtime.auth.time.time", return_value=201800):
            with self.assertRaises(BusinessError) as caught:
                auth.identify("Bearer " + token)
        self.assertEqual(caught.exception.status, 401)
        self.assertEqual(caught.exception.code, "authentication")

    def test_dispatch_persists_authorized_request_with_role(self):
        count = self.conn.execute("SELECT count(*) FROM service_events").fetchone()[0]
        result = dispatch.invoke(READ, BODY, "operator", self.path)
        self.assertIsNotNone(result)
        events = self.conn.execute("SELECT operation, role FROM service_events ORDER BY id").fetchall()
        self.assertEqual(len(events), count + 1)
        self.assertEqual(tuple(events[-1]), (READ, "operator"))
        with self.assertRaises(BusinessError) as caught:
            dispatch.invoke(WRITE, {}, "viewer", self.path)
        self.assertEqual(caught.exception.status, 403)
        latest = self.conn.execute("SELECT count(*) FROM service_events").fetchone()[0]
        self.assertEqual(latest, count + 1)

    def test_parallel_requests_leave_complete_audit_events(self):
        count = self.conn.execute("SELECT count(*) FROM service_events").fetchone()[0]
        def send(_):
            return dispatch.invoke(READ, BODY, "viewer", self.path)
        with ThreadPoolExecutor(max_workers=4) as worker:
            results = list(worker.map(send, range(8)))
        self.assertEqual(results, [results[0]] * 8)
        rows = self.conn.execute("SELECT id,operation,role FROM service_events WHERE id>? ORDER BY id", (count,))
        entries = [tuple(row) for row in rows]
        expected = [(number, READ, "viewer") for number in range(count + 1, count + 9)]
        self.assertEqual(entries, expected)

    def test_business_transaction_rolls_back_on_exception(self):
        before = self.conn.execute("SELECT count(*) FROM service_events").fetchone()[0]
        with self.assertRaisesRegex(RuntimeError, "interrupt"):
            with storage.transaction(self.path) as writing:
                writing.execute("INSERT INTO service_events(operation,role) VALUES (?,?)", (READ, "operator"))
                locally = writing.execute("SELECT count(*) FROM service_events").fetchone()[0]
                self.assertEqual(locally, before + 1)
                raise RuntimeError("interrupt")
        after = self.conn.execute("SELECT count(*) FROM service_events").fetchone()[0]
        self.assertEqual(after, before)

    def test_passive_snapshot_can_be_opened_and_retains_domain_schema(self):
        target = self.path.with_name("copy.sqlite3")
        with closing(storage.connect(self.path)) as source, closing(sqlite3.connect(target)) as destination:
            source.backup(destination, pages=20)
            self.assertEqual(destination.execute("PRAGMA quick_check").fetchone()[0], "ok")
        with closing(storage.connect(target)) as copy:
            value = seed.seed(copy)
            self.assertEqual(seed.seed(self.conn), value)
            tables = copy.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
            original = self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
            self.assertEqual(list(tables), list(original))
