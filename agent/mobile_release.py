"""Bind the standalone WebView page to the Android binaries that can host it."""
import hashlib
from pathlib import Path
import re
import sys
from zipfile import ZipFile

PAGE = "ui/index.html"
STAMP = "assets/native-id"
MANIFEST = Path(__file__).resolve().parents[1] / "android/AndroidManifest.xml"


def native_id(apk, manifest=MANIFEST):
    # aapt embeds the version in binary XML. Hash the input XML without just
    # those two attributes, plus all packaged code, dependencies and resources.
    xml = re.sub(rb'android:version(?:Code|Name)="[^"]+"', b'', manifest.read_text(encoding="utf-8").encode())
    digest = hashlib.sha256(xml)
    names = apk.namelist()
    if len(names) != len(set(names)):
        raise ValueError("Duplicate APK entries")
    for name in sorted(names):
        if name in (STAMP, "assets/index.html", "AndroidManifest.xml") or name.startswith("META-INF/"):
            continue
        digest.update(name.encode() + b'\0' + hashlib.sha256(apk.read(name)).digest())
    return digest.hexdigest()


def mobile(apk):
    with ZipFile(apk) as bundle:
        native = native_id(bundle)
        if bundle.read(STAMP) != native.encode():
            raise ValueError("Stale Android shell fingerprint")
        page = bundle.read("assets/index.html")
        if not 0 < len(page) <= 2 * 1024**2 or b"window.nexusReady" not in page:
            raise ValueError("Invalid WebView page")
        return page, {"nativeId": native, "uiSha256": hashlib.sha256(page).hexdigest()}


def verify_mobile(apk, archive, meta):
    page, fields = mobile(apk)
    with ZipFile(archive) as bundle:
        if (archive.stat().st_size > 4 * 1024**2 or bundle.namelist().count(PAGE) != 1
                or sum(f.file_size for f in bundle.infolist() if f.filename != PAGE) > 4 * 1024**2
                or bundle.read(PAGE) != page or any(meta.get(k) != v for k, v in fields.items())):
            raise ValueError("UI update differs from signed APK")


if __name__ == "__main__":
    with ZipFile(sys.argv[1], "a") as bundle:
        bundle.writestr(STAMP, native_id(bundle).encode())
