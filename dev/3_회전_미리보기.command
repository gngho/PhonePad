#!/bin/bash
cd "$(dirname "$0")/.."

python3 dev/gesture_probe.py rotate Preview
echo; echo "이 창은 닫아도 됩니다."
