// BLE GATT server the backend connects to (from Ishan's gateway-esp).
// The laptop scans for SERVICE_UUID, connects, and subscribes to
// notifications on CHARACTERISTIC_UUID. Uplink = notify, downlink = write.
#include "bluetooth.h"
#include "backend_codec.h"
#include "packet.h"

#include <Arduino.h>
#include <atomic>
#include <esp_heap_caps.h>
#if __has_include(<BLEDevice.h>)
#define NET0_BLE_LEGACY 1
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#if defined(CONFIG_BLUEDROID_ENABLED)
#include <BLE2902.h>
#endif
#else
#define NET0_BLE_LEGACY 0
#include <BLE.h>
#endif

// -- configuration (must match esp_manager.py) --
#define SERVICE_UUID        "7b2f3a91-8c64-4f2e-a7d1-91c8e7b5d421"
#define CHARACTERISTIC_UUID "a12b3c45-6789-4def-8123-456789abcdef"
#define DEVICE_NAME         "Gateway-Node"

// Up to 3 laptops can connect at once (ESP32 BLE limit). We keep advertising
// while connected, otherwise one stray connection hides the gateway from everyone.
#define MAX_CONNECTIONS 3

static std::atomic<int> connectionCount{0};  // written by BLE task, read by loop()
static std::atomic<bool> advRestartPending{false};  // callbacks only flag; loop() restarts advertising
#if NET0_BLE_LEGACY
static BLEServer *server = nullptr;
static BLECharacteristic *characteristic = nullptr;
#else
static BLEServer server;
static BLECharacteristic characteristic;
#endif

// Downlink (backend -> gateway) state, see downlink write handler below.
#define MAX_DOWNLINK_FRAME 1024
static QueueHandle_t ackQueue;
static QueueHandle_t messageQueue;  // items are BK_MESSAGE_LEN raw bytes
static QueueHandle_t audioQueue;    // staged packed PKT_AUDIO_* mesh packets
static uint8_t rxBuf[2 + MAX_DOWNLINK_FRAME];
static size_t rxLen = 0;

// Backend -> gateway. Frames are [u16 len][payload]. One write may hold several
// frames, and a long frame (a 440-byte message) may be split over several writes,
// so bytes are collected in rxBuf until a whole frame is there.
// ACK and message frames go into queues; loop() turns them into mesh packets
// (never send ESP-NOW from inside a BLE callback).
//   ack:     [type][target_node][user_id u16][acked_msg_id u32]
//   message: [type][target_node][user_id u16][reply_to u32][sender 32][text 400]

static void handleDownlinkFrame(const uint8_t *f, size_t len) {
  if (f[0] == PKT_ACK && len >= 8) {
    uint32_t acked = f[4] | (f[5] << 8) | (f[6] << 16) | ((uint32_t)f[7] << 24);
    xQueueSend(ackQueue, &acked, 0);
  } else if (f[0] == PKT_MESSAGE && len >= BK_MESSAGE_LEN) {
    uint8_t padded[BK_MESSAGE_LEN_V2] = {};
    size_t copyLen = len < BK_MESSAGE_LEN_V2 ? len : BK_MESSAGE_LEN_V2;
    memcpy(padded, f, copyLen);
    if (xQueueSend(messageQueue, padded, 0) != pdTRUE) Serial.println("[ble] message queue full, dropped a message");
  } else if (len == sizeof(Packet)) {
    Packet audio = {};
    memcpy(&audio, f, sizeof(audio));
    if (audio.magic == NET0_MAGIC && audio.version == NET0_VERSION &&
        (audio.type == PKT_AUDIO_META || audio.type == PKT_AUDIO_CHUNK)) {
      if (xQueueSend(audioQueue, &audio, 0) != pdTRUE) Serial.println("[ble] audio queue full, dropped an audio packet");
    } else {
      Serial.printf("[ble] ignored packed downlink (%u bytes)\n", (unsigned)len);
    }
  } else {
    Serial.printf("[ble] ignored downlink type %u (%u bytes)\n", f[0], (unsigned)len);
  }
}

