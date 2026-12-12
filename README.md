# Камера Hamrotte / V380 — локально, без облака

[English](#english)

Реализация подключения к камере Hamrotte / V380 локально без интернета

Тестировалось только для Windows 11

![Hamrotte / V380](./img-camera.jpg "Текст подсказки")

## Установка

Windows
```powershell
python -m venv .venv
.venv\Scripts\activate.ps1
pip install -r requirements.txt
```

Linux
```bash
python -m venv .venv
.venv\bin\activate
pip install -r requirements.txt
```

Нужен `ffmpeg`/`ffplay` в PATH.

## Использование

```bash
python v380.py discover     # найти камеры V380 в сети (IP, MAC, device id)
python viewer.py            # окно со звуком: стрелки/WASD — поворот, M — звук
python v380.py play         # просто видео в ffplay
python v380.py listen       # только звук
python v380.py record out.h264 30
python v380.py wav out.wav 30
python v380.py ptz left 1.5
python v380.py flip         # перевернуть картинку (повтор — вернуть)
python v380.py color night  # day | night | auto
python v380.py config       # прошивка, время, пользователи, Wi-Fi
python v380.py wifi         # сети, которые видит камера
python v380.py wifi set SSID ПАРОЛЬ   # перевести камеру на другую сеть (проверено)
```

## Сетевое взаимодействие

| Порт | Что | Примечание |
|---|---|---|
| 8800 | родной протокол V380 | вход, видео (H.264, AES-128), PTZ — используется в `v380.py` |
| 554  | RTSP | `rtsp://<ip>:554/live/ch00_1` (720p), `ch00_0` (360p) — **без пароля** |
| 8899 | ONVIF | PTZ есть, но Stop игнорируется (камера доезжает ~4 с) — поэтому не используется |
| 9800 | ? | был открыт однажды, не исследован |

Полное описание протокола — в [PROTOCOL.md](PROTOCOL.md): вход, видео (H.264, AES), звук
(IMA ADPCM, AES), команды поворота/переворота/режима день-ночь, конфигурация (версия, время,
пользователи, смена пароля, Wi-Fi, SD-карта), обновление прошивки.

## Важно

* RTSP и ONVIF работают **без пароля** — любой в локальной сети может смотреть и крутить камеру.
* Команда конфигурации 365 отдаёт **пароль Wi-Fi открытым текстом** всем, кто знает пароль камеры.
* Задать IP вручную: переменная `V380_IP`.


# English

## Hamrotte / V380 Camera — Local Access (No Cloud)

Connecting to a Hamrotte / V380 camera locally, without an internet connection.

Tested only for Windows 11

## Installation

Windows
```powershell
python -m venv .venv
.venv\Scripts\activate.ps1
pip install -r requirements.txt
```

Linux
```bash
python -m venv .venv
.venv\bin\activate
pip install -r requirements.txt
```

`ffmpeg`/`ffplay` must be in your system PATH.

## Usage

```bash
python v380.py discover     # discover V380 cameras on the network (IP, MAC, device ID)
python viewer.py            # window with audio: arrow keys/WASD to pan/tilt, M to toggle audio
python v380.py play         # stream video via ffplay
python v380.py listen       # stream audio only
python v380.py record out.h264 30
python v380.py wav out.wav 30
python v380.py ptz left 1.5
python v380.py flip         # flip the image (run again to revert)
python v380.py color night  # day | night | auto
python v380.py config       # firmware, time, users, Wi-Fi settings
python v380.py wifi         # list Wi-Fi networks detected by the camera
python v380.py wifi set SSID PASSWORD   # connect the camera to a different Wi-Fi network (verified)
```

## Network Communication

| Port | Purpose | Notes |
|---|---|---|
| 8800 | Native V380 protocol | Login, video (H.264, AES-128), PTZ — used in `v380.py` |
| 554  | RTSP | `rtsp://<ip>:554/live/ch00_1` (720p), `ch00_0` (360p) — **no password required** |
| 8899 | ONVIF | PTZ is supported, but the "Stop" command is ignored (the camera continues moving for ~4 seconds) — therefore, it is not used |
| 9800 | ? | Observed open once; not investigated further |

A full protocol description can be found in [PROTOCOL.md](PROTOCOL.md): login, video (H.264, AES), audio
(IMA ADPCM, AES), pan/tilt/day-night mode commands, configuration (version, time,
users, password changes, Wi-Fi, SD card), and firmware updates.

## Important

* RTSP and ONVIF operate **without a password** — anyone on the local network can view the feed and control the camera's movement.
* Configuration command 365 returns the **Wi-Fi password in plain text** to anyone who knows the camera's password.
* To set the IP address manually, use the `V380_IP` variable.