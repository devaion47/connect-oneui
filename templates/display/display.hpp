// What the Screen color menu sets, the numbers that the display hardware gets for it, and the rule that a new color stays
// only after somebody has seen it and said so. No files, no clock and no hardware here, so tests/display_test.cpp checks it.
#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>

namespace npay::display {
using Byte = uint8_t;

constexpr Byte kNeutral = 50, kWarmest = 100;  // 0 is the coldest white, 50 leaves it alone, 100 is the warmest
constexpr int64_t kTrialMs = 10'000;

// The settings, in the file and in the messages exactly as they are here.
struct Settings {
    Byte warmth = kNeutral;
    Byte night = 0, nightWarmth = 75;             // another warmth at night
    std::array<Byte, 2> from{1260 >> 8, 1260 & 255}, until{420 >> 8, 420 & 255};  // minutes of the day, high byte first
    Byte ambient = 0;                             // follow the light of the room, which the color camera guesses
};
static_assert(sizeof(Settings) == 8);

inline int minutes(const std::array<Byte, 2>& time) { return time[0] << 8 | time[1]; }

inline bool valid(const Settings& s) {
    return s.warmth <= kWarmest && s.night <= 1 &&
           s.nightWarmth <= kWarmest && minutes(s.from) < 1440 && minutes(s.until) < 1440 && s.ambient <= 1;
}

// Whether both show the same colors, whatever the time and the light are.
inline bool sameColors(const Settings& a, const Settings& b) {
    return a.warmth == b.warmth && a.nightWarmth == b.nightWarmth;
}

// A night that ends at the minute it starts is no night.
inline bool isNight(const Settings& s, int minute) {
    const int from = minutes(s.from), until = minutes(s.until);
    return s.night && (from <= until ? minute >= from && minute < until : minute >= from || minute < until);
}

// How strong red, green and blue are. 1024 is full. The strongest one stays full, so white loses as little light as it can.
inline std::array<int, 3> gains(int warmth) {
    const double far = std::abs(warmth - kNeutral) / 50.;
    const auto less = [&](double most) { return int(std::lround(1024 * (1 - most * far))); };
    if (warmth >= kNeutral) return {1024, less(.13), less(.34)};
    return {less(.18), less(.08), 1024};
}

// How much warmer the screen gets in a light, from how much more red than blue a camera set to daylight sees in it. About 1
// is daylight, 1.6 a neutral white lamp, 3 a warm lamp. The screen goes only part of the way, as eyes do.
inline int shift(double redOverBlue) {
    return int(std::lround(std::clamp(19 * std::log2(std::max(redOverBlue, .01)), -8., 30.)));
}

// The picture of the camera, added up pixel by pixel. Dark and overexposed pixels say nothing about the light, and strong
// colors belong to things.
class Scene {
    double red = 0, blue = 0;
    long seen = 0, used = 0;

    static double linear(double v) { return std::pow(std::clamp(v, 0., 255.) / 255, 2.2); }

public:
    void add(int y, int u, int v) {
        ++seen;
        if (y < 40 || y > 235 || std::abs(u - 128) > 60 || std::abs(v - 128) > 60) return;
        red += linear(y + 1.402 * (v - 128));
        blue += linear(y + 1.772 * (u - 128));
        ++used;
    }

    // Nothing for a picture that is too dark to judge.
    double redOverBlue() const { return used * 10 > seen && blue > 0 ? red / blue : 0; }
};

// A color that makes the screen unreadable goes away by itself: nobody can confirm it.
class Choice {
    Settings kept, now;
    int64_t until = 0;  // when the trial ends, 0 without one
    enum class Look { real, day, night } look = Look::real;  // whose warmth a trial shows

public:
    explicit Choice(const Settings& saved) : kept(saved), now(saved) {}

    const Settings& settings() const { return now; }
    const Settings& saved() const { return kept; }
    int64_t left(int64_t time) const { return until > time ? until - time : 0; }
    bool trying() const { return until != 0; }

    int warmth(int minute, int ambient) const {
        const bool night = look == Look::real ? isNight(now, minute) : look == Look::night;
        return std::clamp((night ? now.nightWarmth : now.warmth) + (now.ambient ? ambient : 0), 0, int(kWarmest));
    }

    void tryOut(const Settings& s, int64_t time) {
        if (s.nightWarmth != now.nightWarmth) look = Look::night;
        else if (s.warmth != now.warmth) look = Look::day;
        now = s;
        until = time + kTrialMs;
    }

    // Only the colors that were kept before or are on the screen can be kept, or the original ones.
    bool mayKeep(const Settings& s) const {
        return sameColors(s, kept) || sameColors(s, Settings{}) || (trying() && sameColors(s, now));
    }

    void keep(const Settings& s) {
        kept = now = s;
        until = 0;
        look = Look::real;
    }

    void undo() { keep(kept); }

    // Whether a trial has just run out.
    bool expire(int64_t time) {
        if (!trying() || time < until) return false;
        undo();
        return true;
    }
};
}  // namespace npay::display
