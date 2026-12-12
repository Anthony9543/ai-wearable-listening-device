#include "Upload.h"
#include "CapturePolicy.h"

#include <NetworkClient.h>
#include <NetworkClientSecure.h>
#include <WiFi.h>
#include <esp_random.h>
#include <psa/crypto.h>
#include <sys/time.h>
#include <time.h>

#if __has_include("Config.h")
#include "Config.h"
#else
#include "Config.example.h"
#endif

namespace {
constexpr char endpoint[] = "/v1/segments";
constexpr uint32_t socketTimeoutMs = 5000;
#if defined(BENCH_USB_POWER) && BENCH_USB_POWER
constexpr bool traceBench = true;
#else
constexpr bool traceBench = false;
#endif
char uploadError[65] = "";
const char *terminalError = nullptr;

String asHex(const uint8_t *source, size_t size) {
  constexpr char digits[] = "0123456789abcdef";
  String result;
  result.reserve(size * 2);
  for (size_t i = 0; i < size; ++i) {
    result += digits[source[i] >> 4];
    result += digits[source[i] & 15];
  }
  return result;
}

int nibble(char ch) {
  if (ch >= '0' && ch <= '9') return ch - '0';
  if (ch >= 'a' && ch <= 'f') return ch - 'a' + 10;
  if (ch >= 'A' && ch <= 'F') return ch - 'A' + 10;
  return -1;
}

bool decodeKey(const char *hex, uint8_t (&result)[32]) {
  if (strlen(hex) != 64) return false;
  for (size_t i = 0; i < sizeof result; ++i) {
    const int high = nibble(hex[2 * i]), low = nibble(hex[2 * i + 1]);
    if (high < 0 || low < 0) return false;
    result[i] = static_cast<uint8_t>((high << 4) | low);
  }
  return true;
}

String signMessage(const String &message) {
  uint8_t key[32], digest[32];
  if (!decodeKey(Config::hmacKey, key)) return "";
  psa_key_attributes_t attributes = PSA_KEY_ATTRIBUTES_INIT;
  const psa_algorithm_t algorithm = PSA_ALG_HMAC(PSA_ALG_SHA_256);
  psa_set_key_type(&attributes, PSA_KEY_TYPE_HMAC);
  psa_set_key_usage_flags(&attributes, PSA_KEY_USAGE_SIGN_MESSAGE);
  psa_set_key_algorithm(&attributes, algorithm);
  mbedtls_svc_key_id_t keyId;
  if (psa_import_key(&attributes, key, sizeof key, &keyId) != PSA_SUCCESS) return "";
  size_t digestLength;
  const psa_status_t status = psa_mac_compute(keyId, algorithm,
      reinterpret_cast<const uint8_t *>(message.c_str()), message.length(), digest, sizeof digest, &digestLength);
  psa_destroy_key(keyId);
  return status == PSA_SUCCESS && digestLength == sizeof digest ? asHex(digest, sizeof digest) : String();
}

class PinnedClient : public NetworkClientSecure {
public:
  bool peerSha256(uint8_t (&digest)[32]) {
#if defined(MBEDTLS_SSL_PEER_CERT_DIGEST_DFL_LEN) && !defined(MBEDTLS_SSL_KEEP_PEER_CERTIFICATE)
    // The ESP32-S3 core can discard the certificate and retain its digest.
    const auto *session = sslclient->ssl_ctx.MBEDTLS_PRIVATE(session);
    if (!session || session->MBEDTLS_PRIVATE(peer_cert_digest_type) != MBEDTLS_MD_SHA256 ||
        session->MBEDTLS_PRIVATE(peer_cert_digest_len) != sizeof digest ||
        !session->MBEDTLS_PRIVATE(peer_cert_digest)) return false;
    memcpy(digest, session->MBEDTLS_PRIVATE(peer_cert_digest), sizeof digest);
    return true;
#else
    return getFingerprintSHA256(digest);
#endif
  }
};

bool pinMatches(PinnedClient &client) {
  uint8_t actual[32], expected[32];
  if (!decodeKey(Config::certificateSha256, expected)) return false;
  if (!client.peerSha256(actual)) {
    if (traceBench) Serial.println("TLS peer certificate fingerprint unavailable.");
    return false;
  }
  uint8_t difference = 0;
  for (size_t i = 0; i < sizeof actual; ++i) difference |= actual[i] ^ expected[i];
  return difference == 0;
}
bool writeAll(Client &client, const uint8_t *source, size_t size, size_t *pcmSent = nullptr) {
  while (size && dockPresent()) {
    feedLoopWatchdog();
    const size_t sent = client.write(source, size);
    if (!sent || sent > size) return false;
    if (pcmSent) *pcmSent += sent;
    source += sent;
    size -= sent;
  }
  return dockPresent() && size == 0;
}

bool writeString(Client &client, const String &text) {
  return writeAll(client, reinterpret_cast<const uint8_t *>(text.c_str()), text.length());
}

int readByte(Client &client, uint32_t startedAt) {
  while (dockPresent() && millis() - startedAt < socketTimeoutMs) {
    if (client.available()) {
      const int value = client.read();
      if (value >= 0) return value;
    }
    if (!client.connected()) break;
    delay(2);
  }
  return -1;
}

bool readLine(Client &client, String &line, uint32_t startedAt) {
  line = "";
  while (line.length() < 512) {
    const int value = readByte(client, startedAt);
    if (value < 0) return false;
    if (value == '\r') return readByte(client, startedAt) == '\n';
    line += static_cast<char>(value);
  }
  return false;
}

bool readJsonResponse(Client &client, JsonDocument &document, int &status, bool *peerClose = nullptr) {
  const uint32_t start = millis();
  String line;
  if (!readLine(client, line, start) || !line.startsWith("HTTP/1.1 ")) return false;
  status = line.substring(9, 12).toInt();
  size_t length = 0;
  for (unsigned headers = 0; ; ++headers) {
    if (headers == 32 || !readLine(client, line, start)) return false;
    if (!line.length()) break;
    line.toLowerCase();
    if (peerClose && line.startsWith("connection:") && line.indexOf("close") >= 0) *peerClose = true;
    if (line.startsWith("content-length:")) {
      if (length) return false;
      String value = line.substring(strlen("content-length:"));
      value.trim();
      if (!value.length() || value.length() > 4) return false;
      for (size_t i = 0; i < value.length(); ++i) if (value[i] < '0' || value[i] > '9') return false;
      length = value.toInt();
      if (!length || length > 2048) return false;
    } else if (line.startsWith("transfer-encoding:")) {
      return false;  // Phase 1 talks directly to the PC intake over HTTP/1.1.
    }
  }
  if (!length) return false;
  String body;
  body.reserve(length);
  for (size_t i = 0; i < length; ++i) {
    const int value = readByte(client, start);
    if (value < 0) return false;
    body += static_cast<char>(value);
  }
  return !deserializeJson(document, body);
}

bool receiptMatches(Client &client, JsonDocument &meta, size_t pcmBytes, bool *reuse = nullptr) {
  JsonDocument ack;
  int status = 0;
  bool peerClose = false;
  const bool parsed = readJsonResponse(client, ack, status, &peerClose);
  if (reuse) *reuse = parsed && status == 200 && !peerClose;
  if (!parsed || (status != 200 && status != 410)) {
    const char *code = ack["error"]["code"] | "UPLOAD_RECEIPT_MISSING";
    snprintf(uploadError, sizeof uploadError, "%s", code);
    // Only immutable segment errors are actionable, and only from the pinned endpoint.
    // Authentication, settings mismatches, throttling and transport errors keep retrying.
    if (parsed && Config::useTls && Config::hmacKey[0] && status >= 400 && status < 500) {
      for (const char *known : {"SEGMENT_CONFLICT", "FINAL_SEGMENT_CONFLICT", "UNSUPPORTED_FORMAT",
                               "PCM_LENGTH_MISMATCH", "INVALID_BOOKMARK", "CHECKSUM_MISMATCH",
                               "INVALID_METADATA", "UPLOAD_TOO_LARGE", "INVALID_ADPCM", "RECORDING_SEAL_CONFLICT"}) {
        if (!strcmp(code, known) && (strcmp(code, "INVALID_METADATA") || serverSupportsCaptureProtocol())) terminalError = known;
      }
    }
    if (traceBench) Serial.printf("Upload response: HTTP %d, code=%s\n", status, code);
    Serial.println("No valid HTTP 200 receipt. Segment retained.");
    return false;
  }
  const char *receipt = ack["receipt_id"] | "";
  uint8_t decoded[32];
  const bool terminal = status == 410 && Config::useTls && Config::hmacKey[0] && ack["status"] == "deleted";
  const char *lengthField = meta["codec"] == "ima_adpcm" ? "wire_bytes" : "pcm_bytes";
  const bool stored = status == 200 && decodeKey(receipt, decoded) && ack["status"] == "stored" &&
                      ack[lengthField].is<size_t>() && ack[lengthField].as<size_t>() == pcmBytes;
  return dockPresent() && (terminal || stored) &&
         ack["device_id"] == meta["device_id"] && ack["recording_id"] == meta["recording_id"] &&
         ack["segment_seq"] == meta["segment_seq"] && ack["sha256"] == meta["sha256"];
}

bool sendMultipart(Client &client, FILE *pcm, size_t pcmBytes, const String &sidecar, JsonDocument &meta,
                   size_t &pcmSent, bool *reuse = nullptr) {
  const String boundary = "wearable-" + randomHex();
  const String first = "--" + boundary +
      "\r\nContent-Disposition: form-data; name=\"metadata\"; filename=\"segment.json\"\r\n"
      "Content-Type: application/json\r\n\r\n";
  const String second = "\r\n--" + boundary +
      "\r\nContent-Disposition: form-data; name=\"pcm\"; filename=\"segment.pcm\"\r\n"
      "Content-Type: application/octet-stream\r\n\r\n";
  const String last = "\r\n--" + boundary + "--\r\n";
  const size_t total = first.length() + sidecar.length() + second.length() + last.length() + pcmBytes;
  String header = String("POST ") + endpoint + " HTTP/1.1\r\nHost: " + Config::serverHost + ":" +
                  String(Config::serverPort) + "\r\nConnection: " + (reuse ? "keep-alive" : "close") + "\r\nContent-Type: multipart/form-data; boundary=" +
                  boundary + "\r\nContent-Length: " + String(total) + "\r\n";
  header += "X-Wearable-Device: ";
  header += meta["device_id"].as<const char *>();
  header += "\r\n";
  if (Config::hmacKey[0]) {
    const String digest = hexDigest(reinterpret_cast<const uint8_t *>(sidecar.c_str()), sidecar.length());
    String signature = signMessage(String("wearable-v1\nPOST\n") + endpoint + "\n" +
                                   digest + "\n" + meta["sha256"].as<const char *>() + "\n");
    if (!signature.length()) return false;
    header += "X-Wearable-Signature: " + signature + "\r\n";
  }
  if (!writeString(client, header + "\r\n") ||
      !writeString(client, first) || !writeString(client, sidecar) || !writeString(client, second))
    return client.available() && receiptMatches(client, meta, pcmBytes);
  static uint8_t buffer[16384];
  for (size_t remaining = pcmBytes; remaining; ) {
    feedLoopWatchdog();
    if (client.available()) return receiptMatches(client, meta, pcmBytes);
    const size_t chunk = min(remaining, sizeof buffer);
    if (!dockPresent() || fread(buffer, 1, chunk, pcm) != chunk) return false;
    if (!writeAll(client, buffer, chunk, &pcmSent))
      return client.available() && receiptMatches(client, meta, pcmBytes);
    remaining -= chunk;
  }
  return writeString(client, last) && receiptMatches(client, meta, pcmBytes, reuse);
}
}

