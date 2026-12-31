"""proxy-ctl: control proxy-suite services and inspect their runtime state.

Configuration arrives through the environment the Nix wrapper sets.
"""

import base64
import contextlib
import datetime
import errno
import fcntl
import getpass
import hashlib
import http.client
import importlib
import io
import ipaddress
import json
import math
import os
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

ALL_SERVICES = [
    "proxy-suite-socks",
    "proxy-suite-tproxy",
    "proxy-suite-tun",
    "proxy-suite-killswitch",
    "proxy-suite-inbounds",
    "proxy-suite-inbounds-sing-box",
    "proxy-suite-ssh-proxy",
    "proxy-suite-warp",
    "proxy-suite-warp-tunnel",
    "proxy-suite-tor",
    "proxy-suite-mitm",
    "proxy-suite-tg-ws-proxy",
    "proxy-suite-zapret",
    "proxy-suite-zapret-vm-exempt",
]

RESTART_SERVICES = [
    "proxy-suite-tproxy",
    "proxy-suite-tun",
    "proxy-suite-inbounds",
    "proxy-suite-ssh-proxy",
    "proxy-suite-warp-tunnel",
    "proxy-suite-tor",
    "proxy-suite-mitm",
    "proxy-suite-tg-ws-proxy",
    "proxy-suite-zapret",
]

HELP = """\
Usage: proxy-ctl <group> [verb] [args]
A group alone shows its status or list.
Groups with on|off also take toggle and restart.
Changes and secrets need root or the userControl group.

  status [--json]                        services and routing mode (--tray: deprecated)
  restart [unit...]                      restart running services, or only the units named
  start <unit...>                        start the units named
  stop <unit...>                         stop the units named
                                         (names as status lists them, proxy-suite- optional;
                                         a unit with a group goes through it: stop socks is
                                         proxy off, which takes tun and tproxy along)
  logs [unit...]                         follow logs (default: all proxy-suite units); in a
                                         terminal, in lnav: scroll back, G follows, q quits
  where <domain>                         how a domain is routed right now
  doctor [--quick] [--fix] [--json] [--quiet]
                                         is the proxy, its DNS and its pin working; --fix re-pins
                                         the first healthy outbound when the pin is intercepted
                                         (run from a timer); --quiet: print only what it fixed
  debug conns [--backend socks|tun|per-app-tun] [--host <domain|address>]... [--inbound <tag>]...
              [--stall <s>] [--interval <s>]
                                         the backend's connections as they open, stall and
                                         close, with their rule, exit and bytes (needs root or
                                         the secrets scope); --host, --inbound: only these;
                                         --backend tun, per-app-tun: the TUN ones (root, and
                                         debug.connectionLog on)

  proxy [status|on|off]                  local proxy
  proxy outbounds [list]                 outbounds, their source, and the current pick
  proxy outbounds add [tag] <url|json|-> [--detour <tag>] [--fragment] [--mux <h2mux|smux|yamux>]
                                         add an outbound from a link or JSON (-: stdin);
                                         --detour: connect through another outbound;
                                         --fragment: split its TLS ClientHello; --mux:
                                         multiplex its connections (the server must too)
  proxy outbounds add [tag] <vpn://…|file.conf|-> [--container <name>]
                                         add an AmneziaWG outbound (runs in wireproxy)
  proxy outbounds chain <tag> <through-tag> [new tag]
                                         add a copy of an outbound that connects through another
  proxy outbounds rm <tag>               remove a runtime outbound
  proxy outbounds disable|enable <tag>   exclude from automatic use (selection, autoProxy), or undo
  proxy outbounds test [tag...] [--ping] [--delay] [--download] [--tls]
                                         test ping, delay, download speed (default: ping, delay);
                                         --tls: handshake each entrypoint with its SNI, CA-verified
                                         (sees a DPI-blocked server a TCP ping still reaches)
  proxy outbounds check [tag]             test HTTPS through this exit (defaults to the pin)
  proxy outbounds rank [tag...] [--select]
                                         rank by latency (delay, then ping); --select pins the fastest
                                         healthy outbound (proxy.preActivationCheck)
  proxy outbounds link <tag> [--qr|--json|--config]
                                         its link, QR code, JSON, or client config
  proxy pin [tag] [--in <group>]         always use this outbound (no tag: pick from a menu);
                                         --in: hold a group on one of its members;
                                         --check|--no-check: the pre-activation health gate;
                                         --force: pin even when the check fails
  proxy unpin [--in <group>]             go back to automatic selection
  proxy groups [list]                    outbound groups, their members, and what each uses
  proxy groups add <tag> [member...] [--sub <sub>]... [--match <pattern>]...
               [--strategy failover|urltest|selector] [--no-failback] [--interval <d>]
                                         add a group (failover by default)
  proxy groups rm <tag>                  remove a group added with groups add
  proxy groups members <tag> add|rm <member...>
  proxy groups members <tag> set [member...]
                                         exactly these members, in this order
  proxy groups strategy <tag> failover|urltest|selector
  proxy groups repin <tag> [--force]     re-test the members, pin the fastest healthy one
                                         (--force: over a pin; --json: for the front ends)
  proxy priority [list]                  the top level in the order it is picked in
  proxy priority <tag> <n>|up|down|--clear
                                         lower goes first; up/down renumbers the top level
  proxy mode [default|whitelist|blacklist|all-proxy|all-bypass]
                                         show or override the routing mode
  proxy rules [list]                     routing rules, the configuration's and runtime ones,
                                         in the order they are checked
  proxy rules add <target> <match...> [--name <name>] [--priority <n>]
                                         send domains, addresses, full:x (that name alone),
                                         keyword:x, regexp:x, geosite:x, geoip:x, ruleset:x
                                         or asn:N (an operator's every address) to proxy,
                                         direct, block or an outbound; no --name: the
                                         rule named after the target, extended (priority 50:
                                         ahead of the configuration's, at 100 to 500)
  proxy rules import <happ://routing/add/…|json|-> [--name <name>] [--replace] [--set-mode]
                                         a Happ routing profile as rules (happ-<name>-block,
                                         -direct, -proxy, ahead of the configuration's);
                                         --replace: again over an earlier import;
                                         --set-mode: its GlobalProxy as the route mode
  proxy rules matches <name> add|rm <match...>
  proxy rules matches <name> set [match...]
                                         exactly these matches
  proxy rules target <name> <target>
  proxy rules priority <name> <n>|up|down
                                         lower goes first; up/down moves past the next row
  proxy rules disable|enable|rm <name>
  proxy subs [list|update] [--json]      subscriptions, their traffic and expiry; update
                                         refetches them all now
  proxy subs show <tag> [--json]         one subscription: what its server says of it
                                         (title, traffic, expiry, announcement), when it is
                                         refetched, how it is fetched
  proxy subs add [tag] <url|-> [--ua <user-agent>]... [--device-info] [--interval <span>]
                                         add a subscription (no tag: named after its host;
                                         -: stdin); --ua: fetch with these, in turn until one
                                         gets entries; --device-info: send the HWID and
                                         system; --interval: refetch this often (default: as
                                         its server asks); --fragment, --mux: as for outbounds
  proxy subs rm <tag>                    remove a runtime subscription
  proxy subs link <tag> [--qr]           its URL
  proxy rulesets [list|update]           rule sets and ASN address lists, and when they were
                                         fetched; update refetches
  proxy config [--raw]                   client config to use elsewhere; --raw: as running
  proxy tun [status|on|off]              global TUN mode
  proxy tproxy [status|on|off]           global TProxy mode
  proxy auto [list]                      what autoProxy routed, and through which exit
  proxy auto probe <domain>[/path] [--json] [--keep-going] [--exits a,b | --via tag]
                                         find an exit that reaches a domain
  proxy auto learn <domain>              probe now, and route it if an exit works
  proxy auto forget <domain>             forget it (direct until learned again)
  proxy auto relearn <domain>            forget it and probe again now
  proxy auto clear                       forget everything learned
  proxy auto queue [count]               destinations waiting to be probed

  zapret [status|on|off]                 DPI bypass
  zapret auto [list]                     sites zapret2 learned as blocked
  zapret auto add|forget|exclude <domain>
                                         treat a site as blocked, forget it, or never touch it
  zapret auto unpin|include <domain>     undo add or exclude
  zapret auto retry <domain|ip>          give zapret2 another try where it sent the proxy
  zapret auto clear                      forget learned sites and strategies
  zapret cutoff [status]                 networks cut off at 16 KB, and names that pass
  zapret cutoff probe                    probe again now

  awg [list]                             AmneziaWG profiles
  awg on <profile> | off [profile] | toggle [profile] | restart [profile]
  awg add [name] <vpn://…|file.conf|-> [--container <name>]
                                         add a global profile (-: stdin)
  awg rm <profile>                       remove a profile added with awg add

  killswitch [status|on|off]             block traffic outside the global tunnel;
                                         stays on until turned off here or with the tunnel

  ssh [status|on|off]                    SSH tunnel
  warp [status|on|off] [device]          WARP tunnel (every device, or the one named)
  tor [status|on|off]                    Tor
  tor newnym                             new circuits for new connections
  mitm [status|on|off]                   mitmproxy: reads the HTTP requests inside TLS
  mitm upstream [outbound]               where what it read leaves: proxy, direct or an outbound
  mitm hosts [add|rm <domain>...]        sites sent through it, wherever they come from
  mitm all [on|off]                      send it what no routing rule decides
  mitm ignore [add|rm <domain>...]       sites passed on undecrypted (pinned certificates)
  mitm web [on|off]                      mitmweb's address, or switch it on or off
  mitm flows [on|off]                    keep every request and answer on disk
  mitm requests [on|off|--addon]         log a line of JSON per request, for jq; or the
                                         addon that writes them, for mitmdump -s
  mitm requests follow [--all] [--bodies]
                                         those lines on stdout as they come: from now, or
                                         from the start; for > file.jsonl or | jq. With
                                         --bodies the whole requests, as mitmproxy's flows,
                                         for | mitmdump -nr - -s your_addon.py
  mitm requests bodies [on|off]          write the whole requests, for follow --bodies
  mitm ca [--path|--bundle|--android|--env]
                                         its CA: the certificate, where it is, or the
                                         variables that make a program trust it
  mitm listener                          the proxy to point programs and devices at
  mitm run -- <cmd> [args]               run a command through it, trusting its CA; a browser
                                         in a profile of its own
  mitm attach [--modify] -- <mitmdump|mitmproxy|mitmweb> [args]
                                         your own mitmdump's addons on its flows as they come,
                                         TCP and UDP; with --modify what they change is sent on
  mitm addon [list|load <file.py> [--set <o>=<v>]...|unload <name>]
                                         addons mitmproxy itself runs, as its own user (root)
  tg [status|on|off]                     Telegram proxy
  wl [list]                              whitelist-bypass creators and joiners
  wl link <creator> [--qr]               the call link for its joiner
  wl auth <creator> [file|-]             replace its login: cookies, or prompt (DION, Bitrix)
  wl join <joiner> <link|->              set the call to join
  wl new <creator>                       start a new call
  wl on|off|toggle|restart [name]        one creator or joiner, or all

  apps [list]                            per-app routing profiles
  apps run <profile> -- <cmd> [args]     run a command through a profile
  apps run --via <outbound> -- <cmd>     run a command through one outbound
                                         (--route tun|tproxy picks the method)
  apps add <name> [--route r] [--via o]  add a profile without a rebuild
  apps rm <name>                         remove one added that way

  inbounds [list]                        server inbounds
  inbounds link <tag> [user] [--onion|--variant=<name>] [--qr|--json]
                                         share link or client JSON; --onion: via the onion
                                         service; --variant: one of the listener's shareVariants
  inbounds link <tag> [user] --config [--qr]
                                         AmneziaWG client .conf or its QR code
  inbounds link <tag> --server-json      the server's inbound JSON
  inbounds sub [user] [--qr]             subscription users, or one user's URL
  inbounds stats [days] [--by user|inbound|outbound]
                                         traffic by user, listener or exit
  inbounds users [list]                  users: order, serverSource address, listeners
                                         (the rest below needs inbounds.runtime)
  inbounds users add <name> [--order N] [--listener <tag>]...
                                         add a user at runtime, with generated secrets
  inbounds users rm <name>               remove a runtime user
  inbounds users order <name> <N>        a runtime user's order (serverSource number)
  inbounds bind|unbind <user> <tag>      put a user on a listener, or take it off
                                         (a runtime user, or a runtime listener)
  inbounds users listeners <user> [tag...]
                                         put a user on exactly these listeners
  inbounds users on <tag> [user...]      put exactly these users on a listener
  inbounds add <tag> <type> [--port N] [--via V] [--transport T] [--path P] [--host H]
      [--reality SNI[,SNI]] [--tls <cert>] [--alpn a,b] [--flow vision] [--method M]
      [--listen A] [--user U]... [more: see inbounds add --help]
                                         add a listener at runtime
  inbounds add <tag> <file.json|->       add one from JSON shaped like inbounds.listeners.<tag>
  inbounds rm <tag>                      remove a runtime listener
  inbounds show <tag>                    a runtime listener's JSON
  inbounds online                        who is online, and when others were last seen

  With inbounds.manager (users' policies; the API proxy-ctl and bots use):
  inbounds users [list] [--json]         users, whether they may connect, traffic, expiry
  inbounds users show <name> [--json]    one user: policy, traffic, online, subscription
  inbounds users add <name> [...] [policy flags]
                                         add a runtime user with a policy
  inbounds users set <name> [--expires 2026-12-31|+30d] [--on-hold 30d] [--traffic 50G]
      [--period monthly] [--ips 2] [--speed 20M/5M] [--enable|--disable] [--meta key=value]...
                                         change a user's policy (declared users too);
                                         --on-hold: a term that starts on the first connection
  inbounds users unset <name> <expires|hold|traffic|period|ips|speed|meta|enabled>...
                                         back to the config's value, or none
  inbounds users enable|disable <name>   switch a user on or off
  inbounds users reset <name>            start their traffic over
  inbounds users extend <name> 30d [--reset]
                                         move the expiry on (from now, or from it if later;
                                         on hold: a longer term); --reset: traffic anew too
  inbounds users extend <name> --until <time> [--reset]
  inbounds users rotate-sub <name>       a new subscription URL, the old one stops answering
  inbounds bans [rm <address>]           addresses banned past a user's ipLimit
  inbounds export [file] [--no-stats]    users, policies, keys and traffic, to move them
  inbounds import <file|-> [--replace]   take them in on this server
  inbounds events [N]                    what the manager did and told its webhooks
"""

ROUTE_MODES = ["whitelist", "blacklist", "all-proxy", "all-bypass"]
ROUTE_MODE_LABELS = {
    "whitelist": "Whitelist (direct by default)",
    "blacklist": "Blacklist (proxy by default)",
    "all-proxy": "All Proxy (override)",
    "all-bypass": "All Bypass (override)",
}

# `inbounds add`: the listener types and flags scripts/inbound_runtime.py takes.
INBOUND_TYPES = ("vless", "vmess", "trojan", "hysteria2", "shadowsocks", "socks", "http")
INBOUND_ADD_FLAGS = {
    "--port": "port, from inbounds.runtime.ports",
    "--listen": "listening address (default ::)",
    "--via": "where its traffic exits",
    "--transport": "raw, ws, grpc, httpupgrade or xhttp",
    "--path": "ws, httpupgrade or xhttp path",
    "--host": "expected Host header",
    "--mode": "xhttp mode",
    "--service-name": "gRPC service name",
    "--reality": "REALITY server names, comma-separated",
    "--reality-dest": "REALITY dest host:port",
    "--short-id": "REALITY short ID",
    "--tls": "a certificate from inbounds.runtime.tlsCertificates",
    "--alpn": "ALPN, comma-separated",
    "--sni": "SNI in share links",
    "--flow": "vless flow (vision)",
    "--method": "shadowsocks cipher",
    "--share-port": "port in share links",
    "--share-address": "address in share links",
    "--fingerprint": "browser fingerprint in share links (fp)",
    "--order": "position in links and subscriptions",
    "--masquerade": "hysteria2: site shown to anything else",
    "--keep-host": "hysteria2: pass --masquerade the name asked for (this host's own web server)",
    "--x-forwarded": "hysteria2: tell --masquerade the client's address (this host's own web server)",
    "--salamander": "hysteria2: Salamander obfuscation",
    "--encryption": "vless: VLESS Encryption, no TLS needed (XRay clients only)",
    "--user": "a user it accepts",
}

# A hostname: it lands in root-owned files and then in URLs.
HOSTNAME = re.compile(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


# --- plumbing -----------------------------------------------------------------


def env(name, default=""):
    return os.environ.get(name) or default


def die(message, status=1):
    sys.stdout.flush()
    print(message, file=sys.stderr)
    sys.exit(status)


def usage(text):
    die(f"Usage: proxy-ctl {text}")


def _s(value):
    """A JSON value the way `jq -r` prints it."""
    return value if isinstance(value, str) else json.dumps(value)


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def require_enabled(variable, feature):
    """Refuses when the module did not build this feature in."""
    if env(variable) != "1":
        die(f"{feature} is not enabled in this configuration.")


def read_json_or(path, fallback):
    """The JSON at path, or fallback when it is missing, unreadable or not JSON."""
    try:
        value = read_json(path)
    except (OSError, ValueError):
        return fallback
    return value if isinstance(value, type(fallback)) else fallback


def read_text(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


# Lists the zapret and outbounds groups write to: zapret's learned hosts run to thousands of
# lines, never to this.
SHARED_TEXT_MAX_BYTES = 16 * 1024 * 1024


def read_shared_text(path, limit=SHARED_TEXT_MAX_BYTES):
    """A file in a directory a group writes to: regular, not through a symlink, at most limit
    bytes, else OSError. A member's link, FIFO or /dev/zero must not be read by root's run."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", path)
        data = f.read(limit + 1)
    if len(data) > limit:
        raise OSError(errno.EFBIG, "file too large", path)
    return data.decode("utf-8", errors="replace")


def lines(text):
    """Lines the way awk and grep see them: a missing final newline is fine."""
    if not text:
        return []
    parts = text.split("\n")
    return parts[:-1] if text.endswith("\n") else parts


def readable(path):
    return bool(path) and os.access(path, os.R_OK)


def privileged():
    """Whether the services run as root: off on rootless hosts (home-manager, nix-on-droid)."""
    return env("PRIVILEGED", "1") == "1"


def service_manager():
    """What runs the units: systemd, systemd-user (home-manager), or supervisor (nix-on-droid)."""
    return env("SERVICE_MANAGER", "systemd")


def state_dir():
    return env("STATE_DIR", "/var/lib/proxy-suite")


def runtime_dir():
    """The parent of the units' runtime directories (proxy-suite-socks, ...)."""
    return env("RUNTIME_DIR", "/run")


def ask_group():
    """What lets a refused user in: root, or userControl's group with the scope for it."""
    if not privileged():
        return "check its owner and permissions"
    primary = env("USER_CONTROL_GROUP", "proxy-suite")
    # userControl.groups too, each with scopes of its own: whichever holds the one needed.
    try:
        groups = [primary] + sorted(g for g in json.loads(env("USER_CONTROL_GROUPS") or "{}") if g != primary)
    except (ValueError, TypeError):
        groups = [primary]
    if len(groups) == 1:
        return f"join the {primary} group, or re-run with sudo"
    return f"join a userControl group whose scopes allow it ({', '.join(groups)}), or re-run with sudo"


def denied(path, what="read"):
    die(f"Cannot {what} {path} - {ask_group()}.")


def _spool_write(path, text="", mode=0o640):
    """Replaces path whole, 0640 by default, in a directory userControl's group may write to.

    Through a new file renamed over it: a symlink a member left at path is replaced rather
    than followed, so proxy-ctl run as root never writes where it points. The file takes
    the directory's group (the spools are setgid). Raises OSError.
    """
    fd, tmp = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            # By fd: a member may swap tmp for a symlink before a chmod by path.
            os.fchmod(f.fileno(), mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


LOCK_WAIT = 10


def _lock_path(path):
    return os.path.join(os.path.dirname(path) or ".", f".{os.path.basename(path)}.lock")


@contextlib.contextmanager
def _file_lock(path):
    """flock on .<name>.lock over a read-modify-write of path, so two proxy-ctl don't drop each
    other's change. Yields whether it is held: no lock file to be had means unlocked, as before."""
    lock = _lock_path(path)
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        # Read-only and O_NOFOLLOW: flock needs no more, and the directory may be the group's.
        try:
            fd = os.open(lock, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o660)
        except OSError:
            yield False
            return
        try:
            held = False
            while not held:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held = True
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        die(f"Something else is still changing {path} (it holds {lock}); try again.")
                    time.sleep(0.05)
                except OSError:
                    break  # a lock flock refuses: unlocked, as without one
            # Removed by its holder meanwhile (groups rm): lock the one there now instead.
            if held and not _same_file(fd, lock):
                continue
            yield held
            return
        finally:
            os.close(fd)


def _same_file(fd, path):
    try:
        st, fst = os.stat(path, follow_symlinks=False), os.fstat(fd)
    except OSError:
        return False
    return (st.st_dev, st.st_ino) == (fst.st_dev, fst.st_ino)


def _run(argv, capture=False, quiet=False, stdin=None):
    """Runs argv; (exit status, stdout if captured). A missing binary is 127."""
    sys.stdout.flush()
    try:
        p = subprocess.run(
            argv,
            input=stdin,
            stdout=subprocess.PIPE if capture else (subprocess.DEVNULL if quiet else None),
            stderr=subprocess.DEVNULL if quiet else None,
            text=True,
        )
    except OSError:
        return 127, ""
    return p.returncode, p.stdout or ""


def _run_foreground(argv, env=None):
    """Waits on argv the way a shell does: Ctrl-C is the child's to handle."""
    sys.stdout.flush()
    try:
        p = subprocess.Popen(argv, env=env)
    except OSError:
        return 127
    old = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        return p.wait()
    finally:
        signal.signal(signal.SIGINT, old)


def _exec(argv):
    sys.stdout.flush()
    try:
        os.execvp(argv[0], argv)
    except OSError as e:
        die(f"proxy-ctl: {argv[0]}: {e.strerror}", 126 if isinstance(e, PermissionError) else 127)


def _manager_argv(tool, args):
    """tool (systemctl, journalctl) with args, aimed at the manager that runs the units.

    Under systemd-user every unit is a user unit, so a --user of the caller's is redundant.
    Without systemd (nix-on-droid), proxy-suitectl answers both.
    """
    if service_manager() == "systemd-user":
        return [tool, "--user", *(a for a in args if a != "--user")]
    if service_manager() == "supervisor":
        ctl = env("SUPERVISOR_CTL", "proxy-suitectl")
        rest = [a for a in args if a != "--user"]
        return [ctl, "journal", *rest] if tool == "journalctl" else [ctl, *rest]
    return [tool, *args]


def systemctl(*args, capture=False, quiet=False):
    return _run(_manager_argv("systemctl", args), capture=capture, quiet=quiet)


def journal_hint(unit, count=None):
    """The command that shows unit's log, for messages."""
    return " ".join(_manager_argv("journalctl", ["-u", unit, *(["-n", str(count)] if count else [])]))


def must(*args):
    """systemctl that ends proxy-ctl with its status when it fails."""
    status, _ = systemctl(*args)
    if status:
        sys.exit(status)


def svc_exists(unit):
    return systemctl("cat", unit, quiet=True)[0] == 0


def svc_active(unit):
    return systemctl("is-active", "--quiet", unit)[0] == 0


def svc_state(unit):
    return systemctl("is-active", unit, capture=True, quiet=True)[1].rstrip("\n")


def _bool(value):
    return "true" if value else "false"


def _flip(unit, verb="status"):
    """toggle as on or off, for the state unit is in now; any other verb as it is."""
    if verb == "toggle":
        return "off" if svc_active(unit) else "on"
    return verb


def _toggle(unit, name, verb="status", *_):
    if not svc_exists(unit):
        die(f"{name} is not enabled in this configuration.")
    verb = _flip(unit, verb)
    if verb == "status":
        # is-active's code too, as systemctl gives it (3: not active): `if proxy-ctl tor status` works.
        status, _ = systemctl("is-active", unit)
        if status:
            sys.exit(status)
    elif verb == "on":
        must("start", unit)
    elif verb == "off":
        must("stop", unit)
    elif verb == "restart":
        must("restart", unit)
    else:
        usage(f"{name} [status|on|off|toggle|restart]")


def _warp_devices_listed():
    """[(tag, unit)] as WARP_DEVICES lists them: none from a wrapper from before it."""
    try:
        devices = json.loads(env("WARP_DEVICES", "[]"))
    except ValueError:
        devices = []
    if not isinstance(devices, list):
        return []
    return [(_s(d["tag"]), _s(d["unit"])) for d in devices if isinstance(d, dict) and d.get("tag") and d.get("unit")]


def _warp_devices():
    """[(tag, unit)] of the WARP devices behind outbounds: their sing-box tunnels or AmneziaWG profiles.

    A global "warp" profile belongs to `awg on warp`, not here.
    """
    listed = _warp_devices_listed()
    if listed:
        return listed
    # A wrapper from before WARP_DEVICES: the one device there was.
    awg = _awg_service("warp")
    if "warp" not in _awg_profiles() and svc_exists(awg):
        return [("warp", awg)]
    return [("warp", "proxy-suite-warp-tunnel")]


def cmd_warp(*args):
    """warp [status|on|off|toggle|restart] [device]: every device, or the one named."""
    devices = _warp_devices()
    tags = [t for t, _ in devices]
    args = list(args)
    if args and args[-1] in tags and args[-1] not in ("status", "on", "off", "toggle", "restart"):
        tag = args.pop()
        devices = [(t, u) for t, u in devices if t == tag]
    if len(args) > 1:
        usage(f"warp [status|on|off|toggle|restart] [{'|'.join(tags)}]")
    if len(devices) == 1:
        _toggle(devices[0][1], "warp", *args)
        return
    verb = args[0] if args else "status"
    states = []
    for tag, unit in devices:
        if verb == "status":
            state = systemctl("is-active", unit, capture=True, quiet=True)[1].strip() or "inactive"
            states.append(state)
            print(f"{tag:<16} {state}")
        else:
            print(f"{tag}:", flush=True)
            _toggle(unit, tag, verb)
    # As `systemctl is-active` with several units: 0 when any is active, else 3.
    if verb == "status" and "active" not in states:
        sys.exit(3)


def _tor_control(*commands):
    """Replies to commands on Tor's control socket, one list of lines per command.

    The socket authenticates by who can open it: root, and Tor's own user. Not the
    userControl group, which could publish any loopback port as an onion service with it.
    """
    path = env("TOR_CONTROL_SOCKET", f"{runtime_dir()}/proxy-suite-tor/control/socket")
    replies = []
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            sock.connect(path)
            stream = sock.makefile("rwb")
            for command in ("AUTHENTICATE", *commands):
                stream.write(command.encode("ascii") + b"\r\n")
                stream.flush()
                lines = []
                while True:
                    line = stream.readline()
                    if not line:
                        die("Tor closed its control connection.")
                    line = line.decode("utf-8", "replace").rstrip("\r\n")
                    lines.append(line)
                    # "250-" and "250+" continue a reply; "250 " ends it.
                    if len(line) >= 4 and line[3] == " ":
                        break
                if not lines[-1].startswith("250"):
                    die(f"Tor refused {command.split()[0]}: {lines[-1]}")
                replies.append(lines)
    except PermissionError:
        denied(path, "open")
    except (FileNotFoundError, ConnectionRefusedError):
        die("Tor is not running: no control socket.")
    except OSError as exc:
        die(f"Cannot talk to Tor: {exc}")
    return replies[1:]


def _tor_bootstrap():
    """Tor's bootstrap progress, as "100% (Done)"."""
    line = _tor_control("GETINFO status/bootstrap-phase")[0][0]
    progress = re.search(r"PROGRESS=(\d+)", line)
    summary = re.search(r'SUMMARY="((?:[^"\\]|\\.)*)"', line)
    if not progress:
        return line
    return f"{progress.group(1)}%" + (f" ({summary.group(1)})" if summary else "")


def cmd_tor(verb="status", *args):
    unit = "proxy-suite-tor"
    if verb == "newnym":
        if not svc_exists(unit):
            die("tor is not enabled in this configuration.")
        if env("PRIVILEGED") == "1" and os.geteuid() != 0:
            # The group's way in, polkit's "services" scope: a root unit that asks Tor.
            must("start", "proxy-suite-tor-newnym.service")
        else:
            _tor_control("SIGNAL NEWNYM")
        print("New connections take new circuits (Tor allows this once every 10 seconds).")
        return
    if verb not in ("status", "on", "off", "toggle", "restart"):
        usage("tor [status|on|off|toggle|restart|newnym]")
    _toggle(unit, "tor", verb, *args)
    if verb == "status" and svc_active(unit):
        # Extra detail: the unit's state stands without it, for a user outside the group
        # or a Tor that has not opened its socket yet. The reason is on stderr.
        try:
            print(f"bootstrap {_tor_bootstrap()}")
        except SystemExit:
            print("bootstrap unknown")


def _emit(text, qr):
    """Prints text, or its QR code."""
    if not qr:
        print(text)
        return
    status, _ = _run(["qrencode", "-t", "ANSIUTF8"], stdin=text)
    if status:
        sys.exit(status)


def _json_list(path):
    return [_s(x) for x in read_json_or(path, [])]


def _sub_tags():
    return _json_list(env("SUB_TAGS_FILE"))


def _awg_profiles():
    """Global AmneziaWG profiles: the declared ones, then those added with `awg add`."""
    declared = _awg_declared()
    return declared + [p for p in _awg_runtime_profiles() if p not in declared]


def _awg_declared():
    return _json_list(env("AWG_PROFILES_FILE"))


def _awg_added(profile):
    """Whether a profile was added with `awg add` (a declared one of that name wins)."""
    return profile in _awg_runtime_profiles() and profile not in _awg_declared()


def _awg_runtime_dir():
    return env("AWG_RUNTIME_DIR", f"{state_dir()}/amneziawg.d")


def _awg_runtime_profiles():
    """Profiles added with `awg add`: <name>.conf in a listable dir, each file root-only."""
    if env("AWG_RUNTIME_GLOBAL") != "1":
        return []
    try:
        names = os.listdir(_awg_runtime_dir())
    except OSError:
        return []
    return sorted(n.removesuffix(".conf") for n in names if n.endswith(".conf") and AWG_NAME.fullmatch(n.removesuffix(".conf")))


# --- completion ---------------------------------------------------------------
#
# Candidates for the words already typed, one per line as word<TAB>description.
# The tree lives here, next to HELP, not in the completion files. A node offers
# its words and args until a positional is typed (always, when it repeats), and
# its flags until each is typed.

TOGGLE = {
    "status": "is it running",
    "on": "start it",
    "off": "stop it",
    "toggle": "start it if stopped, stop it if running",
    "restart": "stop it and start it again",
}

# The pre-activation health gate's flags: shared by every gated command.
GATE_FLAGS = ("--check", "--no-check", "--force")
GATE_FLAG_HELP = {
    "--check": "gate this activation on the outbound's health",
    "--no-check": "skip the pre-activation health check",
    "--force": "activate even when the health check fails",
}


def _outbound_choices():
    sources = _outbound_inventory().get("sources") or {}
    return {tag: _s(sources.get(tag) or "") for tag in _outbound_tags()}


def _group_choices():
    return {g: f"group: {_s(i.get('strategy') or 'failover')}" for g, i in _outbound_groups().items()}


def _inbound_link_choices():
    links = read_json(env("INBOUNDS_LINKS_FILE"))
    return dict(sorted((_s(x["tag"]), f"{_s(x.get('type', ''))} {_s(x.get('port', ''))}".strip()) for x in links))


def _autoproxy_choices():
    domains = read_json(os.path.join(_autoproxy_dir(), "state.json")).get("domains") or {}
    return {d: f"via {_s(v['exit'])}" if isinstance(v, dict) and "exit" in v else "" for d, v in sorted(domains.items())}


def _names(values):
    return dict.fromkeys(values, "")


COMPLETE = {
    "": {
        "words": {
            "status": "services and routing mode",
            "restart": "restart active services, or the ones named",
            "start": "start the services named",
            "stop": "stop the services named",
            "logs": "follow logs",
            "where": "how a host is routed right now",
            "proxy": "local proxy backend",
            "zapret": "DPI bypass",
            "awg": "AmneziaWG profiles",
            "killswitch": "reject traffic outside the global tunnel",
            "ssh": "SSH SOCKS5 tunnel",
            "warp": "WARP tunnel behind the warp outbound",
            "tor": "Tor, behind the tor outbound and the onion service",
            "mitm": "mitmproxy: read the requests inside TLS",
            "tg": "Telegram WebSocket proxy",
            "wl": "whitelist-bypass creators and joiners",
            "apps": "per-app routing profiles",
            "inbounds": "server inbounds",
            "debug": "troubleshooting views",
            "help": "usage",
        }
    },
    "debug": {"words": {"conns": "connections as they open, stall and close"}},
    "debug conns": {
        "flags": {
            "--backend": "socks (default), tun or per-app-tun",
            "--host": "only this domain, its subdomains, or this address",
            "--inbound": "only listeners whose tag starts with this (tproxy, mixed-in, tun-in)",
            "--stall": "seconds without an answer before a connection is stalled (0: never)",
            "--interval": "seconds between looks",
        }
    },
    "status": {"flags": {"--json": "machine-readable state, with the GUI's overall state"}},
    "logs": {"args": lambda: _names(_snapshot_units()), "repeat": True},
    **{verb: {"args": lambda: _names(_service_units()), "repeat": True} for verb in ("start", "stop", "restart")},
    "where": {"args": _autoproxy_choices},
    "proxy": {
        "words": {
            **TOGGLE,
            "outbounds": "outbounds, where each came from, and the pick",
            "pin": "always use this outbound",
            "unpin": "let the configured selection pick again",
            "groups": "outbound groups",
            "priority": "the order the top level picks in",
            "mode": "show or override the routing mode",
            "rules": "routing rules added at runtime",
            "subs": "subscription caches",
            "rulesets": "routing rule sets",
            "tun": "global TUN mode",
            "tproxy": "global TProxy mode",
            "auto": "what autoProxy routed",
            "config": "client config to import elsewhere",
        }
    },
    "proxy config": {"flags": {"--raw": "the config as it runs here"}},
    "proxy outbounds": {
        "words": {
            "list": "outbounds, where each came from, and the pick",
            "add": "add an outbound at runtime: [tag] <url or JSON>",
            "chain": "copy an outbound so it dials through another one",
            "rm": "remove a runtime outbound",
            "disable": "keep it out of automatic use",
            "enable": "let a disabled outbound back in",
            "test": "TCP ping, real delay, download speed",
            "link": "its URL, QR code, JSON or client config",
        }
    },
    "proxy outbounds add": {
        "flags": {
            "--detour": "chain it through another outbound",
            "--interface": "an AmneziaWG config on an interface of its own",
            "--userspace": "an AmneziaWG config in wireproxy",
            "--fragment": "split its TLS ClientHello",
            "--mux": "multiplex its connections: h2mux, smux or yamux",
        }
    },
    "proxy outbounds link": {
        "args": _outbound_choices,
        "flags": {"--qr": "print a QR code", "--json": "backend JSON", "--config": "client config for this server"},
    },
    # The outbound to copy, then the hop; the third word is the new tag, which nothing can suggest.
    "proxy outbounds chain": {"args": _outbound_choices, "repeat": True},
    "proxy outbounds rm": {"args": lambda: _names(_runtime_tags("outbound"))},
    "proxy outbounds disable": {"args": lambda: {t: d for t, d in _outbound_choices().items() if t not in _outbound_disabled()}},
    "proxy outbounds enable": {"args": lambda: _names(_outbound_disabled())},
    "proxy outbounds test": {
        "args": _outbound_choices,
        "repeat": True,
        "flags": {
            "--ping": "TCP connect to each server",
            "--delay": "the backend's URL test through each outbound",
            "--download": "timed download through each outbound",
        },
    },
    "proxy outbounds rank": {
        "args": _outbound_choices,
        "repeat": True,
        "flags": {"--select": "pin the fastest healthy outbound", **GATE_FLAG_HELP},
    },
    "proxy pin": {
        "args": lambda: {t: d for t, d in {**_outbound_choices(), **_group_choices()}.items() if t not in _outbound_disabled()},
        "flags": {"--in": "hold a group on one of its members", **GATE_FLAG_HELP},
    },
    "proxy unpin": {"flags": {"--in": "let a group pick again"}},
    "proxy groups": {
        "words": {
            "list": "groups, their members, and what each uses",
            "add": "add a group: <tag> [member...]",
            "rm": "remove a group added with groups add",
            "members": "add or remove a group's members",
            "strategy": "how a group picks: failover, urltest or selector",
            "repin": "re-test the members, pin the fastest healthy one",
        }
    },
    "proxy groups add": {
        "args": lambda: {**_outbound_choices(), **_group_choices()},
        "repeat": True,
        "flags": {
            "--sub": "every entry of a subscription",
            "--match": "every outbound whose tag matches a pattern",
            "--strategy": "failover, urltest or selector",
            "--no-failback": "stay on a member until it fails",
            "--interval": "how often members are tested",
        },
    },
    "proxy groups rm": {"args": lambda: {g: "" for g, i in _outbound_groups().items() if i.get("runtime")}},
    "proxy groups members": {"args": lambda: {g: "" for g, i in _outbound_groups().items() if i.get("runtime")}},
    "proxy groups repin": {"args": lambda: dict.fromkeys(_outbound_groups(), ""), "flags": {"--force": "re-pick even over a pin", "--json": "one JSON object"}},
    "proxy groups strategy": {"args": lambda: {g: "" for g, i in _outbound_groups().items() if i.get("runtime")}},
    "proxy priority": {"args": lambda: {"list": "the top level in order", **{_s(t): "" for t in _outbound_inventory().get("top") or []}}},
    "proxy mode": {"args": lambda: {"default": f"config default ({_route_mode_default()})", **ROUTE_MODE_LABELS}},
    "proxy subs": {
        "words": {
            "list": "subscriptions, their traffic and expiry",
            "show": "one subscription: what its server says of it",
            "update": "refetch the subscriptions",
            "add": "add a subscription at runtime: [tag] <url, or - for stdin>",
            "rm": "remove a runtime subscription",
            "link": "its URL",
        }
    },
    "proxy rulesets": {"words": {"list": "when each rule set was fetched", "update": "fetch the rule sets now"}},
    "proxy rules": {
        "words": {
            "list": "the routing rules in the order they are checked",
            "add": "add a rule, or extend one: <target> <match...>",
            "import": "a Happ routing profile (happ://routing/add/…) as rules",
            "matches": "add or remove a rule's domains, addresses and lists",
            "target": "where a rule sends what it matches",
            "priority": "where a rule is checked: a number, up or down",
            "disable": "keep a rule without applying it",
            "enable": "apply a disabled rule again",
            "rm": "remove a rule",
        }
    },
    "proxy rules add": {
        "args": lambda: {**_names(RULE_TARGETS), **_outbound_choices(), **_group_choices()},
        "flags": {"--name": "the rule's name (default: the target)", "--priority": "where it is checked (default 50)"},
    },
    **{
        f"proxy rules {verb}": {"args": lambda: {r["name"]: f"-> {r['target']}" for r in _runtime_rules()}}
        for verb in ("matches", "target", "priority", "disable", "enable", "rm")
    },
    "proxy subs link": {"args": lambda: _names(_sub_tags() + _runtime_tags("subscription")), "flags": {"--qr": "print a QR code"}},
    "proxy subs show": {"args": lambda: _names(_sub_tags() + _runtime_tags("subscription")), "flags": {"--json": "machine-readable"}},
    "proxy subs list": {"flags": {"--json": "machine-readable"}},
    "proxy subs add": {
        "flags": {
            "--ua": "a User-Agent to fetch with (several: tried in turn)",
            "--device-info": "send the HWID and system",
            "--interval": "refetch this often, e.g. 6h",
            "--fragment": "split each entry's TLS ClientHello",
            "--mux": "multiplex each entry's connections: h2mux, smux or yamux",
        }
    },
    "proxy subs rm": {"args": lambda: _names(_runtime_tags("subscription"))},
    "proxy tun": {"words": TOGGLE},
    "proxy tproxy": {"words": TOGGLE},
    "proxy auto": {
        "words": {
            "list": "what autoProxy routed, and via which exit",
            "probe": "find an exit that reaches a domain",
            "learn": "probe now and route it if an exit works",
            "forget": "drop what was learned about a domain",
            "relearn": "forget a domain, then probe it again now",
            "clear": "forget every learned route and verdict",
            "queue": "destinations waiting to be probed",
        }
    },
    "proxy auto forget": {"args": _autoproxy_choices},
    "proxy auto relearn": {"args": _autoproxy_choices},
    "proxy auto probe": {
        "flags": {
            "--json": "machine-readable result",
            "--keep-going": "try every exit, not just until one works",
            "--exits": "only these exits, comma-separated",
            "--via": "probe through this one exit",
        }
    },
    "zapret": {"words": {**TOGGLE, "auto": "hosts zapret2 learned as blocked", "cutoff": "networks this line cuts at 16 KB"}},
    "zapret auto": {
        "words": {
            "list": "hosts zapret2 learned as blocked",
            "add": "pin a host: treat it as blocked",
            "forget": "forget a learned host",
            "exclude": "never touch or learn a host",
            "unpin": "undo add",
            "include": "undo exclude",
            "retry": "give zapret2 another try where it sent the proxy",
            "clear": "forget learned hosts and strategies",
        }
    },
    "zapret auto retry": {"args": lambda: _names(name for name, _ in _zapret_proxied())},
    "zapret auto forget": {"args": lambda: _names(lines(read_shared_text(_zapret_auto_file("zapret-hosts-auto.txt"))))},
    "zapret auto exclude": {"args": lambda: _names(lines(read_shared_text(_zapret_auto_file("zapret-hosts-auto.txt"))))},
    "zapret auto unpin": {"args": lambda: _names(lines(read_shared_text(_zapret_auto_file("zapret-hosts-user.txt"))))},
    "zapret auto include": {"args": lambda: _names(lines(read_shared_text(_zapret_auto_file("zapret-hosts-user-exclude.txt"))))},
    "zapret cutoff": {"words": {"status": "networks this line cuts at 16 KB", "probe": "probe this line again now"}},
    "awg": {
        "words": {
            "list": "profiles and their state",
            "on": "start a profile",
            "off": "stop a profile",
            "toggle": "start a profile if stopped, stop it if running",
            "restart": "restart a profile",
            "add": "add a profile from a .conf or vpn:// link",
            "rm": "remove a profile added with awg add",
        }
    },
    "awg add": {"flags": {"--container": "which container of a vpn:// export"}},
    "awg rm": {"args": lambda: _names(_awg_runtime_profiles())},
    "awg on": {"args": lambda: _names(_awg_profiles())},
    "awg off": {"args": lambda: _names(_awg_profiles())},
    "awg toggle": {"args": lambda: _names(_awg_profiles())},
    "awg restart": {"args": lambda: _names(_awg_profiles())},
    "ssh": {"words": TOGGLE},
    "warp": {"words": TOGGLE, "args": lambda: {t: u for t, u in _warp_devices()} if len(_warp_devices()) > 1 else {}},
    "killswitch": {"words": TOGGLE},
    "tor": {"words": {**TOGGLE, "newnym": "new circuits for new connections"}},
    "mitm": {
        "words": {
            **TOGGLE,
            "upstream": "where what it read leaves",
            "hosts": "sites sent through it",
            "all": "send it what no routing rule decides",
            "ignore": "sites passed on undecrypted",
            "web": "mitmweb's address, or switch it",
            "flows": "keep requests on disk",
            "requests": "log a line of JSON per request",
            "ca": "its CA certificate",
            "listener": "the proxy to point programs and devices at",
            "run": "run a command through it",
            "attach": "run your mitmdump's addons on its flows, live",
            "addon": "addons mitmproxy itself runs",
        }
    },
    "mitm attach": {"words": {"--modify": "what your addons change is sent on", "--addon": "the client addon's path"}},
    "mitm addon": {"words": {"list": "the addons loaded", "load": "load one, from the next start", "unload": "stop running one"}},
    "mitm addon unload": {"args": lambda: {name: "loaded" for name in _mitm_addons(quiet=True)}},
    "mitm upstream": {"args": lambda: {"proxy": "the outbound in use", "direct": "straight out", **_outbound_choices(), **_group_choices()}},
    "mitm hosts": {"words": {"add": "send a site through mitm", "rm": "stop sending it"}},
    "mitm all": {"words": {"on": "send mitm what no rule decides", "off": "only what is sent to it"}},
    "mitm ignore": {"words": {"add": "pass a site on undecrypted", "rm": "read it again"}},
    "mitm web": {"words": {"on": "run mitmweb", "off": "run mitmdump"}},
    "mitm flows": {"words": {"on": "keep requests on disk", "off": "stop keeping them"}},
    "mitm requests": {
        "words": {
            "on": "log each request as JSON",
            "off": "stop logging them",
            "follow": "those lines on stdout as they come",
            "bodies": "write the whole requests, for follow --bodies",
        },
        "flags": {"--addon": "the addon that writes them, for mitmdump -s"},
    },
    "mitm requests follow": {
        "flags": {"--all": "from the start of the log", "--bodies": "the whole requests, for mitmdump -nr -"}
    },
    "mitm requests bodies": {"words": {"on": "write the whole requests", "off": "stop writing them"}},
    "mitm ca": {
        "flags": {
            "--path": "where the certificate is",
            "--bundle": "the system's CAs with it",
            "--android": "its copy under Android's name",
            "--env": "variables that make a program trust it",
        }
    },
    "tg": {"words": TOGGLE},
    "wl": {
        "words": {
            "list": "creators and joiners and their state",
            "link": "the call link a creator's joiner takes",
            "auth": "replace a creator's login",
            "join": "set the call a joiner joins",
            "new": "drop a creator's call for a new one",
            "on": "start one, or all",
            "off": "stop one, or all",
            "toggle": "start it if stopped, stop it if running",
            "restart": "restart one, or all",
        }
    },
    "wl link": {"args": lambda: _names(w["name"] for w in _wl() if w["role"] == "creator"), "flags": {"--qr": "print a QR code"}},
    "wl auth": {"args": lambda: _names(w["name"] for w in _wl() if w["role"] == "creator")},
    "wl join": {"args": lambda: _names(w["name"] for w in _wl() if w["role"] == "joiner")},
    "wl new": {"args": lambda: _names(w["name"] for w in _wl() if w["role"] == "creator" and not w.get("fixedLink"))},
    **{f"wl {verb}": {"args": lambda: {w["name"]: w["role"] for w in _wl()}} for verb in ("on", "off", "toggle", "restart")},
    "apps": {
        "words": {
            "list": "per-app routing profiles",
            "run": "run a command through a profile",
            "add": "add a profile at runtime",
            "rm": "remove a profile added at runtime",
        }
    },
    "apps add": {"flags": {"--route": "how the app is routed", "--via": "the outbound it goes through"}},
    "apps rm": {"args": lambda: _names(p["name"] for p in _runtime_apps())},
    "apps run": {
        "args": lambda: {
            _s(p["name"]): _s(p.get("outbound") or p.get("route") or "")
            for p in [*_runtime_apps(), *read_json(env("PER_APP_ROUTING_PROFILES_FILE"))]
        },
        "flags": {"--via": "through one outbound, not a profile", "--route": "tun or tproxy, for --via"},
    },
    "inbounds": {
        "words": {
            "list": "server inbounds",
            "link": "client share link",
            "sub": "subscription users, or one user's URL",
            "stats": "traffic per user, listener or exit",
            "online": "who is connected now",
            "users": "users, and adding them at runtime",
            "bind": "put a user on a listener",
            "unbind": "take a user off a listener",
            "add": "add a listener at runtime",
            "rm": "remove a runtime listener",
            "show": "a runtime listener's JSON",
            "bans": "addresses banned past a user's ipLimit",
            "export": "users, policies, keys and traffic as JSON",
            "import": "take an export in",
            "events": "what the inbound manager did",
        }
    },
    "inbounds import": {"flags": {"--replace": "the export wins over what is here"}},
    "inbounds export": {"flags": {"--no-stats": "leave the traffic counts out"}},
    "inbounds stats": {"flags": {"--by": "user, inbound or outbound"}},
    "inbounds users": {
        "words": {
            "list": "users, their order, address and listeners",
            "show": "one user's policy, traffic and subscription",
            "add": "add a user at runtime",
            "rm": "remove a runtime user",
            "order": "set a runtime user's order",
            "listeners": "put a user on exactly these listeners",
            "on": "put exactly these users on a listener",
            "set": "change a user's policy",
            "unset": "drop policy fields set at runtime",
            "enable": "switch a user on",
            "disable": "switch a user off",
            "reset": "start a user's traffic over",
            "extend": "move a user's expiry on",
            "rotate-sub": "give a user a new subscription URL",
        }
    },
    "inbounds users show": {"args": lambda: _inbound_runtime_names("users")},
    "inbounds users set": {
        "args": lambda: _inbound_runtime_names("users"),
        "flags": {"--expires": "a date, +30d, never", "--on-hold": "30d: from the first connection", "--traffic": "50G, none", "--period": "daily, weekly, monthly, none",
                  "--ips": "addresses at once", "--speed": "20M or down/up", "--enable": "switch on",
                  "--disable": "switch off", "--meta": "key=value"},
    },
    "inbounds users unset": {"args": lambda: {**_inbound_runtime_names("users"), **{k: "" for k in POLICY_NAMES}}, "repeat": True},
    "inbounds users enable": {"args": lambda: _inbound_runtime_names("users")},
    "inbounds users disable": {"args": lambda: _inbound_runtime_names("users")},
    "inbounds users reset": {"args": lambda: _inbound_runtime_names("users")},
    "inbounds users extend": {"args": lambda: _inbound_runtime_names("users")},
    "inbounds users rotate-sub": {"args": lambda: _inbound_runtime_names("users")},
    "inbounds users listeners": {"args": lambda: {**_inbound_runtime_names("users"), **_inbound_runtime_names("listeners")}, "repeat": True},
    "inbounds users on": {"args": lambda: {**_inbound_runtime_names("listeners"), **_inbound_runtime_names("users")}, "repeat": True},
    "inbounds users add": {"flags": {"--order": "its serverSource number", "--listener": "a listener to put it on"}},
    "inbounds users rm": {"args": lambda: _inbound_runtime_names("users", "runtime")},
    "inbounds users order": {"args": lambda: _inbound_runtime_names("users", "runtime")},
    "inbounds bind": {"args": lambda: {**_inbound_runtime_names("users"), **_inbound_runtime_names("listeners")}, "repeat": True},
    "inbounds unbind": {"args": lambda: {**_inbound_runtime_names("users"), **_inbound_runtime_names("listeners")}, "repeat": True},
    "inbounds add": {"args": lambda: {t: "" for t in INBOUND_TYPES}, "repeat": True, "flags": INBOUND_ADD_FLAGS},
    "inbounds rm": {"args": lambda: _inbound_runtime_names("listeners", "runtime")},
    "inbounds show": {"args": lambda: _inbound_runtime_names("listeners", "runtime")},
    "inbounds link": {
        "args": _inbound_link_choices,
        "flags": {
            "--qr": "print a QR code",
            "--onion": "the link through the onion service",
            "--variant=": "one of the listener's share variants: --variant=<name>",
            "--json": "the client's outbound JSON",
            "--config": "an AmneziaWG client's .conf",
            "--server-json": "the server's inbound JSON",
        },
    },
    "inbounds sub": {
        "args": lambda: _names(_s(x["user"]) for x in read_json(env("INBOUNDS_SUBS_FILE"))),
        "flags": {"--qr": "print a QR code"},
    },
}


def _complete_tree(*words):
    path, rest = "", list(words)
    while rest and f"{path} {rest[0]}".strip() in COMPLETE:
        path = f"{path} {rest.pop(0)}".strip()
    node = COMPLETE[path]
    if path == "apps add" and rest[-1:] == ["--route"]:
        return _names(APP_ROUTES)
    if path in ("apps run", "apps add") and rest[-1:] == ["--via"]:
        return {
            **(_outbound_choices() if _pin_routes() else {}),
            **_names(_via_outbounds()),
            **({p: "AmneziaWG profile" for p in _awg_profiles()} if env("PER_APP_VIA_PROFILES") == "1" else {}),
        }
    if path == "apps run" and rest[-1:] == ["--route"]:
        return _names(_pin_routes())
    if rest[-1:] in (["--exits"], ["--via"], ["--detour"]):
        return _outbound_choices()
    if rest[-1:] == ["--by"]:
        return _names(STATS_KINDS)
    if rest[-1:] == ["--in"]:
        return _group_choices()
    if rest[-1:] == ["--strategy"]:
        return _names(GROUP_STRATEGIES)
    if rest[-1:] == ["--sub"]:
        return _names(_sub_tags())
    candidates = {}
    if node.get("repeat") or not [w for w in rest if not w.startswith("-")]:
        candidates.update(node.get("words", {}))
        try:
            candidates.update(node["args"]() if "args" in node else {})
        except Exception:
            pass  # Unreadable state costs the values, not the verbs and flags.
    candidates.update((f, d) for f, d in node.get("flags", {}).items() if f not in rest)
    return candidates


# A completion word as a shell may take it: many come from group-writable files, and bash's
# `compgen -W` expands "$(...)" in them as whoever pressed TAB.
COMPLETION_WORD = re.compile(r"[\w.@:+=,/%-]+")


def cmd_complete(*words):
    """The hidden verb the shell completions call. It never fails or speaks."""
    try:
        candidates = _complete_tree(*words)
    except Exception:
        return
    for word, description in candidates.items():
        if not isinstance(word, str) or not COMPLETION_WORD.fullmatch(word):
            continue
        description = _UNPRINTABLE.sub("", str(description or "").replace("\t", " ").replace("\n", " "))
        print(f"{word}\t{description}" if description else word)


# --- status -------------------------------------------------------------------


def _route_mode_default():
    return env("DEFAULT_ROUTE_MODE", "blacklist")


def _route_mode_effective():
    mode = ""
    try:
        mode = re.sub(r"\s", "", read_text(env("ROUTE_MODE_STATE_FILE")))
    except OSError:
        pass
    return mode if mode in ROUTE_MODES else _route_mode_default()


def _route_mode_current():
    return _route_mode_effective() if readable(env("ROUTE_MODE_STATE_FILE")) else "default"


def _route_mode_label(mode):
    if mode == "default":
        return f"Default: {ROUTE_MODE_LABELS.get(_route_mode_default(), 'Unknown')}"
    return ROUTE_MODE_LABELS.get(mode, "Unknown")


def _unit_states(units):
    """unit -> ActiveState for the units that exist, in one systemctl call."""
    if not units:
        return {}
    status, out = systemctl("show", "--property=Id,LoadState,ActiveState", "--", *units, capture=True, quiet=True)
    if status:
        return {}  # unread, as when it prints nothing: the front ends show it as unavailable
    # By Id, not position: a block skipped or out of order must not shift states onto other units.
    names = {**{f"{u}.service": u for u in units}, **{u: u for u in units}}
    states = {}
    for block in (out or "").strip().split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        unit = names.get(props.get("Id", ""))
        if unit and props.get("LoadState") not in (None, "not-found"):
            states[unit] = props.get("ActiveState", "unknown")
    return states


SNAPSHOT_UNITS = {
    "proxy": "proxy-suite-socks",
    "tproxy": "proxy-suite-tproxy",
    "tun": "proxy-suite-tun",
    "killswitch": "proxy-suite-killswitch",
    "zapret": "proxy-suite-zapret",
}
SUBSCRIPTION_UPDATE = "proxy-suite-subscription-update"
KILL_SWITCH = "proxy-suite-killswitch"
BUSY_STATES = ("activating", "deactivating", "reloading")


def _lift_kill_switch():
    """Stops the kill switch once a global tunnel is stopped on purpose, unless another one still runs."""
    if not svc_exists(KILL_SWITCH):
        return
    tunnels = ["proxy-suite-tun", "proxy-suite-tproxy", *map(_awg_service, _awg_profiles())]
    running = sorted(u for u, s in _unit_states(tunnels).items() if s in ("active", "activating", "reloading"))
    if running:
        print(f"The kill switch stays up for {', '.join(running)}; lift it anyway with: proxy-ctl killswitch off", file=sys.stderr)
        return
    systemctl("stop", KILL_SWITCH)


def _snapshot_units():
    profiles = _awg_profiles()
    # WARP devices have no profile to toggle, but their units can fail (_warp_devices). A wrapper
    # from before WARP_DEVICES: the AmneziaWG unit of the one device there was, if it runs.
    if env("WARP_DEVICES"):
        warp = [u for _, u in _warp_devices() if u not in ALL_SERVICES and u not in map(_awg_service, profiles)]
    else:
        warp = [] if "warp" in profiles else [_awg_service("warp")]
    return [*ALL_SERVICES, SUBSCRIPTION_UPDATE, *map(_awg_service, profiles), *warp, *map(_wl_unit, _wl())]


def _status_snapshot(states=None):
    """What runs, as data: the GUI's tray, `status --json` and `status --tray` all read this.

    states: unit -> ActiveState for the existing units, when the caller already has them.
    """
    if states is None:
        states = _unit_states(_snapshot_units())
    profiles = _awg_profiles()
    snapshot = {
        name: {"available": unit in states, "active": states.get(unit) == "active"} for name, unit in SNAPSHOT_UNITS.items()
    }
    snapshot["awg"] = {
        # With runtime profiles on, `awg add` can add the first one.
        "available": bool(profiles) or env("AWG_RUNTIME_GLOBAL") == "1",
        "profiles": profiles,
        "active": next((p for p in profiles if states.get(_awg_service(p)) == "active"), ""),
    }
    snapshot["route_mode"] = {
        "available": "proxy-suite-socks" in states,
        "current": _route_mode_current(),
        "default": _route_mode_default(),
    }
    snapshot["subscription_update"] = {"available": SUBSCRIPTION_UPDATE in states, "state": states.get(SUBSCRIPTION_UPDATE, "")}
    snapshot["units"] = dict(states)
    snapshot["failed"] = sorted(u for u, s in states.items() if s == "failed")
    snapshot["overall"] = _overall_state(snapshot)
    return snapshot


def _overall_state(snapshot):
    """base: the tray icon's color (tunnel > active > proxy > zapret > disabled); badge: failed > busy.

    A snapshot of None is state that could not be read.
    """
    if snapshot is None:
        return {"base": "disabled", "badge": "unknown", "label": "Status unavailable"}
    proxy, zapret = snapshot["proxy"]["active"], snapshot["zapret"]["active"]
    traffic = snapshot["tun"]["active"] or snapshot["tproxy"]["active"] or bool(snapshot["awg"]["active"])
    if traffic:
        base = "tunnel"
    elif proxy and zapret:
        base = "active"
    else:
        base = "proxy" if proxy else "zapret" if zapret else "disabled"
    if proxy:
        label = "Proxy" + (" + traffic" if traffic else "") + (" + zapret" if zapret else "")
        label = "Proxy only" if label == "Proxy" else label
    elif snapshot["awg"]["active"]:
        label = "AmneziaWG"
    elif traffic:
        # TUN runs its own backend, without proxy-suite-socks.
        label = "TUN" + (" + zapret" if zapret else "")
    else:
        label = "Zapret only" if zapret else "Inactive"
    units = snapshot.get("units") or {}
    if snapshot.get("failed"):
        badge = "failed"
    elif any(s in BUSY_STATES for s in units.values()):
        badge = "busy"
    else:
        badge = ""
    return {"base": base, "badge": badge, "label": label}


def _status_tray():
    """Deprecated key=value lines, for scripts written against the old tray."""
    snapshot = _status_snapshot()
    for key, name in (("socks", "proxy"), ("tproxy", "tproxy"), ("tun", "tun"), ("zapret", "zapret")):
        print(f"{key}_available={_bool(snapshot[name]['available'])}")
        print(f"{key}_active={_bool(snapshot[name]['active'])}")
    print(f"subscription_update_available={_bool(snapshot['subscription_update']['available'])}")
    print(f"route_mode_available={_bool(snapshot['route_mode']['available'])}")
    print(f"route_mode={snapshot['route_mode']['current']}")
    print(f"default_route_mode={snapshot['route_mode']['default']}")
    print(f"awg_available={_bool(snapshot['awg']['available'])}")
    print(f"awg_active={snapshot['awg']['active']}")
    print(f"awg_profiles={','.join(snapshot['awg']['profiles'])}")


def _status_tab(tab_id=""):
    """A front end's tab as JSON [rows, summary]: how the GUI reads, through pkexec, what only root can."""
    model = _module("proxy_model")
    # Never a declared tab: its commands are the user's, not root's to run.
    tab = next((t for t in model.TABS if t.id == tab_id and not t.declared), None)
    if tab is None:
        usage(f"status --tab <{'|'.join(t.id for t in model.TABS)}>")
    print(json.dumps(model.load_tab(tab, model._read_states())))


def _status_json():
    snapshot = _status_snapshot()
    if snapshot["proxy"]["active"]:
        snapshot["outbound"] = _status_outbound() or ""
    snapshot["autoproxy"] = _status_autoproxy()
    snapshot["zapret"]["learned"] = _status_zapret()
    print(json.dumps(snapshot, indent=2))


def _status_row(key, value):
    print(f"  {key:<44} {value}")


def _status_row_if(key, value):
    """Nothing to say about a state that is absent or unreadable."""
    if value:
        _status_row(key, value)


def _svc_status(unit):
    if svc_exists(unit):
        _status_row(unit, svc_state(unit))


def _status_outbound():
    """The pin when there is one, otherwise whatever the backend is dialling, and the hop it chains through."""
    inventory = _outbound_inventory()
    pinned = _s(inventory.get("pinned") or "")
    tag = pinned or _outbound_current()
    # ponytail: detours are keyed by the inventory's tags; a `now` named otherwise shows no hop.
    hop = (inventory.get("detours") or {}).get(tag) if tag else None
    text = f"{tag} via {_s(hop)}" if hop else tag
    return f"{text} (pinned)" if pinned else text


def _status_autoproxy():
    if env("AUTOPROXY_ENABLED") != "1":
        return ""
    state = os.path.join(_autoproxy_dir(), "state.json")
    if _autoproxy_unreadable(_autoproxy_dir()):
        return "state not readable"
    if not readable(state):
        return ""
    try:
        data = read_json(state)
        counts = [str(len(data.get(key) or {})) for key in ("domains", "backlog")]
        bad = sum(1 for e in (data.get("exits") or {}).values() if isinstance(e, dict) and e.get("bad") is True)
    except (OSError, ValueError, AttributeError, TypeError):
        counts, bad = ["?", "?"], 0
    text = f"{counts[0]} routed, {counts[1]} queued"
    if bad:
        text += f", {bad} bad exit{'' if bad == 1 else 's'}"
    next_run = _autoproxy_next_run()
    if next_run:
        text += f", next run {_in_time(next_run)}"
    return text


def _status_zapret():
    if env("ZAPRET_AUTO_ENABLED") != "1":
        return ""
    auto = _zapret_auto_file("zapret-hosts-auto.txt")
    if not readable(auto):
        return ""
    try:
        return str(sum(1 for line in lines(read_shared_text(auto)) if line))
    except OSError:
        return ""


def cmd_status(*args):
    if args[:1] == ("--json",):
        _status_json()
        return
    if args[:1] == ("--tray",):
        _status_tray()
        return
    if args[:1] == ("--tab",):
        _status_tab(*args[1:2])
        return
    print("proxy-suite services:")
    for svc in _snapshot_units():
        if svc != SUBSCRIPTION_UPDATE:
            _svc_status(svc)
    if svc_exists("proxy-suite-socks"):
        print()
        print("routing:")
        _status_row("active mode", _route_mode_label(_route_mode_current()))
        _status_row_if("outbound", _status_outbound())
        _status_row_if("autoProxy", _status_autoproxy())
    zapret = _status_zapret()
    if zapret:
        print()
        print("zapret:")
        _status_row("learned hosts", zapret)


def _service_units():
    """The units `status` lists: what `start`, `stop` and `restart <unit>` take."""
    return [u for u in _snapshot_units() if u != SUBSCRIPTION_UPDATE]


def _named_unit(name, units):
    """The unit a name means: as `status` lists it, or without its proxy-suite- prefix."""
    unit = name.removesuffix(".service")
    for candidate in (unit, f"proxy-suite-{unit}"):
        if candidate in units:
            if not svc_exists(candidate):
                die(f"{candidate} is not enabled in this configuration.")
            return candidate
    known = [u.removeprefix("proxy-suite-") for u in _unit_states(units)]
    die(f"Unknown service: {name}." + (f" Known here: {', '.join(known)}" if known else ""))


# Units a group controls, whose on|off do more than systemctl: proxy off takes tun and tproxy
# along, a global tunnel's off lifts the kill switch. `start`, `stop` and `restart <unit>` go
# through them, and the front ends run them.
UNIT_GROUPS = {
    "proxy-suite-socks": ["proxy"],
    "proxy-suite-tun": ["proxy", "tun"],
    "proxy-suite-tproxy": ["proxy", "tproxy"],
    "proxy-suite-killswitch": ["killswitch"],
    "proxy-suite-ssh-proxy": ["ssh"],
    "proxy-suite-warp-tunnel": ["warp"],
    # WARP as an AmneziaWG outbound: `proxy-ctl warp`, not `awg`, which only knows global profiles.
    "proxy-suite-awg-warp": ["warp"],
    "proxy-suite-tg-ws-proxy": ["tg"],
    "proxy-suite-tor": ["tor"],
    "proxy-suite-mitm": ["mitm"],
    "proxy-suite-zapret": ["zapret"],
}
UNIT_VERBS = {"start": "on", "stop": "off", "restart": "restart"}


def _wl_by_unit(unit):
    """The whitelist-bypass creator or joiner a unit runs, or None."""
    return next((w for w in _wl() if _wl_unit(w) == unit), None)


def _unit_argv(unit, verb):
    """The argv of the group that controls unit, with verb (on, off, toggle, restart), or None.

    With no systemctl call: the front ends ask it of every row they draw.
    """
    for prefix in ("proxy-suite-awg@", "proxy-suite-awg-"):
        if unit.startswith(prefix) and (profile := unit.removeprefix(prefix)) in _awg_profiles():
            return ["awg", verb, profile]
    if w := _wl_by_unit(unit):
        return ["wl", verb, w["name"]]
    # One WARP device of several: `warp` alone takes them all. As WARP_DEVICES lists them;
    # UNIT_GROUPS has the one device a wrapper from before it knows.
    if tag := next((t for t, u in _warp_devices_listed() if u == unit), ""):
        return ["warp", verb, tag]
    if unit in UNIT_GROUPS:
        return [*UNIT_GROUPS[unit], verb]
    return None


def _units_do(verb, names):
    """start, stop or restart the units named, whatever their state: through its group, a unit that has one."""
    units = _service_units()
    # Every name first: a typo after the first must not leave half of them done.
    for unit in dict.fromkeys(_named_unit(n, units) for n in names):
        argv = _unit_argv(unit, UNIT_VERBS[verb])
        if argv:
            COMMANDS[argv[0]](*argv[1:])
        else:
            must(verb, unit)


def cmd_start(*names):
    if not names:
        usage("start <unit...>")
    _units_do("start", names)


def cmd_stop(*names):
    if not names:
        usage("stop <unit...>")
    _units_do("stop", names)


def cmd_restart(*names):
    """Restarts the units named; or, with none, what is running.

    Starting everything stopped on purpose is `proxy on` and the like, not this.
    """
    if names:
        _units_do("restart", names)
        return
    # WARP devices on units of their own: RESTART_SERVICES has the first one's sing-box tunnel
    # alone, under the name it had before WARP_DEVICES.
    warp = [u for _, u in _warp_devices_listed()]
    for svc in dict.fromkeys(["proxy-suite-socks", *RESTART_SERVICES, *warp]):
        if svc_exists(svc) and svc_active(svc):
            must("restart", svc)
    for profile in _awg_profiles():
        if svc_active(_awg_service(profile)) and _awg_service(profile) not in warp:
            must("restart", _awg_service(profile))


# --- proxy --------------------------------------------------------------------


def cmd_proxy(verb="status", *args):
    gate, args = _gate_flags(args)
    verb = _flip("proxy-suite-socks", verb)
    if verb in ("status", "on", "restart"):
        # The gate checks the pin, if any: an automatic selection has no one exit to prove.
        if verb != "status" and svc_active("proxy-suite-socks"):
            try:
                pinned = _s(_outbound_inventory().get("pinned") or "")
            except (OSError, ValueError, SystemExit):
                pinned = ""
            if pinned:
                _gate_activation([pinned], gate)
        _toggle("proxy-suite-socks", "proxy", verb)
    elif verb == "off":
        if not svc_exists("proxy-suite-socks"):
            die("proxy is not enabled in this configuration.")
        for svc in ("proxy-suite-tproxy", "proxy-suite-tun"):
            if svc_exists(svc):
                systemctl("stop", svc)
        _lift_kill_switch()
        must("stop", "proxy-suite-socks")
    elif verb == "outbounds":
        cmd_outbounds(*args, *gate)
    elif verb == "config":
        _config_export(*args)
    elif verb == "pin":
        cmd_pin(*args, *gate)
    elif verb == "unpin":
        cmd_unpin(*args)
    elif verb == "groups":
        cmd_groups(*args)
    elif verb == "priority":
        cmd_priority(*args)
    elif verb == "mode":
        cmd_route_mode(*args)
    elif verb == "subs":
        cmd_subscription(*args)
    elif verb == "rulesets":
        cmd_rulesets(*args)
    elif verb == "rules":
        cmd_rules(*args)
    elif verb in ("tun", "tproxy"):
        action = _flip(f"proxy-suite-{verb}", *args[:1])
        # A broken exit under a tunnel takes DNS down with it: gate a bring-up on the pin.
        coming_up = action == "on" or (action == "toggle" and not svc_active(f"proxy-suite-{verb}"))
        managed_check = verb == "tproxy" and read_json_or("/etc/proxy-suite/health.json", {}).get("enable")
        if coming_up and not managed_check:
            try:
                pinned = _s(_outbound_inventory().get("pinned") or "")
            except (OSError, ValueError, SystemExit):
                pinned = ""
            if pinned:
                _gate_activation([pinned], gate)
        if action != "status":
            _progress(f"Switching {verb} {action}")
        _toggle(f"proxy-suite-{verb}", f"proxy {verb}", action)
        # A mode stopped on purpose lifts the kill switch; one that fails leaves it up.
        if action == "off":
            _lift_kill_switch()
    elif verb == "clash-broker":
        # proxy-suite-clash-api's ExecStart.
        _clash_broker_serve()
    elif verb == "auto":
        cmd_proxy_auto(*args)
    elif verb in ("probe", "learn", "forget", "relearn", "queue", "learned"):
        cmd_proxy_auto(verb, *args)
    else:
        usage("proxy [status|on|off|toggle|restart|outbounds|groups|priority|pin|unpin|mode|rules|subs|rulesets|tun|tproxy|auto|config]")


def cmd_outbounds(verb="list", *args):
    if verb == "list":
        _outbounds_list()
    elif verb == "add":
        args = list(args)
        detour = ""
        if "--detour" in args:
            i = args.index("--detour")
            detour = args[i + 1] if i + 1 < len(args) else ""
            del args[i : i + 2]
            if not detour:
                usage("proxy outbounds add [tag] <url|json|-> [--detour <tag>]")
        container = ""
        if "--container" in args:
            i = args.index("--container")
            container = args[i + 1] if i + 1 < len(args) else ""
            del args[i : i + 2]
            if not container:
                usage("proxy outbounds add [tag] <vpn://…|file.conf|-> [--container <name>]")
        awg_kind = ""
        for flag in ("--interface", "--userspace"):
            if flag in args:
                if awg_kind:
                    die("Pick one of --interface and --userspace.")
                awg_kind = flag[2:]
                args.remove(flag)
        tweaks = _tweak_flags(args, "proxy outbounds add [tag] <url|json|-> [--fragment] [--mux <h2mux|smux|yamux>]")
        _runtime_entry_add("outbound", *args, detour=detour, container=container, awg_kind=awg_kind, tweaks=tweaks)
    elif verb == "chain":
        cmd_outbound_chain(*args)
    elif verb in ("rm", "remove", "del"):
        _runtime_entry_rm("outbound", *args)
    elif verb == "disable":
        cmd_outbound_disable(*args)
    elif verb == "enable":
        cmd_outbound_enable(*args)
    elif verb == "check":
        if len(args) > 1:
            usage("proxy outbounds check [tag]")
        tag = args[0] if args else _outbound_inventory().get("pinned")
        if tag:
            _gate_activation([tag], {"--check"})
        else:
            print("Automatic selection; the transparent path is checked during TProxy startup.")
    elif verb == "test":
        cmd_outbounds_test(*args)
    elif verb == "rank":
        cmd_outbounds_rank(*args)
    elif verb == "link":
        _outbound_link(*args)
    else:
        usage("proxy outbounds [list|add [tag] <url|json|->|chain <tag> <through-tag>|rm <tag>|disable <tag>|enable <tag>|test [tag...]|rank [tag...] [--select]|link <tag>]")


def _outbound_inventory():
    """What the running backend wrote: tags, their sources, and the pin.

    Empty until the proxy has started once.
    """
    return read_json_or(env("OUTBOUND_INVENTORY_FILE"), {})


def _outbound_tags():
    return [_s(t) for t in _outbound_inventory().get("tags") or []]


def _outbound_disabled():
    """Disabled outbounds, as the running backend took them."""
    return [_s(t) for t in _outbound_inventory().get("disabled") or []]


def _require_outbound_inventory():
    if not _outbound_tags():
        die("No outbounds are available yet - is proxy-suite-socks running?")


def _outbound_current():
    """What the backend dials right now, when it exposes a selector.

    Empty otherwise, which is normal for XRay.
    """
    status, body = _clash("GET", "/proxies/proxy", timeout=5)
    now = body.get("now") if status == 200 and isinstance(body, dict) else None
    return "" if now is None else _s(now)


def _local_proxy_login():
    """(user, password) the loopback listeners take with listener.auth, else None.

    From the proxychains config the socks start script writes for it, which root and the
    userControl group read; without auth that file names no login.
    """
    try:
        with open(env("PROXYCHAINS_CONFIG"), encoding="utf-8") as f:
            for line in f:
                fields = line.split()
                if len(fields) == 5 and fields[0] == "socks5":
                    return fields[3], fields[4]
    except (OSError, UnicodeError):
        pass
    return None


def _clash_secret():
    """The socks start script's secret for this run: root only (the broker hands the rest out)."""
    try:
        with open(_runtime_file("clash-secret"), encoding="utf-8") as f:
            return f.read().strip()
    except (OSError, UnicodeError):
        return None


def _clash(method, path, body=None, timeout=10):
    """(HTTP status, JSON body or None) from the backend's Clash API; status 0 when unreachable.

    Root reads the secret and asks the API itself; anyone else asks proxy-suite-clash-api,
    which lets a userControl group's member make the requests their scopes allow.
    """
    secret = _clash_secret()
    broker = env("CLASH_BROKER")
    if secret is None and broker and os.path.exists(broker):
        return _clash_via_broker(broker, method, path, body, timeout)
    return _clash_direct(method, path, body, timeout, secret)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The Clash API never redirects: one that did would lead the broker past its checks."""

    def redirect_request(self, *_):
        return None


def _clash_direct(method, path, body, timeout, secret, api=None):
    """api: another backend's Clash API than CLASH_API's (`debug conns --backend`)."""
    # The API is on loopback: never through the shell's HTTP(S)_PROXY.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    data = None if body is None else json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    # Without the secret the API answers 401, which reads as no API.
    if secret is not None:
        headers["Authorization"] = f"Bearer {secret}"
    try:
        # Building the request is part of reaching the API: an unset or malformed
        # CLASH_API is "unreachable", not a traceback out of `status` or `where`.
        request = urllib.request.Request(f"{api or env('CLASH_API')}{path}", data=data, method=method, headers=headers)
        with opener.open(request, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return 0, None
        status, raw = e.code, e.read()
    except (OSError, ValueError, http.client.HTTPException):
        return 0, None
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, None


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        # A Unix socket whose listen queue is full refuses at once with EAGAIN, timeout or
        # not: a burst of callers (a whole outbounds test) is waited out, not read as no API.
        deadline = time.monotonic() + (self.timeout or 0)
        while True:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.timeout)
            try:
                sock.connect(self._path)
            except BlockingIOError:
                sock.close()
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
                continue
            except BaseException:
                sock.close()
                raise
            self.sock = sock
            return


def _clash_via_broker(broker, method, path, body, timeout):
    conn = _UnixHTTPConnection(broker, timeout + 5)
    try:
        conn.request(method, path, body=None if body is None else json.dumps(body), headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        status, raw = response.status, response.read()
    except (OSError, http.client.HTTPException):
        return 0, None
    finally:
        conn.close()
    # The broker's own "not the API": unreachable, as a direct call would read.
    if status == 502:
        return 0, None
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, None


# --- the Clash API broker -------------------------------------------------------
#
# proxy-suite-clash-api: the Clash API's secret is root's; members of the userControl groups
# reach the API through this, and only for what their scopes cover. A bare secret would
# let any of them switch what everyone dials and see everyone's connections.

CLASH_TEST_SELECTOR = "proxy-suite-test"
# What delay tests fetch when the start script names no proxy.urlTest.url.
URL_TEST_DEFAULT = "https://www.gstatic.com/generate_204"
CLASH_BROKER_MAX_BODY = 64 * 1024
# Any local user may connect: a caller that stalls, or opens many, holds no thread for long
# and never all of them.
CLASH_BROKER_TIMEOUT = 15
CLASH_BROKER_MAX_CLIENTS = 64


def _peer_uid(sock):
    import struct

    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", creds)[1]


def _broker_scopes(uid):
    """The scopes a caller holds, "*" for root; None when it is in no userControl group."""
    if uid == 0:
        return {"*"}
    import grp
    import pwd

    try:
        user = pwd.getpwuid(uid)
        gids = os.getgrouplist(user.pw_name, user.pw_gid)
    except (KeyError, OSError):
        return None
    try:
        table = json.loads(env("USER_CONTROL_GROUPS") or "{}")
    except ValueError:
        table = {}
    held = None
    for gid in gids:
        try:
            name = grp.getgrgid(gid).gr_name
        except KeyError:
            continue
        if isinstance(table.get(name), list):
            held = (held or set()) | set(table[name])
    return held


def _broker_test_urls():
    """The URLs a delay test through the broker may fetch: urlTest.url, as proxy-ctl reads it."""
    test = read_json_or(_runtime_file("outbound-test.json"), {})
    return {_s(test.get("url") or URL_TEST_DEFAULT), _s(_outbound_inventory().get("url") or URL_TEST_DEFAULT)}


def _broker_allows(method, path, scopes, query=""):
    """Whether a caller holding `scopes` may make this request; `path` and its `query` apart.

    Only what proxy-ctl asks: reads and delay tests for any member, the download test's own
    selector too, switching the others with `routing`, live connections with `secrets`.
    Nothing else: not closing connections, the config, the logs or the traffic stream.
    A delay test fetches the configured test URL only: any other would have the backend
    fetch what the caller names, LAN addresses included.
    """
    if "*" in scopes:
        return True
    parts = path.split("/")[1:] if path.startswith("/") else None
    # Names as the API's router reads them: a "%2F" or "%2E%2E" in one must not turn
    # /proxies/<name> into another endpoint once decoded and cleaned.
    if not parts or any(not p or "/" in (u := urllib.parse.unquote(p)) or u in (".", "..") for p in parts):
        return False
    if method == "GET":
        return (
            parts == ["proxies"]
            or (parts[0] == "proxies" and len(parts) == 2)
            or (
                parts[0] in ("proxies", "group")
                and len(parts) == 3
                and parts[2] == "delay"
                and len(urls := urllib.parse.parse_qs(query, keep_blank_values=True).get("url") or []) == 1
                and urls[0] in _broker_test_urls()
            )
            or (parts == ["connections"] and "secrets" in scopes)
        )
    if method == "PUT" and parts[0] == "proxies" and len(parts) == 2:
        name = urllib.parse.unquote(parts[1])
        # mitm's upstream is the mitm scope's own: what it reads leaves where they say.
        return name == CLASH_TEST_SELECTOR or "routing" in scopes or (name == MITM_UPSTREAM_SELECTOR and "mitm" in scopes)
    return False


def _clash_broker_serve():
    """proxy-suite-clash-api's ExecStart: an HTTP server on a Unix socket in front of the API."""
    path = env("CLASH_BROKER")
    if not path:
        die("CLASH_BROKER is not set.")
    server = _clash_broker_server(path)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    server.serve_forever()


def _clash_broker_server(path):
    import http.server
    import socketserver
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"
        timeout = CLASH_BROKER_TIMEOUT

        def _reply(self, status, payload):
            raw = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _handle(self, method):
            uid = _peer_uid(self.connection)
            scopes = _broker_scopes(uid)
            parts = urllib.parse.urlsplit(self.path)
            if scopes is None or not _broker_allows(method, parts.path, scopes, parts.query):
                # repr: the path is the caller's, escape sequences and all.
                print(f"proxy-suite-clash-api: refused uid {uid}: {method} {parts.path!r}", file=sys.stderr)
                return self._reply(403, {"message": "not allowed for your userControl scopes"})
            body = None
            if method == "PUT":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if not 0 <= length <= CLASH_BROKER_MAX_BODY:
                    return self._reply(400, {"message": "bad request body"})
                try:
                    body = json.loads(self.rfile.read(length) or b"null")
                except ValueError:
                    return self._reply(400, {"message": "bad request body"})
            target = parts.path + (f"?{parts.query}" if parts.query else "")
            status, answer = _clash_direct(method, target, body, 30, _clash_secret())
            # 502: the API itself could not be reached, which the client reads as no API.
            self._reply(status or 502, answer)

        def do_GET(self):
            self._handle("GET")

        def do_PUT(self):
            self._handle("PUT")

        def log_message(self, *_):
            pass

    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True
        slots = threading.BoundedSemaphore(CLASH_BROKER_MAX_CLIENTS)
        # socketserver listens with a queue of 5: the rest of a burst that arrives while
        # this thread checks a caller's groups was refused before it could be accepted.
        request_queue_size = CLASH_BROKER_MAX_CLIENTS

        def verify_request(self, request, client_address):
            # Someone in no userControl group is closed on before sending a byte.
            try:
                return _broker_scopes(_peer_uid(request)) is not None
            except OSError:
                return False

        def process_request(self, request, client_address):
            # A full house turns the next one away at once: waiting here would stall accept().
            if not self.slots.acquire(blocking=False):
                self.shutdown_request(request)
                return
            try:
                super().process_request(request, client_address)
            except BaseException:
                self.slots.release()
                raise

        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                self.slots.release()

    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    server = Server(path, Handler)
    # Anyone may connect: whom the broker answers, and with what, it decides per request.
    os.chmod(path, 0o666)
    return server


# --- proxy outbounds test -----------------------------------------------------
#
# ping: a TCP connect to each outbound's server, from this host. delay: the
# backend's own URL test through the outbound, over the Clash API. download: a
# timed fetch through the loopback test listener, its selector switched to one
# outbound at a time. The socks start script writes what each needs next to the
# inventory: outbound-endpoints.json (servers; root and userControl only) and, on
# sing-box, outbound-test.json (listener, selector, user tag -> backend tag).

OUTBOUND_TESTS = ("ping", "delay", "download", "tls")
TEST_DOWNLOAD_HOST = "speed.cloudflare.com"
# Cloudflare refuses 100 MB and more; the fetch stops at the time limit anyway.
TEST_DOWNLOAD_PATH = "/__down?bytes=99000000"
TEST_DOWNLOAD_SECONDS = 10
# Handshakes with a middlebox in the path take about this long to fail; keep the
# probes snappy enough for a TUI tab load.
TLS_PROBE_TIMEOUT = 4
# The doctor's nodes sweep is bounded twice over: enough workers that the cap
# fits in tens of seconds (each probe may wait out TLS_PROBE_TIMEOUT), and a
# tag cap, so a whole-country subscription does not turn the report into a
# census. Probed in inventory order; the detail says how many were left out.
DOCTOR_NODES_CAP = 128
PROBE_WORKERS = 64


def _runtime_file(name):
    return os.path.join(os.path.dirname(env("OUTBOUND_INVENTORY_FILE", f"{runtime_dir()}/proxy-suite-socks/outbounds.json")), name)


# getaddrinfo has no timeout of its own: a dead stub resolver stretches every
# probe by its retry budget. Lookups share one pool; a lookup that misses its
# deadline keeps its thread until the resolver gives up, bounded by the pool.
_DNS_POOL = ThreadPoolExecutor(max_workers=64, thread_name_prefix="proxy-ctl-dns")


def _resolved_addr(server, port, timeout=3):
    """The first getaddrinfo address tuple, or None when no answer arrives in time."""
    try:
        return _DNS_POOL.submit(socket.getaddrinfo, server, port, type=socket.SOCK_STREAM).result(timeout)[0]
    except (TimeoutError, OSError, UnicodeError, IndexError):
        return None


def _share_tls_target(tag, shares=None):
    """(server, port, sni) of an outbound's entrypoint for a TLS probe, from its share URL.

    None when the outbound has no URL (declared as JSON, WARP, SSH) or speaks no
    TLS there (hysteria2, plain): nothing meaningful to handshake with. A Reality
    entrypoint answers with the camouflage site's certificate, which the system
    CA store verifies like any other.
    """
    if shares is None:
        try:
            shares = _read_root_json(_runtime_file("outbound-share.json"), "outbounds").get("outbounds") or {}
        except SystemExit:
            return None
    url = (shares.get(tag) or {}).get("url")
    if not url:
        return None
    try:
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parts.query)
        server, security = parts.hostname, (query.get("security") or [""])[0]
        port = parts.port or 443
    except (ValueError, IndexError):
        return None
    if not server or security not in ("tls", "reality"):
        return None
    sni = (query.get("sni") or [""])[0] or server
    return (server, port, sni)


def _probe_tls(server, port, sni, timeout=TLS_PROBE_TIMEOUT):
    """A TLS handshake with sni against the system CA store.

    '<ms> ms' when the certificate verifies; 'bad cert' on a verification
    failure (a middlebox answering for the server - what a DPI block looks
    like); 'reset', 'refused', 'timeout', 'tls error', 'no DNS', 'failed'
    otherwise.
    """
    import ssl

    resolved = _resolved_addr(server, port)
    if resolved is None:
        return "no DNS"
    family, kind, proto, _, addr = resolved
    context = ssl.create_default_context()
    start = time.monotonic()
    try:
        with socket.socket(family, kind, proto) as raw:
            raw.settimeout(timeout)
            raw.connect(addr)
            with context.wrap_socket(raw, server_hostname=sni):
                pass
    except ssl.SSLCertVerificationError:
        return "bad cert"
    except ConnectionResetError:
        return "reset"
    except ConnectionRefusedError:
        return "refused"
    except (TimeoutError, socket.timeout):
        return "timeout"
    except ssl.SSLError:
        return "tls error"
    except OSError:
        return "failed"
    return f"{(time.monotonic() - start) * 1000:.0f} ms"


def _test_ping(endpoint, timeout=3):
    if not endpoint:
        return "-"
    # QUIC and WireGuard servers have no TCP handshake to time.
    if endpoint.get("network") == "udp":
        return "udp"
    try:
        resolved = _resolved_addr(endpoint["server"], endpoint["port"])
    except (KeyError, TypeError):
        return "no DNS"
    if resolved is None:
        return "no DNS"
    family, kind, proto, _, addr = resolved
    with socket.socket(family, kind, proto) as s:
        s.settimeout(timeout)
        start = time.monotonic()
        try:
            s.connect(addr)
        except TimeoutError:
            return "timeout"
        except ConnectionRefusedError:
            return "refused"
        except OSError:
            return "failed"
        return f"{(time.monotonic() - start) * 1000:.0f} ms"


def _test_delay(backend_tag, url):
    query = urllib.parse.urlencode({"url": url, "timeout": 8000})
    status, body = _clash("GET", f"/proxies/{urllib.parse.quote(backend_tag, safe='')}/delay?{query}", timeout=12)
    if status == 200 and isinstance(body, dict) and "delay" in body:
        return f"{_s(body['delay'])} ms"
    return {0: "no API", 504: "timeout"}.get(status, "failed")


def _probe_login():
    """(user, password) of the probe and test listeners, drawn on each start (they reach any
    exit, so not every local user may); None when unreadable."""
    try:
        user, sep, password = read_text(_runtime_file("probe-login")).strip().partition(":")
    except OSError:
        return None
    return (user, password) if sep and user and password else None


def _timed_download(port):
    """Megabits per second through the test listener, None when nothing arrived.

    A CONNECT tunnel by hand, so no proxy variable in the environment can send it
    anywhere else.
    """
    conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=TEST_DOWNLOAD_SECONDS)
    login = _probe_login()
    auth = {"Proxy-Authorization": "Basic " + base64.b64encode(":".join(login).encode()).decode()} if login else {}
    conn.set_tunnel(TEST_DOWNLOAD_HOST, headers=auth)
    got = 0
    start = time.monotonic()
    try:
        conn.request("GET", TEST_DOWNLOAD_PATH, headers={"User-Agent": "proxy-ctl"})
        response = conn.getresponse()
        while response.status == 200 and time.monotonic() - start < TEST_DOWNLOAD_SECONDS:
            chunk = response.read(65536)
            if not chunk:
                break
            got += len(chunk)
    except (OSError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    return got * 8 / (time.monotonic() - start) / 1e6 if got else None


def _test_download(backend_tag, test):
    # ponytail: no lock, so two concurrent download tests measure each other's pick.
    status, _ = _clash("PUT", f"/proxies/{urllib.parse.quote(test['selector'], safe='')}", {"name": backend_tag})
    if not 200 <= status < 300:
        return "failed" if status else "no API"
    mbps = _timed_download(test["port"])
    return "failed" if mbps is None else f"{mbps:.1f} Mbit/s"


# --- pre-activation health -------------------------------------------------------
#
# An optional gate in front of activation: an outbound must actually work before
# it is pinned or a tunnel rides it, or a dead or DPI-intercepted exit takes the
# desktop's connectivity down with it (under TProxy, DNS included). The module
# turns the gate on (`proxy.preActivationCheck`); --check/--no-check flip one
# run, --force activates a failed outbound anyway.

PRE_ACTIVATION_FILE = "pre-activation.json"


def _pre_activation_default():
    """The module's toggle: on when the start script wrote the file with enable true."""
    policy = read_json_or("/etc/proxy-suite/health.json", {}) or read_json_or(_runtime_file(PRE_ACTIVATION_FILE), {})
    return bool(policy.get("enable"))


def _candidate_https(port, login):
    for host in (DOCTOR_PROBE_HOST[0], "example.com"):
        result = _proxy_head(port, login, host)
        if result.endswith(" ms"):
            return result
    return result


def _proxy_head(port, login, host):
    conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=5)
    auth = {"Proxy-Authorization": "Basic " + base64.b64encode(":".join(login).encode()).decode()} if login else {}
    start = time.monotonic()
    try:
        conn.set_tunnel(host, headers=auth)
        path = "/generate_204" if host == DOCTOR_PROBE_HOST[0] else "/"
        conn.request("HEAD", path, headers={"User-Agent": "proxy-ctl"})
        status = conn.getresponse().status
        if not 200 <= status < 400:
            return f"HTTP {status}"
    except (OSError, http.client.HTTPException):
        return "failed"
    finally:
        conn.close()
    return f"{(time.monotonic() - start) * 1000:.0f} ms"


def _outbound_health(tag, shares=None, test=None):
    """Test HTTPS on the requested outbound without changing an active selector."""
    xray = read_json_or(_runtime_file("xray-health.json"), {})
    if tag in xray.get("users", {}):
        result = _candidate_https(xray["port"], (xray["users"][tag], xray["password"]))
        return result.endswith(" ms"), f"HTTPS through candidate: {result}"
    if test is None:
        test = read_json_or(_runtime_file("outbound-test.json"), {})
    backend_tag = (test.get("outbounds") or {}).get(tag)
    if backend_tag:
        for url in ("https://www.gstatic.com/generate_204", "https://example.com/"):
            delay = _test_delay(backend_tag, url)
            if delay.endswith(" ms"):
                return True, f"HTTPS through candidate: {delay}"
        return False, f"HTTPS through candidate: {delay}"
    return False, "no end-to-end probe available; use --force for an explicit override"


def _gate_flags(args):
    """(gate flags seen, the args without them) - the flags travel at the end of a
    gated command, so the command's own parsing never meets them."""
    flags = {a for a in args if a in GATE_FLAGS}
    return flags, [a for a in args if a not in flags]


def _progress(message):
    print(f"Progress: {message}", file=sys.stderr, flush=True)


def _gate_activation(tags, flags):
    """Die before activating tags that fail their health check. --force skips the
    gate; --check/--no-check override the module's toggle for this run."""
    if "--force" in flags or "--no-check" in flags:
        return
    if not ("--check" in flags or _pre_activation_default()):
        return
    for tag in tags:
        _progress(f"Checking {tag}")
        ok, detail = _outbound_health(tag)
        if not ok:
            die(f"'{tag}' fails its health check ({detail}) - not activated; --force to override")
        print(f"health: {tag} - {detail}")


# --- doctor ---------------------------------------------------------------------
#
# One quick answer to "is the proxy, its DNS and its pin actually working", aimed at
# the failure it exists to catch: an entrypoint the ISP intercepts (TLS answered by
# a bogus certificate) or resets. Every dial through such a node then fails with
# x509: certificate signed by unknown authority; under TProxy, DNS dies with it,
# because port 53 is hijacked into the backend and DoT-853 rides the tunnel. A TCP
# ping sees none of this - the middlebox completes handshakes happily.

DOCTOR_PROBE_HOST = ("www.gstatic.com", 443)
DOCTOR_DOT = ("1.1.1.1", 853, "cloudflare-dns.com")
DOCTOR_PLAIN_DNS = ("1.1.1.1", "9.9.9.9")


def _dns_a_rcode(server, port, name, timeout=3):
    """(rcode, answer count) of an A/IN query over plain UDP; None on network failure."""
    import struct

    tid = os.urandom(2)
    qname = b"".join(bytes([len(part)]) + part.encode("idna") for part in name.split(".")) + b"\x00"
    query = tid + struct.pack(">HHHHH", 0x0100, 1, 0, 0, 0) + qname + struct.pack(">HH", 1, 1)
    try:
        family = socket.AF_INET6 if ":" in server else socket.AF_INET
        with socket.socket(family, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            s.sendto(query, (server, port))
            data, _ = s.recvfrom(512)
    except OSError:
        return None
    if len(data) < 12 or data[:2] != tid:
        return None
    return (data[3] & 0x0F, struct.unpack(">H", data[6:8])[0])


def _dns_canary(server, port=53):
    """A random .invalid name must not resolve. 'clean', 'poisoned' (an answer where
    there can be none), 'servfail' (rcode 2: the resolver's upstream is broken), or
    'no answer'."""
    name = f"proxy-doctor-{os.urandom(4).hex()}.invalid"
    result = _dns_a_rcode(server, port, name)
    if result is None:
        return "no answer"
    rcode, ancount = result
    if ancount:
        return "poisoned"
    if rcode == 2:
        return "servfail"
    return "clean"


def _resolv_nameservers():
    """The first nameserver from /etc/resolv.conf: what a stub-using app resolves with."""
    try:
        text = read_text("/etc/resolv.conf")
    except OSError:
        return []
    servers = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "nameserver":
            servers.append(parts[1])
        elif parts and parts[0] == "options" and "edns0" in parts:
            break
    return servers


def _recv_exact(sock, count):
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return data


def _socks_tls(host, port, listener, timeout=6):
    """CONNECT+TLS to (host, port) through a no-auth SOCKS5 listener.

    ('<ms> ms', '') on success, ('failure', 'why') otherwise. The SOCKS5 request is
    by domain, so the backend does the lookup - its DNS is part of what is tested.
    """
    import ssl
    import struct

    proxy_host, proxy_port = listener

    start = time.monotonic()
    try:
        with socket.create_connection((proxy_host, proxy_port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(b"\x05\x01\x00")
            if _recv_exact(s, 2) != b"\x05\x00":
                return ("no socks", "the listener refused no-auth")
            s.sendall(b"\x05\x01\x00\x03" + bytes([len(host)]) + host.encode() + struct.pack(">H", port))
            reply = _recv_exact(s, 4)
            if reply[1] != 0:
                return ("connect failed", f"SOCKS reply {reply[1]}")
            if reply[3] == 1:
                _recv_exact(s, 4 + 2)
            elif reply[3] == 3:
                _recv_exact(s, _recv_exact(s, 1)[0] + 2)
            elif reply[3] == 4:
                _recv_exact(s, 16 + 2)
            context = ssl.create_default_context()
            with context.wrap_socket(s, server_hostname=host):
                pass
    except (TimeoutError, socket.timeout):
        return ("timeout", "")
    except (ConnectionError, ConnectionRefusedError, ConnectionResetError, OSError) as e:
        return ("failed", e.strerror or str(e))
    return (f"{(time.monotonic() - start) * 1000:.0f} ms", "")


def _listener_port():
    """The local listener's port from the running config (mixed SOCKS); None when unreadable."""
    try:
        cfg = _read_root_json(_runtime_file("config.json"), "running config")
    except SystemExit:
        return None
    for inbound in cfg.get("inbounds") or []:
        if inbound.get("tag") == "mixed-in":
            return inbound.get("port") or inbound.get("listen_port")
    return None


def _healthy_outbound(probe=None):
    """First inventory-order outbound whose TLS probe succeeds; None when none do."""
    probe = probe or _probe_tls
    disabled = set(_outbound_disabled())
    shares = read_json_or(_runtime_file("outbound-share.json"), {}).get("outbounds") or {}
    tags = [t for t in _outbound_tags() if t not in disabled]
    with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as pool:
        results = {t: pool.submit(probe, *target) for t in tags if (target := _share_tls_target(t, shares))}
        for t in tags:
            if t in results and results[t].result().endswith(" ms"):
                if not _pre_activation_default() or _outbound_health(t)[0]:
                    return t
    return None


def _healthy_members(tags, probe=None, shares=None):
    """[(tag, ms), ...] the tags whose entrypoint TLS probe passes, probed concurrently,
    fastest first. Tags with nothing to handshake with (WARP, SSH, JSON-declared) are
    left out: an entrypoint probe cannot speak for them."""
    probe = probe or _probe_tls
    shares = shares if shares is not None else \
        read_json_or(_runtime_file("outbound-share.json"), {}).get("outbounds") or {}
    targets = {t: _share_tls_target(t, shares) for t in tags}
    testable = [t for t in tags if targets[t]]
    with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as pool:
        results = {t: pool.submit(probe, *targets[t]) for t in testable}
        healthy = [(t, int(r.result()[:-3])) for t, r in results.items() if r.result().endswith(" ms")]
    return sorted(healthy, key=lambda pair: pair[1])


def _repin_group(group, mode="fastest", probe=None, force=False, start=None):
    """Re-test a group's members and pin it to the fastest (mode "fastest") or the first
    (mode "first", declared order) healthy one. Returns the switch made.

    Honors an existing pin unless force. Nothing healthy: (None, reason) — the group
    keeps what it has rather than block on a guess.
    """
    start = start or _start_pin_unit
    _require_outbound_inventory()
    groups = _outbound_groups()
    info = groups.get(group) if isinstance(group, str) else None
    if info is None:
        die(f"Unknown group: {group}")
    pinned = _s(info.get("pinned") or "")
    if pinned and not force:
        return None, f"pinned to {pinned}; unpin or --force to re-pick"
    disabled = set(_outbound_disabled())
    members = [m for m in info.get("members") or [] if m != "block" and m not in disabled]
    if not members:
        return None, "no enabled member to test"
    healthy = _healthy_members(members, probe=probe)
    if not healthy:
        return None, "no member passed the entrypoint TLS probe"
    if mode != "fastest":
        order = {m: i for i, m in enumerate(members)}
        healthy = sorted(healthy, key=lambda pair: order[pair[0]])
    winner = healthy[0][0]
    if winner == pinned:
        return None, f"{winner} already picked and healthy"
    start(f"{group}/{winner}")
    return winner, f"{winner} ({healthy[0][1]} ms)"


def doctor_report(quick=False, fix=False, progress=None):
    """The battery: one dict per check, then a verdict. Check statuses: ok, warn, bad, skip.

    All checks run concurrently; the slowest timeout bounds the whole report, so a
    TUI tab load waits seconds, not their sum.
    """
    checks = []
    fixes = []

    def run(name, thunk):
        checks.append((name, thunk))

    inventory = read_json_or(env("OUTBOUND_INVENTORY_FILE", f"{runtime_dir()}/proxy-suite-socks/outbounds.json"), {})
    pinned = inventory.get("pinned")
    shares = read_json_or(_runtime_file("outbound-share.json"), {}).get("outbounds") or {}
    pin_target = _share_tls_target(pinned, shares) if isinstance(pinned, str) else None

    def proxy_check():
        if svc_active("proxy-suite-socks"):
            return ("ok", "active")
        return ("bad", "not active - run: proxy-ctl proxy on")

    run("proxy", proxy_check)
    # Read synchronously: the dns-plain check's detail depends on it, and the
    # checks themselves run concurrently.
    tproxy_state = svc_state("proxy-suite-tproxy") if svc_exists("proxy-suite-tproxy") else "off"
    tproxy_on = tproxy_state == "active"
    dns_policy = read_json_or(_runtime_file(PRE_ACTIVATION_FILE), {})
    host_policy = read_json_or("/etc/proxy-suite/health.json", {}) if dns_policy.get("dnsOwner") == "external" else {}
    external_dns = dns_policy.get("dnsOwner") == "external"
    dae_on = host_policy.get("dnsOwner") == "dae" and svc_active("dae")
    if host_policy.get("dnsOwner") == "dae":
        run("dns-owner", lambda: ("ok", "external resolver; DAE active") if dae_on else ("warn", "external resolver configured; DAE inactive"))
    run("tproxy", lambda: ("ok", "on" if tproxy_on else "off"))
    activation = read_json_or("/run/proxy-suite-activation/last.json", {})
    if activation:
        def last_switch():
            age = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(activation["time"]))
            elapsed = f" ({activation['elapsed']} s)" if "elapsed" in activation else ""
            return "ok" if activation["stage"] == "verified" else "warn", f"{age} {activation.get('pin', '(unknown)')} {activation['stage']}{elapsed}: {activation['detail']}"

        run("last-switch", last_switch)
    if pin_target or (pinned and _pre_activation_default()):
        def pin_check():
            if _pre_activation_default():
                ok, detail = _outbound_health(pinned)
                return "ok" if ok else "bad", f"{pinned}: {detail}"
            result = _probe_tls(*pin_target)
            if result.endswith(" ms"):
                return ("ok", f"{pinned}: {result}")
            return ("bad", f"{pinned}: {result} - the pin's entrypoint is intercepted or down")

        run("pin", pin_check)
    else:
        checks.append(("pin", lambda: ("skip", "no top-level pin: the selection picks")))

    def stub_check():
        servers = _resolv_nameservers()
        if not servers:
            return ("skip", "no nameserver in /etc/resolv.conf")
        outcome = _dns_canary(servers[0])
        status = {"clean": "ok", "poisoned": "bad", "servfail": "warn"}.get(outcome, "warn")
        return (status, f"via {servers[0]}: {outcome}")

    run("dns-stub", stub_check)

    def plain_check():
        outcomes = {s: _dns_canary(s) for s in DOCTOR_PLAIN_DNS}
        worst = "ok"
        if any(o == "poisoned" for o in outcomes.values()):
            worst = "bad"
        elif any(o != "clean" for o in outcomes.values()):
            worst = "warn"
        where = "DAE active" if dae_on else ("the hijacked path" if tproxy_on else "direct")
        detail = ", ".join(f"{s}: {o}" for s, o in outcomes.items())
        if worst == "ok" and tproxy_on and not dae_on:
            detail += " (answered by the backend's resolver)"
        return (worst, f"{where} - {detail}")

    run("dns-plain", plain_check)
    if external_dns:
        def lookup_check():
            servers = _resolv_nameservers()
            if not servers:
                return ("bad", "no nameserver in /etc/resolv.conf")
            host = DOCTOR_PROBE_HOST[0]
            answer = _dns_a_rcode(servers[0], 53, host)
            if answer and answer[0] == 0 and answer[1] > 0:
                return ("ok", f"{host} via {servers[0]}")
            return ("bad", f"{host} via {servers[0]}: no successful DNS answer")

        run("dns-lookup", lookup_check)
    else:
        run("dot", lambda: (("ok", f"{DOCTOR_DOT[0]}: reachable") if (r := _probe_tls(*DOCTOR_DOT)).endswith(" ms") else ("bad", f"{DOCTOR_DOT[0]}: {r}")))
    if not quick:
        def nodes_check():
            disabled = set(_outbound_disabled())
            tags = [t for t in _outbound_tags() if t not in disabled and _share_tls_target(t, shares)]
            unprobed = max(0, len(tags) - DOCTOR_NODES_CAP)
            tags = tags[:DOCTOR_NODES_CAP]
            with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as pool:
                results = {t: pool.submit(_probe_tls, *_share_tls_target(t, shares)) for t in tags}
                bad = [(t, f.result()) for t, f in results.items() if not f.result().endswith(" ms")]
            if not bad:
                detail = f"all {len(tags)} TLS entrypoints healthy"
            else:
                shown = ", ".join(f"{t} ({r})" for t, r in bad[:5])
                more = f", +{len(bad) - 5} more" if len(bad) > 5 else ""
                detail = f"{len(bad)} of {len(tags)} bad: {shown}{more}"
            if unprobed:
                detail += f", +{unprobed} unprobed"
            return ("warn" if bad else "ok", detail)

        run("nodes", nodes_check)

    listener = _listener_port()

    def fetch_check():
        if not listener:
            return ("skip", f"cannot read the running config - {ask_group()}")
        result, why = _socks_tls(*DOCTOR_PROBE_HOST, ("127.0.0.1", listener))
        if result.endswith(" ms"):
            return ("ok", f"via 127.0.0.1:{listener}: {result}")
        return ("bad", f"via 127.0.0.1:{listener}: {result}{(' - ' + why) if why else ''}")

    run("fetch", fetch_check)

    with ThreadPoolExecutor(max_workers=len(checks) or 1) as pool:
        if progress:
            progress(f"Running {len(checks)} doctor checks")
        pending = {pool.submit(thunk): name for name, thunk in checks}
        results = {}
        for count, future in enumerate(as_completed(pending), 1):
            name = pending[future]
            status, detail = future.result()
            results[name] = {"name": name, "status": status, "detail": detail}
            if progress:
                progress(f"{count}/{len(checks)} {name} - {status}")
        done = [results[name] for name, _ in checks]

    if fix:
        pin_row = next((c for c in done if c["name"] == "pin"), None)
        if pin_row and pin_row["status"] == "bad":
            healthy = _healthy_outbound()
            if healthy:
                try:
                    _start_pin_unit(healthy)
                    fixes.append(f"pinned {healthy} (was {pinned})")
                except SystemExit:
                    fixes.append(f"pinning {healthy} failed - see: proxy-ctl logs {PIN_UNIT.rstrip('@')}")
            else:
                fixes.append("no healthy outbound to pin - the whole subscription is unreachable")

    verdict = "bad" if any(c["status"] == "bad" for c in done) else "warn" if any(c["status"] == "warn" for c in done) else "ok"
    return {"verdict": verdict, "checks": done, "fixes": fixes}


# What the last doctor run saw and did, for the front ends and for answering "what
# did the timer do": written next to the outbound inventory, world-readable.
DOCTOR_STATE = "doctor.json"
DOCTOR_STATE_FIXES = 10


def _doctor_state_path():
    return os.path.join(os.path.dirname(env("OUTBOUND_INVENTORY_FILE", f"{runtime_dir()}/proxy-suite-socks/outbounds.json")), DOCTOR_STATE)


def doctor_last():
    """(when, verdict, fixes) of the last run that could write the state file, or None."""
    state = read_json_or(_doctor_state_path(), {})
    if not state.get("when"):
        return None
    return (state["when"], state.get("verdict") or "", [str(f) for f in state.get("fixes") or []])


def _doctor_write_state(report):
    try:
        state = read_json_or(_doctor_state_path(), {})
        stamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        fixes = (state.get("fixes") or [])[-(DOCTOR_STATE_FIXES - 1):] + [f"{stamp} {f}" for f in report["fixes"]]
        text = json.dumps({"when": time.time(), "verdict": report["verdict"], "fixes": fixes}, ensure_ascii=False)
        _spool_write(_doctor_state_path(), text, mode=0o644)
    except OSError:
        pass  # A user-run doctor cannot write the root-owned runtime dir: the state is root's log.


def cmd_doctor(*args):
    flags = {a for a in args if a.startswith("-")}
    if flags - {"--json", "--quick", "--fix", "--quiet"} or any(not a.startswith("-") for a in args):
        usage("doctor [--json] [--quick] [--fix] [--quiet]")
    quiet = "--quiet" in flags
    report = doctor_report(quick="--quick" in flags, fix="--fix" in flags, progress=None if quiet or "--json" in flags else _progress)
    _doctor_write_state(report)
    if "--json" in flags:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    if quiet and not report["fixes"]:
        return
    width = max(len(c["name"]) for c in report["checks"])
    print("proxy-suite doctor")
    for check in report["checks"]:
        print(f"  {check['name']:<{width}}  {check['status']:<4} {check['detail']}")
    print(f"verdict: {report['verdict']}")
    for fix_line in report["fixes"]:
        print(f"fixed:   {fix_line}")
    if "--fix" in flags and not report["fixes"]:
        print("nothing to fix - the report's fixable failure (a bad pin) did not occur")


def cmd_outbounds_test(*args):
    flags = [a for a in args if a.startswith("-")]
    for flag in flags:
        if flag[2:] not in OUTBOUND_TESTS or not flag.startswith("--"):
            die(f"Unknown option: {flag}")
    tests = [t for t in OUTBOUND_TESTS if f"--{t}" in flags] or ["ping", "delay"]
    _require_outbound_inventory()
    known = _outbound_tags()
    tags = [a for a in args if not a.startswith("-")] or known
    for tag in tags:
        if tag not in known:
            die(f"Unknown outbound: {tag}")

    notes = []
    endpoints = {}
    if "ping" in tests:
        try:
            endpoints = read_json(_runtime_file("outbound-endpoints.json"))
        except PermissionError:
            notes.append(f"ping: cannot read the servers - {ask_group()}.")
        except (OSError, ValueError):
            pass
    tls_targets = {}
    if "tls" in tests:
        try:
            shares = _read_root_json(_runtime_file("outbound-share.json"), "outbounds").get("outbounds") or {}
            tls_targets = {t: _share_tls_target(t, shares) for t in tags}
        except SystemExit:
            notes.append(f"tls: cannot read the share URLs - {ask_group()}.")
            tests.remove("tls")
    test = {}
    if "delay" in tests or "download" in tests:
        try:
            test = read_json(_runtime_file("outbound-test.json"))
        except (OSError, ValueError):
            message = "Real delay and download need the sing-box or hybrid backend (restart proxy-suite-socks after an upgrade)."
            if flags:
                die(message)
            tests.remove("delay")
            notes.append(message)
    backend = test.get("outbounds") or {}

    def cell(kind, tag):
        if kind == "ping":
            return _test_ping(endpoints.get(tag))
        if kind == "tls":
            target = tls_targets.get(tag)
            return "-" if not target else _probe_tls(*target)
        if not backend.get(tag):
            return "-"
        if kind == "delay":
            return _test_delay(backend[tag], test.get("url") or URL_TEST_DEFAULT)
        return _test_download(backend[tag], test)

    # Ping and delay all at once, and done before any download competes with them.
    # Rows stream as their tag's pool tests finish - a whole subscription is
    # minutes of pool work, and a blank screen until then (the TUI dialog shows
    # exactly the lines printed) helps nobody. The n/N marker rides each row:
    # a rewritten counter line is not an option where \r only ever adds lines.
    width = max([12] + [len(t) + 2 for t in tags])
    print(f"  {'TAG':<{width}}" + "".join(f"{k.upper():<12}" for k in tests).rstrip(), flush=True)
    early = {}
    done_count = 0

    def print_row(tag, cells):
        nonlocal done_count
        done_count += 1
        row = f"  {tag:<{width}}" + "".join(f"{c:<12}" for c in cells).rstrip()
        print(f"{row}  {done_count}/{len(tags)}", flush=True)

    # Downloads one at a time after the pool (they share the test listener), so
    # with a download asked for, a row waits for its download too: one row per tag.
    with ThreadPoolExecutor(max_workers=16) as pool:
        futures = {(k, t): pool.submit(cell, k, t) for t in tags for k in tests if k != "download"}
        keys = {f: key for key, f in futures.items()}
        waiting = {t: {k for k in tests if k != "download"} for t in tags}
        for future in as_completed(set(futures.values())):
            k, t = keys[future]
            early[(k, t)] = future.result()
            waiting[t].discard(k)
            if not waiting[t] and "download" not in tests:
                print_row(t, [early[(k, t)] for k in tests])
    if "download" in tests:
        for t in tags:
            print_row(t, [early[(k, t)] if k != "download" else cell(k, t) for k in tests])
    for note in notes:
        print(note, file=sys.stderr)


def _latency_ms(text):
    """Milliseconds from a test cell like ``"123 ms"``, or None for non-results."""
    match = re.search(r"(\d+(?:\.\d+)?)\s*ms", str(text or ""))
    return float(match.group(1)) if match else None


def cmd_outbounds_rank(*args):
    """Rank outbounds by latency (delay, ping as fallback); --select pins the fastest."""
    select = "--select" in args
    gate, args = _gate_flags(args)
    unknown = [a for a in args if a.startswith("-") and a != "--select"]
    if unknown:
        die(f"Unknown option: {unknown[0]}")
    _require_outbound_inventory()
    all_tags = _outbound_tags()
    disabled = set(_outbound_disabled())
    named = [a for a in args if not a.startswith("-")]
    tags = named or [t for t in all_tags if t not in disabled]
    for tag in tags:
        if tag not in all_tags:
            die(f"Unknown outbound: {tag}")

    endpoints = {}
    try:
        endpoints = read_json(_runtime_file("outbound-endpoints.json"))
    except (PermissionError, OSError, ValueError):
        pass
    test = {}
    try:
        test = read_json(_runtime_file("outbound-test.json"))
    except (OSError, ValueError):
        pass
    backend = test.get("outbounds") or {}

    xray = read_json_or(_runtime_file("xray-health.json"), {})

    def latency(tag):
        if tag in xray.get("users", {}):
            return _latency_ms(_candidate_https(xray["port"], (xray["users"][tag], xray["password"])))
        if backend.get(tag):
            ms = _latency_ms(_test_delay(backend[tag], test.get("url") or URL_TEST_DEFAULT))
            if ms is not None:
                return ms
        return _latency_ms(_test_ping(endpoints.get(tag)))

    with ThreadPoolExecutor(max_workers=16) as pool:
        _progress(f"Ranking {len(tags)} outbounds")
        pending = {pool.submit(latency, tag): index for index, tag in enumerate(tags)}
        rows = [None] * len(tags)
        for count, future in enumerate(as_completed(pending), 1):
            index = pending[future]
            tag, ms = tags[index], future.result()
            rows[index] = (tag, ms)
            result = "no measurement" if ms is None else f"{ms:.0f} ms"
            _progress(f"{count}/{len(tags)} {tag} - {result}")
    rows.sort(key=lambda row: (row[1] is None, row[1] if row[1] is not None else float("inf")))

    width = max([12] + [len(tag) + 2 for tag in tags])
    print(f"  {'TAG':<{width}}{'LATENCY':<12}")
    for tag, ms in rows:
        print(f"  {tag:<{width}}{(f'{ms:.0f} ms' if ms is not None else '-'):<12}", flush=True)

    winner, best = rows[0] if rows else (None, None)
    if not select:
        return
    if best is None:
        print("No outbound measured; nothing pinned.", file=sys.stderr)
        return
    # Latency is not health: the gate, when on, walks the ranking down to the
    # first outbound that actually works. --force keeps fastest-overall.
    candidates = [tag for tag, ms in rows if ms is not None]
    if not gate.intersection({"--force", "--no-check"}) and ("--check" in gate or _pre_activation_default()):
        winner = None
        for index, tag in enumerate(candidates, 1):
            _progress(f"Checking ranked candidate {index}/{len(candidates)}: {tag}")
            ok, detail = _outbound_health(tag)
            _progress(f"{tag}: {detail}")
            if ok:
                winner = tag
                break
        if winner is None:
            die("Every ranked outbound fails its health check - nothing pinned; --force to pin the fastest anyway")
        if winner != candidates[0]:
            print(f"\nFastest was {candidates[0]}; it fails its health check. Pinning: {winner}")
    print(f"\nFastest: {winner}")
    # The gate already ran above (or was forced off); cmd_pin must not repeat it.
    cmd_pin(winner, "--no-check")


def _outbound_tree(inventory):
    """[(depth, tag, parent group or "")] in display order: the top level, each group's members under it.

    An inventory from before groups has no "top": every tag is top level then.
    """
    groups = inventory.get("groups") or {}
    rows = []

    def walk(tag, depth, parent, path):
        rows.append((depth, tag, parent))
        if tag in groups and tag not in path:
            for member in groups[tag].get("members") or []:
                walk(_s(member), depth + 1, tag, (*path, tag))

    for tag in inventory.get("top") or inventory.get("tags") or []:
        walk(_s(tag), 0, "", ())
    return rows


def _outbounds_list():
    _require_outbound_inventory()
    inventory = _outbound_inventory()
    pinned = _s(inventory.get("pinned") or "")
    sources = inventory.get("sources") or {}
    detours = inventory.get("detours") or {}
    excluded = set(inventory.get("excluded") or [])
    disabled = set(_outbound_disabled())
    groups = inventory.get("groups") or {}
    # One Clash API read for every group's pick, only when there are groups.
    nows = _group_nows() if groups else {}
    current = _outbound_current()
    down = {t for t, m in (_group_state().get("members") or {}).items() if isinstance(m, dict) and m.get("up") is False}
    reputation = _reputation_by_tag()

    print(f"Selection: {_s(inventory.get('selection') or 'first')}")
    print(f"Pinned:    {pinned or '(none)'}")
    if current:
        print(f"Current:   {current}")
    print()
    # The reputation column only once the autoProxy prober has checked some exit.
    rep = (lambda tag: f"{reputation.get(tag, '-'):<16} ") if reputation else (lambda tag: "")
    print(f"  {'TAG':<34} {'REPUTATION':<16} SOURCE" if reputation else f"  {'TAG':<34} SOURCE")
    for depth, tag, parent in _outbound_tree(inventory):
        if parent:
            info = groups.get(parent) or {}
            chosen, live = _s(info.get("pinned") or ""), nows.get(parent, "")
        else:
            chosen, live = pinned, current
        mark = " "
        if tag == chosen:
            mark = "*"
        elif not chosen and tag == live:
            mark = ">"
        elif tag in disabled:
            mark = "-"
        if tag in groups:
            info = groups[tag]
            source = f"group: {_s(info.get('strategy') or 'failover')}"
            notes = [f"pinned {_s(info['pinned'])}"] if info.get("pinned") else [f"using {nows[tag]}"] if nows.get(tag) else []
        else:
            source = _s(sources.get(tag) or "-")
            notes = [f"via {_s(detours[tag])}"] if tag in detours else []
        if tag in disabled:
            notes.append("disabled")
        elif tag in down:
            notes.append("down")
        elif not parent and tag in excluded:
            notes.append("never picked")
        name = "  " * depth + tag
        print(f" {mark}{name:<34} {rep(tag)}{', '.join([source, *notes])}")


# --- sharing ------------------------------------------------------------------
#
# The socks start script writes outbound-share.json, root and userControl's group only:
# the URL each outbound was given (none for one declared as JSON, WARP or SSH) and its
# backend JSON. A URL is never rebuilt from JSON. `proxy config` turns the running config into one another
# device can import (proxy_export).


def _read_root_json(path, what):
    if not os.path.isfile(path):
        die(f"No {what} yet - is proxy-suite-socks running?")
    if not readable(path):
        denied(path)
    return read_json(path)


def _share_args(args, flags, noun):
    rest = [a for a in args if not a.startswith("-")]
    given = [a for a in args if a.startswith("-")]
    for flag in given:
        if flag not in flags:
            die(f"Unknown option: {flag}")
    if len(rest) != 1 or len(given) > 1:
        usage(f"{noun} link <tag> [{'|'.join(flags)}]")
    return rest[0], given[0] if given else ""


def _json_text(value):
    return json.dumps(value, indent=2, ensure_ascii=False)


def _outbound_share_entry(tag):
    """What the socks start script recorded for an outbound: the URL it was given, and its backend JSON."""
    entry = (_read_root_json(_runtime_file("outbound-share.json"), "outbounds").get("outbounds") or {}).get(tag)
    if entry is None:
        die(f"Unknown outbound: {tag}")
    return entry


def _outbound_link(*args):
    tag, flag = _share_args(args, ("--qr", "--json", "--config"), "proxy outbounds")
    if flag == "--config":
        _config_export(only=tag)
        return
    entry = _outbound_share_entry(tag)
    ob = entry.get("outbound") or {}
    # Its JSON without the interface (an AmneziaWG "interface" outbound) is plain direct, as
    # proxy_export leaves it out of `--config`.
    if _proxy_export().interface_bound(ob) and (flag == "--json" or not entry.get("url")):
        die(f"Cannot share {tag}: it goes out through an interface of this host, and anywhere else would be plain direct.")
    if flag == "--json":
        print(_json_text(_proxy_export().portable_outbound(ob)))
    elif not entry.get("url"):
        die(f"{tag} has no URL (it was not given as one) - use --json.")
    else:
        _emit(_s(entry["url"]), flag == "--qr")


def _subscription_link(*args):
    tag, flag = _share_args(args, ("--qr",), "proxy subs")
    url = (_read_root_json(_runtime_file("outbound-share.json"), "subscriptions").get("subscriptions") or {}).get(tag)
    if not url:
        die(f"Unknown subscription: {tag}")
    _emit(_s(url), flag == "--qr")


def _module(name):
    # Not PYTHONPATH: that would reach every command `apps run` starts.
    sys.path.append(env("PROXY_CTL_MODULES", os.path.dirname(os.path.abspath(__file__))))
    return importlib.import_module(name)


def _proxy_export():
    return _module("proxy_export")


def _config_export(*args, only=None):
    proxy_export = _proxy_export()

    for arg in args:
        if arg != "--raw":
            usage("proxy config [--raw]")
    cfg = _read_root_json(_runtime_file("config.json"), "running config")
    if "--raw" in args:
        sidecar = _runtime_file("xray-sidecar.json")
        print(_json_text({"sing-box": cfg, "xray": read_json(sidecar)} if os.path.isfile(sidecar) else cfg))
        return
    if only is not None and only not in _outbound_tags():
        die(f"Unknown outbound: {only}")
    def read_local(path):
        # Only the ASN lists asn.nix writes, as root's start script named them.
        if os.path.dirname(path) != env("ASN_DIR", f"{state_dir()}/asn"):
            return None
        try:
            rules = read_json(path).get("rules")
        except (OSError, ValueError, AttributeError):
            return None
        return rules if isinstance(rules, list) else None

    try:
        cfg, warnings = proxy_export.portable(cfg, only, read_local)
    except ValueError as e:
        # Why each outbound stayed behind, when that left none.
        for warning in getattr(e, "warnings", []):
            print(f"warning: {warning}", file=sys.stderr)
        die(f"Cannot export: {e}")
    print(_json_text(cfg))
    sys.stdout.flush()
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)


def _pin_args(args, verb):
    """(tag, group) from `pin [tag] [--in <group>]` or `unpin [--in <group>]`."""
    args = list(args)
    group = ""
    if "--in" in args:
        i = args.index("--in")
        group = args[i + 1] if i + 1 < len(args) else ""
        del args[i : i + 2]
        if not group:
            usage(f"proxy {verb} {'[tag] ' if verb == 'pin' else ''}--in <group>")
        if group not in _outbound_groups():
            die(f"Unknown group: {group}")
    for arg in args:
        if arg.startswith("-"):
            die(f"Unknown option: {arg}")
    if verb == "unpin" and args:
        usage("proxy unpin [--in <group>]")
    if len(args) > 1:
        usage("proxy pin [tag] [--in <group>]")
    return (args[0] if args else ""), group


def _pick_pin(choices, header):
    status, tag = _run(
        ["fzf", "--prompt=pin> ", "--height=40%", "--reverse", f"--header={header}"],
        capture=True,
        stdin="".join(f"{t}\n" for t in choices),
    )
    tag = tag.strip("\n")
    # Dismissed.
    return "" if status else tag


def unit_escape(text):
    """systemd-escape, in-process: proxy-suitectl hosts have no systemd to run it from."""
    out = []
    for i, byte in enumerate(text.encode()):
        char = chr(byte)
        if char == "/":
            out.append("-")
        elif (char == "." and i == 0) or not (char.isascii() and (char.isalnum() or char in ":_.")):
            out.append(f"\\x{byte:02x}")
        else:
            out.append(char)
    return "".join(out)


PIN_UNIT = "proxy-suite-outbound-pin@"
# systemd's limit on a unit's name, ".service" included.
UNIT_NAME_MAX = 255
PIN_HASH_LEN = 12


def _pin_name_short(name, limit):
    """name, or when its escape is longer than limit, as much of its start as fits, "~" and
    the first PIN_HASH_LEN hex digits of its SHA-256: the pin script finds the name by those."""
    if len(unit_escape(name)) <= limit:
        return name
    tail = "~" + hashlib.sha256(name.encode()).hexdigest()[:PIN_HASH_LEN]
    head = name
    while head and len(unit_escape(head + tail)) > limit:
        head = head[:-1]
    return head + tail


def _pin_instance(instance):
    """The pin unit's instance for a tag, group/member or group/, short enough for a unit
    name: escaped, a Cyrillic letter is 8 characters. Group and member are shortened apart,
    so the "/" between them stays."""
    room = UNIT_NAME_MAX - len(PIN_UNIT) - len(".service")
    if len(unit_escape(instance)) <= room:
        return instance
    if "/" not in instance:
        return _pin_name_short(instance, room)
    group, member = instance.split("/", 1)
    group = _pin_name_short(group, max((room - 1) // 2, room - 1 - len(unit_escape(member))))
    return f"{group}/{_pin_name_short(member, room - 1 - len(unit_escape(group)))}"


def _start_pin_unit(instance):
    _progress(f"Applying pin {instance or '(automatic)'}")
    unit = PIN_UNIT + unit_escape(_pin_instance(instance))
    if systemctl("start", f"{unit}.service")[0]:
        die(f"Failed - see: proxy-ctl logs {unit}")


def cmd_pin(*args):
    gate, args = _gate_flags(args)
    tag, group = _pin_args(args, "pin")
    if not tag:
        if not (os.isatty(0) and os.isatty(1)):
            usage(f"proxy pin <tag> [--in <group>] [{'|'.join(GATE_FLAGS)}]")
        _require_outbound_inventory()
        disabled = _outbound_disabled()
        if group:
            info = _outbound_groups()[group]
            choices = [m for m in info.get("members") or [] if m not in disabled and m != "block"]
            header = f"{group} pinned: {_s(info.get('pinned') or '') or '(none)'}"
        else:
            choices = [t for t in _outbound_tags() + list(_outbound_groups()) if t not in disabled]
            header = f"pinned: {_s(_outbound_inventory().get('pinned') or '') or '(none)'}"
        tag = _pick_pin(choices, header)
        if not tag:
            return
    # The inventory too: the marker sits in a dir only root and the group can look into.
    if os.path.exists(_outbound_disabled_marker(tag)) or tag in _outbound_disabled():
        die(f"Outbound '{tag}' is disabled; enable it first: proxy-ctl proxy outbounds enable {tag}")
    _gate_activation([tag], gate)
    if group:
        if tag not in (_outbound_groups()[group].get("members") or []):
            die(f"'{tag}' is not in group '{group}'. See: proxy-ctl proxy groups")
        _start_pin_unit(f"{group}/{tag}")
        print(f"Pinned in {group}: {tag}")
        return
    _start_pin_unit(tag)
    print(f"Pinned: {tag}")


def cmd_unpin(*args):
    _, group = _pin_args(args, "unpin")
    if group:
        _start_pin_unit(f"{group}/")
        print(f"Unpinned in {group}: it picks again.")
        return
    if systemctl("start", "proxy-suite-outbound-unpin.service")[0]:
        die("Failed - see: proxy-ctl logs proxy-suite-outbound-unpin")
    print("Unpinned: the configured selection picks again.")


# --- outbound groups ----------------------------------------------------------
#
# proxy.groups and runtime <tag>.group files (in the runtime outbound dir) are resolved by the
# start script, which lists them in the inventory: strategy, members in order, and the pin.
# proxy-suite-outbound-groups runs `proxy groups watch` for the failover ones.

GROUP_STRATEGIES = ("failover", "urltest", "selector")
# A member is down after this many failed tests in a row, or after one that follows a hint.
GROUP_MISSES_DOWN = 2
# A member that was down is up again after this many passes in a row.
GROUP_PASSES_UP = 3
GROUP_TEST_TIMEOUT_MS = 5000
# A watchdog refreshes its no-ipv4/ mark every probe (15 s); one it stopped refreshing is void.
GROUP_NO_IPV4_FRESH = 60


def _outbound_groups():
    """{group: {strategy, failback, interval, members, pinned, runtime}}, as the running backend took them."""
    groups = _outbound_inventory().get("groups") or {}
    return groups if isinstance(groups, dict) else {}


def _groups_dir():
    """proxy-suite-outbound-groups' runtime dir: health/ for hints, groups-state.json for the front ends."""
    return os.path.join(runtime_dir(), "proxy-suite-outbound-groups")


def _group_state():
    """What the watcher last saw: {"groups": {group: {"now"}}, "members": {tag: {"up", "since"}}}."""
    state = read_json_or(os.path.join(_groups_dir(), "groups-state.json"), {})
    return state if isinstance(state, dict) else {}


def _group_nows():
    """{group: the member it uses now} for every sing-box group, the top-level "proxy" included."""
    status, body = _clash("GET", "/proxies", timeout=5)
    proxies = body.get("proxies") if status == 200 and isinstance(body, dict) else None
    if not isinstance(proxies, dict):
        return {}
    return {_s(name): _s(p["now"]) for name, p in proxies.items() if isinstance(p, dict) and p.get("now")}


def _duration(text, fallback=30.0):
    """Seconds in a Go duration ("30s", "3m", "1h30m")."""
    total = 0.0
    for number, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h)", str(text or "")):
        total += float(number) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit]
    return total or fallback


class GroupWatch:
    """Moves failover groups, and "failover" selection, to the first member that works.

    Every group is tested on its interval; a hint (a file a watchdog touches in health/, named
    after the outbound it saw fail) tests that outbound at once. A member is down after
    GROUP_MISSES_DOWN failed tests in a row, or one failed test right after a hint; one that was
    down is up again after GROUP_PASSES_UP passes. With failback the group goes back to an
    earlier member once it is up; without, it stays until its member goes down. Pinned groups
    are left alone. urltest groups are sing-box's to move; a hint only makes them test now.

    Switching only steers new connections (the selectors keep what is open). What a member
    that went down still carries through a group is closed through the Clash API once the
    group has moved off it, so its clients reconnect through the new one; going back to an
    earlier member on failback closes nothing, since the one it leaves still works.

    The test URL goes out over IPv6 where the outbound prefers it (WARP does), so it cannot
    tell that IPv4 stopped, and with it every client that hands over an IPv4 address. The
    AmneziaWG watchdog probes IPv4 itself: while it keeps a mark in no-ipv4/, a directory only
    this watcher's own user (root, on a privileged host) can write to, the member fails its
    tests. Unlike a hint, the mark decides, so it is taken only from there.
    """

    def __init__(self, clash=None, clock=time.monotonic, wall=time.time):
        self.clash = clash or _clash
        self.clock = clock
        self.wall = wall
        self.health = {}  # tag -> {"up", "misses", "passes", "since"}
        self.due = {}  # group -> clock time of its next test
        self.seen_hints = {}  # tag -> hint file mtime already acted on
        self.without_ipv4 = set()  # tags whose no-ipv4 mark was in force at their last test
        # Downs counted as they come: a group looks at what went down since it last did, though
        # another group's test (one due sooner) may have found it.
        self.downs = 0
        self.went_down = {}  # tag -> self.downs as it went down
        self.downs_seen = {}  # group -> self.downs when it last closed what was stale

    @staticmethod
    def watched(inventory):
        """{group: info} to watch, with "proxy" standing for the top level when its selection is failover."""
        groups = {g: dict(v) for g, v in (inventory.get("groups") or {}).items() if isinstance(v, dict)}
        if inventory.get("selection") == "failover":
            skip = set(inventory.get("excluded") or []) | set(inventory.get("disabled") or [])
            groups["proxy"] = {
                "strategy": "failover",
                "failback": True,
                "interval": "30s",
                "members": [t for t in inventory.get("top") or [] if t not in skip],
                "pinned": _s(inventory.get("pinned") or ""),
            }
        return groups

    @staticmethod
    def inner_first(groups):
        """Group names with every group they contain before them."""
        order = []

        def visit(name, path):
            if name in order or name in path:
                return
            for member in groups[name].get("members") or []:
                if member in groups:
                    visit(member, path + [name])
            order.append(name)

        for name in groups:
            visit(name, [])
        return order

    def no_ipv4(self, tag):
        """Whether a watchdog marks tag as carrying no IPv4: a fresh file in no-ipv4/, both it and
        the directory this user's, nobody else able to write there."""
        if not tag or "/" in tag or tag in (".", ".."):
            return False
        directory = os.path.join(_groups_dir(), "no-ipv4")
        try:
            d = os.lstat(directory)
            f = os.lstat(os.path.join(directory, tag))
        except OSError:
            return False
        if not stat.S_ISDIR(d.st_mode) or d.st_uid != os.geteuid() or d.st_mode & 0o022:
            return False
        if not stat.S_ISREG(f.st_mode) or f.st_uid != d.st_uid:
            return False
        return self.wall() - f.st_mtime <= GROUP_NO_IPV4_FRESH

    def ipv4_back(self, tag):
        """Whether tag, out by its no-IPv4 mark, has had IPv4 again on its watchdog's last
        GROUP_PASSES_UP probes: the mark holds the passes in a row it counts towards lifting it."""
        if not self.no_ipv4(tag):
            return False
        try:
            fd = os.open(os.path.join(_groups_dir(), "no-ipv4", tag), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as f:
                text = f.read(16).strip()
        except OSError:
            return False
        return text.isdigit() and int(text) >= GROUP_PASSES_UP

    def test(self, tag, url):
        marked = self.no_ipv4(tag)
        if marked != (tag in self.without_ipv4):
            print(f"{tag}: {'no IPv4 through it, says its watchdog' if marked else 'IPv4 through it again'}", file=sys.stderr)
            (self.without_ipv4.add if marked else self.without_ipv4.discard)(tag)
        if marked:
            return False
        query = urllib.parse.urlencode({"url": url, "timeout": GROUP_TEST_TIMEOUT_MS})
        status, body = self.clash("GET", f"/proxies/{urllib.parse.quote(tag, safe='')}/delay?{query}", timeout=GROUP_TEST_TIMEOUT_MS / 1000 + 3)
        return status == 200 and isinstance(body, dict) and "delay" in body

    def record(self, tag, ok, hinted=False):
        # Logged: each miss of a member still up, and its going down and up. A hiccup that heals
        # before the member goes down leaves those misses, and nothing else, behind.
        h = self.health.setdefault(tag, {"up": True, "misses": 0, "passes": 0, "since": self.wall()})
        if ok:
            h["misses"], h["passes"] = 0, h["passes"] + 1
            if not h["up"] and h["passes"] >= GROUP_PASSES_UP:
                h["up"], h["since"] = True, self.wall()
                print(f"{tag}: up again", file=sys.stderr)
        else:
            h["passes"], h["misses"] = 0, h["misses"] + 1
            if h["up"]:
                print(f"{tag}: test failed ({h['misses']}/{1 if hinted else GROUP_MISSES_DOWN}{', after a hint' if hinted else ''})", file=sys.stderr)
            if h["up"] and (hinted or h["misses"] >= GROUP_MISSES_DOWN):
                h["up"], h["since"] = False, self.wall()
                self.downs += 1
                self.went_down[tag] = self.downs
                print(f"{tag}: down", file=sys.stderr)

    def up(self, tag):
        return self.health.get(tag, {}).get("up", True)

    def pick(self, info, now, disabled):
        """The member the group should use, or None to leave it where it is."""
        if info.get("pinned"):
            return None
        members = [m for m in info.get("members") or [] if m != "block" and m not in disabled]
        working = [m for m in members if self.up(m)]
        if not working:
            # Nothing is up. One out only by its no-IPv4 mark whose IPv4 is back (a new session
            # brought it, and the mark waits out its ten minutes) beats one that may have none;
            # otherwise moving would only flap.
            back = [m for m in members if self.ipv4_back(m)]
            return back[0] if back and now not in back else None
        if not info.get("failback", True) and now in working:
            return None
        return working[0] if working[0] != now else None

    def hints(self):
        """Tags whose hint file appeared or changed since the last look. A watchdog's first
        miss makes the file: that is news too, or the group would wait for its next test.
        run() takes a first look before its loop, so what was there already is not."""
        directory = os.path.join(_groups_dir(), "health")
        fresh = []
        try:
            names = os.listdir(directory)
        except OSError:
            return fresh
        seen = {}
        for name in names:
            try:
                mtime = os.lstat(os.path.join(directory, name)).st_mtime
            except OSError:
                continue
            if self.seen_hints.get(name) != mtime:
                fresh.append(name)
            seen[name] = mtime
        # Only what is there now: names removed since are forgotten, not kept for good.
        self.seen_hints = seen
        return fresh

    def step(self, inventory, hinted=()):
        """One pass: test what is due or hinted, move what should move. The switches made, as (group, member)."""
        groups = self.watched(inventory)
        if not groups:
            return []
        url = _s(inventory.get("url") or URL_TEST_DEFAULT)
        disabled = set(inventory.get("disabled") or [])
        now_clock = self.clock()
        # Anyone may leave a hint: only a watched member's is worth a test and a place in the state.
        hinted = set(hinted) & {m for info in groups.values() for m in info.get("members") or [] if m != "block"}
        results = {}
        # A hinted tag is tested at once, and so is everything around it.
        for tag in hinted:
            if tag not in results:
                results[tag] = self.test(tag, url)
                self.record(tag, results[tag], hinted=True)
        switches = []
        stale = []  # (group, member): what the group still sends through a member gone down
        nows = None
        for name in self.inner_first(groups):
            info = groups[name]
            members = [m for m in info.get("members") or [] if m != "block"]
            touched = bool(hinted & set(members))
            if info.get("strategy") == "urltest":
                if touched:
                    query = urllib.parse.urlencode({"url": url, "timeout": GROUP_TEST_TIMEOUT_MS})
                    self.clash("GET", f"/group/{urllib.parse.quote(name, safe='')}/delay?{query}", timeout=GROUP_TEST_TIMEOUT_MS / 1000 + 3)
                continue
            if info.get("strategy") != "failover":
                continue
            if not touched and self.due.get(name, 0) > now_clock:
                continue
            self.due[name] = now_clock + _duration(info.get("interval"))
            for tag in members:
                if tag in disabled:
                    continue
                if tag not in results:
                    results[tag] = self.test(tag, url)
                    self.record(tag, results[tag])
            if nows is None:
                nows = _group_nows()
            left = ""
            target = self.pick(info, nows.get(name, ""), disabled)
            if target is not None:
                status, _ = self.clash("PUT", f"/proxies/{urllib.parse.quote(name, safe='')}", {"name": target})
                if 200 <= status < 300:
                    left = nows.get(name, "")
                    print(f"{name}: {left or '-'} -> {target}", file=sys.stderr)
                    nows[name] = target
                    switches.append((name, target))
            # Closed: what the group still sends through a member that is down and not the one
            # it uses, whether it just left that member or the member went down holding
            # connections from before (failback leaves them where they were). The member the
            # group stays on keeps its own: with nowhere else to go, closing them would only make
            # clients retry through the same member.
            seen = self.downs_seen.get(name, 0)
            for tag in members:
                if tag != nows.get(name) and not self.up(tag) and (tag == left or self.went_down.get(tag, 0) > seen):
                    stale.append((name, tag))
            self.downs_seen[name] = self.downs
        if stale:
            self.close_connections(stale)
        return switches

    def close_connections(self, stale):
        """Closes the connections each (group, member) pair carries: the member right before the
        group in the connection's chain (the Clash API lists it exit first)."""
        status, body = self.clash("GET", "/connections", timeout=5)
        connections = body.get("connections") if status == 200 and isinstance(body, dict) else None
        if not isinstance(connections, list):
            return
        closed = {}
        for c in connections:
            if not isinstance(c, dict) or not isinstance(c.get("id"), str):
                continue
            chains = [_s(x) for x in c.get("chains") or []]
            for group, tag in stale:
                at = chains.index(group) if group in chains else -1
                if at > 0 and chains[at - 1] == tag:
                    status, _ = self.clash("DELETE", f"/connections/{urllib.parse.quote(c['id'], safe='')}", timeout=5)
                    if 200 <= status < 300:
                        closed[(group, tag)] = closed.get((group, tag), 0) + 1
                    break
        for (group, tag), count in closed.items():
            print(f"{group}: closed {count} connection{'s' if count != 1 else ''} still through {tag}", file=sys.stderr)

    def state(self, nows):
        return {
            "updated": self.wall(),
            "groups": {g: {"now": n} for g, n in nows.items()},
            "members": {t: {"up": h["up"], "since": h["since"]} for t, h in self.health.items()},
        }

    def write_state(self):
        path = os.path.join(_groups_dir(), "groups-state.json")
        try:
            fd, tmp = tempfile.mkstemp(dir=_groups_dir(), prefix=".groups-state.")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.state(_group_nows()), f)
                os.fchmod(f.fileno(), 0o644)
            os.replace(tmp, path)
        except OSError:
            pass

    def run(self):
        health = os.path.join(_groups_dir(), "health")
        # Watchdogs run as other users (the WARP tunnel as the service user). A hint only makes
        # this test sooner, so they may leave one; nobody may list or remove another's. As
        # root, the unit makes it first, for the service user's group alone.
        try:
            os.mkdir(health)
            os.chmod(health, 0o1733)
        except FileExistsError:
            pass
        # The watchdogs' no-IPv4 marks decide, so the directory is this user's alone; as root,
        # the unit makes it first. no_ipv4() ignores it if it is anyone else's or writable.
        try:
            os.mkdir(os.path.join(_groups_dir(), "no-ipv4"), 0o755)
        except FileExistsError:
            pass
        self.hints()  # what is there already is no news
        last_state = 0.0
        while True:
            inventory = _outbound_inventory()
            fresh = self.hints()
            if inventory:
                self.step(inventory, fresh)
                if fresh or self.clock() - last_state >= 10:
                    self.write_state()
                    last_state = self.clock()
            time.sleep(1)


class XrayGroupWatch(GroupWatch):
    """Failover groups on the pure Xray backend, which has no Clash API to switch.

    The same health bookkeeping and the same watchdog hints as GroupWatch, but a member is
    tested with the entrypoint TLS probe (`_probe_tls` sees a DPI block as a bad cert or a
    reset, which a ping would miss), and a group is moved by starting its pin unit
    (`proxy-suite-outbound-pin@<group>/<member>`), which persists the pin and restarts the
    backend on it. urltest groups and selector groups left unpinned are not moved: Xray
    picks the first, and a hand pin stays until its holder unpins it. Only failover groups
    without a pin are repinned, to the fastest healthy member (the probe's own latency)
    when the group asks for that, else the first in declared order.
    """

    def __init__(self, probe=None, shares=None, start=None, **kwargs):
        super().__init__(**kwargs)
        self.probe = probe or _probe_tls
        # None: read once per step, as _healthy_members does.
        self._shares = shares
        self.start = start or _start_pin_unit
        self.last_ms = {}  # tag -> its last probe's latency, for the fastest-member pick

    def shares(self):
        if self._shares is None:
            self._shares = read_json_or(_runtime_file("outbound-share.json"), {}).get("outbounds") or {}
        return self._shares

    def test(self, tag, url):  # noqa: ARG002 - the Clash test's signature, kept for record()
        if self.no_ipv4(tag):
            self.without_ipv4.add(tag)
            self.last_ms.pop(tag, None)
            return False
        self.without_ipv4.discard(tag)
        target = _share_tls_target(tag, self.shares())
        if target is None:
            # An entrypoint a TLS probe cannot speak for: never tested down by this watcher.
            # Its own watchdog (the AmneziaWG one) still hints, and a hint keeps its mark.
            self.last_ms.pop(tag, None)
            return True
        result = self.probe(*target)
        if result.endswith(" ms"):
            self.last_ms[tag] = int(result[:-3])
            return True
        self.last_ms.pop(tag, None)
        return False

    def pick(self, info, now, disabled):
        """The member to repin, or None to leave the group alone. Unpinned failover and
        selector groups only: a pin is the holder's, urltest is not this watcher's to move.
        Uses this pass's probes (test() remembered the latency of each passing member)."""
        if info.get("strategy") not in ("failover", "selector") or info.get("pinned"):
            return None
        members = [m for m in info.get("members") or [] if m != "block" and m not in disabled]
        # Members the counter still holds up but whose probe has not passed just now:
        # not eligible; and ones it never can test (WARP, SSH) ride their up-state.
        healthy = [(m, self.last_ms[m]) for m in members if self.up(m) and m in self.last_ms]
        healthy += [(m, None) for m in members if self.up(m) and m not in self.last_ms and not _share_tls_target(m, self.shares())]
        if not healthy:
            return None  # nothing works: moving would only flap
        if info.get("fastestRepin"):
            healthy.sort(key=lambda pair: (pair[1] is None, pair[1] or 0))
        else:
            order = {m: i for i, m in enumerate(members)}
            healthy.sort(key=lambda pair: order[pair[0]])
        best = healthy[0][0]
        if best == now:
            return None
        if now in members and self.up(now):
            # The 2-miss rule: the member in use only leaves when its counter has taken it
            # down. With failback, an earlier member that works again takes over sooner.
            if not info.get("failback", True):
                return None
            order = {m: i for i, m in enumerate(members)}
            if order.get(best, len(members)) >= order.get(now, len(members)):
                return None
        return best

    def step(self, inventory, hinted=()):
        """One pass, as GroupWatch.step, but switching by pin unit and re-probing for the
        pick: the last pass's results decide, so a down-event lands on the member that is
        healthy right now, fastest of those when the group asks for that."""
        groups = self.watched(inventory)
        if not groups:
            return []
        disabled = set(inventory.get("disabled") or [])
        now_clock = self.clock()
        hinted = set(hinted) & {m for info in groups.values() for m in info.get("members") or [] if m != "block"}
        results = {}
        for tag in sorted(hinted):
            results[tag] = self.test(tag, "")
            self.record(tag, results[tag], hinted=True)
        switches = []
        nows = self.currently()
        for name in self.inner_first(groups):
            info = groups[name]
            members = [m for m in info.get("members") or [] if m != "block"]
            touched = bool(hinted & set(members))
            if info.get("strategy") not in ("failover", "selector") or info.get("pinned"):
                continue
            if not touched and self.due.get(name, 0) > now_clock:
                continue
            self.due[name] = now_clock + _duration(info.get("interval"))
            for tag in members:
                if tag in disabled:
                    continue
                if tag not in results:
                    results[tag] = self.test(tag, "")
                    self.record(tag, results[tag])
            target = self.pick(info, nows.get(name, ""), disabled)
            if target is None:
                continue
            self.start(f"{name}/{target}")
            print(f"{name}: {nows.get(name) or '-'} -> {target}", file=sys.stderr)
            nows[name] = target
            switches.append((name, target))
        return switches

    @staticmethod
    def currently():
        """{group: the member the running config pins}, from the inventory: Xray dials the
        pin, or the first member, and only a restart changes that."""
        inventory = _outbound_inventory()
        groups = inventory.get("groups") or {}
        return {g: _s((v or {}).get("pinned") or (v or {}).get("members", [""])[0] or "")
                for g, v in groups.items() if isinstance(v, dict)}

    def write_state(self):
        path = os.path.join(_groups_dir(), "groups-state.json")
        try:
            fd, tmp = tempfile.mkstemp(dir=_groups_dir(), prefix=".groups-state.")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.state(self.currently()), f)
                os.fchmod(f.fileno(), 0o644)
            os.replace(tmp, path)
        except OSError:
            pass


def _watch_xray():
    """Whether this host's backend is pure Xray: no Clash API, so the groups watcher runs
    the probe-and-repin loop instead of the Clash one. PROXY_BACKEND is what the module
    builds in (control.nix); without it, a Clash API that answers decides."""
    if _s(os.environ.get("PROXY_BACKEND", "")) == "xray":
        return True
    if _s(os.environ.get("PROXY_BACKEND", "")) in ("sing-box", "hybrid"):
        return False
    status, _ = _clash("GET", "/proxies", timeout=5)
    return status != 200


def _group_file(tag):
    return os.path.join(_runtime_dir("outbound"), f"{tag}.group")


def _read_group_file(tag):
    try:
        data = json.loads(read_shared_text(_group_file(tag), RUNTIME_APP_MAX_BYTES))
    except FileNotFoundError:
        die(f"'{tag}' is not a group added with proxy-ctl; declared groups change in the configuration.")
    except (OSError, ValueError):
        denied(_group_file(tag))
    return data if isinstance(data, dict) else {}


def _group_lock(tag):
    """_file_lock over a runtime group's file; dies first for a tag that is no such group."""
    _check_tag_shape("group", tag)
    if not os.path.lexists(_group_file(tag)):
        _read_group_file(tag)  # says why
    return _file_lock(_group_file(tag))


def _write_group_file(tag, data):
    path = _group_file(tag)
    try:
        _spool_write(path, json.dumps(data, indent=2) + "\n")
    except OSError:
        denied(path, "write")


def _group_contains(groups, outer, tag, seen=()):
    """Whether group outer holds tag, however deep."""
    for member in (groups.get(outer) or {}).get("members") or []:
        if member == tag or (member in groups and member not in seen and _group_contains(groups, member, tag, (*seen, outer))):
            return True
    return False


def _group_check_members(tag, members):
    groups = _outbound_groups()
    for member in members:
        if member == tag or (member in groups and _group_contains(groups, member, tag)):
            die(f"'{member}' contains '{tag}': a group cannot hold itself.")
        if member not in _outbound_tags() and member not in groups:
            print(f"warning: '{member}' is not an outbound or group right now; the group leaves it out until it is.", file=sys.stderr)


def _group_options(args, shape):
    """(positional, {strategy, failback, interval, subscriptions, match}) from group add flags."""
    rest, opts = [], {"subscriptions": [], "match": []}
    it = iter(args)
    for arg in it:
        if arg == "--strategy":
            opts["strategy"] = next(it, "")
            if opts["strategy"] not in GROUP_STRATEGIES:
                die(f"--strategy is one of: {', '.join(GROUP_STRATEGIES)}")
        elif arg == "--no-failback":
            opts["failback"] = False
        elif arg == "--interval":
            opts["interval"] = next(it, "")
            if not re.fullmatch(r"(\d+(\.\d+)?(ms|s|m|h))+", opts["interval"]):
                die("--interval is a Go duration: 30s, 1m, 1m30s.")
        elif arg == "--sub":
            opts["subscriptions"].append(next(it, ""))
        elif arg == "--match":
            opts["match"].append(next(it, ""))
        elif arg.startswith("-"):
            die(f"Unknown option: {arg}")
        else:
            rest.append(arg)
    if "" in opts["subscriptions"] + opts["match"]:
        usage(shape)
    return rest, opts


GROUP_ADD_SHAPE = "proxy groups add <tag> [member...] [--sub <subscription>]... [--match <pattern>]... [--strategy failover|urltest|selector] [--no-failback] [--interval <duration>]"


def _groups_list():
    _require_outbound_inventory()
    groups = _outbound_groups()
    if not groups:
        print("No groups. Add one: proxy-ctl proxy groups add <tag> <member...>")
        return
    nows = _group_nows()
    members_state = _group_state().get("members") or {}
    disabled = set(_outbound_disabled())
    for name, info in groups.items():
        strategy = _s(info.get("strategy") or "failover")
        notes = [strategy]
        if strategy == "failover" and info.get("failback") is False:
            notes.append("no failback")
        if info.get("pinned"):
            notes.append(f"pinned: {_s(info['pinned'])}")
        elif nows.get(name):
            notes.append(f"using {nows[name]}")
        if info.get("runtime"):
            notes.append("runtime")
        print(f"{name}  ({', '.join(notes)})")
        for member in info.get("members") or []:
            mark = "*" if member == info.get("pinned") else ">" if member == nows.get(name) else " "
            state = []
            if member in disabled:
                state.append("disabled")
            elif (members_state.get(member) or {}).get("up") is False:
                state.append("down")
            print(f" {mark} {member}{'  (' + ', '.join(state) + ')' if state else ''}")


def cmd_groups(verb="list", *args):
    if verb == "list":
        _groups_list()
    elif verb == "watch":
        # proxy-suite-outbound-groups' ExecStart. Pure Xray has no Clash API to switch:
        # the probe-and-repin variant there.
        (XrayGroupWatch if _watch_xray() else GroupWatch)().run()
    elif verb == "add":
        rest, opts = _group_options(args, GROUP_ADD_SHAPE)
        if not rest:
            usage(GROUP_ADD_SHAPE)
        tag, members = rest[0], rest[1:]
        _check_runtime_tag("outbound", tag)
        if tag in _outbound_groups() or os.path.lexists(_group_file(tag)):
            die(f"A group named '{tag}' already exists.")
        if not members and not opts["subscriptions"] and not opts["match"]:
            die("A group needs members, a --sub or a --match.")
        _group_check_members(tag, members)
        with _file_lock(_group_file(tag)):
            if os.path.lexists(_group_file(tag)):
                die(f"A group named '{tag}' already exists.")
            _write_group_file(tag, {"outbounds": members, **opts})
        _runtime_reload()
        print(f"Added group: {tag}")
    elif verb == "rm":
        if len(args) != 1:
            usage("proxy groups rm <tag>")
        tag = args[0]
        # Locked: a members or strategy edit under way would write it back.
        with _group_lock(tag) as held:
            _read_group_file(tag)
            try:
                os.unlink(_group_file(tag))
            except OSError:
                denied(_group_file(tag), "remove")
            # Only the holder's: one waiting on it relocks the new one (_file_lock).
            if held:
                with contextlib.suppress(OSError):
                    os.unlink(_lock_path(_group_file(tag)))
        _runtime_reload()
        print(f"Removed group: {tag}")
    elif verb == "members":
        if not (len(args) >= 3 and args[1] in ("add", "rm") or len(args) >= 2 and args[1] == "set"):
            usage("proxy groups members <tag> add|rm <member...> | set [member...]")
        tag, action, names = args[0], args[1], list(args[2:])
        with _group_lock(tag):
            data = _read_group_file(tag)
            members = [m for m in data.get("outbounds") or [] if isinstance(m, str)]
            if action == "add":
                _group_check_members(tag, names)
                members += [n for n in names if n not in members]
            elif action == "set":
                # Exactly these, in this order: an edit that adds some and takes others out, in one reload.
                _group_check_members(tag, names)
                members = list(dict.fromkeys(names))
                if not members and not data.get("subscriptions") and not data.get("match"):
                    die(f"That would leave '{tag}' empty; remove the group instead: proxy-ctl proxy groups rm {tag}")
            else:
                missing = [n for n in names if n not in members]
                if missing:
                    die(f"Not listed in '{tag}': {', '.join(missing)}")
                members = [m for m in members if m not in names]
                if not members and not data.get("subscriptions") and not data.get("match"):
                    die(f"That would leave '{tag}' empty; remove the group instead: proxy-ctl proxy groups rm {tag}")
            data["outbounds"] = members
            _write_group_file(tag, data)
        _runtime_reload()
        print(f"{tag}: {', '.join(members) or '(members from --sub/--match only)'}")
    elif verb == "repin":
        rest = [a for a in args if not a.startswith("-")]
        flags = {a for a in args if a.startswith("-")}
        if flags - {"--force", "--json"} or len(rest) != 1:
            usage("proxy groups repin <tag> [--force] [--json]")
        tag = rest[0]
        _progress(f"Testing the members of {tag}")
        winner, detail = _repin_group(tag, force="--force" in flags)
        if winner is None:
            message = f"{tag}: {detail}"
            if "--json" not in flags:
                die(message)
            print(json.dumps({"group": tag, "pinned": "", "detail": detail}))
            return
        if "--json" in flags:
            print(json.dumps({"group": tag, "pinned": winner, "detail": detail}))
        else:
            print(f"{tag}: pinned {detail}")
    elif verb == "strategy":
        if len(args) != 2 or args[1] not in GROUP_STRATEGIES:
            usage(f"proxy groups strategy <tag> {'|'.join(GROUP_STRATEGIES)}")
        tag, strategy = args
        with _group_lock(tag):
            data = _read_group_file(tag)
            data["strategy"] = strategy
            _write_group_file(tag, data)
        _runtime_reload()
        print(f"{tag}: {strategy}")
    else:
        usage("proxy groups [list|add|rm|members|repin|strategy]")


# --- priority -----------------------------------------------------------------
#
# proxy.priority, and runtime overrides in priority.json in the runtime outbound dir: lower
# goes first, for the top level and for group members pulled in by --sub or --match.


def _priority_file():
    return os.path.join(_runtime_dir("outbound"), "priority.json")


def _runtime_priority():
    return {k: v for k, v in _read_shared_json(_priority_file()).items() if isinstance(v, int)}


def cmd_priority(*args):
    if not args or args[0] == "list":
        _require_outbound_inventory()
        inventory = _outbound_inventory()
        priority = inventory.get("priority") or {}
        print("Top level, in order:")
        # An inventory from before groups has no "top": every tag is top level then.
        for tag in inventory.get("top") or inventory.get("tags") or []:
            rank = priority.get(tag)
            print(f"  {'-' if rank is None else rank:>6}  {tag}")
        return
    if len(args) != 2:
        usage("proxy priority [list] | <tag> <number>|up|down|--clear")
    tag, value = args
    if tag not in _outbound_tags() and tag not in _outbound_groups():
        die(f"Unknown outbound or group: {tag}")
    path = _priority_file()
    # Read to write under one lock: the GUI and a terminal at once would drop one's change.
    with _file_lock(path):
        data = _runtime_priority()
        if value == "--clear":
            data.pop(tag, None)
        elif value in ("up", "down"):
            # Every top-level entry numbered in the new order, 10 apart: room to slot one in by hand.
            top = [_s(t) for t in _outbound_inventory().get("top") or []]
            if tag not in top:
                die(f"'{tag}' is not at the top level; a group orders its members itself.")
            i = top.index(tag)
            j = i - 1 if value == "up" else i + 1
            if not 0 <= j < len(top):
                print(f"{tag} is already {'first' if value == 'up' else 'last'}.")
                return
            top[i], top[j] = top[j], top[i]
            data.update({t: 10 * (n + 1) for n, t in enumerate(top)})
        elif re.fullmatch(r"-?\d+", value):
            data[tag] = int(value)
        else:
            usage("proxy priority <tag> <number>|up|down|--clear")
        try:
            _spool_write(path, json.dumps(data, indent=2, sort_keys=True) + "\n")
        except OSError:
            denied(path, "write")
    _runtime_reload()
    print(f"{tag}: {'default order' if value == '--clear' else 'moved ' + value if value in ('up', 'down') else value}")


# --- runtime outbounds and subscriptions --------------------------------------
#
# One entry per file in a spool directory the userControl group may write: <tag>.url,
# or for an outbound <tag>.json, one sing-box or XRay outbound as `link --json` prints
# it. The backend reads them at start, which the reload unit triggers.


def _runtime_dir(kind):
    if kind == "outbound":
        return env("RUNTIME_OUTBOUNDS_DIR", f"{state_dir()}/outbounds.d")
    return env("RUNTIME_SUBS_DIR", f"{state_dir()}/subscriptions.d")


def _runtime_hidden(kind):
    """The runtime entry dir when it cannot be listed, empty otherwise: the URLs in it make it root-only."""
    path = _runtime_dir(kind)
    return path if os.path.isdir(path) and not os.access(path, os.R_OK | os.X_OK) else ""


def _runtime_noun(kind):
    return "outbounds" if kind == "outbound" else "subs"


def _runtime_tags(kind):
    try:
        names = os.listdir(_runtime_dir(kind))
    except OSError:
        return []
    exts = (".url", ".json", ".awg") if kind == "outbound" else (".url",)
    # priority.json shares the outbound spool: the priority overrides, not an outbound.
    return sorted(os.path.splitext(n)[0] for n in names if n.endswith(exts) and not (kind == "outbound" and n == "priority.json"))


def _runtime_path(kind, tag):
    """The file behind a runtime entry, or its .url spelling when there is none."""
    for ext in (".url", ".json", ".awg") if kind == "outbound" else (".url",):
        path = os.path.join(_runtime_dir(kind), tag + ext)
        if os.path.exists(path):
            return path
    return os.path.join(_runtime_dir(kind), f"{tag}.url")


def _local_file_keys(ob):
    """What in an outbound points the root backend at a local file or program.

    The start script ignores a runtime outbound that has any (localFileKeysJq there).
    """
    found = {"type: tor"} if ob.get("type") == "tor" else set()
    stack = [ob]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, child in item.items():
                k = str(key).lower()
                # Non-ASCII: Go's JSON decoding folds "ſ" to s and "K" to k (localFileKeysJq).
                if (
                    not k.isascii()
                    or k.endswith(("file", "directory"))
                    or (k.endswith("path") and k != "path")
                    or k in ("masterkeylog", "torrc", "extra_args")
                ):
                    found.add(k)
                stack.append(child)
        elif isinstance(item, list):
            stack.extend(item)
    return sorted(found)


def _runtime_json_outbound(text):
    """One outbound object from `text`, the tag left to the entry's name."""
    try:
        ob = json.loads(text)
    except ValueError as e:
        die(f"Not a URL, and not valid JSON: {e}")
    if not isinstance(ob, dict) or not ("type" in ob or "protocol" in ob):
        die('JSON must be one outbound object: sing-box ("type") or XRay ("protocol").')
    if unsafe := _local_file_keys(ob):
        die(
            f"An outbound added at runtime cannot name local files or programs ({', '.join(unsafe)}): "
            "the backend runs them with its privileges. Declare it in proxy.outbounds instead."
        )
    ob.pop("tag", None)
    return json.dumps(ob, ensure_ascii=False)


RUNTIME_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _check_tag_shape(kind, tag):
    """What add accepts; rm and edits too, so a tag never walks out of the spool (../)."""
    if not RUNTIME_TAG.fullmatch(tag):
        die(f"Invalid {kind} tag '{tag}': letters, digits, dot, dash and underscore only.")


# As the start script skips them, with proxy-suite-*: "priority" would be priority.json in the
# outbounds spool, "tor" the Tor outbound (reserved here whether or not this host has one).
RUNTIME_RESERVED_TAGS = ("proxy", "direct", "block", "priority", "tor", "mitm")


def _check_runtime_tag(kind, tag):
    if tag in RUNTIME_RESERVED_TAGS or tag.startswith("proxy-suite-"):
        die(f"'{tag}' is reserved; pick another {kind} tag.")
    _check_tag_shape(kind, tag)
    _check_runtime_unused(kind, tag)
    if kind == "outbound":
        if tag in _outbound_tags():
            die(f"An outbound named '{tag}' already exists.")
        if tag in _outbound_groups() or os.path.exists(os.path.join(_runtime_dir(kind), f"{tag}.group")):
            die(f"A group named '{tag}' already exists.")
    elif tag in _sub_tags():
        die(f"A subscription named '{tag}' is declared in the configuration.")


RUNTIME_TAG_MAX = 32


def _check_runtime_unused(kind, tag):
    if tag in _runtime_tags(kind):
        die(f"A runtime {kind} named '{tag}' already exists; remove it first.")


def _runtime_lock(kind):
    """Held over an add or rm in a runtime spool: two at once could take one tag, or AmneziaWG port."""
    return _file_lock(os.path.join(_runtime_dir(kind), "entries"))


def _runtime_source(kind, arg):
    """Whether an add argument is the entry itself rather than its tag."""
    if kind == "outbound" and (_awg_source(arg) or _awg_file(arg)):
        return True
    return "://" in arg or arg == "-" or (kind == "outbound" and arg.lstrip().startswith("{"))


def _vmess_name(url):
    """The name inside a vmess:// link, whose body is base64 JSON rather than a URL."""
    body = url.split("://", 1)[1].split("#", 1)[0].strip()
    try:
        decoded = json.loads(base64.b64decode(body + "=" * (-len(body) % 4)).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return ""
    return _s(decoded.get("ps") or decoded.get("add") or "") if isinstance(decoded, dict) else ""


def _host_label(host):
    """The name a host goes by: sub.provider.com -> provider; an address as it is."""
    if re.fullmatch(r"[0-9.]+|[0-9a-fA-F:]+", host):
        return host
    labels = [label for label in host.split(".") if label]
    return labels[-2] if len(labels) >= 2 else labels[0] if labels else ""


def _runtime_tag_for(kind, source):
    """A tag for an entry added without one: the name the link carries, else where it points.

    Never one already taken: -2, -3... after it.
    """
    text = source.strip()
    name = ""
    if text.startswith("{"):
        try:
            ob = json.loads(text)
        except ValueError:
            ob = None
        if isinstance(ob, dict):
            name = _s(ob.get("tag") or ob.get("type") or ob.get("protocol") or "")
    else:
        try:
            parts = urllib.parse.urlsplit(text)
            host = parts.hostname or ""
        except ValueError:
            parts, host = None, ""
        if parts:
            name = urllib.parse.unquote(parts.fragment)
            if not name and parts.scheme.lower() == "vmess":
                name = _vmess_name(text)
            if not name and host:
                label = _host_label(host)
                name = label if kind == "subscription" else f"{parts.scheme.lower()}-{label}"
    return _unique_runtime_tag(kind, name, "sub" if kind == "subscription" else "outbound")


def _unique_runtime_tag(kind, name, fallback):
    """`name` as a tag nothing else has taken: -2, -3... after it."""
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-._")[:RUNTIME_TAG_MAX].strip("-._") or fallback
    taken = {*RUNTIME_RESERVED_TAGS, *_runtime_tags(kind), *(_outbound_tags() if kind == "outbound" else _sub_tags())}
    # A group's name is taken too (_check_runtime_tag), the backend's or one just added.
    if kind == "outbound":
        taken |= set(_outbound_groups())
    tag, n = base, 1
    while tag in taken or (kind == "outbound" and os.path.exists(_group_file(tag))):
        n += 1
        suffix = f"-{n}"
        tag = base[: RUNTIME_TAG_MAX - len(suffix)] + suffix
    return tag


MUX_PROTOCOLS = ("h2mux", "smux", "yamux")


def _tweak_flags(args, shape):
    """--fragment and --mux <protocol>, taken out of args: what a link cannot say
    (proxy_parsing.checked_tweaks), or None for neither."""
    tweaks = {}
    if "--fragment" in args:
        args.remove("--fragment")
        tweaks["fragment"] = {}
    if "--mux" in args:
        i = args.index("--mux")
        protocol = args[i + 1] if i + 1 < len(args) else ""
        del args[i : i + 2]
        if protocol not in MUX_PROTOCOLS:
            usage(shape)
        tweaks["multiplex"] = {"protocol": protocol}
    return tweaks or None


def _runtime_entry_add(kind, *args, detour="", container="", awg_kind="", sub_options=None, tweaks=None):
    what = "<url|json|-> [--detour <tag>]" if kind == "outbound" else "<url|->"
    shape = f"proxy {_runtime_noun(kind)} add [tag] {what}"
    if len(args) == 1 and _runtime_source(kind, args[0]):
        tag, url = "", args[0]
    elif len(args) == 2 and _runtime_source(kind, args[0]):
        die(f"The tag goes first, the {'URL or JSON' if kind == 'outbound' else 'URL'} after it: proxy-ctl {shape}")
    elif len(args) == 2 and args[1]:
        tag, url = args
    else:
        usage(shape)
    if tag:
        _check_runtime_tag(kind, tag)
    # The start script checks the chain again, and leaves the outbound out if it breaks later.
    # A group as the hop dials through whichever member it picks (outbound-detours.jq).
    if detour and (detour == tag or detour not in _outbound_tags() + list(_outbound_groups())):
        die(f"Cannot chain through '{detour}': not an outbound or group. See: proxy-ctl proxy outbounds")
    # "-": the link on stdin, out of argv, so out of ps, sudo's and pkexec's logs while it waits to come up.
    if url == "-":
        url = sys.stdin.read()
        if not url.strip():
            die(f"Nothing on stdin: pipe the {'link or JSON' if kind == 'outbound' else 'URL'} in.")
    if kind == "outbound" and _awg_file(url):
        url = _awg_input(url)
    if kind == "outbound" and _awg_source(url):
        if tweaks:
            die("--fragment and --mux apply to a proxy link, not an AmneziaWG config.")
        _awg_outbound_add(tag, url, detour, container, awg_kind)
        return
    if container:
        die("--container only applies to an AmneziaWG vpn:// link.")
    if awg_kind:
        die(f"--{awg_kind} only applies to an AmneziaWG config.")
    # Over plain http anyone on the path could swap in their own servers.
    scheme = url.strip().split("://", 1)[0].lower()
    if kind == "subscription" and scheme != "https" and not (scheme == "http" and env("RUNTIME_SUBS_ALLOW_HTTP") == "1"):
        die(
            "A subscription must be an https:// URL: fetched over plain http, anyone on the path could rewrite its entries."
            + (" An admin may allow http:// with services.proxy-suite.proxy.runtimeSubscriptions.allowHttp." if scheme == "http" else "")
        )
    if not tag:
        tag = _runtime_tag_for(kind, url)
        _check_runtime_tag(kind, tag)
        print(f"Tag: {tag} (none given; pass one first to choose it)")
    ext = ".url"
    if kind == "outbound" and url.lstrip().startswith("{"):
        if tweaks:
            die("--fragment and --mux apply to a proxy link; JSON says them itself.")
        url, ext = _runtime_json_outbound(url), ".json"
    elif re.search(r"\s", url.strip()):
        die("A URL cannot contain whitespace.")
    else:
        url = url.strip()
    path = os.path.join(_runtime_dir(kind), tag + ext)
    with _runtime_lock(kind):
        _check_runtime_unused(kind, tag)
        try:
            # The hop first: the entry is what the start script looks for.
            hop = os.path.join(_runtime_dir(kind), f"{tag}.detour")
            if detour:
                _spool_write(hop, f"{detour}\n")
            elif os.path.lexists(hop):
                os.unlink(hop)  # left from an earlier entry of this name: it would chain this one too
            if kind == "outbound":
                # Its fragment and multiplex, which the start script hands the parser.
                settings = os.path.join(_runtime_dir(kind), f"{tag}.tweaks")
                if tweaks:
                    _spool_write(settings, json.dumps(tweaks) + "\n", 0o644)
                elif os.path.lexists(settings):
                    os.unlink(settings)
            if kind == "subscription":
                # Its User-Agents, device info and interval; none of them a secret.
                options = os.path.join(_runtime_dir(kind), tag + SUB_OPTIONS_EXT)
                if sub_options:
                    _spool_write(options, json.dumps(sub_options) + "\n", 0o644)
                elif os.path.lexists(options):
                    os.unlink(options)
            # Root's alone to read: the link (or JSON) holds the server's credentials, which
            # other members of the group need the "secrets" scope to see (`link`).
            _spool_write(path, f"{url}\n", 0o600)
        except OSError:
            denied(path, "write")
    _runtime_reload()
    _runtime_entry_verify(kind, tag)


def cmd_outbound_chain(tag="", hop="", new_tag="", *_):
    """A runtime copy of an existing outbound that dials through another one.

    A detour belongs to the outbound that carries it, so chaining two that already exist
    means a third: the original keeps dialing the way it did.
    """
    if not tag or not hop:
        usage("proxy outbounds chain <tag> <through-tag> [new tag]")
    _require_outbound_inventory()
    tags = _outbound_tags()
    if tag not in tags:
        die(f"Unknown outbound: {tag}")
    if hop not in tags + list(_outbound_groups()):
        die(f"Cannot chain through '{hop}': not an outbound or group. See: proxy-ctl proxy outbounds")
    if tag == hop:
        die(f"'{tag}' cannot chain through itself; name another outbound as the hop.")
    entry = _outbound_share_entry(tag)
    source = _s(entry.get("url") or "")
    if not source and _awg_tunnel_hop(entry.get("outbound") or {}):
        die(f"'{tag}' is an AmneziaWG outbound: its tunnel dials the peer itself and cannot go through another outbound.")
    # Copied without its interface, it would be plain direct through the hop.
    if not source and _proxy_export().interface_bound(entry.get("outbound") or {}):
        die(f"'{tag}' goes out through an interface of this host, which a copy through another outbound cannot.")
    if not source:
        ob = entry.get("outbound") or {}
        if not ob:
            die(f"Nothing to copy from '{tag}': the backend recorded neither a URL nor JSON for it.")
        source = _json_text(_proxy_export().portable_outbound(ob))
    if new_tag:
        _check_runtime_tag("outbound", new_tag)
    else:
        new_tag = _unique_runtime_tag("outbound", f"{tag}-via-{hop}", "chain")
        print(f"Tag: {new_tag} (none given; pass one after the hop to choose it)")
    if own_hop := _s((_outbound_inventory().get("detours") or {}).get(tag) or ""):
        print(f"Note: '{tag}' chains through {own_hop}; the copy chains through {hop} instead.")
    _runtime_entry_add("outbound", new_tag, source, detour=hop)


def _runtime_entry_rm(kind, tag="", *_):
    if not tag:
        usage(f"proxy {_runtime_noun(kind)} rm <tag>")
    _check_tag_shape(kind, tag)
    if kind == "outbound" and tag == "priority":
        die("'priority' is no outbound: priority.json holds the priority overrides. See: proxy-ctl proxy priority <tag> --clear")
    with _runtime_lock(kind):
        path = _runtime_path(kind, tag)
        if not os.path.exists(path):
            # The dir may be root-only: an entry that is there looks absent from outside it.
            if _runtime_hidden(kind):
                die(f"Cannot see the entry for '{tag}' in {_runtime_dir(kind)} - {ask_group()}")
            die(f"No runtime {kind} named '{tag}'. Ones declared in the NixOS configuration are removed there.")
        try:
            os.unlink(path)
            # Its hop, and a disable left from it: a new entry of this name would inherit them.
            for extra in (".detour", ".disabled", ".port", ".iface", ".tweaks") if kind == "outbound" else (SUB_OPTIONS_EXT,):
                if os.path.exists(os.path.join(_runtime_dir(kind), tag + extra)):
                    os.unlink(os.path.join(_runtime_dir(kind), tag + extra))
        except FileNotFoundError:
            pass
        except OSError:
            denied(path, "remove")
    _runtime_reload()
    print(f"Removed {kind}: {tag}")


def _runtime_reload():
    if systemctl("start", "proxy-suite-outbound-reload.service")[0]:
        die("Saved, but applying it failed - see: proxy-ctl logs proxy-suite-outbound-reload")


# --- disabled outbounds -------------------------------------------------------
#
# <tag>.disabled in the runtime outbound dir, for declared outbounds as much as runtime
# ones. The outbound stays in the config, so rules and chains naming it still reach
# it; selection, autoProxy's probes and pins leave it alone, and autoProxy forgets
# the routes it learned through it.


def _outbound_disabled_marker(tag):
    return os.path.join(_runtime_dir("outbound"), f"{tag}.disabled")


def cmd_outbound_disable(tag="", *_):
    if not tag:
        usage("proxy outbounds disable <tag>")
    _require_outbound_inventory()
    inventory = _outbound_inventory()
    if tag not in _outbound_tags():
        die(f"Unknown outbound: {tag}")
    marker = _outbound_disabled_marker(tag)
    if os.path.exists(marker) and tag in _outbound_disabled():
        print(f"Already disabled: {tag}")
        return
    excluded = set(inventory.get("excluded") or [])
    # With none left to pick the proxy would not start, pinned or not: an unpin falls back to selection.
    if [t for t in _outbound_tags() if t not in excluded] == [tag]:
        die(f"'{tag}' is the only outbound selection can pick; enable or add another first.")
    try:
        _spool_write(marker)
    except OSError:
        denied(marker, "write")
    # The reload drops a pin on it too.
    _runtime_reload()
    if tag in _outbound_disabled():
        print(f"Disabled: {tag} - never picked, pinned or probed; rules and chains naming it still use it.")
    else:
        sys.stdout.flush()
        print(f"Saved, but the running proxy does not list '{tag}' as disabled yet. Check: proxy-ctl logs", file=sys.stderr)


def cmd_outbound_enable(tag="", *_):
    if not tag:
        usage("proxy outbounds enable <tag>")
    # A subscription's tags keep their letters (sub-Россия), which disable took: the running
    # proxy's list of disabled ones vouches for those. Never a path of its own.
    if "/" in tag or tag in (".", "..") or not (RUNTIME_TAG.fullmatch(tag) or tag in _outbound_disabled()):
        die(f"Not disabled: {tag}")
    marker = _outbound_disabled_marker(tag)
    if not os.path.exists(marker):
        if tag in _outbound_disabled():
            die(f"Cannot see the marker for '{tag}' in {_runtime_dir('outbound')} - {ask_group()}")
        die(f"Not disabled: {tag}")
    try:
        os.unlink(marker)
    except FileNotFoundError:
        pass
    except OSError:
        denied(marker, "remove")
    _runtime_reload()
    print(f"Enabled: {tag} - selection and autoProxy may use it again.")


def _subscription_cache(tag):
    return os.path.join(env("SUB_CACHE_DIR", f"{state_dir()}/subscriptions"), f"{tag}.json")


def _runtime_entry_verify(kind, tag):
    """Only the backend parses the entry, so confirm it actually came up.

    The reload's restart returns once the start script is forked, before it writes the
    inventory again, so this gives it a moment.
    """
    # The reload restarts only a running proxy: a stopped one reads the entry when it starts.
    if not svc_active("proxy-suite-socks"):
        print(f"Saved {kind}: {tag}. The proxy is not running; it reads the entry when it starts (proxy-ctl proxy on).")
        return
    deadline = time.monotonic() + 15
    while True:
        if kind == "outbound":
            if tag in _outbound_tags():
                print(f"Added outbound: {tag}")
                return
        elif state := _subscription_state(tag):
            print(f"Added subscription: {tag} ({state[1]} proxies)")
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    sys.stdout.flush()
    print(f"Saved {kind} '{tag}', but it did not come up. Check: proxy-ctl logs", file=sys.stderr)
    print(f"Remove it again with: proxy-ctl proxy {_runtime_noun(kind)} rm {tag}", file=sys.stderr)
    sys.exit(1)


def cmd_route_mode(action="status", *_):
    if not svc_exists("proxy-suite-socks"):
        die("proxy is not enabled in this configuration.")
    if action == "status":
        print(_route_mode_label(_route_mode_current()))
    elif action in ("default", *ROUTE_MODES):
        must("start", f"proxy-suite-route-mode@{action}.service")
        print(f"Switched to: {_route_mode_label(action)}")
    else:
        usage("proxy mode [default|whitelist|blacklist|all-proxy|all-bypass]")


def _subscription_proxy_count(path):
    cache = read_json(path)
    if isinstance(cache, list):
        return len(cache)
    if isinstance(cache, dict) and isinstance(cache.get("singBox"), list) and isinstance(cache.get("xray"), list):
        return len(cache["singBox"]) + len(cache["xray"])
    raise ValueError("unsupported subscription cache shape")


def _subscription_proxy_count_text(path):
    try:
        return str(_subscription_proxy_count(path))
    except (OSError, ValueError):
        return "?"


def _subscription_state(tag):
    """(cache mtime, proxy count), None without a cache. The cache is root's without the
    "secrets" scope: then the running proxy's inventory counts them, and the mtime is None."""
    cache = _subscription_cache(tag)
    try:
        st = os.stat(cache)
    except PermissionError:
        st = None
    except OSError:
        return None
    if st is not None and not stat.S_ISREG(st.st_mode):
        return None
    if st is not None and os.access(cache, os.R_OK):
        return st.st_mtime, _subscription_proxy_count_text(cache)
    count = sum(1 for source in (_outbound_inventory().get("sources") or {}).values() if source == f"sub:{tag}")
    return (st and st.st_mtime, str(count)) if st or count else None


# What a subscription's server last said of it (subscription_meta.py): the whole of it beside
# the cache, for the "secrets" scope; what anyone may see in SUB_META_DIR.
def _subscription_meta(tag):
    for path in (
        os.path.join(env("SUB_CACHE_DIR", f"{state_dir()}/subscriptions"), f"{tag}.meta.json"),
        os.path.join(env("SUB_META_DIR", f"{state_dir()}/subscription-meta"), f"{tag}.json"),
    ):
        try:
            meta = read_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(meta, dict):
            return meta
    return {}


SUB_DEFAULT_USER_AGENT = "v2rayN/6.0"
# A runtime subscription's settings, beside its URL: what `subs add` was given.
SUB_OPTIONS_EXT = ".options"
SUB_RUNTIME_MIN_INTERVAL = 3600
SUB_MAX_USER_AGENTS = 5


def _subscription_settings(tag):
    """{userAgent, deviceInfo, intervalSeconds}: a declared subscription's from the config, a
    runtime one's from its .options file; the defaults where neither says."""
    settings = {"userAgent": [SUB_DEFAULT_USER_AGENT], "deviceInfo": False, "intervalSeconds": None}
    declared = {}
    try:
        declared = (read_json(env("SUB_SETTINGS_FILE", "")) or {}).get("subscriptions") or {}
    except (OSError, ValueError, AttributeError):
        pass
    given = declared.get(tag) if isinstance(declared, dict) else None
    if not isinstance(given, dict):
        # The outbounds scope's spool: never through a member's link, FIFO or /dev/zero.
        given = _read_shared_json(os.path.join(_runtime_dir("subscription"), tag + SUB_OPTIONS_EXT))
    if isinstance(given, dict):
        agents = given.get("userAgent")
        agents = [a for a in agents if isinstance(a, str) and a] if isinstance(agents, list) else []
        settings["userAgent"] = agents or settings["userAgent"]
        settings["deviceInfo"] = given.get("deviceInfo") is True
        if isinstance(given.get("intervalSeconds"), int):
            settings["intervalSeconds"] = given["intervalSeconds"]
    return settings


def _subscription_default_interval():
    try:
        value = (read_json(env("SUB_SETTINGS_FILE", "")) or {}).get("defaultIntervalSeconds")
    except (OSError, ValueError, AttributeError):
        value = None
    return value if isinstance(value, int) and value > 0 else 86400


def _subscription_interval(settings, meta):
    """(seconds between fetches, where that comes from), as the update script works it out."""
    if settings.get("intervalSeconds"):
        return settings["intervalSeconds"], "set"
    hours = meta.get("updateIntervalHours")
    if isinstance(hours, int) and hours >= 1:
        return hours * 3600, "server"
    return _subscription_default_interval(), "default"


TIMESPAN_SECONDS = {
    "s": 1, "sec": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
    "w": 604800, "week": 604800, "weeks": 604800,
}


def _timespan_seconds(text):
    """Whole seconds in a span like "6h", "1d" or "1h 30min"; None when it is no such span."""
    text = text.strip()
    parts = re.findall(r"(\d+)\s*([a-zA-Z]*)", text)
    if not parts or re.sub(r"\d+\s*[a-zA-Z]*", "", text).strip():
        return None
    total = 0
    for number, unit in parts:
        if (unit or "s") not in TIMESPAN_SECONDS:
            return None
        total += int(number) * TIMESPAN_SECONDS[unit or "s"]
    return total


def _span_text(seconds):
    for unit, size in (("d", 86400), ("h", 3600), ("min", 60)):
        if seconds >= size and seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def _sub_traffic(meta):
    used = sum(meta.get(k) or 0 for k in ("upload", "download") if isinstance(meta.get(k), int))
    total = meta.get("total") if isinstance(meta.get("total"), int) else None
    if not any(isinstance(meta.get(k), int) for k in ("upload", "download", "total")):
        return "-"
    return f"{_human_bytes(used)} / {_human_bytes(total) if total else 'unlimited'}"


def _sub_expires(meta, now=None):
    expire = meta.get("expire")
    if not isinstance(expire, int):
        return "-"
    if expire == 0:
        return "never"
    now = int(time.time()) if now is None else now
    try:
        day = f"{datetime.datetime.fromtimestamp(expire):%Y-%m-%d}"
    except (ValueError, OverflowError, OSError):
        # Whatever the server sent (some send milliseconds), not a date this can show.
        return str(expire)
    left = expire - now
    if left < 0:
        return f"{day} (expired)"
    return f"{day} (in {left // 86400}d)" if left >= 86400 else f"{day} (in {max(left // 3600, 0)}h)"


def _subscription_view(tag, source):
    """What `subs list` and `subs show` say of one subscription, and their --json."""
    state = _subscription_state(tag)
    meta = _subscription_meta(tag)
    settings = _subscription_settings(tag)
    interval, interval_from = _subscription_interval(settings, meta)
    fetched = meta.get("fetchedAt") if isinstance(meta.get("fetchedAt"), int) else None
    mtime, count = state if state else (None, None)
    view = {
        "tag": tag,
        "source": source,
        "cached": bool(state),
        "proxies": int(count) if isinstance(count, str) and count.isdigit() else None,
        # When it was last fetched; a cache from before metadata says when it last changed.
        "updated": fetched or (int(mtime) if mtime else None),
        "nextFetch": (fetched + interval) if fetched else None,
        "intervalSeconds": interval,
        "intervalFrom": interval_from,
        "userAgent": settings["userAgent"],
        "deviceInfo": settings["deviceInfo"],
        "server": {k: v for k, v in meta.items() if k not in ("fetchedAt", "userAgent", "deviceInfo", "hwid")},
        "fetchedWith": meta.get("userAgent"),
        # The HWID the last fetch sent: beside the cache only, for the "secrets" scope.
        "hwid": meta.get("hwid") if isinstance(meta.get("hwid"), str) else None,
    }
    return view


def _subscription_views():
    views = [_subscription_view(t, "static") for t in _sub_tags()]
    return views + [_subscription_view(t, "runtime") for t in _runtime_tags("subscription")]


def _sub_count(view):
    if view["proxies"] is not None:
        return str(view["proxies"])
    return "?" if view["cached"] else "-"


def _subscription_row(view):
    if view["updated"]:
        age = datetime.datetime.fromtimestamp(view["updated"]).strftime("%Y-%m-%d %H:%M")
    else:
        age = "unknown" if view["cached"] else "(no cache)"
    count = _sub_count(view)
    server = view["server"]
    print(
        f"  {view['tag']:<30} {age:<17} {count:<8} {_sub_traffic(server):<24} {_sub_expires(server):<24} {view['source']}"
    )


def _subscription_list(*args):
    as_json = "--json" in args
    if [a for a in args if a != "--json"]:
        usage("proxy subs list [--json]")
    hidden = _runtime_hidden("subscription")
    views = _subscription_views()
    if as_json:
        print(json.dumps(views, indent=2, ensure_ascii=False))
        return
    if not views:
        if hidden:
            denied(hidden)
        print("No subscriptions configured.")
        return
    print(f"  {'TAG':<30} {'LAST UPDATED':<17} {'PROXIES':<8} {'TRAFFIC':<24} {'EXPIRES':<24} SOURCE")
    for view in views:
        _subscription_row(view)
    if hidden:
        print(f"  (runtime subscriptions are not listed: cannot read {hidden} - {ask_group()})")
    next_run = _timer_next_run(f"{SUBSCRIPTION_UPDATE}.timer")
    if next_run:
        print()
        print(f"Next check for updates: {datetime.datetime.fromtimestamp(next_run):%H:%M:%S}, {_in_time(next_run)}")


def _subscription_show(tag="", *args):
    as_json = "--json" in args
    if not tag or [a for a in args if a != "--json"]:
        usage("proxy subs show <tag> [--json]")
    view = next((v for v in _subscription_views() if v["tag"] == tag), None)
    if view is None:
        if _runtime_hidden("subscription"):
            die(f"No subscription '{tag}' among the declared ones; runtime ones are hidden - {ask_group()}")
        die(f"No subscription named '{tag}'. See: proxy-ctl proxy subs")
    if as_json:
        print(json.dumps(view, indent=2, ensure_ascii=False))
        return
    server = view["server"]
    rows = [("Tag", tag), ("Source", view["source"])]
    if server.get("title"):
        rows.append(("Title", server["title"]))
    rows.append(("Proxies", _sub_count(view)))
    rows.append(("Traffic", _sub_traffic(server)))
    rows.append(("Expires", _sub_expires(server)))
    when = view["updated"]
    rows.append(("Last updated", datetime.datetime.fromtimestamp(when).strftime("%Y-%m-%d %H:%M:%S") if when else "never"))
    every = _span_text(view["intervalSeconds"])
    every += {"set": " (set for it)", "server": " (as its server asks)", "default": " (the default)"}[view["intervalFrom"]]
    rows.append(("Refetched every", every))
    if view["nextFetch"]:
        rows.append(("Next fetch", "at the next check" if view["nextFetch"] <= time.time() else
                     datetime.datetime.fromtimestamp(view["nextFetch"]).strftime("%Y-%m-%d %H:%M")))
    agents = view["userAgent"]
    rows.append(("User-Agent", ", ".join(agents) + (f" (got it with {view['fetchedWith']})" if len(agents) > 1 and view["fetchedWith"] else "")))
    if view["deviceInfo"]:
        rows.append(("Device info", f"sent (HWID {view['hwid']}, system)" if view["hwid"] else "sent (HWID, system)"))
    else:
        rows.append(("Device info", "not sent"))
    for key, label in (("supportUrl", "Support"), ("webPageUrl", "Web page")):
        if server.get(key):
            rows.append((label, server[key]))
    width = max(len(label) for label, _ in rows)
    for label, value in rows:
        print(f"{label + ':':<{width + 1}} {value}")
    if server.get("announce"):
        print()
        print("Announcement:")
        for line in server["announce"].splitlines():
            print(f"  {line}")


def _subscription_add(*args):
    """`subs add [tag] <url|-> [--ua <ua>]... [--device-info] [--interval <span>]`."""
    args = list(args)
    shape = ("proxy subs add [tag] <url|-> [--ua <user-agent>]... [--device-info] [--interval <span>]"
             " [--fragment] [--mux <h2mux|smux|yamux>]")
    agents, device, interval = [], False, None
    tweaks = _tweak_flags(args, shape) or {}
    while "--ua" in args:
        i = args.index("--ua")
        value = args[i + 1] if i + 1 < len(args) else ""
        del args[i : i + 2]
        if not re.fullmatch(r"[ -~]{1,256}", value):
            die("--ua takes a User-Agent of printable ASCII, 256 characters at most.")
        agents.append(value)
    if len(agents) > SUB_MAX_USER_AGENTS:
        die(f"At most {SUB_MAX_USER_AGENTS} User-Agents.")
    if "--device-info" in args:
        args.remove("--device-info")
        device = True
    if "--interval" in args:
        i = args.index("--interval")
        value = args[i + 1] if i + 1 < len(args) else ""
        del args[i : i + 2]
        interval = _timespan_seconds(value) if value else None
        if interval is None:
            usage(shape)
        if interval < SUB_RUNTIME_MIN_INTERVAL:
            die("--interval is an hour or more.")
    if any(a.startswith("--") for a in args):
        usage(shape)
    options = None
    if agents or device or interval or tweaks:
        options = {"userAgent": agents, "deviceInfo": device, "intervalSeconds": interval, **tweaks}
    _runtime_entry_add("subscription", *args, sub_options=options)


def cmd_subscription(verb="list", *args):
    if verb == "list":
        _subscription_list(*args)
    elif verb == "show":
        _subscription_show(*args)
    elif verb == "add":
        _subscription_add(*args)
    elif verb in ("rm", "remove", "del"):
        _runtime_entry_rm("subscription", *args)
    elif verb == "link":
        _subscription_link(*args)
    elif verb == "update":
        if not svc_exists("proxy-suite-subscription-update"):
            die("The proxy is not enabled in this configuration.")
        must("start", "proxy-suite-subscription-update")
        print("Subscription update triggered. Follow with: proxy-ctl logs proxy-suite-subscription-update")
    else:
        usage("proxy subs [list|show <tag>|update|add [tag] <url|->|rm <tag>|link <tag>]")


RULE_SETS_UNIT = "proxy-suite-rulesets"


ASN_UNIT = "proxy-suite-asn"


def _asn_lists():
    """[(number, its .meta or {}, the list's mtime or None)] for every list asn.nix fetched or
    a start made: the systems the configuration and the runtime rules route by."""
    directory = env("ASN_DIR", f"{state_dir()}/asn")
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    out = []
    for name in names:
        match = re.fullmatch(r"asn-([0-9]+)\.json", name)
        if not match:
            continue
        try:
            mtime = os.stat(os.path.join(directory, name)).st_mtime
        except OSError:
            mtime = None
        meta = read_json_or(os.path.join(directory, f"asn-{match.group(1)}.meta"), {})
        out.append((int(match.group(1)), meta if isinstance(meta, dict) else {}, mtime))
    return sorted(out)


def cmd_rulesets(verb="list", *_):
    rule_sets = read_json_or(env("RULE_SETS_FILE"), [])
    asns = _asn_lists()
    if verb == "update":
        units = [u for u in ((RULE_SETS_UNIT if rule_sets else None), ASN_UNIT) if u and svc_exists(u)]
        if not units:
            die("No proxy.routing.ruleSets in this configuration.")
        # Oneshots: this returns once every rule set and address list was tried.
        failed = [u for u in units if systemctl("start", u)[0] != 0]
        if failed:
            print(f"Some were not updated: {'; '.join(journal_hint(u, 20) for u in failed)}")
            sys.exit(1)
        print("Rule sets and autonomous systems' address lists updated.")
    elif verb == "list":
        if not rule_sets and not asns:
            print("No rule sets or ASNs configured.")
            return
        print(f"  {'NAME':<24} {'LAST UPDATED':<22} SIZE")
        for rs in rule_sets:
            try:
                stat = os.stat(rs["path"])
            except OSError:
                print(f"  {rs['name']:<24} {'(missing)':<22} -")
                continue
            updated = datetime.datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            print(f"  {rs['name']:<24} {updated:<22} {stat.st_size}")
        for number, meta, _mtime in asns:
            fetched = meta.get("fetchedAt") if isinstance(meta.get("fetchedAt"), int) else None
            updated = datetime.datetime.fromtimestamp(fetched).strftime("%Y-%m-%d %H:%M:%S") if fetched else "(not yet)"
            who = " ".join(str(meta.get(k)) for k in ("handle", "description") if meta.get(k))
            size = f"{meta['prefixes']} prefixes" if isinstance(meta.get("prefixes"), int) else "-"
            print(f"  {'asn:' + str(number):<24} {updated:<22} {size}{'  ' + who if who else ''}")
        for unit in (RULE_SETS_UNIT, ASN_UNIT):
            next_run = _timer_next_run(f"{unit}.timer")
            if next_run:
                print()
                print(f"Next update ({unit}): {datetime.datetime.fromtimestamp(next_run):%H:%M:%S}, {_in_time(next_run)}")
                break
    else:
        usage("proxy rulesets [list|update]")


# --- proxy rules: routing rules added at runtime ------------------------------
#
# rules.json in the routing spool (RUNTIME_ROUTING_DIR), which userControl's groups with the
# routing scope write: {"rules": [{name, target, priority, disabled, domains, ips, geosites,
# geoips, ruleSets}]}. proxy-suite-routing-apply renders it for the backends (routing-render.jq
# keeps what it can check) and restarts those whose config it changes; a rule's domains and
# addresses alone reach a running sing-box without one. A rule's priority places it among the
# configuration's sections ("sections" in ROUTING_RULES_FILE, 100 to 500): lower goes first,
# and a runtime rule goes first among equals.

ROUTING_APPLY_UNIT = "proxy-suite-routing-apply"
RULE_DEFAULT_PRIORITY = 50
RULE_PRIORITY_LIMIT = 1_000_000
RULE_MATCH_KINDS = ("domains", "fullDomains", "keywords", "regexps", "ips", "geosites", "geoips", "ruleSets", "asns")
# What a match spells, as `rules add` takes it and `rules list` prints it back.
RULE_MATCH_PREFIXES = {"geosite:": "geosites", "geoip:": "geoips", "ruleset:": "ruleSets"}
RULE_MATCH_SPELLING = {
    "domains": "", "fullDomains": "full:", "keywords": "keyword:", "regexps": "regexp:",
    "ips": "", "geosites": "geosite:", "geoips": "geoip:", "ruleSets": "ruleset:", "asns": "asn:",
}
# As XRay spells them, which Happ's profiles do too: the name alone, a part of it, a pattern.
RULE_KEYWORD = re.compile(r"[a-z0-9_.-]{1,64}")
RULE_REGEX_MAX = 256
# What Go's regexp (RE2), which both backends use, has no notion of: lookaround, backreferences,
# atomic and possessive groups, conditionals, comments. One of them would fail the start.
RULE_REGEX_UNSUPPORTED = re.compile(r"\(\?[=!<>(#PCRk]|\\[1-9kgG]|[*+?}]\+")
# An autonomous system: asn:62041, or AS62041 as whois writes it. A number, as routing-render.jq keeps.
RULE_ASN = re.compile(r"(?:asn:|as)([0-9]{1,10})", re.IGNORECASE)
ASN_MAX = 4294967295
RULE_DOMAIN = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*")
RULE_GEO = re.compile(r"[A-Za-z0-9!@._-]{1,64}")
RULE_TARGETS = ("proxy", "direct", "block")
# As much as proxy-suite-routing-apply reads of the spool (routing-runtime.nix, dd bs=4M).
RULES_MAX_BYTES = 4 * 1024 * 1024


def _rules_path():
    return os.path.join(env("RUNTIME_ROUTING_DIR", f"{state_dir()}/routing.d"), "rules.json")


def _rules_rendered_path():
    return os.path.join(env("ROUTING_RULES_DIR", f"{state_dir()}/routing"), "rules.json")


def _rule_target_ok(target):
    # As routing-render.jq: no control character ([[:cntrl:]]).
    return 1 <= len(target) <= 128 and not re.search(r"[\x00-\x1f\x7f-\x9f]", target)


def _rule_normal(rule):
    """One rule with every field there and of its type, or None for what is not a rule: what
    routing-render.jq keeps, so the list shows what root applies."""
    if not isinstance(rule, dict) or not isinstance(rule.get("name"), str) or not isinstance(rule.get("target"), str):
        return None
    if not _rule_name_ok(rule["name"]) or not _rule_target_ok(rule["target"]):
        return None
    priority = rule.get("priority")
    # JSON as Python reads it has Infinity and NaN too.
    if isinstance(priority, (int, float)) and not isinstance(priority, bool) and not math.isnan(priority):
        priority = max(-RULE_PRIORITY_LIMIT, min(RULE_PRIORITY_LIMIT, priority))
        priority = math.floor(priority)
    else:
        priority = RULE_DEFAULT_PRIORITY
    out = {
        "name": rule["name"],
        "target": rule["target"],
        "priority": priority,
        "disabled": rule.get("disabled") is True,
    }
    for kind in RULE_MATCH_KINDS:
        values = rule.get(kind) if isinstance(rule.get(kind), list) else []
        if kind == "asns":
            out[kind] = [v for v in values if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= ASN_MAX]
        else:
            out[kind] = [v for v in values if isinstance(v, str)]
    return out


def _rules_sorted(rules):
    return sorted(rules, key=lambda r: (r["priority"], r["name"]))


def _runtime_rules(writing=False):
    """The runtime rules, in match order: as saved, or, where the spool is the routing scope's
    alone, as root last applied them. writing: the spool or nothing."""
    path = _rules_path()
    try:
        data = json.loads(read_shared_text(path, RULES_MAX_BYTES))
        rules = data.get("rules") if isinstance(data, dict) else None
    except FileNotFoundError:
        rules = []
    except PermissionError:
        if writing:
            denied(path, "change")
        rules = read_json_or(_rules_rendered_path(), [])
    except (OSError, ValueError):
        if writing:
            die(f"{path} is not valid; fix or remove it first.")
        rules = []
    # A name once, the first, as root reads it.
    seen = {}
    for rule in map(_rule_normal, rules if isinstance(rules, list) else []):
        if rule and rule["name"] not in seen:
            seen[rule["name"]] = rule
    return _rules_sorted(seen.values())


def _rules_save(rules):
    path = _rules_path()
    text = json.dumps({"rules": _rules_sorted(rules)}, indent=2, ensure_ascii=False) + "\n"
    # Past what root reads of the spool, it would read none of it: every runtime rule would go.
    if len(text.encode("utf-8")) > RULES_MAX_BYTES:
        die(f"Not saved: the runtime rules would pass {RULES_MAX_BYTES // (1024 * 1024)} MiB, all root reads of them. Take some matches out first.")
    try:
        _spool_write(path, text)
    except OSError:
        denied(path, "write")


def _routing_apply():
    if systemctl("start", f"{ROUTING_APPLY_UNIT}.service")[0]:
        die(f"Saved, but applying it failed - see: proxy-ctl logs {ROUTING_APPLY_UNIT}")


def _routing_sections():
    """The configuration's routing, a section per priority: [{id, priority, label, entries}]."""
    sections = read_json_or(env("ROUTING_RULES_FILE"), {}).get("sections")
    return [s for s in sections if isinstance(s, dict) and isinstance(s.get("priority"), int)] if isinstance(sections, list) else []


def _routing_skipped():
    """{rule: why} for the rules the running proxy left out."""
    skipped = read_json_or(_runtime_file("routing-skipped.json"), [])
    return {_s(x.get("name")): _s(x.get("why")) for x in skipped if isinstance(x, dict)}


def _rule_words(rule):
    for kind in RULE_MATCH_KINDS:
        for value in rule.get(kind) or []:
            prefix = RULE_MATCH_SPELLING[kind]
            # Bare AS numbers and IPv4 literals would change kind on the next edit.
            if kind == "domains" and (RULE_ASN.fullmatch(value) or re.fullmatch(r"[0-9.]+", value)):
                prefix = "domain:"
            yield f"{prefix}{value}"


def _rule_matches(rule, limit=None):
    words = list(_rule_words(rule))
    if limit is not None and len(words) > limit:
        return ", ".join(words[:limit]) + f" and {len(words) - limit} more"
    return ", ".join(words)


def _section_empty(section):
    # The direct section always holds the private ranges.
    return section.get("id") != "direct" and not any(
        e.get(kind) for e in section.get("entries") or [] if isinstance(e, dict) for kind in RULE_MATCH_KINDS
    )


def _routing_rows(limit=6):
    """The routing in match order: the configuration's sections and the runtime rules, as rows
    of {key, priority, name, target, matches, source, notes, runtime, disabled}."""
    skipped = _routing_skipped()
    rows = []
    for rule in _runtime_rules():
        notes = "disabled" if rule["disabled"] else (f"left out: {skipped[rule['name']]}" if rule["name"] in skipped else "")
        rows.append(
            {
                "key": f"rule:{rule['name']}",
                "priority": rule["priority"],
                "name": rule["name"],
                "target": rule["target"],
                "matches": _rule_matches(rule, limit) or "nothing yet",
                "source": "runtime",
                "notes": notes,
                "runtime": True,
                "disabled": rule["disabled"],
                "order": 0,
            }
        )
    for section in _routing_sections():
        if _section_empty(section):
            continue
        entries = [e for e in section.get("entries") or [] if isinstance(e, dict)]
        for n, entry in enumerate(entries):
            matches = _rule_matches(entry, limit)
            if not matches and section.get("id") != "direct":
                continue
            if section.get("id") == "direct":
                matches = ", ".join(x for x in (matches, "private addresses") if x)
            rows.append(
                {
                    "key": f"config:{_s(section.get('id'))}:{n}",
                    "priority": section["priority"],
                    "name": _s(section.get("label") or section.get("id")),
                    "target": _s(entry.get("target") or ""),
                    "matches": matches,
                    "source": "config",
                    "notes": "",
                    "runtime": False,
                    "disabled": False,
                    "order": 1,
                }
            )
    # Stable: runtime rules in their order, then sections in theirs, at each priority.
    rows.sort(key=lambda r: (r["priority"], r["order"]))
    for r in rows:
        del r["order"]
    return rows


def _rule_name_ok(name):
    return bool(RUNTIME_TAG.fullmatch(name)) and len(name) <= 64


def _rule_match(word, known=True):
    """(kind, value) of one match as typed: a domain, an address or a CIDR (or a URL, by its
    host), geosite:NAME, geoip:NAME or ruleset:NAME. known: the geosite, geoip or rule set must be
    on this host; not to take one out, which may be what went away."""
    for prefix, kind in RULE_MATCH_PREFIXES.items():
        if word.lower().startswith(prefix):
            name = word[len(prefix) :]
            if kind == "ruleSets":
                declared = [_s(rs.get("name")) for rs in read_json_or(env("RULE_SETS_FILE"), []) if isinstance(rs, dict)]
                if known and name not in declared:
                    die(f"No rule set named '{name}' in routing.ruleSets" + (f" (there are: {', '.join(declared)})." if declared else "."))
                return kind, name
            if not RULE_GEO.fullmatch(name) or name.startswith("."):
                die(f"Not a {prefix[:-1]} name: {name}")
            directory = env("GEODATA_GEOSITE_DIR" if kind == "geosites" else "GEODATA_GEOIP_DIR")
            if known and directory and os.path.isdir(directory) and not os.path.exists(os.path.join(directory, f"{prefix[:-1]}-{name}.srs")):
                die(f"No {prefix[:-1]} named '{name}' in this host's geodata.")
            return kind, name
    for prefix, kind in (("domain:", "domains"), ("full:", "fullDomains")):
        if word.lower().startswith(prefix):
            host = word[len(prefix) :].lower().lstrip(".")
            if not (RULE_DOMAIN.fullmatch(host) and len(host) <= 253):
                die(f"Not a domain: {word}")
            return kind, host
    if word.lower().startswith("keyword:"):
        keyword = word[len("keyword:") :].lower()
        if not RULE_KEYWORD.fullmatch(keyword):
            die(f"A keyword is letters, digits, '.', '_' or '-', 64 at most: {word}")
        return "keywords", keyword
    if word.lower().startswith("regexp:"):
        pattern = word[len("regexp:") :]
        try:
            re.compile(pattern)
            valid = 1 <= len(pattern) <= RULE_REGEX_MAX and not RULE_REGEX_UNSUPPORTED.search(pattern)
            valid = valid and not re.search(r"[\x00-\x1f\x7f]", pattern)
        except re.error:
            valid = False
        if not valid:
            die(f"Not a pattern both backends take (RE2: no lookaround or backreferences, {RULE_REGEX_MAX} characters at most): {word}")
        return "regexps", pattern
    if asn := RULE_ASN.fullmatch(word):
        number = int(asn.group(1))
        if not 1 <= number <= ASN_MAX:
            die(f"Not an autonomous system number: {word}")
        return "asns", number
    host = word
    if "://" in word:
        # The host alone: no user@ or :port, and an IPv6 address out of its brackets.
        try:
            host = urllib.parse.urlsplit(word).hostname or ""
        except ValueError:
            host = ""
    try:
        network = ipaddress.ip_network(host, strict=False)
    except ValueError:
        network = None
    if network is not None:
        # A zone (fe80::1%eth0) is this host's interface: neither backend takes one, and
        # routing-render.jq leaves the address out.
        if "%" in host:
            die(f"An address with a zone cannot be matched; leave out the %...: {word}")
        return "ips", str(network)
    host = host.lower().lstrip(".")
    if RULE_DOMAIN.fullmatch(host) and len(host) <= 253:
        return "domains", host
    die(f"Not a domain, an address, an ASN (asn:62041), or geosite:, geoip: or ruleset: something: {word}")


def _rule_check_target(target):
    if target in RULE_TARGETS:
        return
    if not _rule_target_ok(target):
        die(f"Not an outbound: {target!r}")
    tags = set(_outbound_tags()) | set(_outbound_groups()) | set(_mitm_tags())
    if not tags:
        print(f"Cannot check '{target}' until the proxy has run; a rule naming no outbound is left out.", file=sys.stderr)
    elif target not in tags:
        die(f"Unknown outbound or group: {target} (or proxy, direct, block)")


def _rule_find(rules, name):
    for rule in rules:
        if rule["name"] == name:
            return rule
    die(f"No runtime routing rule named '{name}'. See: proxy-ctl proxy rules")


def _rule_parse_priority(value):
    if not re.fullmatch(r"-?[0-9]+", value or "") or abs(int(value)) > RULE_PRIORITY_LIMIT:
        die(f"A priority is a whole number, -{RULE_PRIORITY_LIMIT} to {RULE_PRIORITY_LIMIT}: {value}")
    return int(value)


def _rules_edit(change):
    """change(rules) under the spool's lock, saved and applied. It returns what to print."""
    path = _rules_path()
    with _file_lock(path):
        rules = _runtime_rules(writing=True)
        message = change(rules)
        _rules_save(rules)
    _routing_apply()
    print(message)


def _rules_move(rules, name, direction):
    """Moves a rule one row up or down in the match order, past a runtime rule or a section of
    the configuration, then numbers the runtime rules where it landed, 10 apart where they fit."""
    rows = [("rule", r["name"], r["priority"]) for r in rules]
    rows += [("section", s.get("id"), s["priority"]) for s in _routing_sections() if not _section_empty(s)]
    rows.sort(key=lambda r: (r[2], 0 if r[0] == "rule" else 1))
    order = [r[:2] for r in rows]
    i = order.index(("rule", name))
    j = i - 1 if direction == "up" else i + 1
    if not 0 <= j < len(order):
        return f"{name} is already {'first' if direction == 'up' else 'last'}."
    order[i], order[j] = order[j], order[i]
    priority = {r[:2]: r[2] for r in rows}
    k = order.index(("rule", name))
    # The run of runtime rules it is in now, and the sections around it.
    lo = k
    while lo > 0 and order[lo - 1][0] == "rule":
        lo -= 1
    hi = k
    while hi + 1 < len(order) and order[hi + 1][0] == "rule":
        hi += 1
    below = priority[order[lo - 1]] if lo > 0 else None
    above = priority[order[hi + 1]] if hi + 1 < len(order) else None
    run = order[lo : hi + 1]
    # After a section: above its number. Before one: at most its number (runtime first).
    if below is None and above is None:
        numbers = [10 * (n + 1) for n in range(len(run))]
    elif below is None:
        numbers = [above - 10 * (len(run) - n) for n in range(len(run))]
    elif above is None:
        numbers = [below + 10 * (n + 1) for n in range(len(run))]
    else:
        step = min(10, (above - below) // len(run))
        if step < 1:
            die(f"No room for {len(run)} rules between priorities {below} and {above}; set them by hand.")
        numbers = [below + step * (n + 1) for n in range(len(run))]
    by_name = {r["name"]: r for r in rules}
    for (_, rule_name), number in zip(run, numbers, strict=True):
        by_name[rule_name]["priority"] = number
    return f"{name}: moved {direction}, priority {by_name[name]['priority']}"


def _rules_list():
    rows = _routing_rows()
    if not rows:
        print("No routing rules: everything goes to the final outbound.")
        return
    print("In the order they are checked; lower priority first, a runtime rule first among equals:")
    width = max(len(r["name"]) for r in rows)
    for r in rows:
        notes = f"  ({r['notes']})" if r["notes"] else ""
        print(f"  {r['priority']:>7}  {r['name']:<{width}}  {r['source']:<7}  -> {r['target']}: {r['matches']}{notes}")
    print(f"Then the final outbound ({_route_mode_label(_route_mode_current())}).")


def cmd_rules(verb="list", *args):
    if not svc_exists("proxy-suite-socks"):
        die("proxy is not enabled in this configuration.")
    if verb == "list":
        _rules_list()
    elif verb == "add":
        _rules_add(*args)
    elif verb == "import":
        _rules_import(*args)
    elif verb == "matches" and (len(args) >= 3 and args[1] in ("add", "rm") or len(args) >= 2 and args[1] == "set"):
        _rules_matches(*args)
    elif verb == "target" and len(args) == 2:
        _rule_check_target(args[1])

        def change(rules):
            _rule_find(rules, args[0])["target"] = args[1]
            return f"{args[0]}: -> {args[1]}"

        _rules_edit(change)
    elif verb == "priority" and len(args) == 2:
        name, value = args

        def change(rules):
            rule = _rule_find(rules, name)
            if value in ("up", "down"):
                return _rules_move(rules, name, value)
            rule["priority"] = _rule_parse_priority(value)
            return f"{name}: priority {rule['priority']}"

        _rules_edit(change)
    elif verb in ("disable", "enable") and len(args) == 1:

        def change(rules):
            _rule_find(rules, args[0])["disabled"] = verb == "disable"
            return f"{args[0]}: {verb}d"

        _rules_edit(change)
    elif verb == "rm" and len(args) == 1:

        def change(rules):
            rules.remove(_rule_find(rules, args[0]))
            return f"Removed routing rule: {args[0]}"

        _rules_edit(change)
    else:
        usage(
            "proxy rules [list] | add <target> <match...> [--name <name>] [--priority <n>]"
            " | import <happ://routing/add/…|json|-> [--name <name>] [--replace] [--set-mode]"
            " | matches <name> add|rm <match...> | matches <name> set [match...] | target <name> <target>"
            " | priority <name> <n>|up|down | disable|enable <name> | rm <name>"
        )


# A Happ routing profile: happ://routing/add/<base64url JSON> (or onadd, or routing://…), or the
# JSON itself. Its lists become runtime rules, one per target; what else it says is Happ's own.
HAPP_ROUTING_LINK = re.compile(r"(?i)^(?:happ://routing/(?:on)?add/|routing://routing/(?:on)?add/|routing://(?:on)?add/|routing://)(.+)$")
HAPP_BUCKETS = {"block": ("blocksites", "blockip"), "direct": ("directsites", "directip"), "proxy": ("proxysites", "proxyip")}
HAPP_IGNORED = ("dnshosts", "domainstrategy", "fakedns", "geoipurl", "geositeurl", "remotednstype", "remotednsdomain",
                "remotednsip", "domesticdnstype", "domesticdnsdomain", "domesticdnsip")
HAPP_PROFILE_MAX = 1024 * 1024


def _happ_profile(text):
    """The profile's fields, their names lowercased: from a link or from the JSON."""
    text = text.strip()
    if len(text) > HAPP_PROFILE_MAX:
        die("That routing profile is larger than a megabyte.")
    if not text.startswith("{"):
        link = HAPP_ROUTING_LINK.match(text)
        if not link:
            die("Not a Happ routing profile: give a happ://routing/add/… link or its JSON.")
        payload = re.split(r"[?#]", link.group(1), maxsplit=1)[0].strip()
        try:
            payload = urllib.parse.unquote(payload)
            text = base64.urlsafe_b64decode(payload.translate(str.maketrans("+/", "-_")) + "=" * (-len(payload) % 4)).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            die("The routing profile in that link is not base64-encoded JSON.")
    try:
        profile = json.loads(text)
    except ValueError:
        die("The routing profile is not valid JSON.")
    if not isinstance(profile, dict):
        die("The routing profile is not a JSON object.")
    return {str(k).lower(): v for k, v in profile.items()}


def _rule_match_or_none(word):
    """_rule_match, but None and the reason for what it refuses, rather than the end of the run."""
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            return _rule_match(word), ""
    except SystemExit:
        return None, err.getvalue().strip()


def _rules_import(*args):
    shape = "proxy rules import <happ://routing/add/…|json|-> [--name <name>] [--replace] [--set-mode]"
    rest, name, replace, set_mode = list(args), None, False, False
    words = []
    while rest:
        word = rest.pop(0)
        if word == "--name":
            if not rest:
                usage(shape)
            name = rest.pop(0)
        elif word == "--replace":
            replace = True
        elif word == "--set-mode":
            set_mode = True
        else:
            words.append(word)
    if len(words) != 1:
        usage(shape)
    source = sys.stdin.read() if words[0] == "-" else words[0]
    profile = _happ_profile(source)
    base = name or re.sub(r"[^A-Za-z0-9._-]+", "-", str(profile.get("name") or "")).strip("-.")[:40].lower() or "happ"
    if not _rule_name_ok(f"happ-{base}-direct"):
        die(f"'{base}' cannot name the imported rules; give one with --name.")
    order = str(profile.get("routeorder") or "block-direct-proxy").lower().split("-")
    if sorted(order) != sorted(HAPP_BUCKETS):
        print(f"RouteOrder {profile.get('routeorder')!r} is none Happ knows; block, direct, proxy instead.", file=sys.stderr)
        order = ["block", "direct", "proxy"]

    imported, skipped = [], []
    for position, target in enumerate(order):
        matches = []
        for field in HAPP_BUCKETS[target]:
            values = profile.get(field) or []
            for value in values if isinstance(values, list) else [values]:
                word = str(value).strip()
                if not word or word.startswith("#"):
                    continue
                match, why = _rule_match_or_none(word)
                if match is None:
                    skipped.append(f"{word}: {why or 'not something proxy-suite can match'}")
                elif match not in matches:
                    matches.append(match)
        if matches:
            rule = {"name": f"happ-{base}-{target}", "target": target, "priority": 10 * (position + 1), "disabled": False}
            rule.update({kind: [] for kind in RULE_MATCH_KINDS})
            _rule_add_matches(rule, matches)
            imported.append(rule)
    if not imported:
        die("Nothing in that profile can be matched here." + (f" Left out: {'; '.join(skipped[:5])}" if skipped else ""))

    def change(rules):
        names = {f"happ-{base}-{t}" for t in HAPP_BUCKETS}
        present = [r["name"] for r in rules if r["name"] in names]
        if present and not replace:
            die(f"Imported before as {', '.join(present)}: add --replace to import it again, or --name for another.")
        rules[:] = [r for r in rules if r["name"] not in names] + imported
        counts = ", ".join(f"{r['name']} ({sum(len(r[k]) for k in RULE_MATCH_KINDS)}, priority {r['priority']})" for r in imported)
        return f"Imported routing rules: {counts}"

    _rules_edit(change)
    for item in skipped[:20]:
        print(f"  left out {item}", file=sys.stderr)
    if len(skipped) > 20:
        print(f"  … and {len(skipped) - 20} more left out", file=sys.stderr)
    ignored = [key for key in HAPP_IGNORED if profile.get(key) not in (None, "", [], {})]
    if ignored:
        print(f"Not applied, Happ's own: {', '.join(ignored)} (DNS and the rest follow this host's settings).", file=sys.stderr)
    if "globalproxy" in profile:
        mode = "blacklist" if str(profile["globalproxy"]).lower() in ("true", "1") else "whitelist"
        if set_mode:
            cmd_route_mode(mode)
        else:
            print(f"The profile proxies {'everything else' if mode == 'blacklist' else 'nothing else'}: "
                  f"proxy-ctl proxy mode {mode} does the same here (or import with --set-mode).")


def _rules_add(*args):
    name, priority, words = None, None, []
    rest = list(args)
    while rest:
        word = rest.pop(0)
        if word in ("--name", "--priority"):
            if not rest:
                usage(f"proxy rules add <target> <match...> [{word} <value>]")
            if word == "--name":
                name = rest.pop(0)
            else:
                priority = _rule_parse_priority(rest.pop(0))
        else:
            words.append(word)
    if len(words) < 2:
        usage("proxy rules add <target> <match...> [--name <name>] [--priority <n>]")
    target, matches = words[0], [_rule_match(w) for w in words[1:]]
    _rule_check_target(target)
    name = name or target
    if not _rule_name_ok(name):
        die(f"'{name}' cannot name a rule: letters, digits, dot, dash and underscore only; give one with --name.")

    def change(rules):
        rule = next((r for r in rules if r["name"] == name), None)
        if rule is None:
            rule = {"name": name, "target": target, "priority": RULE_DEFAULT_PRIORITY if priority is None else priority, "disabled": False}
            rule.update({kind: [] for kind in RULE_MATCH_KINDS})
            rules.append(rule)
            verb = "Added"
        elif rule["target"] != target:
            die(f"Rule '{name}' sends to {rule['target']}, not {target}: name another with --name, or change it with: proxy-ctl proxy rules target {name} {target}")
        else:
            verb = "Extended"
            if priority is not None:
                rule["priority"] = priority
        added = _rule_add_matches(rule, matches)
        return f"{verb} routing rule {name} (priority {rule['priority']}) -> {target}: {', '.join(added) or 'nothing new'}"

    _rules_edit(change)


def _rule_add_matches(rule, matches):
    added = []
    for kind, value in matches:
        if value not in rule[kind]:
            rule[kind].append(value)
            added.append(f"{RULE_MATCH_SPELLING[kind]}{value}")
    return added


def _rules_matches(name, op, *words):
    matches = [_rule_match(w, known=op == "add") for w in words]

    def change(rules):
        rule = _rule_find(rules, name)
        if op == "set":
            # Only what the rule does not hold yet must be on this host: one it keeps may have
            # gone away since, and the edit is no less wanted.
            for word, (kind, value) in zip(words, matches, strict=True):
                if value not in rule[kind]:
                    _rule_match(word)
            # One write for an edit that adds some and takes others out: what the front ends send.
            before = _rule_matches(rule)
            for kind in RULE_MATCH_KINDS:
                rule[kind] = []
            _rule_add_matches(rule, matches)
            after = _rule_matches(rule)
            return f"{name}: {after or 'matches nothing'}" if after != before else f"{name}: nothing changed"
        if op == "add":
            done = _rule_add_matches(rule, matches)
        else:
            done = []
            for kind, value in matches:
                if value in rule[kind]:
                    rule[kind].remove(value)
                    done.append(f"{RULE_MATCH_SPELLING[kind]}{value}")
        return f"{name}: {'added' if op == 'add' else 'removed'} {', '.join(done) or 'nothing'}"

    _rules_edit(change)


# --- proxy auto: reachability probe -------------------------------------------
#
# Fetches a URL through one exit after another (direct first) and finds one
# whose origin answers. The exits are the per-exit loopback listeners
# proxy-suite-socks opens for autoProxy (PROBE_EXITS_FILE); without them, only
# this host and the local proxy. The apex decides when any exit gets content
# from it; robots.txt breaks ties when the apex is refused everywhere.
#
# A fetch result is "<curl-exit>|<appconnect-seconds>|<http-status>|<bytes>|<block-page>|<location>".
# block-page names the vendor page a refusal came with (PROBE_BLOCK_PAGES): the
# site's security layer turning the address away, not its origin answering.

PROBE_BLOCK_REDIRECT = re.compile(r"unavailable|not-available|blocked|geo|region|restricted", re.I)
PROBE_WRITE_OUT = "%{exitcode}|%{time_appconnect}|%{http_code}|%{size_download}|%{redirect_url}"
# name -> (kind, pattern over a refusal's headers and first 8 KiB of body). "address":
# the address itself was refused, so an exit that gets past it reaches the site.
# "geo": its country was, which is an ordinary refusal.
PROBE_BLOCK_PAGES = {
    name: (kind, re.compile(pattern))
    for name, kind, pattern in [
        # CloudFront's AWS WAF page (game-version.sekai.colorfulpalette.org).
        ("aws-waf", "address", r"(?ims)^server: cloudfront\b.*Request blocked\."),
        ("cloudfront-geo", "geo", r"(?i)configured to block access from your country"),
        ("cloudflare", "address", r'(?im)^cf-mitigated: challenge|cf-error-code">10(06|07|08|20)<|error code: 10(06|07|08|20)\b'),
        ("cloudflare-geo", "geo", r'(?i)cf-error-code">1009<|error code: 1009\b'),
        ("akamai", "address", r"(?ims)^server: AkamaiGHost\b.*Access Denied"),
        ("imperva", "address", r"(?i)Incapsula incident ID"),
        ("datadome", "address", r"(?im)^x-datadome:"),
    ]
}


def _probe_paths():
    fallback = env("PROBE_PATH_FALLBACK", "/robots.txt")
    return [env("PROBE_PATH", "/"), *([fallback] if fallback else [])]


def _probe_exits_file():
    return env("PROBE_EXITS_FILE", f"{runtime_dir()}/proxy-suite-socks/probe-exits.json")


def _probe_site(url):
    """Last two labels: only used to keep redirect following on one site."""
    host = url.split("://", 1)[-1]
    host = re.split(r"[/:?#]", host, maxsplit=1)[0]
    return ".".join(host.split(".")[-2:])


def run_curl(argv):
    return _run(argv, capture=True, quiet=True)


def _probe_fetch(domain, path, *selector):
    """The first hop that is not a same-site redirect.

    A block can sit at the end of a chain (spotify.com -> www -> open ->
    accounts -> why-not-available). `selector` picks the egress.
    """
    url = f"https://{domain}{path}"
    site = _probe_site(url)
    curl = env("PROBE_CURL")
    # An impersonating curl must keep its browser's own User-Agent.
    ua = [] if curl else ["-A", env("PROBE_UA", "Mozilla/5.0 (X11; Linux x86_64) proxy-suite-probe")]
    result = ""
    with tempfile.TemporaryDirectory(prefix="proxy-ctl-probe-") as tmp:
        # The listener's login through a file in this private directory: argv is public. A
        # probe listener's own (_probe_login), or the local proxy's when there are none.
        login = None
        if "--proxy" in selector:
            proxy_url = selector[selector.index("--proxy") + 1]
            local = proxy_url == env("LOCAL_PROXY_URL", "http://127.0.0.1:1080")
            login = _local_proxy_login() if local else _probe_login()
        auth = []
        if login:
            curlrc = os.path.join(tmp, "login.curlrc")
            quoted = ":".join(login).replace("\\", "\\\\").replace('"', '\\"')
            with open(os.open(curlrc, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                f.write(f'proxy-user = "{quoted}"\n')
            auth = ["-K", curlrc]
        for hop in range(6):
            head, body = os.path.join(tmp, f"{hop}.head"), os.path.join(tmp, f"{hop}.body")
            status, out = run_curl(
                [
                    curl or "curl",
                    "-sS",
                    "-D",
                    head,
                    "-o",
                    body,
                    *ua,
                    "--connect-timeout",
                    env("PROBE_CONNECT_TIMEOUT", "8"),
                    "--max-time",
                    env("PROBE_MAX_TIME", "15"),
                    "-w",
                    PROBE_WRITE_OUT,
                    # After the first hop url is the server's Location: no globbing, no file: or other schemes.
                    "--globoff",
                    "--proto",
                    "=http,https",
                    *auth,
                    *selector,
                    url,
                ]
            )
            # Not a dead site: curl itself did not start.
            if not out and status >= 126:
                die(f"Cannot run {curl or 'curl'} (exit {status}).")
            fields = (out or "99|0|000|0|").split("|", 4)
            fields += [""] * (5 - len(fields))
            result = "|".join([*fields[:4], _probe_block_page(fields[2], head, body), fields[4]])
            if not re.fullmatch(r"3..", _probe_field(result, 3)) or _probe_redirect_is_block(result):
                break
            url = _probe_field(result, 6)
            if not url or _probe_site(url) != site or _probe_local_target(url):
                break
    return result


def _probe_local_target(url):
    """Whether a Location names this host or its LAN by literal (no DNS): never followed."""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return True
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            # What curl's resolver also takes as IPv4: 127.1, 0x7f000001, 2130706433.
            ip = ipaddress.IPv4Address(socket.inet_aton(host))
        except (OSError, ValueError):
            return False
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_loopback or ip.is_link_local or ip.is_private or ip.is_unspecified


def _probe_block_page(code, head, body):
    """The PROBE_BLOCK_PAGES name a refusal's page matches; "" for none."""
    if not re.fullmatch(r"[45]..", code):
        return ""
    text = ""
    for path, limit in ((head, -1), (body, 8192)):
        try:
            with open(path, "rb") as f:
                text += f.read(limit).decode("latin-1") + "\n\n"
        except OSError:
            pass
    return next((name for name, (_, pattern) in PROBE_BLOCK_PAGES.items() if pattern.search(text)), "")


def _probe_field(result, n):
    fields = result.split("|", 5)
    return fields[n - 1] if n <= len(fields) else ""


def _probe_tls_ok(result):
    """curl reports appconnect 0 when TLS never finished."""
    return _probe_field(result, 2) not in ("", "0", "0.000000")


def _probe_redirect_is_block(result):
    return bool(PROBE_BLOCK_REDIRECT.search(_probe_field(result, 6)))


def _probe_http_ok(result):
    code = _probe_field(result, 3)
    if re.fullmatch(r"2..", code) or code in ("401", "404"):
        return True
    if re.fullmatch(r"3..", code):
        return not _probe_redirect_is_block(result)
    return False


def _probe_exit_verdict(result):
    """dead: failed before the origin spoke (the censor's doing, zapret's job).

    wall: the site's security layer refused this address (an exit past it helps).
    blocked: the origin answered and refused (a proxy hop can fix it).
    """
    if not _probe_tls_ok(result) or _probe_field(result, 3) == "000":
        return "dead"
    if _probe_http_ok(result):
        return "ok"
    return "wall" if PROBE_BLOCK_PAGES.get(_probe_field(result, 5), ("",))[0] == "address" else "blocked"


def _probe_reaches(direct_judgement, judgement):
    """Content, or - where direct hit a wall - any answer from the origin past it.

    ponytail: an origin refusing behind the wall (its own geo-block) counts as
    reached too; compare with robots.txt if that misroutes a site.
    """
    return judgement == "ok" or (direct_judgement == "wall" and judgement == "blocked")


def _probe_verdict(direct, via):
    d = _probe_exit_verdict(direct)
    v = _probe_exit_verdict(via)
    if d == "ok":
        return "ok"
    if _probe_reaches(d, v):
        return "censor" if d == "dead" else "destination"
    return "unreachable" if d == "dead" else "both-fail"


def _probe_verdict_text(verdict, exit_tag):
    return {
        "ok": "reachable directly - nothing to do",
        "destination": f"destination-side block - route via {exit_tag or 'proxy'}",
        # Without zapret2 nothing else gets past DPI: autoProxy routes these too.
        "censor": "censor-side block - zapret2 territory, do not proxy"
        if env("ZAPRET_AUTO_ENABLED") == "1"
        else f"censor-side block (DPI) - route via {exit_tag or 'proxy'}",
        "both-fail": "fails through every egress - not an egress problem",
        "unreachable": "no egress reaches it at all",
    }.get(verdict, "inconclusive")


def _probe_describe(result):
    if not _probe_tls_ok(result):
        return f"no TLS (curl exit {_probe_field(result, 1)})"
    status = _probe_field(result, 3)
    if status == "000":
        return f"TLS {_probe_field(result, 2)}s, then no response"
    text = f"TLS {_probe_field(result, 2)}s, {status}, {_probe_field(result, 4)} bytes"
    if _probe_field(result, 5):
        text += f", {_probe_field(result, 5)} page"
    location = _probe_field(result, 6)
    return f"{text} -> {location}" if location else text


def _probe_exits():
    """(tag, proxy url) per exit, in order; an empty url means this host."""
    path = _probe_exits_file()
    if readable(path):
        return [(_s(e["tag"]), f"http://127.0.0.1:{_s(e['port'])}") for e in read_json(path)]
    return [("direct", ""), ("proxy", env("LOCAL_PROXY_URL", "http://127.0.0.1:1080"))]


def _probe_fetch_exit(domain, path, proxy_url):
    if proxy_url:
        return _probe_fetch(domain, path, "--proxy", proxy_url)
    return _probe_fetch(domain, path, "--noproxy", "*")


def _walk(**fields):
    return {"rows": [], "verdict": "", "exit": "", "path": "", "direct": "", "via": "", **fields}


def _probe_walk(domain, exits, paths, keep_going):
    """Walks exits (direct first) and stops at the first that reaches it: gets
    content, or gets past a wall direct hit (_probe_reaches).

    keep_going still tries the rest, keeping that first one. rows are
    (tag, path, result, judgement) per request.
    """
    w = _walk()
    (direct_tag, direct_url), others = exits[0], exits[1:]
    first_direct = ""
    for path in paths:
        direct = _probe_fetch_exit(domain, path, direct_url)
        dj = _probe_exit_verdict(direct)
        w["rows"].append((direct_tag, path, direct, dj))
        first_direct = first_direct or direct
        if dj == "ok" and not w["verdict"]:
            w.update(verdict="ok", path=path, direct=direct)
            if not keep_going:
                return w
        for tag, url in others:
            result = _probe_fetch_exit(domain, path, url)
            judgement = _probe_exit_verdict(result)
            w["rows"].append((tag, path, result, judgement))
            if _probe_reaches(dj, judgement) and not w["verdict"]:
                w.update(verdict=_probe_verdict(direct, result), exit=tag, path=path, direct=direct, via=result)
                if not keep_going:
                    return w
    if not w["verdict"]:
        dead = _probe_exit_verdict(first_direct) == "dead"
        w.update(path=paths[0], direct=first_direct, verdict="unreachable" if dead else "both-fail")
    return w


def _probe_stand_in(domain, exits, paths):
    """--via: can exits[1] carry what direct reaches?

    It must get content on some path and fail on none where direct succeeds.
    Verdict "ok" or "blocked".
    """
    w = _walk(verdict="ok", exit=exits[1][0], path=paths[0])
    got = False
    for path in paths:
        direct = _probe_fetch_exit(domain, path, exits[0][1])
        via = _probe_fetch_exit(domain, path, exits[1][1])
        dj = _probe_exit_verdict(direct)
        vj = _probe_exit_verdict(via)
        w["rows"] += [(exits[0][0], path, direct, dj), (exits[1][0], path, via, vj)]
        if path == paths[0]:
            w.update(direct=direct, via=via)
        got = got or vj == "ok"
        if dj == "ok" and vj != "ok":
            w["verdict"] = "blocked"
    if not got:
        w["verdict"] = "blocked"
    return w


def cmd_proxy_probe(*args):
    json_out = keep_going = False
    domain = via = ""
    wanted = None
    args = list(args)
    while args:
        arg = args.pop(0)
        if arg == "--json":
            json_out = True
        elif arg == "--keep-going":
            keep_going = True
        elif arg in ("--exits", "--via"):
            if not args:
                die("--exits needs a comma-separated list of exit tags" if arg == "--exits" else "--via needs an exit tag")
            value = args.pop(0)
            wanted = value.split(",")
            if arg == "--via":
                via = value
        elif arg.startswith("-"):
            die(f"Unknown option: {arg}")
        else:
            domain = arg

    if not domain:
        usage("proxy auto probe <domain>[/path] [--json] [--keep-going] [--exits a,b | --via tag]")
    domain = domain.split("://", 1)[-1]
    paths = _probe_paths()
    if "/" in domain:
        domain, path = domain.split("/", 1)
        paths = [f"/{path}"]

    if not svc_active("proxy-suite-socks"):
        die("The local proxy (proxy-suite-socks) is not running; a probe needs its exits.")

    # direct first, then every exit in order, or the ones asked for in that order.
    rows = _probe_exits()
    exits = [row for row in rows if row[0] == "direct"]
    for tag in [row[0] for row in rows] if wanted is None else wanted:
        if tag != "direct":
            exits += [row for row in rows if row[0] == tag][:1]
    if not exits or exits[0][0] != "direct":
        die(f"No direct exit to probe from ({_probe_exits_file()}).")
    if via and len(exits) != 2:
        die(f"No exit named {via} other than direct ({_probe_exits_file()}).")

    w = _probe_stand_in(domain, exits, paths) if via else _probe_walk(domain, exits, paths, keep_going)

    if json_out:
        out = {
            "domain": domain,
            "url": f"https://{domain}{w['path']}",
            "path": w["path"],
            "verdict": w["verdict"],
            "exit": w["exit"] or None,
            "direct": w["direct"],
            "proxy": w["via"],
            "exits": [dict(zip(("tag", "path", "result", "judgement"), row, strict=False), block=_probe_field(row[2], 5)) for row in w["rows"]],
        }
        print(json.dumps(out, separators=(",", ":"), ensure_ascii=False))
        return

    print(f"  domain     {domain}")
    print(f"  probe      https://{domain}{w['path']}")
    print("  exits")
    for tag, path, result, judgement in w["rows"]:
        chosen = "  <- chosen" if tag == w["exit"] and path == w["path"] else ""
        print(f"    {tag:<18} {path:<12} {_probe_describe(result):<44} {judgement}{chosen}")
    if via:
        if w["verdict"] == "ok":
            print(f"  verdict    {via} answers it as well as direct does - it can carry it")
        else:
            print(f"  verdict    {via} answers it worse than direct does")
        return
    print(f"  verdict    {_probe_verdict_text(w['verdict'], w['exit'])}")
    if w["verdict"] == "destination" or (w["verdict"] == "censor" and env("ZAPRET_AUTO_ENABLED") != "1"):
        print(f'             pin: proxy.routing.rules = [ {{ outbound = "{w["exit"]}"; domains = [ "{domain}" ]; }} ]')
    elif w["verdict"] == "censor":
        print(f"             try: proxy-ctl zapret auto add {domain}")


# --- bad exits -----------------------------------------------------------------
#
# The autoProxy prober strikes an exit when a destination refuses it while
# another egress gets content, or crawls on it (autoproxy-strike.jq). An exit
# struck by several destinations within a TTL is bad, and probed last.


def _backend_tags():
    """User outbound tag -> the backend's tag, which probe exits and their reputation are keyed by."""
    return read_json_or(_runtime_file("outbound-test.json"), {}).get("outbounds") or {}


def _backend_tag(tag, backend=None):
    return _s((_backend_tags() if backend is None else backend).get(tag) or tag)


def _reputation_by_tag():
    """User tag -> "bad" or "ok" once the prober has judged its exit; {} before it has."""
    if env("AUTOPROXY_ENABLED") != "1":
        return {}
    exits = _autoproxy_state(_autoproxy_dir()).get("exits") or {}
    backend = _backend_tags()
    out = {}
    for tag in _outbound_tags():
        e = exits.get(_backend_tag(tag, backend))
        if isinstance(e, dict) and "strikes" in e:
            out[tag] = "bad" if e.get("bad") is True else "ok"
    return out


def _autoproxy_dir():
    return env("AUTOPROXY_STATE_DIR", f"{state_dir()}/autoproxy")


def _autoproxy_spool():
    """Where `proxy auto learn|forget|relearn|clear` queue for the prober: root's state dir is read-only to members."""
    return env("AUTOPROXY_SPOOL_DIR", f"{state_dir()}/autoproxy-requests")


def _require_autoproxy():
    require_enabled("AUTOPROXY_ENABLED", "proxy.autoProxy")


def _autoproxy_unreadable(path):
    """The path a refused read stops at, empty when the state is readable or simply not there yet.

    The state dir is root's, 0751, and group-owned by the autoProxy scope's group,
    and state.json inside it stays 0640: a member gets past the directory and a
    stranger does not, so both are checked.
    """
    if not os.path.isdir(path):
        return ""
    if not os.access(path, os.R_OK | os.X_OK):
        return path
    state = os.path.join(path, "state.json")
    return state if os.path.exists(state) and not readable(state) else ""


def _require_autoproxy_readable(path):
    """Root-only without userControl: say so rather than show an empty queue."""
    if not os.path.isdir(path):
        die("No autoProxy state yet - the prober has not completed a run.")
    if blocked := _autoproxy_unreadable(path):
        denied(blocked)


def _autoproxy_state(path):
    return read_json_or(os.path.join(path, "state.json"), {})


def cmd_proxy_auto(verb="list", *args):
    if verb in ("list", "learned"):
        cmd_proxy_learned()
    elif verb == "probe":
        cmd_proxy_probe(*args)
    elif verb == "learn":
        cmd_proxy_learn(*args)
    elif verb == "forget":
        cmd_proxy_forget(*args)
    elif verb == "relearn":
        cmd_proxy_relearn(*args)
    elif verb == "clear":
        cmd_proxy_clear(*args)
    elif verb == "queue":
        cmd_proxy_queue(*args)
    else:
        usage("proxy auto [list|probe|learn|forget|relearn|clear|queue]")


def _autoproxy_next_run():
    return _timer_next_run("proxy-suite-autoproxy.timer")


def _timer_next_run(timer):
    """Epoch seconds of the timer's next run, None when none is armed.

    The timers are relative, so only list-timers knows it.
    """
    _, out = systemctl("list-timers", "-o", "json", timer, capture=True, quiet=True)
    try:
        next_run = json.loads(out)[0].get("next")
    except (ValueError, IndexError, AttributeError, TypeError, KeyError):
        return None
    return int(next_run) // 1000000 if isinstance(next_run, (int, float)) and next_run else None


def _in_time(epoch):
    left = epoch - int(time.time())
    return "under a minute" if left < 60 else f"in {left // 60} min"


def _ago(at, now):
    minutes = (now - (at or 0)) // 60
    return f"{minutes}m" if minutes < 120 else f"{minutes // 60}h"


def cmd_proxy_queue(top="20", *_):
    _require_autoproxy()
    if not re.fullmatch(r"[0-9]+", top):
        usage("proxy auto queue [count]")
    top = int(top)
    path = _autoproxy_dir()
    _require_autoproxy_readable(path)

    print("Requested with proxy-ctl proxy auto learn:")
    for line in [line for line in lines(_autoproxy_queued("requests")) if line] or ["(none)"]:
        print(f"  {line}")

    backlog = _autoproxy_state(path).get("backlog") or {}
    print()
    print(f"Waiting to be probed, most-dialled first ({len(backlog)}):")
    if backlog:
        entries = sorted(backlog.items(), key=lambda kv: -((kv[1] or {}).get("hits") or 0))
        for host, entry in entries[:top]:
            print(f"  {_s((entry or {}).get('hits'))}\t{host}")
        if len(backlog) > top:
            print(f"  ... and {len(backlog) - top} more")
    else:
        print("  (none)")

    next_run = _autoproxy_next_run()
    if next_run:
        print()
        print(f"Next run: {datetime.datetime.fromtimestamp(next_run):%H:%M:%S}, {_in_time(next_run)}")
    elif systemctl("show", "-p", "ActiveState", "--value", "proxy-suite-autoproxy.service", capture=True, quiet=True)[1].strip() == "activating":
        print()
        print("Next run: one is running now")


def cmd_proxy_learned(*_):
    _require_autoproxy()
    path = _autoproxy_dir()
    _require_autoproxy_readable(path)
    state = _autoproxy_state(path)
    domains = state.get("domains") or {}

    if not domains:
        print("Nothing routed yet.")
    else:
        print("Routed through an exit:")
        now = int(time.time())
        for domain, d in sorted(domains.items()):
            host = _s(d.get("host"))
            if d.get("verdict") == "slow":
                host += ", which crawled directly"
            print(f"  {domain:<28} -> {_s(d.get('exit')):<12} (learned from {host}, checked {_ago(d.get('at'), now)} ago)")

    counts = {}
    for h in (state.get("hosts") or {}).values():
        verdict = _s(h.get("verdict"))
        counts[verdict] = counts.get(verdict, 0) + 1
    judged = "  ".join(f"{v}={n}" for v, n in sorted(counts.items()))
    print()
    print(f"Hosts judged: {judged or 'none yet'}")

    bad = {t: e.get("badBy") or [] for t, e in (state.get("exits") or {}).items() if isinstance(e, dict) and e.get("bad") is True}
    if bad:
        print()
        print("Probed last, refused or crawled by several destinations:")
        for tag, by in sorted(bad.items()):
            print(f"  {_s(tag):<28} {', '.join(_s(b) for b in by)}")


def _autoproxy_queue(name, line):
    """Queues a line for the prober's own unit, as a file of its own in the sticky spool, named
    to sort by time: no other member can rewrite it, and it lands whole."""
    spool = _autoproxy_spool()
    try:
        _spool_write(os.path.join(spool, f"{name}.{time.time_ns()}.{os.getpid()}"), f"{line}\n")
    except OSError:
        denied(spool, "write to")


def _autoproxy_queued(name):
    """The lines still queued as `name` in the spool, oldest first; empty where it cannot be read."""
    spool = _autoproxy_spool()
    try:
        names = sorted(n for n in os.listdir(spool) if n.startswith(f"{name}."))
    except OSError:
        return ""
    text = ""
    for n in names:
        try:
            # Capped: a request is a line, and a member's file may be anything.
            text += read_shared_text(os.path.join(spool, n), 64 * 1024).rstrip("\n") + "\n"
        except OSError:
            pass
    return text


def _autoproxy_run(what):
    if systemctl("start", "proxy-suite-autoproxy-learn.service", quiet=True)[0]:
        sys.stdout.flush()
        print(f"The probe run failed. {what} is still queued and will be tried again at the next run.", file=sys.stderr)
        die(f"Details: {journal_hint('proxy-suite-autoproxy-learn', 20)}")


def _autoproxy_report(host):
    h = (_autoproxy_state(_autoproxy_dir()).get("hosts") or {}).get(host)
    if h is None:
        print(f"No verdict recorded; see: {journal_hint('proxy-suite-autoproxy-learn')}")
    elif h.get("exit"):
        print(f"{_s(h.get('domain'))}: {_s(h.get('verdict'))} - routed via {_s(h['exit'])} from now on, no restart needed")
    else:
        print(f"{host}: {_s(h.get('verdict'))} - nothing to route")
    return h


def cmd_proxy_learn(host="", *_):
    _require_autoproxy()
    if not HOSTNAME.fullmatch(host):
        usage("proxy auto learn <domain>")
    _autoproxy_queue("requests", host)
    print(f"Probing {host} through each exit...")
    _autoproxy_run(host)
    _autoproxy_report(host)


def _autoproxy_learned(name, verb):
    """(registrable domain, its route or None) for a domain or one of its hosts."""
    _require_autoproxy()
    if not HOSTNAME.fullmatch(name):
        usage(f"proxy auto {verb} <domain>")
    path = _autoproxy_dir()
    _require_autoproxy_readable(path)
    state = _autoproxy_state(path)
    domains = state.get("domains") or {}
    if name in domains:
        return name, domains[name]
    judged = (state.get("hosts") or {}).get(name) or (state.get("backlog") or {}).get(name) or {}
    domain = _s(judged.get("domain") or "")
    if domain:
        return domain, domains.get(domain)
    # A host under a routed domain: the route covers it.
    for d in domains:
        if name.endswith(f".{d}"):
            return d, domains[d]
    return name, None


def cmd_proxy_forget(name="", *_):
    domain, route = _autoproxy_learned(name, "forget")
    _autoproxy_queue("edits", f"forget {domain}")
    _autoproxy_run(f"Forgetting {domain}")
    via = f" (was via {_s(route.get('exit'))})" if route else ""
    print(f"Forgot {domain}{via}: direct until it is dialled and learned again.")


def cmd_proxy_relearn(name="", *_):
    domain, route = _autoproxy_learned(name, "relearn")
    host = _s((route or {}).get("host") or "") or name
    was = _s((route or {}).get("exit") or "")
    _autoproxy_queue("edits", f"forget {domain}")
    _autoproxy_queue("requests", host)
    print(f"Forgot {domain}{f' (was via {was})' if was else ''}; probing {host} through each exit...")
    _autoproxy_run(host)
    h = _autoproxy_report(host)
    if was and h and _s(h.get("exit") or "") == was:
        print(f"Same exit as before. To keep {domain} off it: proxy-ctl proxy outbounds disable {was}")


def cmd_proxy_clear(*_):
    _require_autoproxy()
    _autoproxy_queue("edits", "clear")
    _autoproxy_run("Forgetting everything")
    print("Forgot every learned route and verdict: all direct until dialled and learned again.")


# --- zapret -------------------------------------------------------------------


def cmd_zapret(*args):
    if args[:1] == ("auto",):
        cmd_zapret_auto(*args[1:])
    elif args[:1] == ("cutoff",):
        cmd_zapret_cutoff(*args[1:])
    else:
        if env("PER_APP_ROUTING_ZAPRET_ENABLED") == "1" and not svc_exists("proxy-suite-zapret"):
            die("zapret runs per app only (zapret.global.enable = false): proxy-ctl apps run <zapret profile> -- <command>")
        _toggle("proxy-suite-zapret", "zapret", *args)


def _zapret_state_dir():
    return env("ZAPRET_STATE_DIR", f"{state_dir()}/zapret2")


def _zapret_cutoff_dir():
    """The cutoff probe's own directory, outside the one the group writes to."""
    return env("ZAPRET_CUTOFF_DIR", f"{state_dir()}/zapret2-cutoff")


def _zapret_direct_dir():
    """Root's rule-sets from zapret2's state (zapret2/direct-sync.template.sh)."""
    return env("ZAPRET_DIRECT_DIR", f"{state_dir()}/zapret2-direct")


def _zapret_auto_file(name):
    return os.path.join(_zapret_state_dir(), name)


def _replace_lines(path, keep, extra=()):
    """Rewrites path with the lines keep() accepts, plus extra.

    Via a temp file in the same directory, with the old file's owner and mode (a new one
    world-readable: unprivileged proxy-ctl reads these lists too), group-writable where the
    directory is: renamed in by a member, the file is theirs, and nfqws2 appends to it as one
    of the group. Locked against another proxy-ctl; what nfqws2 appended meanwhile,
    unlocked, is carried over before the rename.

    Not where the directory is a link: in a group-writable parent a member can rename one
    in (zapret2's circular/), and root's lock, temp file and rewrite would land through it.
    """
    if os.path.islink(os.path.dirname(path) or "."):
        denied(path, "write")
    with _file_lock(path):
        try:
            old = os.lstat(path) if os.path.lexists(path) else None
            text = read_shared_text(path) if old else ""
            directory = os.path.dirname(path) or "."
            shared = os.stat(directory).st_mode & stat.S_IWGRP
            fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".", dir=directory)
        except OSError:
            denied(path, "write")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.writelines(f"{line}\n" for line in [*filter(keep, lines(text)), *extra])
                # By fd, not path: tmp's name could be swapped for a symlink in between.
                os.fchmod(f.fileno(), (stat.S_IMODE(old.st_mode) & 0o777 if old else 0o644) | shared)
                if old and os.geteuid() == 0:
                    os.fchown(f.fileno(), old.st_uid, old.st_gid)
                # Newer than anything this edit means to drop: kept as they came.
                f.writelines(f"{line}\n" for line in _appended_since(path, text))
            os.replace(tmp, path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            denied(path, "replace")


def _appended_since(path, text):
    """The lines added to path since it read as text, if it only grew since; else none."""
    try:
        now = read_shared_text(path) if os.path.lexists(path) else ""
    except OSError:
        return []
    return lines(now[len(text) :]) if len(now) > len(text) and now.startswith(text) else []


def _zapret_auto_edit(path, domain, action):
    """nfqws2 re-reads a list when its mtime changes; no reload needed."""
    if action == "drop" and not os.path.exists(path):
        return
    _replace_lines(path, lambda line: line != domain, [domain] if action == "add" else [])


def _zapret_strategy_drop(domain):
    """Forgets strategies remembered for domain or any parent of it.

    They are keyed by the domain circular rotates on (usually the apex);
    z2k-state-persist.lua applies external deletions live.
    """
    path = _zapret_auto_file("circular/state.tsv")
    if not (os.path.isfile(path) and os.path.getsize(path) > 0):
        return

    def keep(line):
        fields = line.split("\t")
        # The host may carry a |4 or |6 address family, as in _zapret_strategy_rows.
        key = fields[1].split("|", 1)[0] if len(fields) > 1 else ""
        return line.startswith("#") or (key != domain and not domain.endswith(f".{key}"))

    with _z2k_state_lock(path):
        _replace_lines(path, keep)


Z2K_LOCK_STALE = 10


@contextlib.contextmanager
def _z2k_state_lock(path):
    """z2k-state-persist.lua's own lock on state.tsv (<path>.lock, made O_EXCL, stale after 10 s):
    nfqws2 rewrites the file whole, so an unlocked rename could undo a row it just wrote."""
    lock = f"{path}.lock"
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        try:
            fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
            break
        except FileExistsError:
            if _z2k_lock_stale(lock):
                with contextlib.suppress(OSError):
                    os.unlink(lock)
            elif time.monotonic() >= deadline:
                die(f"zapret2 is still writing {path} (it holds {lock}); try again.")
            else:
                time.sleep(0.05)
        except OSError:
            fd = None
            break
    if fd is None:
        yield
        return
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(str(int(time.time())))
        yield
    finally:
        with contextlib.suppress(OSError):
            os.unlink(lock)


def _z2k_lock_stale(lock):
    now = time.time()
    try:
        fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as f:
            made = os.fstat(f.fileno()).st_mtime
            content = f.read(32).strip()
    except FileNotFoundError:
        return False  # gone already: the next try takes it
    except OSError:
        return True  # no lock z2k made (a symlink, say)
    try:
        taken = int(content)
    except ValueError:
        # Made but not written yet, or its writer died in between: only the latter lasts.
        return now - made > 2
    # One from the future: the clock went back since.
    return taken > now + Z2K_LOCK_STALE or now - taken > Z2K_LOCK_STALE


def _zapret_strategy_rows():
    """state.tsv as (key, host, strategy, mode, sni): the strategy each profile's rotation
    settled on per domain. The host may carry a |4 or |6 address family."""
    rows = []
    for fields in _tsv(_zapret_auto_file("circular/state.tsv")):
        if len(fields) < 3 or fields[0].startswith("#") or not fields[2].isdigit():
            continue
        fields += [""] * (6 - len(fields))
        rows.append((fields[0], fields[1].split("|", 1)[0], fields[2], fields[4], fields[5]))
    return rows


def _zapret_strategies_for(domain, rows=None):
    """The rows for domain: circular keys them by the domain it rotates on, usually the apex."""
    return [r for r in (_zapret_strategy_rows() if rows is None else rows) if r[1] and (domain == r[1] or domain.endswith(f".{r[1]}"))]


def _zapret_strategy_map():
    """{key: {strategy: [desync instances]}} of the running global instance, or {}."""
    return read_json_or(env("ZAPRET_STRATEGIES_FILE"), {})


def _zapret_strategy_specs(row, strategies):
    specs = strategies.get(row[0])
    specs = specs.get(row[2]) if isinstance(specs, dict) else None
    return [s for s in specs if isinstance(s, str)] if isinstance(specs, list) else []


def _zapret_strategy_text(row, strategies):
    """"rkn_tcp #3 (fake + multisplit)": the profile's key, the strategy number, what it does."""
    key, _, n, mode, sni = row
    text = f"{key} #{n}"
    names = " + ".join(dict.fromkeys(s.split(":", 1)[0] for s in _zapret_strategy_specs(row, strategies)))
    if names:
        text += f" ({names})"
    if mode == "frozen":
        text += ", frozen"
    if sni:
        text += f", fake SNI {sni}"
    return text


def _zapret_strategy_summary(domain, rows=None, strategies=None):
    """Every strategy remembered for domain, "; "-joined, or ""."""
    strategies = _zapret_strategy_map() if strategies is None else strategies
    return "; ".join(_zapret_strategy_text(r, strategies) for r in _zapret_strategies_for(domain, rows))


# detect.lua's verdicts (zapret2/detect.lua): "kind<TAB>name<TAB>proto<TAB>note<TAB>time",
# the last per name and proto standing. What the proxy carries in zapret2's stead, and
# whether a learned site is seen working, which decides whether directSync sends it direct.
ZAPRET_PROXIED = {"tcp": "no strategy gets through", "udp": "its QUIC: no strategy gets through", "ip": "blocked by address"}
# `where`'s verdict for a site the proxy carries because zapret2 cannot fix it.
ZAPRET_UNFIXABLE_WHY = "zapret2 has no strategy that gets through"
ZAPRET_UNFIXABLE = f"the proxy: {ZAPRET_UNFIXABLE_WHY}"


def _zapret_verdicts():
    """{(name, proto): kind}, the last verdict of each."""
    out = {}
    for fields in _tsv(_zapret_auto_file("verdicts.tsv")):
        if len(fields) >= 3 and fields[0] and fields[1]:
            out[(fields[1], fields[2])] = fields[0]
    return out


def _zapret_covers(host, name):
    """A host and a site key, either way round: www.notion.so and notion.so."""
    return host == name or host.endswith(f".{name}") or name.endswith(f".{host}")


def _zapret_status(host, verdicts=None):
    """What zapret2 made of host, "" before it decided anything."""
    verdicts = _zapret_verdicts() if verdicts is None else verdicts
    kinds = {}
    for (name, proto), kind in verdicts.items():
        if _zapret_covers(host, name):
            kinds[proto] = kind
    parts = []
    if kinds.get("tcp") == "unfixable":
        parts.append("via the proxy: no strategy gets through")
    elif kinds.get("cutoff") == "stalls":
        parts.append("cut off after 16 KB: keeps the proxy's route")
    elif kinds.get("tcp") == "works":
        parts.append("works")
    if kinds.get("udp") == "unfixable":
        parts.append("QUIC via the proxy")
    return ", ".join(parts)


def _zapret_looked_up():
    """{address: [names]}: what the addresses blocked outright were looked up by."""
    return {
        fields[0]: [name for name in fields[1].split(",") if name]
        for fields in _tsv(os.path.join(_zapret_direct_dir(), "names.tsv"))
        if len(fields) == 2
    }


def _zapret_proxied(verdicts=None):
    """[(name, why)] the proxy carries because zapret2 cannot fix them."""
    verdicts = _zapret_verdicts() if verdicts is None else verdicts
    looked_up = _zapret_looked_up()

    def why(name, proto):
        names = looked_up.get(name) if proto == "ip" else None
        return f"{ZAPRET_PROXIED[proto]} ({', '.join(names)})" if names else ZAPRET_PROXIED[proto]

    return [
        (name, why(name, proto))
        for (name, proto), kind in sorted(verdicts.items())
        if (kind, proto) in (("unfixable", "tcp"), ("unfixable", "udp"), ("blocked", "ip"))
    ]


def _zapret_verdicts_drop(host):
    """Forgets every verdict about host, so zapret2 judges it afresh."""
    path = _zapret_auto_file("verdicts.tsv")
    if not os.path.isfile(path):
        return

    def keep(line):
        fields = line.split("\t")
        return len(fields) < 2 or not _zapret_covers(host, fields[1])

    _replace_lines(path, keep)


def _zapret_retry(name):
    """The proxy carries name no longer: zapret2 tries it again, rotation unfrozen."""
    path = _zapret_auto_file("verdicts.tsv")
    retried = [proto for (n, proto), kind in _zapret_verdicts().items() if n == name and kind in ("unfixable", "blocked")]
    if not retried:
        die(f"zapret2 sends nothing for {name} through the proxy: proxy-ctl zapret auto lists what it does.")
    now = int(time.time())
    _replace_lines(path, lambda _: True, [f"retry\t{name}\t{proto}\tproxy-ctl\t{now}" for proto in retried])
    # nfqws2 keeps a site's rotation stopped until it restarts. The restart is the "services"
    # scope's, which a member with "zapret" alone lacks: the retry stands without it.
    status = systemctl("--no-ask-password", "restart", "proxy-suite-zapret.service")[0] if svc_active("proxy-suite-zapret") else 0
    print(f"zapret2 tries {name} again; the proxy carries it no longer.")
    if status:
        print(
            'warning: proxy-suite-zapret did not restart, so the retry takes full effect only once it does: proxy-ctl zapret restart (the "services" scope, or sudo).',
            file=sys.stderr,
        )
        sys.exit(status)


def _truncate(path):
    _replace_lines(path, lambda _: False)


def _zapret_auto_host(host):
    """A hostname, or an IP literal: nfqws2 learns those from bare-IP requests."""
    if HOSTNAME.fullmatch(host):
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def cmd_zapret_auto(verb="list", domain="", *_):
    if env("ZAPRET_AUTO_ENABLED") != "1":
        die('Learned hostlists need zapret.engine = "zapret2" with zapret.global.enable.')
    auto = _zapret_auto_file("zapret-hosts-auto.txt")
    user = _zapret_auto_file("zapret-hosts-user.txt")
    exclude = _zapret_auto_file("zapret-hosts-user-exclude.txt")

    if verb in ("add", "forget", "exclude", "unpin", "include", "retry") and not _zapret_auto_host(domain):
        usage(f"zapret auto {verb} <domain>")
    if verb == "list":
        try:
            hosts = [h for h in lines(read_shared_text(auto)) if h] if os.path.lexists(auto) else []
        except OSError:
            denied(auto)
        if not hosts:
            print("No hostnames learned yet.")
        rows, strategies, verdicts = _zapret_strategy_rows(), _zapret_strategy_map(), _zapret_verdicts()
        width = max(map(len, hosts), default=0)
        for host in hosts:
            notes = [n for n in (_zapret_strategy_summary(host, rows, strategies), _zapret_status(host, verdicts)) if n]
            print(f"{host:<{width}}  {'; '.join(notes)}" if notes else host)
        proxied = _zapret_proxied(verdicts)
        if proxied:
            print("\nThrough the proxy, as zapret2 cannot fix them:")
            width = max(len(name) for name, _ in proxied)
            for name, why in proxied:
                print(f"  {name:<{width}}  {why}")
            sys.stdout.flush()
            print("Give one another try: proxy-ctl zapret auto retry <name>", file=sys.stderr)
    elif verb == "retry":
        _zapret_retry(domain)
    elif verb == "add":
        _zapret_auto_edit(user, domain, "add")
        print(f"Pinned {domain}: zapret treats it as blocked.")
    elif verb == "forget":
        _zapret_auto_edit(auto, domain, "drop")
        _zapret_strategy_drop(domain)
        _zapret_verdicts_drop(domain)
        print(f"Forgot {domain}. It is learned again if it keeps failing; 'exclude' prevents that.")
    elif verb == "exclude":
        _zapret_auto_edit(auto, domain, "drop")
        _zapret_strategy_drop(domain)
        _zapret_verdicts_drop(domain)
        _zapret_auto_edit(exclude, domain, "add")
        print(f"Excluded {domain}. It is no longer touched or learned.")
    elif verb == "unpin":
        _zapret_auto_edit(user, domain, "drop")
        print(f"Unpinned {domain}. It is bypassed again only if learned.")
    elif verb == "include":
        _zapret_auto_edit(exclude, domain, "drop")
        print(f"Included {domain}. It can be learned again.")
    elif verb == "clear":
        _truncate(auto)
        for path in (_zapret_auto_file("circular/state.tsv"), _zapret_auto_file("verdicts.tsv")):
            if os.path.exists(path):
                with _z2k_state_lock(path) if path.endswith("state.tsv") else contextlib.nullcontext():
                    _truncate(path)
        print("Cleared learned hosts, remembered strategies and what zapret2 sent the proxy.")
    else:
        usage("zapret auto [list|add|forget|exclude|unpin|include|retry|clear]")


# --- zapret cutoff ------------------------------------------------------------
#
# The 16 KB cutoff probe's verdict: which networks this line cuts after the
# handshake, and the whitelisted name that gets each through. Networks without a
# name are what the proxy fallback routes.


def _tsv(path):
    try:
        return [line.split("\t") for line in lines(read_shared_text(path))]
    except OSError:
        return []


def cmd_zapret_cutoff(verb="status", *_):
    path = _zapret_cutoff_dir()
    if env("ZAPRET_CUTOFF_ENABLED") != "1":
        die('The cutoff probe needs zapret.engine = "zapret2" with zapret2.cutoff.enable.')
    if verb == "probe":
        # requests/: the only part of the probe's directory the group writes to.
        requests = os.path.join(path, "requests")
        try:
            _spool_write(os.path.join(requests, "force"))
        except OSError:
            denied(requests, "write")
        print("Probing this line; this takes a few minutes...")
        if systemctl("start", "proxy-suite-zapret2-cutoff.service")[0]:
            die(f"The probe failed. Details: {journal_hint('proxy-suite-zapret2-cutoff', 30)}")
    elif verb != "status":
        usage("zapret cutoff [status|probe]")

    try:
        ts = int(read_text(os.path.join(path, "ts")).strip())
    except (OSError, ValueError):
        print("Not probed yet.")
        return
    try:
        egress = read_text(os.path.join(path, "egress")).rstrip("\n")
    except OSError:
        egress = ""
    print(f"Probed:  {datetime.datetime.fromtimestamp(ts):%Y-%m-%d %H:%M} from {egress}")
    # Same test as the probe's own awk (cutoff.nix): a row is a network only when
    # its first field is entirely digits, so the count and the list cannot disagree.
    cut = [row[0] for row in _tsv(os.path.join(path, "asn.txt")) if row[0].isdigit()]
    if not cut:
        print("Cutoff:  none on this line")
        return
    print(f"Cutoff:  {len(cut)} network(s)")
    names = {row[0]: row[1] if len(row) > 1 else "" for row in _tsv(os.path.join(path, "sni.txt")) if row[0].isdigit()}
    for asn in cut:
        print(f"  AS{asn:<8} {names.get(asn, 'no name - proxy fallback')}")


# --- where --------------------------------------------------------------------
#
# What the runtime state says about one host. Hostlists and autoProxy both key
# on an apex, so a miss on the full name retries each parent label.


def _where_row(key, value):
    print(f"  {key:<14} {value}")


def _where_parents(domain):
    while domain:
        yield domain
        domain = domain.split(".", 1)[1] if "." in domain else ""


def _where_in(names, domain):
    """The first parent of domain that names holds, empty when none is."""
    return next((d for d in _where_parents(domain) if d in names), "")


def _where_in_list(path, domain):
    if not readable(path):
        return ""
    try:
        return _where_in(set(lines(read_shared_text(path))), domain)
    except OSError:
        return ""


# The generated configs are walked rule by rule, the way each backend would for
# a connection by name: IP rules need an address, so they are not consulted.


def _where_suffix(domain, suffix):
    """sing-box domain_suffix: the name or a subdomain; a leading dot means subdomains only."""
    return domain.endswith(suffix) if suffix.startswith(".") else domain == suffix or domain.endswith("." + suffix)


def _where_rule_set_match(rule_set, domain):
    path, fmt = rule_set.get("path"), rule_set.get("format", "source")
    if not isinstance(path, str) or not readable(path):
        return False
    try:
        out = subprocess.run(
            [env("SING_BOX", "sing-box"), "rule-set", "match", "-f", fmt, path, domain],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    # sing-box logs the verdict to stderr, and prints nothing on a miss.
    return "match rules" in out.stdout + out.stderr


def _where_sing_box(config, domain):
    """(outbound, why) of the first route rule matching domain; the final outbound when none does."""
    route = config.get("route") or {}
    rule_sets = {r.get("tag"): r for r in route.get("rule_set") or [] if isinstance(r, dict)}
    for rule in route.get("rules") or []:
        # Inbound-bound rules belong to probes and test listeners; the rest are actions. An
        # ip_version rule takes only flows already on an address, never a name asked for.
        if not isinstance(rule, dict) or "inbound" in rule or "outbound" not in rule or "ip_version" in rule:
            continue
        hit = next((f"domain {d}" for d in rule.get("domain") or [] if d == domain), "")
        hit = hit or next((f"domain_suffix {s}" for s in rule.get("domain_suffix") or [] if _where_suffix(domain, s)), "")
        hit = hit or next((f"domain_keyword {k}" for k in rule.get("domain_keyword") or [] if k in domain), "")
        hit = hit or next((f"domain_regex {r}" for r in rule.get("domain_regex") or [] if re.search(r, domain)), "")
        hit = hit or next(
            (
                f"runtime rule {t.removeprefix('user:')}" if t.startswith("user:") else f"rule-set {t}"
                for t in rule.get("rule_set") or []
                if _where_rule_set_match(rule_sets.get(t, {}), domain)
            ),
            "",
        )
        if hit:
            return _s(rule["outbound"]), hit
    return _s(route.get("final", "direct")), "no rule matches, the final outbound"


def _where_inbounds(config, domain, geosite_dir):
    """(outboundTag, why) of the first XRay inbound routing rule matching domain by name."""
    return _where_xray(config, domain, geosite_dir, "inbound-final", "the default egress")


def _where_xray(config, domain, geosite_dir, final, final_why):
    """(outboundTag, why) of the first XRay routing rule matching domain by name, up to the
    rule tagged `final`; a balancer goes by its tag. ("", "") when none is."""
    # XRay's geosite data is not readable from here; sing-box's lists of the same name stand in.
    checkable = bool(geosite_dir and shutil.which(env("SING_BOX", "sing-box")))
    unchecked = []
    for rule in (config.get("routing") or {}).get("rules") or []:
        if not isinstance(rule, dict):
            continue
        target = _s(rule.get("outboundTag") or rule.get("balancerTag"))
        # A geosite rule above this one may have taken the name first.
        hedge = f"; {', '.join(unchecked)} not checked here" if unchecked else ""
        if rule.get("ruleTag") == final:
            return target, f"no rule matches, {final_why}{hedge}"
        for entry in rule.get("domain") or []:
            kind, _, value = entry.partition(":") if ":" in entry else ("keyword", "", entry)
            stand_in = os.path.join(geosite_dir, f"geosite-{value}.srs")
            if kind == "geosite" and not (checkable and readable(stand_in)) and entry not in unchecked:
                unchecked.append(entry)
            matched = (
                (kind == "domain" and _where_suffix(domain, value))
                or (kind == "full" and domain == value)
                or (kind == "keyword" and value in domain)
                or (kind == "regexp" and re.search(value, domain))
                or (kind == "geosite" and checkable and _where_rule_set_match({"path": stand_in, "format": "binary"}, domain))
            )
            if matched:
                # A rule held to some listeners or ports says so: the rest go on down the list.
                scope = "".join(
                    [f", listeners {','.join(map(_s, rule['inboundTag']))}" if rule.get("inboundTag") else ""]
                    + [f", ports {_s(rule['port'])}" if rule.get("port") else ""]
                )
                return target, f"{_s(rule.get('ruleTag'))} ({entry}{scope}){hedge}"
    return "", ""


def _where_live(domain):
    """Open connections to domain or a subdomain, as Counter-like {exit: count}."""
    status, body = _clash("GET", "/connections", timeout=5)
    exits = {}
    for c in (body or {}).get("connections") or [] if status == 200 and isinstance(body, dict) else []:
        host = _s((c.get("metadata") or {}).get("host") or "")
        chains = c.get("chains") or []
        if host and chains and _where_suffix(host, domain):
            exits[_s(chains[0])] = exits.get(_s(chains[0]), 0) + 1
    return exits


def cmd_where(domain="", *_):
    if not domain:
        usage("where <domain>")
    domain = domain.split("://", 1)[-1].split("/", 1)[0]
    verdict = ""
    _where_row("domain", domain)

    # unseen: no proxy config was read here (none running, or not ours to read).
    local, unseen = "", True
    if svc_exists("proxy-suite-socks"):
        _where_row("route mode", _route_mode_label(_route_mode_current()))
        outbound = _status_outbound()
        if outbound:
            _where_row("outbound", outbound)

        config_path = _runtime_file("config.json")
        geosite_dir = ""
        if os.path.exists(config_path) and not readable(config_path):
            _where_row("sing-box", f"routing is not readable - {ask_group()}")
        elif readable(config_path):
            try:
                config = read_json(config_path)
            except (OSError, ValueError):
                config = None
            if isinstance(config, dict) and ("route" in config or "routing" in config):
                unseen = False
            if isinstance(config, dict) and "route" in config:
                exit_tag, why = _where_sing_box(config, domain)
                local = outbound if exit_tag == "proxy" and outbound else exit_tag
                shown = f"proxy -> {outbound}" if local != exit_tag else exit_tag
                _where_row("sing-box", f"{shown} - {why}")
                geosite_dir = next(
                    (os.path.dirname(r["path"]) for r in config["route"].get("rule_set") or []
                     if isinstance(r, dict) and "/geosite-" in _s(r.get("path", ""))),
                    "",
                )
            elif isinstance(config, dict) and "routing" in config:
                # An XRay host: the config is XRay's own.
                geosite_dir = env("GEODATA_GEOSITE_DIR")
                exit_tag, why = _where_xray(config, domain, geosite_dir, "final-default", "the final outbound")
                if exit_tag:
                    local = outbound if exit_tag == "proxy" and outbound else exit_tag
                    shown = f"proxy -> {outbound}" if local != exit_tag else exit_tag
                    _where_row("xray", f"{shown} - {why}")

        # Open connections keep the route they opened on: after a change (a zapret2 verdict,
        # a new rule) they are not what the next connection meets. They decide only where
        # the config said nothing.
        live = _where_live(domain)
        if live:
            seen = " and ".join(sorted(live))
            note = f" - new ones take {local}" if local and seen != local else ""
            _where_row("live", ", ".join(f"{n} via {tag}" for tag, n in sorted(live.items())) + note)
            local = local or seen

        if env("INBOUNDS_ENABLED") == "1":
            inbounds_path = f"{runtime_dir()}/proxy-suite-inbounds/config.json"
            if not readable(inbounds_path):
                _where_row("inbounds", f"routing is not readable - {ask_group()}")
            else:
                try:
                    tag, why = _where_inbounds(read_json(inbounds_path), domain, geosite_dir)
                except (OSError, ValueError, AttributeError):
                    tag, why = "", ""
                if tag:
                    shown = f"{tag} (then sing-box: {local})" if tag == "proxy" and local else tag
                    _where_row("inbounds", f"{shown} - {why}")

    if env("AUTOPROXY_ENABLED") == "1":
        if _autoproxy_unreadable(_autoproxy_dir()):
            _where_row("autoProxy", f"state is not readable - {ask_group()}")
        else:
            domains = _autoproxy_state(_autoproxy_dir()).get("domains")
            hit = _where_in(domains if isinstance(domains, dict) else {}, domain)
            if not hit:
                _where_row("autoProxy", "not routed")
            else:
                d = domains[hit]
                exit_tag = _s(d.get("exit"))
                ago = _ago(d.get("at"), int(time.time()))
                _where_row("autoProxy", f"routed via {exit_tag}, learned from {_s(d.get('host'))}, checked {ago} ago")
                verdict = f"proxied via {exit_tag}"

    if env("ZAPRET_AUTO_ENABLED") == "1":
        excluded = _where_in_list(_zapret_auto_file("zapret-hosts-user-exclude.txt"), domain)
        pinned = _where_in_list(_zapret_auto_file("zapret-hosts-user.txt"), domain)
        # The strategy source's own sites (YouTube, Discord...), as root's direct-sync has them.
        site = _where_in_list(os.path.join(_zapret_direct_dir(), "sites.txt"), domain)
        learned = _where_in_list(_zapret_auto_file("zapret-hosts-auto.txt"), domain)
        if excluded:
            _where_row("zapret", f"excluded ({excluded}) - never touched, never learned")
        elif pinned:
            _where_row("zapret", f"pinned ({pinned}) - treated as blocked")
            verdict = verdict or "direct, with the zapret bypass"
        elif site:
            _where_row("zapret", f"in the strategy source's list ({site}) - its profiles take it from the start")
            verdict = verdict or "direct, with the zapret bypass"
        elif learned:
            _where_row("zapret", f"learned ({learned}) - treated as blocked")
            verdict = verdict or "direct, with the zapret bypass"
        else:
            _where_row("zapret", "not learned, not pinned, not excluded")
        # Every strategy failed: zapret-unfixable sends the whole site through the proxy,
        # ahead of the lists that would send it direct (zapret2/direct-sync.template.sh).
        status = "" if excluded else _zapret_status(domain)
        if status:
            _where_row("verdict", status)
        if status.startswith("via the proxy"):
            verdict = ZAPRET_UNFIXABLE if verdict in ("", "direct, with the zapret bypass") else verdict
        # Remembered for hosts a source's own lists cover too, learned or not.
        strategies = _zapret_strategy_map()
        for row in _zapret_strategies_for(domain):
            _where_row("strategy", _zapret_strategy_text(row, strategies))
            for spec in _zapret_strategy_specs(row, strategies):
                _where_row("", f"  --lua-desync={spec}")

    if local:
        zapret = verdict == "direct, with the zapret bypass"
        if verdict == ZAPRET_UNFIXABLE:
            verdict = f"{local} - {ZAPRET_UNFIXABLE_WHY}"
        else:
            verdict = f"{local}, with the zapret bypass" if zapret and local == "direct" else local
        print(f"  -> {verdict}")
        return
    print(f"  -> {verdict or 'nothing runtime matches it; the configured routing decides'}")
    print(f"  {'The proxy config is not readable here. ' if unseen else ''}Test what reaches it:")
    print(f"    proxy-ctl proxy auto probe {domain}")


# --- awg ----------------------------------------------------------------------


AWG_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")


def _awg_service(profile):
    # Added with `awg add`: an instance of the template, which reads amneziawg.d/<name>.conf.
    if profile and _awg_added(profile):
        return f"proxy-suite-awg@{profile}"
    return f"proxy-suite-awg-{profile}"


# --- AmneziaWG configs added at runtime -----------------------------------------
#
# A .conf or vpn:// link becomes a global profile (`awg add`, amneziawg.d/<name>.conf) or an
# outbound (`proxy outbounds add`, outbounds.d/<tag>.awg with its tunnel's port in <tag>.port,
# or on an interface of its own, with its slot in <tag>.iface).
# amneziawg_config.py --import checks and normalizes it, hooks refused. The config always
# reaches it on stdin: keys in argv would show in ps.


def _awg_source(text):
    """Whether text is an AmneziaWG config itself: a vpn:// link, or .conf text."""
    t = (text or "").strip()
    return t.startswith("vpn://") or ("[interface]" in t.lower() and "[peer]" in t.lower())


def _awg_file(arg):
    """Whether an add argument names a .conf or vpn:// export on disk."""
    return bool(arg) and arg.endswith((".conf", ".vpn")) and os.path.isfile(os.path.expanduser(arg))


def _awg_input(arg):
    """The config an add argument stands for: stdin (-), the text itself, or a file's."""
    if arg == "-":
        return sys.stdin.read()
    if _awg_source(arg):
        return arg
    path = os.path.expanduser(arg)
    try:
        return read_text(path)
    except OSError as e:
        die(f"Cannot read {path}: {e.strerror or e}")


def _awg_import(text, *args):
    """amneziawg_config.py --import on text: its output, or its complaint as ours."""
    tool = env("AWG_CONFIG_TOOL")
    if not tool:
        die("AmneziaWG is not enabled in this configuration.")
    try:
        p = subprocess.run([sys.executable, tool, "--import", "-", *args], input=text, capture_output=True, text=True)
    except OSError as e:
        die(f"Cannot run {tool}: {e}")
    if p.returncode:
        message = p.stderr.strip().removeprefix("amneziawg-config: ") or f"{tool} exited with {p.returncode}"
        die(message.replace("set vpnContainer", "pick one with --container <name>"))
    return p.stdout


def _awg_describe(text, container=""):
    """What the config says of itself: {"name", "endpoint"}. Dies when it is not one."""
    out = _awg_import(text, "--describe", *(["--container", container] if container else []))
    try:
        described = json.loads(out)
    except ValueError:
        described = {}
    return described if isinstance(described, dict) else {}


def _awg_label(described, fallback):
    """A name for an entry added without one: the export's description, else awg-<its host>."""
    name = _s(described.get("name") or "")
    host = _s(described.get("endpoint") or "").rsplit(":", 1)[0].strip("[]")
    if name and name == host:
        return f"awg-{_host_label(host)}"
    return name or fallback


def _awg_write(text, path, container=""):
    """The normalized config at path, 0600; the directory must let us in."""
    directory = os.path.dirname(path)
    if not os.access(directory, os.W_OK | os.X_OK):
        denied(directory, "write to")
    _awg_import(text, "--output", path, *(["--container", container] if container else []))


def _awg_tunnel_ports():
    return range(int(env("AWG_TUNNEL_BASE_PORT", "18800")), int(env("AWG_TUNNEL_BASE_PORT", "18800")) + int(env("AWG_TUNNEL_SLOTS", "32")))


def _awg_tunnel_hop(ob):
    """Whether a backend outbound is the SOCKS hop to a runtime AmneziaWG tunnel."""
    port = ob.get("server_port") or (ob.get("settings") or {}).get("port")
    server = ob.get("server") or (ob.get("settings") or {}).get("address")
    return server == "127.0.0.1" and isinstance(port, int) and port in _awg_tunnel_ports()


def _awg_free_port():
    taken = set()
    directory = _runtime_dir("outbound")
    try:
        names = os.listdir(directory)
    except OSError:
        names = []
    for name in names:
        if name.endswith(".port"):
            try:
                taken.add(int(read_shared_text(os.path.join(directory, name), 64).split()[0]))
            except (OSError, ValueError, IndexError):
                pass
    port = next((p for p in _awg_tunnel_ports() if p not in taken), None)
    if port is None:
        die(f"No free port for another AmneziaWG outbound: all {len(_awg_tunnel_ports())} are taken. Remove one first.")
    return port


def _awg_iface_slots():
    return range(int(env("AWG_IFACE_SLOTS", "16")))


def _awg_free_iface_slot():
    """A slot no <tag>.iface holds: the interface psawgr<slot>, and its table and marks."""
    taken = set()
    directory = _runtime_dir("outbound")
    try:
        names = os.listdir(directory)
    except OSError:
        names = []
    for name in names:
        if name.endswith(".iface"):
            try:
                taken.add(int(read_shared_text(os.path.join(directory, name), 64).split()[0]))
            except (OSError, ValueError, IndexError):
                pass
    slot = next((n for n in _awg_iface_slots() if n not in taken), None)
    if slot is None:
        die(f"No free slot for another AmneziaWG interface: all {len(_awg_iface_slots())} are taken. Remove one first.")
    return slot


def _awg_outbound_add(tag, text, detour, container, kind=""):
    require_enabled("AWG_RUNTIME_OUTBOUNDS", "Adding AmneziaWG outbounds at runtime")
    kind = kind or env("AWG_RUNTIME_OUTBOUND_KIND", "userspace")
    if kind == "interface":
        require_enabled("AWG_RUNTIME_IFACE_OUTBOUNDS", "An AmneziaWG outbound on an interface of its own (root hosts only)")
    if detour:
        die("An AmneziaWG outbound cannot chain through another: its tunnel dials the peer itself.")
    described = _awg_describe(text, container)
    if not tag:
        tag = _unique_runtime_tag("outbound", _awg_label(described, "awg"), "awg")
        _check_runtime_tag("outbound", tag)
        print(f"Tag: {tag} (none given; pass one first to choose it)")
    directory = _runtime_dir("outbound")
    if not os.access(directory, os.W_OK | os.X_OK):
        denied(directory, "write to")
    with _runtime_lock("outbound"):
        _check_runtime_unused("outbound", tag)
        # The port, or the interface's slot, first: the config is what the start script and the
        # sync unit look for.
        if kind == "interface":
            extra, value, stale = ".iface", _awg_free_iface_slot(), ".port"
        else:
            extra, value, stale = ".port", _awg_free_port(), ".iface"
        try:
            for leftover in (".detour", ".disabled", stale):
                if os.path.lexists(os.path.join(directory, tag + leftover)):
                    os.unlink(os.path.join(directory, tag + leftover))  # left from an earlier entry of this name
            _spool_write(os.path.join(directory, tag + extra), f"{value}\n")
        except OSError:
            denied(directory, "write to")
        _awg_write(text, os.path.join(directory, f"{tag}.awg"), container)
    _runtime_reload()
    _runtime_entry_verify("outbound", tag)


def _awg_add(*args):
    shape = "awg add [name] <vpn://…|file.conf|-> [--container <name>]"
    args = list(args)
    container = ""
    if "--container" in args:
        i = args.index("--container")
        container = args[i + 1] if i + 1 < len(args) else ""
        del args[i : i + 2]
        if not container:
            usage(shape)
    require_enabled("AWG_RUNTIME_GLOBAL", "Adding AmneziaWG profiles at runtime")
    if len(args) == 1:
        name, source = "", args[0]
    elif len(args) == 2 and (_awg_source(args[0]) or args[0] == "-"):
        die(f"The name goes first, the config after it: proxy-ctl {shape}")
    elif len(args) == 2:
        name, source = args
    else:
        usage(shape)
    # "warp" and the WARP devices name WARP's own AmneziaWG units (_warp_devices).
    reserved = {"warp", *(t for t, _ in _warp_devices())}
    taken = {*_awg_profiles(), *reserved}
    if name in reserved:
        die(f"'{name}' is reserved for WARP; pick another name.")
    if name:
        if not AWG_NAME.fullmatch(name):
            die(f"Invalid profile name '{name}': up to 32 letters, digits, dashes and underscores, starting with a letter or digit.")
        if name in taken:
            die(f"An AmneziaWG profile named '{name}' already exists." + ("" if name in _awg_runtime_profiles() else " It is declared in the NixOS configuration."))
    text = _awg_input(source)
    described = _awg_describe(text, container)
    if not name:
        base = re.sub(r"[^A-Za-z0-9_-]+", "-", _awg_label(described, "awg")).strip("-_")[:32].strip("-_") or "awg"
        name, n = base, 1
        while name in taken:
            n += 1
            name = f"{base[: 32 - len(str(n)) - 1]}-{n}"
        print(f"Name: {name} (none given; pass one first to choose it)")
    _awg_write(text, os.path.join(_awg_runtime_dir(), f"{name}.conf"), container)
    print(f"Added AmneziaWG profile: {name} - start it with: proxy-ctl awg on {name}")


def _awg_rm(name="", *_):
    if not name:
        usage("awg rm <profile>")
    if name not in _awg_runtime_profiles():
        if name in _awg_profiles():
            die(f"'{name}' is declared in the NixOS configuration; remove it there.")
        die(f"No AmneziaWG profile named '{name}' was added with awg add.")
    directory = _awg_runtime_dir()
    if not os.access(directory, os.W_OK | os.X_OK):
        denied(directory, "write to")
    unit = _awg_service(name)
    if svc_active(unit) or svc_state(unit) == "failed":
        must("stop", unit)
        # As `awg off`: the kill switch would otherwise hold with no tunnel to guard.
        _lift_kill_switch()
    try:
        os.unlink(os.path.join(directory, f"{name}.conf"))
    except FileNotFoundError:
        pass
    except OSError:
        denied(os.path.join(directory, f"{name}.conf"), "remove")
    print(f"Removed AmneziaWG profile: {name}")


def _active_awg_profiles():
    return [p for p in _awg_profiles() if svc_active(_awg_service(p))]


def cmd_awg(verb="list", *args):
    if verb == "add":
        _awg_add(*args)
        return
    if verb in ("rm", "remove", "del"):
        _awg_rm(*args)
        return
    profiles = _awg_profiles()
    if args and args[0] not in profiles:
        die(f"Unknown AmneziaWG profile: {args[0]}")
    if verb == "toggle":
        # Without a profile there is only something to stop: which one to start is not known.
        if args:
            verb = _flip(_awg_service(args[0]), verb)
        elif _active_awg_profiles():
            verb = "off"
        else:
            usage("awg toggle <profile>")
    if verb in ("list", "status"):
        if not profiles:
            print("No AmneziaWG profiles configured." + (" Add one with: proxy-ctl awg add <vpn://…|file.conf>" if env("AWG_RUNTIME_GLOBAL") == "1" else ""))
            return
        print(f"  {'PROFILE':<24} {'STATUS':<12} SOURCE")
        for profile in profiles:
            print(f"  {profile:<24} {svc_state(_awg_service(profile)) or 'unknown':<12} {'runtime' if _awg_added(profile) else 'declared'}")
    elif verb == "on":
        if not args:
            usage("awg on <profile>")
        must("start", _awg_service(args[0]))
    elif verb in ("off", "restart"):
        targets = list(args[:1]) or _active_awg_profiles()
        if not targets and verb == "restart":
            die("No AmneziaWG profile is active.")
        for profile in targets:
            must("stop" if verb == "off" else "restart", _awg_service(profile))
        # Also after a profile that already failed: off is how its kill switch is lifted.
        if verb == "off":
            _lift_kill_switch()
    else:
        usage("awg [list] | on <profile> | off [profile] | toggle [profile] | restart [profile] | add [name] <config> | rm <profile>")


# --- wl -----------------------------------------------------------------------


def _wl():
    """whitelist-bypass creators and joiners: [{name, role, platform}]."""
    return read_json_or(env("WL_FILE"), [])


def _wl_unit(w):
    return f"proxy-suite-wb-{w['role']}-{w['name']}"


def _wl_path(name, suffix):
    return os.path.join(state_dir(), "whitelist-bypass", name + suffix)


def _wl_link(name):
    """The call a creator made and keeps rejoining: the last line it wrote."""
    path = _wl_path(name, ".link")
    try:
        links = [line.strip() for line in lines(read_shared_text(path)) if line.strip()]
    except FileNotFoundError:
        links = []
    except OSError:
        denied(path)
    if not links:
        die(f"{name} has no call yet: {journal_hint(_wl_unit({'role': 'creator', 'name': name}))}")
    return links[-1]


def _wl_input(source, what):
    """The text of source: a file, or - for stdin."""
    try:
        return sys.stdin.read() if source == "-" else read_text(source)
    except OSError as e:
        die(f"Cannot read the {what} from {source}: {e.strerror}")


# DION and Bitrix creators log in on their own from these, and save the session back.
WL_PASSWORD_LOGIN = {"dion": ("email", "password"), "bitrix": ("email", "password", "portal")}


def _wl_login(w, source):
    """The creator's login: a cookies export from source (a file or -), or asked for."""
    if source:
        text = _wl_input(source, "cookies")
        try:
            json.loads(text)
        except ValueError as e:
            die(f"Not a cookies export, not valid JSON: {e}")
        return text
    fields = WL_PASSWORD_LOGIN.get(w["platform"])
    if not fields:
        die(f"{w['platform']} logs in only in a browser: export its cookies from the desktop Creator, then: proxy-ctl wl auth {w['name']} <file>")
    login = {k: getpass.getpass("Password: ") if k == "password" else input(f"{k.capitalize()}: ").strip() for k in fields}
    if "portal" in login:
        portal = login["portal"].rstrip("/")
        login["portal"] = portal if "://" in portal else f"https://{portal}"
    return json.dumps(login)


def _wl_write(w, suffix, text):
    """Replaces a file the unit reads from its state directory, and restarts it on it.

    The file takes the directory's group, and its owner too when root writes it: the
    daemon reads it, and DION and Bitrix creators rotate their tokens into it.
    """
    path = _wl_path(w["name"], suffix)
    tmp = ""
    try:
        os.makedirs(os.path.dirname(path), 0o700, exist_ok=True)
        st = os.stat(os.path.dirname(path))
        fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + ".", dir=os.path.dirname(path))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            # By fd: the group may write here, so tmp's name could become a symlink first.
            os.fchown(f.fileno(), st.st_uid if os.geteuid() == 0 else -1, st.st_gid)
            os.fchmod(f.fileno(), 0o600 | (st.st_mode & 0o060))
        os.replace(tmp, path)
    except OSError:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        denied(path, "write")
    must("restart", _wl_unit(w))


def _wl_join(w, source):
    link = (_wl_input(source, "link") if source == "-" else source).strip()
    if not link or re.search(r"\s", link):
        die("A call link is one word: a room id, a slug or a URL.")
    _wl_write(w, ".join", f"{link}\n")


def _wl_new(w):
    """Drops the call a creator rejoins: it makes a new one when it starts."""
    if w.get("fixedLink"):
        die(f"{w['name']} rejoins the call its linkFile sets: change that instead.")
    path = _wl_path(w["name"], ".link")
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError:
        denied(path, "remove")
    must("restart", _wl_unit(w))
    print(f"Its joiner needs the new call: proxy-ctl wl link {w['name']}")


def _wl_one(named, role, shape):
    """The one creator or joiner a verb takes."""
    if not named or len(named) > 1 or named[0]["role"] != role:
        usage(f"wl {shape}")
    return named[0]


def cmd_wl(verb="list", *args):
    entries = _wl()
    named = [w for w in entries if w["name"] == args[0]] if args else []
    if args and not named:
        die(f"Unknown whitelist-bypass creator or joiner: {args[0]}")
    if verb in ("list", "status"):
        if not entries:
            print("No whitelist-bypass creators or joiners configured.")
            return
        print(f"  {'NAME':<16} {'ROLE':<8} {'PLATFORM':<10} STATUS")
        for w in entries:
            print(f"  {w['name']:<16} {w['role']:<8} {w['platform']:<10} {svc_state(_wl_unit(w)) or 'unknown'}")
    elif verb == "link":
        _emit(_wl_link(_wl_one(named, "creator", "link <creator> [--qr]")["name"]), "--qr" in args)
    elif verb == "auth" and len(args) <= 2:
        w = _wl_one(named, "creator", "auth <creator> [file|-]")
        _wl_write(w, ".cookies.json", _wl_login(w, args[1] if len(args) > 1 else ""))
    elif verb == "join" and len(args) == 2:
        _wl_join(_wl_one(named, "joiner", "join <joiner> <link|->"), args[1])
    elif verb == "new" and len(args) == 1:
        _wl_new(_wl_one(named, "creator", "new <creator>"))
    elif verb in ("on", "off", "toggle", "restart"):
        for w in named or entries:
            action = {"on": "start", "off": "stop", "restart": "restart"}[_flip(_wl_unit(w), verb)]
            must(action, _wl_unit(w))
    else:
        usage("wl [list] | link <creator> [--qr] | auth <creator> [file|-] | join <joiner> <link|-> | new <creator> | on|off|toggle|restart [name]")


# --- apps ---------------------------------------------------------------------

SLICE_ROUTES = {
    "tun": ("proxy-suite-per-app-tun", "PER_APP_ROUTING_TUN_ENABLED", "perAppRouting.tun.enable"),
    "tproxy": ("proxy-suite-per-app-tproxy", "PER_APP_ROUTING_TPROXY_ENABLED", "perAppRouting.tproxy.enable"),
    "zapret": ("proxy-suite-per-app-zapret", "PER_APP_ROUTING_ZAPRET_ENABLED", "perAppRouting.zapret.enable"),
}


APP_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
APP_ROUTES = ("direct", "proxychains", "tun", "tproxy", "zapret")
RUNTIME_APP_MAX_BYTES = 64 * 1024


def _read_shared_json(path):
    """The JSON object at path (read_shared_text), {} for anything else."""
    try:
        value = json.loads(read_shared_text(path, RUNTIME_APP_MAX_BYTES))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _runtime_apps():
    """Profiles `apps add` added, <name>.json in RUNTIME_APPS_DIR, each marked "runtime"."""
    directory = env("RUNTIME_APPS_DIR")
    try:
        names = sorted(os.listdir(directory)) if directory else []
    except OSError:
        names = []
    apps = []
    for file in names:
        name = file.removesuffix(".json")
        entry = _read_shared_json(os.path.join(directory, file)) if file.endswith(".json") else {}
        if APP_NAME.fullmatch(name) and _s(entry.get("route")) in APP_ROUTES:
            apps.append({"name": name, "route": _s(entry["route"]), "outbound": _s(entry.get("outbound") or "") or None, "runtime": True})
    return apps


def _per_app_profiles():
    """The declared profiles, then those added at runtime under a name none of them has."""
    try:
        declared = read_json(env("PER_APP_ROUTING_PROFILES_FILE"))
    except (OSError, ValueError):
        die(f"Cannot read perAppRouting profiles: {env('PER_APP_ROUTING_PROFILES_FILE')}")
    names = {p.get("name") for p in declared}
    return declared + [p for p in _runtime_apps() if p["name"] not in names]


APPS_ADD_USAGE = "add <name> [--route direct|proxychains|tun|tproxy|zapret] [--via <outbound>]"


def _apps_add(*args):
    args, route, via = list(args), "", ""
    for flag in ("--route", "--via"):
        if flag in args:
            i = args.index(flag)
            value = args[i + 1] if i + 1 < len(args) else ""
            del args[i : i + 2]
            if not value:
                usage(f"apps {APPS_ADD_USAGE}")
            route, via = (value, via) if flag == "--route" else (route, value)
    if len(args) != 1 or not (route or via):
        usage(f"apps {APPS_ADD_USAGE}")
    name = args[0]
    if not APP_NAME.fullmatch(name):
        die(f"Invalid profile name '{name}': lowercase letters, digits and dashes.")
    if any(p.get("name") == name and not p.get("runtime") for p in _per_app_profiles()):
        die(f"Profile '{name}' is declared in the NixOS configuration; pick another name.")
    if route and route not in APP_ROUTES:
        die(f"--route is one of {', '.join(APP_ROUTES)}, not '{route}'.")
    # An "interface" outbound or a global profile takes the app directly; `apps run` sorts out
    # a name that is both.
    direct = via in _via_outbounds() or via.startswith("awg:") or (env("PER_APP_VIA_PROFILES") == "1" and via in _awg_profiles())
    if via and not direct:
        # Any other outbound goes through a pin slot of the route.
        route = route or next(iter(_pin_routes()), "")
        if route not in _pin_routes():
            die(f"--via '{via}' needs --route tun or tproxy with pin slots here, or an \"interface\" AmneziaWG outbound.")
    directory = env("RUNTIME_APPS_DIR")
    if not directory or not os.access(directory, os.W_OK | os.X_OK):
        denied(directory or "RUNTIME_APPS_DIR", "write to")
    try:
        # Readable by everyone: whoever runs apps reads the profiles.
        _spool_write(os.path.join(directory, f"{name}.json"), json.dumps({"route": route or "direct", "outbound": via or None}) + "\n", 0o644)
    except OSError:
        denied(directory, "write to")
    print(f"Added app profile: {name}")


def _apps_rm(name="", *_):
    if not name:
        usage("apps rm <name>")
    path = os.path.join(env("RUNTIME_APPS_DIR"), f"{name}.json")
    if not APP_NAME.fullmatch(name) or not os.path.exists(path):
        if any(p.get("name") == name for p in _per_app_profiles()):
            die(f"Profile '{name}' is declared in the NixOS configuration; remove it there.")
        die(f"No app profile added at runtime named '{name}'.")
    try:
        os.unlink(path)
    except OSError:
        denied(path, "remove")
    print(f"Removed app profile: {name}")


def _ensure_app_routing():
    require_enabled("PER_APP_ROUTING_ENABLED", "perAppRouting")


def _active_global_proxy(route=""):
    """The global unit up that carries the app's traffic already (TUN, TProxy; for zapret an
    AmneziaWG profile too): the per-app units refuse to start under it."""
    units = ["proxy-suite-tun", "proxy-suite-tproxy"]
    if route == "zapret":
        units += [_awg_service(profile) for profile in _awg_profiles()]
    return next((svc for svc in units if svc_active(f"{svc}.service")), "")


def _has_units(*args):
    return bool(re.search(".", systemctl(*args, capture=True)[1]))


def _slice_lock(slice_base):
    """This user's shared lock on the slice, from before its units start until the app exits:
    a run ending must not stop the marking under one whose scope is not registered yet. None if unavailable."""
    directory = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    try:
        fd = os.open(
            os.path.join(directory, f"proxy-suite-{slice_base}.lock"),
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
    except OSError:
        os.close(fd)
        return None
    return fd


def _cleanup_slice_if_idle(slice_base, anchor_unit, user_svc, lock=None):
    """Stops this user's marking once none of their apps runs in the slice (the shared backend
    stops by itself). Only the last holder of _slice_lock's lock may stop anything."""
    if lock is not None:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(lock)
            return
    try:
        _stop_slice_if_idle(slice_base, anchor_unit, user_svc)
    finally:
        if lock is not None:
            os.close(lock)


def _stop_slice_if_idle(slice_base, anchor_unit, user_svc):
    # Still the backstop for runs that were killed and never let go of the lock.
    if _has_units("--user", "list-units", "--type=scope", "--state=running", "--plain", "--no-legend", f"{slice_base}-*"):
        return
    systemctl("stop", user_svc)
    systemctl("--user", "stop", anchor_unit)


def _nss_resolver():
    """The daemon glibc hands this host's lookups to, which resolves them from its own cgroup:
    "nscd" (NixOS's default), "systemd-resolved" (nss-resolve, as Fedora and Arch set it up),
    or None."""
    if os.path.exists(env("NSCD_SOCKET", "/run/nscd/socket")):
        return "nscd"
    if os.path.exists(env("RESOLVED_VARLINK_SOCKET", "/run/systemd/resolve/io.systemd.Resolve")):
        try:
            with open(env("NSSWITCH_FILE", "/etc/nsswitch.conf"), encoding="utf-8", errors="replace") as f:
                text = f.read(65536)
        except OSError:
            text = ""
        for line in text.splitlines():
            words = line.split("#", 1)[0].split()
            if words and words[0] == "hosts:" and "resolve" in words[1:]:
                return "systemd-resolved"
    return None


def _warn_nscd(route, where=None):
    """An NSS daemon (_nss_resolver) resolves outside the wrapped app's route; a resolver the
    app asks itself goes through the route's DNS forwarder."""
    if daemon := _nss_resolver():
        print(
            f"warning: {daemon} answers this host's lookups from outside the wrapped app's cgroup, so "
            f"names resolve outside {where or f'route={route}'}. Apps that ask a resolver themselves (Go "
            "programs, a browser's own resolver or DNS-over-HTTPS) resolve through the route.",
            file=sys.stderr,
        )


def _wrap_slice(slice_base, profile, cmd, units=None, before=()):
    """Runs cmd in a user scope inside the route's slice, then stops what went idle.

    units: (anchor, this user's marking unit) when they are not named after the slice.
    before: units to have up first, in order, that the marking unit does not bring up.
    """
    uid = os.getuid()
    scope_unit = f"{slice_base}-{profile}-{os.getpid()}"
    anchor_unit, user_svc = units or (f"{slice_base}-anchor.service", f"{slice_base}-user@{uid}.service")
    # SIGTERM still cleans up, as it did behind bash's EXIT trap.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    lock = _slice_lock(slice_base)
    try:
        status = systemctl("--user", "start", anchor_unit)[0]
        for unit in before:
            status = status or systemctl("start", unit)[0]
        # A slice route's marking brings its backend up (Requires=): started alone first,
        # the backend would go again at once, needed by nothing (StopWhenUnneeded=).
        # Reloaded if up already (ExecReload is its start): its rules match the slice as it
        # was then, and one made anew since, under the same manager, would go unmarked.
        status = status or systemctl("reload-or-restart", user_svc)[0]
        if not status:
            status = _run_foreground(
                [
                    "systemd-run",
                    "--user",
                    "--scope",
                    "--quiet",
                    "--collect",
                    "--same-dir",
                    f"--slice={slice_base}",
                    f"--unit={scope_unit}",
                    *cmd,
                ]
            )
    finally:
        _cleanup_slice_if_idle(slice_base, anchor_unit, user_svc, lock)
    sys.exit(status)


def _via_outbounds():
    """What `apps run --via` takes: {tag: {...}}, the "interface" AmneziaWG outbounds, which
    the app's packets enter directly: declared ones, and those added at runtime."""
    outbounds = read_json_or(env("PER_APP_VIA_FILE"), {})
    if env("PER_APP_VIA_RUNTIME") == "1":
        try:
            names = os.listdir(_runtime_dir("outbound"))
        except OSError:
            names = []
        for name in names:
            if name.endswith(".iface"):
                outbounds.setdefault(name[: -len(".iface")], {"runtime": True})
    return outbounds


def _via_key(tag):
    """The units' instance for tag. In hex: a "-" in a tag would nest one slice in another's."""
    return "awg-" + tag.encode().hex()


# Routes that take any outbound through a pin slot, and the flag that says this host has them.
PIN_ROUTES = {"tun": "PER_APP_PIN_TUN", "tproxy": "PER_APP_PIN_TPROXY"}


def _pin_routes():
    return [route for route, flag in PIN_ROUTES.items() if env(flag) == "1"]


def _run_via(tag, label, cmd, route=""):
    """Runs cmd with all its traffic through tag, past the routing rules: into an "interface"
    AmneziaWG outbound's interface directly, with its DNS; else through a pin slot of per-app
    TUN or TProxy (route; TUN when both are there), whose selector sends it to tag. A global
    AmneziaWG profile is brought up apart for the apps (proxy-suite-awg-app@), as an
    "interface" outbound has it, unless it is up globally already.

    tag may say which it is, "awg:<profile>" or "outbound:<tag>"; a bare name that is both
    is refused. Neither a tag nor a profile name has a colon."""
    kind, name = tag.split(":", 1) if ":" in tag else ("", tag)
    if kind not in ("", "awg", "outbound") or not name:
        die(f"--via takes an outbound, awg:<profile> or outbound:<tag>, not '{tag}'.")
    label = name if label == tag else label
    profiles = _awg_profiles() if env("PER_APP_VIA_PROFILES") == "1" else []
    is_profile = kind != "outbound" and name in profiles
    if kind == "awg" and not is_profile:
        die(f"No global AmneziaWG profile '{name}' to run apps through. See: proxy-ctl awg")
    if not kind and is_profile and (name in _via_outbounds() or name in _outbound_tags()):
        die(f"'{name}' is both a global AmneziaWG profile and an outbound: say --via awg:{name} or --via outbound:{name}.")
    tag = name
    before = ()
    if not is_profile and tag in _via_outbounds():
        key = _via_key(tag)
        unit, global_units = f"proxy-suite-per-app-via@{key}.service", ("proxy-suite-tun",)
    elif is_profile:
        key = f"app-{tag.encode().hex()}"
        unit = f"proxy-suite-per-app-via@{key}.service"
        # Up globally, it carries the app already.
        global_units = ("proxy-suite-tun", _awg_service(tag))
        before = (f"proxy-suite-awg-app@{tag}.service",)
    else:
        routes = _pin_routes()
        route = route or next(iter(routes), "")
        if route not in routes:
            interfaces = ", ".join(sorted(_via_outbounds())) or "none"
            why = (
                f"no pin slots of per-app {route} here (perAppRouting.{route}.enable, the sing-box or hybrid backend)"
                if route
                else "this configuration has no pin slots: per-app TUN or TProxy, with the sing-box or hybrid backend"
            )
            die(f"Cannot run via '{tag}': {why}. \"interface\" AmneziaWG outbounds: {interfaces}.")
        tags = _outbound_tags()
        if tags and tag not in {*tags, *_outbound_groups(), *_mitm_tags(), "proxy", "direct", "block"}:
            die(f"Unknown outbound: {tag}. See: proxy-ctl proxy outbounds")
        if tag == MITM_TAG:
            # What it runs must trust the CA mitmproxy signs with.
            os.environ.update(_mitm_ca_env())
        key = f"{route}-{tag.encode().hex()}"
        unit = f"proxy-suite-per-app-via-{route}@{tag.encode().hex()}.service"
        global_units = ("proxy-suite-tun", "proxy-suite-tproxy")
    # A global mode takes the app past the per-app rules; run it as it is rather than refuse,
    # like the other per-app routes.
    active = next((u for u in global_units if svc_active(f"{u}.service")), "")
    if active:
        print(f"warning: {active}.service is active and carries the app already; running it without --via {tag}.", file=sys.stderr)
        _exec(list(cmd))
    _warn_nscd(route, f"--via {tag}")
    uid = os.getuid()
    # The via unit, which the marking unit cannot name; it goes after the last user's
    # marking (per-app-routing/via.nix), with the profile brought up for it.
    _wrap_slice(
        f"proxy-suite-per-app-via-{key}",
        label,
        list(cmd),
        (
            f"proxy-suite-per-app-via-anchor@{key}.service",
            f"proxy-suite-per-app-via-user@{uid}-{key}.service",
        ),
        before=(*before, unit),
    )


def cmd_apps(verb="list", *args):
    _ensure_app_routing()
    if verb == "list":
        profiles = _per_app_profiles()
        if not profiles:
            print("No perAppRouting profiles configured.")
            return
        print(f"  {'PROFILE':<24} {'ROUTE':<12} {'VIA':<16} SOURCE")
        for p in profiles:
            source = "runtime" if p.get("runtime") else "declared"
            print(f"  {_s(p.get('name')):<24} {_s(p.get('route')):<12} {_s(p.get('outbound') or '-'):<16} {source}")
    elif verb == "run":
        cmd_apps_run(*args)
    elif verb == "add":
        _apps_add(*args)
    elif verb in ("rm", "remove", "del"):
        _apps_rm(*args)
    else:
        usage(f"apps [list] | {APPS_RUN_USAGE} | {APPS_ADD_USAGE} | rm <name>")


APPS_RUN_USAGE = "run <profile> -- <cmd> [args] | run --via <outbound> [--route tun|tproxy] -- <cmd> [args]"


def cmd_apps_run(*args):
    profile, via, route = "", "", ""
    args = list(args)
    # --via <outbound> [--route tun|tproxy], before the command.
    while args[:1] in (["--via"], ["--route"]):
        if len(args) < 2 or not args[1]:
            usage(f"apps {APPS_RUN_USAGE}")
        if args[0] == "--via":
            via = args[1]
        else:
            route = args[1]
        del args[:2]
    if route and route not in PIN_ROUTES:
        die(f"--route is tun or tproxy, not '{route}'.")
    if not via:
        profile, args = (args[0], args[1:]) if args and not route else ("", args)
    cmd = args[1:] if args[:1] == ["--"] else args
    if not (profile or via) or not cmd:
        usage(f"apps {APPS_RUN_USAGE}")
    if via:
        _run_via(via, via, cmd, route)

    entry = next((p for p in _per_app_profiles() if p.get("name") == profile), None)
    if entry is None:
        die(f"Unknown perAppRouting profile: {profile}")
    route = _s(entry.get("route"))
    if entry.get("outbound"):
        _run_via(_s(entry["outbound"]), profile, cmd, route if route in PIN_ROUTES else "")

    if route == "direct":
        _exec(list(cmd))
    elif route == "proxychains":
        if env("PER_APP_ROUTING_PROXYCHAINS_ENABLED") != "1":
            die(f"Profile '{profile}' uses route=proxychains, but perAppRouting.proxychains.enable is false.")
        config = env("PROXYCHAINS_CONFIG")
        if not readable(config):
            die(f"Proxychains config is not readable: {config} (is proxy-suite-socks running?)")
        _exec(["proxychains4", *env("PROXYCHAINS_QUIET_ARG").split(), "-f", config, *cmd])
    elif route in SLICE_ROUTES:
        slice_base, enabled, option = SLICE_ROUTES[route]
        # The global mode already carries the app's traffic, and wrapPerApp launchers must
        # still start the app: run it as it is rather than refuse.
        global_svc = _active_global_proxy(route)
        if global_svc:
            print(f"warning: {global_svc}.service is active and carries the app already; running it without route={route}.", file=sys.stderr)
            _exec(list(cmd))
        if env(enabled) != "1":
            die(f"Profile '{profile}' uses route={route}, but {option} is false.")
        # zapret's route sends the app direct anyway: its lookups go the same way.
        if route != "zapret":
            _warn_nscd(route)
        _wrap_slice(slice_base, profile, list(cmd))
    else:
        die(f"Route backend '{route}' is not implemented.")


# --- mitm: mitmproxy ---------------------------------------------------------
#
# With the proxy it is the "mitm" outbound: what a rule, a pin, mitm.listener or
# mitm.interfaces sends there is read, comes back into the backend and leaves by the
# selector MITM_UPSTREAM_SELECTOR. Without, a proxy of its own on its listener.
# settings.json in its spool (MITM_SETTINGS_FILE), the mitm scope's: {upstream, web,
# saveFlows, requestLog, ignoreHosts}, over the options; root hands mitmproxy a copy as it starts, and
# the backend reads `upstream` as it does.

MITM_UNIT = "proxy-suite-mitm"
MITM_TAG = "mitm"
MITM_UPSTREAM_SELECTOR = "proxy-suite-mitm-upstream"
# The runtime routing rules `mitm hosts` and `mitm all` keep (proxy rules shows them too).
MITM_HOSTS_RULE = "mitm"
MITM_ALL_RULE = "mitm-all"
MITM_SETTINGS_MAX_BYTES = 1024 * 1024
MITM_USAGE = (
    "mitm [status|on|off|toggle|restart] | upstream [outbound] | hosts [add|rm <domain>...] | all [on|off]"
    " | ignore [add|rm <domain>...] | web [on|off] | flows [on|off] | requests [on|off|--addon|follow [--all] [--bodies]|bodies [on|off]]"
    " | ca [--path|--bundle|--android|--env]"
    " | listener | run -- <cmd> [args]"
    " | attach [--modify] -- <mitmdump|mitmproxy|mitmweb> [args] | attach --addon|--socket"
    " | addon [list|load <file.py> [--name <name>] [--set <option>=<value>]...|unload <name>]"
)
# What reads which variable: OpenSSL and what is built on it, Nix's own wrappers, curl,
# Python's requests, git, and Node, which takes it besides its own roots.
MITM_CA_BUNDLE_VARS = ("SSL_CERT_FILE", "NIX_SSL_CERT_FILE", "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE", "GIT_SSL_CAINFO")
MITM_CA_CERT_VARS = ("NODE_EXTRA_CA_CERTS",)
# Browsers keep their own trust: each gets a profile of its own that trusts the CA.
MITM_CHROMIUM = (
    "chromium", "chromium-browser", "ungoogled-chromium", "google-chrome", "google-chrome-stable", "chrome",
    "brave", "brave-browser", "vivaldi", "microsoft-edge", "microsoft-edge-stable",
)
MITM_FIREFOX = ("firefox", "firefox-esr", "firefox-beta", "firefox-devedition", "librewolf", "floorp", "zen", "zen-browser")
MITM_CA_NICKNAME = "proxy-suite mitm"


def _mitm_outbound():
    """Whether mitmproxy is the backend's "mitm" outbound (the proxy is on)."""
    return env("MITM_OUTBOUND") == "1"


def _mitm_tags():
    """The outbound the config templates add, which the backend's inventory does not list."""
    return [MITM_TAG] if _mitm_outbound() else []


def _mitm_require(outbound=False):
    require_enabled("MITM_ENABLED", "mitm")
    if outbound and not _mitm_outbound():
        die("This needs proxy.enable: without the proxy, mitmproxy dials by itself and reads what is pointed at its listener.")


def _mitm_env_list(name):
    try:
        value = json.loads(env(name) or "[]")
    except ValueError:
        return []
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _mitm_settings(writing=False):
    """What was changed without a rebuild: {} when nothing was, or it cannot be read."""
    path = env("MITM_SETTINGS_FILE")
    try:
        data = json.loads(read_shared_text(path, MITM_SETTINGS_MAX_BYTES))
    except FileNotFoundError:
        return {}
    except PermissionError:
        if writing:
            denied(path, "change")
        return {}
    except (OSError, ValueError):
        if writing:
            die(f"{path} is not valid; fix or remove it first.")
        return {}
    return data if isinstance(data, dict) else {}


def _mitm_edit(change):
    """change(settings) under the spool's lock, then saved."""
    path = env("MITM_SETTINGS_FILE")
    try:
        with _file_lock(path):
            settings = _mitm_settings(writing=True)
            change(settings)
            _spool_write(path, json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
    except OSError:
        denied(path, "write")


def _mitm_restart():
    """mitmproxy reads its settings as it starts."""
    if svc_active(MITM_UNIT):
        must("restart", MITM_UNIT)


def _mitm_flag(key, variable):
    """A switch as it stands: the setting, else the option."""
    value = _mitm_settings().get(key)
    return value if isinstance(value, bool) else env(variable) == "1"


def _mitm_upstream():
    """Where what mitmproxy read leaves: as chosen, else mitm.upstream."""
    chosen = _mitm_settings().get("upstream")
    return chosen if isinstance(chosen, str) and chosen else env("MITM_UPSTREAM", "proxy")


def _mitm_upstream_set(tag):
    known = {*_outbound_tags(), *_outbound_groups()}
    if tag == MITM_TAG or tag == "block" or tag.startswith("proxy-suite-"):
        die(f"Not somewhere to leave by: {tag}")
    if tag not in ("proxy", "direct"):
        if not known:
            die(f"Cannot check '{tag}' until the proxy has run. Start it, or choose proxy or direct.")
        if tag not in known:
            die(f"Unknown outbound or group: {tag} (or proxy, direct)")
    _mitm_edit(lambda settings: settings.__setitem__("upstream", tag))
    # The running backend is switched now; the setting is for its next start.
    status, _ = _clash("PUT", f"/proxies/{MITM_UPSTREAM_SELECTOR}", {"name": tag})
    if status in (200, 204):
        print(f"mitm leaves by {tag}.")
    elif status == 0:
        print(f"mitm leaves by {tag} once the proxy runs.")
    else:
        print(f"Saved, but the running proxy did not take {tag} (HTTP {status}); it will at its next start.", file=sys.stderr)


def _mitm_hosts(op="list", *domains):
    declared = _mitm_env_list("MITM_HOSTS")
    if op == "list" and not domains:
        rule = next((r for r in _runtime_rules() if r["name"] == MITM_HOSTS_RULE and r["target"] == MITM_TAG), None)
        added = rule["domains"] if rule and not rule["disabled"] else []
        for host in declared:
            print(f"  {host:<40} declared")
        for host in added:
            print(f"  {host:<40} runtime")
        if not declared and not added:
            print("No hosts are sent to mitm. Add one: proxy-ctl mitm hosts add <domain>")
        return
    if op not in ("add", "rm") or not domains:
        usage("mitm hosts [add|rm <domain>...]")
    for host in domains:
        if not RULE_DOMAIN.fullmatch(host.lower()):
            die(f"Not a domain: {host}")
    hosts = [h.lower() for h in domains]
    if op == "add":
        # Ahead of the other runtime rules, and of the configuration's.
        _rules_add(MITM_TAG, *hosts, "--name", MITM_HOSTS_RULE, "--priority", "0")
        return
    kept = [h for h in hosts if h in declared]
    if kept:
        die(f"Declared in mitm.hosts, not added here: {', '.join(kept)}")
    _rules_matches(MITM_HOSTS_RULE, "rm", *hosts)


def _mitm_all(verb="status"):
    on = any(r["name"] == MITM_ALL_RULE and not r["disabled"] for r in _runtime_rules())
    if verb == "status":
        print("on: what no routing rule decides goes through mitm" if on else "off")
    elif verb == "on":
        if on:
            print("Already on.")
            return
        # Last: whatever a rule sends somewhere keeps going there.
        _rules_add(MITM_TAG, "0.0.0.0/0", "::/0", "--name", MITM_ALL_RULE, "--priority", str(RULE_PRIORITY_LIMIT))
    elif verb == "off":
        if not on:
            print("Already off.")
            return

        def change(rules):
            rules.remove(_rule_find(rules, MITM_ALL_RULE))
            return "mitm reads only what is sent to it."

        _rules_edit(change)
    else:
        usage("mitm all [on|off]")


def _mitm_ignore(op="list", *domains):
    declared = _mitm_env_list("MITM_IGNORE_HOSTS")
    saved = _mitm_settings().get("ignoreHosts")
    saved = [h for h in saved if isinstance(h, str)] if isinstance(saved, list) else []
    if op == "list" and not domains:
        for host in declared:
            print(f"  {host:<40} declared")
        for host in saved:
            print(f"  {host:<40} runtime")
        if not declared and not saved:
            print("Nothing is passed on undecrypted.")
        return
    if op not in ("add", "rm") or not domains:
        usage("mitm ignore [add|rm <domain>...]")
    hosts = [h.lower() for h in domains]
    for host in hosts:
        if not RULE_DOMAIN.fullmatch(host):
            die(f"Not a domain: {host}")
    if op == "rm" and (kept := [h for h in hosts if h in declared and h not in saved]):
        die(f"Declared in mitm.ignoreHosts, not added here: {', '.join(kept)}")

    def change(settings):
        have = settings.get("ignoreHosts")
        have = [h for h in have if isinstance(h, str)] if isinstance(have, list) else []
        settings["ignoreHosts"] = [h for h in have if h not in hosts] + (hosts if op == "add" else [])

    _mitm_edit(change)
    _mitm_restart()
    print(f"{'Passed on undecrypted' if op == 'add' else 'Read again'}: {', '.join(hosts)}")


# Each switch's setting, and the verb that turns it.
MITM_SWITCHES = {"web": "web", "saveFlows": "flows", "requestLog": "requests", "requestBodies": "requests bodies"}


def _mitm_switch(key, variable, verb, shown):
    """on|off for a switch mitmproxy reads as it starts; shown() prints how it stands."""
    if verb in ("on", "off"):
        _mitm_edit(lambda settings: settings.__setitem__(key, verb == "on"))
        _mitm_restart()
    elif verb != "status":
        usage(f"mitm {MITM_SWITCHES[key]} [on|off]")
    shown(_mitm_flag(key, variable))


def _mitm_web_shown(on):
    if not on:
        print(f"mitmweb is off: mitmproxy logs a line for each request (proxy-ctl logs {MITM_UNIT}). Turn it on: proxy-ctl mitm web on")
        return
    path = env("MITM_WEB_PASSWORD_FILE")
    port = env("MITM_WEB_PORT", "18536")
    try:
        password = read_text(path).strip()
    except FileNotFoundError:
        print(f"http://127.0.0.1:{port}/ (its password is set when mitmproxy starts: proxy-ctl mitm on)")
        return
    except OSError:
        denied(path)
    print(f"http://127.0.0.1:{port}/?token={urllib.parse.quote(password, safe='')}")


def _mitm_flows_shown(on):
    path = env("MITM_FLOWS_FILE")
    print(f"Requests are kept in {path} (read them with: mitmproxy -r {path})" if on else "Requests are not kept.")


def _mitm_log_shown(on):
    path = env("MITM_REQUEST_LOG_FILE")
    print(f"Each request is a line of JSON in {path} (follow them with: proxy-ctl mitm requests follow | jq .)" if on else "Requests are not logged.")


def _mitm_bodies_shown(on):
    if not on:
        print("Bodies are not written.")
        return
    print(
        f"Each request is written whole, bodies included, to {env('MITM_REQUEST_FLOWS_FILE')}"
        " (for an addon of your own: proxy-ctl mitm requests follow --bodies | mitmdump -nr - -s addon.py)"
    )


# Often: a log that fills between two looks, made and rotated away, is not read at all.
MITM_LOG_POLL = 0.05


def _mitm_log_follow(*args, poll=MITM_LOG_POLL):
    """The request log's lines on stdout as they are written: from now, or with --all from its start.

    Whole lines alone, for `> file.jsonl` and `| jq`. With --bodies the flows instead
    (mitm.requestLog.bodies), byte for byte, for `mitmdump -nr - -s addon.py`: the addon
    rotates between two of them. Waits for a log not there yet, and starts again from the
    top of one truncated or made anew. Rotated twice while it read (maxSizeMiB), the one in
    between is <log>.1 by then: that is read first.
    """
    if len(set(args)) != len(args) or not set(args) <= {"--all", "--bodies"}:
        usage("mitm requests follow [--all] [--bodies]")
    bodies = "--bodies" in args
    if bodies:
        path = env("MITM_REQUEST_FLOWS_FILE")
        if not _mitm_flag("requestBodies", "MITM_REQUEST_BODIES"):
            print("Bodies are not written yet (proxy-ctl mitm requests bodies on); waiting for them.", file=sys.stderr)
    else:
        path = env("MITM_REQUEST_LOG_FILE")
        if not _mitm_flag("requestLog", "MITM_REQUEST_LOG"):
            print("Requests are not logged yet (proxy-ctl mitm requests on); waiting for them.", file=sys.stderr)

    def emit(data):
        """What of data is whole: with --bodies all of it, else its lines (the rest is kept)."""
        nonlocal partial
        if not bodies:
            *lines, partial = (partial + data).split(b"\n")
            data = b"".join(line + b"\n" for line in lines)
        if data:
            sys.stdout.buffer.write(data)
            sys.stdout.flush()

    from_end = "--all" not in args
    log, inode, partial = None, None, b""
    # The logs read to their end: a rotated one is not read again.
    finished = set()
    while True:
        if log is None:
            try:
                log = open(path, "rb")
            except FileNotFoundError:
                # All of a log made after this is new.
                from_end = False
                time.sleep(poll)
                continue
            except PermissionError:
                # The mitm scope's groups read it (mitm.nix), as they open mitmweb.
                denied(path)
            inode = os.fstat(log.fileno()).st_ino
            if from_end:
                log.seek(0, os.SEEK_END)
            # A log made anew after this is read whole.
            from_end = False
        chunk = log.read(65536)
        if chunk:
            emit(chunk)
            continue
        try:
            now = os.stat(path)
        except FileNotFoundError:
            now = None
        if now is not None and now.st_ino == inode:
            if now.st_size < log.tell():
                # Truncated: from its top again.
                log.close()
                log, partial = None, b""
                continue
            time.sleep(poll)
            continue
        # Replaced or removed, this one read to its end.
        log.close()
        log, partial = None, b""
        finished.add(inode)
        try:
            with open(path + ".1", "rb") as older:
                if os.fstat(older.fileno()).st_ino not in finished:
                    finished.add(os.fstat(older.fileno()).st_ino)
                    emit(older.read())
        except OSError:
            pass
        partial = b""


MITM_ATTACH_USAGE = "mitm attach [--modify] [--] <mitmdump|mitmproxy|mitmweb> [args] | attach --addon|--socket"
# The programs whose addons run on the flows: the client addon goes in right after the name.
MITM_ATTACH_PROGRAMS = ("mitmdump", "mitmproxy", "mitmweb")


def _mitm_attach(*args):
    """Runs a mitmdump, mitmproxy or mitmweb of the user's own attached to the service's
    mitmproxy (mitm.attach): with -n, the client addon and the socket put in after its name, so
    its own addons see the flows live; with --modify what they change is sent on."""
    path, addon = env("MITM_ATTACH_SOCKET"), env("MITM_ATTACH_ADDON")
    if not path:
        die("mitm.attach is off in this configuration.")
    if args == ("--addon",):
        print(addon)
        return
    if args == ("--socket",):
        print(path)
        return
    rest = list(args)
    modify = False
    while rest[:1] == ["--modify"]:
        modify = True
        rest.pop(0)
    if rest[:1] == ["--"]:
        rest.pop(0)
    at = next((i for i, word in enumerate(rest) if os.path.basename(word) in MITM_ATTACH_PROGRAMS), None)
    if at is None:
        usage(MITM_ATTACH_USAGE)
    if not svc_active(MITM_UNIT):
        print("mitmproxy is not running (proxy-ctl mitm on): attaching once it is.", file=sys.stderr)
    elif os.path.exists(path) and not os.access(path, os.R_OK | os.W_OK):
        # The request log's readers connect to it, as they open mitmweb (mitm.nix).
        denied(path, "attach to")
    inserted = ["-n", "-s", addon, "--set", f"attach_socket={path}"]
    if modify:
        inserted += ["--set", "attach_modify=true"]
    os.environ["PROXY_SUITE_MITM_ATTACH"] = path
    _exec(rest[: at + 1] + inserted + rest[at + 1 :])


MITM_ADDON_USAGE = "mitm addon [list] | addon load <file.py> [--name <name>] [--set <option>=<value>]... | addon unload <name>"
MITM_ADDON_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _mitm_addon_value(text):
    """An option's value as mitmproxy's config takes it: true/false, a number, else the text."""
    if text in ("true", "false"):
        return text == "true"
    if re.fullmatch(r"-?[0-9]+", text):
        return int(text)
    if re.fullmatch(r"-?[0-9]+\.[0-9]+", text):
        return float(text)
    return text


def _mitm_addons(quiet=False):
    """{name: options} of the addons loaded; quiet, {} where they cannot be read."""
    spool = env("MITM_ADDONS_DIR")
    try:
        names = sorted(n[: -len(".py")] for n in os.listdir(spool) if n.endswith(".py"))
    except FileNotFoundError:
        return {}
    except PermissionError:
        if quiet:
            return {}
        die(f"Cannot read {spool}: the addons mitmproxy runs are root's, unless mitm.addons.userControl gives them to the mitm scope.")
    loaded = {}
    for name in names:
        if not MITM_ADDON_NAME.fullmatch(name):
            continue
        # With mitm.addons.userControl the spool is the mitm scope's: read as read_shared_text.
        loaded[name] = _read_shared_json(os.path.join(spool, f"{name}.options.json"))
    return loaded


def _mitm_addon(op="list", *args):
    """Addons mitmproxy itself runs, as its own user, from the next start on: a copy root makes
    from the spool (mitm.nix). For your own addons on the live flows, `mitm attach` runs them as
    you."""
    spool = env("MITM_ADDONS_DIR")
    if op == "list" and not args:
        loaded = _mitm_addons()
        for name, options in loaded.items():
            shown = " ".join(f"{k}={json.dumps(v) if not isinstance(v, str) else v}" for k, v in options.items())
            print(f"  {name:<24} {shown}".rstrip())
        if not loaded:
            print("No addons are loaded. Load one: proxy-ctl mitm addon load addon.py (or run yours: proxy-ctl mitm attach)")
        return
    if op == "load" and args:
        source, rest = args[0], list(args[1:])
        name = os.path.basename(source).removesuffix(".py")
        options = {}
        while rest:
            flag = rest.pop(0)
            if flag == "--name" and rest:
                name = rest.pop(0)
            elif flag == "--set" and rest and "=" in rest[0]:
                key, value = rest.pop(0).split("=", 1)
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                    die(f"Not an option name: {key}")
                value = _mitm_addon_value(value)
                # Given again: a list, as mitmproxy's options that take several.
                if key in options:
                    have = options[key] if isinstance(options[key], list) else [str(options[key])]
                    value = have + [str(value)]
                options[key] = value
            else:
                usage(MITM_ADDON_USAGE)
        if not MITM_ADDON_NAME.fullmatch(name):
            die(f"Not an addon name (letters, digits, - and _): {name}")
        try:
            with open(source, encoding="utf-8") as f:
                text = f.read()
        except OSError as e:
            die(f"Cannot read {source}: {e.strerror}")
        try:
            _spool_write(os.path.join(spool, f"{name}.py"), text)
            options_path = os.path.join(spool, f"{name}.options.json")
            if options:
                _spool_write(options_path, json.dumps(options, indent=2, ensure_ascii=False) + "\n")
            elif os.path.lexists(options_path):
                os.unlink(options_path)
        except PermissionError:
            die(f"Cannot write {spool}: loading an addon into mitmproxy takes root, unless mitm.addons.userControl gives it to the mitm scope.")
        except OSError as e:
            die(f"Cannot write {spool}: {e.strerror}")
        _mitm_restart()
        print(f"Loaded {name}: mitmproxy runs it as its own user from now on (its flows broke off as it restarted).")
        print(f"It writes what it finds to $PROXY_SUITE_MITM_OUTPUT, {env('MITM_ADDONS_OUTPUT')}.")
        return
    if op == "unload" and len(args) == 1:
        name = args[0]
        if not MITM_ADDON_NAME.fullmatch(name) or name not in _mitm_addons():
            die(f"No addon {name} is loaded (proxy-ctl mitm addon list).")
        try:
            for suffix in (".py", ".options.json"):
                if os.path.lexists(os.path.join(spool, name + suffix)):
                    os.unlink(os.path.join(spool, name + suffix))
        except PermissionError:
            denied(spool, "change")
        _mitm_restart()
        print(f"Unloaded {name}.")
        return
    usage(MITM_ADDON_USAGE)


def _mitm_ca_env():
    """The variables that make a program trust the CA, {} with a warning when it is not there yet."""
    bundle, cert = env("MITM_CA_BUNDLE"), env("MITM_CA_FILE")
    if not (bundle and cert and os.path.isfile(bundle) and os.path.isfile(cert)):
        print("warning: mitmproxy's CA is not there yet (proxy-ctl mitm on); HTTPS through it will be refused.", file=sys.stderr)
        return {}
    return {**{name: bundle for name in MITM_CA_BUNDLE_VARS}, **{name: cert for name in MITM_CA_CERT_VARS}}


def _mitm_ca(*args):
    cert, bundle, android = env("MITM_CA_FILE"), env("MITM_CA_BUNDLE"), env("MITM_CA_ANDROID_DIR")
    flag = args[0] if args else ""
    if len(args) > 1 or flag not in ("", "--path", "--bundle", "--android", "--env"):
        usage("mitm ca [--path|--bundle|--android|--env]")
    if not os.path.isfile(cert):
        die("mitmproxy's CA is made when it first starts: proxy-ctl mitm on")
    if flag == "--path":
        print(cert)
    elif flag == "--bundle":
        print(bundle)
    elif flag == "--android":
        # Named as Android names a system CA.
        try:
            names = sorted(os.listdir(android))
        except OSError:
            names = []
        if not names:
            die(f"No Android copy in {android}; restart mitm.")
        print(os.path.join(android, names[0]))
    elif flag == "--env":
        for name, value in _mitm_ca_env().items():
            print(f"export {name}={shlex.quote(value)}")
    else:
        sys.stdout.write(read_text(cert))


def _mitm_listener_url():
    """mitm.listener as a proxy URL for this host's programs, or None when it is off."""
    host, port = env("MITM_LISTENER_HOST"), env("MITM_LISTENER_PORT")
    if not (host and port):
        return None
    login = ""
    if env("MITM_LISTENER_USER"):
        path = env("MITM_LISTENER_PASSWORD_FILE")
        try:
            password = read_text(path).split("\n")[0]
        except OSError:
            denied(path)
        login = f"{urllib.parse.quote(env('MITM_LISTENER_USER'), safe='')}:{urllib.parse.quote(password, safe='')}@"
    return f"http://{login}{'[' + host + ']' if ':' in host else host}:{port}"


def _mitm_listener():
    host, port, address = env("MITM_LISTENER_HOST"), env("MITM_LISTENER_PORT"), env("MITM_LISTENER_ADDRESS")
    if not (host and port):
        print("mitm.listener is off: traffic reaches mitm by rule (mitm hosts), by program (mitm run) or by interface.")
        return
    print(f"HTTP{' and SOCKS5' if _mitm_outbound() else ''} proxy, this host: {host}:{port}")
    if host == address:
        print("Other devices cannot reach it: set mitm.listener.address (\"0.0.0.0\" or a LAN address) and openFirewall.")
    else:
        print(f"Other devices: this host's address, port {port}; then open http://mitm.it there for the CA.")
    if env("MITM_LISTENER_USER"):
        print(f"Login: {env('MITM_LISTENER_USER')}, password in {env('MITM_LISTENER_PASSWORD_FILE')}")


def _mitm_profile_dir(name):
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    path = os.path.join(base, "proxy-suite", "mitm", name)
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def _mitm_browser(cmd, proxy):
    """cmd for a browser, in a profile of its own that trusts the CA and takes no QUIC; as it
    is for anything else. proxy: the listener to point it at, or None when a pin carries it."""
    name = os.path.basename(cmd[0])
    cert, spki = env("MITM_CA_FILE"), env("MITM_CA_SPKI_FILE")
    if name in MITM_CHROMIUM:
        try:
            key = read_text(spki).strip()
        except OSError:
            die("mitmproxy's CA is made when it first starts: proxy-ctl mitm on")
        return [
            cmd[0],
            f"--user-data-dir={_mitm_profile_dir(name)}",
            # Any chain with this key in it is accepted, in this profile only.
            f"--ignore-certificate-errors-spki-list={key}",
            "--disable-quic",
            "--no-first-run",
            *([f"--proxy-server={proxy}"] if proxy else ["--no-proxy-server"]),
            *cmd[1:],
        ]
    if name in MITM_FIREFOX:
        if not os.path.isfile(cert):
            die("mitmproxy's CA is made when it first starts: proxy-ctl mitm on")
        profile = _mitm_profile_dir(name)
        certutil = env("MITM_CERTUTIL", "certutil")
        store = f"sql:{profile}"
        if not os.path.exists(os.path.join(profile, "cert9.db")):
            _run([certutil, "-N", "--empty-password", "-d", store], quiet=True)
        # Again each time: the CA may have changed since.
        _run([certutil, "-D", "-n", MITM_CA_NICKNAME, "-d", store], quiet=True)
        if _run([certutil, "-A", "-n", MITM_CA_NICKNAME, "-t", "C,,", "-i", cert, "-d", store], quiet=True)[0]:
            die(f"Cannot add mitmproxy's CA to the profile in {profile} ({certutil}).")
        prefs = {"network.http.http3.enable": False, "network.proxy.type": 0}
        if proxy:
            parts = urllib.parse.urlsplit(proxy)
            prefs.update({
                "network.proxy.type": 1,
                "network.proxy.http": parts.hostname,
                "network.proxy.http_port": parts.port,
                "network.proxy.ssl": parts.hostname,
                "network.proxy.ssl_port": parts.port,
                "network.proxy.no_proxies_on": "",
                "network.proxy.allow_hijacking_localhost": True,
            })
        with open(os.path.join(profile, "user.js"), "w", encoding="utf-8") as f:
            for key, value in prefs.items():
                f.write(f"user_pref({json.dumps(key)}, {json.dumps(value)});\n")
        return [cmd[0], "--profile", profile, "--no-remote", *cmd[1:]]
    return list(cmd)


def _mitm_run(*args):
    cmd = list(args[1:] if args[:1] == ("--",) else args)
    if not cmd:
        usage("mitm run -- <cmd> [args]")
    os.environ.update(_mitm_ca_env())
    # A pin takes everything the program sends; under a global mode there is none to take it,
    # and the listener is what is left: for what follows the proxy variables, and browsers.
    pinned = _mitm_outbound() and env("PER_APP_ROUTING_ENABLED") == "1" and _pin_routes() and not _active_global_proxy()
    if pinned:
        _run_via(MITM_TAG, MITM_TAG, _mitm_browser(cmd, None))
        return
    proxy = _mitm_listener_url()
    if not proxy:
        die(
            "Nothing to run it through: mitm.listener is off, and there is no pin slot"
            " (perAppRouting with per-app TUN or TProxy) or a global mode is up."
        )
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        os.environ[name] = proxy
    for name in ("all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY"):
        os.environ.pop(name, None)
    if _mitm_outbound() and env("MITM_UDP") == "1":
        # The listener's SOCKS5, whose UDP mitmproxy reads too: for what takes it.
        socks = "socks5h://" + proxy.removeprefix("http://")
        os.environ["all_proxy"] = os.environ["ALL_PROXY"] = socks
    _exec(_mitm_browser(cmd, proxy))


BRIDGE_NF_CALL = "/proc/sys/net/bridge/bridge-nf-call-iptables"
SYS_CLASS_NET = "/sys/class/net"


def _bridge_netfilter_blocks(interface):
    """Whether interface is a bridge whose devices bridge netfilter keeps from the divert: on,
    it runs the divert before the IP stack, which drops the socket handed to them."""
    try:
        on = read_text(BRIDGE_NF_CALL).strip() == "1"
    except OSError:
        return False
    return on and os.path.isdir(os.path.join(SYS_CLASS_NET, interface, "bridge"))


def _mitm_status():
    if not svc_exists(MITM_UNIT):
        die("mitm is not enabled in this configuration.")
    for interface in _mitm_env_list("MITM_INTERFACES"):
        if _bridge_netfilter_blocks(interface):
            print(
                f"warning: {interface} is a bridge and net.bridge.bridge-nf-call-iptables is on: its devices get"
                ' no TCP or UDP through mitm. Set services.proxy-suite.proxy.tproxy.bridgeNetfilter = "off" (or'
                " sudo sysctl -w net.bridge.bridge-nf-call-iptables=0 net.bridge.bridge-nf-call-ip6tables=0).",
                file=sys.stderr,
            )
    status, _ = systemctl("is-active", MITM_UNIT)
    if _mitm_outbound():
        print(f"upstream {_mitm_upstream()}")
    if env("MITM_LISTENER_HOST"):
        print(f"listener {env('MITM_LISTENER_ADDRESS')}:{env('MITM_LISTENER_PORT')}")
    if _mitm_outbound():
        print(f"udp {'on' if env('MITM_UDP') == '1' else 'off'}")
    print(f"web {'on' if _mitm_flag('web', 'MITM_WEB') else 'off'}")
    if env("MITM_ATTACH_SOCKET"):
        print(f"attach {env('MITM_ATTACH_SOCKET')}")
    # is-active's code, as `tor status` gives it.
    if status:
        sys.exit(status)


def cmd_mitm(verb="status", *args):
    _mitm_require()
    if verb == "status" and not args:
        _mitm_status()
    elif verb in ("on", "off", "toggle", "restart") and not args:
        _toggle(MITM_UNIT, "mitm", verb)
    elif verb == "upstream" and len(args) <= 1:
        _mitm_require(outbound=True)
        if args:
            _mitm_upstream_set(args[0])
        else:
            print(_mitm_upstream())
    elif verb == "hosts":
        _mitm_require(outbound=True)
        _mitm_hosts(*args)
    elif verb == "all" and len(args) <= 1:
        _mitm_require(outbound=True)
        _mitm_all(*args)
    elif verb == "ignore":
        _mitm_ignore(*args)
    elif verb == "web" and len(args) <= 1:
        _mitm_switch("web", "MITM_WEB", args[0] if args else "status", _mitm_web_shown)
    elif verb == "flows" and len(args) <= 1:
        _mitm_switch("saveFlows", "MITM_SAVE_FLOWS", args[0] if args else "status", _mitm_flows_shown)
    elif verb == "requests" and args == ("--addon",):
        print(env("MITM_REQUEST_LOG_ADDON"))
    elif verb == "requests" and args[:1] == ("follow",):
        _mitm_log_follow(*args[1:])
    elif verb == "requests" and args[:1] == ("bodies",) and len(args) <= 2:
        _mitm_switch("requestBodies", "MITM_REQUEST_BODIES", args[1] if len(args) == 2 else "status", _mitm_bodies_shown)
    elif verb == "requests" and len(args) <= 1:
        _mitm_switch("requestLog", "MITM_REQUEST_LOG", args[0] if args else "status", _mitm_log_shown)
    elif verb == "ca":
        _mitm_ca(*args)
    elif verb == "listener" and not args:
        _mitm_listener()
    elif verb == "run":
        _mitm_run(*args)
    elif verb == "attach":
        _mitm_attach(*args)
    elif verb == "addon":
        _mitm_addon(*args)
    else:
        usage(MITM_USAGE)


# --- inbounds -----------------------------------------------------------------


def _inbound_links():
    """Links carry listener credentials, so the file is root/group-only."""
    path = env("INBOUNDS_LINKS_FILE")
    if not os.path.isfile(path):
        die("No share links available. Is proxy-suite-inbounds running, and is inbounds.shareLinks enabled?")
    if not readable(path):
        denied(path)
    return read_json(path)


def _inbound_server_json(tag):
    """The XRay inbound as the server runs it, secrets and all."""
    path = os.path.join(os.path.dirname(env("INBOUNDS_LINKS_FILE", f"{runtime_dir()}/proxy-suite-inbounds/links.json")), "config.json")
    if not os.path.isfile(path):
        die("No inbound config yet - is proxy-suite-inbounds running?")
    if not readable(path):
        denied(path)
    inbound = next((x for x in read_json(path).get("inbounds") or [] if x.get("tag") == tag), None)
    if inbound is None:
        die(f"Unknown inbound: {tag}")
    print(_json_text(inbound))


def _inbound_link_for(tag, user="", *_, field="link", variant=""):
    """variant "onion": the link to the listener through the onion service; any other: the
    listener's share variant of that name."""
    matches = [
        x
        for x in _inbound_links()
        if x.get("tag") == tag and (not user or x.get("user") == user) and (x.get("variant") or "") == variant
    ]
    if not matches:
        if variant == "onion":
            die(f"No onion link for {tag}: is it in tor.onionService.listeners, and has Tor written its address?")
        if variant:
            die(f"No share variant '{variant}' for {tag}: see its shareVariants, or `proxy-ctl inbounds list`.")
        die(f"Unknown inbound, or no share link for it: {tag}")
    if len(matches) > 1:
        sys.stdout.flush()
        print(f"Multiple users match '{tag}'; specify one of:", file=sys.stderr)
        for x in matches:
            print(f"  {_s(x.get('user'))}", file=sys.stderr)
        sys.exit(1)
    entry = matches[0]
    if field == "link":
        if not entry.get("link"):
            # shadowtls: no link format of its own, only the subscriptions' configs.
            die(f"No share link for {tag}: its clients take the sing-box or Clash subscription, or --json.")
        return _s(entry.get("link"))
    if field == "outbound" and entry.get("outbound") is not None and entry.get("hops"):
        # The outbound and the hops it goes through (shadowtls): sing-box takes them all.
        return [entry["outbound"], *entry["hops"]]
    if entry.get(field) is not None:
        return entry[field]
    if field == "config":
        die(f"No client config for {tag}: only AmneziaWG listeners have one - use the link.")
    if entry.get("type") == "amneziawg":
        die(f"No client JSON for {tag}: AmneziaWG clients take a config - use --config.")
    die(f"No client JSON for {tag}: proxy-suite cannot parse its link.")


def _human_bytes(b):
    if b >= 1073741824:
        return f"{b / 1073741824:.1f} GiB"
    if b >= 1048576:
        return f"{b / 1048576:.1f} MiB"
    if b >= 1024:
        return f"{b / 1024:.0f} KiB"
    return f"{b:g} B"


def _today():
    return datetime.date.today()


STATS_KINDS = ("user", "inbound", "outbound")


def _inbound_stats(*args):
    """Traffic over the last `days` days by user, inbound or outbound, newest first, then totals."""
    days, kind, rest = "7", "user", list(args)
    if "--by" in rest:
        i = rest.index("--by")
        kind = rest[i + 1] if i + 1 < len(rest) else ""
        del rest[i : i + 2]
    if rest:
        days = rest.pop(0)
    if rest or kind not in STATS_KINDS or not re.fullmatch(r"[1-9][0-9]*", days):
        usage("inbounds stats [days] [--by user|inbound|outbound]")
    path = env("INBOUNDS_STATS_FILE", f"{state_dir()}/inbound-stats.json")
    # Collect what XRay counted since the last run first; root and userControl
    # members may, anyone else reads what the timer last wrote.
    systemctl("--no-ask-password", "start", "proxy-suite-inbound-stats.service", quiet=True)
    if not os.path.exists(path):
        die("No traffic recorded yet - the collector runs every 5 minutes.")
    if not readable(path):
        denied(path)
    stats = read_json(path)
    since = (_today() - datetime.timedelta(days=int(days) - 1)).isoformat()
    print(f"Traffic through the inbounds since {since}, by {kind}:")

    records = [
        (day, name, (c or {}).get("down") or 0, (c or {}).get("up") or 0)
        for day, kinds in (stats.get("days") or {}).items()
        if day >= since
        for name, c in ((kinds or {}).get(kind) or {}).items()
    ]
    if not records:
        print("  (nothing recorded)")
        return
    row = "  {:<12} {:<20} {:>10} {:>10}"
    print(row.format("DAY", kind.upper(), "DOWN", "UP"))
    # Newest day first, names in order within a day.
    for day, name, down, up in sorted(sorted(records, key=lambda r: r[1]), key=lambda r: r[0], reverse=True):
        print(row.format(day, name, _human_bytes(down), _human_bytes(up)))
    totals = {}
    for _, name, down, up in records:
        d, u = totals.get(name, (0, 0))
        totals[name] = (d + down, u + up)
    total = "  {:<33} {:>10} {:>10}"
    print()
    print(total.format("TOTAL", "DOWN", "UP"))
    for name, (down, up) in sorted(totals.items()):
        print(total.format(name, _human_bytes(down), _human_bytes(up)))


AWG_ONLINE_SECONDS = 180
# How old the collector's reading of who is online may be: two of its timer's runs.
ONLINE_READING_SECONDS = 600


def _inbound_presence():
    """(user -> (state, addresses), links readable): "online", "seen <time>" or "never seen".

    Who is online and from where is as private as the traffic stats, so it takes the
    same read access; dies without it, or when the stats API is silent. Who cannot reach the
    API (it may reset the counters) gets the collector's last reading, refreshed first.
    """
    stats_path = env("INBOUNDS_STATS_FILE", f"{state_dir()}/inbound-stats.json")
    if os.path.exists(stats_path) and not readable(stats_path):
        denied(stats_path)
    api = env("INBOUNDS_API", f"unix://{runtime_dir()}/proxy-suite-inbounds/api/stats.sock")
    # Users nobody has seen yet, when the links say who exists.
    path = env("INBOUNDS_LINKS_FILE")
    links = read_json(path) if readable(path) else []
    known = {_s(x.get("user")) for x in links if x.get("user")}
    sock = api.removeprefix("unix://")
    try:
        os.stat(sock)
        reachable = os.access(sock, os.W_OK)
    except FileNotFoundError:
        die("The inbounds' stats API is not answering - is proxy-suite-inbounds running?")
    except OSError:
        reachable = False  # its directory is the daemon's alone
    if reachable:
        status, out = _run(
            [env("INBOUNDS_XRAY", "xray"), "api", "statsonlineiplist", f"--server={api}", "-all"],
            capture=True,
            quiet=True,
        )
        if status != 0:
            die("The inbounds' stats API is not answering - is proxy-suite-inbounds running?")
        try:
            users = json.loads(out or "{}").get("users") or []
        except (ValueError, AttributeError):
            die("Unexpected answer from the inbounds' stats API.")
        # AmneziaWG peers are only known by their last handshake, which the collector reads;
        # the XRay API already told who else is online now.
        if any(x.get("type") == "amneziawg" for x in links):
            systemctl("--no-ask-password", "start", "proxy-suite-inbound-stats.service", quiet=True)
        stats = read_json(stats_path) if readable(stats_path) else {}
    else:
        systemctl("--no-ask-password", "start", "proxy-suite-inbound-stats.service", quiet=True)
        stats = read_json(stats_path) if readable(stats_path) else {}
        # The collector writes only when the API answered: an old reading means it did not.
        at = stats.get("at") or 0
        if "online" not in stats or time.time() - at > ONLINE_READING_SECONDS:
            die("The inbounds' stats API is not answering - is proxy-suite-inbounds running?")
        users = stats.get("online") or []
        if time.time() - at > 60:
            print(f"Online as of {datetime.datetime.fromtimestamp(at):%H:%M}, the collector's last reading.", file=sys.stderr)
    try:
        online = {_s(u.get("email")): u.get("ips") or [] for u in users}
    except (TypeError, AttributeError):
        die("Unexpected answer from the inbounds' stats API.")
    seen = stats.get("seen") or {}
    now = time.time()
    for user, peer in (stats.get("awgPeers") or {}).items():
        handshake = (peer or {}).get("handshake") or 0
        endpoint = _s((peer or {}).get("endpoint") or "")
        # A live peer handshakes every two minutes.
        if handshake and now - handshake < AWG_ONLINE_SECONDS and endpoint:
            online.setdefault(_s(user), []).append({"ip": endpoint.rsplit(":", 1)[0].strip("[]")})

    def when(ts):
        return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")

    presence = {}
    for user in sorted(set(online) | set(seen) | known):
        ips = online.get(user)
        if ips:
            presence[user] = ("online", ", ".join(_s(i.get("ip")) for i in ips))
        elif user in seen:
            presence[user] = (f"seen {when(seen[user])}", "")
        else:
            presence[user] = ("never seen", "")
    return presence, not path or readable(path)


def _inbound_online():
    """Users connected right now with their addresses, then when the others were last seen."""
    row = "  {:<20} {:<24} {}"
    presence, links_read = _inbound_presence()
    print(row.format("USER", "STATE", "ADDRESSES"))
    for user, (state, addresses) in presence.items():
        print(row.format(user, state, addresses))
    sys.stdout.flush()
    print(
        "A user counts as online while a connection is open, or for AmneziaWG within three minutes "
        "of a handshake. Behind a web server that needs the listener's transport.trustedXForwardedFor, "
        "or everyone reads as never seen.",
        file=sys.stderr,
    )
    if not links_read:
        print(f"Users never seen are left out: the share links name them - {ask_group()}.", file=sys.stderr)


def _inbound_subscriptions(*args):
    """Without a user: user names only, since each URL is its user's secret."""
    user = ""
    qr = False
    for arg in args:
        if arg == "--qr":
            qr = True
        else:
            user = arg
    path = env("INBOUNDS_SUBS_FILE", f"{runtime_dir()}/proxy-suite-inbounds/subscriptions.json")
    base = env("INBOUNDS_SUB_BASE_URL")
    if not os.path.isfile(path) and _manager_enabled():
        # Served by the manager only (no static files): its API knows the tokens.
        rows = [r for r in _manager("GET", "/users") if r.get("subscription")]
        subs = [{"user": r["name"], "token": r["subscription"]["token"]} for r in rows]
        path = ""
    elif not os.path.isfile(path):
        die("No subscriptions available. Is proxy-suite-inbounds running, and is inbounds.subscriptions enabled?")
    elif not readable(path):
        denied(path)
    else:
        subs = read_json(path)
    if not user:
        if qr:
            usage("inbounds sub <user> --qr")
        for s in subs:
            print(f"  {_s(s.get('user'))}")
        sys.stdout.flush()
        print("Show one with: proxy-ctl inbounds sub <user> [--qr]", file=sys.stderr)
        return
    token = next((s.get("token") for s in subs if s.get("user") == user), None)
    if not token:
        die(f"No subscription for user: {user}")
    if base:
        _emit(f"{base.removesuffix('/')}/{_s(token)}", qr)
    else:
        if qr:
            die("A QR code needs inbounds.subscriptions.baseUrl.")
        # The manager's: the token, which its socket serves at any path ending in it.
        print(f"{path.removesuffix('.json')}/{_s(token)}" if path else _s(token))
        sys.stdout.flush()
        print("Set inbounds.subscriptions.baseUrl to get a URL instead of a path.", file=sys.stderr)


# --- runtime inbound users and listeners ---------------------------------------
#
# inbounds.runtime: users/<name>.json and listeners/<tag>.json in a spool the "inbounds" scope
# may write. scripts/inbound_runtime.py checks and writes them, with what the spec allows;
# the reload unit restarts the inbounds, which merge them in when they start.

def _inbound_runtime(*args, stdin=None, quiet=False, listing=False):
    """scripts/inbound_runtime.py with the spec: its output, or its complaint as ours.

    listing: a read, which works without inbounds.runtime (the declared users and listeners).
    """
    if not (listing and env("INBOUNDS_ENABLED") == "1") and env("INBOUNDS_RUNTIME_ENABLED") != "1":
        die("Runtime inbound users and listeners are not enabled in this configuration (inbounds.runtime.enable).")
    argv = [sys.executable, env("INBOUNDS_RUNTIME_TOOL"), "--spec", env("INBOUNDS_SPEC_FILE"), "--xray", env("INBOUNDS_XRAY", "xray"), *args]
    try:
        p = subprocess.run(argv, input=stdin, capture_output=True, text=True)
    except OSError as e:
        die(f"Cannot run {argv[1]}: {e}")
    if p.returncode and not quiet:
        message = p.stderr.strip() or f"{argv[1]} exited with {p.returncode}"
        die(f"{message} - {ask_group()}." if p.returncode == 77 else message)
    if not quiet and p.stderr:
        sys.stderr.write(p.stderr)
    return p.returncode, p.stdout


def _inbound_runtime_rows(kind):
    """Users or listeners, declared and runtime, as the tool lists them; [] when it cannot."""
    if env("INBOUNDS_ENABLED") != "1":
        return []
    status, out = _inbound_runtime(kind, "--json", quiet=True, listing=True)
    try:
        rows = json.loads(out) if not status else []
    except ValueError:
        rows = []
    return rows if isinstance(rows, list) else []


def _inbound_runtime_names(kind, source=""):
    key = "name" if kind == "users" else "tag"
    return {_s(r[key]): _s(r.get("source") or "") for r in _inbound_runtime_rows(kind) if not source or r.get("source") == source}


def _inbound_runtime_change(*args, stdin=None):
    """A change to the spool, then the reload that applies it, then what it left out."""
    _, out = _inbound_runtime(*args, stdin=stdin)
    sys.stdout.write(out)
    _inbound_runtime_apply()


def _inbound_bindings_set(user=None, tag=None, wanted=()):
    """One user on exactly these listeners, or one listener with exactly these users: the binds
    and unbinds between what is and what is wanted, then one reload, so connections drop once."""
    rows = _inbound_runtime_rows("users")
    if user is not None:
        row = next((r for r in rows if _s(r.get("name")) == user), None)
        if row is None:
            die(f"Unknown user: {user}")
        now = {(user, _s(t)) for t in row.get("listeners") or []}
        want = {(user, t) for t in wanted}
    else:
        now = {(_s(r.get("name")), tag) for r in rows if tag in (r.get("listeners") or [])}
        want = {(u, tag) for u in wanted}
    changes = [("unbind", *pair) for pair in sorted(now - want)] + [("bind", *pair) for pair in sorted(want - now)]
    if not changes:
        print("Nothing to change.")
        return
    applied = False
    try:
        for verb, u, t in changes:
            sys.stdout.write(_inbound_runtime(verb, u, t)[1])
            applied = True
    finally:
        # One that failed stops the rest; those before it are saved, and applied here.
        if applied:
            _inbound_runtime_apply()


def _inbound_runtime_apply():
    if systemctl("start", "proxy-suite-inbounds-reload.service")[0]:
        die("Saved, but applying it failed - see: proxy-ctl logs proxy-suite-inbounds-reload")
    p = subprocess.run(
        [sys.executable, env("INBOUNDS_RUNTIME_TOOL"), "--spec", env("INBOUNDS_SPEC_FILE"), "check"],
        capture_output=True,
        text=True,
    )
    for line in lines(p.stderr):
        print(f"warning: {line}", file=sys.stderr)


# --- the inbound manager --------------------------------------------------------
#
# inbounds.manager: a daemon with an HTTP+JSON API on a Unix socket (scripts/inbound_manager.py),
# which bots use too. `inbounds users show|set|unset|enable|disable|reset|extend`, bans, export
# and import go to it; with it on, adding and removing users do as well, so a user's policy
# comes and goes with them.

MANAGER_TIMEOUT = 120
# The CLI's names for the policy's fields, as `users set` takes them and `users unset` names them.
POLICY_FLAGS = {
    "--expires": "expiresAt",
    "--on-hold": "expiresAfter",
    "--traffic": "trafficLimit",
    "--period": "trafficPeriod",
    "--ips": "ipLimit",
    "--speed": "speedLimit",
}
POLICY_NAMES = {
    "expires": "expiresAt",
    "hold": "expiresAfter",
    "traffic": "trafficLimit",
    "period": "trafficPeriod",
    "ips": "ipLimit",
    "speed": "speedLimit",
    "meta": "meta",
    "enabled": "enabled",
}


def _manager_enabled():
    return bool(env("INBOUNDS_MANAGER_SOCKET"))


def _manager(method, path, body=None):
    """One call to the manager's API: its JSON, or its complaint as ours."""
    socket_path = env("INBOUNDS_MANAGER_SOCKET")
    if not socket_path:
        die("The inbound manager is not enabled in this configuration (inbounds.manager.enable).")
    conn = _UnixHTTPConnection(socket_path, MANAGER_TIMEOUT)
    try:
        conn.request(method, "/api/v1" + path, body=None if body is None else json.dumps(body),
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        status, raw = response.status, response.read()
    except PermissionError:
        die(f"Cannot use the inbound manager ({socket_path}): permission denied - {ask_group()}.", 77)
    except (FileNotFoundError, ConnectionRefusedError):
        die("The inbound manager is not running - see: proxy-ctl logs proxy-suite-inbounds-manager")
    except (OSError, http.client.HTTPException) as e:
        die(f"Cannot reach the inbound manager: {e}")
    finally:
        conn.close()
    try:
        value = json.loads(raw) if raw else None
    except ValueError:
        value = None
    if status >= 400:
        error = value.get("error") if isinstance(value, dict) else None
        die(error or f"The inbound manager answered {status}.")
    return value


def _when(ts):
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "-"


def _rate(bits):
    if not bits:
        return "-"
    for unit, size in (("Gbit/s", 1e9), ("Mbit/s", 1e6), ("kbit/s", 1e3)):
        if bits >= size:
            return f"{bits / size:g} {unit}"
    return f"{bits} bit/s"


def _user_status(row):
    if not row.get("active"):
        return "off: " + ",".join(row.get("reasons") or [])
    return "on hold" if row.get("onHold") else "active"


def _user_expiry(row):
    if row.get("onHold"):
        return f"+{_span((row.get('policy') or {}).get('expiresAfter'))} on 1st use"
    return _when(row.get("expiresAt"))


def _span(seconds):
    for unit, size in (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60)):
        if seconds and seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def _user_traffic(row):
    traffic = row.get("traffic") or {}
    used = _human_bytes(traffic.get("used") or 0)
    return f"{used} / {_human_bytes(traffic['limit'])}" if traffic.get("limit") else used


def _manager_users_table(rows):
    line = "  {:<20} {:<18} {:<24} {:<17} {}"
    print(line.format("USER", "STATUS", "TRAFFIC", "EXPIRES", "LISTENERS").rstrip())
    for row in rows:
        print(line.format(_s(row["name"]), _user_status(row), _user_traffic(row), _user_expiry(row),
                          ",".join(row.get("listeners") or []) or "-").rstrip())
        for problem in row.get("problems") or []:
            print(f"    ! {problem}")


def _manager_user_show(row):
    policy = row.get("policy") or {}
    traffic = row.get("traffic") or {}
    speed = policy.get("speedLimit") or {}
    out = [
        f"{row['name']} ({row.get('source')}): {_user_status(row)}",
        f"  listeners  {', '.join(row.get('listeners') or []) or '-'}",
        f"  expires    {_user_expiry(row)}",
        f"  traffic    {_user_traffic(row)} (down {_human_bytes(traffic.get('down') or 0)}, up {_human_bytes(traffic.get('up') or 0)})"
        + (f", renews {policy['trafficPeriod']} at {_when(traffic.get('periodEnd'))}" if traffic.get("periodEnd") else ""),
        f"  since      {_when(traffic.get('periodStart'))}",
        f"  addresses  {policy.get('ipLimit') or 'any number'} at once; online: {', '.join(row['online']['ips']) or '-'}",
        f"  speed      down {_rate(speed.get('down'))}, up {_rate(speed.get('up'))}",
    ]
    if row.get("subscription") and row["subscription"].get("url"):
        out.append(f"  sub        {row['subscription']['url']}")
    for key, value in sorted((policy.get("meta") or {}).items()):
        out.append(f"  meta.{key} = {value}")
    overridden = sorted(set(row.get("stored") or {}) & set(row.get("declared") or {}))
    if overridden:
        out.append(f"  (set at runtime over the config: {', '.join(overridden)})")
    for problem in row.get("problems") or []:
        out.append(f"  ! {problem}")
    print("\n".join(out))


def _policy_args(args):
    """Policy fields from `users set`'s flags; the arguments that are none of them."""
    fields, rest, i = {}, [], 0
    args = list(args)
    while i < len(args):
        arg = args[i]
        flag, has_value, value = arg.partition("=")
        if flag in POLICY_FLAGS or flag == "--meta":
            if not has_value:
                if i + 1 >= len(args):
                    usage(f"inbounds users set <name> {flag} <value>")
                value = args[i + 1]
                i += 1
            if flag == "--meta":
                key, sep, item = value.partition("=")
                if not sep:
                    usage("inbounds users set <name> --meta <key>=<value>")
                fields.setdefault("meta", {})[key] = item
            else:
                fields[POLICY_FLAGS[flag]] = value
        elif arg in ("--enable", "--disable"):
            fields["enabled"] = arg == "--enable"
        else:
            rest.append(arg)
        i += 1
    return fields, rest


def _manager_users(verb, args):
    """`inbounds users ...` with the manager on. False: not one of its verbs."""
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]

    def show(row):
        print(_json_text(row)) if as_json else _manager_user_show(row)

    if verb in ("list", "--json"):
        rows = _manager("GET", "/users")
        print(_json_text(rows)) if as_json or verb == "--json" else _manager_users_table(rows)
    elif verb == "show" and len(args) == 1:
        show(_manager("GET", f"/users/{urllib.parse.quote(args[0], safe='')}"))
    elif verb == "add" and args:
        fields, rest = _policy_args(args[1:])
        listeners, order, i = [], None, 0
        while i < len(rest):
            if rest[i] in ("--listener", "--order") and i + 1 < len(rest):
                if rest[i] == "--listener":
                    listeners.append(rest[i + 1])
                else:
                    order = int(rest[i + 1]) if rest[i + 1].isdigit() else die(f"Not an order: {rest[i + 1]}")
                i += 2
            else:
                usage("inbounds users add <name> [--order N] [--listener <tag>]... [policy flags: see users set]")
        body = {"name": args[0], "listeners": listeners, "policy": fields}
        if order is not None:
            body["order"] = order
        show(_manager("POST", "/users", body))
    elif verb == "rm" and len(args) == 1:
        print(_manager("DELETE", f"/users/{urllib.parse.quote(args[0], safe='')}").get("message", ""))
    elif verb == "set" and args:
        fields, rest = _policy_args(args[1:])
        if rest or not fields:
            usage("inbounds users set <name> [--expires T] [--traffic SIZE] [--period daily|weekly|monthly|none]"
                  " [--ips N] [--speed RATE[/RATE]] [--enable|--disable] [--meta k=v]...")
        show(_manager("PATCH", f"/users/{urllib.parse.quote(args[0], safe='')}", fields))
    elif verb == "unset" and len(args) >= 2:
        unknown = [a for a in args[1:] if a not in POLICY_NAMES]
        if unknown:
            usage(f"inbounds users unset <name> <{'|'.join(POLICY_NAMES)}>...")
        show(_manager("PATCH", f"/users/{urllib.parse.quote(args[0], safe='')}", {"unset": [POLICY_NAMES[a] for a in args[1:]]}))
    elif verb in ("enable", "disable") and len(args) == 1:
        show(_manager("POST", f"/users/{urllib.parse.quote(args[0], safe='')}/{verb}"))
    elif verb == "reset" and len(args) == 1:
        show(_manager("POST", f"/users/{urllib.parse.quote(args[0], safe='')}/reset-traffic"))
    elif verb == "extend" and len([a for a in args if a != "--reset"]) in (2, 3):
        reset = "--reset" in args
        rest = [a for a in args if a != "--reset"]
        if len(rest) == 2:
            body = {"by": rest[1]}
        elif rest[1] == "--until":
            body = {"until": rest[2]}
        else:
            usage("inbounds users extend <name> <30d | --until <time>> [--reset]")
        if reset:
            body["resetTraffic"] = True
        show(_manager("POST", f"/users/{urllib.parse.quote(rest[0], safe='')}/extend", body))
    elif verb == "rotate-sub" and len(args) == 1:
        show(_manager("POST", f"/users/{urllib.parse.quote(args[0], safe='')}/rotate-subscription"))
    else:
        return False
    return True


def _inbound_bans(*args):
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    if args[:1] == ["rm"] and len(args) == 2:
        result = _manager("DELETE", f"/bans/{urllib.parse.quote(args[1], safe='')}")
        print(f"{result['ip']}: {result['lifted']} ban(s) lifted")
        return
    if args:
        usage("inbounds bans [--json] | bans rm <address>")
    bans = _manager("GET", "/bans")
    if as_json:
        print(_json_text(bans))
        return
    if not bans:
        print("No address is banned.")
        return
    print("  {:<40} {:<6} {}".format("ADDRESS", "PORT", "LEFT"))
    for ban in bans:
        print("  {:<40} {:<6} {}".format(ban["ip"], ban["port"], f"{ban['expires']}s" if ban.get("expires") is not None else "-"))


def _inbound_export(*args):
    """The users, their policies, keys and traffic, as JSON: to a file (0600) or stdout."""
    rest = [a for a in args if a != "--no-stats"]
    if len(rest) > 1:
        usage("inbounds export [file] [--no-stats]")
    bundle = _manager("GET", "/export" + ("?stats=0" if "--no-stats" in args else ""))
    text = json.dumps(bundle, indent=2) + "\n"
    if not rest or rest[0] == "-":
        sys.stdout.write(text)
        return
    fd = os.open(rest[0], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        # A file that was there keeps its mode through O_CREAT: this one holds every secret.
        os.fchmod(f.fileno(), 0o600)
        f.write(text)
    users = len(((bundle.get("runtime") or {}).get("users") or {}))
    print(f"Exported {users} runtime user(s), {len(bundle.get('policies') or {})} policies to {rest[0]} - it holds their secrets.")


def _inbound_import(*args):
    rest = [a for a in args if a != "--replace"]
    if len(rest) != 1:
        usage("inbounds import <file|-> [--replace]")
    try:
        text = sys.stdin.read() if rest[0] == "-" else open(rest[0], encoding="utf-8").read()
        bundle = json.loads(text)
    except (OSError, ValueError) as e:
        die(f"Cannot read {rest[0]}: {e}")
    report = _manager("POST", "/import", {"bundle": bundle, "replace": "--replace" in args})
    for key in ("users", "listeners", "policies", "amneziaWg", "salamander", "keys"):
        if report.get(key):
            print(f"{key}: {', '.join(report[key])}")
    if report.get("subscriptionKey"):
        print("subscriptionKey: taken; the subscription URLs are the exported server's")
    for line in report.get("skipped") or []:
        print(f"skipped: {line}")
    for line in report.get("applied") or []:
        print(f"applied: {line}")


def _inbound_events(*args):
    limit = args[0] if args and args[0].isdigit() else "50"
    events = _manager("GET", f"/events?limit={limit}")
    if "--json" in args:
        print(_json_text(events))
        return
    for event in events:
        print(f"{_when(event['at'])}  {event['event']:<15} {event.get('user') or '-':<20} {json.dumps(event.get('data') or {}, sort_keys=True)}")


def _inbound_users(verb="list", *args):
    if _manager_enabled() and _manager_users(verb, list(args)):
        return
    if verb in ("show", "set", "unset", "enable", "disable", "reset", "extend", "rotate-sub"):
        die("Policies need the inbound manager (inbounds.manager.enable).")
    if verb in ("list", "--json"):
        sys.stdout.write(_inbound_runtime("users", *(["--json"] if "--json" in (verb, *args) else []), listing=True)[1])
    elif verb == "add" and args:
        _inbound_runtime_change("users", "add", *args)
    elif verb == "rm" and len(args) == 1:
        _inbound_runtime_change("users", "rm", *args)
    elif verb == "order" and len(args) == 2:
        _inbound_runtime_change("users", "order", *args)
    elif verb == "listeners" and args:
        _inbound_bindings_set(user=args[0], wanted=args[1:])
    elif verb == "on" and args:
        _inbound_bindings_set(tag=args[0], wanted=args[1:])
    else:
        usage(
            "inbounds users [list] [--json] | show <name> | add <name> [--order N] [--listener <tag>]... | rm <name>"
            " | order <name> <N> | listeners <name> [tag...] | on <tag> [user...]"
            " | set <name> [policy flags] | unset <name> <field>... | enable|disable|reset <name>"
            " | extend <name> <30d>|--until <time> | rotate-sub <name>"
        )


def cmd_inbounds(verb="list", *args):
    require_enabled("INBOUNDS_ENABLED", "inbounds")
    if verb == "users":
        _inbound_users(*args)
        return
    if verb in ("bind", "unbind"):
        if len(args) != 2:
            usage(f"inbounds {verb} <user> <tag>")
        _inbound_runtime_change(verb, *args)
        return
    if verb == "add":
        if "--help" in args or "-h" in args:
            sys.stdout.write(_inbound_runtime("add", "--help")[1])
            return
        if len(args) < 2:
            usage("inbounds add <tag> <type> [flags] | <tag> <file.json|->")
        _inbound_runtime_change("add", *args, stdin=sys.stdin.read() if args[1:2] == ("-",) else None)
        return
    if verb == "rm":
        if len(args) != 1:
            usage("inbounds rm <tag>")
        _inbound_runtime_change("rm", *args)
        return
    if verb == "show":
        if len(args) != 1:
            usage("inbounds show <tag>")
        sys.stdout.write(_inbound_runtime("show", *args)[1])
        return
    if verb == "list":
        state = svc_state("proxy-suite-inbounds")
        # Which listeners were added at runtime, when they can be.
        sources = _inbound_runtime_names("listeners") if env("INBOUNDS_RUNTIME_ENABLED") == "1" else {}
        row = "  {:<24} {:<16} {:<14} {:<8} {:<8}" + (" {}" if sources else "")
        print(row.format("TAG", "USER", "TYPE", "PORT", "STATE", "SOURCE").rstrip())
        for x in _inbound_links():
            kind = _s(x.get("type")) + (f" ({_s(x.get('variant'))})" if x.get("variant") else "")
            tag = _s(x.get("tag"))
            print(row.format(tag, _s(x.get("user")), kind, _s(x.get("port")), state, sources.get(tag, "nix")).rstrip())
    elif verb in ("link", "qr"):
        rest = [a for a in args if not a.startswith("--")]
        if not rest:
            usage("inbounds link <tag> [user] [--onion|--variant=<name>] [--qr|--json|--config|--server-json]")
        qr = verb == "qr" or "--qr" in args
        variant = "onion" if "--onion" in args else ""
        for a in args:
            if a.startswith("--variant="):
                variant = a[len("--variant=") :]
        if "--server-json" in args:
            _inbound_server_json(rest[0])
        elif "--json" in args:
            print(_json_text(_inbound_link_for(*rest, field="outbound", variant=variant)))
        elif "--config" in args:
            _emit(_inbound_link_for(*rest, field="config", variant=variant).rstrip("\n"), qr)
        else:
            _emit(_inbound_link_for(*rest, variant=variant), qr)
    elif verb == "stats":
        _inbound_stats(*args)
    elif verb == "online":
        _inbound_online()
    elif verb == "sub":
        _inbound_subscriptions(*args)
    elif verb == "bans":
        _inbound_bans(*args)
    elif verb == "export":
        _inbound_export(*args)
    elif verb == "import":
        _inbound_import(*args)
    elif verb == "events":
        _inbound_events(*args)
    else:
        usage(
            "inbounds [list] | link <tag> [user] [--qr] | sub [user] [--qr] | stats [days] [--by user|inbound|outbound]"
            " | online | users ... | bans | export [file] | import <file> | events"
        )


# --- main ---------------------------------------------------------------------

# Old spellings: still accepted, not in the help.
ALIASES = {
    "tun": ["proxy", "tun"],
    "tproxy": ["proxy", "tproxy"],
    "outbounds": ["proxy", "outbounds"],
    "route-mode": ["proxy", "mode"],
    "subscription": ["proxy", "subs"],
    "wrap": ["apps", "run"],
}


# --- debug ----------------------------------------------------------------------
#
# `debug conns`: the backend's connections as they open, stall and close, from the Clash
# API, for failures that come and go. proxy-suite-connection-log (debug.connectionLog) runs
# it into the journal, to look back at the time one happened.

DEBUG_CONNS_SHAPE = (
    "debug conns [--backend socks|tun|per-app-tun] [--host <domain|address>]... [--inbound <tag>]... "
    "[--stall <seconds>] [--interval <seconds>]"
)
# The sing-box instances: the one behind the local proxy, global and per-app TProxy (the broker's,
# for userControl), and the TUN ones, whose API is up only with debug.connectionLog (root's).
DEBUG_CONNS_BACKENDS = {
    "socks": None,
    "tun": ("proxy-suite-tun", "CLASH_API_TUN"),
    "per-app-tun": ("proxy-suite-per-app-tun", "CLASH_API_PER_APP_TUN"),
}


def _debug_clash(backend):
    """A /connections getter for the backend: (status, body), as _clash returns."""
    if DEBUG_CONNS_BACKENDS[backend] is None:
        return lambda: _clash("GET", "/connections", timeout=5)
    unit, api = DEBUG_CONNS_BACKENDS[backend]

    def get():
        # Read on every look: each start of the backend writes a new one.
        try:
            with open(os.path.join(runtime_dir(), unit, "clash-secret"), encoding="utf-8") as f:
                secret = f.read().strip()
        except FileNotFoundError:
            return 0, None
        except PermissionError:
            die(f"The {backend} backend's connections need root.")
        except (OSError, UnicodeError):
            return 0, None
        return _clash_direct("GET", "/connections", None, 5, secret, env(api))

    return get


class ConnectionLog:
    """Lines for what changed between two looks at the Clash API's connections.

    A connection stalls when it has sent since it last received, then receives nothing for
    `stall` seconds: it waits on an answer. One idle both ways is not stalled. Byte counts are
    the last look's, at most an interval old.
    """

    def __init__(self, hosts=(), inbounds=(), stall=10.0):
        self.hosts = [h.lower().rstrip(".") for h in hosts]
        self.inbounds = list(inbounds)
        self.stall = stall
        self.live = {}

    def wanted(self, metadata):
        inbound = _s(metadata.get("type") or "").partition("/")[2]
        if self.inbounds and not any(inbound.startswith(i) for i in self.inbounds):
            return False
        if not self.hosts:
            return True
        host = _s(metadata.get("host") or "").lower().rstrip(".")
        address = _s(metadata.get("destinationIP") or "")
        return any(h == address or (host and _where_suffix(host, h)) for h in self.hosts)

    @staticmethod
    def describe(conn):
        m = conn.get("metadata") or {}
        # "tproxy/tproxy-in": the listener's tag after the type.
        kind = _s(m.get("type") or "")
        inbound = kind.partition("/")[2] or kind
        address, port, host = (_s(m.get(k) or "") for k in ("destinationIP", "destinationPort", "host"))
        dest = f"{host}:{port} ({address})" if host and host != address else f"{address}:{port}"
        # The API lists the chain from the outbound that dials out.
        chain = ">".join(_s(x) for x in reversed(conn.get("chains") or [])) or "?"
        rule = " ".join(x for x in (_s(conn.get("rule") or ""), _s(conn.get("rulePayload") or "")) if x)
        return f"{inbound} {_s(m.get('network') or '')} :{_s(m.get('sourcePort') or '')} -> {dest} via {chain} [{rule}]"

    def step(self, connections, now):
        lines, seen = [], set()
        for conn in connections:
            if not isinstance(conn, dict) or not conn.get("id") or not self.wanted(conn.get("metadata") or {}):
                continue
            seen.add(conn["id"])
            up, down = (v if isinstance(v, int) else 0 for v in (conn.get("upload"), conn.get("download")))
            st = self.live.get(conn["id"])
            if st is None:
                st = self.live[conn["id"]] = {
                    "desc": self.describe(conn), "opened": now, "up": 0, "down": 0,
                    "answered": 0, "waiting": None, "stalled": False,
                }
                lines.append(f"open    {st['desc']}")
            if down != st["down"]:
                if st["stalled"]:
                    lines.append(f"resumed {st['desc']}, after {now - st['waiting']:.1f}s")
                st.update(answered=up, waiting=None, stalled=False)
            elif up > st["answered"] and st["waiting"] is None:
                # A new connection has waited since it opened.
                st["waiting"] = st["opened"] if not st["down"] else now
            if self.stall and st["waiting"] is not None and not st["stalled"] and now - st["waiting"] >= self.stall:
                st["stalled"] = True
                lines.append(f"stalled {st['desc']}: no answer for {now - st['waiting']:.0f}s, up {up} B, down {down} B")
            st["up"], st["down"] = up, down
        # A closed connection is gone from the API: what it moved after the last look is unknown,
        # so a short one that looked unanswered may well have been answered.
        for cid in [c for c in self.live if c not in seen]:
            st = self.live.pop(cid)
            note = (", stalled, never answered" if not st["down"] else ", stalled") if st["stalled"] else ""
            lines.append(
                f"close   {st['desc']}: up {st['up']} B, down {st['down']} B at the last look, "
                f"{now - st['opened']:.1f}s{note}"
            )
        return lines

    def lost(self):
        """Forget every connection: the backend stopped answering, or restarted."""
        count, self.live = len(self.live), {}
        return f"the backend's Clash API is not answering{f'; {count} connections lost from view' if count else ''}"


def _debug_conns(*args):
    hosts, inbounds, stall, interval, backend = [], [], 10.0, 0.5, "socks"
    it = iter(args)
    for arg in it:
        value = next(it, "") if arg in ("--backend", "--host", "--inbound", "--stall", "--interval") else None
        if not value:
            usage(DEBUG_CONNS_SHAPE)
        if arg == "--backend":
            if value not in DEBUG_CONNS_BACKENDS:
                die(f"--backend is one of: {', '.join(DEBUG_CONNS_BACKENDS)}")
            backend = value
        elif arg == "--host":
            hosts.append(value)
        elif arg == "--inbound":
            inbounds.append(value)
        else:
            try:
                number = float(value)
            except ValueError:
                number = -1.0
            if number < 0 or (arg == "--interval" and number == 0):
                die(f"{arg} takes a number of seconds{', above 0' if arg == '--interval' else ''}.")
            stall, interval = (number, interval) if arg == "--stall" else (stall, number)
    log = ConnectionLog(hosts, inbounds, stall)
    connections = _debug_clash(backend)
    # The journal stamps its own lines.
    stamped = sys.stdout.isatty()
    answering = None
    while True:
        status, body = connections()
        now = time.monotonic()
        if status == 403:
            die(f"Live connections show every site visited: they need the secrets scope - {ask_group()}")
        if status != 200 or not isinstance(body, dict):
            lines = [log.lost()] if answering is not False else []
            answering = False
        else:
            lines = ["the backend's Clash API answers again"] if answering is False else []
            answering = True
            # sing-box sends null with no connections.
            lines += log.step(body.get("connections") or [], now)
        for line in lines:
            if stamped:
                line = f"{time.strftime('%H:%M:%S')}.{int(time.time() * 1000) % 1000:03d} {line}"
            print(line, flush=True)
        time.sleep(interval if answering else 2)


def cmd_debug(verb="", *args):
    if verb == "conns":
        _debug_conns(*args)
    else:
        usage(DEBUG_CONNS_SHAPE)


LOGS_BACKLOG = 1000


def _log_units(names):
    """The units named, "mitm" standing for proxy-suite-mitm when that is one of ours.

    Anything else goes to journalctl as given: another unit, a glob, a name with its suffix.
    """
    if not names:
        return []
    known = set(_snapshot_units())
    return [f"proxy-suite-{n}" if n not in known and f"proxy-suite-{n}" in known else n for n in names]


def cmd_logs(*units):
    # One --unit per unit: a bare second name would be taken as a journal match. journalctl
    # takes unit globs, so the default needs no unit list of its own.
    argv = _manager_argv(
        "journalctl",
        ["-f", "-n", str(LOGS_BACKLOG), *(f"--unit={u}" for u in _log_units(units) or ["proxy-suite-*"])],
    )
    viewer = _log_viewer()
    if not (viewer and sys.stdin.isatty() and sys.stdout.isatty()):
        _exec(argv)
    sys.exit(_follow_in_pager(argv, viewer))


def _log_viewer():
    """The argv that follows logs on its stdin in a terminal: lnav, or less where it is missing.

    lnav follows while at the bottom: scrolling back pauses it, G follows again, q or Ctrl-C
    quits. less starts following (+F): Ctrl-C stops to scroll back, F follows again, q quits.
    """
    lnav = shutil.which("lnav")
    if lnav:
        return [lnav, "-q"]
    less = shutil.which("less")
    return [less, "-R", "-M", "+F"] if less else None


def _follow_in_pager(argv, viewer):
    """argv's output in viewer, the argv of a pager that reads its stdin.

    argv runs in a session of its own, so Ctrl-C reaches the viewer alone.
    """
    sys.stdout.flush()
    old = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        source = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            # journalctl colors only a terminal; lnav and less -R show them.
            env={**os.environ, "SYSTEMD_COLORS": "1"},
        )
    except OSError as e:
        signal.signal(signal.SIGINT, old)
        die(f"proxy-ctl: {argv[0]}: {e.strerror}", 127)
    try:
        return subprocess.call(viewer, stdin=source.stdout)
    finally:
        source.stdout.close()
        source.terminate()
        source.wait()
        signal.signal(signal.SIGINT, old)


COMMANDS = {
    "help": lambda *_: sys.stdout.write(HELP),
    "-h": lambda *_: sys.stdout.write(HELP),
    "--help": lambda *_: sys.stdout.write(HELP),
    "status": cmd_status,
    "restart": cmd_restart,
    "start": cmd_start,
    "stop": cmd_stop,
    "logs": cmd_logs,
    "proxy": cmd_proxy,
    "zapret": cmd_zapret,
    "awg": cmd_awg,
    "killswitch": lambda *args: _toggle(KILL_SWITCH, "killswitch", *args),
    "ssh": lambda *args: _toggle("proxy-suite-ssh-proxy", "ssh", *args),
    "warp": cmd_warp,
    "tor": cmd_tor,
    "mitm": cmd_mitm,
    "tg": lambda *args: _toggle("proxy-suite-tg-ws-proxy", "tg", *args),
    "wl": cmd_wl,
    "apps": cmd_apps,
    "inbounds": cmd_inbounds,
    "where": cmd_where,
    "debug": cmd_debug,
    "doctor": cmd_doctor,
    "__complete": cmd_complete,
}


# Control characters but tab and newline: C0, DEL and C1.
_UNPRINTABLE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f]")


class _TerminalSafe:
    """A terminal stream that shows control characters rather than obeying them.

    Much of what proxy-ctl prints comes from elsewhere: share links a subscription served,
    entries the userControl group wrote. An escape sequence among them could set the
    clipboard or rewrite the screen of whoever reads it, root included. proxy-ctl prints
    none of its own.
    """

    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        return self._stream.write(_UNPRINTABLE.sub(lambda m: f"\\x{ord(m.group()):02x}", text))

    def __getattr__(self, name):
        return getattr(self._stream, name)


def main(argv):
    # Die quietly on a closed pipe (`proxy-ctl help | head`), as a shell tool does.
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream.isatty():
            setattr(sys, name, _TerminalSafe(stream))
    if argv and argv[0] in ALIASES:
        argv = ALIASES[argv[0]] + argv[1:]
    cmd, args = (argv[0], argv[1:]) if argv else ("status", [])
    if cmd not in COMMANDS:
        sys.stderr.write(HELP)
        sys.exit(1)
    try:
        COMMANDS[cmd](*args)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main(sys.argv[1:])
