// Finds a double tap in the events of the touch panel (multi-touch protocol B). Host test: tests/tap_test.cpp.
#pragma once
#include <array>
#include <cstdint>
#include <cstdlib>
#include <optional>

namespace npay::tap {
// The numbers of <linux/input-event-codes.h>, which a Mac or Windows PC does not have.
enum : int { kSyn = 0, kAbs = 3, kReport = 0, kDropped = 3, kSlot = 0x2f, kX = 0x35, kY = 0x36, kId = 0x39 };

// Times in ms and distances in pixels of the 800 x 1280 panel. A cloth or a sleeve moves, rests or touches at several places.
constexpr int64_t kLongest = 400, kGapMin = 40, kGapMax = 500;
constexpr int kMove = 40, kNear = 120;

struct Finger {
    int id = -1, x = 0, y = 0;  // id: -1 while nothing touches
};

class DoubleTap {
    struct Tap {
        int64_t down, up;
        int x, y;
    };
    std::array<Finger, 10> fingers{};
    size_t slot = 0;
    bool touched = false, spoiled = false;
    Tap now{};
    std::optional<Tap> first;

    static bool near(const Tap& a, int x, int y, int by) { return std::abs(a.x - x) <= by && std::abs(a.y - y) <= by; }

    bool report(int64_t time) {
        const Finger* finger = nullptr;
        int count = 0;
        for (const Finger& f : fingers) if (f.id >= 0) finger = &f, ++count;
        if (count > 0) {
            if (!touched) now = {time, time, finger->x, finger->y}, spoiled = false;
            spoiled |= count > 1 || !near(now, finger->x, finger->y, kMove);
            touched = true;
            return false;
        }
        if (!touched) return false;
        touched = false;
        now.up = time;
        if (spoiled || now.up - now.down > kLongest) {
            first.reset();
            return false;
        }
        const int64_t gap = first ? now.down - first->up : -1;
        if (gap >= kGapMin && gap <= kGapMax && near(*first, now.x, now.y, kNear)) {
            first.reset();
            return true;
        }
        first = now;
        return false;
    }

public:
    // The kernel leaves out values that did not change, so the search starts from what the panel says now.
    // A finger that is already there does not count as a tap.
    void start(const std::array<Finger, 10>& state, int current) {
        *this = {};
        fingers = state;
        if (current >= 0 && size_t(current) < fingers.size()) slot = size_t(current);
        for (const Finger& f : fingers) touched |= f.id >= 0;
        spoiled = touched;
    }

    // True when this event ends a double tap.
    bool feed(int type, int code, int value, int64_t time) {
        if (type == kSyn && code == kReport) return report(time);
        if (type != kAbs) return false;
        if (code == kSlot) slot = size_t(value);
        if (slot >= fingers.size()) return false;
        Finger& f = fingers[slot];
        if (code == kId) f.id = value;
        if (code == kX) f.x = value;
        if (code == kY) f.y = value;
        return false;
    }
};
}  // namespace npay::tap
