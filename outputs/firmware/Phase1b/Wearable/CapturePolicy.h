#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>

namespace CapturePolicy {
constexpr unsigned productionChunkSeconds = 60;
constexpr unsigned recordingGroupSeconds = 600;
constexpr uint32_t dockAssertMs = 2000;
constexpr uint64_t sdReserveBytes = 256 * 1024;

constexpr bool dockConfirmed(bool signal, uint32_t now, uint32_t activeSince, uint32_t delay = dockAssertMs) {
  return signal && now - activeSince >= delay;
}

constexpr bool releaseConfirmed(bool released, uint32_t now, uint32_t since, uint32_t delay) {
  return released && now - since >= delay;
}

constexpr bool readyCaptureEntry(bool captureName, bool finalized, bool allowed) {
  return captureName && finalized && allowed;
}

template <typename Queue, typename Group, typename Chronological, typename Prepare>
unsigned orderDrainQueue(Queue &queue, Group group, Chronological before, Prepare prepare) {
  std::sort(queue.begin(), queue.end(), before);
  unsigned skipped = 0;
  for (size_t first = 0; first < queue.size();) {
    size_t end = first + 1;
    while (end < queue.size() && group(queue[first]) == group(queue[end])) ++end;
    if (prepare(first,end)) first = end;
    else {
      queue.erase(queue.begin()+first,queue.begin()+end);
      ++skipped;
    }
  }
  std::sort(queue.begin(), queue.end(), [&](const auto &a, const auto &b) {
    if (a.speechRecording != b.speechRecording) return a.speechRecording;
    if (a.speechRecording && group(a) != group(b)) return before(b,a);
    return before(a,b);
  });
  return skipped;
}

constexpr bool retryReusedSocket(bool reused, bool acknowledged, bool terminal, bool docked) {
  return reused && !acknowledged && !terminal && docked;
}

// Fields introduced after the PC schema that can receive PC_PROTOCOL_OLD.
constexpr const char *legacyStatusOmissions[] = {
  "boot_ms", "bad_seal_groups", "drain_kib_s", "terminal_recording", "drain_total", "drain_processed",
  "speech_pending", "speech_processed", "recorded_while_undocked", "storage_full", "low_battery",
  "dock_id", "dock_started_ms", "dock_boundary_unknown",
};

constexpr bool validSeal(bool parsed, uint64_t persisted, uint64_t highest) {
  return parsed && persisted >= highest && persisted <= 300;
}
constexpr bool acceptsProtocol(unsigned protocol, bool pcm, bool adpcm) {
  return protocol >= 2 && pcm && adpcm;
}
constexpr bool idleUploadSocket(uint32_t now, uint32_t lastUsed) {
  return now - lastUsed > 10000;
}

constexpr bool canStart(bool dockActive, bool dockReleased, bool blocked, bool enabled) {
  return !dockActive && dockReleased && !blocked && enabled;
}

constexpr bool hasSpace(uint64_t total, uint64_t used, uint64_t nextBytes = 0) {
  return total >= used && total - used >= sdReserveBytes &&
         total - used - sdReserveBytes >= nextBytes;
}

constexpr bool groupFull(unsigned sequenceCount, unsigned chunkSeconds) {
  return sequenceCount >= recordingGroupSeconds / chunkSeconds;
}

constexpr bool validChunk(uint64_t bytes, uint64_t target) {
  return bytes <= target && bytes % 2 == 0;
}

struct RecoveryPlan {
  bool valid;
  uint64_t bytes;
};

constexpr RecoveryPlan recoverBytes(int64_t stored, uint64_t target, uint64_t maxTarget) {
  if (stored < 0 || !target || target > maxTarget || uint64_t(stored) > target) return {false, 0};
  return {true, uint64_t(stored) & ~uint64_t(1)};
}

class DockTransfer {
 public:
  bool retryReady(uint32_t now) const { return now - lastFailure_ >= retryDelay_; }
  uint32_t retryDelay() const { return retryDelay_; }
  void defer(uint32_t now) {
    lastFailure_ = now;
    if (!retryDelay_) retryDelay_ = 3000;
    else retryDelay_ = retryDelay_ < 30000 ? retryDelay_ * 2 : 60000;
  }
  void allowNext() { retryDelay_ = 0; }
  void chunkProcessed() {
    allowNext();
    ++chunks_;
  }
  bool statusDue(uint32_t now) const { return chunks_ >= 25 || now - lastStatus_ >= 60000; }
  void statusAttempted(uint32_t now) {
    lastStatus_ = now;
    chunks_ = 0;
  }

 private:
  uint32_t lastFailure_ = 0;
  uint32_t retryDelay_ = 0;
  uint32_t lastStatus_ = 0;
  unsigned chunks_ = 0;
};

constexpr int telemetryBatteryMv(int total, int minimum, int maximum, int readings) {
  return readings > 0 && minimum >= 1500 && maximum <= 2175 && maximum - minimum <= 90
      ? (total * 2 + readings / 2) / readings : 0;
}

class BatteryGuard {
 public:
  static constexpr bool validReading(int mv) { return mv >= 2500 && mv <= 4500; }

  void sample(int mv) {
    if (low_ && dockedSinceLow_ && validReading(mv) && mv >= 3600) {
      low_ = dockedSinceLow_ = false;
    }
    if (low_) return;
    consecutiveLow_ = validReading(mv) && mv <= 3400 ? consecutiveLow_ + 1 : 0;
    if (consecutiveLow_ >= 3) {
      low_ = true;
      consecutiveLow_ = 0;
    }
  }

  void docked() {
    consecutiveLow_ = 0;
    dockedSinceLow_ = low_;
  }

  bool low() const { return low_; }

 private:
  unsigned consecutiveLow_ = 0;
  bool low_ = false;
  bool dockedSinceLow_ = false;
};
}  // namespace CapturePolicy
