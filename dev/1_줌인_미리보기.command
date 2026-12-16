#!/bin/bash
cd "$(dirname "$0")/.."
open -a Preview dev/test.png; sleep 1
python3 dev/gesture_probe.py zoomin Preview
echo; echo "이 창은 닫아도 됩니다."
