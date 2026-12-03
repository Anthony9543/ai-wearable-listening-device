#include <ArduinoJson.h>
#include <ESP_I2S.h>
#include <Preferences.h>
#include <SD.h>
#include <SPI.h>
#include <WiFi.h>
#include <esp_timer.h>
#include <psa/crypto.h>

#include <atomic>
#include <cerrno>
#include <dirent.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <vector>

#include "Upload.h"

#if __has_include("Config.h")
#include "Config.h"
#else
#include "Config.example.h"
#endif

namespace {
constexpr char queueDir[] = "/sd/wearable";
constexpr unsigned sampleRate = 16000;
constexpr size_t sampleBytes = 2;
constexpr size_t fullBytes = sampleRate * sampleBytes * 300;
constexpr size_t blockBytes = 512;
constexpr unsigned maxBookmarks = 128;
constexpr uint32_t flushIntervalMs = 1000;
constexpr uint32_t minDockMs = 300;
constexpr uint64_t sdReserveBytes = 64 * 1024;
constexpr uint32_t wifiRetryMs = 15000;
static_assert(Config::statusLedPin == 4, "Use the external D3/GPIO4 LED. GPIO21 is SD chip select.");

enum class LedMode : uint8_t { idle, recording, docked, error };
std::atomic<LedMode> ledMode{LedMode::idle};
std::atomic<uint32_t> confirmUntilMs{0};
esp_timer_handle_t ledTimer;

I2SClass microphone;
bool clockSynced = false;
bool mounted = false;
bool captureFault = false;
bool storageFull = false;
bool uploadFault = false;
bool micRunning = false;
bool capturing = false;
bool recordingPaused = false;
bool docked = false;
bool waitingToDock = false;
bool clockRefreshedThisDock = false;
bool stationRequested = false;
bool wifiJoinAttempted = false;
bool wifiWasConnected = false;
bool buttonRaw = false;
bool buttonPressed = false;
bool buttonLongHandled = false;
volatile bool dockInterrupted = false;
uint64_t bootSamples = 0;
uint64_t nextRecording = 0;
unsigned sequence = 0;
unsigned bookmarkCount = 0;
uint32_t dockActiveSince = 0;
uint32_t buttonChangedAt = 0;
uint32_t buttonPressedAt = 0;
uint32_t nextSynthetic = 0;
uint32_t lastFlush = 0;
uint32_t lastNetworkAction = 0;
uint32_t lastUpload = 0;
String bootId;
String recordingId;
String activeBase;
String lastTried;
FILE *activePcm = nullptr;
size_t activeBytes = 0;
psa_hash_operation_t activeHash = PSA_HASH_OPERATION_INIT;

bool dockSignalActive() {
  return digitalRead(Config::dockPin) == (Config::dockActiveLow ? LOW : HIGH);
}

void ARDUINO_ISR_ATTR dockReleased() {
  dockInterrupted = true;
}

void updateLed(void *) {
  const uint32_t nowMs = millis();
  const LedMode mode = ledMode.load();
  uint32_t deadline = confirmUntilMs.load();
  const int32_t remaining = deadline ? static_cast<int32_t>(deadline - nowMs) : 0;
  if (deadline && remaining <= 0) confirmUntilMs.compare_exchange_strong(deadline, 0);
  bool on = false;
  if (mode == LedMode::error) on = nowMs % 250 < 125;
  else if (remaining > 0) on = ((320 - remaining) / 80) % 2 == 0;
  else if (mode == LedMode::docked) on = true;
  else if (mode == LedMode::recording) on = nowMs % 1000 < 500;
  digitalWrite(Config::statusLedPin, on ? HIGH : LOW);
}

void refreshLedMode() {
  if (captureFault || storageFull || uploadFault) ledMode.store(LedMode::error);
  else if (docked) ledMode.store(LedMode::docked);
  else ledMode.store(capturing ? LedMode::recording : LedMode::idle);
}

bool hasCaptureSpace() {
  const uint64_t total = SD.totalBytes();
  const uint64_t used = SD.usedBytes();
  return total >= used && total - used >= sdReserveBytes;
}

void checkCaptureSpace() {
  const bool low = !hasCaptureSpace();
  if (low && !storageFull) Serial.println("SD space low. Recording paused; queued files retained.");
  storageFull = low;
}

bool isHexId(const char *id) {
  if (!id[0] || strlen(id) > 64 || !isalnum(static_cast<unsigned char>(id[0]))) return false;
  for (const char *at = id; *at; ++at) {
    if (!isalnum(static_cast<unsigned char>(*at)) && *at != '-' && *at != '_' && *at != '.') return false;
  }
  return true;
}

bool syncedClock() {
  return clockSynced && time(nullptr) >= 1767225600;
}

bool syncFile(FILE *file) {
  return fflush(file) == 0 && fsync(fileno(file)) == 0;
}

bool exists(const String &path) {
  struct stat info;
  return stat(path.c_str(), &info) == 0;
}

bool discard(const String &path) {
  return unlink(path.c_str()) == 0 || errno == ENOENT;
}

bool commitJson(const String &path, JsonDocument &doc) {
  String temporary = path + ".tmp";
  FILE *file = fopen(temporary.c_str(), "wb");
  if (!file) return false;
  String json;
  const size_t serialized = serializeJson(doc, json);
  const bool written = serialized && fwrite(json.c_str(), 1, serialized, file) == serialized && syncFile(file);
  const bool closed = fclose(file) == 0;
  return written && closed && rename(temporary.c_str(), path.c_str()) == 0;
}

bool readJson(const String &path, String &raw, JsonDocument &doc) {
  struct stat info;
  if (stat(path.c_str(), &info) || info.st_size < 1 || info.st_size > 8192) return false;
  FILE *file = fopen(path.c_str(), "rb");
  if (!file) return false;
  raw = "";
  raw.reserve(info.st_size);
  char buffer[256];
  for (size_t remaining = info.st_size; remaining; ) {
    size_t count = fread(buffer, 1, min(remaining, sizeof buffer), file);
    if (!count) break;
    raw.concat(buffer, count);
    remaining -= count;
  }
  fclose(file);
  return raw.length() == static_cast<size_t>(info.st_size) && !deserializeJson(doc, raw);
}

std::vector<String> filesWithSuffix(const char *suffix) {
  std::vector<String> paths;
  DIR *directory = opendir(queueDir);
  if (!directory) return paths;
  const size_t suffixLength = strlen(suffix);
  while (auto *entry = readdir(directory)) {
    String name(entry->d_name);
    if ((name.startsWith("sim-") || name.startsWith("mic-")) && name.endsWith(suffix)) {
      paths.emplace_back(String(queueDir) + "/" + name.substring(0, name.length() - suffixLength));
    }
  }
  closedir(directory);
  return paths;
}

bool clearAcknowledged(const String &base) {
  // The ack marker remains if cleanup is interrupted. It never enters the upload scan.
  return discard(base + ".open") && discard(base + ".marks") &&
         discard(base + ".pcm") && discard(base + ".acked");
}

bool finalizeSegment(const String &base, size_t bytes, const String &digest) {
  String raw;
  JsonDocument meta;
  if (!readJson(base + ".open", raw, meta) || digest.length() != 64) return false;
  meta["sha256"] = digest;
  meta["complete"] = bytes == fullBytes;
  JsonArray bookmarks = meta["bookmarks"].to<JsonArray>();
  FILE *marks = fopen((base + ".marks").c_str(), "rb");
  if (marks) {
    uint32_t offset = 0;
    while (bookmarks.size() < maxBookmarks && fread(&offset, sizeof offset, 1, marks) == 1) {
      if (offset < bytes / sampleBytes) bookmarks.add(offset);
    }
    const bool valid = !ferror(marks);
    fclose(marks);
    if (!valid) return false;
  } else if (errno != ENOENT) {
    return false;
  }
  if (!commitJson(base + ".json", meta)) return false;
  // A surviving .open is safe: recovery recognizes the already-published .json.
  discard(base + ".open");
  discard(base + ".marks");
  return true;
}

String digestHex(const uint8_t (&digest)[32]) {
  char hex[65];
  for (unsigned i = 0; i < sizeof digest; ++i) snprintf(hex + 2 * i, 3, "%02x", digest[i]);
  return String(hex);
}

bool recoverSegment(const String &base) {
  if (exists(base + ".acked")) return clearAcknowledged(base);
  if (exists(base + ".json")) return discard(base + ".open") && discard(base + ".marks");
  String path = base + ".pcm";
  FILE *file = fopen(path.c_str(), "r+b");
  if (!file) return errno == ENOENT && discard(base + ".open") && discard(base + ".marks");
  struct stat info;
  bool good = fstat(fileno(file), &info) == 0 && info.st_size >= 0 && info.st_size <= fullBytes;
  const size_t bytes = good ? info.st_size & ~static_cast<size_t>(1) : 0;
  if (good && bytes != static_cast<size_t>(info.st_size)) {
    good = ftruncate(fileno(file), bytes) == 0 && syncFile(file);
  }
  psa_hash_operation_t hash = PSA_HASH_OPERATION_INIT;
  good = good && psa_hash_setup(&hash, PSA_ALG_SHA_256) == PSA_SUCCESS;
  uint8_t buffer[2048], digest[32];
  for (size_t remaining = bytes; good && remaining; ) {
    const size_t chunk = min(remaining, sizeof buffer);
    good = fread(buffer, 1, chunk, file) == chunk && psa_hash_update(&hash, buffer, chunk) == PSA_SUCCESS;
    remaining -= chunk;
    delay(0);
  }
  size_t digestLength;
  good = good && psa_hash_finish(&hash, digest, sizeof digest, &digestLength) == PSA_SUCCESS &&
         digestLength == sizeof digest;
  psa_hash_abort(&hash);
  const bool closed = fclose(file) == 0;
  if (!good || !closed) return false;
  if (!bytes) return discard(path) && discard(base + ".open") && discard(base + ".marks");
  return finalizeSegment(base, bytes, digestHex(digest));
}

bool newBootId() {
  Preferences preferences;
  if (!preferences.begin("wearable", false)) return false;
  uint64_t serial = preferences.getULong64("boot", 0);
  const bool saved = serial != UINT64_MAX && preferences.putULong64("boot", ++serial) == sizeof serial;
  preferences.end();
  char id[40];
  snprintf(id, sizeof id, "%012llx-%016llx",
           static_cast<unsigned long long>(ESP.getEfuseMac()), static_cast<unsigned long long>(serial));
  bootId = id;
  return saved;
}

bool openSegment() {
  activeBase = String(queueDir) + "/" + recordingId + "-" + String(sequence);
  if (exists(activeBase + ".open") || exists(activeBase + ".pcm") ||
      exists(activeBase + ".json") || exists(activeBase + ".acked")) return false;
  JsonDocument meta;
  meta["device_id"] = Config::deviceId;
  meta["recording_id"] = recordingId;
  meta["segment_seq"] = sequence;
  meta["boot_id"] = bootId;
  meta["format"]["sample_rate"] = sampleRate;
  meta["format"]["bits"] = 16;
  meta["format"]["channels"] = 1;
  if (syncedClock()) {
    time_t now = time(nullptr);
    struct tm utc;
    char stamp[25];
    gmtime_r(&now, &utc);
    strftime(stamp, sizeof stamp, "%Y-%m-%dT%H:%M:%SZ", &utc);
    meta["start_time"] = String(stamp);
    meta["time_confidence"] = "synced";
  } else {
    meta["start_time"] = nullptr;
    meta["time_confidence"] = "uncertain";
  }
  meta["monotonic_sample_offset"] = bootSamples;
  if (!commitJson(activeBase + ".open", meta)) return false;
  activePcm = fopen((activeBase + ".pcm").c_str(), "wb");
  if (!activePcm) return false;
  activeHash = psa_hash_operation_init();
  if (psa_hash_setup(&activeHash, PSA_ALG_SHA_256) != PSA_SUCCESS) {
    psa_hash_abort(&activeHash);
    fclose(activePcm);
    activePcm = nullptr;
    return false;
  }
  activeBytes = 0;
  bookmarkCount = 0;
  lastFlush = millis();
  return true;
}

bool closeSegment() {
  if (!activePcm) return true;
  const bool synced = syncFile(activePcm);
  const bool closed = fclose(activePcm) == 0;
  activePcm = nullptr;
  uint8_t digest[32];
  size_t digestLength;
  const bool hashed = psa_hash_finish(&activeHash, digest, sizeof digest, &digestLength) == PSA_SUCCESS &&
                      digestLength == sizeof digest;
  psa_hash_abort(&activeHash);
  if (!synced || !closed || !hashed) return false;
  if (!activeBytes) return recoverSegment(activeBase);
  return finalizeSegment(activeBase, activeBytes, digestHex(digest));
}

void stopCapture() {
  capturing = false;
  if (micRunning) {
    microphone.end();
    micRunning = false;
  }
  if (!closeSegment()) captureFault = true;
}

void stopAfterWriteError() {
  // Keep .open and the bytes that reached the card for startup recovery. The
  // in-memory digest no longer reliably describes the file after a write error.
  captureFault = true;
  capturing = false;
  if (micRunning) {
    microphone.end();
    micRunning = false;
  }
  if (activePcm) {
    fclose(activePcm);
    activePcm = nullptr;
    psa_hash_abort(&activeHash);
  }
  Serial.println("Capture error. Keep the card inserted and restart for recovery.");
}

void startCapture() {
  if (captureFault) return;
  checkCaptureSpace();
  if (storageFull) return;
  recordingId = String(Config::enableMicrophone ? "mic-" : "sim-") + bootId + "-" + String(++nextRecording);
  sequence = 0;
  nextSynthetic = millis();
  if (Config::enableMicrophone) {
    microphone.setPinsPdmRx(42, 41);
    microphone.setTimeout(60);
    micRunning = microphone.begin(I2S_MODE_PDM_RX, sampleRate, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO);
    if (!micRunning) {
      captureFault = true;
      Serial.println("Could not start PDM microphone.");
      return;
    }
  }
  capturing = true;
}

void captureBookmark() {
  if (!activePcm || !activeBytes || bookmarkCount >= maxBookmarks) return;
  FILE *file = fopen((activeBase + ".marks").c_str(), "ab");
  if (file) {
    const uint32_t offset = activeBytes / sampleBytes - 1;
    const bool written = fwrite(&offset, sizeof offset, 1, file) == 1 && syncFile(file);
    const bool closed = fclose(file) == 0;
    if (written && closed) {
      ++bookmarkCount;
      return;
    }
  }
  stopAfterWriteError();
}

void handleButton() {
  if (Config::bookmarkPin < 0) return;
  const uint32_t now = millis();
  const bool pressed = digitalRead(Config::bookmarkPin) == LOW;
  if (pressed != buttonRaw) {
    buttonRaw = pressed;
    buttonChangedAt = now;
  }
  if (buttonPressed != buttonRaw && now - buttonChangedAt >= 30) {
    buttonPressed = buttonRaw;
    if (buttonPressed) {
      buttonPressedAt = buttonChangedAt;
      buttonLongHandled = false;
    } else if (!buttonLongHandled && capturing) {
      captureBookmark();
    }
  }
  if (buttonPressed && buttonRaw && !buttonLongHandled && now - buttonPressedAt >= 2000) {
    buttonLongHandled = true;
    recordingPaused = !recordingPaused;
    if (recordingPaused) stopCapture();
    else startCapture();
    if (!captureFault && !storageFull) confirmUntilMs.store(millis() + 320);
    Serial.println(recordingPaused ? "Recording paused by button." : "Recording enabled by button.");
  }
}

void captureBlock() {
  if (!activePcm && !openSegment()) {
    stopAfterWriteError();
    return;
  }
  uint8_t data[blockBytes];
  const size_t capacity = min(sizeof data, fullBytes - activeBytes);
  size_t count;
  if (micRunning) {
    count = microphone.readBytes(reinterpret_cast<char *>(data), capacity);
    if (count > capacity || count % sampleBytes) {
      stopAfterWriteError();
      return;
    }
  } else {
    if (static_cast<int32_t>(millis() - nextSynthetic) < 0) return;
    nextSynthetic = millis() + capacity * 1000 / (sampleRate * sampleBytes);
    count = capacity;
    for (size_t sample = 0; sample < count / sampleBytes; ++sample) {
      const uint16_t value = (bootSamples + sample) % 40 < 20 ? 450 : static_cast<uint16_t>(-450);
      data[sample * 2] = value & 0xff;
      data[sample * 2 + 1] = value >> 8;
    }
  }
  if (!count) {
    static uint32_t lastReadFailure = 0;
    if (millis() - lastReadFailure >= 1000) {
      Serial.println("No PCM read from microphone.");
      lastReadFailure = millis();
    }
    return;
  }
  if (fwrite(data, 1, count, activePcm) != count || psa_hash_update(&activeHash, data, count) != PSA_SUCCESS) {
    stopAfterWriteError();
    return;
  }
  activeBytes += count;
  bootSamples += count / sampleBytes;
  if (millis() - lastFlush >= flushIntervalMs) {
    if (!syncFile(activePcm)) {
      stopAfterWriteError();
      return;
    }
    lastFlush = millis();
    checkCaptureSpace();
    if (storageFull) {
      stopCapture();
      return;
    }
  }
  if (activeBytes == fullBytes) {
    if (!closeSegment()) {
      stopAfterWriteError();
      return;
    }
    ++sequence;
  }
}

bool nextUploadPath(String &result) {
  DIR *directory = opendir(queueDir);
  if (!directory) return false;
  String first, next;
  while (true) {
    errno = 0;
    const auto *entry = readdir(directory);
    if (!entry) break;
    String name(entry->d_name);
    if (!(name.startsWith("sim-") || name.startsWith("mic-")) || !name.endsWith(".json")) continue;
    String path = String(queueDir) + "/" + name.substring(0, name.length() - 5);
    if (!first.length() || path < first) first = path;
    if (path > lastTried && (!next.length() || path < next)) next = path;
  }
  const bool scanned = errno == 0;
  closedir(directory);
  result = next.length() ? next : first;
  return scanned;
}

bool sendNext() {
  String base;
  if (!nextUploadPath(base)) {
    Serial.println("Could not read the SD upload queue.");
    return false;
  }
  if (!base.length()) return true;
  lastTried = base;
  // Recording provenance lives in the persisted filename and sidecar ID.
  // A later synthetic configuration must never send previous microphone data in plaintext.
  if (base.startsWith(String(queueDir) + "/mic-") && (!Config::useTls || !Config::hmacKey[0])) {
    Serial.println("Microphone segment retained. TLS and signing are required.");
    return false;
  }
  JsonDocument meta;
  String sidecar;
  struct stat info;
  if (!readJson(base + ".json", sidecar, meta) ||
      meta["device_id"] != Config::deviceId || !meta["sha256"].is<const char *>() ||
      stat((base + ".pcm").c_str(), &info) != 0 || info.st_size <= 0 || info.st_size > fullBytes) {
    Serial.println("Queue entry could not be read. Files retained.");
    return false;
  }
  const String expected = String(queueDir) + "/" + meta["recording_id"].as<String>() + "-" +
                          String(meta["segment_seq"].as<unsigned>());
  if (base != expected || !uploadSegment(base, sidecar, meta, info.st_size) || !dockPresent()) return false;
  if (rename((base + ".json").c_str(), (base + ".acked").c_str()) != 0) return false;
  const bool cleared = clearAcknowledged(base);
  if (storageFull) checkCaptureSpace();
  return cleared;
}

void dockTick() {
  if (!dockPresent() || !Config::serverHost[0] || !Config::wifiSsid[0]) return;
  const uint32_t now = millis();
  if (!stationRequested) {
    if (now - lastNetworkAction < wifiRetryMs) return;
    stationRequested = WiFi.mode(WIFI_STA);
    uploadFault = !stationRequested;
    lastNetworkAction = now;
    return;
  }
  if (!WiFi.STA.started()) {
    if (now - lastNetworkAction >= wifiRetryMs) {
      uploadFault = true;
      WiFi.mode(WIFI_OFF);
      stationRequested = false;
      wifiJoinAttempted = false;
    }
    return;
  }
  if (WiFi.status() != WL_CONNECTED) {
    if (!wifiJoinAttempted || now - lastNetworkAction >= wifiRetryMs) {
      if (wifiJoinAttempted) uploadFault = true;
      wifiJoinAttempted = true;
      lastNetworkAction = now;
      WiFi.setAutoReconnect(false);
      if (!WiFi.setTxPower(static_cast<wifi_power_t>(Config::wifiTxPowerQuarterDbm))) {
        uploadFault = true;
        Serial.println("Could not set Wi-Fi TX power; Wi-Fi join deferred.");
        return;
      }
      Serial.printf("Wi-Fi TX limit %.2f dBm (driver reports %.2f dBm)\n",
                    Config::wifiTxPowerQuarterDbm / 4.0, static_cast<int>(WiFi.getTxPower()) / 4.0);
      if (!dockPresent()) return;
      WiFi.begin(Config::wifiSsid, Config::wifiPassword);
    }
    wifiWasConnected = false;
    return;
  }
  if (!wifiWasConnected) {
    wifiWasConnected = true;
    uploadFault = false;
  }
  if (now - lastUpload >= 3000) {
    if (Config::useTls && !clockRefreshedThisDock) {
      clockRefreshedThisDock = syncPinnedClock();
      if (clockRefreshedThisDock) clockSynced = true;
      uploadFault = !clockRefreshedThisDock;
      if (uploadFault && dockPresent()) Serial.println("Pinned clock sync failed; uploads deferred.");
    } else {
      uploadFault = !sendNext();
    }
    lastUpload = millis();
  }
}
}  // namespace

