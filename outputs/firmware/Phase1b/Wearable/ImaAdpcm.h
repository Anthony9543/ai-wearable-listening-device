#pragma once
#include <cstddef>
#include <cstdint>

namespace ImaAdpcm {
constexpr unsigned blockSamples = 320;
constexpr unsigned headerBytes = 6;
constexpr unsigned maxBlockBytes = headerBytes + blockSamples / 2;
constexpr int steps[] = {
    7,8,9,10,11,12,13,14,16,17,19,21,23,25,28,31,34,37,41,45,50,55,60,66,73,80,88,97,
    107,118,130,143,157,173,190,209,230,253,279,307,337,371,408,449,494,544,598,658,724,796,
    876,963,1060,1166,1282,1411,1552,1707,1878,2066,2272,2499,2749,3024,3327,3660,4026,
    4428,4871,5358,5894,6484,7132,7845,8630,9493,10442,11487,12635,13899,15289,16818,
    18500,20350,22385,24623,27086,29794,32767,
};
constexpr int adjustments[] = {-1,-1,-1,-1,2,4,6,8};

inline unsigned sampleCount(const uint8_t *header) {
  const unsigned count = header[4] | unsigned(header[5]) << 8;
  return header[2] <= 88 && header[3] == 0 && count >= 1 && count <= blockSamples ? count : 0;
}

inline unsigned encodedBytes(unsigned samples) {
  return headerBytes + samples / 2;
}

inline unsigned intactSamples(const uint8_t *header, size_t wireRemaining, size_t samplesRemaining) {
  if (wireRemaining < headerBytes) return 0;
  const unsigned count = sampleCount(header);
  return count && count <= samplesRemaining && encodedBytes(count) <= wireRemaining ? count : 0;
}

struct Prefix {
  size_t wireBytes;
  size_t samples;
  bool readable;
};

template <typename Read>
Prefix intactPrefix(size_t fileBytes, size_t sampleLimit, Read read) {
  Prefix result{0,0,true};
  while (fileBytes - result.wireBytes >= headerBytes) {
    uint8_t header[headerBytes];
    if (!read(result.wireBytes, header)) {
      result.readable = false;
      break;
    }
    const unsigned count = intactSamples(header, fileBytes-result.wireBytes, sampleLimit-result.samples);
    if (!count) break;
    result.wireBytes += encodedBytes(count);
    result.samples += count;
  }
  result.readable = result.readable && (!fileBytes || result.wireBytes);
  return result;
}

inline size_t encode(const int16_t *pcm, unsigned samples, uint8_t *output, int &index) {
  if (!samples || samples > blockSamples || index < 0 || index > 88) return 0;
  int predictor = pcm[0];
  output[0] = uint16_t(predictor) & 255;
  output[1] = uint16_t(predictor) >> 8;
  output[2] = index;
  output[3] = 0;
  output[4] = samples & 255;
  output[5] = samples >> 8;
  for (unsigned i = 1; i < samples; ++i) {
    int difference = int(pcm[i]) - predictor;
    unsigned code = 0;
    if (difference < 0) {
      code = 8;
      difference = -difference;
    }
    const int step = steps[index];
    int delta = step >> 3;
    if (difference >= step) {
      code |= 4;
      delta += step;
      difference -= step;
    }
    if (difference >= (step >> 1)) {
      code |= 2;
      delta += step >> 1;
      difference -= step >> 1;
    }
    if (difference >= (step >> 2)) {
      code |= 1;
      delta += step >> 2;
    }
    predictor += code & 8 ? -delta : delta;
    if (predictor > 32767) predictor = 32767;
    if (predictor < -32768) predictor = -32768;
    index += adjustments[code & 7];
    if (index < 0) index = 0;
    if (index > 88) index = 88;
    auto &byte = output[headerBytes + (i - 1) / 2];
    if (i & 1) byte = code << 4;
    else byte |= code;
  }
  return encodedBytes(samples);
}
}  // namespace ImaAdpcm