static void processDownlinkBytes(const uint8_t *d, size_t len) {
  for (size_t i = 0; i < len; i++) {
    if (rxLen < sizeof(rxBuf)) rxBuf[rxLen++] = d[i];
    // Peel off every complete frame collected so far.
    while (rxLen >= 2) {
      size_t frameLen = rxBuf[0] | (rxBuf[1] << 8);
      if (frameLen == 0 || frameLen > MAX_DOWNLINK_FRAME) {  // garbage: drop a byte and resync
        memmove(rxBuf, rxBuf + 1, --rxLen);
        continue;
      }
      if (rxLen < 2 + frameLen) break;  // rest of the frame is still coming
      handleDownlinkFrame(rxBuf + 2, frameLen);
      rxLen -= 2 + frameLen;
      memmove(rxBuf, rxBuf + 2 + frameLen, rxLen);
    }
  }
}

#if NET0_BLE_LEGACY
class ServerCallbacks : public BLEServerCallbacks {
  void onConnect(BLEServer *s, esp_ble_gatts_cb_param_t *param) override {
    connectionCount++;
    const uint8_t *a = param->connect.remote_bda;
    Serial.printf("[ble] device connected: %02X:%02X:%02X:%02X:%02X:%02X (%d connected)\n",
                  a[0], a[1], a[2], a[3], a[4], a[5], connectionCount.load());
    if (connectionCount.load() < MAX_CONNECTIONS) s->startAdvertising();  // stay visible
  }

  void onDisconnect(BLEServer *s, esp_ble_gatts_cb_param_t *param) override {
    if (connectionCount > 0) connectionCount--;
    rxLen = 0;  // drop any half-received downlink frame
    Serial.printf("[ble] device disconnected (%d connected)\n", connectionCount.load());
    s->startAdvertising();
  }
};

class DownlinkCallbacks : public BLECharacteristicCallbacks {
  void onWrite(BLECharacteristic *c) override {
    String v = c->getValue();
    processDownlinkBytes((const uint8_t *)v.c_str(), v.length());
  }
};
#endif

bool nextBackendAck(uint32_t &msgId) {
  return ackQueue && xQueueReceive(ackQueue, &msgId, 0) == pdTRUE;
}

bool nextBackendMessage(uint8_t *frame) {
  return messageQueue && xQueueReceive(messageQueue, frame, 0) == pdTRUE;
}

bool nextBackendAudio(Packet &packet) {
  return audioQueue && xQueueReceive(audioQueue, &packet, 0) == pdTRUE;
}

// ---------- outgoing queue ----------
// loop() puts frames in; senderTask() takes them out once they've been sent.
// Keep these queues small: Wi-Fi + ESP-NOW + Bluedroid leave only ~30 KB heap
// at boot, and a BLE GATT connection needs a chunk of it (the old 16-frame
// outQueue + 8-slot audio queue left Bluedroid failing on first connect).
#define QUEUE_LEN 4
#define MAX_FRAME (2 + 1024)

struct Frame {
  uint32_t msgId;  // 0 = don't track (e.g. heartbeats)
  uint16_t len;
  uint8_t type;    // Packet.type (payload[0]) for send-result reporting
  uint8_t data[MAX_FRAME];  // [u16 length][payload]
};

static QueueHandle_t outQueue;
static BleSendResultCallback sendResultCallback = nullptr;
static uint32_t waitingIds[QUEUE_LEN];  // msg_ids currently in the queue
static portMUX_TYPE waitingLock = portMUX_INITIALIZER_UNLOCKED;

static bool isWaiting(uint32_t id) {
  bool found = false;
  portENTER_CRITICAL(&waitingLock);
  for (uint32_t w : waitingIds)
    if (w == id) found = true;
  portEXIT_CRITICAL(&waitingLock);
  return found;
}

static void setWaiting(uint32_t oldId, uint32_t newId) {
  portENTER_CRITICAL(&waitingLock);
  for (uint32_t &w : waitingIds) {
    if (w == oldId) {
      w = newId;
      break;
    }
  }
  portEXIT_CRITICAL(&waitingLock);
}

void setBleSendResultCallback(BleSendResultCallback callback) {
  sendResultCallback = callback;
}

