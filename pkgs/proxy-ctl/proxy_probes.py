"""Saved functional probes; candidate requests never touch the active selector."""

import argparse
import base64
import copy
import hashlib
import http.client
import ipaddress
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.parse

METHODS = ("https", "youtube")
YOUTUBE_DOMAINS = ["youtube.com", "youtu.be", "googlevideo.com", "ytimg.com", "youtubei.googleapis.com"]
MAX_POLICIES = 128
MAX_STATE_BYTES = 512 * 1024
SAMPLE_BYTES = 64 * 1024
DEADLINE = 40
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
DOMAIN = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
USAGE = "probes list [--json] | set <site|rule|app> <name> --method <https|youtube> --url <url> [--candidates <tags>] [--domains <domains>] | test|select <scope> <name> [candidate] | refresh [<scope> <name>] | rm <scope> <name>"


def _path(ctl):
    return ctl.env("PROBE_POLICIES_FILE", os.path.join(os.path.dirname(ctl._rules_path()), "probes.json"))


def _key(scope, name):
    if scope not in ("site", "rule", "app") or not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("A policy needs scope site, rule or app and a simple name (1–128 characters).")
    return f"{scope}:{name}"


def _url(value):
    if not isinstance(value, str) or len(value) > 4096 or re.search(r"[\s\x00-\x1f\x7f]", value):
        raise ValueError("Probe URL must be a public HTTPS URL without whitespace.")
    try:
        parts = urllib.parse.urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError("Invalid probe URL.") from None
    if parts.scheme != "https" or not host or port not in (None, 443) or parts.username or parts.password or parts.fragment:
        raise ValueError("Probe URL must use HTTPS port 443, without credentials or fragment.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not DOMAIN.fullmatch(host) or host.endswith((".local", ".localhost", ".internal", ".home", ".test", ".invalid")):
            raise ValueError("Probe URL must name a public host.") from None
    else:
        if not address.is_global:
            raise ValueError("Private and special-purpose probe addresses are not allowed.")
    return parts


def _youtube_url(value):
    parts = _url(value)
    host = parts.hostname
    query = urllib.parse.parse_qs(parts.query)
    if host in ("youtube.com", "www.youtube.com", "m.youtube.com") and parts.path == "/watch" and set(query) == {"v"}:
        video = query["v"][0] if len(query["v"]) == 1 else ""
    elif host == "youtu.be" and not parts.query:
        video = parts.path.lstrip("/")
    else:
        video = ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
        raise ValueError("YouTube probe needs a public video URL: https://www.youtube.com/watch?v=<id> or https://youtu.be/<id>.")


def _tags(ctl):
    return [tag for tag in ctl._outbound_tags() if tag not in {"direct", "block", "proxy", *ctl._outbound_disabled()}]


def _validate(ctl, policy, existing=False):
    _key(policy.get("scope"), policy.get("name"))
    method = policy.get("method")
    if method not in METHODS:
        raise ValueError("Probe method is https or youtube.")
    parts = _url(policy.get("url"))
    if method == "youtube":
        _youtube_url(policy["url"])
    candidates = policy.get("candidates", [])
    if not isinstance(candidates, list) or len(candidates) > 128 or any(not isinstance(t, str) or not t or len(t) > 128 or re.search(r"[\x00-\x20\x7f]", t) or t in ("direct", "block", "proxy") for t in candidates):
        raise ValueError("Candidates must be concrete proxy outbound tags (no direct, block or global selector).")
    if len(set(candidates)) != len(candidates):
        raise ValueError("Duplicate candidates are not allowed.")
    if not existing and any(t not in _tags(ctl) for t in candidates):
        raise ValueError("Candidates must exist and be enabled in the outbound inventory.")
    domains = policy.get("domains", [])
    if not isinstance(domains, list) or len(domains) > 64 or any(not isinstance(d, str) or not DOMAIN.fullmatch(d) for d in domains):
        raise ValueError("Domains must be public DNS names, not paths or IPs.")
    if policy["scope"] != "site" and domains:
        raise ValueError("Only site policies take --domains.")
    if policy["scope"] == "site" and not domains:
        policy["domains"] = list(YOUTUBE_DOMAINS) if method == "youtube" else [parts.hostname]
    if not existing and policy["scope"] == "rule":
        ctl._rule_find(ctl._runtime_rules(), policy["name"])
    if not existing and policy["scope"] == "app":
        if not any(p.get("name") == policy["name"] for p in ctl._per_app_profiles()):
            raise ValueError("Unknown managed app profile.")
        if not ctl._pin_routes():
            raise ValueError("App probe policies need per-app TUN or TProxy outbound pin slots.")
    return policy


def _load(ctl):
    try:
        data = json.loads(ctl.read_shared_text(_path(ctl), MAX_STATE_BYTES))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise ValueError("Probe policies cannot be read safely; check permissions or repair the policy file.") from None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("policies"), dict) or len(data["policies"]) > MAX_POLICIES:
        raise ValueError("Invalid probe policy state.")
    policies = data["policies"]
    for key, policy in policies.items():
        if not isinstance(policy, dict) or key != _key(policy.get("scope"), policy.get("name")):
            raise ValueError("Invalid saved probe policy.")
        _validate(ctl, policy, existing=True)
    return policies


