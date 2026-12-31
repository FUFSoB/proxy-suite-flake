#!/usr/bin/env python3

import contextlib
import io
import json
import os
import socket
import ssl
import sys
import tempfile
import time
import unittest
from unittest import mock

import proxy_ctl as ctl


def setUpModule():
    """proxy_model, once imported into the same run, patches proxy_ctl for the front ends;
    these tests want it the way the CLI runs."""
    model = sys.modules.get("proxy_model")
    for name, fn in (model.CLI_FUNCTIONS if model else {}).items():
        patcher = mock.patch.object(ctl, name, fn)
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)


def run(fn, *args):
    """(exit status, stdout, stderr) of a proxy-ctl function."""
    out, err = io.StringIO(), io.StringIO()
    status = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            fn(*args)
        except SystemExit as e:
            status = e.code if isinstance(e.code, int) else 1
    return status, out.getvalue(), err.getvalue()


TLS_URL = "vless://u@9.9.9.9:443?type=grpc&security=tls&sni=river.example.com"
REALITY_URL = "vless://u@1.1.1.1:443?type=tcp&security=reality&sni=www.example.com"
HY2_URL = "hysteria2://u@2.2.2.2:443?sni=hy.example.com"


class ShareTlsTargetTest(unittest.TestCase):
    def shares(self, **tags):
        return {t: {"url": u} for t, u in tags.items()}

    def test_tls_url_gives_server_port_sni(self):
        self.assertEqual(ctl._share_tls_target("a", self.shares(a=TLS_URL)), ("9.9.9.9", 443, "river.example.com"))

    def test_reality_url_is_probed_too(self):
        self.assertEqual(ctl._share_tls_target("a", self.shares(a=REALITY_URL)), ("1.1.1.1", 443, "www.example.com"))

    def test_hysteria2_has_no_tls_target(self):
        self.assertIsNone(ctl._share_tls_target("a", self.shares(a=HY2_URL)))

    def test_no_url_or_missing_tag(self):
        self.assertIsNone(ctl._share_tls_target("a", {"a": {}}))
        self.assertIsNone(ctl._share_tls_target("b", self.shares(a=TLS_URL)))


def _probe_mocks(result):
    """Patch getaddrinfo and ssl so _probe_tls hits `result` without a network."""
    addr = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("9.9.9.9", 443))]

    class RawSocket:
        def __init__(self, *a):
            self.sent = b""

        def settimeout(self, _):
            pass

        def connect(self, _):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    context = mock.Mock()
    if isinstance(result, BaseException):
        context.wrap_socket.side_effect = result
    else:
        context.wrap_socket.return_value = mock.MagicMock()

    return (
        mock.patch.object(ctl.socket, "getaddrinfo", return_value=addr),
        mock.patch.object(ctl.socket, "socket", side_effect=lambda *a: RawSocket()),
        mock.patch("ssl.create_default_context", return_value=context),
    )


class ProbeTlsTest(unittest.TestCase):
    def probe(self, result):
        patches = _probe_mocks(result)
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return ctl._probe_tls("9.9.9.9", 443, "river.example.com", timeout=1)

    def test_verified_handshake_reports_time(self):
        self.assertTrue(self.probe(None).endswith(" ms"))

    def test_cert_verification_failure_is_bad_cert(self):
        self.assertEqual(self.probe(ssl.SSLCertVerificationError("bad")), "bad cert")

    def test_reset_and_timeout_are_distinct(self):
        self.assertEqual(self.probe(ConnectionResetError()), "reset")
        self.assertEqual(self.probe(TimeoutError()), "timeout")

    def test_other_handshake_failure_is_tls_error(self):
        self.assertEqual(self.probe(ssl.SSLError("handshake")), "tls error")