bool queueForBackend(const uint8_t *payload, size_t len, uint32_t msgId) {
  static Frame f;  // only called from loop(), so one buffer is enough
  if (len > MAX_FRAME - 2) return false;
  if (msgId && isWaiting(msgId)) return true;  // an earlier attempt is already queued

  f.msgId = msgId;
  f.len = len + 2;
  f.type = len > 0 ? payload[0] : 0;
  f.data[0] = len & 0xFF;
  f.data[1] = len >> 8;
  memcpy(f.data + 2, payload, len);
  if (xQueueSend(outQueue, &f, 0) != pdTRUE) return false;
  if (msgId) setWaiting(0, msgId);
  return true;
}

unsigned backendQueueDepth() {
  return outQueue ? uxQueueMessagesWaiting(outQueue) : 0;
}

// Sends one frame as BLE notifications, split into MTU-sized chunks.
// Returns true only after every chunk was accepted by the BLE stack.
static bool sendFrame(const Frame &f) {
  // One notification carries at most MTU - 3 bytes. notify() goes to every
  // connected laptop, so use the smallest MTU among them.
  uint16_t mtu = 0;
#if NET0_BLE_LEGACY
  for (auto &peer : server->getPeerDevices(false))
    if (mtu == 0 || peer.second.mtu < mtu) mtu = peer.second.mtu;
  size_t chunk = (mtu > 3) ? mtu - 3 : 20;

  for (size_t off = 0; off < f.len; off += chunk) {
    if (connectionCount.load() <= 0) return false;
    size_t n = min(chunk, (size_t)(f.len - off));
    characteristic->setValue((uint8_t *)f.data + off, n);
    characteristic->notify();
    delay(5);  // give the BLE stack time to send before the next chunk
  }
  return connectionCount.load() > 0;
#else
  for (const BLEConnInfo &conn : server.getConnections()) {
    uint16_t peerMtu = conn.getMTU();
    if (mtu == 0 || peerMtu < mtu) mtu = peerMtu;
  }
  size_t chunk = (mtu > 3) ? mtu - 3 : 20;

  for (size_t off = 0; off < f.len; off += chunk) {
    if (connectionCount.load() <= 0) return false;
    size_t n = min(chunk, (size_t)(f.len - off));
    BTStatus st = characteristic.notify(f.data + off, n);
    if (!st) {
      Serial.printf("[ble] notify failed: %s\n", st.toString());
      return false;
    }
    delay(5);  // give the BLE stack time to send before the next chunk
  }
  return connectionCount.load() > 0;
#endif
}

// Runs on its own FreeRTOS task so slow BLE sends never block ESP-NOW receive.
static void senderTask(void *) {
  static Frame f;
  for (;;) {
    if (connectionCount == 0 || xQueuePeek(outQueue, &f, pdMS_TO_TICKS(100)) != pdTRUE) {
      vTaskDelay(pdMS_TO_TICKS(100));
      continue;
    }
    bool ok = sendFrame(f);
    // Dequeue only after the send attempt. A failed frame is dropped (the
    // origin node keeps retrying until ACKed) and reported as a failure.
    xQueueReceive(outQueue, &f, 0);
    if (f.msgId) setWaiting(f.msgId, 0);
    if (ok)
      Serial.printf("[ble] sent %u bytes to backend (%u still queued)\n", f.len, backendQueueDepth());
    else
      Serial.printf("[ble] send failed, dropped %u bytes (msg %08X)\n", f.len, f.msgId);
    if (sendResultCallback) sendResultCallback(f.type, f.msgId, ok);
    if (!ok) vTaskDelay(pdMS_TO_TICKS(50));
  }
}

