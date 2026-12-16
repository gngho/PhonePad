#!/bin/bash
# 더블클릭하면 터미널에서 PhonePad 서버를 켜고, 접속용 QR 페이지를 엽니다.
cd "$(dirname "$0")"
exec /usr/bin/python3 server.py --open
