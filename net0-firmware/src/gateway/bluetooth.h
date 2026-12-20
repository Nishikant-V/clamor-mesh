// BLE link from the gateway to the laptop backend (portal-end/backend/esp_manager.py).
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "packet.h"

void setupBluetooth();
void updateBluetooth();
bool bluetoothConnected();

// Adds a packet to the outgoing queue. A background task sends queued packets
// (oldest first) whenever a laptop is connected, and only removes each one
// after it has been sent. msgId != 0 skips packets whose msg_id is already
// waiting (retries of the same report). Returns false if the queue is full.
bool queueForBackend(const uint8_t *payload, size_t len, uint32_t msgId);
unsigned backendQueueDepth();

// Called from the BLE sender task after a queued frame either finished all
// notification chunks (success=true) or failed before all chunks were accepted
// (success=false). packetType is the payload's Packet.type byte. The callback
// must be non-blocking and thread-safe.
typedef void (*BleSendResultCallback)(uint8_t packetType, uint32_t msgId, bool success);
void setBleSendResultCallback(BleSendResultCallback callback);

// Pops the next report/user_reply msg_id the backend has ACKed (saved). Returns false if none.
// The gateway floods these back into the mesh so the origin node stops retrying.
bool nextBackendAck(uint32_t &msgId);

// Pops the next responder message frame (BK_MESSAGE_LEN bytes, decode with
// bkDecodeMessage). Returns false if none. The gateway floods it to the nodes.
bool nextBackendMessage(uint8_t *frame);

// Pops one staged packed voice Packet written by a future backend reassembler.
// The caller floods it over ESP-NOW; normal relay rules handle subsequent hops.
bool nextBackendAudio(Packet &packet);
