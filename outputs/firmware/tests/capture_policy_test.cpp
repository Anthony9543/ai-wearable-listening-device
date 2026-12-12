#include "../Phase1b/Wearable/CapturePolicy.h"

#include <cassert>
#include <string_view>
#include <vector>
#include <utility>

int main() {
  using namespace CapturePolicy;
  static_assert(!dockConfirmed(true, 2099, 100));
  static_assert(dockConfirmed(true, 2100, 100));
  static_assert(!dockConfirmed(false, 2100, 100));
  static_assert(dockConfirmed(true, 100, UINT32_MAX - 1899));
  static_assert(!dockConfirmed(true, 2099, 2050));
  static_assert(!releaseConfirmed(true, 2000099, 100, 2000000));
  static_assert(releaseConfirmed(true, 2000100, 100, 2000000));
  static_assert(!releaseConfirmed(false, 2000100, 100, 2000000));
  static_assert(!releaseConfirmed(true, 2000100, 1900000, 2000000));
  static_assert(!validSeal(false,9,4));
  static_assert(!validSeal(true,3,4));
  static_assert(validSeal(true,4,4));
  static_assert(!validSeal(true,UINT32_MAX,4));
  const auto omitted = [](std::string_view field) {
    return std::any_of(std::begin(legacyStatusOmissions),std::end(legacyStatusOmissions),
                       [field](const char *name){return field==name;});
  };
  assert(omitted("boot_ms") && omitted("bad_seal_groups") && omitted("drain_kib_s") &&
         omitted("drain_total") && omitted("drain_processed") && !omitted("last_error"));
  static_assert(!acceptsProtocol(0,false,false));
  static_assert(!acceptsProtocol(2,true,false));
  static_assert(acceptsProtocol(2,true,true));
  static_assert(!idleUploadSocket(10100,100));
  static_assert(idleUploadSocket(10101,100));
  static_assert(canStart(false, true, false, true));
  static_assert(!canStart(false, false, false, true));
  static_assert(!canStart(true, true, false, true));
  static_assert(!canStart(false, true, true, true));
  static_assert(!canStart(false, true, false, false));

  constexpr uint64_t chunk = 16000 * 2 * productionChunkSeconds;
  static_assert(hasSpace(chunk + sdReserveBytes, 0, chunk));
  static_assert(!hasSpace(chunk + sdReserveBytes, 1, chunk));
  static_assert(!hasSpace(sdReserveBytes - 1, 0));
  static_assert(!hasSpace(100, 200));
  static_assert(!groupFull(9, 60));
  static_assert(groupFull(10, 60));
  static_assert(!groupFull(1, 299));
  static_assert(groupFull(2, 299));
  static_assert(validChunk(chunk, chunk));
  static_assert(validChunk(chunk / 2, chunk));
  static_assert(!validChunk(chunk + 2, chunk));
  static_assert(!validChunk(3, chunk));

  constexpr auto complete = recoverBytes(chunk, chunk, chunk * 5);
  constexpr auto torn = recoverBytes(279, chunk, chunk * 5);
  constexpr auto empty = recoverBytes(1, chunk, chunk * 5);
  static_assert(complete.valid && complete.bytes == chunk);
  static_assert(torn.valid && torn.bytes == 278);
  static_assert(empty.valid && empty.bytes == 0);
  static_assert(!recoverBytes(chunk + 2, chunk, chunk * 5).valid);
  static_assert(!recoverBytes(-1, chunk, chunk * 5).valid);
  static_assert(!recoverBytes(2, 0, chunk).valid);
  static_assert(!recoverBytes(2, chunk * 5, chunk).valid);

  DockTransfer transfer;
  assert(transfer.retryReady(100));
  transfer.defer(100);
  assert(!transfer.retryReady(3099));
  assert(transfer.retryReady(3100));
  transfer.defer(3100);
  assert(!transfer.retryReady(9099));
  assert(transfer.retryReady(9100));
  transfer.chunkProcessed();
  assert(transfer.retryReady(9101));
  transfer.statusAttempted(9101);
  for (int i = 0; i < 24; ++i) transfer.chunkProcessed();
  assert(!transfer.statusDue(9102));
  transfer.chunkProcessed();
  assert(transfer.statusDue(9102));
  transfer.statusAttempted(9102);
  assert(!transfer.statusDue(69101));
  assert(transfer.statusDue(69102));

  struct Entry { int recording, seq; bool speechRecording; };
  std::vector<Entry> queue;
  for (const auto item : {Entry{3,1,true}, Entry{1,1,false}, Entry{2,0,true}, Entry{3,0,true}, Entry{1,0,false}}) {
    if (readyCaptureEntry(true,true,true)) queue.push_back(item);
  }
  assert(!readyCaptureEntry(true,false,true));  // A failed .open is absent; siblings stay.
  const auto group = [](const Entry &item) { return item.recording; };
  const auto before = [](const Entry &a,const Entry &b) {
    return std::pair(a.recording,a.seq) < std::pair(b.recording,b.seq);
  };
  const unsigned skipped = orderDrainQueue(queue,group,before,[&](size_t first,size_t) {
    return validSeal(queue[first].recording!=2,1,1);
  });
  assert(skipped==1 && queue.size()==4 && queue[0].recording==3 && queue[0].seq==0 &&
         queue[1].recording==3 && queue[1].seq==1 && queue[2].recording==1);
  assert(retryReusedSocket(true,false,false,true));
  assert(!retryReusedSocket(false,false,false,true));
  assert(!retryReusedSocket(true,false,true,true));

  assert(telemetryBatteryMv(16 * 1900, 1890, 1910, 16) == 3800);
  assert(telemetryBatteryMv(16 * 1900, 1820, 1980, 16) == 0);
  assert(telemetryBatteryMv(16 * 1499, 1499, 1499, 16) == 0);
  assert(telemetryBatteryMv(16 * 2176, 2176, 2176, 16) == 0);
  BatteryGuard battery;
  battery.sample(3350);
  battery.sample(3350);
  battery.sample(0);
  battery.sample(3350);
  battery.sample(3350);
  assert(!battery.low());
  battery.sample(3400);
  assert(battery.low());
  battery.sample(3700);
  assert(battery.low());
  battery.docked();
  battery.sample(3480);
  assert(battery.low());
  battery.sample(3600);
  assert(!battery.low());
}