String randomHex() {
  uint8_t bytes[16];
  esp_fill_random(bytes, sizeof bytes);
  return asHex(bytes, sizeof bytes);
}

String hexDigest(const uint8_t *data, size_t size) {
  uint8_t digest[32];
  size_t length;
  if (psa_hash_compute(PSA_ALG_SHA_256, data, size, digest, sizeof digest, &length) != PSA_SUCCESS ||
      length != sizeof digest) return "";
  return asHex(digest, sizeof digest);
}

bool validSecurityConfig() {
  uint8_t decoded[32];
  if (Config::hmacKey[0] && !decodeKey(Config::hmacKey, decoded)) return false;
  if (!Config::useTls) return true;
  return Config::serverHost[0] && Config::serverCertificate[0] && decodeKey(Config::certificateSha256, decoded);
}

static bool captureProtocolReady = false, batteryStatusReady = false;
bool serverSupportsBatteryStatus() { return batteryStatusReady; }
bool serverSupportsCaptureProtocol() { return captureProtocolReady; }

bool syncPinnedClock() {
  captureProtocolReady = batteryStatusReady = false;
  if (!dockPresent() || !Config::useTls) return false;
  IPAddress address;
  if (WiFi.status() == WL_CONNECTED) {
    const auto wifi = WiFi.status();
    if (traceBench) Serial.printf("Clock sync: Wi-Fi connected=%s status=%d IP=%s RSSI=%ld dBm GET https://%s:%u/v1/time\n",
                  wifi == WL_CONNECTED ? "yes" : "no", wifi, WiFi.localIP().toString().c_str(),
                  (long)WiFi.RSSI(), Config::serverHost, Config::serverPort);
    if (!address.fromString(Config::serverHost) && !WiFi.hostByName(Config::serverHost, address)) {
      Serial.println("Clock sync: DNS lookup failed.");
      return false;
    }
  } else {
    Serial.println("Clock sync: Wi-Fi disconnected before DNS.");
    return false;
  }
  PinnedClient client;
  // Bootstrap only on a fresh clock. The exact certificate pin authenticates
  // the PC before even the time request is sent. No audio uses this socket.
  client.setInsecure();
  client.setHandshakeTimeout(socketTimeoutMs / 1000);
  const uint32_t started = millis();
  if (!client.connect(address, Config::serverPort, socketTimeoutMs)) {
    char detail[128]{};
    const int error = client.lastError(detail, sizeof detail);
    client.stop();
    NetworkClient probe;
    const bool tcp = dockPresent() && probe.connect(address, Config::serverPort, socketTimeoutMs);
    probe.stop();
    Serial.printf("Clock sync: %s failed after %lu ms, error=%d\n",
                  tcp ? "TLS handshake" : "TCP connect", (unsigned long)(millis() - started), error);
    return false;
  }
  if (!pinMatches(client)) {
    Serial.println("Clock sync: peer certificate pin check failed.");
    return false;
  }
  const String request = String("GET /v1/time HTTP/1.1\r\nHost: ") + Config::serverHost +
                         ":" + String(Config::serverPort) + "\r\nConnection: close\r\n\r\n";
  JsonDocument response;
  int status = 0;
  if (!writeString(client, request)) {
    Serial.println("Clock sync: HTTP write interrupted.");
    return false;
  }
  const bool validResponse = readJsonResponse(client, response, status);
  if (traceBench) Serial.printf("Clock sync: HTTP status=%d valid_json=%s\n", status, validResponse ? "yes" : "no");
  if (!validResponse || status != 200 || !dockPresent()) {
    Serial.printf("Clock sync: invalid HTTP response or interrupted dock (status=%d).\n", status);
    return false;
  }
  const unsigned offeredProtocol = response["protocol"] | 0U;
  bool pcm = false, adpcm = false;
  for (const char *codec : response["codecs"].as<JsonArray>()) {
    pcm |= codec && !strcmp(codec, "pcm_s16le");
    adpcm |= codec && !strcmp(codec, "ima_adpcm");
  }
  captureProtocolReady = CapturePolicy::acceptsProtocol(offeredProtocol, pcm, adpcm);
  batteryStatusReady = captureProtocolReady && (response["battery_status"] | 0U) == 1;
  const int64_t epoch = response["unix_time"] | int64_t{0};
  if (epoch < 1767225600 || epoch >= 4102444800) {
    Serial.println("Clock sync: missing or out-of-range unix_time.");
    return false;
  }
  const time_t previous = time(nullptr);
  if (previous >= 1767225600)
    Serial.printf("Clock sync: wall clock adjustment=%lld s\n", (long long)(epoch - previous));
  const timeval now{static_cast<time_t>(epoch), 0};
  const bool synced = settimeofday(&now, nullptr) == 0;
  Serial.println(synced ? "Clock sync: OK." : "Clock sync: settimeofday failed.");
  return synced;
}

