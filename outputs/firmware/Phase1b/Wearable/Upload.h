#pragma once
#include <Arduino.h>
#include <ArduinoJson.h>

String randomHex();
String hexDigest(const uint8_t *data, size_t size);
bool validSecurityConfig();
bool syncPinnedClock();
bool serverSupportsCaptureProtocol();
bool serverSupportsBatteryStatus();
bool deviceControl(const char *path, JsonDocument &payload, JsonDocument &response);
const char *lastUploadError();
const char *terminalUploadRejection();
void feedLoopWatchdog();
bool uploadSegment(const String &base, const String &sidecar, JsonDocument &meta, size_t pcmBytes);
void closeUploadConnection();
void resetDrainThroughput();
unsigned drainThroughput();
bool dockPresent();

