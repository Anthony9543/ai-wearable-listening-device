#include <ArduinoJson.h>
#include <driver/i2s_pdm.h>
#include <Preferences.h>
#include <SD.h>
#include <SPI.h>
#include <WiFi.h>
#include <esp_heap_caps.h>
#include <esp_wifi.h>
#include <esp_mac.h>
#include <esp_system.h>
#include <esp_task_wdt.h>
#include <esp_timer.h>
#include <psa/crypto.h>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <dirent.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>
#include <vector>

#include "CapturePolicy.h"
#include "SpeechScore.h"
#include "ImaAdpcm.h"
#include "Upload.h"
SET_LOOP_TASK_STACK_SIZE(16 * 1024);

#if __has_include("Config.h")
#include "Config.h"
#else
#include "Config.example.h"
#endif

#ifndef BENCH_USB_POWER
#define BENCH_USB_POWER 0
#endif
#ifndef BENCH_WIFI_TX_QUARTER_DBM
#define BENCH_WIFI_TX_QUARTER_DBM 68
#endif
#ifndef BENCH_USB_MIC_TEST
#define BENCH_USB_MIC_TEST 0
#endif
#ifndef BENCH_USB_MIC_SECONDS
#define BENCH_USB_MIC_SECONDS 30
#endif
#ifndef BENCH_SYNTHETIC_PCM
#define BENCH_SYNTHETIC_PCM (BENCH_USB_POWER && !BENCH_USB_MIC_TEST)
#endif
// Enable after installing and calibrating the D4-to-BAT divider.
#ifndef WEARABLE_PCM_CODEC
#define WEARABLE_PCM_CODEC 0
#endif
#ifndef WEARABLE_BATTERY_SENSE
#define WEARABLE_BATTERY_SENSE 0
#endif
#ifndef DOCK_RELEASE_DEBOUNCE_MS
#define DOCK_RELEASE_DEBOUNCE_MS 2000
#endif
#ifndef DOCK_ASSERT_DEBOUNCE_MS
#define DOCK_ASSERT_DEBOUNCE_MS 2000
#endif

