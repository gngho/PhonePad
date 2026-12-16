#!/bin/bash
cd "$(dirname "$0")/.."
open -a Safari "https://en.wikipedia.org/wiki/Touchpad"; sleep 3; open -a Safari "https://en.wikipedia.org/wiki/Multi-touch"; sleep 3
python3 dev/gesture_probe.py scroll Safari
echo; echo "이 창은 닫아도 됩니다."
