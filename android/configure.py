"""Create deployment constants in the temporary build tree, never in sources."""
import base64
import ipaddress
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

relay = os.getenv("NEXUS_RELAY_URL", "").rstrip("/") or "https://relay.invalid"
parsed = urlsplit(relay)
if (not re.fullmatch(r"https://[a-zA-Z0-9.\[\]:-]+", relay) or not parsed.hostname
        or parsed.port == 0 or len(relay) > 200):
    raise SystemExit("NEXUS_RELAY_URL must be an HTTPS origin without credentials or path")
gateway = os.getenv("NEXUS_GATEWAY", "")
if gateway:
    gateway = str(ipaddress.IPv4Address(gateway))
stun = os.getenv("NEXUS_STUN_HOST", "")
if stun and not re.fullmatch(r"[a-zA-Z0-9.-]+", stun):
    raise SystemExit("Invalid STUN hostname")
key = os.getenv("NEXUS_UPDATE_PUBLIC_KEY", "")
if key:
    if relay == "https://relay.invalid" or len(base64.b64decode(key, validate=True)) != 91:
        raise SystemExit("Configure relay and base64 DER P-256 public key")
fields = dict(RELAY=relay, GATEWAY=gateway, STUN=stun, UPDATE_KEY=key)
Path("Deployment.java").write_text(
    "package org.nexus.mobile;\nfinal class Deployment {\n"
    + "".join(f"    static final String {k}={json.dumps(v)};\n" for k, v in fields.items())
    + '    static boolean enabled(){return !RELAY.equals("https://relay.invalid");}\n}\n'
)
