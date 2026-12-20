// net0 node firmware. Every node is BOTH an access node and a relay:
// - Access: Wi-Fi AP "NET0-<id>" (node1 overrides AP_SSID) + SOS web app (web.cpp)
// - DNS: resolves help/help.com and OS captive-portal probe hosts to the laptop
//   IP; all other names get NXDOMAIN (targeted, not a blanket redirect).
// - Relay: rebroadcasts every new packet exactly once (flooding)
// Reports and user replies are resent (same msg_id, attempt+1) until the gateway
// floods back an ACK. Responder messages for this node go into a small chat log
// that the phone page polls.
#include "mesh.h"
#include "node.h"

#include <WiFiUdp.h>
#include <esp_netif.h>
static IPAddress portalIp;
static WiFiUDP portalDns;

// Hostname the AP's DNS server resolves to the laptop's Clamor Mesh IP.
#ifndef DNS_HOSTNAME
#define DNS_HOSTNAME "help.com"
#endif
// Fallback laptop IP until the laptop's DHCP lease is seen (first lease is .2).
#ifndef PORTAL_IP
#define PORTAL_IP "192.168.4.2"
#endif
// Optional laptop Wi-Fi MAC. When set, DNS follows the laptop's DHCP lease.
#ifndef PORTAL_MAC
#define PORTAL_MAC ""
#endif

// The web servers call into this file from their own tasks; loop() runs on
// another. This lock guards pending[], chat[] and the dedup buffer.
static SemaphoreHandle_t lock;

static uint32_t lastHeartbeat = 0;

// ---------- reports + replies waiting for an ACK ----------
#define MAX_PENDING 8

struct Pending {
  bool used;
  bool delivered;
  Packet pkt;
  uint32_t nextSend;  // millis() when the next retry is due
  uint32_t interval;  // current wait between retries (doubles each time)
};
static Pending pending[MAX_PENDING];
static uint8_t pendingNext = 0;

static Pending *findPending(uint32_t msgId) {
  for (Pending &e : pending)
    if (e.used && e.pkt.msg_id == msgId) return &e;
  return nullptr;
}

// Take a free slot first, else a delivered slot, else reuse the oldest.
static Pending &takeSlot() {
  for (Pending &e : pending)
    if (!e.used) return e;
  for (Pending &e : pending)
    if (e.delivered) return e;
  Pending &e = pending[pendingNext];
  Serial.printf("[retry] queue full, giving up on %08X\n", e.pkt.msg_id);
  pendingNext = (pendingNext + 1) % MAX_PENDING;
  return e;
}

static void transmit(Packet &p) {
  markSeen(p);  // so we ignore our own echo
  sendPacket(p);
  Serial.printf("[tx] %s id=%08X attempt=%u\n", typeName(p.type), p.msg_id, p.attempt);
}

// Puts a new packet in the pending list, sends it once and returns it.
static Packet &sendWithRetries(Packet p) {
  Pending &e = takeSlot();
  e.used = true;
  e.delivered = false;
  e.pkt = p;
  e.interval = RETRY_FIRST_MS;
  e.nextSend = millis() + e.interval;
  transmit(e.pkt);
  return e.pkt;
}

uint32_t nodeSendReport(const ReportInfo &r) {
  Packet p = newPacket(PKT_REPORT);
  p.user_id = r.userId;
  p.category = r.category;
  p.people = r.people;
  p.has_gps = r.gps.valid;
  p.lat = r.gps.lat;
  p.lon = r.gps.lon;
  p.accuracy_m = r.gps.accuracy_m;
  strlcpy(p.name, r.name, NAME_LEN);
  strlcpy(p.location, r.location, LOCATION_LEN);
  strlcpy(p.message, r.message, MESSAGE_LEN);

  xSemaphoreTake(lock, portMAX_DELAY);
  uint32_t id = sendWithRetries(p).msg_id;
  markSosAlertSeen(id);
  xSemaphoreGive(lock);
  triggerSosAlert(true);
  return id;
}

