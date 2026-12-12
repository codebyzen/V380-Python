"""
Окно камеры с управлением поворотом (родной протокол V380, без облака).

Управление: держите стрелки или W/A/S/D — камера поворачивается, отпустите — стоп.
            P — снимок (jpg), M — звук вкл/выкл, L — ИК-подсветка (on/off/auto), Q/Esc — выход.

    .venv\\Scripts\\python viewer.py [--sd]
"""
import ctypes
import subprocess
import sys
import threading
import time
import os

import cv2
import numpy as np

from v380 import AUDIO_RATE, V380

# Windows virtual-key коды -> направление
VK = {0x25: "left", 0x27: "right", 0x26: "up", 0x28: "down",
      ord("A"): "left", ord("D"): "right", ord("W"): "up", ord("S"): "down"}
_user32 = ctypes.windll.user32 if sys.platform == "win32" else None


def held_direction():
    if not _user32:
        return None
    pressed = {d for vk, d in VK.items() if _user32.GetAsyncKeyState(vk) & 0x8000}
    h = ("left" in pressed) - ("right" in pressed)
    v = ("up" in pressed) - ("down" in pressed)
    name = {(-1, 0): "left", (1, 0): "right", (0, 1): "up", (0, -1): "down",
            (-1, 1): "up-left", (1, 1): "up-right", (-1, -1): "down-left", (1, -1): "down-right"}
    # h: 1 = left; переставим в (dx, dy), где dx=-1 — влево
    return name.get((-h, v))






def main():
    cam = V380()
    cam.open(hd="--sd" not in sys.argv)
    w, h = cam.width, cam.height
    print(f"поток {w}x{h} @ {cam.fps} fps")

    dec = subprocess.Popen(
        ["ffmpeg", "-loglevel", "error", "-fflags", "nobuffer", "-flags", "low_delay",
         "-f", "h264", "-i", "-", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    snd = subprocess.Popen(
        ["ffplay", "-loglevel", "error", "-nodisp", "-fflags", "nobuffer", "-f", "s16le",
         "-ar", str(AUDIO_RATE), "-ch_layout", "mono", "-i", "-"],
        stdin=subprocess.PIPE)
    latest = [None]
    status = {"err": None, "mute": False}

    def feed():
        started = False
        try:
            for fr in cam.frames():
                if fr.kind == "audio":
                    if not status["mute"] and snd.poll() is None:
                        try:
                            snd.stdin.write(fr.data)
                            snd.stdin.flush()
                        except OSError:
                            pass
                elif started or fr.keyframe:
                    started = True
                    dec.stdin.write(fr.data)
                    dec.stdin.flush()
        except Exception as e:          # noqa: BLE001
            status["err"] = e
        finally:
            try:
                dec.stdin.close()
            except OSError:
                pass

    def read():
        size = w * h * 3
        while True:
            buf = dec.stdout.read(size)
            if len(buf) < size:
                break
            latest[0] = np.frombuffer(buf, np.uint8).reshape(h, w, 3)

    threading.Thread(target=feed, daemon=True).start()
    threading.Thread(target=read, daemon=True).start()

    win = "V380"
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(win, w, h)
    hwnd = _user32.FindWindowW(None, win) if _user32 else None
    moving = None
    light_modes = ["auto", "on", "off"]
    light_i = 0
    while True:
        if latest[0] is not None:
            in_array_img = np.array(latest[0])
            latest[0] = detect_face(in_array_img)
            cv2.imshow(win, latest[0])
        k = cv2.waitKey(15) & 0xFF
        focused = not _user32 or _user32.GetForegroundWindow() == hwnd
        d = held_direction() if focused else None
        if d != moving:
            if d:
                cam.start(d)
            else:
                cam.stop()
            moving = d
        if k == ord("p") and latest[0] is not None:
            name = time.strftime("snap_%Y%m%d_%H%M%S.jpg")
            cv2.imwrite(name, latest[0])
            print("сохранено", name)
        elif k == ord("m"):
            status["mute"] = not status["mute"]
            print("звук:", "выкл" if status["mute"] else "вкл")
        elif k == ord("l"):
            light_i = (light_i + 1) % 3
            cam.light(light_modes[light_i])
            print("подсветка:", light_modes[light_i])
        if status["err"]:
            print("поток прерван:", status["err"])
            break
        if k in (ord("q"), 27) or cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
            break
    cam.close()
    dec.kill()
    snd.kill()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