bool dockPresent() {
  return !dockInterrupted && dockSignalActive();
}

void setup() {
  Serial.begin(115200);
  pinMode(Config::statusLedPin, OUTPUT);
  const esp_timer_create_args_t timerArgs{.callback = updateLed, .name = "status-led"};
  if (esp_timer_create(&timerArgs, &ledTimer) == ESP_OK) esp_timer_start_periodic(ledTimer, 20000);
  ledMode.store(LedMode::error);
  pinMode(Config::dockPin, Config::dockActiveLow ? INPUT_PULLUP : INPUT_PULLDOWN);
  attachInterrupt(digitalPinToInterrupt(Config::dockPin), dockReleased, Config::dockActiveLow ? RISING : FALLING);
  if (Config::bookmarkPin >= 0) pinMode(Config::bookmarkPin, INPUT_PULLUP);
  WiFi.persistent(false);
  WiFi.mode(WIFI_OFF);
  if (!isHexId(Config::deviceId) || !validSecurityConfig()) {
    Serial.println("Invalid device ID or security configuration. Capture and upload disabled.");
    return;
  }
  if (psa_crypto_init() != PSA_SUCCESS) {
    Serial.println("Could not initialize cryptography.");
    return;
  }
  SPI.begin(7, 8, 9, 21);
  if (!SD.begin(21, SPI, 10000000, "/sd") || SD.cardType() == CARD_NONE) {
    Serial.println("No usable microSD card.");
    return;
  }
  if (mkdir(queueDir, 0755) != 0 && errno != EEXIST) return;
  if (!newBootId()) {
    Serial.println("Could not reserve a boot identity.");
    return;
  }
  for (const String &base : filesWithSuffix(".acked")) clearAcknowledged(base);
  for (const String &base : filesWithSuffix(".open")) {
    if (!recoverSegment(base)) Serial.println("Unfinished segment retained for recovery.");
  }
  mounted = true;
  refreshLedMode();
  Serial.println(Config::enableMicrophone ? "Ready. Microphone mode." : "Ready. Synthetic PCM mode.");
}

