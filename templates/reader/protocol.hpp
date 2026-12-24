#pragma once

#include <algorithm>
#include <array>
#include <cstdint>
#include <initializer_list>
#include <vector>

namespace npay {
using Byte = uint8_t;
using Bytes = std::vector<Byte>;
using Summary = std::array<Byte, 3>;
enum class Error : Byte { io = 1, protocol, identity, recovery, timeout, invalid, busy };
inline void check(bool ok, Error error = Error::protocol) { if (!ok) throw error; }

// Card payloads live only in pre-sized memory with deterministic erasure.
struct Scratch {
    std::array<Byte, 1024> data{};
    ~Scratch() {
        volatile Byte* p = data.data();
        for (size_t i = 0; i < data.size(); ++i) p[i] = 0;
    }
};

inline unsigned crc16(const Byte* p, size_t n) {
    unsigned crc = 0;
    for (size_t i = 0; i < n; ++i) {
        crc ^= unsigned(p[i]) << 8;
        for (int bit = 0; bit < 8; ++bit)
            crc = ((crc << 1) ^ ((crc & 0x8000) ? 0x8005 : 0)) & 0xffff;
    }
    return crc;
}

inline Bytes request(Byte seq, Byte cmd, Byte sub) {
    Bytes b{2, seq, 0x0b, 1, 0x0e, 1, cmd, 0, 1, sub};
    const unsigned crc = crc16(b.data() + 1, b.size() - 1);
    b.insert(b.end(), {Byte(crc >> 8), Byte(crc), 3});
    return b;
}

inline size_t payloadSize(const Byte* h, Byte command) {
    check(h[0] == 2 && h[2] == 0x0b && h[3] == 1 && h[4] == 0x0e &&
          h[5] == 1 && h[6] == command);
    return (size_t(h[7]) << 8) + h[8];
}

inline void frame(const Byte* b, size_t n, Byte cmd) {
    check(n >= 12 && n == 12 + payloadSize(b, cmd) && b[n-1] == 3);
    check(crc16(b+1, n-4) == unsigned(b[n-3]) * 256 + b[n-2]);
}

inline unsigned bcd(Byte b) {
    check((b >> 4) <= 9 && (b & 15) <= 9);
    return (b >> 4) * 10 + (b & 15);
}

// Reader firmware per card network (VAN). The stock factory app flashes one of these to the MCU
// (NaverFactory assets IFM_UPDATE_KIS/KICC/NICE/SMT/AOP.bin) and the stock payment app reads all
// five with the same FD33 layout. A reply carries the index here plus one as the model code.
inline constexpr const char* kModels[]{"NC1-KIS", "NC1-KIC", "NC1-NIC", "NC1-SMT", "NC1-AOP"};

struct Identity { Byte model; unsigned build; };

// FD33 reply after the optional ACK: 02 FD <BCD length 0026> 00 33 <24 ASCII> <XOR>.
// The MCU builds the text as "NC1-KIS-MP25" revision(4) version prefix(2) build(4) suffix(2); the stock
// parser reads the model at 6..12 and the version at 22..27. The prefix differs by network: KIS units
// sent "P1", a KICC unit sent "XR" ("NC1-KIC-MP250001XR001204"). Returns the model code (1..5) and build.
inline Identity identity(const Byte* b, size_t n) {
    check(n == 31 && b[0] == 2 && b[1] == 0xfd && bcd(b[2]) * 100 + bcd(b[3]) == n - 5 &&
          b[4] == 0 && b[5] == 0x33, Error::identity);
    Byte checksum = 0;
    for (size_t i = 0; i < n; ++i) checksum ^= b[i];
    unsigned build = 0;
    for (size_t i = 6; i < n - 1; ++i) {
        const Byte c = b[i];
        check((c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '-', Error::identity);
        if (i >= 24 && i < 28) {
            check(c <= '9', Error::identity);
            build = build * 10 + (c - '0');
        }
    }
    // Seen on real units: KIS P10006 and P10010, KICC XR0012. Like the stock payment app, any build of
    // the five models is accepted; the prefix is only checked to be two letters or digits (above).
    check(checksum == 0 && b[13] == '-' && b[22] != '-' && b[23] != '-', Error::identity);
    for (Byte i = 0; i < 5; ++i) {
        if (std::equal(b + 6, b + 13, kModels[i])) return {Byte(i + 1), build};
    }
    throw Error::identity;
}

inline void atr(const Byte* p, size_t n) {
    check(n >= 2 && n <= 33 && (p[0] == 0x3b || p[0] == 0x3f));
    size_t i = 2;
    unsigned flags = p[1] >> 4;
    bool tck = false;
    while (true) {
        for (unsigned mask : {1u, 2u, 4u}) if (flags & mask) ++i;
        check(i <= n);
        if (!(flags & 8)) break;
        check(i < n);
        Byte td = p[i++];
        tck |= (td & 15) != 0;
        flags = td >> 4;
    }
    check(i + (p[1] & 15) + unsigned(tck) == n);
    if (tck) {
        Byte x = 0;
        for (size_t j = 1; j < n; ++j) x ^= p[j];
        check(x == 0);
    }
}

inline Summary tracks(const Byte* p, size_t n) {
    Summary sizes{};
    unsigned seen = 0;
    for (size_t i = 0; i < n;) {
        check(n - i >= 2 && p[i] >= 0x41 && p[i] <= 0x43);
        unsigned k = p[i++] - 0x41;
        check(!(seen & (1u << k)));
        seen |= 1u << k;
        sizes[k] = p[i++];
        check(sizes[k] <= n - i);
        i += sizes[k];
    }
    return sizes;
}
} // namespace npay
