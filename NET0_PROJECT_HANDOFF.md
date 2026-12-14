# NET0 (Clamor Mesh) — Project Handoff

## 1. Project Architecture & Tech Stack

**Data flow:**
`Sender Phone (Wi-Fi AP NET0-1)` → `Node 1 (ESP32 Access + Relay)` → *(ESP-NOW v2)* → `Gateway (Node 0, ESP32)` → *(BLE GATT)* → `FastAPI Backend` → `SQLite (local) / PostgreSQL (Render)` → `React Responder Portal`

- **Firmware (`net0-firmware/`):** PlatformIO (`PlatformIO Core 6.2.0`), `pioarduino` (`espressif32 @ 61.4.0`, `framework-arduinoespressif32 @ 4.0.0`, ESP-NOW v2, `WIFI_CHANNEL = 6`), `board = esp32dev` (ESP32 DevKit V1), LittleFS web portal (`data/`), Arduino-ESP32 `<BLE.h>` (with legacy `<BLEDevice.h>` `#if __has_include` fallback).
- **Backend (`portal-end/backend/`):** Python 3.15 (`venv/`), FastAPI + Uvicorn, SQLAlchemy 2 + Alembic, SQLite default (`portal.db`) with `postgres://` / `postgresql://` normalized to `postgresql+psycopg://` (`psycopg[binary]` in `requirements.txt`), `bleak` for local BLE (`ENABLE_BLE=1` locally, `0` on Render), `google-genai` (optional AI clustering/prioritization).
- **Frontend (`portal-end/responder-portal/`):** React 19, TypeScript 6, Vite 8 (`npm run dev` proxies `/api` → `http://127.0.0.1:8000`), Leaflet + `leaflet.heat`, `oxlint`.

---

## 2. Hardware, COM Ports & Firmware Status

- **Hardware:** 2 × ESP32 DevKit V1 (`ESP32-D0WD-V3 rev v3.1`, 4 MB flash).
- **Detected USB-UART Ports:**
  - **`COM5` — Gateway (`NODE_ID=0`, env `gateway`):** `MAC B8:BB:11:57:69:4C`, BLE MAC `B8:BB:11:57:69:4E`, `NEIGHBORS="1,2"`, `huge_app.csv` partition (`55.7%` flash, `22.8%` RAM).
  - **`COM6` — Node 1 (`NODE_ID=1`, env `node1`):** `MAC B8:BB:11:58:85:A8`, `NEIGHBORS="0,3"`, `littlefs` (`88.9%` flash, `19.1%` RAM).
  - *(Note: `COM3`/`COM4` are unrelated Windows Bluetooth SPP ports; `node2`–`node5` envs exist in `platformio.ini` for multi-hop expansion.)*
- **Default Node Indicators (`include/packet.h`, overridable via `build_flags`):**
  - `PIN_LED_GREEN = 2` (mesh connected / ACK double-flash)
  - `PIN_LED_RED = 4` (mesh disconnected / 3× SOS flash)
  - `PIN_BUZZER = 18` (non-blocking 3-beep alert on Node 1; disabled on Gateway)
- **LittleFS & TLS Cert:** `net0-firmware/data/cert.pem` & `data/key.pem` (ECDSA P-256, SAN `IP:192.168.4.1,DNS:net0.local`) are generated, gitignored (`data/*.pem`), and uploaded to `COM6` (`node1 -t uploadfs`).

---

## 3. Important File Paths & Implemented Features

### Firmware (`net0-firmware/`)
- `platformio.ini` — Board envs (`gateway`, `node1`–`node5`), `NODE_ID`, `NEIGHBORS`, `huge_app.csv` / `littlefs`.
- `include/packet.h` — Shared packed `Packet` v7 (`sizeof(Packet) == 537`, `NET0_MAGIC 0x4E30`), packet types (`1=REPORT`, `2=USER_REPLY`, `3=HEARTBEAT`, `4=ACK`, `5=MESSAGE`), retry/flood constants, GPIO pin defaults.
- `include/mesh.h` — ESP-NOW v2 init (`randomSeed(esp_random())`), `rxQueue`, neighbor filter & MAC table (`live[]`, `35s` timeout), separate heartbeat (`seenHbKeys[32]`) & packet (`seenKeys[64]`) dedup, SOS alert dedup (`seenSosAlertIds[32]` keyed on `msg_id` only), non-blocking LED/buzzer state machine.
- `src/node/main.cpp`, `src/node/node.h` — Wi-Fi AP `NET0-<id>`, captive DNS, retry queue (`MAX_PENDING=8`, backoff `3s→6s→12s→15s`, max 255 attempts), 16-line RAM `chat[]` log, mesh forwarding with loop prevention (`inPath()`).
- `src/node/web.cpp` — HTTP (:80) + HTTPS (:443) servers (`/`, `/whoami`, `/send`, `/status`, `/reply`, `/messages`), NVS `users` MAC→`user_id` persistence, `Connection: close` on HTTPS (`maybeCloseHttps`), `http.max_open_sockets=3`, `https.httpd.max_open_sockets=2`, heap/TLS session diagnostics (`logHeapStats`, `httpsUserCb`).
- `data/{index.html,app.js,style.css}` — Captive-portal SOS form, HTTPS GPS link/watchPosition, `/status` & `/messages` polling.
- `scripts/make_cert.sh` — Self-signed ECDSA P-256 cert generator (`MSYS_NO_PATHCONV=1` for Git Bash on Windows).
- `src/gateway/main.cpp`, `src/gateway/bluetooth.cpp`, `src/gateway/backend_codec.h` — BLE GATT server (`Gateway-Node`, service `7b2f3a91-8c64-4f2e-a7d1-91c8e7b5d421`, char `a12b3c45-6789-4def-8123-456789abcdef`), MTU chunking, 32-entry `acked[]` cache, `ACK_SENDS=3` / `MESSAGE_SENDS=3` flooding, `30s` radio watchdog, Wi-Fi/BLE coex (`ESP_COEX_PREFER_WIFI`).

