#include "Upload.h"

#include <NetworkClient.h>
#include <NetworkClientSecure.h>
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

String makeSignature(const String &sidecar, const char *pcmSha) {
  uint8_t key[32], digest[32];
  if (!decodeKey(Config::hmacKey, key)) return "";
  String message = String("wearable-v1\nPOST\n") + endpoint + "\n" +
                   hexDigest(reinterpret_cast<const uint8_t *>(sidecar.c_str()), sidecar.length()) +
                   "\n" + pcmSha + "\n";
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

bool pinMatches(NetworkClientSecure &client) {
  uint8_t actual[32], expected[32];
  if (!decodeKey(Config::certificateSha256, expected) || !client.getFingerprintSHA256(actual)) return false;
  uint8_t difference = 0;
  for (size_t i = 0; i < sizeof actual; ++i) difference |= actual[i] ^ expected[i];
  return difference == 0;
}
bool writeAll(Client &client, const uint8_t *source, size_t size, size_t *pcmSent = nullptr) {
  while (size && dockPresent()) {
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

bool readJsonResponse(Client &client, JsonDocument &document) {
  const uint32_t start = millis();
  String line;
  if (!readLine(client, line, start) ||
      !(line == "HTTP/1.1 200" || line.startsWith("HTTP/1.1 200 "))) {
    return false;
  }
  size_t length = 0;
  for (unsigned headers = 0; ; ++headers) {
    if (headers == 32 || !readLine(client, line, start)) return false;
    if (!line.length()) break;
    line.toLowerCase();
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

bool receiptMatches(Client &client, JsonDocument &meta, size_t pcmBytes) {
  JsonDocument ack;
  if (!readJsonResponse(client, ack)) {
    Serial.println("No valid HTTP 200 receipt. Segment retained.");
    return false;
  }
  const char *receipt = ack["receipt_id"] | "";
  uint8_t decoded[32];
  return dockPresent() && decodeKey(receipt, decoded) && ack["status"] == "stored" &&
         ack["device_id"] == meta["device_id"] && ack["recording_id"] == meta["recording_id"] &&
         ack["segment_seq"] == meta["segment_seq"] && ack["sha256"] == meta["sha256"] &&
         ack["pcm_bytes"].is<size_t>() && ack["pcm_bytes"].as<size_t>() == pcmBytes;
}

bool sendMultipart(Client &client, FILE *pcm, size_t pcmBytes, const String &sidecar, JsonDocument &meta,
                   size_t &pcmSent) {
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
                  String(Config::serverPort) + "\r\nConnection: close\r\nContent-Type: multipart/form-data; boundary=" +
                  boundary + "\r\nContent-Length: " + String(total) + "\r\n";
  if (Config::hmacKey[0]) {
    String signature = makeSignature(sidecar, meta["sha256"].as<const char *>());
    if (!signature.length()) return false;
    header += "X-Wearable-Signature: " + signature + "\r\n";
  }
  if (!writeString(client, header + "\r\n") ||
      !writeString(client, first) || !writeString(client, sidecar) || !writeString(client, second)) return false;
  uint8_t buffer[2048];
  for (size_t remaining = pcmBytes; remaining; ) {
    const size_t chunk = min(remaining, sizeof buffer);
    if (!dockPresent() || fread(buffer, 1, chunk, pcm) != chunk ||
        !writeAll(client, buffer, chunk, &pcmSent)) return false;
    remaining -= chunk;
  }
  return writeString(client, last) && receiptMatches(client, meta, pcmBytes);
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
  if (Config::enableMicrophone && (!Config::useTls || !Config::hmacKey[0])) return false;
  if (!Config::useTls) return true;
  return Config::serverHost[0] && Config::serverCertificate[0] && decodeKey(Config::certificateSha256, decoded);
}

bool syncPinnedClock() {
  if (!dockPresent() || !Config::useTls) return false;
  NetworkClientSecure client;
  // Bootstrap only on a fresh clock. The exact certificate pin authenticates
  // the PC before even the time request is sent. No audio uses this socket.
  client.setInsecure();
  client.setHandshakeTimeout(socketTimeoutMs / 1000);
  if (!client.connect(Config::serverHost, Config::serverPort, socketTimeoutMs) || !pinMatches(client)) return false;
  const String request = String("GET /v1/time HTTP/1.1\r\nHost: ") + Config::serverHost +
                         ":" + String(Config::serverPort) + "\r\nConnection: close\r\n\r\n";
  JsonDocument response;
  if (!writeString(client, request) || !readJsonResponse(client, response) || !dockPresent()) return false;
  const int64_t epoch = response["unix_time"] | int64_t{0};
  if (epoch < 1767225600 || epoch >= 4102444800) return false;  // 2026 through 2099
  const timeval now{static_cast<time_t>(epoch), 0};
  return settimeofday(&now, nullptr) == 0;
}

bool uploadSegment(const String &base, const String &sidecar, JsonDocument &meta, size_t pcmBytes) {
  if (!dockPresent()) return false;
  FILE *pcm = fopen((base + ".pcm").c_str(), "rb");
  if (!pcm) return false;
  const uint32_t startedAt = millis();
  size_t pcmSent = 0;
  bool acknowledged = false;
  if (Config::useTls) {
    NetworkClientSecure client;
    client.setCACert(Config::serverCertificate);
    client.setHandshakeTimeout(socketTimeoutMs / 1000);
    if (time(nullptr) >= 1767225600 && client.connect(Config::serverHost, Config::serverPort, socketTimeoutMs)) {
      if (pinMatches(client)) {
        acknowledged = sendMultipart(client, pcm, pcmBytes, sidecar, meta, pcmSent);
      } else {
        Serial.println("TLS pin verification failed. Segment retained.");
      }
    }
    client.stop();
  } else {
    NetworkClient client;
    if (client.connect(Config::serverHost, Config::serverPort, socketTimeoutMs)) {
      acknowledged = sendMultipart(client, pcm, pcmBytes, sidecar, meta, pcmSent);
    }
    client.stop();
  }
  fclose(pcm);
  acknowledged = acknowledged && dockPresent();
  const uint32_t elapsed = max(millis() - startedAt, 1UL);
  const char *outcome = acknowledged ? "acknowledged" : (dockPresent() ? "failed" : "dock lost");
  Serial.printf("Upload %s: %u/%u PCM bytes, %lu ms, %.1f KiB/s\n", outcome,
                static_cast<unsigned>(pcmSent), static_cast<unsigned>(pcmBytes),
                static_cast<unsigned long>(elapsed), (1000.0 / 1024.0) * pcmSent / elapsed);
  return acknowledged;
}