namespace {
constexpr bool usbBench = BENCH_USB_POWER != 0;
constexpr bool usbMicTest = BENCH_USB_MIC_TEST != 0;
constexpr bool syntheticBench = BENCH_SYNTHETIC_PCM != 0;
constexpr bool production = !usbBench && !syntheticBench;
constexpr bool adpcmCapture = WEARABLE_PCM_CODEC == 0;
constexpr bool batterySense = production && WEARABLE_BATTERY_SENSE != 0;
constexpr uint32_t batteryCheckMs = 5000;
CapturePolicy::BatteryGuard batteryGuard;
constexpr uint32_t usbMicSeconds = BENCH_USB_MIC_SECONDS;
static_assert(!usbMicTest || (usbMicSeconds > 0 && usbMicSeconds <= 120), "Invalid USB microphone take length");
static_assert(!usbMicTest || usbBench, "USB microphone test requires USB bench power");
static_assert(!usbBench || (syntheticBench != usbMicTest && Config::useTls && Config::hmacKey[0]),
              "USB bench requires matching capture mode, TLS, and HMAC");
char deviceId[18];
bool serialDock = false;
bool testCaptureRequested = false;
uint32_t testCaptureStarted = 0;
constexpr char queueDir[] = "/sd/wearable";
constexpr char rejectedDir[] = "/sd/wearable/rejected";
constexpr unsigned terminalRetries = 3;
constexpr uint64_t terminalRetrySeconds = 60;
constexpr unsigned sampleRate = 16000;
constexpr size_t sampleBytes = 2;
constexpr unsigned micDmaFrames = 1020;
constexpr unsigned micDmaDescriptors = 34;
constexpr unsigned micBufferMs = micDmaFrames * micDmaDescriptors * 1000 / sampleRate;
constexpr uint32_t micDmaCaps = MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA;
static_assert(micDmaFrames * sampleBytes <= 4092, "PCM DMA descriptor exceeds 4092 bytes");
static_assert((micDmaDescriptors - 1) * micDmaFrames * 1000 / sampleRate >= 2000,
              "Microphone DMA must hold at least two seconds with one descriptor in flight");
constexpr size_t fullBytes = sampleRate * sampleBytes * 300;
constexpr int batteryPin = 5;
constexpr char firmwareVersion[] = "1.5.0";
constexpr size_t blockBytes = 512;
constexpr unsigned maxBookmarks = 128;
constexpr uint32_t flushIntervalMs = 5000;
constexpr uint32_t releaseDebounceUs = DOCK_RELEASE_DEBOUNCE_MS * 1000;
static_assert(DOCK_RELEASE_DEBOUNCE_MS >= 50 && DOCK_RELEASE_DEBOUNCE_MS <= 5000, "Dock release debounce must be 50–5000 ms");
constexpr uint32_t wifiRetryMs = 15000;
static_assert(Config::statusLedPin == 4, "Use the external D3/GPIO4 LED. GPIO21 is SD chip select.");

enum class LedMode : uint8_t { idle, recording, docked, error };
std::atomic<LedMode> ledMode{LedMode::idle};
std::atomic<uint32_t> confirmUntilMs{0};
std::atomic<unsigned> brightness{100};
esp_timer_handle_t ledTimer;

i2s_chan_handle_t microphone = nullptr;
volatile uint32_t droppedSamples = 0;
uint32_t dropBaseline = 0;
uint32_t maxWriteUs = 0, maxSyncUs = 0;
int undockedMv = 0;
uint32_t undockedAt = 0;
uint64_t undockedUtc = 0;
bool haveUndockedSample = false;
const char *chargeState = nullptr;
uint32_t chargeWindow = 0;
bool lastChargeLevel = false;
unsigned chargeEdges = 0;
bool chargeChanged = false;
uint32_t radioSleepUntil = 0;
bool settingsRegression = false;
bool clockSynced = false;
bool mounted = false;
bool ready = false;
bool captureFault = false;
unsigned unrecoveredCount = 0;
bool storageFull = false;
bool storageStoppedThisWear = false;
bool recordedThisWear = false;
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
bool statusSent = false;
bool drainEndReported = false;
bool draining = false;
bool settingsFetched = false;
bool initialSettingsAttempted = false;
unsigned wifiAttempts = 0;
std::atomic<unsigned> disconnectReason{0};
constexpr char batteryActiveLog[] = "/sd/wearable-battery.log";
constexpr char batterySendLog[] = "/sd/wearable-battery.pending";
constexpr uint32_t batteryTelemetryMs = 60000;
constexpr long maxBatteryLogBytes = 2 * 1024 * 1024;
uint32_t batteryLoggedAt = 0;
long batteryCursor = 0;
bool batteryLogged = false, batteryBacklog = false;
int batteryTelemetryMv = 0;
bool batterySampled = false;
int batteryAdcMv = 0;
int batteryMv = 0;
bool buttonRaw = false;
bool buttonPressed = false;
bool buttonLongHandled = false;
bool dockInterrupted = false;
bool watchdogArmed = false;
portMUX_TYPE dockMux = portMUX_INITIALIZER_UNLOCKED;
volatile bool physicalReleased = false, physicalReleaseLatched = false;
volatile uint32_t physicalReleaseUs = 0;
int effectiveTxQuarterDbm = -1;
String lastRejectedCode;
String terminalRecording;
const char *bootResetName = "UNKNOWN";
uint64_t resetCount = 0;
uint64_t bootSamples = 0;
uint64_t nextRecording = 0;
unsigned sequence = 0;
unsigned bookmarkCount = 0;
uint32_t dockActiveSince = 0;
bool observedUndocked = false;
uint32_t dockNumber = 0;
int64_t dockStartedUs = 0;
struct DockBoundary {
  uint64_t startedMs;
  char id[65];
};
DockBoundary dockBoundary{};
bool dockClearFailed = false;
uint32_t dockClearAttemptMs = 0;
constexpr uint32_t dockClearRetryMs = 2000;

bool persistDockBoundary(const DockBoundary &value) {
  Preferences preferences;
  return preferences.begin("wearable", false) &&
         preferences.putBytes("dock-boundary", &value, sizeof value) == sizeof value;
}

void recordStableUndock() {
  if (observedUndocked) return;
  if (dockClearFailed && millis() - dockClearAttemptMs < dockClearRetryMs) return;
  dockClearAttemptMs = millis();
  dockStartedUs = 0;
  dockBoundary = {};
  dockClearFailed = !usbBench && !persistDockBoundary(dockBoundary);
  if (dockClearFailed) {
    Serial.println("Could not clear dock boundary. Manual review may be needed.");
    return;
  }
  observedUndocked = true;
}
uint32_t buttonChangedAt = 0;
uint32_t buttonPressedAt = 0;
uint32_t nextSynthetic = 0;
uint32_t lastFlush = 0;
uint32_t lastNetworkAction = 0;
CapturePolicy::DockTransfer dockTransfer;
String bootId;
String recordingId;
String activeBase;
SpeechScore speechScore;
uint32_t maxScoreUs = 0, maxEncodeUs = 0;
int16_t codecPcm[ImaAdpcm::blockSamples];
unsigned codecSamples = 0;
int codecIndex = 0;
struct QueuedChunk {
  String path;
  bool speech;
  int finalSequence;
  bool speechRecording = false;
};
std::vector<QueuedChunk> uploadQueue;
bool uploadQueueLoaded = false;
unsigned drainTotal = 0, drainSent = 0, drainSpeechPending = 0, drainSpeechSent = 0, badSealGroups = 0;
FILE *activePcm = nullptr;
size_t activeBytes = 0;
psa_hash_operation_t activeHash = PSA_HASH_OPERATION_INIT;

struct DeviceSettings {
  uint64_t revision = 0;
  bool enabled = true;
  unsigned segmentSeconds = production ? CapturePolicy::productionChunkSeconds : 300;
  unsigned tx = Config::wifiTxPowerQuarterDbm;
  unsigned led = 100;
  unsigned voice = 50;
};
DeviceSettings deviceSettings;
bool settingsFromNvs = false;

const char *segmentSource() {
  return settingsFromNvs ? "nvs" : "default";
}
size_t activeLimit = fullBytes;

bool decodeSettings(JsonDocument &document, DeviceSettings &next) {
  if (!document["revision"].is<uint64_t>() || !document["recording_enabled"].is<bool>() ||
      !document["segment_seconds"].is<unsigned>() || !document["tx_quarter_dbm"].is<unsigned>() ||
      !document["led_brightness"].is<unsigned>() || !document["voice_sensitivity"].is<unsigned>()) return false;
  next = {document["revision"].as<uint64_t>(), document["recording_enabled"].as<bool>(),
          document["segment_seconds"].as<unsigned>(), document["tx_quarter_dbm"].as<unsigned>(),
          document["led_brightness"].as<unsigned>(), document["voice_sensitivity"].as<unsigned>()};
  if (next.segmentSeconds < 15 || next.segmentSeconds > 300 || next.led > 100 ||
      next.voice > 100) return false;
  for (unsigned power : {8, 20, 28, 34, 44, 52, 60, 68, 74, 76, 78}) {
    if (next.tx == power) return true;
  }
  return false;
}

void loadDeviceSettings() {
  Preferences preferences;
  if (!preferences.begin("wearable", true)) return;
  JsonDocument document;
  DeviceSettings saved;
  if (!deserializeJson(document, preferences.getString("settings")) && decodeSettings(document, saved)) {
    deviceSettings = saved;
    settingsFromNvs = true;
    brightness.store(saved.led);
  }
}

unsigned lipoPercent(int mv) {
  // Approximate resting 1S LiPo curve. Loaded or charging voltage can shift the estimate.
  constexpr int voltages[] = {3300, 3500, 3700, 3800, 3900, 4000, 4100, 4200};
  constexpr int percent[] = {0, 5, 20, 45, 65, 82, 94, 100};
  if (mv <= voltages[0]) return 0;
  for (unsigned i = 1; i < sizeof voltages / sizeof voltages[0]; ++i) {
    if (mv <= voltages[i])
      return percent[i-1] + (mv-voltages[i-1]) * (percent[i]-percent[i-1]) / (voltages[i]-voltages[i-1]);
  }
  return 100;
}

bool dockSignalActive() {
  return (usbBench && serialDock) ||
         digitalRead(Config::dockPin) == (Config::dockActiveLow ? LOW : HIGH);
}

void readBenchDockCommand() {
  if (!usbBench) return;
  while (Serial.available()) {
    const int command = Serial.read();
    if (command == 'd') serialDock = true;
    else if (usbMicTest && command == 'r' && !docked && !dockSignalActive() && !capturing)
      testCaptureRequested = true;
    else if (command == 'u' && serialDock) {
      serialDock = false;
      if (!dockSignalActive()) dockInterrupted = true;
    }
  }
}

void ARDUINO_ISR_ATTR dockEdge() {
  const bool released = digitalRead(Config::dockPin) != (Config::dockActiveLow ? LOW : HIGH);
  const uint32_t now = esp_timer_get_time();
  portENTER_CRITICAL_ISR(&dockMux);
  if (released) physicalReleaseUs = now;
  else if (CapturePolicy::releaseConfirmed(physicalReleased, now, physicalReleaseUs, releaseDebounceUs)) physicalReleaseLatched = true;
  physicalReleased = released;
  portEXIT_CRITICAL_ISR(&dockMux);
}

bool stableDockRelease() {
  if (serialDock) return false;
  portENTER_CRITICAL(&dockMux);
  const bool released = physicalReleaseLatched ||
                        CapturePolicy::releaseConfirmed(physicalReleased, esp_timer_get_time(), physicalReleaseUs, releaseDebounceUs);
  portEXIT_CRITICAL(&dockMux);
  return released;
}

void clearDockRelease() {
  portENTER_CRITICAL(&dockMux);
  physicalReleaseLatched = false;
  portEXIT_CRITICAL(&dockMux);
}

void armLoopWatchdog() {
  uint32_t idleMask = 0;
#ifdef CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0
  idleMask |= 1;
#endif
#ifdef CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU1
  idleMask |= 2;
#endif
  const esp_task_wdt_config_t config{.timeout_ms = 25000, .idle_core_mask = idleMask, .trigger_panic = true};
  esp_err_t result = esp_task_wdt_init(&config);
  if (result == ESP_ERR_INVALID_STATE) result = esp_task_wdt_reconfigure(&config);
  watchdogArmed = result == ESP_OK &&
                  (esp_task_wdt_status(nullptr) == ESP_OK || esp_task_wdt_add(nullptr) == ESP_OK);
  Serial.printf("Loop task watchdog: %s\n", watchdogArmed ? "25 s" : "setup failed");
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
  ledcWrite(Config::statusLedPin, on ? brightness.load() * 255 / 100 : 0);
}

void refreshLedMode() {
  if (captureFault || storageFull || batteryGuard.low() || uploadFault) ledMode.store(LedMode::error);
  else if (docked) ledMode.store(LedMode::docked);
  else ledMode.store(capturing ? LedMode::recording : LedMode::idle);
}

size_t chunkBytes() {
  return deviceSettings.segmentSeconds * sampleRate * sampleBytes;
}

size_t chunkStorageBytes() {
  return adpcmCapture ? chunkBytes() / (2 * ImaAdpcm::blockSamples) * ImaAdpcm::maxBlockBytes : chunkBytes();
}

void checkCaptureSpace(size_t nextBytes) {
  const bool low = !CapturePolicy::hasSpace(SD.totalBytes(), SD.usedBytes(), nextBytes);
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
  const int64_t start = esp_timer_get_time();
  const bool ok = fflush(file) == 0 && fsync(fileno(file)) == 0;
  const uint32_t elapsed = esp_timer_get_time() - start;
  if (elapsed > maxSyncUs) maxSyncUs = elapsed;
  return ok;
}

bool IRAM_ATTR microphoneOverflow(i2s_chan_handle_t, i2s_event_data_t *event, void *) {
  droppedSamples = droppedSamples + event->size / sampleBytes;
  return false;
}

void stopMicrophone() {
  if (!microphone) return;
  i2s_channel_disable(microphone);
  i2s_del_channel(microphone);
  microphone = nullptr;
}

bool startMicrophone() {
  i2s_chan_config_t channel = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_AUTO, I2S_ROLE_MASTER);
  channel.dma_frame_num = micDmaFrames;
  channel.dma_desc_num = micDmaDescriptors;
  if (i2s_new_channel(&channel, nullptr, &microphone) != ESP_OK) return false;
  i2s_pdm_rx_config_t config{};
  config.clk_cfg = I2S_PDM_RX_CLK_DEFAULT_CONFIG(sampleRate);
  config.slot_cfg = I2S_PDM_RX_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO);
  config.gpio_cfg.clk = GPIO_NUM_42;
  config.gpio_cfg.din = GPIO_NUM_41;
  i2s_event_callbacks_t callbacks{};
  callbacks.on_recv_q_ovf = microphoneOverflow;
  if (i2s_channel_init_pdm_rx_mode(microphone, &config) == ESP_OK &&
      i2s_channel_register_event_callback(microphone, &callbacks, nullptr) == ESP_OK &&
      i2s_channel_enable(microphone) == ESP_OK) return true;
  stopMicrophone();
  return false;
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
    feedLoopWatchdog();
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
         discard(base + ".pcm") && discard(base + ".retries") && discard(base + ".acked");
}

