"""Add a restricted candidate probe to the rendered Xray config before startup."""
import json
import secrets
import sys
from pathlib import Path

root = Path(sys.argv[1])
port = int(sys.argv[2])
config_file = root / "config.json"
config = json.loads(config_file.read_text())
inventory = json.loads((root / "outbounds.json").read_text())
targets = {o["tag"] for o in config["outbounds"]}
balancers = {b["tag"] for b in config["routing"].get("balancers", [])}
password = secrets.token_urlsafe(24)
users = {}
rules = []
inbound = "proxy-suite-health-in"
for tag in dict.fromkeys([*inventory["tags"], *inventory.get("groups", {})]):
    if tag in inventory.get("disabled", []) or tag == "block":
        continue
    if tag not in targets and tag not in balancers:
        continue
    user = f"probe-{len(users)}"
    users[tag] = user
    rules.append({
        "type": "field", "inboundTag": [inbound], "user": [user], "port": "443",
        "domain": ["full:www.gstatic.com", "full:example.com"],
        "outboundTag" if tag in targets else "balancerTag": tag,
    })
if users:
    config["inbounds"].append({
        "tag": inbound, "protocol": "http", "listen": "127.0.0.1", "port": port,
        "settings": {"accounts": [{"user": user, "pass": password} for user in users.values()]},
    })
    rules.append({"type": "field", "inboundTag": [inbound], "outboundTag": "block"})
    config["routing"]["rules"] = rules + config["routing"]["rules"]
    config_file.write_text(json.dumps(config))
metadata = root / "xray-health.tmp"
metadata.write_text(json.dumps({"port": port, "users": users, "password": password}))
metadata.replace(root / "xray-health.json")
