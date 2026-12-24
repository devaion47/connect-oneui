#include "../templates/reader/protocol.hpp"
#include <cassert>
#include <cstring>

using namespace npay;

template<class F> void reject(F run) {
    try { run(); } catch (Error) { return; }
    assert(false && "invalid input accepted");
}

int main() {
    const Byte digits[] = "123456789";
    assert(crc16(digits, 9) == 0xfee8); // CRC-16/UMTS check value
    Bytes req = request(5, 0xe6, 1);
    frame(req.data(), req.size(), 0xe6);
    reject([&]{ frame(req.data(), req.size(), 0xe9); });
    req[9] ^= 1;
    reject([&]{ frame(req.data(), req.size(), 0xe6); });
    req[8] = 0xff;
    reject([&]{ frame(req.data(), req.size(), 0xe6); });

    // Layout of a real FD33 reply; the revision and suffix fields are placeholders.
    const auto reply = [](const char* text) {
        std::array<Byte, 31> id{2, 0xfd, 0, 0x26, 0, 0x33};
        memcpy(id.data()+6, text, 24);
        for (size_t i = 0; i < id.size()-1; ++i) id.back() ^= id[i];
        return id;
    };
    auto id = reply("NC1-KIS-MP250001P1001002");
    assert(identity(id.data(), id.size()).model == 1 && identity(id.data(), id.size()).build == 10);
    assert(id.back() == 0xfe);
    // Every network's firmware from the stock factory app, with any P1 build.
    // KICC reply captured from a real unit (2026-12-14): version prefix XR instead of P1.
    id = reply("NC1-KIC-MP250001XR001204");
    assert(id.back() == 0x81);
    assert(identity(id.data(), id.size()).model == 2 && identity(id.data(), id.size()).build == 12);
    const char* models[]{"NC1-KIS-MP250001P1001102", "NC1-KIC-MP250001P1001002", "NC1-NIC-MP250001A9000302",
                         "NC1-SMT-MP250001P1123402", "NC1-AOP-MP250001ZZ000002"};
    const unsigned builds[]{11, 10, 3, 1234, 0};
    for (Byte i = 0; i < 5; ++i) {
        id = reply(models[i]);
        assert(identity(id.data(), id.size()).model == i + 1 && identity(id.data(), id.size()).build == builds[i]);
    }
    id = reply("NC1-KIS-MP250001P1000602");
    assert(identity(id.data(), id.size()).build == 6);
    reject([&]{ identity(id.data(), id.size()-1); });
    id[10] ^= 1; // Corrupted byte without a matching checksum.
    reject([&]{ identity(id.data(), id.size()); });
    for (const char* other : {"NC1-XYZ-MP250001P1001002", "NC1-KIS-MP250001P-001002",
                              "NC2-KIS-MP250001P1001002", "NC1-KIS-MP250001P100A002",
                              "NC1-KIS MP250001P1001002", "NC1-KISCMP250001P1001002"}) {
        id = reply(other);
        reject([&]{ identity(id.data(), id.size()); });
    }
    id = reply("NC1-KIS-MP250001P1001002");
    id[4] = 0x33; id[5] = 0; // Same checksum, command byte in the wrong place.
    reject([&]{ identity(id.data(), id.size()); });
    reject([]{ bcd(0xfa); });

    const Byte t0[]{0x3b, 0x02, 0, 0}, t1[]{0x3f, 0x80, 0x01, 0x81};
    atr(t0, sizeof(t0));
    atr(t1, sizeof(t1));
    reject([&]{ atr(t0, 3); });
    reject([&]{ atr(t1, 3); });
    const Byte bad[]{0x3b, 0x80, 0x01, 0};
    reject([&]{ atr(bad, 4); });
    const Byte tlv[]{0x42, 2, 0, 0, 0x43, 1, 0};
    assert(tracks(tlv, 0) == Summary{});
    assert((tracks(tlv, sizeof(tlv)) == Summary{0, 2, 1}));
    reject([&]{ tracks(tlv, sizeof(tlv)-1); });
    const Byte duplicate[]{0x41, 0, 0x41, 0};
    reject([&]{ tracks(duplicate, 4); });
}