### Backend & Frontend (`portal-end/`)
- `portal-end/backend/main.py` — Lifespan setup, `ENABLE_BLE` background BLE task, `SEED_DEMO_DATA` guard (`0` by default), `_offline_sweep` (`35s` node timeout), CORS & routers.
- `portal-end/backend/database.py` — SQLite default (`sqlite:///./portal.db`), `postgresql+psycopg://` normalization, shared `utcnow()`.
- `portal-end/backend/packets/{esp_manager.py,packet_codec.py,packet_handler.py,serial_schema.py}` — `BleakClient` auto-reconnect, MTU-chunked downlink writes, `feed_frames` reassembly, binary codec (`Report` 705 B, `UserReply` 422 B, `Heartbeat` 23 B, `Ack` 8 B, `Message` 440 B), `GATEWAY_ID = 0`.
- `portal-end/backend/models/{user.py,node.py,report.py,message.py}` & `portal-end/backend/routes/{reports.py,messages.py,nodes.py,users.py,stats.py,ai.py,debug.py}` — REST APIs + shared `upsert_user()`.
- `portal-end/responder-portal/src/api/{client.ts,messages.ts,reports.ts,nodes.ts,agent.ts}` — Dashboard API client with `/api/health` discovery.

---

## 4. Verified vs. Untested Functionality

### Verified
- **Firmware build & flash:** `gateway` (`COM5`) and `node1` + LittleFS (`COM6`) compile (`PLATFORMIO_OFFLINE=1`, exit `0`) and flash with verified hashes.
- **ESP32 startup & ESP-NOW discovery (`115200` logs):**
  - Gateway boots ESP-NOW v2, advertises BLE as `Gateway-Node`, enables Wi-Fi coex, learns Node 1 (`B8:BB:11:58:85:A8`, RSSI `-16` to `-18`), logs `[mesh] connected (1 live neighbor)`.
  - Node 1 boots ESP-NOW v2, AP `NET0-1`, HTTP (`:80`), HTTPS (`:443` at `https://192.168.4.1/`), learns Gateway (`B8:BB:11:57:69:4C`), logs `[mesh] connected (1 live neighbor)`.
- **Local BLE discovery:** `esp_manager.find_esp32()` discovered `Gateway-Node B8:BB:11:57:69:4E` from the laptop.
- **Backend & Frontend software checks:** `pytest -v` (`2/2` passed), `py_compile`, `TestClient` API smoke checks (`/`, `/api/health`, `/api/reports`, `/api/messages/send`, etc.), binary codec/chunking unit checks, `oxlint src` (`0` errors), and `tsc -b && vite build` (`dist/` built).

### Untested (Hardware-Dependent)
- **Repeated HTTPS connections on `NET0-1`:** Node 1 was updated to fix `mbedtls_ssl_setup -0x008D` (`free_8bit=112,636 B` at boot; capped `https.httpd.max_open_sockets=2`, `http.max_open_sockets=3`, added `Connection: close`), **but repeated phone/browser HTTPS requests have not yet been tested** because the laptop's single Wi-Fi stays on internet.
- **Phone GPS fix** over `https://192.168.4.1/`.
- **Live end-to-end packet flow:** `Phone → Node 1 → Gateway → BLE → FastAPI → Dashboard` (uplink SOS, `PKT_ACK`, and downlink responder messages).
- **Physical LEDs & Buzzer:** Green/Red LED transitions and buzzer audio alerts on wired pins.
- **Render / PostgreSQL:** `psycopg[binary]` is in `requirements.txt` but not installed in local `venv/` (local uses SQLite).

---

## 5. Current Bugs & Pending Work

