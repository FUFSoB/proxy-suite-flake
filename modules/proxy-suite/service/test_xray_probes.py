"""Fixture-only regression checks: python3 -m unittest discover -s <this directory>."""

import copy
import importlib.util
import ipaddress
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("xray-probes.py")
spec = importlib.util.spec_from_file_location("xray_probes", SCRIPT)
probes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probes)


class ScopedProbesTest(unittest.TestCase):
    def setUp(self):
        self.config = {
            "inbounds": [{"tag": "health", "protocol": "http", "port": 18537,
                          "settings": {"accounts": [{"user": "fixture", "pass": "fixture"}]}}],
            "outbounds": [{"tag": tag, "protocol": protocol} for tag, protocol in [
                ("direct", "freedom"), ("block", "blackhole"), ("a", "vless"),
                ("proxy-suite-ob-b", "socks"), ("disabled", "vless"), ("excluded", "vless"),
                ("group", "vless"), ("alias-direct", "freedom"), ("proxy", "vless"),
            ]],
            "routing": {"domainStrategy": "IPIfNonMatch", "balancers": [{"tag": "group"}],
                        "rules": [{"inboundTag": ["health"], "port": "443",
                                   "domain": ["full:example.com"], "outboundTag": "a"},
                                  {"outboundTag": "block"}]},
        }
        self.inventory = {
            "tags": ["direct", "block", "a", "a", "b", "disabled", "excluded", "group", "missing", "alias-direct", "proxy"],
            "groups": {"group": {}}, "disabled": ["disabled"], "excluded": ["excluded"],
        }

    def test_candidates_and_original_routing(self):
        original = copy.deepcopy(self.config)
        metadata = probes.add_probes(self.config, self.inventory, 18536, "fixture-only")
        self.assertEqual(set(metadata["users"]), {"a", "b"})
        routes = self.config["routing"]["rules"]
        self.assertEqual(routes[-2:], original["routing"]["rules"])
        self.assertEqual(self.config["routing"]["domainStrategy"], original["routing"]["domainStrategy"])
        self.assertEqual(self.config["routing"]["balancers"], original["routing"]["balancers"])
        self.assertEqual(self.config["inbounds"][:-1], original["inbounds"])
        self.assertEqual(self.config["outbounds"], original["outbounds"])
        self.assertEqual([r["outboundTag"] for r in routes[2:4]], ["a", "proxy-suite-ob-b"])
        for rule in routes[:5]:
            self.assertEqual(rule["inboundTag"], [probes.INBOUND])
        for rule in routes[2:4]:
            self.assertEqual(rule["port"], "443")
            self.assertEqual(rule["network"], "tcp")
            self.assertEqual(len(rule["user"]), 1)
        self.assertEqual(routes[4], {"type": "field", "inboundTag": [probes.INBOUND], "outboundTag": "block"})
        inbound = self.config["inbounds"][-1]
        self.assertEqual(inbound["listen"], "127.0.0.1")
        self.assertEqual(inbound["protocol"], "http")
        self.assertEqual(inbound["settings"]["accounts"], [
            {"user": user, "pass": "fixture-only"} for user in metadata["users"].values()
        ])
        networks = [ipaddress.ip_network(n) for n in routes[0]["ip"]]
        for address in ["127.0.0.1", "10.1.2.3", "172.16.0.1", "192.168.1.1", "169.254.169.254",
                        "::1", "fd00::1", "fe80::1", "::ffff:127.0.0.1"]:
            ip = ipaddress.ip_address(address)
            self.assertTrue(any(ip.version == n.version and ip in n for n in networks), address)
        for address in ["8.8.8.8", "2606:4700:4700::1111"]:
            ip = ipaddress.ip_address(address)
            self.assertFalse(any(ip.version == n.version and ip in n for n in networks), address)

    def test_no_candidates_does_not_open_unauthenticated_listener(self):
        original = copy.deepcopy(self.config)
        metadata = probes.add_probes(self.config, {"tags": ["direct", "block", "missing"]}, 18536, "fixture")
        self.assertEqual(metadata["users"], {})
        self.assertEqual(self.config, original)

    def test_invalid_or_conflicting_listener_fails_closed(self):
        for port, password in [(0, "fixture"), (65536, "fixture"), (18537, "fixture"), (18536, "")]:
            with self.subTest(port=port, password=bool(password)), self.assertRaises(ValueError):
                probes.add_probes(copy.deepcopy(self.config), self.inventory, port, password)
        config = copy.deepcopy(self.config)
        config["outbounds"] = [o for o in config["outbounds"] if o["tag"] != "block"]
        with self.assertRaises(ValueError):
            probes.add_probes(config, self.inventory, 18536, "fixture")

    def test_script_writes_private_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config.json").write_text(json.dumps(self.config))
            (root / "outbounds.json").write_text(json.dumps(self.inventory))
            subprocess.run([sys.executable, str(SCRIPT), str(root), "18536"], check=True)
            metadata = json.loads((root / "xray-probes.json").read_text())
            self.assertEqual(set(metadata["users"]), {"a", "b"})
            self.assertGreaterEqual(len(metadata["password"]), 24)
            for name in ["config.json", "xray-probes.json"]:
                self.assertEqual((root / name).stat().st_mode & 0o777, 0o600)
            self.assertFalse(list(root.glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()
