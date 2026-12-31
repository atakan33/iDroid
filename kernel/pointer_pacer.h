// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include "hostlink.h"

namespace idroid::hostlink {

// The panel may report hundreds of absolute positions per refresh. A Mac
// hover wakes WindowServer and often two applications. Keep the newest
// position until the next refresh interval. All readers share this pacer
// under the input lock. Drag paths and trackpad acceleration need each
// sample. Deliver fast samples together to share a wake, preserving order and
// timestamps. Flush before any transition, scroll, other input or disconnect.
class PointerPacer {
 public:
  explicit PointerPacer(int hz) : native_(1'000'000 / (hz > 0 ? hz : 60)), period_(native_) {}

  struct Source {
    bool active = false;
    uint32_t buttons = 0, pad = 0, touch = 0;
  };

  uint64_t deadline(int fd) const {
    return count_ && samples_[0].source == fd ? next_ : 0;
  }

  template <class Emit>
  void flush(Emit emit) {
    if (count_) {
      deliver(emit);
      next_ += period_;
    }
  }

  template <class Emit>
  void submit(Source& source, const Input& in, uint64_t now, Emit emit, uint64_t tick = 0,
              uint32_t swaps = 0) {
    const bool pointer = in.kind == Input::kPointer;
    // IOKit combines all button masks, and direct touches can fall back to
    // the trackpad. Flush before a second input source changes that state
    // and bypass pacing until only one remains. Display-only clients don't count.
    const bool contact = in.kind == Input::kTrackpad || in.kind == Input::kTouch;
    if (!source.active && (pointer || contact)) {
      source.active = true;
      ++sources_;
    }
    if (in.kind == Input::kDisconnected && source.active) {
      source = {};
      --sources_;
    }
    const bool move = pointer && in.b == 1 && in.a == source.buttons;
    const bool hover = move && !source.buttons && !source.pad && !source.touch;
    if (pointer) source.buttons = in.a;
    if (contact && in.a < 2) {
      auto& down = in.kind == Input::kTrackpad ? source.pad : source.touch;
      if (in.b < 2) down |= 1u << in.a;
      else down &= ~(1u << in.a);
    }
    const bool pad = in.kind == Input::kTrackpad && in.a == 0 && in.b == 1 &&
                     !((source.pad | source.touch) & 2);
    if (sources_ > 1 || !(move || pad)) {
      flush(emit);
      next_ = 0;
      emit(in);
      return;
    }
    if (pad != pad_) {
      flush(emit);
      next_ = 0;
      pad_ = pad;
    }
    if (native_ < kFallbackPeriod)
      pace_desktop(now, tick, swaps, hover || (pad && !source.buttons && !source.touch));
    if (move && tick) align(now, tick);
    // A small margin absorbs wakeup jitter at the panel's own rate. Anchor
    // to the previous deadline so it doesn't shorten successive intervals.
    if (now + period_ / 8 < next_) {
      if (hover) count_ = 0;
      Input& saved = samples_[count_++];
      saved = in;
      if (!saved.time_ns) saved.time_ns = now * 1000;
      if (count_ == kCapacity) deliver(emit);
      return;
    }
    if (hover) count_ = 0;
    else deliver(emit);
    if (!next_ || now >= next_ + period_) next_ = now;
    next_ += period_;
    emit(in);
  }

 private:
  // Without a moving cursor layer WindowServer can redraw the desktop for
  // each wake (#5972). Only slow down after sustained motion with more than
  // 60 desktop swaps/s. Keep the lower rate while those redraws continue,
  // allowing a missed frame, and restore panel rate on the first cursor tick.
  static constexpr uint64_t kFallbackPeriod = 1'000'000 / 60;
  void pace_desktop(uint64_t now, uint64_t tick, uint32_t swaps, bool eligible) {
    constexpr uint64_t window = 50'000;  // three frames at 60 Hz
    if (!eligible || !next_ || now > next_ + kFallbackPeriod || tick >= since_) {
      since_ = now;
      baseline_ = swaps;
      if (period_ != native_) {
        period_ = native_;
        next_ = 0;
      }
    } else if (now - since_ >= window) {
      const uint64_t frames = swaps - baseline_;  // unsigned counter can wrap
      const uint64_t expected = (now - since_) / kFallbackPeriod;
      // One frame either way can be a boundary effect. Keep measuring
      // across that boundary so a sustained 75 Hz lead (or a 40 Hz
      // animation after the burst) accumulates instead of being lost.
      if (frames > expected + 1) period_ = kFallbackPeriod;
      else if (frames + 1 < expected) period_ = native_;
      else if (frames != expected) return;
      since_ = now;
      baseline_ = swaps;
    }
  }

  // WindowServer samples the pointer on its own beat. When a faster
  // stream is already being coalesced, aim halfway between samples.
  // At panel rate, intervene only after missed beats near a deadline.
  void align(uint64_t now, uint64_t tick) {
    const uint64_t gap = now - last_;
    if (!next_ || gap > period_ * 3 / 2) {
      aligned_ = false;
      misses_ = 0;
      previous_ = 0;
    } else if (!aligned_ && tick <= now && now - tick < period_) {
      if (gap < period_ * 2 / 3 && tick >= last_) {
        next_ = tick + period_ / 2;
        aligned_ = true;
      } else if (previous_ && tick > previous_ + period_ * 3 / 2 &&
                 now - tick >= period_ * 2 / 3 && ++misses_ >= 2) {
        next_ = tick + period_ + period_ / 6;
        aligned_ = true;
      }
    }
    last_ = now;
    previous_ = tick;
  }

  template <class Emit>
  void deliver(Emit emit) {
    for (unsigned i = 0; i < count_; ++i) emit(samples_[i]);
    count_ = 0;
  }

  static constexpr unsigned kCapacity = 8;
  uint64_t native_, period_, next_ = 0;
  uint64_t since_ = 0;
  uint32_t baseline_ = 0;
  uint64_t last_ = 0, previous_ = 0;
  unsigned misses_ = 0;
  bool aligned_ = false;
  unsigned sources_ = 0;
  bool pad_ = false;
  unsigned count_ = 0;
  Input samples_[kCapacity]{};
};

}  // namespace idroid::hostlink