// ---------- chat log (responder messages + the phone's replies) ----------
// Ring buffer shared by every phone on this node; each line is tagged with its
// user. 16 lines x ~450 B = ~7 KB of RAM.
#define CHAT_LEN 16

struct ChatSlot {
  bool used;
  uint16_t userId;  // 0 = for everyone on this node
  ChatEntry e;
};
static ChatSlot chat[CHAT_LEN];
static uint8_t chatNext = 0;
static uint32_t chatSeq = 0;

static ChatSlot *findChat(uint32_t msgId, bool fromUser) {
  for (ChatSlot &c : chat)
    if (c.used && c.e.msgId == msgId && c.e.fromUser == fromUser) return &c;
  return nullptr;
}

static void addChat(uint16_t userId, uint32_t msgId, uint32_t replyTo, bool fromUser, const char *sender,
                    const char *text, bool audio = false, uint32_t voiceId = 0,
                    uint8_t codec = 0, uint16_t durationS = 0) {
  ChatSlot &c = chat[chatNext];
  chatNext = (chatNext + 1) % CHAT_LEN;
  c.used = true;
  c.userId = userId;
  c.e.seq = ++chatSeq;
  c.e.msgId = msgId;
  c.e.replyTo = replyTo;
  c.e.fromUser = fromUser;
  c.e.delivered = false;
  c.e.audio = audio;
  c.e.voiceId = voiceId;
  c.e.codec = codec;
  c.e.durationS = durationS;
  strlcpy(c.e.sender, sender, SENDER_LEN);
  strlcpy(c.e.text, text, MESSAGE_LEN);
}

uint32_t nodeSendReply(uint16_t userId, uint32_t replyTo, const char *text) {
  Packet p = newPacket(PKT_USER_REPLY);
  p.user_id = userId;
  p.ref_id = replyTo;
  strlcpy(p.message, text, MESSAGE_LEN);

  xSemaphoreTake(lock, portMAX_DELAY);
  uint32_t id = sendWithRetries(p).msg_id;
  addChat(userId, id, replyTo, true, "You", text);
  xSemaphoreGive(lock);
  return id;
}

uint32_t nodeSendAudioMeta(uint16_t userId, uint32_t replyTo, uint8_t codec,
                           uint8_t chunkCount, uint16_t durationS) {
  Packet p = newPacket(PKT_AUDIO_META);
  p.user_id = userId;
  p.ref_id = replyTo;
  p.category = codec;
  p.people = chunkCount;
  p.accuracy_m = durationS;
  xSemaphoreTake(lock, portMAX_DELAY);
  uint32_t id = sendWithRetries(p).msg_id;
  addChat(userId, id, replyTo, true, "You", "Voice message", true, id, codec, durationS);
  xSemaphoreGive(lock);
  return id;
}

uint32_t nodeSendAudioChunk(uint16_t userId, uint32_t voiceId, uint16_t index,
                            const uint8_t *data, uint8_t length) {
  Packet p = newPacket(PKT_AUDIO_CHUNK);
  p.user_id = userId;
  p.ref_id = voiceId;
  p.accuracy_m = index;
  p.people = length;
  memcpy(p.message, data, length);
  xSemaphoreTake(lock, portMAX_DELAY);
  uint32_t id = sendWithRetries(p).msg_id;
  xSemaphoreGive(lock);
  return id;
}

bool nodeNextChat(uint16_t userId, uint32_t afterSeq, ChatEntry &out) {
  xSemaphoreTake(lock, portMAX_DELAY);
  const ChatSlot *best = nullptr;
  for (const ChatSlot &c : chat) {
    if (!c.used || c.e.seq <= afterSeq) continue;
    if (c.userId != userId && c.userId != 0) continue;
    if (!best || c.e.seq < best->e.seq) best = &c;
  }
  if (best) out = best->e;
  xSemaphoreGive(lock);
  return best != nullptr;
}

bool nodeReportStatus(uint32_t msgId, bool &delivered, uint8_t &attempts) {
  xSemaphoreTake(lock, portMAX_DELAY);
  Pending *e = findPending(msgId);
  if (e) {
    delivered = e->delivered;
    attempts = e->pkt.attempt + 1;
  }
  xSemaphoreGive(lock);
  return e != nullptr;
}