bool deviceControl(const char *path, JsonDocument &payload, JsonDocument &response) {
  if (!dockPresent() || !Config::useTls || !Config::hmacKey[0]) return false;
  timeval now{};
  if (gettimeofday(&now, nullptr) != 0) return false;
  if (serverSupportsCaptureProtocol() && !strcmp(path, "/v1/device/status")) payload["boot_ms"] = static_cast<uint64_t>(esp_timer_get_time() / 1000);
  payload["sent_at_ms"] = static_cast<uint64_t>(now.tv_sec) * 1000 + now.tv_usec / 1000;
  String body;
  serializeJson(payload, body);
  const String digest = hexDigest(reinterpret_cast<const uint8_t *>(body.c_str()), body.length());
  const String signature = signMessage(String("wearable-control-v1\nPOST\n") + path + "\n" + digest + "\n");
  if (!signature.length()) return false;
  PinnedClient client;
  if (Config::tlsPinOnly) client.setInsecure();
  else client.setCACert(Config::serverCertificate);
  client.setHandshakeTimeout(socketTimeoutMs / 1000);
  if (!client.connect(Config::serverHost, Config::serverPort, socketTimeoutMs)) {
    if (traceBench) {
      char detail[128]{};
      const int error = client.lastError(detail, sizeof detail);
      Serial.printf("Control %s: TLS connect failed, code=%d (%s)\n", path, error, detail);
    }
    return false;
  }
  if (!pinMatches(client)) {
    if (traceBench) Serial.printf("Control %s: peer certificate pin check failed.\n", path);
    return false;
  }
  const String header = String("POST ") + path + " HTTP/1.1\r\nHost: " + Config::serverHost + ":" +
                        String(Config::serverPort) + "\r\nContent-Type: application/json\r\nContent-Length: " +
                        String(body.length()) + "\r\nX-Wearable-Signature: " + signature +
                        "\r\nConnection: close\r\n\r\n";
  int status = 0;
  const bool ok = writeString(client, header) && writeString(client, body) &&
                  readJsonResponse(client, response, status) && status == 200 && dockPresent();
  if (traceBench && !ok) {
    const char *code = response["error"]["code"] | "NO_ERROR_CODE";
    Serial.printf("Control %s: HTTP status=%d code=%s\n", path, status, code);
  }
  return ok;
}