1. **HTTPS stability under real phone browser load:** Verify `[mem] tls_sess_create` / `tls_sess_close` on `COM6` while loading `https://192.168.4.1/` repeatedly; confirm `-0x008D` (`PSA_ERROR_INSUFFICIENT_MEMORY`) / `ERR_CONNECTION_RESET` does not recur.
2. **`pioarduino` online dependency check:** Running `pio` without `PLATFORMIO_OFFLINE=1` fails in `espressif32/builder/penv_setup.py` (`uv pip install` exit code `2`); use `$env:PLATFORMIO_OFFLINE = "1"`.
3. **Downlink dispatch delivery confirmation:** `PKT_MESSAGE` (type 5) currently has no `msg_id` from backend and no return ACK from Node 1 / phone back to the Dashboard (see Section 7).
4. **Optional local PostgreSQL:** Install `psycopg[binary]` into `portal-end/backend/venv` only if connecting locally to a PostgreSQL `DATABASE_URL`.

---

## 6. Exact Commands to Run Monitors, Backend & Frontend

**Gateway Serial Monitor (`COM5`):**
```powershell
$env:PLATFORMIO_OFFLINE = "1"
& "$env:USERPROFILE\.platformio\penv\Scripts\pio.exe" device monitor -b 115200 -p COM5
```

**Node 1 Serial Monitor (`COM6`):**
```powershell
$env:PLATFORMIO_OFFLINE = "1"
& "$env:USERPROFILE\.platformio\penv\Scripts\pio.exe" device monitor -b 115200 -p COM6
```

**Reflash Firmware / LittleFS (only if code changes):**
```powershell
$env:PLATFORMIO_OFFLINE = "1"
cd net0-firmware
& "$env:USERPROFILE\.platformio\penv\Scripts\pio.exe" run -e gateway -t upload --upload-port COM5
& "$env:USERPROFILE\.platformio\penv\Scripts\pio.exe" run -e node1 -t upload --upload-port COM6
& "$env:USERPROFILE\.platformio\penv\Scripts\pio.exe" run -e node1 -t uploadfs --upload-port COM6
```

**FastAPI Backend (`ENABLE_BLE=1`, `SEED_DEMO_DATA=0` in local `.env`):**
```powershell
cd portal-end\backend
.\venv\Scripts\uvicorn.exe main:app --host 0.0.0.0 --port 8000
```

**React Responder Frontend (`http://localhost:5173`):**
```powershell
cd portal-end\responder-portal
npm.cmd run dev
```

---

## 7. Next Task: Two-Way Dispatch Confirmation + Delivery Acknowledgement

Implement end-to-end dispatch confirmation across:
`Dashboard → Backend → BLE → Gateway → ESP-NOW → Node 1 → Sender Phone` **plus return delivery acknowledgement** back to `Node 1 → Gateway → BLE → Backend → Dashboard`.

### Current Gap to Address
- `POST /api/messages/send` (`routes/messages.py`) creates a `Message` row (`msg_id=None`, `direction="downlink"`, `status="sent"` or `"pending"`) and encodes `[type=5, target_node, user_id, reply_to, sender[32], text[400]]` (`440 B`, no backend `msg_id`).
- Gateway (`bluetooth.cpp` / `main.cpp`) generates its own random `Packet.msg_id` and floods `PKT_MESSAGE` 3× with no ACK expected.

### Recommended Implementation Plan
1. **Protocol & Codec (`packet.h`, `backend_codec.h`, `packet_codec.py`, `serial_schema.py`):**
   - Carry a backend-assigned `uint32_t msg_id` on downlink `PKT_MESSAGE` frames (or `ref_id` / dedicated field) so the `messages.msg_id` row in SQLite/PostgreSQL matches the over-the-air packet ID.
   - Define a return delivery-acknowledgement uplink (either a new packet type e.g. `PKT_MSG_ACK = 6` or a structured `PKT_ACK` / `PKT_USER_REPLY` flag) carrying `msg_id` (the acknowledged downlink `msg_id`), `node_id`, and `user_id` + stage (`node_received` / `phone_delivered`).
2. **Node 1 (`src/node/main.cpp`, `web.cpp`, `data/app.js`):**
   - When Node 1 stores a new `PKT_MESSAGE` (deduped by `msg_id`), send/retry an uplink delivery ACK back to Gateway (`node_received`), and optionally upgrade to `phone_delivered` when the phone's `/messages` poll fetches it (or show a visible dispatch confirmation banner/button on `index.html`/`app.js`).
3. **Gateway (`src/gateway/main.cpp`, `backend_codec.h`):**
   - Forward the downlink `msg_id` from BLE into `PKT_MESSAGE.msg_id`, and forward return delivery ACKs over BLE to the backend.
4. **Backend & Dashboard (`packet_handler.py`, `routes/messages.py`, `responder-portal/`):**
   - Persist `msg_id` on downlink `Message` rows, update `Message.status` (`pending` → `sent` → `delivered` / `confirmed`) on uplink ACK, and display live dispatch delivery status in the Responder Portal UI.