// Resend every unACKed report whose timer is up. Backoff: 3 s, 6 s, 12 s, 15 s ...
static void retryPending() {
  uint32_t now = millis();
  for (Pending &e : pending) {
    if (!e.used || e.delivered || (int32_t)(now - e.nextSend) < 0) continue;
    if (e.pkt.attempt >= MAX_ATTEMPTS) {
      Serial.printf("[retry] %08X: out of attempts\n", e.pkt.msg_id);
      e.used = false;
      continue;
    }
    // Same msg_id so the backend can dedup; fresh path/ttl for the new trip.
    e.pkt.attempt++;
    e.pkt.last_hop = NODE_ID;
    e.pkt.ttl = DEFAULT_TTL;
    e.pkt.path_len = 1;
    e.pkt.path[0] = NODE_ID;
    transmit(e.pkt);
    e.interval = min<uint32_t>(e.interval * 2, RETRY_MAX_MS);
    e.nextSend = now + e.interval + random(0, 500);  // jitter so nodes don't retry in sync
  }
}

// ---------- mesh receive ----------
// Runs under the lock. Returns true if the (updated) packet should be forwarded;
// loop() does that after releasing the lock so the web servers aren't blocked.
static bool handleRx(RxItem &item) {
  Packet &p = item.pkt;
  if (!isValid(p)) return false;
  if (p.last_hop == NODE_ID) return false;
  if (!isNeighbor(p.last_hop)) return false;  // filter BEFORE dedup, or a non-neighbor copy would "use up" the id
  learnNeighbor(p.last_hop, item.mac);
  if (p.type == PKT_HEARTBEAT && p.origin == GATEWAY_ID) return false;  // gateway hello: only there to learn its MAC
  if (p.origin == NODE_ID) return false;
  if (alreadySeen(p)) return false;
  markSeen(p);

  Serial.printf("[rx] %s id=%08X attempt=%u origin=%u from=%u ttl=%u rssi=%d\n",
                typeName(p.type), p.msg_id, p.attempt, p.origin, p.last_hop, p.ttl, item.rssi);

  // An ACK for one of OUR reports/replies: stop retrying. No need to forward it further.
  if (p.type == PKT_ACK) {
    Pending *e = findPending(p.ref_id);
    if (e) {
      if (!e->delivered) {
        Serial.printf("[ack] %08X delivered after %u attempt(s)\n", p.ref_id, e->pkt.attempt + 1);
        triggerAckBlink();
        if (e->pkt.type == PKT_REPORT) buzzerTrigger(BUZZER_ACK_RECEIVED);
      }
      e->delivered = true;
      if (ChatSlot *c = findChat(p.ref_id, true)) c->e.delivered = true;
      return false;
    }
  }

  // Incoming SOS report relayed through this node: dedup local alert by msg_id
  // (ignoring attempt) so retries keep forwarding without re-triggering buzzer/LED.
  if (p.type == PKT_REPORT) {
    if (!isSosAlertSeen(p.msg_id)) {
      markSosAlertSeen(p.msg_id);
      Serial.printf("[sos] new alert %08X from node %u (cat=%u, people=%u)\n",
                    p.msg_id, p.origin, p.category, p.people);
      triggerSosAlert(true);
    } else {
      Serial.printf("[sos] dedup alert %08X attempt=%u (already alerted)\n", p.msg_id, p.attempt);
    }
  }

  // A responder message for phones on this node: keep it for the page to show.
  // The gateway sends each message a few times; only the first copy is kept.
  if (p.type == PKT_MESSAGE && (p.target == NODE_ID || p.target == TARGET_ALL)) {
    if (!isSosAlertSeen(p.msg_id)) {
      markSosAlertSeen(p.msg_id);
      if (!findChat(p.msg_id, false)) {
        addChat(p.user_id, p.msg_id, p.ref_id, false, p.location, p.message);
        Serial.printf("[msg] %08X for user %u from \"%s\": %s\n", p.msg_id, p.user_id, p.location, p.message);
      }
      triggerSosAlert(false);  // visual flash only: normal messages stay silent
      // Send delivery confirmation back to gateway for this downlink message.
      Packet mack = newPacket(PKT_MSG_ACK);
      mack.ref_id = p.msg_id;
      mack.user_id = p.user_id;
      mack.category = 1;  // stage: 1 = node_received
      transmit(mack);
      Serial.printf("[msg_ack] sent for %08X\n", p.msg_id);
    }
    if (p.target == NODE_ID) return false;  // it was only for us: no need to pass it on
  }

  // Voice metadata/chunks are written to LittleFS by web.cpp as they arrive.
  // Relays still forward them below; only the targeted access node stores them.
  // people == 0 means notification only: the recording lives on the laptop and
  // the phone fetches it over HTTP; no audio chunks travel over ESP-NOW.
  if (p.type == PKT_AUDIO_META && (p.target == NODE_ID || p.target == TARGET_ALL)) {
    if (p.people == 0) {
      if (!findChat(p.msg_id, false)) {
        addChat(p.user_id, p.msg_id, p.ref_id, false, "Portal", "Voice message", true, p.msg_id,
                p.category, p.accuracy_m);
        triggerSosAlert(false);  // normal downlink voice notification stays silent
      }
      Packet mack = newPacket(PKT_MSG_ACK);
      mack.ref_id = p.msg_id;
      mack.user_id = p.user_id;
      mack.category = 1;  // stage: voice notification received by target node
      transmit(mack);
    } else if (nodePrepareIncomingAudio(p.user_id, p.msg_id, p.category, p.people, p.accuracy_m)) {
      addChat(p.user_id, p.msg_id, p.ref_id, false, "Portal", "Voice message", true, p.msg_id,
              p.category, p.accuracy_m);
      Packet mack = newPacket(PKT_MSG_ACK);
      mack.ref_id = p.msg_id;
      mack.user_id = p.user_id;
      mack.category = 2;  // stage: complete audio file written on target node
      transmit(mack);
    }
    if (p.target == NODE_ID) return false;  // it was only for us: no need to pass it on
  }
  if (p.type == PKT_AUDIO_CHUNK && (p.target == NODE_ID || p.target == TARGET_ALL)) {
    if (nodeStoreIncomingAudioChunk(p.user_id, p.category, p.ref_id, p.accuracy_m,
                                    (const uint8_t *)p.message, p.people)) {
      addChat(p.user_id, p.ref_id, 0, false, "Portal", "Voice message", true, p.ref_id, p.category, 0);
      Packet mack = newPacket(PKT_MSG_ACK);
      mack.ref_id = p.ref_id;
      mack.user_id = p.user_id;
      mack.category = 2;  // stage: complete audio file written on target node
      transmit(mack);
    }
    if (p.target == NODE_ID) return false;  // it was only for us: no need to pass it on
  }

  if (p.ttl <= 1) {
    Serial.println("[rx] ttl expired, not forwarding");
    return false;
  }
  p.ttl--;
  p.last_hop = NODE_ID;
  if (p.path_len < MAX_PATH) p.path[p.path_len++] = NODE_ID;
  return true;
}

