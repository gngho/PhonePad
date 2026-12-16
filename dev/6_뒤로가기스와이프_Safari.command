#!/bin/bash
cd "$(dirname "$0")/.."
osascript -e 'tell application "Safari" to set URL of current tab of front window to "https://en.wikipedia.org/wiki/Touchpad"'
sleep 4
python3 dev/gesture_probe.py swipe Safari
echo; echo "이 창은 닫아도 됩니다."