void loop() {
  if (!mounted) {
    delay(200);
    return;
  }
  const bool signal = dockSignalActive();
  if (docked && (!signal || dockInterrupted)) {
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
    docked = false;
    waitingToDock = false;
    stationRequested = false;
    wifiJoinAttempted = false;
    wifiWasConnected = false;
    uploadFault = false;
    if (storageFull) checkCaptureSpace();
    Serial.println("Undocked.");
  }
  if (signal && !docked) {
    if (!waitingToDock || dockInterrupted) {
      dockInterrupted = false;
      waitingToDock = true;
      dockActiveSince = millis();
    }
    if (millis() - dockActiveSince >= minDockMs && dockPresent()) {
      stopCapture();
      docked = true;
      clockRefreshedThisDock = false;
      lastNetworkAction = millis() - wifiRetryMs;
      lastUpload = millis() - 3000;
      Serial.println("Docked.");
    }
  } else if (!signal) {
    waitingToDock = false;
  }
  refreshLedMode();
  if (docked) {
    buttonRaw = buttonPressed = buttonLongHandled = false;
    dockTick();
  } else {
    if (!signal) handleButton();
    if (!capturing && !signal && !captureFault && !storageFull && !recordingPaused) startCapture();
    if (capturing) captureBlock();
  }
  refreshLedMode();
  delay(1);
}

