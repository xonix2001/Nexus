#!/usr/bin/env bash
set -euo pipefail
umask 077
root=$(cd "$(dirname "$0")/.." && pwd)
sdk=${ANDROID_HOME:?Set ANDROID_HOME to the Android SDK}
bt=${ANDROID_BUILD_TOOLS:-"$sdk/build-tools/35.0.0"}
jar=${ANDROID_JAR:-"$sdk/platforms/android-35/android.jar"}
libs_dir=${NEXUS_JAR_DIR:-"$root/build/lib"}
mkdir -p "$root/build" "$libs_dir"
libs_dir=$(cd "$libs_dir" && pwd)
tmp=$(mktemp -d "$root/build/work.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
libs=()
dependency() {
    local artifact=$1 digest=$2 file="$libs_dir/${1##*/}"
    if [[ ! -f "$file" ]]; then
        curl -fsS --proto '=https' "https://repo.maven.apache.org/maven2/$artifact" -o "$tmp/download"
        printf '%s  %s\n' "$digest" "$tmp/download" | sha256sum -c -
        mv "$tmp/download" "$file"
    fi
    printf '%s  %s\n' "$digest" "$file" | sha256sum -c -
    libs+=("$file")
}
dependency com/squareup/okhttp3/okhttp/3.14.9/okhttp-3.14.9.jar 2570fab55515cbf881d7a4ceef49fc515490bc027057e666776a2832465aeca0
dependency com/squareup/okio/okio/1.17.2/okio-1.17.2.jar f80ce42d2ffac47ad4c47e1d6f980d604d247ceb1a886705cf4581ab0c9fe2b8
dependency com/google/zxing/core/3.5.3/core-3.5.3.jar 8d8064c1636fdaef7189dd9055c7d59950a8940a12f2293956446ec3c109fd82
cd "$tmp"
python3 "$root/android/configure.py"
mkdir classes tests assets
cp "$root/LICENSE" "$root/THIRD_PARTY.md" "$root/android/Apache-2.0.txt" assets/
python3 - "$root/design" <<'PY'
from pathlib import Path
import sys
d=Path(sys.argv[1])
s=(d/'index.html').read_text()
for src,lic in [('markdown-it/dist/browser/markdown-it.umd.min.js','markdown-it/LICENSE'),('icons.js','package/LICENSE')]:
    tag=f'<script src="{src}"></script>'
    if tag not in s: raise SystemExit(f'Missing asset reference: {src}')
    s=s.replace(tag,f'<script>{(d/src).read_text()}\n</script><!-- {(d/lic).read_text()} -->')
for src in ('remote-tools.js','remote-tools.css','gpt-quota.js','conversations.js','queue.js','chat-library.js','chat-stream.js','workspace.js','reader.js','recovery.js','workspace.css'):
    element = 'style' if src.endswith('.css') else 'script'
    tag = f'<link rel="stylesheet" href="{src}">' if element=='style' else f'<script src="{src}"></script>'
    if tag not in s: raise SystemExit(f'Missing asset reference: {src}')
    s=s.replace(tag,f'<{element}>{(d/src).read_text()}\n</{element}>')
Path('assets/index.html').write_text(s)
PY
cp -R "$root/android/res" .
"$bt/aapt2" compile --dir res -o icons.zip
"$bt/aapt2" link icons.zip -I "$jar" --manifest "$root/android/AndroidManifest.xml" -A assets -o app.apk
cp_libs=$(IFS=:; echo "${libs[*]}")
javac -encoding UTF-8 --release 8 -cp "$jar:$cp_libs" -d classes Deployment.java "$root/android/"{MainActivity,HotUpdate,ReadRetry,RelayDial,LinkPolicy,DirectTunnel,ChatRequests,ChatLibrary}.java
javac -encoding UTF-8 --release 8 -cp "classes:$cp_libs" -d tests "$root/android/"{TestHotUpdate,TestReadRetry,TestRelayDial,TestChatRequests,TestLinkPolicy}.java
java -cp "tests:classes:$cp_libs" org.nexus.mobile.TestHotUpdate
java -cp "tests:classes:$cp_libs" org.nexus.mobile.TestLinkPolicy
java -cp "tests:classes:$cp_libs" org.nexus.mobile.TestRelayDial
java -cp "tests:classes:$cp_libs" org.nexus.mobile.TestReadRetry
java -cp "tests:classes:$cp_libs" org.nexus.mobile.TestChatRequests
jar cf app.jar -C classes .
java -cp "$bt/lib/d8.jar" com.android.tools.r8.D8 --min-api 29 --lib "$jar" app.jar "${libs[@]}"
jar uf app.apk classes.dex
python3 "$root/agent/mobile_release.py" app.apk
"$bt/zipalign" -f 4 app.apk aligned.apk
if [[ -n "${NEXUS_KEYSTORE:-}" ]]; then
    : "${NEXUS_KEYSTORE_PASS:?Set NEXUS_KEYSTORE_PASS}"
    store="$NEXUS_KEYSTORE"
else
    store="$tmp/debug.p12"
    NEXUS_KEYSTORE_PASS=$(python3 -c 'import secrets;print(secrets.token_hex(24))')
    export NEXUS_KEYSTORE_PASS
    keytool -genkeypair -alias debug -keyalg RSA -keysize 2048 -validity 365 -storetype PKCS12 \
        -keystore "$store" -storepass:env NEXUS_KEYSTORE_PASS -dname "CN=Local Debug"
fi
java -jar "$bt/lib/apksigner.jar" sign --ks "$store" --ks-pass env:NEXUS_KEYSTORE_PASS \
    --v4-signing-enabled false --out signed.apk aligned.apk
java -jar "$bt/lib/apksigner.jar" verify --verbose signed.apk
"$bt/zipalign" -c 4 signed.apk
mv signed.apk "$root/build/Nexus.apk"
printf '%s\n' 'Built build/Nexus.apk'