def _save(ctl, policies):
    text = json.dumps({"version": 1, "policies": policies}, ensure_ascii=False, indent=2) + "\n"
    if len(policies) > MAX_POLICIES or len(text.encode()) > MAX_STATE_BYTES:
        raise ValueError("Probe policy state is full; remove an unused policy first.")
    ctl._spool_write(_path(ctl), text)


def _lock(ctl):
    return ctl._file_lock(_path(ctl))


def list_policies(ctl):
    """Cached rows only: no listener metadata, subprocess or network access."""
    return [dict(p) for _, p in sorted(_load(ctl).items())]


def set_policy(ctl, scope, name, method, url, candidates=None, domains=None):
    policy = _validate(ctl, {"scope": scope, "name": name, "method": method, "url": url,
                             "candidates": candidates or [], "domains": domains or []})
    with _lock(ctl) as held:
        if not held:
            raise ValueError("Cannot lock probe policies; check routing control permissions.")
        policies = _load(ctl)
        old = policies.get(_key(scope, name), {})
        if old.get("applied_rule") and policy["domains"] != old.get("domains"):
            raise ValueError("Remove the selected site policy before changing its domains.")
        for field, default in (("selected", ""), ("last", {}), ("updated_at", 0)):
            policy[field] = old.get(field, default)
        for field in ("original_rule", "applied_rule"):
            if field in old:
                policy[field] = old[field]
        policies[_key(scope, name)] = policy
        _save(ctl, policies)
    return policy


def _endpoints(ctl):
    """Runtime-only credentials never enter policy state or test output."""
    try:
        metadata = json.loads(ctl.read_shared_text(ctl._runtime_file("xray-probes.json"), 64 * 1024))
    except FileNotFoundError:
        metadata = None
    except (OSError, ValueError):
        raise ValueError("Candidate listener metadata is unavailable or invalid.") from None
    if metadata is not None:
        if not isinstance(metadata, dict) or type(metadata.get("port")) is not int or not 1 <= metadata["port"] <= 65535 or not isinstance(metadata.get("users"), dict) or not isinstance(metadata.get("password"), str) or not metadata["password"]:
            raise ValueError("Invalid candidate listener metadata.")
        password = urllib.parse.quote(metadata["password"], safe="")
        return {tag: f"http://{urllib.parse.quote(user, safe='')}:{password}@127.0.0.1:{metadata['port']}"
                for tag, user in metadata["users"].items() if isinstance(user, str) and user}
    # autoProxy already exposes isolated per-outbound HTTP listeners.
    return {tag: endpoint for tag, endpoint in ctl._probe_exits() if endpoint and tag not in ("direct", "proxy", "block")}


def _remaining(end):
    remaining = end - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Probe deadline exceeded")
    return remaining


