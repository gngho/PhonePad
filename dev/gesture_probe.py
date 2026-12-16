#!/usr/bin/env python3
"""
트랙패드 신호 실험 도구 (개발용) — 진짜 매직 트랙패드와 같은 신호가 이 맥에서 동작하는지 확인합니다.

사용법:  python3 dev/gesture_probe.py <동작> [앞으로 가져올 앱]
  (앱을 앞으로 가져온 뒤 커서를 화면 가운데로 옮기고 신호를 보냅니다)
  python3 dev/gesture_probe.py zoomin Preview   # 핀치 확대 / zoomout: 축소
  python3 dev/gesture_probe.py rotate    # 두 손가락 회전
  python3 dev/gesture_probe.py scroll    # 단계(시작·진행·끝) + 관성이 있는 스크롤
  python3 dev/gesture_probe.py swipe     # 두 손가락 오른쪽 밀기 (뒤로 가기)
  python3 dev/gesture_probe.py latch     # 핀치 후 Control 키가 눌린 채 남는지 확인
"""
import ctypes
import math
import sys
import time

V, U32, I64, D = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int64, ctypes.c_double
cg = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
cg.CGEventSourceCreate.restype, cg.CGEventSourceCreate.argtypes = V, [ctypes.c_int32]
cg.CGEventCreate.restype, cg.CGEventCreate.argtypes = V, [V]
cg.CGEventSetType.argtypes = [V, U32]
cg.CGEventSetIntegerValueField.argtypes = [V, U32, I64]
cg.CGEventSetDoubleValueField.argtypes = [V, U32, D]
cg.CGEventPost.argtypes = [U32, V]
cg.CGEventSourceFlagsState.restype, cg.CGEventSourceFlagsState.argtypes = ctypes.c_uint64, [ctypes.c_int32]
cg.CGEventCreateScrollWheelEvent2.restype = V
cg.CGEventCreateScrollWheelEvent2.argtypes = [V, U32, U32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32]
cg.AXIsProcessTrusted.restype = ctypes.c_bool


class CGPoint(ctypes.Structure):
    _fields_ = [("x", D), ("y", D)]


class CGRect(ctypes.Structure):
    _fields_ = [("origin", CGPoint), ("size", CGPoint)]


cg.CGMainDisplayID.restype = U32
cg.CGDisplayBounds.restype, cg.CGDisplayBounds.argtypes = CGRect, [U32]
cg.CGWarpMouseCursorPosition.argtypes = [CGPoint]
cf.CFRelease.argtypes = [V]

SRC = cg.CGEventSourceCreate(-1)          # kCGEventSourceStatePrivate: 시스템 키 상태를 건드리지 않음
GESTURE, F_HIDTYPE, F_ZOOM, F_ROT, F_PHASE = 29, 110, 113, 114, 132
HID_ZOOM, HID_ROT = 8, 5
BEGAN, CHANGED, ENDED, MAYBEGIN = 1, 2, 4, 128
F_SCROLL_PHASE, F_MOMENTUM, F_CONT = 99, 123, 88


def gesture(hid, field, value, phase):
    e = cg.CGEventCreate(SRC)
    cg.CGEventSetType(e, GESTURE)
    cg.CGEventSetIntegerValueField(e, F_HIDTYPE, hid)
    cg.CGEventSetIntegerValueField(e, F_PHASE, phase)
    cg.CGEventSetDoubleValueField(e, field, value)
    cg.CGEventPost(0, e)
    cf.CFRelease(e)


def scroll(dy, dx, phase=0, momentum=0):
    e = cg.CGEventCreateScrollWheelEvent2(SRC, 0, 2, int(dy), int(dx), 0)
    cg.CGEventSetIntegerValueField(e, F_CONT, 1)
    cg.CGEventSetIntegerValueField(e, F_SCROLL_PHASE, phase)
    cg.CGEventSetIntegerValueField(e, F_MOMENTUM, momentum)
    cg.CGEventPost(0, e)
    cf.CFRelease(e)


def pinch(total_scale, steps=30):
    per = math.exp(math.log(total_scale) / steps) - 1
    gesture(HID_ZOOM, F_ZOOM, per, BEGAN)
    for _ in range(steps - 1):
        time.sleep(1 / 60)
        gesture(HID_ZOOM, F_ZOOM, per, CHANGED)
    gesture(HID_ZOOM, F_ZOOM, 0.0, ENDED)


def center_cursor():
    r = cg.CGDisplayBounds(cg.CGMainDisplayID())
    cg.CGWarpMouseCursorPosition(CGPoint(r.origin.x + r.size.x / 2, r.origin.y + r.size.y / 2))


def main():
    import os
    import subprocess
    what = sys.argv[1] if len(sys.argv) > 1 else "zoomin"
    target = sys.argv[2] if len(sys.argv) > 2 else None   # 앞으로 가져올 앱 (예: Preview)
    print("손쉬운 사용 권한(이 터미널):", "있음" if cg.AXIsProcessTrusted() else "없음 → 신호가 무시됩니다")
    if target:
        subprocess.run(["open", "-a", target])
    time.sleep(1.5)
    center_cursor()
    time.sleep(0.3)
    print(f"[{what}] 실행")
    if what == "zoomin":
        pinch(2.0)
    elif what == "zoomout":
        pinch(0.5)
    elif what == "rotate":
        gesture(HID_ROT, F_ROT, 3.0, BEGAN)
        for _ in range(29):
            time.sleep(1 / 60)
            gesture(HID_ROT, F_ROT, 3.0, CHANGED)
        gesture(HID_ROT, F_ROT, 0.0, ENDED)
    elif what in ("scroll", "swipe"):
        horiz = what == "swipe"
        scroll(0, 0, MAYBEGIN)
        for i in range(20):
            scroll(0 if horiz else -12, 14 if horiz else 0, BEGAN if i == 0 else CHANGED)
            time.sleep(1 / 60)
        scroll(0, 0, ENDED)
        if not horiz:
            v = -12.0
            for i in range(40):
                scroll(v, 0, 0, 1 if i == 0 else 2)
                v *= 0.93
                time.sleep(1 / 60)
            scroll(0, 0, 0, 3)
    elif what == "zoomscroll":
        # 피그마에서 문제였던 상황: 핀치 줌 직후 두 손가락 스크롤이 이동(팬)으로 동작하는지
        pinch(1.5)
        time.sleep(0.8)
        scroll(0, 0, MAYBEGIN)
        for i in range(25):
            scroll(-10, 0, BEGAN if i == 0 else CHANGED)
            time.sleep(1 / 60)
        scroll(0, 0, ENDED)
    elif what == "latch":
        ctrl = 0x40000
        before = cg.CGEventSourceFlagsState(0)
        pinch(1.3)
        time.sleep(0.3)
        after = cg.CGEventSourceFlagsState(0)
        print(f"결과: 핀치 전 Control 눌림={bool(before & ctrl)} / 핀치 후 Control 눌림={bool(after & ctrl)}")
    print("끝 — 이 창은 닫아도 됩니다")


if __name__ == "__main__":
    main()
