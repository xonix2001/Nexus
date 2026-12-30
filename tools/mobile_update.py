"""Generate an Android update locally. No network or publishing step."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from mobile_release import MANIFEST, PAGE, mobile, verify_mobile


def main():
    os.umask(0o077)
    private = Path(os.environ["NEXUS_UPDATE_SIGNER"]).resolve()
    if private.is_relative_to(ROOT):
        raise SystemExit("Keep signing keys outside the source tree")
    public = subprocess.check_output(["openssl", "pkey", "-in", private, "-pubout", "-outform", "DER"])
    if base64.b64encode(public).decode() != os.environ["NEXUS_UPDATE_PUBLIC_KEY"]:
        raise SystemExit("Unexpected signer")
    attr = ElementTree.parse(MANIFEST).getroot().attrib
    ns = "{http://schemas.android.com/apk/res/android}"
    build, version = int(attr[ns + "versionCode"]), attr[ns + "versionName"]
    out = ROOT / "build/updates"
    out.mkdir(exist_ok=True)
    apk = out / f"nexus-{build}.apk"
    archive = out / f"nexus-{build}.zip"
    shutil.copyfile(ROOT / "build/Nexus.apk", apk)
    page, meta = mobile(apk)
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr(PAGE, page)
    verify_mobile(apk, archive, meta)
    payload = json.dumps(dict(build=build, version=version, **meta,
                              apk=hashlib.sha256(apk.read_bytes()).hexdigest(),
                              zip=hashlib.sha256(archive.read_bytes()).hexdigest()), separators=(",", ":"))
    signature = subprocess.check_output(["openssl", "dgst", "-sha256", "-sign", private], input=payload.encode())
    staging = out / "manifest.tmp"
    staging.write_text(json.dumps(dict(payload=payload, signature=base64.b64encode(signature).decode())))
    staging.replace(out / "latest.json")


if __name__ == "__main__":
    main()
