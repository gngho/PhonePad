#!/bin/bash
# PhonePad.app 만들기 — 파이썬이 없는 맥에서도 더블클릭으로 쓸 수 있는 앱을 만듭니다.
# (앱을 '만드는' 이 맥에만 파이썬과 인터넷이 필요하고, 앱을 '쓰는' 맥에는 아무것도 필요 없어요)
#
# 사용법:  ./build_app.sh
# 결과물:  dist/PhonePad.app  과  dist/PhonePad-macOS.zip (지인에게 보낼 파일)
set -euo pipefail
cd "$(dirname "$0")"

# 1) 빌드에 쓸 파이썬 고르기
#    애플 기본 파이썬(/usr/bin/python3)은 Apple Silicon·Intel 겸용(universal2)이라
#    이걸로 만들면 어느 맥에서나 돌아가는 앱이 나옵니다.
if xcode-select -p >/dev/null 2>&1 && /usr/bin/python3 -c "" >/dev/null 2>&1; then
  PY=/usr/bin/python3
else
  PY=$(command -v python3)
fi
echo "▶ 빌드용 파이썬: $PY ($($PY -c 'import platform;print(platform.python_version())'))"

# 2) 빌드 전용 가상환경에 PyInstaller 설치 (맥 전체 파이썬은 건드리지 않음)
rm -rf .build-venv
"$PY" -m venv .build-venv
# shellcheck disable=SC1091
source .build-venv/bin/activate
pip install --quiet --upgrade pip
pip install --quiet "pyinstaller>=6.0" pyobjc-framework-Cocoa pyobjc-framework-ServiceManagement
# (PyObjC: Dock 아이콘·메뉴를 만드는 맥 공식 연결 도구. 앱 안에 함께 들어가므로 쓰는 사람은 설치 불필요)

# 앱 아이콘 만들기
rm -rf .icon-build && mkdir .icon-build
python make_icon.py .icon-build/PhonePad.iconset >/dev/null
iconutil -c icns -o .icon-build/PhonePad.icns .icon-build/PhonePad.iconset

# 3) 앱 만들기
COMMON=(--noconfirm --clean --windowed --name PhonePad
        --osx-bundle-identifier io.github.phonepad
        --icon .icon-build/PhonePad.icns
        --add-data "index.html:." --hidden-import qr --hidden-import mac_app server.py)
rm -rf build dist
if pyinstaller --target-arch universal2 "${COMMON[@]}" >/tmp/phonepad-build.log 2>&1; then
  ARCH="universal (Apple Silicon + Intel)"
else
  echo "  (겸용 빌드가 안 돼서 이 맥 전용으로 만듭니다)"
  pyinstaller "${COMMON[@]}" >>/tmp/phonepad-build.log 2>&1 || { echo "❌ 빌드 실패 — /tmp/phonepad-build.log 확인"; exit 1; }
  ARCH="$(uname -m) 전용"
fi
deactivate

# 4) 앱 정보 (Dock에 아이콘이 보이고, 우클릭 메뉴로 설정·종료)
PLIST=dist/PhonePad.app/Contents/Info.plist
/usr/libexec/PlistBuddy -c "Delete :LSUIElement" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString 1.1" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :NSHumanReadableCopyright string 'MIT License'" "$PLIST" 2>/dev/null || true

# 5) 서명
#    'PhonePad 전용 서명 인증서'를 이 맥의 키체인에 한 번 만들어 두고 항상 그걸로 서명합니다.
#    서명이 매번 같으면 맥이 같은 앱으로 알아봐서, 다시 빌드해도 손쉬운 사용 권한이 유지돼요. (무료)
#    만들 수 없으면 예전처럼 임시 서명으로 대신합니다.
SIGN_ID="PhonePad Local Signing"
KEYCHAIN="$HOME/Library/Keychains/login.keychain-db"
ensure_identity() {
  if security find-certificate -c "$SIGN_ID" "$KEYCHAIN" >/dev/null 2>&1; then return 0; fi
  echo "▶ PhonePad 전용 서명 인증서를 처음 한 번 만들어 키체인에 저장합니다"
  local tmp rc legacy=""
  tmp=$(mktemp -d); chmod 700 "$tmp"          # 비밀키가 잠깐 놓이는 곳: 나만 접근 가능, 끝나면 삭제
  /usr/bin/openssl version | grep -q "^OpenSSL 3" && legacy="-legacy"   # 키체인이 읽을 수 있는 형식으로
  cat > "$tmp/cs.cnf" <<'CNF'
[req]
distinguished_name = dn
prompt = no
x509_extensions = ext
[dn]
CN = PhonePad Local Signing
[ext]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = critical, codeSigning
CNF
  /usr/bin/openssl ecparam -name prime256v1 -genkey -noout -out "$tmp/cs.key" &&
  /usr/bin/openssl req -new -x509 -key "$tmp/cs.key" -out "$tmp/cs.crt" -days 3650 -config "$tmp/cs.cnf" &&
  /usr/bin/openssl pkcs12 -export $legacy -inkey "$tmp/cs.key" -in "$tmp/cs.crt" -out "$tmp/cs.p12" \
      -passout pass:phonepad -name "$SIGN_ID" &&
  security import "$tmp/cs.p12" -k "$KEYCHAIN" -f pkcs12 -P phonepad -T /usr/bin/codesign >/dev/null
  rc=$?
  rm -rf "$tmp"
  return $rc
}
if ensure_identity && codesign --force --deep --timestamp=none --sign "$SIGN_ID" dist/PhonePad.app 2>/tmp/phonepad-sign.log; then
  SIGNED="PhonePad 전용 인증서 → 다시 빌드해도 손쉬운 사용 권한 유지"
else
  echo "  (전용 인증서로 서명하지 못해 임시 서명으로 대신합니다. 이유: /tmp/phonepad-sign.log)"
  codesign --force --deep --sign - dist/PhonePad.app
  SIGNED="임시 서명 → 다시 빌드하면 손쉬운 사용 권한을 다시 켜야 함"
fi

# 6) 지인에게 보낼 zip
ditto -c -k --keepParent dist/PhonePad.app dist/PhonePad-macOS.zip
rm -rf build PhonePad.spec .build-venv .icon-build

echo
echo "✅ 완성: dist/PhonePad.app  ($ARCH)"
echo "   서명: $SIGNED"
echo "   보낼 파일: dist/PhonePad-macOS.zip  ($(du -h dist/PhonePad-macOS.zip | cut -f1))"
