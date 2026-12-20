// net0 gateway firmware. Never relays mesh traffic.
// Dedups packets (per msg_id + attempt), then:
//   - sends them to the backend over Bluetooth (binary, see backend_codec.h)
//   - prints one JSON line per packet over USB serial (for debugging)
// When the backend ACKs a report/user_reply, floods a PKT_ACK (a few times) so the origin node
// stops retrying. Retries of an already-ACKed report are ACKed here, without the backend.
// Responder messages from the backend are flooded as PKT_MESSAGE (a few times, no ACK).
#include "mesh.h"
#include "backend_codec.h"
#include "bluetooth.h"

#include <esp_coexist.h>

static uint32_t lastHeartbeat = 0;

// Radio watchdog. Sometimes the gateway's ESP-NOW goes deaf and mute (seen right
// after an ACK flood while BLE is busy) and only a reboot brings it back. Nodes
// heartbeat every 10 s, so if we've heard the mesh before and then hear nothing
// for this long, reboot. The backend reconnects over BLE by itself and nodes keep
// retrying unACKed reports, so nothing is lost.
#define MESH_SILENCE_MS 30000
static uint32_t lastMeshRx = 0;  // 0 = haven't heard any node since boot

// Append s to out as a JSON string literal (with escaping).
static void jsonString(String &out, const char *s) {
  out += '"';
  for (; *s; s++) {
    char c = *s;
    switch (c) {
      case '"':  out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      default:
        if ((uint8_t)c < 0x20) {
          char buf[7];
          snprintf(buf, sizeof(buf), "\\u%04x", c);
          out += buf;
        } else {
          out += c;
        }
    }
  }
  out += '"';
}

static void printJson(const Packet &p, int rssi) {
  char id[9];
  snprintf(id, sizeof(id), "%08X", p.msg_id);

  String out;
  out.reserve(1024);
  out += "{\"type\":\"";
  out += typeName(p.type);
  out += "\",\"msg_id\":\"";
  out += id;
  out += "\",\"attempt\":";
  out += p.attempt;
  out += ",\"origin\":";
  out += p.origin;
  out += ",\"hops\":";
  out += p.path_len;  // transmissions so far (gateway not counted)
  out += ",\"rssi\":";
  out += rssi;
  out += ",\"path\":[";
  for (uint8_t i = 0; i < p.path_len; i++) {
    out += p.path[i];
    out += ',';
  }
  out += NODE_ID;  // gateway is the last stop
  out += ']';
  if (p.type == PKT_REPORT) {
    out += ",\"user_id\":";
    out += p.user_id;
    out += ",\"category\":";
    out += p.category;
    out += ",\"people\":";
    out += p.people;

    if (p.has_gps) {
      char gps[80];
      snprintf(gps, sizeof(gps), ",\"gps\":{\"lat\":%.6f,\"lon\":%.6f,\"accuracy_m\":%u}",
               p.lat, p.lon, p.accuracy_m);
      out += gps;
    }
    out += ",\"location\":";
    jsonString(out, p.location);
    out += ",\"message\":";
    jsonString(out, p.message);
  } else if (p.type == PKT_USER_REPLY) {
    char reply[24];
    snprintf(reply, sizeof(reply), "\"%08X\"", p.ref_id);
    out += ",\"user_id\":";
    out += p.user_id;
    out += ",\"reply_to\":";
    out += reply;
    out += ",\"text\":";
    jsonString(out, p.message);
  }
  out += '}';
  Serial.println(out);
}

// ---------- repeated floods (ACKs + responder messages) ----------
// Broadcasts have no radio-level retry, so the gateway floods each ACK ACK_SENDS
// times and each message MESSAGE_SENDS times (same msg_id, attempt 0, 1, 2 ...).
// Dedup is keyed on (msg_id, attempt), so relays forward every copy; the
// receiving node acts on the first one it hears.
#define MAX_OUTGOING 8

