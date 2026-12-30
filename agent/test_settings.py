"""No network access or real account needed."""
import os
from unittest.mock import patch
from settings import origin, child_env

for value in ("https://relay.example.org/", "http://127.0.0.1:9181", "http://[::1]:9181"):
    assert origin(value) == value.rstrip("/")
for value in ("http://relay.invalid", "https://" + "guest" + "@relay.invalid", "https://relay.invalid/path",
              "https://relay.invalid?query", "https://relay.invalid#fragment", ""):
    try:
        origin(value)
    except ValueError:
        continue
    raise AssertionError("unexpected relay origin")
with patch.dict(os.environ, {k:"fixture" for k in ("AGENT_TOKEN", "AGENT_TOKEN_alt", "PHONE_TOKEN",
                   "SUB2API_ADMIN_KEY", "NEXUS_DESKTOP_TOKEN", "PATH")}, clear=True):
    assert child_env() == {"PATH":"fixture"}
print("PASS relay origins and credential isolation")
