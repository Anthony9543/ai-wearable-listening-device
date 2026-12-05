#pragma once
#include <cstdint>

class SpeechScore {
 public:
  void sample(int16_t value) {
    const unsigned magnitude = value < 0 ? -int(value) : int(value);
    energy_ += magnitude;
    if (magnitude >= 192) {
      ++active_;
      const int sign = value < 0 ? -1 : 1;
      if (sign_ && sign != sign_) ++crossings_;
      sign_ = sign;
    }
    if (++samples_ != 320) return;
    const unsigned mean = energy_ / samples_;
    const bool candidate = mean >= 160 && mean > floor_ * 2 &&
                           active_ >= 36 && crossings_ >= 2 && crossings_ <= 96;
    if (candidate) ++speech_;
    else floor_ = (15 * floor_ + mean) / 16;
    ++frames_;
    samples_ = energy_ = active_ = crossings_ = 0;
    sign_ = 0;
  }

  unsigned percent() const { return frames_ ? 100 * speech_ / frames_ : 0; }
  static bool prioritize(unsigned score) { return score >= 5; }

 private:
  unsigned floor_ = 80, samples_ = 0, energy_ = 0, active_ = 0, crossings_ = 0;
  unsigned frames_ = 0, speech_ = 0;
  int sign_ = 0;
};