struct Outgoing {
  bool used;
  Packet pkt;
  uint8_t sends;      // total copies to send
  uint16_t gapMs;     // wait between copies
  uint32_t nextSend;
};
static Outgoing outgoing[MAX_OUTGOING];

static void flood(Packet &p) {
  markSeen(p);
  sendPacket(p);
  if (p.type == PKT_ACK)
    Serial.printf("[ack] flooding %08X attempt %u (acks %08X)\n", p.msg_id, p.attempt, p.ref_id);
  else if (p.type == PKT_AUDIO_META || p.type == PKT_AUDIO_CHUNK)
    Serial.printf("[audio] flooding %s %08X attempt %u voice %08X\n", typeName(p.type), p.msg_id, p.attempt, p.ref_id);
  else
    Serial.printf("[msg] flooding %08X attempt %u -> node %u, user %u\n", p.msg_id, p.attempt, p.target, p.user_id);
}

// Send the first copy now and schedule the rest.
static void floodRepeated(Packet &p, uint8_t sends, uint16_t gapMs) {
  flood(p);
  if (sends <= 1) return;

  Outgoing *slot = &outgoing[0];  // reuse a free slot, else the one due soonest
  for (Outgoing &o : outgoing) {
    if (!o.used) { slot = &o; break; }
    if ((int32_t)(o.nextSend - slot->nextSend) < 0) slot = &o;
  }
  slot->used = true;
  slot->pkt = p;
  slot->sends = sends;
  slot->gapMs = gapMs;
  slot->nextSend = millis() + gapMs;
}

static void resendOutgoing() {
  uint32_t now = millis();
  for (Outgoing &o : outgoing) {
    if (!o.used || (int32_t)(now - o.nextSend) < 0) continue;
    o.pkt.attempt++;
    flood(o.pkt);
    o.nextSend = now + o.gapMs;
    if (o.pkt.attempt + 1 >= o.sends) o.used = false;
  }
}

// ---------- ACKs ----------
// Report/user_reply msg_ids the backend already saved. A retry of one of these
// means our ACK got lost, so we ACK it again right away instead of waiting on
// the Bluetooth round trip to the backend.
#define ACKED_LEN 32
static uint32_t acked[ACKED_LEN];
static uint8_t ackedNext = 0;

static bool wasAcked(uint32_t msgId) {
  for (uint32_t id : acked)
    if (id == msgId) return true;
  return false;
}

// Track SOS report msg_ids so backend ACKs for actual SOS reports trigger the
// 2-beep acknowledgement pattern (user_reply ACKs stay silent).
#define SOS_TRACK_LEN 64
static uint32_t sosTracked[SOS_TRACK_LEN];
static uint8_t sosTrackedNext = 0;

static bool isSosTracked(uint32_t msgId) {
  if (msgId == 0) return false;
  for (uint32_t id : sosTracked)
    if (id == msgId) return true;
  return false;
}

static void trackSos(uint32_t msgId) {
  if (msgId == 0 || isSosTracked(msgId)) return;
  sosTracked[sosTrackedNext] = msgId;
  sosTrackedNext = (sosTrackedNext + 1) % SOS_TRACK_LEN;
}

// Only one forward-success beep per SOS msg_id even if the node retries after
// a lost backend ACK. Called from the BLE sender task only.
#define SOS_FORWARDED_LEN 32
static uint32_t sosForwarded[SOS_FORWARDED_LEN];
static uint8_t sosForwardedNext = 0;

static bool markSosForwarded(uint32_t msgId) {
  if (msgId == 0) return false;
  for (uint32_t id : sosForwarded)
    if (id == msgId) return false;
  sosForwarded[sosForwardedNext] = msgId;
  sosForwardedNext = (sosForwardedNext + 1) % SOS_FORWARDED_LEN;
  return true;
}

