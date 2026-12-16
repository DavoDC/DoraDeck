"""Who is viewing the editor: "local", "tailnet" or None (refused). TAIL-1 and TAIL-2.

A tailscale serve request reaches 127.0.0.1 with forwarding headers added by serve itself. Serve overwrites any
client copy of those headers, so for real serve traffic they can be trusted; a forged request from this PC is
accepted only if it also carries every header serve adds, which the local process could write anyway.
The allowlist is gitignored config/tailnet.json; missing, empty or malformed means no tailnet viewer at all.
"""
import ipaddress
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "config" / "tailnet.json"
EXAMPLE_FILE = ROOT / "config" / "tailnet.example.json"

TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")
TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
LOCAL_NAMES = ("localhost", "127.0.0.1")
# the tailnet publisher serves https only (plain http publishing is retired), so the tailnet Origin is https://<Host>.
TAILNET_SCHEME = "https"

# any of these means the request came through a proxy, so it is never the plain local page
FORWARDING = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded", "X-Real-IP", "Via",
              "Tailscale-Funnel-Request", "Tailscale-User-Login")
# a serve request with any of these is refused (Funnel and proxy chains)
REFUSED_ON_TAILNET = ("Forwarded", "X-Real-IP", "Via", "Tailscale-Funnel-Request")


def _values(headers, name):
    """Every value of a header. An email message keeps duplicates (get_all); a plain dict is matched without case."""
    if hasattr(headers, "get_all"):
        return list(headers.get_all(name) or [])
    lname = name.lower()
    return [v for k, v in headers.items() if k.lower() == lname]


def _split_host(value):
    """'name:port', '[v6]:port' or 'name' -> (lower-case name, port int or None). Malformed -> (None, None)."""
    if value.startswith("["):
        name, sep, rest = value[1:].partition("]")
        if not sep or (rest and not rest.startswith(":")):
            return None, None
        port = rest[1:] or None
    else:
        if value.count(":") > 1:
            return None, None
        name, _, port = value.partition(":")
        port = port or None
    if port is not None and not (port.isascii() and port.isdigit()):
        return None, None
    return name.lower(), (int(port) if port is not None else None)


def _loopback(peer_ip):
    try:
        ip = ipaddress.ip_address(peer_ip)
    except (ValueError, TypeError):
        return False
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def _tailnet_address(value):
    """Exactly one address in the tailnet ranges; a list, a name or a stray space is not."""
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return (ip.version == 4 and ip in TAILNET_V4) or (ip.version == 6 and ip in TAILNET_V6)


def _tailnet_host(name):
    """A dotless short name, a *.ts.net name or a tailnet IPv4 address. localhost and loopback never qualify."""
    if not name or name in LOCAL_NAMES:
        return False
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        return "." not in name or name.endswith(".ts.net")
    return ip.version == 4 and ip in TAILNET_V4


def classify(headers, peer_ip, allowlist, port=None):
    """'local' for the plain localhost page, 'tailnet' for an allowlisted serve request, None to refuse.

    headers: an email message or a dict of request headers. peer_ip: the TCP peer address.
    allowlist: the logins allowed over the tailnet (empty or None refuses every tailnet request).
    port: the server's port; None accepts any port (tests only).
    """
    hosts = _values(headers, "Host")
    if len(hosts) != 1:
        return None
    host_header = hosts[0]
    name, host_port = _split_host(host_header)
    if name is None or (port is not None and host_port != port):
        return None

    if not any(_values(headers, h) for h in FORWARDING):
        return "local" if name in LOCAL_NAMES and host_port is not None else None

    if not _loopback(peer_ip):
        return None
    xff = _values(headers, "X-Forwarded-For")
    if len(xff) != 1 or not _tailnet_address(xff[0]):
        return None
    if not _tailnet_host(name):
        return None
    xfh = _values(headers, "X-Forwarded-Host")
    if len(xfh) > 1 or (xfh and xfh[0] != host_header):
        return None
    if any(_values(headers, h) for h in REFUSED_ON_TAILNET):
        return None
    logins = _values(headers, "Tailscale-User-Login")
    if len(logins) != 1 or not allowlist or logins[0].strip().lower() not in {a.strip().lower() for a in allowlist}:
        return None
    return "tailnet"


def origin_ok(headers, viewer, port):
    """The browser's Origin must be the page's own origin. No Origin header passes here; the CSRF token is still required."""
    origin = headers.get("Origin")
    if origin is None:
        return True
    if viewer == "tailnet":
        return origin == f"{TAILNET_SCHEME}://{headers.get('Host', '')}"
    return origin in (f"http://localhost:{port}", f"http://127.0.0.1:{port}")


def load_allowlist(path=None):
    """The allowed logins from config/tailnet.json. Any problem (absent, unreadable, not JSON, wrong shape) is []."""
    try:
        data = json.loads(Path(path or CONFIG_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    logins = data.get("allowed_logins") if isinstance(data, dict) else None
    if not isinstance(logins, list) or not all(isinstance(x, str) and x for x in logins):
        return []
    return logins
