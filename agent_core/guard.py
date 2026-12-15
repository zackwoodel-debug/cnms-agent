"""Request checks for the routes that can reach instruments or private documents. No other agent_core imports."""
import ipaddress
import os
import re
import socket
from urllib.parse import urlsplit


def host_ok(host):
    """Refuse foreign host names: stops a website from reaching this server through DNS rebinding."""
    name = re.sub(r":\d+$", "", host or "").strip("[]").lower()
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        me = socket.gethostname().lower()
        allowed = [h.strip().lower() for h in os.environ.get("CNMS_ALLOWED_HOSTS", "").split(",") if h.strip()]
        return name in ("localhost", me, me.split(".")[0], *allowed)


def refuse(request):
    """Why this request may not run, or None. Browsers set Origin and Sec-Fetch-Site; a page cannot forge them.
    A program without a browser sends neither and is let through: this is not a login."""
    if not host_ok(request.host):
        return "unknown host name; open the page by localhost or IP address, or add the name to CNMS_ALLOWED_HOSTS"
    origin = request.headers.get("Origin")
    if origin is not None and urlsplit(origin).netloc.lower() != request.host.lower():
        return "request from another website refused"
    if request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
        return "request from another website refused"
    return None