bool finalizeSegment(const String &base, size_t bytes, const String &digest, int64_t lost = -1) {
  String raw;
  JsonDocument meta;
  if (!readJson(base + ".open", raw, meta) || digest.length() != 64) return false;
  meta["sha256"] = digest;
  const size_t target = meta["_target_bytes"] | fullBytes;
  if (target > fullBytes || !CapturePolicy::validChunk(bytes, target) || !bytes) return false;
  meta.remove("_target_bytes");
  if (lost >= 0) {
    meta["dropped_samples"] = lost;
    if (meta["codec"].is<const char *>()) meta["speech_score"] = speechScore.percent();
  }
  meta["complete"] = bytes == target;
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

bool discardEmptySegment(const String &base) {
  const bool removed = discard(base + ".pcm") && discard(base + ".open") && discard(base + ".marks");
  if (removed) Serial.println("Discarded an empty unfinished chunk.");
  return removed;
}

bool recoverSegment(const String &base) {
  if (exists(base + ".acked")) return clearAcknowledged(base);
  if (exists(base + ".json")) return discard(base + ".open") && discard(base + ".marks");
  String path = base + ".pcm";
  FILE *file = fopen(path.c_str(), "r+b");
  if (!file) return errno == ENOENT && discardEmptySegment(base);
  String raw;
  JsonDocument meta;
  const bool journalRead = readJson(base + ".open", raw, meta);
  const size_t target = meta["_target_bytes"] | fullBytes;
  struct stat info;
  const bool statRead = fstat(fileno(file), &info) == 0;
  const bool compressed = meta["codec"] == "ima_adpcm";
  size_t wireBytes = 0, bytes = 0;
  bool good = journalRead && statRead && info.st_size >= 0 && target > 0 && target <= fullBytes;
  if (good && compressed) {
    const auto prefix = ImaAdpcm::intactPrefix(info.st_size, target / sampleBytes,
        [file](size_t offset, uint8_t *header) {
          feedLoopWatchdog();
          return fseek(file, offset, SEEK_SET) == 0 &&
                 fread(header, 1, ImaAdpcm::headerBytes, file) == ImaAdpcm::headerBytes;
        });
    wireBytes = prefix.wireBytes;
    bytes = prefix.samples * sampleBytes;
    good = prefix.readable && fseek(file, 0, SEEK_SET) == 0;
  } else if (good) {
    const auto plan = CapturePolicy::recoverBytes(info.st_size, target, fullBytes);
    good = plan.valid;
    wireBytes = bytes = plan.bytes;
  }
  if (good && wireBytes != static_cast<size_t>(info.st_size)) {
    good = ftruncate(fileno(file), wireBytes) == 0 && syncFile(file);
  }
  psa_hash_operation_t hash = PSA_HASH_OPERATION_INIT;
  good = good && psa_hash_setup(&hash, PSA_ALG_SHA_256) == PSA_SUCCESS;
  static uint8_t buffer[2048];
  uint8_t digest[32];
  for (size_t remaining = wireBytes; good && remaining; ) {
    feedLoopWatchdog();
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
  if (!bytes) return discardEmptySegment(base);
  if (!finalizeSegment(base, bytes, digestHex(digest))) return false;
  Serial.printf("Recovered %s chunk (%lu bytes).\n", bytes == target ? "complete" : "partial",
                (unsigned long)bytes);
  return true;
}

const char *resetReasonName(esp_reset_reason_t reason) {
  switch (reason) {
    case ESP_RST_POWERON: return "POWER_ON";
    case ESP_RST_EXT: return "EXTERNAL_PIN";
    case ESP_RST_SW: return "SOFTWARE";
    case ESP_RST_PANIC: return "PANIC";
    case ESP_RST_INT_WDT: return "INTERRUPT_WATCHDOG";
    case ESP_RST_TASK_WDT: return "TASK_WATCHDOG";
    case ESP_RST_WDT: return "WATCHDOG";
    case ESP_RST_DEEPSLEEP: return "DEEP_SLEEP";
    case ESP_RST_BROWNOUT: return "BROWNOUT";
    case ESP_RST_SDIO: return "SDIO";
    case ESP_RST_USB: return "USB";
    case ESP_RST_JTAG: return "JTAG";
    case ESP_RST_EFUSE: return "EFUSE";
    case ESP_RST_PWR_GLITCH: return "POWER_GLITCH";
    case ESP_RST_CPU_LOCKUP: return "CPU_LOCKUP";
    default: return "UNKNOWN";
  }
}

bool newBootId() {
  Preferences preferences;
  if (!preferences.begin("wearable", false)) return false;
  uint64_t serial = preferences.getULong64("boot", 0);
  const bool saved = serial != UINT64_MAX && preferences.putULong64("boot", ++serial) == sizeof serial;
  if (saved) {
    resetCount = serial;
    if (preferences.putString("reset-reason", bootResetName) != strlen(bootResetName))
      Serial.println("Could not save reset reason to NVS.");
  }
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
  meta["device_id"] = usbBench ? deviceId : Config::deviceId;
  meta["recording_id"] = recordingId;
  meta["segment_seq"] = sequence;
  meta["boot_id"] = bootId;
  meta["boot_ms"] = static_cast<uint64_t>(esp_timer_get_time() / 1000);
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
  if (haveUndockedSample && undockedMv >= 2500 && undockedMv <= 4500) meta["battery_mv"] = undockedMv;
  activeLimit = chunkBytes();
  if (production) meta["segment_seconds"] = deviceSettings.segmentSeconds;
  meta["speech_score"] = nullptr;
  meta["codec"] = adpcmCapture ? "ima_adpcm" : "pcm_s16le";
  if (deviceSettings.revision) meta["settings_revision"] = deviceSettings.revision;
  meta["_target_bytes"] = activeLimit;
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
  speechScore = {};
  maxScoreUs = maxEncodeUs = 0;
  codecSamples = codecIndex = 0;
  bookmarkCount = 0;
  lastFlush = millis();
  return true;
}

void tickBatteryTelemetry(const char *activity);

bool writeCaptureBytes(const uint8_t *data, size_t count) {
  if (!count) return true;
  const int64_t started = esp_timer_get_time();
  const size_t written = fwrite(data, 1, count, activePcm);
  const uint32_t elapsed = esp_timer_get_time() - started;
  if (elapsed > maxWriteUs) maxWriteUs = elapsed;
  return written == count && psa_hash_update(&activeHash, data, count) == PSA_SUCCESS;
}

bool closeSegment() {
  if (!activePcm) return true;
  bool finalBlockWritten = true;
  if (adpcmCapture && codecSamples) {
    uint8_t encoded[ImaAdpcm::maxBlockBytes];
    const size_t size = ImaAdpcm::encode(codecPcm, codecSamples, encoded, codecIndex);
    finalBlockWritten = size && writeCaptureBytes(encoded, size);
    codecSamples = 0;
  }
  const bool synced = syncFile(activePcm);
  const bool closed = fclose(activePcm) == 0;
  activePcm = nullptr;
  uint8_t digest[32];
  size_t digestLength;
  const bool hashed = psa_hash_finish(&activeHash, digest, sizeof digest, &digestLength) == PSA_SUCCESS &&
                      digestLength == sizeof digest;
  psa_hash_abort(&activeHash);
  if (!finalBlockWritten || !synced || !closed || !hashed) return false;
  if (!activeBytes) return recoverSegment(activeBase);
  const uint32_t totalLost = droppedSamples;
  const uint32_t lost = totalLost - dropBaseline;
  dropBaseline = totalLost;
  Serial.printf("Capture dropped=%lu max_fwrite_us=%lu max_fsync_us=%lu max_score_us=%lu max_encode_us=%lu\n",
                (unsigned long)lost, (unsigned long)maxWriteUs, (unsigned long)maxSyncUs,
                (unsigned long)maxScoreUs, (unsigned long)maxEncodeUs);
  return finalizeSegment(activeBase, activeBytes, digestHex(digest), lost);
}

void stopCapture() {
  capturing = false;
  if (micRunning) {
    stopMicrophone();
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
    stopMicrophone();
    micRunning = false;
  }
  if (activePcm) {
    fclose(activePcm);
    activePcm = nullptr;
    psa_hash_abort(&activeHash);
  }
  Serial.println("Capture error. Keep the card inserted and restart for recovery.");
}

void beginRecordingGroup() {
  char counter[21];
  snprintf(counter, sizeof counter, "%020llu", static_cast<unsigned long long>(++nextRecording));
  recordingId = String(syntheticBench ? "sim-" : "mic-") + bootId + "-" + counter;
  sequence = 0;
}

void startCapture() {
  if (captureFault || batteryGuard.low() || !deviceSettings.enabled) return;
  beginRecordingGroup();
  nextSynthetic = millis();
  if constexpr (!syntheticBench) {
    droppedSamples = 0;
    dropBaseline = 0;
    micRunning = startMicrophone();
    if (!micRunning) {
      captureFault = true;
      Serial.printf("Could not start PDM microphone. Internal DMA heap free=%lu largest=%lu bytes\n",
                    (unsigned long)heap_caps_get_free_size(micDmaCaps),
                    (unsigned long)heap_caps_get_largest_free_block(micDmaCaps));
      return;
    }
    Serial.printf("PDM running: free heap=%lu internal DMA free=%lu largest=%lu bytes\n",
                  (unsigned long)ESP.getFreeHeap(),
                  (unsigned long)heap_caps_get_free_size(micDmaCaps),
                  (unsigned long)heap_caps_get_largest_free_block(micDmaCaps));
  }
  capturing = true;
  if (usbBench) Serial.printf("Recording %s: %s\n", usbMicTest ? "microphone test" : "synthetic PCM",
                             recordingId.c_str());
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
      confirmUntilMs.store(millis() + 160);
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
  if (!activePcm) {
    checkCaptureSpace(chunkStorageBytes());
    if (storageFull) {
      storageStoppedThisWear = true;
      stopCapture();
      return;
    }
    if (!openSegment()) {
      stopAfterWriteError();
      return;
    }
  }
  static uint8_t data[8192];
  const size_t capacity = min(syntheticBench ? blockBytes : sizeof data, activeLimit - activeBytes);
  size_t count;
  if constexpr (!syntheticBench) {
    count = 0;
    i2s_channel_read(microphone, data, capacity, &count, 300);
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
  const int64_t scoreStart = esp_timer_get_time();
  for (size_t i = 0; i < count; i += sampleBytes)
    speechScore.sample(static_cast<int16_t>(data[i] | uint16_t(data[i + 1]) << 8));
  maxScoreUs = max(maxScoreUs, static_cast<uint32_t>(esp_timer_get_time() - scoreStart));
  bool written;
  if constexpr (adpcmCapture) {
    static uint8_t encoded[(sizeof data / (sampleBytes * ImaAdpcm::blockSamples) + 1) * ImaAdpcm::maxBlockBytes];
    size_t wireBytes = 0;
    const int64_t encodeStart = esp_timer_get_time();
    for (size_t i = 0; i < count; i += sampleBytes) {
      codecPcm[codecSamples++] = static_cast<int16_t>(data[i] | uint16_t(data[i + 1]) << 8);
      if (codecSamples == ImaAdpcm::blockSamples) {
        wireBytes += ImaAdpcm::encode(codecPcm, codecSamples, encoded + wireBytes, codecIndex);
        codecSamples = 0;
      }
    }
    maxEncodeUs = max(maxEncodeUs, static_cast<uint32_t>(esp_timer_get_time() - encodeStart));
    written = writeCaptureBytes(encoded, wireBytes);
  } else {
    written = writeCaptureBytes(data, count);
  }
  if (!written) {
    stopAfterWriteError();
    return;
  }
  activeBytes += count;
  bootSamples += count / sampleBytes;
  recordedThisWear = true;
  if (millis() - lastFlush >= flushIntervalMs) {
    tickBatteryTelemetry("sd_write");
    if (!syncFile(activePcm)) {
      stopAfterWriteError();
      return;
    }
    lastFlush = millis();
    checkCaptureSpace(0);
    if (storageFull) {
      storageStoppedThisWear = true;
      stopCapture();
      return;
    }
  }
  if (activeBytes == activeLimit) {
    if (!closeSegment()) {
      stopAfterWriteError();
      return;
    }
    ++sequence;
    if (production && CapturePolicy::groupFull(sequence, deviceSettings.segmentSeconds)) beginRecordingGroup();
  }
}

bool uploadBefore(const String &a, const String &b) {
  if (!b.length()) return a.length();
  const int aa = a.lastIndexOf('-'), bb = b.lastIndexOf('-');
  const String first = a.substring(0, aa), second = b.substring(0, bb);
  const int recordA = first.lastIndexOf('-'), recordB = second.lastIndexOf('-');
  const String bootA = first.substring(first.lastIndexOf('/') + 5, recordA);
  const String bootB = second.substring(second.lastIndexOf('/') + 5, recordB);
  if (bootA != bootB) return bootA < bootB;
  const uint64_t recordingA = strtoull(first.c_str() + recordA + 1, nullptr, 10);
  const uint64_t recordingB = strtoull(second.c_str() + recordB + 1, nullptr, 10);
  if (recordingA != recordingB) return recordingA < recordingB;
  if (first != second) return first < second;
  return a.substring(aa + 1).toInt() < b.substring(bb + 1).toInt();
}

String recordingBase(const String &chunk) {
  return chunk.substring(0, chunk.lastIndexOf('-'));
}

bool loadUploadQueue() {
  uploadQueue.clear();
  std::vector<String> unfinished;
  for (const String &base : filesWithSuffix(".open"))
    if (!recoverSegment(base)) unfinished.push_back(recordingBase(base));
  unrecoveredCount = max(unrecoveredCount, static_cast<unsigned>(unfinished.size()));
  DIR *directory = opendir(queueDir);
  if (!directory) return false;
  bool scanned = false;
  while (true) {
    feedLoopWatchdog();
    errno = 0;
    const auto *entry = readdir(directory);
    if (!entry) {
      scanned = errno == 0;
      break;
    }
    String name(entry->d_name);
    const bool mic = name.startsWith("mic-");
    const bool allowed = !mic || ((!usbBench || usbMicTest) && Config::useTls && Config::hmacKey[0]);
    if (!CapturePolicy::readyCaptureEntry(mic || name.startsWith("sim-"), name.endsWith(".json"), allowed))
      continue;
    const String path = String(queueDir) + "/" + name.substring(0, name.length() - 5);
    uploadQueue.push_back({path, false, -1});
  }
  closedir(directory);
  if (!scanned) return false;
  const int64_t started = esp_timer_get_time();
  drainSpeechPending = 0;
  badSealGroups = CapturePolicy::orderDrainQueue(uploadQueue,
      [](const QueuedChunk &chunk) { return recordingBase(chunk.path); },
      [](const QueuedChunk &a, const QueuedChunk &b) { return uploadBefore(a.path,b.path); },
      [&](size_t first, size_t end) {
    const String group = recordingBase(uploadQueue[first].path);
    bool needsSeal = false, speechRecording = false;
    for (size_t i = first; i < end; ++i) {
      feedLoopWatchdog();
      JsonDocument meta;
      String raw;
      if (readJson(uploadQueue[i].path + ".json", raw, meta) && meta["codec"].is<const char *>()) {
        uploadQueue[i].finalSequence = 0;
        uploadQueue[i].speech = SpeechScore::prioritize(meta["speech_score"].as<unsigned>());
        speechRecording |= uploadQueue[i].speech;
        needsSeal = true;
      }
    }
    if (needsSeal) {
      const String path = group + ".last";
      const unsigned highest = uploadQueue[end - 1].path.substring(group.length() + 1).toInt();
      JsonDocument seal;
      String raw;
      if (exists(path)) {
        const bool parsed = readJson(path, raw, seal) && seal["seq"].is<unsigned>();
        if (!CapturePolicy::validSeal(parsed, seal["seq"] | 0U, highest)) {
          Serial.println("Invalid persisted recording seal; retaining this group and draining others.");
          return false;
        }
      } else {
        seal["seq"] = highest;
      }
      for (size_t i = first; i < end; ++i)
        if (uploadQueue[i].finalSequence >= 0) uploadQueue[i].finalSequence = seal["seq"].as<unsigned>();
    }
    for (size_t i = first; i < end; ++i) {
      uploadQueue[i].speechRecording = speechRecording;
      if (uploadQueue[i].speech) ++drainSpeechPending;
    }
    return true;
  });
  drainTotal = drainSent + uploadQueue.size();
  Serial.printf("Queue scan: %lu us, %u pending chunks\n",
                (unsigned long)(esp_timer_get_time() - started), (unsigned)uploadQueue.size());
  return true;
}

void advanceUploadQueue(bool processed) {
  const bool speech = uploadQueue.front().speech;
  const bool priority = uploadQueue.front().speechRecording;
  if (processed) {
    const String group = recordingBase(uploadQueue.front().path);
    uploadQueue.erase(uploadQueue.begin());
    ++drainSent;
    if (speech) {
      ++drainSpeechSent;
      --drainSpeechPending;
    }
    if (std::none_of(uploadQueue.begin(), uploadQueue.end(), [&](const QueuedChunk &chunk) {
          return recordingBase(chunk.path) == group;
        })) discard(group + ".last");
  } else {
    const auto end = std::find_if(uploadQueue.begin(), uploadQueue.end(),
                                  [priority](const QueuedChunk &chunk) { return chunk.speechRecording != priority; });
    std::rotate(uploadQueue.begin(), uploadQueue.begin() + 1, end);
  }
}

bool moveRejectedPart(const String &from, const String &to) {
  if (exists(from)) return !exists(to) && rename(from.c_str(), to.c_str()) == 0;
  return exists(to);
}

bool finishQuarantine(const String &base) {
  if (mkdir(rejectedDir, 0755) != 0 && errno != EEXIST) return false;
  const String destination = String(rejectedDir) + base.substring(base.lastIndexOf('/'));
  // Publish the archived sidecar last. A power loss leaves the .reject marker for retry.
  return moveRejectedPart(base + ".pcm", destination + ".pcm") &&
         moveRejectedPart(base + ".retries", destination + ".reason") &&
         moveRejectedPart(base + ".reject", destination + ".json");
}

unsigned rejectedCount() {
  unsigned count = 0;
  DIR *directory = opendir(rejectedDir);
  if (directory) {
    while (const auto *entry = readdir(directory)) {
      feedLoopWatchdog();
      if (String(entry->d_name).endsWith(".json")) ++count;
    }
    closedir(directory);
  }
  return count + filesWithSuffix(".reject").size();
}

bool recordTerminalRejection(const String &base, const char *code) {
  if (!Config::useTls || !syncedClock()) return false;
  const uint64_t now = time(nullptr);
  const String path = base + ".retries";
  FILE *file = fopen(path.c_str(), "a+b");
  if (!file) return false;
  rewind(file);
  unsigned count = 0;
  uint64_t latest = 0;
  char line[96];
  while (fgets(line, sizeof line, file)) {
    feedLoopWatchdog();
    if (!strchr(line, '\n')) continue;
    ++count;
    const char *timestamp = strchr(line, ' ');
    if (timestamp) latest = max(latest, static_cast<uint64_t>(strtoull(timestamp + 1, nullptr, 10)));
  }
  if (latest && (now < latest || now - latest < terminalRetrySeconds)) {
    fclose(file);
    return false;
  }
  const bool written = !ferror(file) &&
                       fprintf(file, "%s %llu\n", code, static_cast<unsigned long long>(now)) > 0 &&
                       syncFile(file);
  const bool closed = fclose(file) == 0;
  if (!written || !closed || ++count < terminalRetries) return false;
  if (rename((base + ".json").c_str(), (base + ".reject").c_str()) != 0) return false;
  lastRejectedCode = code;
  const String group = recordingBase(base);
  terminalRecording = group.substring(group.lastIndexOf('/') + 1);
  Preferences preferences;
  if (preferences.begin("wearable", false)) preferences.putString("reject-code", lastRejectedCode);
  Serial.printf("Quarantined a rejected segment after %u terminal responses (%s).\n", count, code);
  if (!finishQuarantine(base)) Serial.println("Rejected segment retained for quarantine recovery.");
  return true;
}

bool sendNext(const QueuedChunk &chunk) {
  const String &base = chunk.path;
  // Recording provenance lives in the persisted filename and sidecar ID.
  // A later synthetic configuration must never send previous microphone data in plaintext.
  if (base.startsWith(String(queueDir) + "/mic-") &&
      ((usbBench && !usbMicTest) || !Config::useTls || !Config::hmacKey[0])) {
    Serial.println("Microphone segment retained. TLS and signing are required.");
    return false;
  }
  JsonDocument meta;
  String sidecar;
  struct stat info;
  if (!readJson(base + ".json", sidecar, meta) ||
      meta["device_id"] != (usbBench ? deviceId : Config::deviceId) || !meta["sha256"].is<const char *>() ||
      stat((base + ".pcm").c_str(), &info) != 0 || info.st_size <= 0 || info.st_size > fullBytes) {
    Serial.println("Queue entry could not be read. Files retained.");
    return false;
  }
  const String expected = String(queueDir) + "/" + meta["recording_id"].as<String>() + "-" +
                          String(meta["segment_seq"].as<unsigned>());
  if (base != expected) return false;
  if (Config::useTls && (meta["codec"].is<const char *>() || meta["speech_score"].is<unsigned>()) &&
      !serverSupportsCaptureProtocol()) {
    Serial.println("Intake lacks protocol 2 capability; keeping this chunk on SD. Deploy the PC first.");
    clockRefreshedThisDock = false;
    return false;
  }
  if (chunk.finalSequence >= 0) {
    const String path = recordingBase(base) + ".last";
    if (!exists(path)) {
      JsonDocument seal;
      seal["seq"] = chunk.finalSequence;
      if (!commitJson(path, seal)) return false;
    }
    meta["recording_end_seq"] = chunk.finalSequence;
    sidecar = "";
    if (!serializeJson(meta, sidecar)) return false;
  }
  if (!uploadSegment(base, sidecar, meta, info.st_size)) {
    const char *code = terminalUploadRejection();
    return code && dockPresent() && recordTerminalRejection(base, code);
  }
  if (!dockPresent()) return false;
  if (rename((base + ".json").c_str(), (base + ".acked").c_str()) != 0) return false;
  if (!clearAcknowledged(base)) Serial.println("Receipt saved; SD cleanup will retry at reboot.");
  if (storageFull) checkCaptureSpace(chunkStorageBytes());
  return true;
}

int sampleAdc(bool telemetry = false) {
  analogSetPinAttenuation(batteryPin, ADC_11db);
  const int reads = telemetry ? 16 : 8;
  int total = 0, low = 3300, high = 0;
  for (int i = 0; i < reads; ++i) {
    const int mv = analogReadMilliVolts(batteryPin);
    low = min(low, mv);
    high = max(high, mv);
    total += mv;
  }
  if (telemetry) return CapturePolicy::telemetryBatteryMv(total, low, high, reads) / 2;
  return high - low <= 90 ? (total + reads / 2) / reads : 0;
}

void tickBatteryTelemetry(const char *activity) {
  if (!batterySense) return;
  const uint32_t now = millis();
  if (batteryLogged && now - batteryLoggedAt < batteryTelemetryMs) return;
  batteryLogged = true;
  batteryLoggedAt = now;
  batteryTelemetryMv = sampleAdc(true) * 2;
  if (!mounted || storageFull) return;
  FILE *file = fopen(batteryActiveLog, "ab");
  if (!file) return;
  if (fseek(file, 0, SEEK_END) == 0 && ftell(file) < maxBatteryLogBytes) {
    const auto uptime = static_cast<unsigned long long>(esp_timer_get_time() / 1000);
    const auto wall = syncedClock() ? static_cast<unsigned long long>(time(nullptr)) * 1000 : 0;
    const int rssi = docked && WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : 1;
    // Leading newline isolates a record interrupted by power loss.
    fprintf(file, "\n%s,%llu,%llu,%d,%s,%d,%d\n", bootId.c_str(), uptime, wall,
            batteryTelemetryMv, activity, rssi, int(docked));
  }
  if (fclose(file) != 0) Serial.println("Battery log write incomplete.");
}

struct BatteryBatch {
  long next = 0;
  bool opened = false;
  bool finished = false;
};

BatteryBatch loadBatteryBatch(JsonDocument &report) {
  if (access(batterySendLog, F_OK) != 0 && rename(batteryActiveLog, batterySendLog) != 0) {
    batteryBacklog = false;
    return {};
  }
  FILE *file = fopen(batterySendLog, "rb");
  if (!file) {
    batteryBacklog = false;
    return {};
  }
  BatteryBatch batch;
  if (fseek(file, batteryCursor, SEEK_SET) == 0) {
    batch.opened = true;
    JsonArray samples = report["battery_samples"].to<JsonArray>();
    char line[144];
    for (unsigned scanned = 0; scanned < 36 && samples.size() < 12 && fgets(line, sizeof line, file); ++scanned) {
      char boot[64], activity[20];
      unsigned long long uptime, wall;
      int mv, rssi, wasDocked, consumed = 0;
      if (sscanf(line, "%63[^,],%llu,%llu,%d,%19[^,],%d,%d%n",
                 boot, &uptime, &wall, &mv, activity, &rssi, &wasDocked, &consumed) != 7 ||
          strcmp(line + consumed, "\n") ||
          (mv && (mv < 3000 || mv > 4350)) ||
          (wall && (wall < 1767225600000ULL || wall >= 4102444800000ULL)) ||
          uptime > INT64_MAX || strspn(boot, "0123456789abcdef-") != strlen(boot) ||
          (strcmp(activity, "recording") && strcmp(activity, "sd_write") &&
           strcmp(activity, "wifi_connecting") && strcmp(activity, "uploading") && strcmp(activity, "idle")))
        continue;
      JsonObject sample = samples.add<JsonObject>();
      sample["boot_id"] = boot;
      sample["uptime_ms"] = uptime;
      if (wall) sample["wall_ms"] = wall;
      if (mv) sample["mv"] = mv;
      sample["activity"] = activity;
      if (rssi >= -127 && rssi <= 0) sample["rssi"] = rssi;
      sample["docked"] = wasDocked != 0;
    }
    batch.next = ftell(file);
    batch.finished = feof(file);
    if (ferror(file) || batch.next < 0) batch.opened = false;
  }
  fclose(file);
  if (!batch.opened) {
    report.remove("battery_samples");
    batteryBacklog = false;
  }
  return batch;
}

void acceptBatteryBatch(const BatteryBatch &batch) {
  if (!batch.opened) return;
  batteryCursor = batch.next;
  if (batch.finished) {
    if (unlink(batterySendLog) != 0) {
      batteryBacklog = false;
      Serial.println("Acknowledged battery log could not be cleared.");
      return;
    }
    batteryCursor = 0;
  }
  batteryBacklog = access(batterySendLog, F_OK) == 0 || access(batteryActiveLog, F_OK) == 0;
}

void tickUndockedBattery() {
  const uint32_t now = millis();
  if (haveUndockedSample && now - undockedAt < batteryCheckMs) return;
  undockedMv = sampleAdc() * 2;
  undockedAt = now;
  undockedUtc = syncedClock() ? static_cast<uint64_t>(time(nullptr)) * 1000 : 0;
  haveUndockedSample = true;
  const bool wasLow = batteryGuard.low();
  batteryGuard.sample(undockedMv);
  if (!wasLow && batteryGuard.low()) {
    stopCapture();
    Serial.println("Low battery. Recording paused until recharged and undocked.");
  }
}

void tickCharge() {
  if (usbBench || Config::chgPin < 0) return;
  const bool active = digitalRead(Config::chgPin) == (Config::chgActiveLow ? LOW : HIGH);
  if (active != lastChargeLevel) ++chargeEdges;
  lastChargeLevel = active;
  if (millis() - chargeWindow < 2000) return;
  const char *next = chargeEdges >= 3 ? "fault" : active ? "charging" : "done";
  if (!chargeState || strcmp(next, chargeState)) {
    chargeState = next;
    chargeChanged = true;
  }
  chargeWindow = millis();
  chargeEdges = 0;
}

bool sendDeviceStatus(int queued, bool legacy = false) {
  if (batterySense && !batterySampled) {
    batteryAdcMv = sampleAdc();
    batteryMv = batteryAdcMv * 2;
    batterySampled = true;
  }
  JsonDocument report, response;
  report["device_id"] = usbBench ? deviceId : Config::deviceId;
  report["boot_id"] = bootId;
  report["firmware_version"] = firmwareVersion;
  report["battery_adc_mv"] = nullptr;
  if (batterySense && CapturePolicy::BatteryGuard::validReading(batteryMv))
    report["battery_adc_mv"] = batteryAdcMv;
  if (usbBench) report["bench"] = true;
  report["battery_mv"] = nullptr;
  report["battery_pct"] = nullptr;
  if (batteryMv >= 2500 && batteryMv <= 4500) {
    report["battery_mv"] = batteryMv;
  }
  if (haveUndockedSample && undockedMv >= 2500 && undockedMv <= 4500) {
    report["undocked_battery_mv"] = undockedMv;
    report["undocked_battery_boot_ms"] = undockedAt;
    report["undocked_battery_at_ms"] = nullptr;
    if (undockedUtc) report["undocked_battery_at_ms"] = undockedUtc;
    report["battery_pct"] = lipoPercent(undockedMv);
  }
  report["docked"] = true;
  if (!usbBench && syncedClock()) {
    if (dockStartedUs && !dockBoundary.startedMs) {
      timeval now;
      gettimeofday(&now, nullptr);
      const int64_t elapsedMs = (esp_timer_get_time() - dockStartedUs) / 1000;
      DockBoundary next{};
      next.startedMs = int64_t(now.tv_sec) * 1000 + now.tv_usec / 1000 - elapsedMs;
      snprintf(next.id, sizeof next.id, "%s-%lu", bootId.c_str(), (unsigned long)dockNumber);
      if (persistDockBoundary(next)) dockBoundary = next;
    }
    if (dockBoundary.startedMs && dockBoundary.id[0]) {
      report["dock_id"] = dockBoundary.id;
      report["dock_started_ms"] = dockBoundary.startedMs;
    } else {
      report["dock_boundary_unknown"] = true;
    }
  }
  report["under_charge"] = !usbBench;
  report["charge_state"] = usbBench ? "bench" : chargeState;
  report["charging"] = nullptr;
  if (chargeState) report["charging"] = !strcmp(chargeState, "charging");
  const uint64_t total = mounted ? SD.totalBytes() : 0, used = mounted ? SD.usedBytes() : 0;
  report["sd_free_bytes"] = nullptr;
  if (total && total >= used) report["sd_free_bytes"] = total - used;
  report["queue_count"] = nullptr;
  if (queued >= 0) {
    report["queue_count"] = queued;
    report["uploading"] = queued > 0;
  }
  report["rejected_count"] = mounted ? rejectedCount() : 0;
  if (mounted) report["unrecovered_count"] = unrecoveredCount;
  report["reset_reason"] = bootResetName;
  report["reset_count"] = resetCount;
  report["last_rejected_code"] = lastRejectedCode.length() ? lastRejectedCode.c_str() : nullptr;
  if (effectiveTxQuarterDbm >= 0) {
    report["effective_tx_quarter_dbm"] = effectiveTxQuarterDbm;
    report["tx_power_source"] = usbBench ? "bench_override" : "device_settings";
  }
  report["recording_enabled"] = deviceSettings.enabled && !recordingPaused;
  report["recording_active"] = capturing;
  report["drain_kib_s"] = drainThroughput();
  if (terminalRecording.length()) report["terminal_recording"] = terminalRecording;
  if (uploadQueueLoaded) {
    report["drain_total"] = drainTotal;
    report["drain_processed"] = drainSent;
    report["speech_pending"] = drainSpeechPending;
    report["speech_processed"] = drainSpeechSent;
  }
  report["recorded_while_undocked"] = recordedThisWear;
  report["storage_full"] = storageFull || storageStoppedThisWear;
  if (batterySense && (batteryGuard.low() || CapturePolicy::BatteryGuard::validReading(undockedMv)))
    report["low_battery"] = batteryGuard.low();
  report["rssi_dbm"] = nullptr;
  const int rssi = WiFi.RSSI();
  if (rssi >= -127 && rssi < 0) report["rssi_dbm"] = rssi;
  report["applied_revision"] = deviceSettings.revision;
  report["segment_source"] = segmentSource();
  JsonObject effective = report["applied_config"].to<JsonObject>();
  effective["recording_enabled"] = deviceSettings.enabled;
  effective["segment_seconds"] = deviceSettings.segmentSeconds;
  effective["tx_quarter_dbm"] = deviceSettings.tx;
  effective["led_brightness"] = deviceSettings.led;
  effective["voice_sensitivity"] = deviceSettings.voice;
  report["last_error"] = lastUploadError();
  if (settingsRegression) report["last_error"] = "SETTINGS_REVISION_REGRESSED";
  if (!mounted) report["last_error"] = "SD_UNAVAILABLE";
  else if (captureFault) report["last_error"] = "SD_CAPTURE_FAILED";
  else if (storageFull) report["last_error"] = "SD_SPACE_LOW";
  else if (batteryGuard.low()) report["last_error"] = "LOW_BATTERY";
  if (legacy) {
    for (const char *field : CapturePolicy::legacyStatusOmissions)
      report.remove(field);
    report["last_error"] = "PC_PROTOCOL_OLD";
  } else {
    report["bad_seal_groups"] = badSealGroups;
  }
  BatteryBatch batch;
  if (!legacy && serverSupportsBatteryStatus()) {
    report["battery_sense"] = batteryTelemetryMv ? "connected" : "not_connected";
    report["battery_pct"] = nullptr;
    if (batteryTelemetryMv) report["battery_pct"] = lipoPercent(batteryTelemetryMv);
    else {
      for (const char *field : {"battery_mv", "battery_adc_mv", "undocked_battery_mv",
                                "undocked_battery_at_ms", "undocked_battery_boot_ms"})
        report[field] = nullptr;
    }
    if (mounted) batch = loadBatteryBatch(report);
  }
  const bool ok = deviceControl("/v1/device/status", report, response) && response["stored"] == true;
  if (ok) acceptBatteryBatch(batch);
  Serial.printf("Status stack watermark=%lu min_heap=%lu\n",
                (unsigned long)uxTaskGetStackHighWaterMark(nullptr), (unsigned long)ESP.getMinFreeHeap());
  return ok;
}

bool fetchDeviceSettings() {
  JsonDocument request, response;
  request["device_id"] = usbBench ? deviceId : Config::deviceId;
  request["boot_id"] = bootId;
  if (!deviceControl("/v1/device/settings", request, response)) return false;
  DeviceSettings next;
  if (!decodeSettings(response, next)) return false;
  settingsRegression = next.revision < deviceSettings.revision;
  if (settingsRegression) {
    Serial.println("Settings revision regressed. Keeping persisted settings.");
    return false;
  }
  if (next.revision == deviceSettings.revision) return true;
  String saved;
  serializeJson(response, saved);
  Preferences preferences;
  if (!preferences.begin("wearable", false)) return false;
  const bool stored = preferences.putString("settings", saved) == saved.length();
  preferences.end();
  if (!stored) return false;
  if (next.enabled != deviceSettings.enabled) recordingPaused = false;
  const bool txChanged = next.tx != deviceSettings.tx;
  deviceSettings = next;
  if (txChanged && !usbBench && WiFi.status() == WL_CONNECTED) {
    if (WiFi.setTxPower(static_cast<wifi_power_t>(deviceSettings.tx))) {
      effectiveTxQuarterDbm = static_cast<int>(WiFi.getTxPower());
      Serial.printf("Updated Wi-Fi TX limit %.2f dBm on this dock.\n", effectiveTxQuarterDbm / 4.0);
    } else {
      Serial.println("Updated Wi-Fi TX limit will apply at the next association.");
    }
  }
  settingsFromNvs = true;
  brightness.store(next.led);
  return true;
}

void dockTick() {
  if (!dockPresent() || !Config::serverHost[0] || !Config::wifiSsid[0]) return;
  const uint32_t now = millis();
  if (radioSleepUntil && (chargeChanged || static_cast<int32_t>(now - radioSleepUntil) >= 0)) {
    radioSleepUntil = 0;
    lastNetworkAction = now - wifiRetryMs;
    statusSent = drainEndReported = draining = settingsFetched = batterySampled = false;
    dockTransfer = {};
    clockRefreshedThisDock = initialSettingsAttempted = false;
  }
  if (radioSleepUntil) return;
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
  if (const unsigned reason = disconnectReason.exchange(0))
    if (stationRequested) Serial.printf("Wi-Fi disconnected reason=%u attempt=%u\n", reason, wifiAttempts);
  if (WiFi.status() != WL_CONNECTED) {
    if (wifiWasConnected) closeUploadConnection();
    if (!wifiJoinAttempted || now - lastNetworkAction >= wifiRetryMs) {
      if (wifiJoinAttempted) uploadFault = true;
      wifiJoinAttempted = true;
      lastNetworkAction = now;
      WiFi.setAutoReconnect(false);
      WiFi.setSleep(false);
      const unsigned txPower = usbBench ? BENCH_WIFI_TX_QUARTER_DBM : deviceSettings.tx;
      if (!WiFi.setTxPower(static_cast<wifi_power_t>(txPower))) {
        uploadFault = true;
        Serial.println("Could not set Wi-Fi TX power; Wi-Fi join deferred.");
        return;
      }
      if (effectiveTxQuarterDbm != static_cast<int>(WiFi.getTxPower()))
        Serial.printf("Wi-Fi TX limit %.2f dBm (driver reports %.2f dBm)\n",
                      txPower / 4.0, static_cast<int>(WiFi.getTxPower()) / 4.0);
      effectiveTxQuarterDbm = static_cast<int>(WiFi.getTxPower());
      if (usbBench) Serial.printf("Wi-Fi join: connected=no status=%d\n", WiFi.status());
      if (!dockPresent()) return;
      Serial.printf("Wi-Fi connect attempt=%u\n", ++wifiAttempts);
      WiFi.begin(Config::wifiSsid, Config::wifiPassword);
    }
    wifiWasConnected = false;
    return;
  }
  if (!wifiWasConnected) {
    wifiWasConnected = true;
    wifi_ps_type_t mode;
    if (esp_wifi_get_ps(&mode) == ESP_OK) Serial.printf("Wi-Fi power save mode=%d\n", static_cast<int>(mode));
    Serial.printf("Wi-Fi got IP: attempt=%u elapsed=%lu ms\n", wifiAttempts, (unsigned long)(now - lastNetworkAction));
    uploadFault = false;
  }
  const bool retryReady = dockTransfer.retryReady(now);
  if (Config::useTls && !clockRefreshedThisDock) {
    if (!retryReady) return;
    clockRefreshedThisDock = syncPinnedClock();
    uploadFault = !clockRefreshedThisDock;
    if (clockRefreshedThisDock) {
      clockSynced = true;
      if (serverSupportsCaptureProtocol()) dockTransfer.allowNext();
    } else if (dockPresent()) {
      dockTransfer.defer(millis());
      Serial.printf("Pinned clock sync failed; retry in %lu ms.\n", (unsigned long)dockTransfer.retryDelay());
    }
    return;
  }

  if (Config::useTls && !serverSupportsCaptureProtocol()) {
    if (retryReady) {
      Serial.println("Intake lacks protocol 2 capability; queue retained. Deploy the PC first.");
      sendDeviceStatus(-1, true);
      clockRefreshedThisDock = false;
      dockTransfer.defer(millis());
    }
    return;
  }
  if (Config::useTls && !initialSettingsAttempted) {
    initialSettingsAttempted = true;
    if (!fetchDeviceSettings()) Serial.println("Dock-start settings fetch failed; drain will continue.");
    return;
  }
  const bool periodicStatus = Config::useTls && draining && dockTransfer.statusDue(now);
  if (!retryReady && !periodicStatus) return;

  if (!uploadQueueLoaded && mounted) uploadQueueLoaded = loadUploadQueue();
  const bool scanned = uploadQueueLoaded;
  const unsigned queueCount = uploadQueue.size();
  if (!scanned) {
    if (retryReady) {
      uploadFault = true;
      dockTransfer.defer(millis());
      if (mounted) Serial.println("Could not read the SD upload queue.");
    }
    if (Config::useTls && (!statusSent || dockTransfer.statusDue(now))) {
      if (sendDeviceStatus(-1)) chargeChanged = false;
      dockTransfer.statusAttempted(millis());
      statusSent = true;
    }
    return;
  }
  draining = queueCount > 0;
  if (draining) {
    if (Config::useTls && (!statusSent || periodicStatus)) {
      // A status failure has its own cadence and leaves PCM uploads eligible.
      if (sendDeviceStatus(queueCount)) chargeChanged = false;
      dockTransfer.statusAttempted(millis());
      statusSent = true;
      return;
    }
    if (!retryReady) return;
    uploadFault = !sendNext(uploadQueue.front());
    advanceUploadQueue(!uploadFault);
    if (uploadFault) dockTransfer.defer(millis());
    else dockTransfer.chunkProcessed();
    return;
  }
  if (!retryReady) return;

  if (Config::useTls) {
    const bool newlyFetched = !settingsFetched && fetchDeviceSettings();
    settingsFetched = settingsFetched || newlyFetched;
    if (!drainEndReported || newlyFetched || (serverSupportsBatteryStatus() && batteryBacklog)) {
      drainEndReported = sendDeviceStatus(0);
      if (drainEndReported) chargeChanged = false;
    }
    if (!settingsFetched || !drainEndReported) {
      uploadFault = true;
      dockTransfer.defer(millis());
      return;
    }
  }
  if (serverSupportsBatteryStatus() && batteryBacklog) return;
  uploadFault = false;
  closeUploadConnection();
  WiFi.setSleep(true);
  WiFi.mode(WIFI_OFF);
  stationRequested = wifiJoinAttempted = wifiWasConnected = false;
  radioSleepUntil = millis() + 5 * 60 * 1000;
}
}  // namespace

bool dockPresent() {
  readBenchDockCommand();
  return !dockInterrupted && !stableDockRelease() && (docked || dockSignalActive());
}

void feedLoopWatchdog() {
  if (watchdogArmed) esp_task_wdt_reset();
}

void setup() {
  Serial.begin(115200);
  const esp_reset_reason_t resetReason = esp_reset_reason();
  bootResetName = resetReasonName(resetReason);
  if (usbBench) {
    const uint32_t started = millis();
    while (!Serial && millis() - started < 2000) delay(20);
    Serial.printf("Reset reason: %s\n", bootResetName);
    if (usbMicTest)
      Serial.printf("BENCH MODE - USB microphone test. Idle at boot. Send r to record %lu seconds.\n",
                    (unsigned long)usbMicSeconds);
    else
      Serial.println("BENCH MODE - USB power, synthetic PCM only. Send d to dock or u to release serial dock.");
    uint8_t mac[6] = {};
    if (esp_read_mac(mac, ESP_MAC_WIFI_STA) != ESP_OK ||
        !(mac[0] || mac[1] || mac[2] || mac[3] || mac[4] || mac[5])) {
      Serial.println("Could not read Wi-Fi STA MAC.");
      return;
    }
    snprintf(deviceId, sizeof deviceId, "xiao-%02x%02x%02x%02x%02x%02x",
             mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
    if (strcmp(deviceId, Config::deviceId)) {
      Serial.printf("Board ID %s does not match this bench provisioning.\n", deviceId);
      return;
    }
    Serial.printf("Device: %s\n", deviceId);
  }
  if (!usbBench) Serial.printf("Reset reason: %s\n", bootResetName);
  armLoopWatchdog();
  ledcAttach(Config::statusLedPin, 5000, 8);
  const esp_timer_create_args_t timerArgs{.callback = updateLed, .name = "status-led"};
  if (esp_timer_create(&timerArgs, &ledTimer) == ESP_OK) esp_timer_start_periodic(ledTimer, 20000);
  ledMode.store(LedMode::error);
  pinMode(Config::dockPin, Config::dockActiveLow ? INPUT_PULLUP : INPUT);
  physicalReleased = digitalRead(Config::dockPin) != (Config::dockActiveLow ? LOW : HIGH);
  physicalReleaseUs = esp_timer_get_time();
  // A power-loss boot cannot prove there was no undock while the processor was off.
  if (!usbBench && (resetReason == ESP_RST_SW || resetReason == ESP_RST_PANIC ||
                    resetReason == ESP_RST_INT_WDT || resetReason == ESP_RST_TASK_WDT ||
                    resetReason == ESP_RST_WDT)) {
    Preferences preferences;
    if (preferences.begin("wearable", true) &&
        preferences.getBytesLength("dock-boundary") == sizeof dockBoundary) {
      preferences.getBytes("dock-boundary", &dockBoundary, sizeof dockBoundary);
      dockBoundary.id[sizeof dockBoundary.id - 1] = '\0';
    }
  } else if (!usbBench) {
    if (!persistDockBoundary(dockBoundary)) Serial.println("Could not invalidate the previous dock boundary.");
  }
  if (!usbBench && Config::chgPin >= 0) pinMode(Config::chgPin, Config::chgActiveLow ? INPUT_PULLUP : INPUT_PULLDOWN);
  attachInterrupt(digitalPinToInterrupt(Config::dockPin), dockEdge, CHANGE);
  if (Config::bookmarkPin >= 0) pinMode(Config::bookmarkPin, INPUT_PULLUP);
  WiFi.onEvent([](arduino_event_id_t, arduino_event_info_t info) {
    disconnectReason.store(info.wifi_sta_disconnected.reason);
  }, ARDUINO_EVENT_WIFI_STA_DISCONNECTED);
  WiFi.persistent(false);
  WiFi.mode(WIFI_OFF);
  setCpuFrequencyMhz(80);
  if (!isHexId(Config::deviceId) || !validSecurityConfig() ||
      (!syntheticBench && (!Config::useTls || !Config::hmacKey[0]))) {
    Serial.println("Invalid device ID or security configuration. Capture and upload disabled.");
    return;
  }
  if (psa_crypto_init() != PSA_SUCCESS) {
    Serial.println("Could not initialize cryptography.");
    return;
  }
  SPI.begin(7, 8, 9, 21);
  mounted = SD.begin(21, SPI, 10000000, "/sd") && SD.cardType() != CARD_NONE &&
            (mkdir(queueDir, 0755) == 0 || errno == EEXIST);
  if (!mounted) {
    captureFault = true;
    Serial.println("No usable microSD card.");
  }
  if (!newBootId()) {
    Serial.println("Could not reserve a boot identity.");
    return;
  }
  loadDeviceSettings();
  if (mounted) {
    Preferences preferences;
    if (preferences.begin("wearable", true)) lastRejectedCode = preferences.getString("reject-code", "");
    for (const String &base : filesWithSuffix(".acked")) clearAcknowledged(base);
    for (const String &base : filesWithSuffix(".reject")) {
      if (!finishQuarantine(base)) Serial.println("Rejected segment retained for quarantine recovery.");
    }
    for (const String &base : filesWithSuffix(".tmp")) {
      if (!discard(base + ".tmp")) Serial.println("Could not clean up a temporary journal.");
    }
    for (const String &base : filesWithSuffix(".open")) {
      if (!recoverSegment(base)) {
        ++unrecoveredCount;
        Serial.println("Unfinished segment retained for recovery.");
      }
    }
    for (const String &base : filesWithSuffix(".pcm")) {
      if (!exists(base + ".open") && !exists(base + ".json") &&
          !exists(base + ".acked") && !exists(base + ".reject")) {
        ++unrecoveredCount;
        Serial.println("Orphan PCM retained for recovery.");
      }
    }
  }
  ready = true;
  refreshLedMode();
  Serial.println(syntheticBench ? "Ready. Synthetic PCM mode." :
                 usbMicTest ? "Ready. Microphone bench mode." : "Ready. Continuous microphone mode.");
  Serial.printf("Capture settings: segment_seconds=%u revision=%llu source=%s microphone_dma_ms=%u codec=%s\n",
                deviceSettings.segmentSeconds, (unsigned long long)deviceSettings.revision,
                segmentSource(), syntheticBench ? 0 : micBufferMs, adpcmCapture ? "ima_adpcm" : "pcm_s16le");
  const uint64_t sdTotal = mounted ? SD.totalBytes() : 0;
  const uint64_t sdUsed = mounted ? SD.usedBytes() : 0;
  Serial.printf("Firmware %s. Free heap=%lu PSRAM free/total=%lu/%lu SD free/total=%llu/%llu bytes\n",
                firmwareVersion, (unsigned long)ESP.getFreeHeap(), (unsigned long)ESP.getFreePsram(),
                (unsigned long)ESP.getPsramSize(), (unsigned long long)(sdTotal >= sdUsed ? sdTotal - sdUsed : 0),
                (unsigned long long)sdTotal);
}

void loop() {
  feedLoopWatchdog();
  if (!ready) {
    delay(200);
    return;
  }
  readBenchDockCommand();
  const bool signal = dockSignalActive();
  if (docked && (stableDockRelease() || dockInterrupted)) {
    closeUploadConnection();
    WiFi.setSleep(true);
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
    docked = false;
    recordStableUndock();
    radioSleepUntil = 0;
    setCpuFrequencyMhz(80);
    waitingToDock = false;
    stationRequested = false;
    wifiJoinAttempted = false;
    wifiWasConnected = false;
    uploadFault = false;
    recordedThisWear = storageStoppedThisWear = false;
    if (storageFull) checkCaptureSpace(chunkStorageBytes());
    uploadQueue.clear();
    uploadQueue.shrink_to_fit();
    Serial.println("Undocked.");
  }
  if (signal && !docked) {
    if (!waitingToDock || dockInterrupted || stableDockRelease()) {
      dockInterrupted = false;
      clearDockRelease();
      waitingToDock = true;
      dockActiveSince = millis();
    }
    if (CapturePolicy::dockConfirmed(signal, millis(), dockActiveSince, DOCK_ASSERT_DEBOUNCE_MS) && dockPresent()) {
      stopCapture();
      setCpuFrequencyMhz(160);
      docked = true;
      dockStartedUs = observedUndocked && !usbBench && !dockClearFailed ? esp_timer_get_time() : 0;
      observedUndocked = false;
      if (dockStartedUs) ++dockNumber;
      batteryGuard.docked();
      chargeState = nullptr;
      chargeWindow = millis();
      chargeEdges = 0;
      chargeChanged = false;
      clockRefreshedThisDock = false;
      statusSent = drainEndReported = draining = settingsFetched = batterySampled = false;
      batteryAdcMv = batteryMv = 0;
      lastNetworkAction = millis() - wifiRetryMs;
      dockTransfer = {};
      resetDrainThroughput();
      terminalRecording = "";
      uploadQueue.clear();
      uploadQueueLoaded = false;
      drainTotal = drainSent = drainSpeechPending = drainSpeechSent = badSealGroups = 0;
      initialSettingsAttempted = false;
      wifiAttempts = 0;
      Serial.println("Docked.");
    }
  } else if (!signal) {
    waitingToDock = false;
    if (usbBench || stableDockRelease()) recordStableUndock();
  }
  refreshLedMode();
  if (docked) {
    tickCharge();
    tickBatteryTelemetry(radioSleepUntil ? "idle" : !wifiWasConnected ? "wifi_connecting" :
                         draining ? "uploading" : "idle");
    buttonRaw = buttonPressed = buttonLongHandled = false;
    dockTick();
  } else {
    if (batterySense && !signal && stableDockRelease()) tickUndockedBattery();
    if (usbMicTest) {
      if (testCaptureRequested) {
        testCaptureRequested = false;
        if (!signal && !capturing) {
          startCapture();
          testCaptureStarted = millis();
        }
      }
      if (capturing && millis() - testCaptureStarted >= usbMicSeconds * 1000) {
        stopCapture();
        Serial.println("Microphone test ended. Capture is idle.");
      }
    } else {
      const bool released = stableDockRelease();
      if (!signal && released) handleButton();
      if (!capturing && CapturePolicy::canStart(
          signal, released, captureFault || storageFull || recordingPaused || batteryGuard.low(),
          deviceSettings.enabled)) startCapture();
    }
    if (capturing) {
      if (millis() - lastFlush < flushIntervalMs) tickBatteryTelemetry("recording");
      captureBlock();
    } else {
      tickBatteryTelemetry("idle");
    }
  }
  refreshLedMode();
  delay(capturing ? 1 : 25);
}