const char *lastUploadError() {
  return uploadError[0] ? uploadError : nullptr;
}

const char *terminalUploadRejection() {
  return terminalError;
}

namespace {
PinnedClient drainClient;
bool drainConnected = false;
uint32_t drainLastUsed = 0;
uint64_t drainBytes = 0;
uint32_t drainStarted = 0;
}

void closeUploadConnection() {
  if (drainConnected) drainClient.stop();
  drainConnected = false;
}

void resetDrainThroughput() {
  closeUploadConnection();
  drainBytes = 0;
}

unsigned drainThroughput() {
  if (!drainBytes) return 0;
  return drainBytes * 1000 / 1024 / max(1UL, millis() - drainStarted);
}

bool uploadSegment(const String &base, const String &sidecar, JsonDocument &meta, size_t pcmBytes) {
  terminalError = nullptr;
  if (!dockPresent()) return false;
  FILE *pcm = fopen((base + ".pcm").c_str(), "rb");
  if (!pcm) return false;
  const uint32_t startedAt = millis();
  size_t pcmSent = 0;
  snprintf(uploadError, sizeof uploadError, "UPLOAD_TRANSPORT");
  bool acknowledged = false;
  uint32_t tlsConnectUs = 0, transferUs = 0;
  if (!drainBytes) drainStarted = startedAt;
  bool reused = false;
  if (Config::useTls) {
    if (drainConnected && CapturePolicy::idleUploadSocket(millis(), drainLastUsed)) closeUploadConnection();
    const bool canRetry = drainConnected && drainClient.connected();
    for (unsigned attempt = 0; attempt < (canRetry ? 2U : 1U); ++attempt) {
    const bool reusing = drainConnected && drainClient.connected();
    reused |= reusing;
    if (!reusing) {
      closeUploadConnection();
      if (Config::tlsPinOnly) drainClient.setInsecure();
      else drainClient.setCACert(Config::serverCertificate);
      drainClient.setHandshakeTimeout(socketTimeoutMs / 1000);
      const int64_t connectStart = esp_timer_get_time();
      const bool connected = time(nullptr) >= 1767225600 &&
                             drainClient.connect(Config::serverHost, Config::serverPort, socketTimeoutMs);
      tlsConnectUs = esp_timer_get_time() - connectStart;
      drainConnected = connected && pinMatches(drainClient);
      if (!drainConnected) drainClient.stop();
      if (connected && !drainConnected) Serial.println("TLS pin verification failed. Segment retained.");
    }
    if (drainConnected) {
      bool reuse = false;
      const int64_t transferStart = esp_timer_get_time();
      acknowledged = sendMultipart(drainClient, pcm, pcmBytes, sidecar, meta, pcmSent, &reuse);
      drainLastUsed = millis();
      transferUs = esp_timer_get_time() - transferStart;
      if (!acknowledged || !reuse || !dockPresent()) closeUploadConnection();
    }
    if (!CapturePolicy::retryReusedSocket(reusing, acknowledged, terminalError != nullptr, dockPresent()) ||
        fseek(pcm, 0, SEEK_SET) != 0) break;
    pcmSent = 0;
    }
  } else {
    NetworkClient client;
    if (client.connect(Config::serverHost, Config::serverPort, socketTimeoutMs)) {
      acknowledged = sendMultipart(client, pcm, pcmBytes, sidecar, meta, pcmSent);
    }
    client.stop();
  }
  fclose(pcm);
  acknowledged = acknowledged && dockPresent();
  if (acknowledged) {
    uploadError[0] = '\0';
    drainBytes += pcmSent;
  }
  else if (!dockPresent()) snprintf(uploadError, sizeof uploadError, "DOCK_RELEASED");
  const uint32_t elapsed = max(millis() - startedAt, 1UL);
  const char *outcome = acknowledged ? "acknowledged" : (dockPresent() ? "failed" : "dock lost");
  Serial.printf("Upload %s: %u/%u wire bytes, %lu ms, %.1f KiB/s, reused=%s\n", outcome,
                static_cast<unsigned>(pcmSent), static_cast<unsigned>(pcmBytes),
                static_cast<unsigned long>(elapsed), (1000.0 / 1024.0) * pcmSent / elapsed, reused ? "yes" : "no");
  if (traceBench && Config::useTls)
    Serial.printf("Upload phases: TCP+TLS connect=%lu us, send through receipt=%lu us\n",
                  (unsigned long)tlsConnectUs, (unsigned long)transferUs);
  Serial.printf("Upload stack watermark=%lu min_heap=%lu\n",
                (unsigned long)uxTaskGetStackHighWaterMark(nullptr), (unsigned long)ESP.getMinFreeHeap());
  return acknowledged;
}