// Runs on the BLE sender task after a frame was actually transmitted (or
// failed). Only the SOS report uplink drives the buzzer; messages, replies,
// heartbeats and ACK downlink frames stay silent.
static void onBleSendResult(uint8_t packetType, uint32_t msgId, bool success) {
  if (packetType != PKT_REPORT) return;
  if (success) {
    if (markSosForwarded(msgId)) buzzerTrigger(BUZZER_FORWARD_SUCCESS);
  } else {
    buzzerTrigger(BUZZER_FORWARD_FAILED);
  }
}

static void floodAck(uint32_t msgId) {
  for (const Outgoing &o : outgoing) {
    if (o.used && o.pkt.type == PKT_ACK && o.pkt.ref_id == msgId) return;  // burst already active
  }
  Packet ack = newPacket(PKT_ACK);
  ack.ref_id = msgId;
  floodRepeated(ack, ACK_SENDS, ACK_RESEND_MS);
}

// Backend saved report/user_reply `msgId`: remember it and flood an ACK so its origin node stops retrying.
static void backendAcked(uint32_t msgId) {
  Serial.printf("[ack] backend saved %08X\n", msgId);
  bool firstAck = !wasAcked(msgId);
  if (firstAck) {
    acked[ackedNext] = msgId;
    ackedNext = (ackedNext + 1) % ACKED_LEN;
  }
  triggerAckBlink();
  if (firstAck && isSosTracked(msgId)) buzzerTrigger(BUZZER_ACK_RECEIVED);
  floodAck(msgId);
}

// ---------- responder messages (backend -> phones) ----------
// Nobody ACKs a message; the phone's node keeps only the first copy.
static void startMessage(const uint8_t *frame) {
  Packet p = newPacket(PKT_MESSAGE);
  if (!bkDecodeMessage(frame, BK_MESSAGE_LEN_V2, p)) return;
  Serial.printf("[msg] backend -> node %u user %u id=%08X from \"%s\": %s\n", p.target, p.user_id, p.msg_id, p.location, p.message);
  floodRepeated(p, MESSAGE_SENDS, MESSAGE_RESEND_MS);
}

// Audio packet generation/reassembly remains a backend concern. The gateway
// only moves already-framed chunks between BLE and ESP-NOW; relays provide the
// normal multi-hop forwarding.
static void startAudio(Packet &p) {
  if (p.type != PKT_AUDIO_META && p.type != PKT_AUDIO_CHUNK) return;
  p.last_hop = NODE_ID;
  p.ttl = DEFAULT_TTL;
  if (!p.path_len) {
    p.path_len = 1;
    p.path[0] = NODE_ID;
  }
  Serial.printf("[audio] backend -> mesh %s %08X voice %08X\n", typeName(p.type), p.msg_id, p.ref_id);
  floodRepeated(p, AUDIO_SENDS, AUDIO_RESEND_MS);
}

