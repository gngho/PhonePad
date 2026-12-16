#!/bin/bash
# 맥에 로그인할 때마다 PhonePad 서버가 자동으로 켜지도록 등록합니다.
# 지금만 끄기: ./install_autostart.sh --stop   (다음 로그인 때 다시 켜짐)
# 다시 켜기:   ./install_autostart.sh --start
# 완전 제거:   ./install_autostart.sh --remove
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
PLIST="$HOME/Library/LaunchAgents/com.phonepad.server.plist"
LABEL="com.phonepad.server"

if [ "$1" == "--stop" ]; then
  launchctl kill SIGTERM "gui/$(id -u)/$LABEL" 2>/dev/null && echo "PhonePad를 껐습니다. (다음 로그인 때 다시 켜집니다)" || echo "실행 중이 아닙니다."
  exit 0
fi
if [ "$1" == "--start" ]; then
  launchctl kickstart "gui/$(id -u)/$LABEL" && echo "PhonePad를 켰습니다."
  exit 0
fi
if [ "$1" == "--remove" ]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "자동 실행을 해제했습니다."
  exit 0
fi

PY="$(/usr/bin/python3 -c 'import sys; print(sys.executable)')"
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$PY</string><string>$DIR/server.py</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>StandardOutPath</key><string>/tmp/phonepad.log</string>
  <key>StandardErrorPath</key><string>/tmp/phonepad.log</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "자동 실행 등록 완료."
echo
echo "⚠️  처음 한 번은 손쉬운 사용 권한이 필요합니다:"
echo "   시스템 설정 → 개인정보 보호 및 보안 → 손쉬운 사용 → [+] 에서 아래 파일을 추가하고 켜세요."
echo "   $PY"
echo "   (Finder에서 Cmd+Shift+G 로 위 경로를 붙여넣으면 찾기 쉽습니다)"
echo "   권한을 켠 뒤 이 스크립트를 한 번 더 실행하면 적용됩니다."
echo
echo "접속 주소/코드 확인:  cat /tmp/phonepad.log"
