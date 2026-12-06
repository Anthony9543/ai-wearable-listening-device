#include "../Phase1b/Wearable/ImaAdpcm.h"
#include "../Phase1b/Wearable/SpeechScore.h"

#include <cassert>
#include <chrono>
#include <cmath>
#include <fstream>
#include <iostream>
#include <vector>
#include <cstring>

int main(int argc, char **argv) {
  SpeechScore quiet, click, noise, voice;
  uint32_t seed = 1;
  for (unsigned i = 0; i < 16000; ++i) {
    seed = seed * 1664525U + 1013904223U;
    quiet.sample(0);
    click.sample(i % 320 == 0 ? 19000 : 0);
    noise.sample(int16_t(seed >> 16) / 8);
    voice.sample(int16_t(2500 * std::sin(i * 0.085)));
  }
  assert(!SpeechScore::prioritize(quiet.percent()));
  assert(!SpeechScore::prioritize(click.percent()));
  assert(!SpeechScore::prioritize(noise.percent()));
  assert(SpeechScore::prioritize(voice.percent()));
  uint8_t empty[ImaAdpcm::headerBytes]{};
  uint8_t junk[ImaAdpcm::headerBytes]{255,255,255,255,255,255};
  uint8_t valid[ImaAdpcm::headerBytes]{0,0,0,0,64,1};
  assert(ImaAdpcm::intactSamples(valid,166,320)==320);
  assert(!ImaAdpcm::intactSamples(empty,6,320));
  assert(!ImaAdpcm::intactSamples(junk,6,320));
  assert(!ImaAdpcm::intactSamples(valid,3,320));
  assert(!ImaAdpcm::intactSamples(valid,165,320));
  int16_t pcm[ImaAdpcm::blockSamples]{};
  uint8_t block[ImaAdpcm::maxBlockBytes]{};
  int step = 0;
  const auto intactBytes = ImaAdpcm::encode(pcm,ImaAdpcm::blockSamples,block,step);
  for (const auto &tail : std::vector<std::vector<uint8_t>>{
      std::vector<uint8_t>(6),std::vector<uint8_t>(6,255),{0,0,0},
      {0,0,0,0,64,1,0,0}}) {
    std::vector<uint8_t> stream(block,block+intactBytes);
    stream.insert(stream.end(),tail.begin(),tail.end());
    const auto recovered = ImaAdpcm::intactPrefix(stream.size(),640,[&](size_t offset,uint8_t *header){
      std::memcpy(header,stream.data()+offset,ImaAdpcm::headerBytes);
      return true;
    });
    assert(recovered.readable && recovered.wireBytes==intactBytes &&
           recovered.samples==ImaAdpcm::blockSamples);
  }
  if (argc == 1) return 0;
  int16_t scoreAudio[4096];
  for (unsigned i = 0; i < 4096; ++i) scoreAudio[i] = int16_t(2500 * std::sin(i * 0.085));
  unsigned scores = 0;
  const auto scoreStart = std::chrono::steady_clock::now();
  for (unsigned run = 0; run < 1000; ++run) {
    SpeechScore scored;
    for (const int16_t value : scoreAudio) scored.sample(value);
    scores += scored.percent();
  }
  assert(scores >= 5000);
  const auto scoreNs = std::chrono::duration_cast<std::chrono::nanoseconds>(
      std::chrono::steady_clock::now() - scoreStart).count();
  std::cout << "Host speech score: " << double(scoreNs) / 1000000 << " us per 4096 samples\n";
  if (argc != 3) return 1;
  std::ifstream input(argv[1], std::ios::binary);
  std::ofstream output(argv[2], std::ios::binary);
  if (!input || !output) return 1;
  int index = 0;
  int16_t inputBlock[ImaAdpcm::blockSamples];
  uint8_t wire[ImaAdpcm::maxBlockBytes];
  uint64_t samples = 0, encodeNs = 0;
  while (input.read(reinterpret_cast<char *>(inputBlock), sizeof inputBlock) || input.gcount()) {
    if (input.gcount() % 2) return 1;
    const unsigned count = input.gcount() / 2;
    const auto start = std::chrono::steady_clock::now();
    const size_t bytes = ImaAdpcm::encode(inputBlock, count, wire, index);
    encodeNs += std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now() - start).count();
    assert(ImaAdpcm::sampleCount(wire) == count && bytes == ImaAdpcm::encodedBytes(count));
    output.write(reinterpret_cast<char *>(wire), bytes);
    samples += count;
  }
  if (!samples || !output) return 1;
  std::cout << "Host encode: " << double(encodeNs) * 4096 / samples / 1000 << " us per 4096 samples\n";
}
