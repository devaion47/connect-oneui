"""Ogg Vorbis 소리 앞에 무음을 넣는다. 소리는 다시 압축하지 않고, 아무것도 없다고 적힌 1바이트 조각만 끼운다."""
import struct


def _crc_table():
    table = []
    for r in range(256):
        r <<= 24
        for _ in range(8):
            r = (r << 1 ^ (0x04C11DB7 if r >> 31 else 0)) & 0xFFFFFFFF
        table.append(r)
    return table


CRC = _crc_table()


def checksum(page):
    c = 0
    for byte in page:
        c = c << 8 & 0xFFFFFFFF ^ CRC[c >> 24 ^ byte]
    return c


def pages(data):
    """(표시, 끝 위치, 스트림 번호, 조각 크기표, 내용)을 차례로 준다."""
    at = 0
    while at < len(data):
        if data[at:at + 5] != b"OggS\0":
            raise ValueError("Ogg 페이지가 아니다")
        end, serial = struct.unpack_from("<qI", data, at + 6)
        sizes = data[at + 27:at + 27 + data[at + 26]]
        body = at + 27 + len(sizes)
        page = bytearray(data[at:body + sum(sizes)])
        found = struct.unpack_from("<I", page, 22)[0]
        page[22:26] = bytes(4)
        if checksum(page) != found:
            raise ValueError("Ogg 페이지가 깨졌다")
        yield data[at + 5], end, serial, sizes, data[body:body + sum(sizes)]
        at = body + sum(sizes)


def lead(data, ms):
    """ms 이상의 무음을 앞에 넣은 파일. 짧은 블록으로 시작하는 1~2채널 파일만 받는다. 그래야 끼운 조각과 창 모양이 맞는다."""
    found = list(pages(data))
    head, setup = found[0][4], found[1][4]
    if head[:7] != b"\x01vorbis" or head[11] not in (1, 2) or len({p[2] for p in found}) != 1:
        raise ValueError("Vorbis 하나만 든 1~2채널 파일이 아니다")
    # 머리말의 끝: 모드의 개수(6비트, 1을 뺀 값)와 모드마다 긴 블록인지(1비트), 0(32비트), 매핑(8비트), 그 뒤에 1 하나
    bits = int.from_bytes(setup, "little")
    modes = bits >> bits.bit_length() - 1 - 82 - 6
    if modes & 63 != 1 or modes >> 6 & 0x1FFFFFFFF or (modes >> 47 & 0x1FFFFFFFF) != 1 or found[2][4][0] & 3:
        raise ValueError("짧은 블록으로 시작하는 파일이 아니다")
    rate, step = struct.unpack_from("<I", head, 12)[0], (1 << (head[28] & 15)) // 2
    count = -(-ms * rate // (1000 * step))
    out = []
    for i, (flag, end, serial, sizes, body) in enumerate(found):
        if i == 2:  # 소리의 첫 페이지. 0 하나는 짧은 블록이고 모든 채널이 비었다는 뜻이다
            sizes, body = b"\1" * count + sizes, bytes(count) + body
        if len(sizes) > 255:
            raise ValueError("페이지에 자리가 없다")
        end += count * step if i >= 2 and end >= 0 else 0
        page = bytearray(b"OggS\0" + bytes([flag]) + struct.pack("<qIIIB", end, serial, i, 0, len(sizes)) + sizes + body)
        page[22:26] = struct.pack("<I", checksum(page))
        out.append(page)
    return b"".join(out)
