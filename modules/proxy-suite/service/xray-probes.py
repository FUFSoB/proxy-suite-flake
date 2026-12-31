"""Add an opt-in candidate transport without changing the active Xray route."""

import json
import os
from pathlib import Path
import secrets
import sys


INBOUND = "proxy-suite-scoped-probes-in"
# Literal destinations are fenced without changing the config's domainStrategy.
# Hostname resolution/redirect validation remains the scoped probe client's job.
PRIVATE_IPS = [
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
    "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24",
    "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
    "224.0.0.0/3", "::/96", "::ffff:0:0/96", "64:ff9b::/96", "64:ff9b:1::/48",
    "100::/64", "2001:db8::/32", "fc00::/7", "fe80::/10", "ff00::/8",
]


def add_probes(config, inventory, port, password):
    if not 1 <= port <= 65535:
        raise ValueError("scoped probe port must be within 1-65535")
    if not password:
        raise ValueError("scoped probes require authentication")
    if any(i.get("tag") == INBOUND or i.get("port") == port for i in config["inbounds"]):
        raise ValueError("scoped probe listener conflicts with an existing inbound")

    groups = set(inventory.get("groups", {}))
    excluded = {"direct", "block", "proxy"} | groups | set(inventory.get("disabled", [])) | set(inventory.get("excluded", []))
    targets = {o["tag"]: o for o in config["outbounds"]}
    if targets.get("block", {}).get("protocol") != "blackhole":
        raise ValueError("scoped probes require the block outbound")
    users = {}
    routes = []
    for tag in dict.fromkeys(inventory["tags"]):
        if tag in excluded:
            continue
        target = next((t for t in (tag, "proxy-suite-ob-" + tag) if t in targets), None)
        if target is None or targets[target].get("protocol") in {"freedom", "blackhole", "dns", "loopback"}:
            continue
        user = f"scoped-probe-{len(users)}"
        users[tag] = user
        routes.append({
            "type": "field", "inboundTag": [INBOUND], "user": [user],
            "network": "tcp", "port": "443", "outboundTag": target,
        })
    if users:
        config["inbounds"].append({
            "tag": INBOUND, "protocol": "http", "listen": "127.0.0.1", "port": port,
            "settings": {"accounts": [{"user": user, "pass": password} for user in users.values()]},
        })
        guards = [
            {"type": "field", "inboundTag": [INBOUND], "ip": PRIVATE_IPS, "outboundTag": "block"},
            {"type": "field", "inboundTag": [INBOUND],
             "domain": ["domain:localhost", "domain:local", "domain:internal", "domain:home.arpa"],
             "outboundTag": "block"},
        ]
        config["routing"]["rules"] = guards + routes + [
            {"type": "field", "inboundTag": [INBOUND], "outboundTag": "block"},
        ] + config["routing"]["rules"]
    return {"port": port, "users": users, "password": password}


def main():
    root = Path(sys.argv[1])
    port = int(sys.argv[2])
    config_file = root / "config.json"
    config = json.loads(config_file.read_text())
    inventory = json.loads((root / "outbounds.json").read_text())
    metadata = add_probes(config, inventory, port, secrets.token_urlsafe(24))
    # Startup grants the same scoped ACLs as xray-health after both private writes.
    for name, data in (("config.json", config), ("xray-probes.json", metadata)):
        temporary = root / (name + ".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(data, stream)
        temporary.replace(root / name)


if __name__ == "__main__":
    main()