def _request(url, endpoint, end, media=False):
    parts = _url(url)
    proxy = urllib.parse.urlsplit(endpoint)
    if proxy.scheme != "http" or proxy.hostname != "127.0.0.1" or not proxy.port:
        raise ValueError("Unsupported candidate endpoint.")
    auth = {}
    if proxy.username is not None:
        credentials = f"{urllib.parse.unquote(proxy.username)}:{urllib.parse.unquote(proxy.password or '')}"
        auth["Proxy-Authorization"] = "Basic " + base64.b64encode(credentials.encode()).decode()
    connection = http.client.HTTPSConnection("127.0.0.1", proxy.port, timeout=_remaining(end))
    try:
        connection.set_tunnel(parts.hostname, 443, headers=auth)
        path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
        headers = {"User-Agent": "Mozilla/5.0 (compatible; proxy-ctl)", "Accept-Encoding": "identity"}
        if media:
            headers["Range"] = f"bytes=0-{SAMPLE_BYTES - 1}"
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status not in ((200, 206) if media else (200, 204)):
            raise ValueError(f"HTTP {response.status}; redirects and errors are not a passing probe.")
        if not media:
            return 0
        mime = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        if not mime.startswith(("video/", "audio/")) and mime != "application/octet-stream":
            raise ValueError("Media response has no media content type.")
        data = bytearray()
        while len(data) < SAMPLE_BYTES:
            connection.sock.settimeout(_remaining(end))
            chunk = response.read1(min(8192, SAMPLE_BYTES - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        _remaining(end)
        # Require both a media content type and a container signature, not an HTML denial page.
        mp4 = len(data) >= 12 and data[4:8] in (b"ftyp", b"styp", b"moof")
        webm = data[:4] == b"\x1aE\xdf\xa3"
        transport = len(data) >= 377 and data[0] == data[188] == data[376] == 0x47
        if not (mp4 or webm or transport):
            raise ValueError("Response is empty or not recognizable media data.")
        return len(data)
    finally:
        connection.close()


def _extract(ctl, url, endpoint, end):
    argv = [ctl.env("YT_DLP", "yt-dlp"), "--ignore-config", "--no-cache-dir", "--no-cookies",
            "--no-cookies-from-browser", "--no-netrc", "--no-playlist", "--skip-download", "--no-warnings",
            "--socket-timeout", "10", "--retries", "0", "--extractor-retries", "0",
            "--proxy", endpoint, "--format", "best[protocol=https][vcodec!=none]/bestvideo[protocol=https]",
            "--print", "%(url)s", "--", url]
    # stdout is a single selected URL; stderr can contain signed URLs and credentials.
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        completed = subprocess.run(argv, stdout=output, stderr=errors, timeout=_remaining(end), check=False)
        if completed.returncode:
            raise ValueError("Public video extraction failed (yt-dlp); no cookies were used.")
        output.seek(0)
        raw = output.read(8193)
    if len(raw) > 8192:
        raise ValueError("Extractor returned an oversized media URL.")
    media_url = raw.decode("utf-8").strip()
    parts = _url(media_url)
    if parts.hostname != "googlevideo.com" and not parts.hostname.endswith(".googlevideo.com"):
        raise ValueError("Extractor did not return a YouTube media host.")
    return media_url


def probe(ctl, policy, endpoint):
    start = time.monotonic()
    count = 0
    try:
        end = start + DEADLINE
        if policy["method"] == "youtube":
            media = _extract(ctl, policy["url"], endpoint, end)
            count = _request(media, endpoint, end, media=True)
            detail = "Public video media sample passed (this video only)."
        else:
            _request(policy["url"], endpoint, end)
            detail = "HTTPS request passed."
        ok = True
    except (OSError, ValueError, UnicodeError, http.client.HTTPException, subprocess.SubprocessError) as exc:
        ok = False
        # Do not publish library errors: they can embed proxy credentials or signed URLs.
        detail = str(exc) if isinstance(exc, ValueError) else "Probe failed or timed out."
    return {"ok": ok, "detail": detail, "elapsed_ms": round((time.monotonic() - start) * 1000),
            "checked_at": int(time.time()), "bytes": count}


def _site_rule(ctl, policy, target):
    name = "probe-" + hashlib.sha256(_key(policy["scope"], policy["name"]).encode()).hexdigest()[:20]
    rule = {"name": name, "target": target, "priority": -1000, "disabled": False}
    rule.update({kind: [] for kind in ctl.RULE_MATCH_KINDS})
    rule["domains"] = policy["domains"]
    return rule


def _apply(ctl, policy, target):
    if policy["scope"] == "app":
        return
    with ctl._file_lock(ctl._rules_path()) as held:
        if not held:
            raise ValueError("Cannot lock runtime routes; route was not changed.")
        rules = ctl._runtime_rules(writing=True)
        if policy["scope"] == "site":
            replacement = _site_rule(ctl, policy, target)
            current = next((r for r in rules if r["name"] == replacement["name"]), None)
            if current is not None and current != policy.get("applied_rule"):
                raise ValueError("Policy route was independently edited; remove or reconcile it first.")
        else:
            current = ctl._rule_find(rules, policy["name"])
            if policy.get("applied_rule") and current != policy["applied_rule"]:
                raise ValueError("Runtime rule was independently edited; route was not changed.")
            policy.setdefault("original_rule", copy.deepcopy(current))
            replacement = {**current, "target": target}
        original = copy.deepcopy(rules)
        rules = [r for r in rules if r["name"] != replacement["name"]] + [replacement]
        ctl._rules_save(rules)
        try:
            ctl._routing_apply()
        except BaseException:
            ctl._rules_save(original)
            ctl._routing_apply()
            raise
        policy["applied_rule"] = replacement


def run_policy(ctl, scope, name, candidate=None, select=False):
    key = _key(scope, name)
    with _lock(ctl) as held:
        if not held:
            raise ValueError("Cannot lock probe policies; check routing control permissions.")
        policies = _load(ctl)
        if key not in policies:
            raise ValueError("No saved probe policy with that scope and name.")
        policy = policies[key]
        endpoints = _endpoints(ctl)
        eligible = [t for t in policy["candidates"] or _tags(ctl) if t in _tags(ctl) and t in endpoints]
        if candidate is not None and candidate not in eligible:
            raise ValueError("Candidate is disabled, unknown, disallowed or has no isolated listener.")
        order = [candidate] if candidate else eligible
        current = policy.get("selected")
        if select and not candidate and current in order:
            order = [current] + [t for t in order if t != current]
        results, winner = {}, ""
        for tag in order:
            result = probe(ctl, policy, endpoints[tag])
            results[tag] = result
            if select and result["ok"]:
                winner = tag
                break
        policy["last"] = results
        policy["updated_at"] = int(time.time())
        if winner:
            _apply(ctl, policy, winner)
            policy["selected"] = winner
        _save(ctl, policies)
    return {"scope": scope, "name": name, "selected": policy.get("selected", ""),
            "ok": bool(winner) if select else any(r["ok"] for r in results.values()), "last": results}


def remove_policy(ctl, scope, name):
    key = _key(scope, name)
    with _lock(ctl) as held:
        if not held:
            raise ValueError("Cannot lock probe policies.")
        policies = _load(ctl)
        if key not in policies:
            raise ValueError("No saved probe policy with that scope and name.")
        policy = policies[key]
        applied = policy.get("applied_rule")
        if applied:
            with ctl._file_lock(ctl._rules_path()) as route_held:
                if not route_held:
                    raise ValueError("Cannot lock runtime routes.")
                rules = ctl._runtime_rules(writing=True)
                current = next((r for r in rules if r["name"] == applied["name"]), None)
                if current == applied:
                    restored = [r for r in rules if r["name"] != applied["name"]]
                    if policy.get("original_rule"):
                        restored.append(policy["original_rule"])
                    ctl._rules_save(restored)
                    try:
                        ctl._routing_apply()
                    except BaseException:
                        ctl._rules_save(rules)
                        ctl._routing_apply()
                        raise
        del policies[key]
        _save(ctl, policies)


def app_selection(ctl, profile):
    policy = _load(ctl).get(_key("app", profile))
    if policy is None:
        return ""
    tag = policy.get("selected")
    if not tag or tag not in _tags(ctl) or (policy["candidates"] and tag not in policy["candidates"]):
        raise ValueError("App has a probe policy but no eligible selected proxy; run proxy-ctl probes select app " + profile)
    active = ctl._active_global_proxy()
    if active:
        raise ValueError(f"{active}.service prevents enforcing app '{profile}' probe selection; stop the global tunnel before managed launch.")
    return tag


def command(ctl, *args):
    try:
        verb, *rest = args or ("list",)
        if verb == "list" and rest in ([], ["--json"]):
            rows = list_policies(ctl)
            if rest:
                print(json.dumps(rows, ensure_ascii=False))
            else:
                for p in rows:
                    print(f"{p['scope']} {p['name']}: {p['method']} {p['url']} -> {p.get('selected') or '(unselected)'}")
            return
        if verb == "set":
            parser = argparse.ArgumentParser(prog="proxy-ctl probes set", allow_abbrev=False)
            parser.add_argument("scope", choices=("site", "rule", "app"))
            parser.add_argument("name")
            parser.add_argument("--method", choices=METHODS, required=True)
            parser.add_argument("--url", required=True)
            parser.add_argument("--candidates", default="")
            parser.add_argument("--domains", default="")
            opts = parser.parse_args(rest)
            policy = set_policy(ctl, opts.scope, opts.name, opts.method, opts.url,
                                opts.candidates.split(",") if opts.candidates else [],
                                opts.domains.split(",") if opts.domains else [])
            print(json.dumps(policy, ensure_ascii=False))
            return
        if verb in ("test", "select") and len(rest) in (2, 3):
            result = run_policy(ctl, *rest[:2], candidate=rest[2] if len(rest) == 3 else None, select=verb == "select")
            print(json.dumps(result, ensure_ascii=False))
            if not result["ok"]:
                ctl.die("No passing candidate; existing route retained.")
            return
        if verb == "refresh" and len(rest) in (0, 2):
            targets = [tuple(rest)] if rest else [(p["scope"], p["name"]) for p in list_policies(ctl)]
            results = [run_policy(ctl, *target, select=True) for target in targets]
            print(json.dumps(results, ensure_ascii=False))
            if any(not r["ok"] for r in results):
                ctl.die("Some policies have no passing candidate; their existing routes were retained.")
            return
        if verb == "rm" and len(rest) == 2:
            remove_policy(ctl, *rest)
            print("Removed probe policy.")
            return
        ctl.usage(USAGE)
    except (ValueError, OSError) as exc:
        ctl.die(str(exc))