void setupBluetooth() {
  ackQueue = xQueueCreate(16, sizeof(uint32_t));
  messageQueue = xQueueCreate(2, BK_MESSAGE_LEN_V2);
  audioQueue = xQueueCreate(2, sizeof(Packet));
  outQueue = xQueueCreate(QUEUE_LEN, sizeof(Frame));
  Serial.printf("[mem] BLE queues: free=%u largest=%u min=%u\n", ESP.getFreeHeap(),
                heap_caps_get_largest_free_block(MALLOC_CAP_8BIT), ESP.getMinFreeHeap());

#if NET0_BLE_LEGACY
  BLEDevice::init(DEVICE_NAME);
  BLEDevice::setMTU(517);  // let the laptop negotiate big packets

  server = BLEDevice::createServer();
  server->setCallbacks(new ServerCallbacks());

  BLEService *service = server->createService(SERVICE_UUID);
  characteristic = service->createCharacteristic(
      CHARACTERISTIC_UUID,
      BLECharacteristic::PROPERTY_READ | BLECharacteristic::PROPERTY_WRITE |
          BLECharacteristic::PROPERTY_WRITE_NR | BLECharacteristic::PROPERTY_NOTIFY);
#if defined(CONFIG_BLUEDROID_ENABLED)
  characteristic->addDescriptor(new BLE2902());  // lets the laptop subscribe to notify
#endif
  characteristic->setCallbacks(new DownlinkCallbacks());
  characteristic->setValue("Gateway online");
  service->start();

  BLEAdvertising *advertising = BLEDevice::getAdvertising();
  advertising->addServiceUUID(SERVICE_UUID);
  advertising->setScanResponse(true);
  BLEDevice::startAdvertising();
#else
  BTStatus st = BLE.begin(DEVICE_NAME);
  if (!st) {
    Serial.printf("[ble] BLE.begin failed: %s\n", st.toString());
    return;
  }
  BLE.setMTU(517);  // let the laptop negotiate big packets

  server = BLE.createServer();
  server.onConnect([](BLEServer &s, const BLEConnInfo &conn) {
    connectionCount++;
    Serial.printf("[ble] device connected: %s (%d connected)\n",
                  conn.getAddress().toString().c_str(), connectionCount.load());
    // Never call BLE.startAdvertising() from this callback: it runs on the
    // Bluedroid BTC task and waits for that same task to acknowledge the adv
    // command, which only ends in a timeout. loop() restarts it instead.
    if (connectionCount.load() < MAX_CONNECTIONS) advRestartPending.store(true);
  });
  server.onDisconnect([](BLEServer &s, const BLEConnInfo &conn, uint8_t reason) {
    if (connectionCount > 0) connectionCount--;
    rxLen = 0;  // drop any half-received downlink frame
    Serial.printf("[ble] device disconnected (%d connected, reason=0x%02X)\n",
                  connectionCount.load(), reason);
    advRestartPending.store(true);
  });

  static const BLEUUID serviceUuid(SERVICE_UUID);
  static const BLEUUID charUuid(CHARACTERISTIC_UUID);
  BLEService service = server.createService(serviceUuid);
  characteristic = service.createCharacteristic(
      charUuid,
      BLEProperty::Read | BLEProperty::Write | BLEProperty::WriteNR | BLEProperty::Notify,
      BLEPermission::ReadWriteOpen);
  characteristic.onWrite([](BLECharacteristic &c, const BLEConnInfo &) {
    size_t len = 0;
    const uint8_t *d = c.getValue(&len);
    if (d && len > 0) processDownlinkBytes(d, len);
  });
  characteristic.setValue("Gateway online");
  server.start();

  BLEAdvertising advertising = BLE.getAdvertising();
  advertising.addServiceUUID(serviceUuid);
  advertising.setName(DEVICE_NAME);
  advertising.setScanResponse(true);
  BLE.startAdvertising();
#endif
  Serial.printf("[ble] advertising as \"%s\"\n", DEVICE_NAME);
  Serial.printf("[mem] BLE ready: free=%u largest=%u min=%u\n", ESP.getFreeHeap(),
                heap_caps_get_largest_free_block(MALLOC_CAP_8BIT), ESP.getMinFreeHeap());

  xTaskCreate(senderTask, "ble_sender", 4096, nullptr, 1, nullptr);
}

// Called from loop(). Restarts advertising after connect/disconnect outside the
// Bluedroid callback task (see onConnect/onDisconnect above).
void updateBluetooth() {
#if !NET0_BLE_LEGACY
  if (!advRestartPending.exchange(false)) return;
  if (connectionCount.load() >= MAX_CONNECTIONS) return;
  if (BLE.getAdvertising().isAdvertising()) return;
  BTStatus st = BLE.startAdvertising();
  if (!st) Serial.printf("[ble] restart advertising failed: %s\n", st.toString());
  else Serial.printf("[ble] advertising restarted (%d connected)\n", connectionCount.load());
#endif
}

bool bluetoothConnected() {
  return connectionCount > 0;
}
