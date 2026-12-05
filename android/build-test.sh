#!/bin/bash
# A TEST build of the Android app: same code, another package id (fr.cinema.oppo.usbmusic.test, installed beside the
# product app, own settings) and a throwaway signing key generated here (kept in ~/.config/oppo-205, never the product key). Never the product key.
# Output: build/oppo-usb-music-test.apk
set -e
cd "$(dirname "$0")"
SDK=$HOME/android/sdk; BT=$SDK/build-tools/35.0.0; JAR=$SDK/platforms/android-34/android.jar
# The throwaway key is made once and kept outside build/: every build is signed by the same key, so a new test APK installs
# over the previous one (a new key each time makes Android refuse the update, and then the pairing is lost with the data).
KEY=${TEST_KEY:-$HOME/.config/oppo-205/android-test-throwaway.jks}
mkdir -p "$(dirname "$KEY")"
rm -rf build && mkdir -p build/res build/gen build/classes build/dex
[ -f "$KEY" ] || keytool -genkeypair -keystore "$KEY" -storepass testpass -keypass testpass -alias test -keyalg RSA -keysize 2048 -validity 3650 -dname "CN=throwaway test key" 2>/dev/null
$BT/aapt2 compile --dir res -o build/res/res.zip
$BT/aapt2 link -I $JAR --manifest AndroidManifest.xml -o build/base.apk --java build/gen build/res/res.zip --auto-add-overlay \
  --rename-manifest-package fr.cinema.oppo.usbmusic.test
javac -nowarn -g --release 8 -classpath $JAR -d build/classes $(find src build/gen -name '*.java') 2>&1 | grep -v "^Note:" || true
$BT/d8 --lib $JAR --min-api 24 --release --output build/dex $(find build/classes -name '*.class')
cp build/base.apk build/unsigned.apk
python3 -I -c "import zipfile,sys; z=zipfile.ZipFile(sys.argv[1],'a'); z.write(sys.argv[2],'classes.dex'); z.close()" build/unsigned.apk build/dex/classes.dex
$BT/zipalign -f -p 4 build/unsigned.apk build/aligned.apk
$BT/apksigner sign --ks "$KEY" --ks-pass pass:testpass --key-pass pass:testpass --out build/oppo-usb-music-test.apk build/aligned.apk
$BT/apksigner verify build/oppo-usb-music-test.apk && ls -la build/oppo-usb-music-test.apk