// Called WITHOUT the lock: the jitter wait doesn't touch shared state.
static void forward(const Packet &p) {
  delay(random(10, 61));  // jitter so neighbors don't all transmit at once
  sendPacket(p);
  Serial.printf("[fwd] %s id=%08X ttl=%u\n", typeName(p.type), p.msg_id, p.ttl);
}

// If PORTAL_MAC is set, follow the laptop's DHCP lease (with an ARP fallback)
// so help/help.com points at the laptop even if a phone connected first.
static uint8_t portalMac[6];
static bool portalMacValid = false;
static uint32_t lastPortalCheck = 0;

static void initPortalMac() {
  unsigned int b[6];
  if (sscanf(PORTAL_MAC, "%x:%x:%x:%x:%x:%x", &b[0], &b[1], &b[2], &b[3], &b[4], &b[5]) == 6) {
    for (int i = 0; i < 6; i++) portalMac[i] = (uint8_t)b[i];
    portalMacValid = true;
    Serial.printf("[dns] tracking laptop MAC %02X:%02X:%02X:%02X:%02X:%02X\n",
                  portalMac[0], portalMac[1], portalMac[2], portalMac[3], portalMac[4], portalMac[5]);
  }
}

static void updatePortalDns() {
  if (!portalMacValid) return;
  uint32_t now = millis();
  if (now - lastPortalCheck < 1000) return;
  lastPortalCheck = now;

  wifi_sta_list_t stations;
  if (esp_wifi_ap_get_sta_list(&stations) != ESP_OK || stations.num <= 0) return;

  // Both APIs take the MAC as input and fill in the IP. Try the DHCP lease
  // first, then the ARP cache (covers static IPs / expired leases).
  esp_netif_pair_mac_ip_t pair = {};
  memcpy(pair.mac, portalMac, 6);
  esp_err_t err = esp_netif_dhcps_get_clients_by_mac(WiFi.AP.netif(), 1, &pair);
  if (err != ESP_OK || pair.ip.addr == 0) {
    pair.ip.addr = 0;
    memcpy(pair.mac, portalMac, 6);
    err = esp_netif_arp_get_client_by_mac(WiFi.AP.netif(), &pair);
  }
  if (err != ESP_OK || pair.ip.addr == 0) return;

  IPAddress ip(esp_ip4_addr1(&pair.ip), esp_ip4_addr2(&pair.ip),
              esp_ip4_addr3(&pair.ip), esp_ip4_addr4(&pair.ip));
  if (ip != portalIp) {
    portalIp = ip;
    Serial.printf("[dns] laptop lease %s -> portal names\n", portalIp.toString().c_str());
  }
}

