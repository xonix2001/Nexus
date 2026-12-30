"""Create a reproducible source archive from an explicit, reviewed file list."""
import hashlib
import ipaddress
import os
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / "tools/source.list"
ARCHIVE = ROOT / "build/Nexus-src.zip"
DENY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{12,}"
    r"|\bAKIA[A-Z0-9]{16}\b|\bBearer\s+[A-Za-z0-9._~-]{24,}"
    r"|(?:API[_-]?KEY|PASSWORD|TOKEN|SECRET)\s*[=:]\s*[\"']?[A-Za-z0-9_-]{24,}"
    r"|/(?:home|Users|root|mnt)/[^/\s]+/|[A-Z]:\\Users\\",
    re.I,
)
HOSTS = {"localhost", "127.0.0.1", "www.w3.org", "schemas.android.com", "www.apache.org",
         "repo.maven.apache.org", "cdn.jsdelivr.net", "example.org", "relay.example.org", "models.example.org",
         "other.example", "[::1]"}


REVIEWED_IMAGES = {
    "agent/Nexus.png": "8bef3057cd5790978f35c6c633f40de9f71d9e5dbfec97dfd4ebf6c7bb81039d",
    "docs/images/chat.png": "97ad7f1a29580c2034beaaad3be8561f77a57a47701aa124dabf1ec6e28dc8c4",
    "docs/images/cover.png": "73538586ec2dd78315dc837c61ec2b54a9d247055efbfaf419342bd151d19220",
    "docs/images/projects.png": "e3a13d4f9228d004bf7954e10ab491931ffe74a8c28d59dfad44aacd5760d33e",
    "docs/images/question.png": "0f2c7ddb28eb5dcddf725f4f643c59ce1d5910a90c343248a7f0de0d5eb6eca6",
}


def check(name, data):
    if name in REVIEWED_IMAGES:
        if hashlib.sha256(data).hexdigest() != REVIEWED_IMAGES[name]:
            raise SystemExit(f"Review the replacement image before updating its digest: {name}")
        return
    text = data.decode("utf-8")
    if "\x00" in text or DENY.search(text):
        raise SystemExit(f"Review sensitive content in {name}")
    for raw in re.findall(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", text):
        addr = ipaddress.ip_address(raw)
        if not (addr.is_loopback or raw in {"192.0.2.1", "100.64.0.0"}):
            raise SystemExit(f"Review address in {name}")
    for host in re.findall(r"(?:https?|wss?)://(\[[\da-f:]+\]|[\w.-]+)", text, re.I):
        if host not in HOSTS and not host.endswith(".invalid"):
            raise SystemExit(f"Review hostname in {name}")


def main():
    names = FILES.read_text().splitlines()
    if names != sorted(set(names)) or "tools/source.list" not in names:
        raise SystemExit("Expected a sorted, unique source list including itself")
    entries = {}
    for name in names:
        path = ROOT / name
        if (not path.resolve().is_relative_to(ROOT) or path.resolve() != path
                or not path.is_file() or Path(name).is_absolute() or ".." in Path(name).parts
                or not re.fullmatch(r"[a-zA-Z0-9_./-]+", name)
                or any(p in {".git", "build", "release", ".venv", "__pycache__"} for p in path.relative_to(ROOT).parts)
                or path.suffix.lower() in {".env", ".pem", ".key", ".jks", ".p12", ".log", ".apk", ".zip", ".token", ".der", ".dpapi"}):
            raise SystemExit("Invalid source entry")
        data = path.read_bytes()
        check(name, data)
        entries[name] = data

    ARCHIVE.parent.mkdir(exist_ok=True)
    staging = ARCHIVE.with_suffix(".tmp")
    with ZipFile(staging, "w", compression=ZIP_DEFLATED) as out:
        for name, data in entries.items():
            info = ZipInfo("Nexus/" + name)
            info.create_system = 3
            info.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
            out.writestr(info, data, compress_type=ZIP_DEFLATED)
    with ZipFile(staging) as bundle:
        if bundle.testzip() or any(bundle.read("Nexus/" + k) != v for k,v in entries.items()):
            raise SystemExit("Archive validation failed")
    os.replace(staging, ARCHIVE)
    print(f"{len(entries)} files, SHA256 {hashlib.sha256(ARCHIVE.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()
