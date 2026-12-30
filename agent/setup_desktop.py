"""Interactive desktop enrollment. Never pass credentials on the command line."""
from getpass import getpass
import os
from pathlib import Path
import re
import sys

from settings import post


def main():
    if sys.platform == "win32":
        import win32crypt
        directory = Path(os.environ["LOCALAPPDATA"]) / "org.nexus"
        directory.mkdir(exist_ok=True)
        for role in ("agent", "desktop"):
            value = getpass(f"{role} token: ")
            if len(value) < 43:
                raise SystemExit("Expected at least 43 characters")
            data = value.encode("utf-16-le" if role == "agent" else "utf-8")
            encrypted = win32crypt.CryptProtectData(data, None, None, None, None, 0)
            (directory / (role + ".dpapi")).write_bytes(
                encrypted.hex().encode() if role == "agent" else encrypted
            )
    elif sys.platform == "darwin":
        directory = Path.home() / ".config/org.nexus"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        code = getpass("Mac pairing code: ").replace(" ", "")
        if not re.fullmatch("[0-9]{12}", code):
            raise SystemExit("Expected a 12-digit code")
        token = post("/pair?device=mac", code.encode())
        if not re.fullmatch(b"[A-Z2-7]{52}", token):
            raise SystemExit("Unexpected response")
        import tempfile
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as tmp:
            tmp.write(token)
        os.replace(tmp.name, directory / "mac.token")
    else:
        raise SystemExit("Use the Linux setup instructions in README.agent.md")


if __name__ == "__main__":
    main()