// ---------- targeted local DNS + captive-portal probes ----------
// Only portal names and OS captive-portal probe hosts resolve to the laptop.
// Every other name gets NXDOMAIN so this AP is not a catch-all redirect.
static const char *kPortalHosts[] = {
  "help", DNS_HOSTNAME, "www.help.com",
  "connectivitycheck.gstatic.com",
  "clients3.google.com",
  "clients4.google.com",
  "www.msftconnecttest.com",
  "ipv6.msftconnecttest.com",
  "www.msftncsi.com",
  "dns.msftncsi.com",
  "captive.apple.com",
  "detectportal.firefox.com",
  "connectivity-check.ubuntu.com",
  "nmcheck.gnome.org",
};

static bool isPortalHost(const char *name) {
  for (const char *host : kPortalHosts) {
    if (strcasecmp(name, host) == 0) return true;
  }
  return false;
}

// Decodes a DNS name (lower-case, no trailing dot) and advances `off` past it.
static bool dnsReadName(const uint8_t *buf, size_t len, size_t &off, char *out, size_t outLen) {
  size_t pos = off, outPos = 0;
  bool jumped = false;
  uint8_t jumps = 0;
  while (pos < len) {
    uint8_t label = buf[pos++];
    if (label == 0) {
      if (!jumped) off = pos;
      if (outPos && out[outPos - 1] == '.') outPos--;
      out[outPos] = '\0';
      return true;
    }
    if ((label & 0xC0) == 0xC0) {
      if (pos >= len || ++jumps > 8) return false;
      size_t ptr = ((size_t)(label & 0x3F) << 8) | buf[pos++];
      if (ptr >= len) return false;
      if (!jumped) off = pos;
      pos = ptr;
      jumped = true;
      continue;
    }
    if ((label & 0xC0) || pos + label > len || outPos + label + 1 >= outLen) return false;
    for (uint8_t i = 0; i < label; i++) out[outPos++] = (char)tolower(buf[pos++]);
    out[outPos++] = '.';
  }
  return false;
}