class DnsCanaryTest(unittest.TestCase):
    def test_random_invalid_name_is_queried(self):
        seen = {}

        def fake_query(server, port, name, timeout=3):
            seen["name"] = name
            return (3, 0)

        with mock.patch.object(ctl, "_dns_a_rcode", side_effect=fake_query):
            self.assertEqual(ctl._dns_canary("1.1.1.1"), "clean")
        self.assertTrue(seen["name"].endswith(".invalid"), seen)
        self.assertTrue(seen["name"].startswith("proxy-doctor-"), seen)

    def test_outcomes(self):
        cases = {(0, 1): "poisoned", (3, 0): "clean", (2, 0): "servfail"}
        for given, want in cases.items():
            with mock.patch.object(ctl, "_dns_a_rcode", return_value=given):
                self.assertEqual(ctl._dns_canary("1.1.1.1"), want)
        with mock.patch.object(ctl, "_dns_a_rcode", return_value=None):
            self.assertEqual(ctl._dns_canary("1.1.1.1"), "no answer")


class DoctorReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.inventory = {
            "tags": ["pinned-ob", "healthy-ob"],
            "pinned": "pinned-ob",
            "disabled": [],
        }
        shares = {
            "outbounds": {
                "pinned-ob": {"url": TLS_URL},
                "healthy-ob": {"url": REALITY_URL},
            }
        }
        with open(os.path.join(self.dir, "outbounds.json"), "w") as f:
            json.dump(self.inventory, f)
        with open(os.path.join(self.dir, "outbound-share.json"), "w") as f:
            json.dump(shares, f)
        self.env = mock.patch.dict(
            os.environ,
            {"OUTBOUND_INVENTORY_FILE": os.path.join(self.dir, "outbounds.json"), "RUNTIME_DIR": self.dir},
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.tmp.cleanup)

        self.globals = mock.patch.multiple(
            ctl,
            svc_active=lambda unit: True,
            svc_state=lambda unit: "inactive",
            svc_exists=lambda unit: True,
            _resolv_nameservers=lambda: ["127.0.0.53"],
            _dns_canary=lambda server, port=53: "clean",
            _listener_port=lambda: 1080,
            _socks_tls=lambda host, port, listener, timeout=6: ("50 ms", ""),
            _probe_tls=lambda *a, **k: "20 ms",
            _start_pin_unit=lambda tag: None,
        )
        self.globals.start()
        self.addCleanup(self.globals.stop)

    def test_all_healthy_verdict_ok(self):
        report = ctl.doctor_report(quick=True, fix=True)
        self.assertEqual(report["verdict"], "ok")
        self.assertEqual(report["fixes"], [])
        self.assertFalse([c for c in report["checks"] if c["status"] == "bad"])
        names = [c["name"] for c in report["checks"]]
        self.assertIn("pin", names)
        self.assertNotIn("nodes", names)  # --quick skips the full sweep

    def test_broken_pin_verdict_bad_and_fix_repins(self):
        with mock.patch.object(
            ctl, "_probe_tls", lambda server, *a, **k: "bad cert" if server == "9.9.9.9" else "20 ms"
        ):
            report = ctl.doctor_report(quick=True, fix=True)
        self.assertEqual(report["verdict"], "bad")
        pin = next(c for c in report["checks"] if c["name"] == "pin")
        self.assertEqual(pin["status"], "bad")
        self.assertIn("bad cert", pin["detail"])
        self.assertEqual(report["fixes"], ["pinned healthy-ob (was pinned-ob)"])

    def test_poisoned_canary_is_bad(self):
        with mock.patch.object(ctl, "_dns_canary", lambda server, port=53: "poisoned"):
            report = ctl.doctor_report(quick=True)
        self.assertEqual(next(c for c in report["checks"] if c["name"] == "dns-plain")["status"], "bad")

    def test_no_fix_without_a_pin(self):
        with open(os.path.join(self.dir, "outbounds.json"), "w") as f:
            json.dump({**self.inventory, "pinned": ""}, f)
        report = ctl.doctor_report(quick=True, fix=True)
        self.assertEqual(report["fixes"], [])
        self.assertEqual(next(c for c in report["checks"] if c["name"] == "pin")["status"], "skip")


class CmdDoctorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(
            os.environ,
            {"OUTBOUND_INVENTORY_FILE": os.path.join(self.tmp.name, "outbounds.json"), "RUNTIME_DIR": self.tmp.name},
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.tmp.cleanup)
        self.report = mock.patch.object(
            ctl,
            "doctor_report",
            lambda quick=False, fix=False: {
                "verdict": "ok",
                "checks": [{"name": "proxy", "status": "ok", "detail": "active"}],
                "fixes": [],
            },
        )
        self.report.start()
        self.addCleanup(self.report.stop)

    def test_json_flag_prints_the_report(self):
        status, out, err = run(ctl.cmd_doctor, "--json")
        self.assertEqual(status, 0, (out, err))
        parsed = json.loads(out)
        self.assertEqual(parsed["verdict"], "ok")

    def test_quiet_without_fixes_prints_nothing(self):
        status, out, err = run(ctl.cmd_doctor, "--quiet", "--fix")
        self.assertEqual((status, out), (0, ""))

    def test_fixes_print_even_when_quiet(self):
        report = {
            "verdict": "bad",
            "checks": [{"name": "pin", "status": "bad", "detail": "x"}],
            "fixes": ["pinned other-ob (was pinned-ob)"],
        }
        with mock.patch.object(ctl, "doctor_report", lambda quick=False, fix=False: report):
            status, out, err = run(ctl.cmd_doctor, "--quiet", "--fix")
        self.assertEqual(status, 0)
        self.assertIn("pinned other-ob", out)

    def test_unknown_flag_is_usage(self):
        status, _, err = run(ctl.cmd_doctor, "--bogus")
        self.assertNotEqual(status, 0)
        self.assertIn("Usage:", err)


class DoctorStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(
            os.environ,
            {"OUTBOUND_INVENTORY_FILE": os.path.join(self.tmp.name, "outbounds.json"), "RUNTIME_DIR": self.tmp.name},
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.tmp.cleanup)
        self.report = mock.patch.object(
            ctl,
            "doctor_report",
            lambda quick=False, fix=False: {
                "verdict": "bad",
                "checks": [{"name": "pin", "status": "bad", "detail": "x"}],
                "fixes": ["pinned healthy-ob (was pinned-ob)"],
            },
        )
        self.report.start()
        self.addCleanup(self.report.stop)

    def test_cmd_doctor_records_what_it_saw_and_did(self):
        status, _, _ = run(ctl.cmd_doctor)
        self.assertEqual(status, 0)
        last = ctl.doctor_last()
        self.assertIsNotNone(last)
        when, verdict, fixes = last
        self.assertLess(abs(time.time() - when), 30)
        self.assertEqual(verdict, "bad")
        self.assertEqual(len(fixes), 1)
        self.assertIn("pinned healthy-ob", fixes[0])

    def test_unwritable_dir_keeps_quiet(self):
        os.chmod(self.tmp.name, 0o555)
        try:
            status, out, err = run(ctl.cmd_doctor)
        finally:
            os.chmod(self.tmp.name, 0o700)
        self.assertEqual(status, 0, (out, err))
        self.assertIsNone(ctl.doctor_last())

    def test_fixes_accumulate_capped(self):
        for _ in range(15):
            run(ctl.cmd_doctor)
        self.assertEqual(len(ctl.doctor_last()[2]), ctl.DOCTOR_STATE_FIXES)


class OutboundsTestTlsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        with open(os.path.join(self.dir, "outbounds.json"), "w") as f:
            json.dump({"tags": ["a", "b"], "pinned": "a", "disabled": []}, f)
        with open(os.path.join(self.dir, "outbound-share.json"), "w") as f:
            json.dump({"outbounds": {"a": {"url": TLS_URL}, "b": {"url": HY2_URL}}}, f)
        self.env = mock.patch.dict(
            os.environ,
            {"OUTBOUND_INVENTORY_FILE": os.path.join(self.dir, "outbounds.json"), "RUNTIME_DIR": self.dir},
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_tls_column_classifies_each_outbound(self):
        probe = mock.patch.object(
            ctl, "_probe_tls", lambda server, *a, **k: "bad cert" if server == "9.9.9.9" else "unreachable"
        )
        probe.start()
        self.addCleanup(probe.stop)
        status, out, err = run(ctl.cmd_outbounds_test, "a", "b", "--tls")
        self.assertEqual(status, 0, (out, err))
        self.assertIn("bad cert", out)
        self.assertIn("-", out)  # hysteria2: nothing to handshake with


if __name__ == "__main__":
    unittest.main()