static void handleRx(RxItem &item) {
  Packet &p = item.pkt;
  if (!isValid(p)) return;
  if (p.last_hop == NODE_ID) return;
  if (!isNeighbor(p.last_hop)) return;
  learnNeighbor(p.last_hop, item.mac);
  lastMeshRx = millis() | 1;
  if (p.type == PKT_ACK || p.type == PKT_MESSAGE || p.origin == NODE_ID) return;  // our own packets echoing back
  // Each retry (new attempt) is a new copy. If we already know the backend saved
  // it we re-ACK below; otherwise it goes to the backend, which dedups on msg_id.
  if (alreadySeen(p)) return;
  markSeen(p);
  printJson(p, item.rssi);

  if (p.type == PKT_REPORT && !isSosAlertSeen(p.msg_id)) {
    markSosAlertSeen(p.msg_id);
    trackSos(p.msg_id);
    Serial.printf("[sos] valid alert %08X from node %u (cat=%u, people=%u)\n",
                  p.msg_id, p.origin, p.category, p.people);
    triggerSosAlert(true);  // visual red SOS flash + 3-beep buzzer, once per unique msg_id
  }

  // A retry of something the backend already saved: our ACK was lost, resend it now.
  if ((p.type == PKT_REPORT || p.type == PKT_USER_REPLY) && wasAcked(p.msg_id)) {
    Serial.printf("[ack] %08X attempt %u already saved, re-acking locally\n", p.msg_id, p.attempt);
    floodAck(p.msg_id);
    return;
  }

  // Old heartbeats are useless (the backend would think a node is alive now),
  // so only queue them while a laptop is connected. Reports always queue.
  if (p.type == PKT_HEARTBEAT && !bluetoothConnected()) return;

  static uint8_t payload[BK_MAX_PAYLOAD];
  size_t len = bkEncode(p, payload);
  if (!len) {
    if (p.type == PKT_REPORT) buzzerTrigger(BUZZER_FORWARD_FAILED);
    return;
  }
  uint32_t trackId = p.type == PKT_HEARTBEAT ? 0 : p.msg_id;  // skip re-queuing retries
  if (queueForBackend(payload, len, trackId))
    Serial.printf("[ble] queued %s %08X (%u waiting)\n", typeName(p.type), p.msg_id, backendQueueDepth());
  else {
    Serial.printf("[ble] queue full, dropped %08X (node will retry)\n", p.msg_id);
    if (p.type == PKT_REPORT) buzzerTrigger(BUZZER_FORWARD_FAILED);
  }
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.printf("\n[boot] net0 gateway %d\n", NODE_ID);
  initIndicators(true);      // gateway buzzer enabled (disabled with ENABLE_BUZZER=0/PIN_BUZZER=-1)
  initRadio(nullptr, true);  // modem sleep required alongside Bluetooth
  setBleSendResultCallback(onBleSendResult);
  setupBluetooth();
  // Wi-Fi (ESP-NOW) and Bluetooth share one radio. By default Bluetooth gets a big
  // share and mesh packets arriving during its turn are lost. Our BLE frames are
  // small, so give ESP-NOW the priority.
  esp_err_t err = esp_coex_preference_set(ESP_COEX_PREFER_WIFI);
  Serial.printf("[boot] coex prefer Wi-Fi: %s\n", esp_err_to_name(err));
}

void loop() {
  updateBluetooth();

  RxItem item;
  while (xQueueReceive(rxQueue, &item, 0) == pdTRUE) handleRx(item);

  uint32_t ackedId;
  while (nextBackendAck(ackedId)) backendAcked(ackedId);

  static uint8_t frame[BK_MESSAGE_LEN_V2];
  while (nextBackendMessage(frame)) startMessage(frame);
  Packet audio;
  while (nextBackendAudio(audio)) startAudio(audio);
  resendOutgoing();

  if (lastMeshRx && millis() - lastMeshRx > MESH_SILENCE_MS) {
    Serial.printf("[wdt] no mesh packets for %d s, rebooting to reset the radio\n", MESH_SILENCE_MS / 1000);
    delay(100);
    ESP.restart();
  }

  // Gateway's own heartbeat: never sent to the backend (it rejects node ID 0;
  // the BLE connection itself tells it the gateway is alive). On the mesh it's a
  // 1-hop hello (ttl 1, nobody forwards it) so nearby nodes learn our MAC and
  // can unicast to us.
  if (millis() - lastHeartbeat >= HEARTBEAT_MS) {
    lastHeartbeat = millis();
    Packet hello = newPacket(PKT_HEARTBEAT);
    hello.ttl = 1;
    markSeen(hello);
    sendPacket(hello);
    Serial.printf("{\"type\":\"heartbeat\",\"msg_id\":\"00000000\",\"origin\":%d,\"hops\":0,\"rssi\":0,\"path\":[%d]}\n",
                  NODE_ID, NODE_ID);
  }
  updateIndicators();
  delay(1);
}
