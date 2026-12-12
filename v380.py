"""
Локальный клиент камеры V380 (Hamrotte и др.) по родному протоколу, без облака.

TCP 8800: вход, видеопоток (H.264, AES), поворот (PTZ) — как в приложении V380:
камера крутится, пока команда «держится», и останавливается по stop().

    python v380.py discover [сек]        # найти камеры V380 в локальной сети
    python v380.py info                  # проверка входа и потока
    python v380.py play [--sd]           # смотреть в ffplay
    python v380.py record out.h264 [сек] # записать сырой H.264
    python v380.py listen                # слушать микрофон (ffplay)
    python v380.py wav out.wav [сек]     # записать звук в WAV
    python v380.py ptz left 1.5          # повернуть влево на 1.5 с (left/right/up/down)
    python v380.py light on|off|auto     # подсветка (эффект не подтверждён)
    python v380.py color day|night|auto  # режим день (цвет) / ночь (ч/б + ИК)
    python v380.py flip                  # перевернуть картинку на 180° (повтор — вернуть)
    python v380.py config [--show-password]  # прошивка, время, аккаунты, Wi-Fi (+ пароль Wi-Fi)
    python v380.py time [ГГГГ-ММ-ДД ЧЧ:ММ:СС]  # показать / установить время камеры
    python v380.py passwd НОВЫЙ_ПАРОЛЬ   # сменить пароль камеры (1..16 символов)
    python v380.py wifi                  # сети Wi-Fi, которые видит камера
    python v380.py wifi set SSID ПАРОЛЬ  # подключить камеру к другой сети (осторожно!)

Также камера отдаёт RTSP без пароля: rtsp://<ip>:554/live/ch00_1 (720p), ch00_0 (360p).
"""
from __future__ import annotations

import os
import random
import re
import socket
import string
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

from Crypto.Cipher import AES

IP = os.environ.get("V380_IP", "")      # пусто — найти камеру в сети по DEVICE_ID
DEVICE_ID = int(os.environ.get("V380_ID", ""))
USER = os.environ.get("V380_USER", "admin")
PASSWORD = os.environ.get("V380_PASS", "")


PORT = 8800

_STATIC_KEY = b"macrovideo+*#!^@"
_RK_CHARS = (string.ascii_letters + string.digits).encode()
_LOGIN_ERRORS = {1011: "неверный логин", 1012: "неверный пароль", 1018: "неверный device id"}

# PTZ-коды (проверены на камере)
_IDLE = 0x03E8
PTZ_CODES = {           # направление -> (pan, tilt)
    "left": (0x03E9, _IDLE), "right": (0x03EA, _IDLE),
    "up": (_IDLE, 0x03EB), "down": (_IDLE, 0x03EC),
    "up-left": (0x03E9, 0x03EB), "up-right": (0x03EA, 0x03EB),
    "down-left": (0x03E9, 0x03EC), "down-right": (0x03EA, 0x03EC),
}
PTZ_REPEAT = 0.15       # как часто повторять команду, пока «кнопка зажата»

VIDEO_I, VIDEO_P, AUDIO = 0x00, 0x01, 0x16


@dataclass
class Frame:
    kind: str           # "video" | "audio"
    keyframe: bool
    data: bytes         # видео: H.264 Annex-B; аудио: PCM s16le, 8000 Гц, моно