static void dnsHandleQuery(const uint8_t *buf, size_t len, const IPAddress &client, uint16_t port) {
  if (len < 12 || (buf[2] & 0x80) || buf[4] != 0 || buf[5] != 1) return;  // one standard query
  char name[128];
  size_t off = 12;
  if (!dnsReadName(buf, len, off, name, sizeof(name))) return;
  if (off + 4 > len) return;
  uint16_t qtype = ((uint16_t)buf[off] << 8) | buf[off + 1];
  uint16_t qclass = ((uint16_t)buf[off + 2] << 8) | buf[off + 3];
  size_t qEnd = off + 4;
  if (qEnd > 512 - 16) return;

  bool allowed = (qclass == 1) && isPortalHost(name);
  bool answerA = allowed && qtype == 1;  // A; AAAA/other get NOERROR/NODATA

  uint8_t resp[512];
  memcpy(resp, buf, qEnd);
  resp[2] = 0x84 | (buf[2] & 0x01);  // QR=1, AA=1, copy RD
  resp[3] = 0x80 | (allowed ? 0x00 : 0x03);  // RA=1; NOERROR or NXDOMAIN
  resp[6] = 0; resp[7] = answerA ? 1 : 0;   // ANCOUNT
  resp[8] = 0; resp[9] = 0;                // NSCOUNT
  resp[10] = 0; resp[11] = 0;              // ARCOUNT

  size_t rlen = qEnd;
  if (answerA) {
    resp[rlen++] = 0xC0; resp[rlen++] = 0x0C;  // name pointer to question
    resp[rlen++] = 0x00; resp[rlen++] = 0x01;  // TYPE A
    resp[rlen++] = 0x00; resp[rlen++] = 0x01;  // CLASS IN
    resp[rlen++] = 0; resp[rlen++] = 0; resp[rlen++] = 0; resp[rlen++] = 60;
    resp[rlen++] = 0; resp[rlen++] = 4;
    for (int i = 0; i < 4; i++) resp[rlen++] = portalIp[i];
  }

  portalDns.beginPacket(client, port);
  portalDns.write(resp, rlen);
  portalDns.endPacket();
}

static void dnsProcess() {
  int packetSize;
  while ((packetSize = portalDns.parsePacket()) > 0) {
    uint8_t buf[512];
    int len = portalDns.read(buf, sizeof(buf));
    if (len > 0) dnsHandleQuery(buf, (size_t)len, portalDns.remoteIP(), portalDns.remotePort());
  }
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.printf("\n[boot] net0 node %d (access + relay)\n", NODE_ID);
  lock = xSemaphoreCreateMutex();
  initIndicators(true);

#if defined(AP_SSID)
  initRadio(AP_SSID);
#else
  char apName[16];
  snprintf(apName, sizeof(apName), "NET0-%d", NODE_ID);
  initRadio(apName);
#endif
  Serial.printf("[boot] AP \"%s\" up at %s\n", WiFi.softAPSSID().c_str(), WiFi.softAPIP().toString().c_str());

  // Targeted local DNS: portal names + OS captive-portal probes -> laptop IP.
  // Unexpected names get NXDOMAIN.
  if (!portalIp.fromString(PORTAL_IP) || portalIp == IPAddress(0, 0, 0, 0)) portalIp = WiFi.softAPIP();
  initPortalMac();
  portalDns.begin(53);
  Serial.printf("[boot] DNS help/help.com + captive probes -> %s\n", portalIp.toString().c_str());
  webBegin();
}

void loop() {
  dnsProcess();
  updatePortalDns();

  // One packet at a time, so the lock is released during each forward's jitter wait.
  static RxItem item;  // ~500 B, keep it off the loop task's stack
  while (xQueueReceive(rxQueue, &item, 0) == pdTRUE) {
    xSemaphoreTake(lock, portMAX_DELAY);
    bool fwd = handleRx(item);
    xSemaphoreGive(lock);
    if (fwd) forward(item.pkt);
  }

  xSemaphoreTake(lock, portMAX_DELAY);
  retryPending();
  if (millis() - lastHeartbeat >= HEARTBEAT_MS) {
    lastHeartbeat = millis();
    Packet hb = newPacket(PKT_HEARTBEAT);
    transmit(hb);
  }
  xSemaphoreGive(lock);

  updateIndicators();
  delay(1);
}
