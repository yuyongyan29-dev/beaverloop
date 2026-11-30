import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from self_improve.deployment import Target, deploy
from self_improve.project import LoopError, read_json

OLD, NEW, OTHER = "1" * 40, "2" * 40, "3" * 40


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.record = Path(self.enterContext(tempfile.TemporaryDirectory())) / "release.json"
        self.selected = self.running = OLD
        self.operation = "earlier-operation"
        self.generation = 7
        self.behaviour = "healthy"
        self.writes = []
        self.requests = []
        outer = self

        class Gateway(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send_json(self, body, status=200, *, etag=None):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                if etag:
                    self.send_header("ETag", etag)
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                outer.requests.append(("GET", self.path, self.headers.get("Authorization")))
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/unexpected")
                    self.end_headers()
                elif self.path == "/gateway":
                    self.send_json(
                        {
                            "app": "catalog",
                            "sha": outer.selected,
                            "app_url": outer.plan.app_url,
                            "operation": outer.operation,
                        },
                        etag=f'"gen-{outer.generation}"',
                    )
                elif self.path == "/health":
                    ready = outer.running == OLD or outer.behaviour not in {
                        "unhealthy",
                        "takeover",
                        "takeover-same",
                        "rollback-race",
                        "dropped-rollback",
                        "recover-before-rollback",
                    }
                    if outer.selected == NEW and outer.behaviour.startswith("takeover"):
                        outer.generation += 1
                        outer.operation = "independent-operator"
                        outer.selected = NEW if outer.behaviour == "takeover-same" else OTHER
                    if outer.behaviour == "recover-before-rollback" and outer.running == NEW:
                        outer.behaviour = "healthy"
                    self.send_json(
                        {"app": "catalog", "sha": outer.running, "ready": ready},
                        200 if ready else 503,
                    )
                else:
                    self.send_json({}, 404)

            def do_PUT(self):
                outer.requests.append(("PUT", self.path, self.headers.get("Authorization")))
                length = int(self.headers["Content-Length"])
                command = json.loads(self.rfile.read(length))
                if (
                    self.path != "/gateway"
                    or command["app"] != "catalog"
                    or command["app_url"] != outer.plan.app_url
                ):
                    self.send_json({}, 400)
                    return
                if (command["sha"] == OLD and outer.behaviour == "rollback-race") or (
                    command["sha"] == NEW and outer.behaviour == "apply-race"
                ):
                    outer.selected, outer.operation = OTHER, "concurrent-operator"
                    outer.generation += 1
                if self.headers.get("If-Match") != f'"gen-{outer.generation}"':
                    self.send_json({}, 412)
                    return
                if self.headers.get("Idempotency-Key") != command["operation"]:
                    self.send_json({}, 400)
                    return
                outer.writes.append(command["sha"])
                outer.generation += 1
                outer.selected, outer.operation = command["sha"], command["operation"]
                if outer.behaviour != "old-app":
                    outer.running = outer.selected
                if (outer.behaviour == "dropped-confirmation" and outer.selected == NEW) or (
                    outer.behaviour == "dropped-rollback" and outer.selected == OLD
                ):
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
                self.send_json({})

        def serve(handler):
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
            )
            thread.start()
            self.addCleanup(thread.join)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            return f"http://127.0.0.1:{server.server_port}"

        class App(Gateway):
            def do_GET(self):
                if self.path != "/health":
                    self.send_json({}, 404)
                    return
                super().do_GET()

            def do_PUT(self):
                self.send_json({}, 405)

        self.plan = Target("catalog", serve(Gateway) + "/gateway", serve(App) + "/health", OLD, NEW)

    def run_plan(self):
        return deploy(self.plan, self.record, wait_seconds=0)

    def test_success_and_repeat_need_one_write_and_token_never_reaches_application(self):
        with patch.dict(os.environ, {"GATEWAY_TEST_TOKEN": "fixture-only"}):
            for _ in range(2):
                receipt = deploy(
                    self.plan, self.record, wait_seconds=0, token_env="GATEWAY_TEST_TOKEN"
                )
                self.assertEqual(
                    (receipt["stage"], receipt["observed_sha"], receipt["ready"]),
                    ("complete", NEW, True),
                )
        self.assertEqual(self.writes, [NEW])
        self.assertEqual(
            {auth for _, path, auth in self.requests if path == "/gateway"}, {"Bearer fixture-only"}
        )
        self.assertEqual({auth for _, path, auth in self.requests if path == "/health"}, {None})
        self.assertNotIn("fixture-only", self.record.read_text())
        with self.assertRaisesRegex(LoopError, "another operation"):
            deploy(replace(self.plan, target_sha=OTHER), self.record, wait_seconds=0)
        self.assertEqual(self.writes, [NEW])

    def test_known_unhealthy_release_is_restored_and_read_from_running_application(self):
        self.behaviour = "unhealthy"
        for _ in range(2):
            receipt = self.run_plan()
            self.assertEqual(receipt["stage"], "rolled_back")
            self.assertEqual(
                (receipt["unhealthy_sha"], receipt["observed_sha"], receipt["ready"]),
                (NEW, OLD, True),
            )
        self.assertEqual(self.writes, [NEW, OLD])
        self.assertEqual(self.running, OLD)

    def test_stale_app_health_is_inconclusive_and_later_recovers_without_another_write(self):
        self.behaviour = "old-app"
        with self.assertRaisesRegex(LoopError, "unconfirmed"):
            self.run_plan()
        self.assertEqual(self.writes, [NEW])
        self.assertEqual(read_json(self.record)["stage"], "verifying")
        self.running = NEW
        self.assertEqual(self.run_plan()["stage"], "complete")
        self.assertEqual(self.writes, [NEW])

    def test_same_or_different_sha_taken_over_by_another_operator_is_preserved(self):
        self.behaviour = "takeover-same"
        with self.assertRaisesRegex(LoopError, "changed during"):
            self.run_plan()
        self.assertEqual(self.selected, NEW)
        self.assertEqual(self.operation, "independent-operator")
        with self.assertRaisesRegex(LoopError, "Another deployment"):
            self.run_plan()
        self.assertEqual(self.writes, [NEW])

    def test_gateway_condition_preserves_other_operator_during_rollback(self):
        self.behaviour = "rollback-race"
        with self.assertRaisesRegex(LoopError, "Conditional update"):
            self.run_plan()
        self.assertEqual(self.selected, OTHER)
        self.assertEqual(self.writes, [NEW])
        with self.assertRaisesRegex(LoopError, "another change"):
            self.run_plan()
        self.assertEqual(self.writes, [NEW])

    def test_gateway_condition_preserves_other_operator_during_initial_release(self):
        self.behaviour = "apply-race"
        with self.assertRaisesRegex(LoopError, "Conditional update"):
            self.run_plan()
        self.assertEqual(self.selected, OTHER)
        self.assertEqual(self.writes, [])

    def test_lost_gateway_acknowledgement_recovers_the_same_operation(self):
        self.behaviour = "dropped-confirmation"
        with self.assertRaisesRegex(LoopError, "unconfirmed"):
            self.run_plan()
        self.assertEqual(read_json(self.record)["stage"], "applying")
        self.assertEqual(self.run_plan()["stage"], "complete")
        self.assertEqual(self.writes, [NEW])

    def test_lost_rollback_acknowledgement_recovers_without_duplicate_write(self):
        self.behaviour = "dropped-rollback"
        with self.assertRaisesRegex(LoopError, "unconfirmed"):
            self.run_plan()
        self.assertEqual(read_json(self.record)["stage"], "rolling_back")
        self.assertEqual(self.run_plan()["stage"], "rolled_back")
        self.assertEqual(self.writes, [NEW, OLD])

    def test_recovered_application_is_not_rolled_back_after_a_transient_failure(self):
        self.behaviour = "recover-before-rollback"
        self.assertEqual(self.run_plan()["stage"], "complete")
        self.assertEqual(self.writes, [NEW])

    def test_cli_reads_back_real_running_version_and_reports_a_verified_rollback(self):
        self.behaviour = "unhealthy"
        cmd = [
            sys.executable,
            "-m",
            "self_improve.deployment",
            "--app",
            "catalog",
            "--gateway-url",
            self.plan.gateway_url,
            "--app-url",
            self.plan.app_url,
            "--previous-sha",
            OLD,
            "--target-sha",
            NEW,
            "--record",
            str(self.record),
            "--wait-seconds",
            "0",
        ]
        result = subprocess.run(cmd, text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(json.loads(result.stdout)["observed_sha"], OLD)
        self.assertEqual(self.writes, [NEW, OLD])

    def test_no_implicit_execution_and_redirects_do_not_receive_requests(self):
        empty = subprocess.run(
            [sys.executable, "-m", "self_improve.deployment"], capture_output=True, check=False
        )
        self.assertNotEqual(empty.returncode, 0)
        self.assertEqual(self.requests, [])
        with self.assertRaisesRegex(LoopError, "302"):
            deploy(
                replace(
                    self.plan, gateway_url=self.plan.gateway_url.replace("/gateway", "/redirect")
                ),
                self.record,
                wait_seconds=0,
            )
        self.assertEqual([item[1] for item in self.requests], ["/redirect"])
        self.assertEqual(self.writes, [])