def _recv_exact(s: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("камера закрыла соединение")
        buf += chunk
    return bytes(buf)


_IMA_STEP = [7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55,
             60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
             337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411,
             1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
             5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818,
             18500, 20350, 22385, 24623, 27086, 29794, 32767]
_IMA_IDX = [-1, -1, -1, -1, 2, 4, 6, 8] * 2
AUDIO_RATE = 8000


def ima_adpcm_block(block: bytes) -> bytes:
    """Блок IMA ADPCM (как в WAV, 0x11): int16 предсказатель, u8 индекс шага, u8 0,
    дальше по 2 сэмпла в байте (младший полубайт первый). 256 байт -> 505 сэмплов."""
    p, i = struct.unpack_from("<hB", block)
    i = min(i, 88)
    out = [p]
    for byte in block[4:]:
        for n in (byte & 15, byte >> 4):
            st = _IMA_STEP[i]
            d = st >> 3
            if n & 4:
                d += st
            if n & 2:
                d += st >> 1
            if n & 1:
                d += st >> 2
            p = max(-32768, min(32767, p - d if n & 8 else p + d))
            i = max(0, min(88, i + _IMA_IDX[n]))
            out.append(p)
    return struct.pack(f"<{len(out)}h", *out)


def _password_block(pw: bytes) -> bytes:
    rk = bytes(random.choice(_RK_CHARS) for _ in range(16))
    c1 = AES.new(_STATIC_KEY, AES.MODE_ECB).encrypt(pw + b"\0" * (16 - len(pw) % 16))
    return rk + AES.new(rk, AES.MODE_ECB).encrypt(c1)


def _password_block_v2(pw: bytes) -> bytes:
    """Как в HS_DeviceNVConfig (смена пароля): каждый проход AES дополняет нулями до кратного 16,
    а если данные уже кратны 16 — добавляет целый нулевой блок. Сначала ключ K, потом rk."""
    rk = bytes(random.choice(_RK_CHARS) for _ in range(16))
    data = pw
    for key in (_STATIC_KEY, rk):
        data += b"\0" * (16 - len(data) % 16)
        data = AES.new(key, AES.MODE_ECB).encrypt(data)
    return rk + data


@dataclass
class FoundCamera:
    device_id: int
    ip: str
    port: int           # родной протокол (обычно 8800)
    mac: str
    netmask: str
    gateway: str
    raw: str            # ответ целиком: NVDEVRESULT^200^mac^ip^mask^gw^...^port^...^devid^...


DISCOVERY_PORT, DISCOVERY_REPLY_PORT = 10008, 10009


def _broadcast_addrs() -> list[str]:
    addrs = {"255.255.255.255"}
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not ip.startswith("127."):
                addrs.add(ip.rsplit(".", 1)[0] + ".255")   # для /24 — типично для дома
    except OSError:
        pass
    return sorted(addrs)


def discover(timeout: float = 3.0, device_id: int | None = None) -> list[FoundCamera]:
    """Найти камеры V380 в локальной сети (как «Поиск» в приложении).

    Широковещательный UDP `NVDEVSEARCH^100` на порт 10008; камеры отвечают строкой
    `NVDEVRESULT^200^...` на порт 10009 (не на порт отправителя). С device_id —
    возвращает, как только нашлась эта камера."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.bind(("0.0.0.0", DISCOVERY_REPLY_PORT))
    s.settimeout(0.3)
    found: dict[int, FoundCamera] = {}
    try:
        deadline = time.time() + timeout
        next_send = 0.0
        while time.time() < deadline:
            if time.time() >= next_send:                 # UDP теряется — повторяем раз в секунду
                for dst in _broadcast_addrs():
                    try:
                        s.sendto(b"NVDEVSEARCH^100", (dst, DISCOVERY_PORT))
                    except OSError:
                        pass
                next_send = time.time() + 1.0
            try:
                data, (src, _) = s.recvfrom(2048)
            except socket.timeout:
                continue
            f = data.decode("ascii", "replace").strip("\0 \r\n").split("^")
            if f[0] != "NVDEVRESULT" or len(f) < 13:
                continue
            try:
                cam = FoundCamera(device_id=int(f[12]), ip=f[3] or src, port=int(f[9]),
                                  mac=f[2], netmask=f[4], gateway=f[5], raw="^".join(f))
            except ValueError:
                continue
            found[cam.device_id] = cam
            if device_id is not None and cam.device_id == device_id:
                break
    finally:
        s.close()
    return list(found.values())


class V380:
    def __init__(self, ip: str = IP, device_id: int = DEVICE_ID,
                 user: str = USER, password: str = PASSWORD, port: int = PORT):
        self.ip, self.device_id, self.user, self.password, self.port = ip, device_id, user, password, port
        self.ticket = 0
        self.width = self.height = self.fps = 0
        self._s: socket.socket | None = None
        self._aes = None
        self._send_lock = threading.Lock()
        self._ptz_dir: str | None = None
        self._ptz_thread: threading.Thread | None = None
        self._drain_thread: threading.Thread | None = None

    # ------------------------------------------------------------ сеть ---
    def locate(self, timeout: float = 4.0) -> str:
        """Найти IP камеры по device_id (широковещательный поиск) и запомнить его."""
        for cam in discover(timeout, self.device_id):
            if cam.device_id == self.device_id:
                self.ip, self.port = cam.ip, cam.port
                return self.ip
        raise ConnectionError(f"камера {self.device_id} не найдена в сети "
                              f"(VPN? другая подсеть? задайте V380_IP)")

    def _connect(self) -> socket.socket:
        if not self.ip:
            self.locate()
        s = socket.create_connection((self.ip, self.port), timeout=5)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return s

    def login(self) -> int:
        """Вход; возвращает тикет сессии."""
        req = struct.pack("<iIBII", 1167, 1022, 0x1F, 1, self.device_id)
        req += b"\0" * 32 + self.user.encode()[:32].ljust(32, b"\0")
        req += _password_block(self.password.encode())
        s = self._connect()
        try:
            s.sendall(req.ljust(256, b"\0"))
            rep = _recv_exact(s, 256)
        finally:
            s.close()
        cmd, result = struct.unpack_from("<ii", rep, 0)
        if cmd != 1168 or result != 1001:
            raise PermissionError(f"вход не удался: cmd={cmd} "
                                  f"{_LOGIN_ERRORS.get(result, result)}")
        self.ticket = struct.unpack_from("<I", rep, 13)[0]
        key = struct.pack("<IQI", self.ticket, 0x618123462C14795C, 0x82800DF0)
        self._aes = AES.new(key, AES.MODE_ECB)
        return self.ticket

    def open(self, hd: bool = True, fps: int = 20) -> None:
        """Вход + открытие потока. После этого работают frames() и PTZ."""
        self.login()
        s = self._connect()
        s.sendall(struct.pack("<iIIHIIIII", 301, self.device_id, 0, fps, self.ticket,
                              0, 0x1001, 1 if hd else 0, 0).ljust(256, b"\0"))
        rep = s.recv(256)
        cmd, res = struct.unpack_from("<ii", rep, 0)
        if cmd != 401 or res not in (402, 1001):
            s.close()
            raise ConnectionError(f"поток отклонён: cmd={cmd} res={res}")
        self.fps = struct.unpack_from("<H", rep, 8)[0]
        self.width, self.height = struct.unpack_from("<ii", rep, 10)
        s.sendall(struct.pack("<ii", 303, res).ljust(256, b"\0"))
        s.settimeout(10)
        self._s = s

    def close(self) -> None:
        self.stop()
        s, self._s = self._s, None
        if s:
            try:
                s.close()
            except OSError:
                pass

    def __enter__(self):
        if not self._s:
            self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    # ----------------------------------------------------------- видео ---
    def _decrypt(self, payload: bytes) -> bytes:
        b = bytearray(payload)
        o = 0
        while o + 64 <= len(b):          # шифруются 64 байта из каждых 80
            b[o:o + 64] = self._aes.decrypt(bytes(b[o:o + 64]))
            o += 80
        return bytes(b)

    def frames(self):
        """Генератор Frame. Читать нужно постоянно, иначе буфер сокета переполнится."""
        s = self._s
        parts: dict[tuple[int, int], dict[int, bytes]] = {}
        while self._s is s and s is not None:
            hdr = _recv_exact(s, 12)
            magic, typ, idx, total, cur, ln = struct.unpack_from("<BBBHHH", hdr)
            if magic not in (0x7F, 0x1F, 0x6F) or ln > 500:
                hdr = self._resync(s, hdr)
                magic, typ, idx, total, cur, ln = struct.unpack_from("<BBBHHH", hdr)
            body = _recv_exact(s, ln) if ln else b""
            if magic != 0x7F or total == 0 or cur >= total:
                continue
            p = parts.setdefault((typ, idx), {})
            p[cur] = body
            if len(p) < total:
                continue
            del parts[(typ, idx)]
            if len(parts) > 32:
                parts.clear()
            data = b"".join(p[i] for i in range(total))
            if typ in (VIDEO_I, VIDEO_P) and len(data) > 16:
                yield Frame("video", typ == VIDEO_I, self._decrypt(data[16:]))
            elif typ == AUDIO and len(data) >= 32:
                # аудио шифруется целиком (AES-ECB тем же ключом), внутри — IMA ADPCM
                body = data[16:]
                body = self._aes.decrypt(body[:len(body) // 16 * 16])
                yield Frame("audio", False, ima_adpcm_block(body))

    @staticmethod
    def _resync(s: socket.socket, buf: bytes) -> bytes:
        while True:
            buf = buf[1:] + _recv_exact(s, 1)
            m, _, _, t, c, l = struct.unpack_from("<BBBHHH", buf)
            if m == 0x7F and 0 < t and c < t and l <= 500:
                return buf

    def drain(self) -> None:
        """Читать поток в фоне впустую (если нужен только PTZ)."""
        def run():
            try:
                while self._s:
                    if not self._s.recv(65536):
                        break
            except OSError:
                pass
        self._drain_thread = threading.Thread(target=run, daemon=True)
        self._drain_thread.start()

    # ------------------------------------------------------------- PTZ ---
    def _send(self, pkt: bytes) -> None:
        if not self._s:
            raise RuntimeError("сначала open()")
        with self._send_lock:
            self._s.sendall(pkt)

    def _ptz_packet(self, pan: int, tilt: int) -> bytes:
        return b"\xAA\0\0\0" + struct.pack("<HHHH", _IDLE, _IDLE, pan, tilt) + b"\0\0\x01\0"

    def start(self, direction: str) -> None:
        """Начать поворот (как нажать и держать кнопку). Остановить — stop()."""
        if direction not in PTZ_CODES:
            raise ValueError(f"направление: {', '.join(PTZ_CODES)}")
        self._ptz_dir = direction
        if self._ptz_thread and self._ptz_thread.is_alive():
            return

        def run():
            while self._ptz_dir and self._s:
                try:
                    self._send(self._ptz_packet(*PTZ_CODES[self._ptz_dir]))
                except (OSError, RuntimeError, KeyError):
                    break
                time.sleep(PTZ_REPEAT)
        self._ptz_thread = threading.Thread(target=run, daemon=True)
        self._ptz_thread.start()

    def stop(self) -> None:
        """Отпустить кнопку."""
        was = self._ptz_dir
        self._ptz_dir = None
        if self._ptz_thread:
            self._ptz_thread.join(1)
            self._ptz_thread = None
        if was and self._s:
            try:
                self._send(self._ptz_packet(_IDLE, _IDLE))
            except OSError:
                pass

    def move(self, direction: str, seconds: float = 0.5) -> None:
        """Повернуть на заданное время. Камера не реагирует на импульсы короче ~0.4 с."""
        self.start(direction)
        try:
            time.sleep(seconds)
        finally:
            self.stop()

    def light(self, mode: str) -> None:
        """Подсветка (команда 0xC4): on | off | auto. Эффект на этой модели не подтверждён."""
        v = {"on": 0x03E9, "off": 0x03EA, "auto": 0x03EB}[mode]
        self._send(struct.pack("<II", 0xC4, v) + b"\0\x01" + b"\0" * 6)

    def color(self, mode: str) -> None:
        """Режим изображения (0xC5): day — цвет, night — ч/б с ИК (проверено), auto — по датчику."""
        v = {"day": 0x03E9, "night": 0x03EA, "auto": 0x03EB}[mode]
        self._send(struct.pack("<II", 0xC5, v) + b"\0\x01" + b"\0" * 6)

    def flip(self) -> None:
        """Перевернуть изображение на 180° (0xBE, переключатель; проверено)."""
        self._send(b"\xBE\0\0\0" + struct.pack("<H", _IDLE) + b"\0" * 10)

    # ------------------------------------------- конфигурация (TCP 8800) ---
    # Отдельное соединение на каждый запрос: [cmd u32][devid u32][0x14][ticket u32][тело...]
    # до 256 байт; ответ: [cmd+100 u32][1001 = OK u32]... Нужен тикет из login().
    def _cfg(self, cmd: int, body: bytes = b"", size: int = 256, ver: int = 0x14) -> bytes:
        if not self.ticket:
            self.login()
        s = self._connect()
        try:
            pkt = struct.pack("<IIBI", cmd, self.device_id, ver, self.ticket) + body
            s.sendall(pkt.ljust(size, b"\0"))
            rep = _recv_exact(s, 8)            # ответы бывают 32 и 256+ байт
            s.settimeout(0.5)
            try:                                     # некоторые ответы длиннее 256
                while True:
                    more = s.recv(4096)
                    if not more:
                        break
                    rep += more
            except OSError:
                pass
        finally:
            s.close()
        rc, res = struct.unpack_from("<ii", rep)
        if rc != cmd + 100 or res != 1001:
            raise RuntimeError(f"команда {cmd}: ответ {rc}, результат {res}")
        return rep

    @staticmethod
    def _strings(b: bytes) -> list[str]:
        return [m.decode() for m in re.findall(rb"[\x20-\x7e]{3,}", b)]

    def version(self) -> dict:
        """Версии прошивки (319)."""
        st = self._strings(self._cfg(319)[9:])
        keys = ("app", "app_date", "kernel", "kernel_date", "hardware", "hardware_date")
        return dict(zip(keys, st))

    def accounts(self) -> list[str]:
        """Пользователи камеры (317). Пароли камера не отдаёт."""
        rep = self._cfg(317)
        return [rep[21 + 21 * i:42 + 21 * i].split(b"\0")[0].decode()
                for i in range(min(rep[9], 5))]

    def get_time(self) -> str:
        """Время камеры (315)."""
        return self._strings(self._cfg(315)[9:])[0]

    def set_time(self, when: str | None = None) -> None:
        """Установить время (314), 'ГГГГ-ММ-ДД ЧЧ:ММ:СС'; по умолчанию — время ПК. Не проверено."""
        when = when or time.strftime("%Y-%m-%d %H:%M:%S")
        cur = self._cfg(315)
        # тело — как в ответе 315: [4 байта][строка даты 32][хвост: часовой пояс и т.п.]
        self._cfg(314, cur[9:13] + when.encode().ljust(32, b"\0") + cur[45:120])

    def all_config(self) -> dict:
        """Сводная конфигурация (365). Камера отдаёт SSID и пароль Wi-Fi открытым текстом!"""
        st = self._strings(self._cfg(365))
        out = {"strings": st}
        if len(st) >= 3:
            out.update(device=st[0], wifi_ssid=st[1], wifi_password=st[2])
        return out

    def set_password(self, new_password: str, user: str | None = None) -> None:
        """Сменить пароль (318 -> 418, как приложение). Проверено установкой того же пароля:
        камера приняла его, вход после этого работает. Запомните новый пароль — забытый
        возвращается только сбросом кнопкой на камере."""
        name = (user or self.user).encode()[:32].ljust(32, b"\0")
        pw = new_password.encode()
        if not 0 < len(pw) <= 16:
            raise ValueError("пароль 1..16 символов")
        self._cfg(318, name + _password_block_v2(pw))  # rk(16) + AES_rk(AES_K(pw)) = 48 байт
        self.password = new_password

    # ------------------------------------------------------------ Wi-Fi ---
    # Из приложения V380 Pro (com.macrovideo.sdk.setting.DeviceNetworkSetting).
    WIFI_MODE_AP, WIFI_MODE_STATION = 1001, 1002

    def wifi_scan(self, timeout: float = 25) -> list[str]:
        """Сети, которые видит камера (310 -> ответы 410 по одному на сеть; 510 — «ещё ищу»)."""
        if not self.ticket:
            self.login()
        s = self._connect()
        s.sendall(struct.pack("<IIBI", 310, self.device_id, 1, self.ticket).ljust(256, b"\0"))
        nets: dict[int, str] = {}
        total = None
        buf = b""
        t0 = time.time()
        s.settimeout(1.0)
        try:
            while time.time() - t0 < timeout and (total is None or len(nets) < total):
                try:
                    chunk = s.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= 256:
                    r, buf = buf[:256], buf[256:]
                    cmd, cnt, idx = struct.unpack_from("<iii", r)
                    if cmd == 410 and cnt > 0:
                        total = cnt
                        nets[idx] = r[44:108].split(b"\0")[0].decode("utf-8", "replace")
        finally:
            s.close()
        return [nets[i] for i in sorted(nets)]

    def set_wifi(self, ssid: str, password: str, mode: int = WIFI_MODE_STATION) -> None:
        """Подключить камеру к другой сети Wi-Fi (320 -> 420), как «Настройки сети» в приложении.
        Пакет: [320][devid][1][тикет][режим][SSID @17, UTF-8, ≤64][пароль @81, GBK, ≤32].
        Проверено: та же сеть -> камера ~16 с вне сети и возвращается.
        ВНИМАНИЕ: при неверных данных камера пропадёт из сети — поможет только сброс кнопкой."""
        sb, pb = ssid.encode("utf-8"), password.encode("gbk")
        if not 0 < len(sb) <= 63 or len(pb) > 63:
            raise ValueError("SSID 1..63 байт, пароль до 63 байт")
        body = struct.pack("<I", mode) + sb.ljust(64, b"\0") + pb
        self._cfg(320, body, ver=1)


# ---------------------------------------------------------------- CLI ---
def main(argv: list[str]) -> None:
    cmd = argv[1] if len(argv) > 1 else "help"
    cam = V380()
    if cmd == "discover":
        cams = discover(float(argv[2]) if len(argv) > 2 else 3.0)
        for c in cams:
            print(f"{c.device_id:<10} {c.ip:<15} порт {c.port}  MAC {c.mac}  шлюз {c.gateway}")
        print(f"найдено: {len(cams)}")
    elif cmd == "info":
        cam.open()
        print(f"вход OK, тикет {cam.ticket}; поток {cam.width}x{cam.height} @ {cam.fps} fps")
        n = 0
        for fr in cam.frames():
            if fr.kind == "video":
                print("кадр", "I" if fr.keyframe else "P", len(fr.data), fr.data[:6].hex())
                n += 1
                if n >= 5:
                    break
        cam.close()
    elif cmd in ("play", "record"):
        cam.open(hd="--sd" not in argv)
        limit = float(argv[3]) if cmd == "record" and len(argv) > 3 else None
        t0 = time.time()
        if cmd == "record":
            sink = open(argv[2], "wb")
        else:
            sink = subprocess.Popen(
                ["ffplay", "-loglevel", "error", "-fflags", "nobuffer", "-flags", "low_delay",
                 "-framedrop", "-f", "h264", "-window_title", "V380", "-i", "-"],
                stdin=subprocess.PIPE).stdin
        started = False
        try:
            for fr in cam.frames():
                if fr.kind != "video" or not (started or fr.keyframe):
                    continue
                started = True
                sink.write(fr.data)
                if limit and time.time() - t0 > limit:
                    break
        except (BrokenPipeError, OSError, KeyboardInterrupt):
            pass
        finally:
            cam.close()
            try:
                sink.close()
            except OSError:
                pass
    elif cmd in ("listen", "wav"):
        import wave
        cam.open(hd=False)
        limit = float(argv[3]) if cmd == "wav" and len(argv) > 3 else None
        t0 = time.time()
        if cmd == "wav":
            w = wave.open(argv[2], "wb")
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(AUDIO_RATE)
            write, done = w.writeframes, w.close
        else:
            p = subprocess.Popen(["ffplay", "-loglevel", "error", "-nodisp", "-fflags", "nobuffer",
                                  "-f", "s16le", "-ar", str(AUDIO_RATE), "-ch_layout", "mono",
                                  "-i", "-"], stdin=subprocess.PIPE)
            write, done = p.stdin.write, p.stdin.close
        try:
            for fr in cam.frames():
                if fr.kind == "audio":
                    write(fr.data)
                if limit and time.time() - t0 > limit:
                    break
        except (BrokenPipeError, OSError, KeyboardInterrupt):
            pass
        finally:
            cam.close()
            try:
                done()
            except OSError:
                pass
    elif cmd == "ptz":
        cam.open(hd=False)
        cam.drain()
        cam.move(argv[2], float(argv[3]) if len(argv) > 3 else 1.0)
        time.sleep(0.2)
        cam.close()
    elif cmd in ("light", "color", "flip"):
        cam.open(hd=False)
        cam.drain()
        getattr(cam, cmd)(*argv[2:3])
        time.sleep(0.3)
        cam.close()
    elif cmd == "config":
        cam.login()
        for k, v in cam.version().items():
            print(f"{k:14} {v}")
        print(f"{'time':14} {cam.get_time()}")
        print(f"{'accounts':14} {', '.join(cam.accounts())}")
        c = cam.all_config()
        print(f"{'device':14} {c.get('device')}")
        print(f"{'wifi_ssid':14} {c.get('wifi_ssid')}")
        if "--show-password" in argv:
            print(f"{'wifi_password':14} {c.get('wifi_password')}")
        else:
            print(f"{'wifi_password':14} *** (показать: config --show-password)")
    elif cmd == "wifi":
        cam.login()
        if len(argv) > 2 and argv[2] == "set":
            ssid, pw = argv[3], argv[4]
            visible = cam.wifi_scan()
            if ssid not in visible and "--force" not in argv:
                sys.exit(f"камера не видит сеть {ssid!r} (видит: {visible}); --force, чтобы всё равно")
            cam.set_wifi(ssid, pw)
            print(f"камера приняла сеть {ssid!r}; она переподключится — её IP может смениться")
        else:
            for n in cam.wifi_scan():
                print(n)
    elif cmd == "passwd":
        new = argv[2]
        cam.login()
        cam.set_password(new)
        V380(password=new).login()               # проверка: вход с новым паролем
        print("пароль изменён и проверен входом. Не забудьте V380_PASS / PASSWORD в коде.")
    elif cmd == "time":
        cam.login()
        if len(argv) > 2:
            cam.set_time(" ".join(argv[2:4]))
        print(cam.get_time())
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv)
