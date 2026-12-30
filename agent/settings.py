"""Connection policy shared by the agent and desktop frontends."""
import ipaddress
import os
import urllib.request
from urllib.parse import urlsplit


def origin(value):
    value = value.rstrip("/")
    url = urlsplit(value)
    if (not url.hostname or url.port == 0 or url.username is not None
            or url.password is not None or url.path or "?" in value or "#" in value
            or "\\" in value or any(c.isspace() for c in value)):
        raise ValueError("Expected an origin without credentials, query or path")
    if url.scheme == "https":
        return value
    if url.scheme == "http" and ipaddress.ip_address(url.hostname).is_loopback:
        return value
    raise ValueError("Use HTTPS or a loopback HTTP origin")


def private_origin():
    return origin(os.getenv("NEXUS_PRIVATE_RELAY", "http://127.0.0.1:9181"))


def child_env():
    return {k: v for k, v in os.environ.items()
            if not k.startswith(("AGENT_TOKEN", "NEXUS_", "SUB2API_")) and k != "PHONE_TOKEN"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def post(path, body=b"", token=None):
    request = urllib.request.Request(private_origin() + path, data=body)
    if token:
        request.add_header("Authorization", "Bearer " + token)
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(request, timeout=6) as response:
        return response.read()
