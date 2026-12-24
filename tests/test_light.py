"""templates/light의 서비스 npay-light(설정 > LED 조명)의 호스트 테스트.

색과 시간의 계산은 light_test.cpp가 본다. 서비스는 고치지 않고 그대로 컴파일해, init처럼 소켓을 넘겨 띄우고 임시 폴더의 가짜 LED로
돌린다. 이 컴퓨터에 없는 것(Android의 속성, 부른 앱의 uid, SELinux 라벨)만 작은 대역으로 바꾼다. 같은 LED를 쓰는 npay-reader도
진짜를 함께 띄워 서로 끼어들지 않는지 본다. c++가 없으면 건너뛰고, 서비스를 띄우는 시험은 Windows에서도 건너뛴다.
"""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "scripts"), str(ROOT)]
import build_rom  # noqa: E402

LIGHT, READER = build_rom.TEMPLATES / "light", build_rom.TEMPLATES / "reader"
CXX = [shutil.which("c++"), "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
       "-fno-sanitize-recover=all", "-g"]
HOST = {
    # 두 서비스보다 먼저 읽힌다(-include). 경로를 NPAY_ROOT 폴더 안으로 돌리고, LED에 쓰는 일을 느리게 하고, LED를 잠그는 횟수를 센다.
    # LED에 쓰는 순간 그 곳의 red 파일을 아무도 잠그지 않았으면 서비스를 그 자리에서 죽인다
    "host.h": """#pragma once
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <fstream>
#include <map>
#include <regex>
#include <string>
#include <sys/file.h>
#include <sys/socket.h>
#include <sys/xattr.h>
#include <termios.h>
#include <thread>
#include <unistd.h>
#include <vector>
inline std::string at(const char* path) { return std::string(getenv("NPAY_ROOT")) + path; }
inline std::map<int, std::string> opened;
inline int openAt(const char* path, int flags, mode_t mode = 0) {
    const int fd = open(at(path).c_str(), flags, mode);
    opened[fd] = path;
    return fd;
}
inline FILE* fopenAt(const char* path, const char* mode) { return fopen(at(path).c_str(), mode); }
inline int renameAt(const char* from, const char* to) { return rename(at(from).c_str(), at(to).c_str()); }
inline void beforeWrite(int fd) {
    usleep(1000);
    if (opened[fd].find("/leds/") == std::string::npos) return;
    const int red = open(at(std::regex_replace(opened[fd], std::regex("/leds/[a-z]+"), "/leds/red").c_str()).c_str(), O_RDONLY);
    if (flock(red, LOCK_EX | LOCK_NB) == 0) { fputs("LED를 잠그지 않고 썼어요\\n", stderr); abort(); }
    close(red);
}
inline ssize_t slowWrite(int fd, const void* data, size_t size) { beforeWrite(fd); return write(fd, data, size); }
inline ssize_t slowWrite(int fd, const void* data, size_t size, off_t at) { beforeWrite(fd); return pwrite(fd, data, size, at); }
inline int flockAt(int fd, int how) { if (how & LOCK_EX) std::ofstream(at("/looks"), std::ios::app) << '.'; return flock(fd, how); }
inline ssize_t labelOf(int, const char*, char* out, size_t) { return ssize_t(strlen(strcpy(out, "u:object_r:npay_led:s0"))); }
#ifdef __APPLE__
struct ucred { pid_t pid; uid_t uid; gid_t gid; };
#define SO_PEERCRED 0
#define SOCK_CLOEXEC 0
#define accept4(fd, address, size, flags) accept(fd, address, size)
#endif
inline int peerOf(int, int, int, ucred* out, socklen_t*) { std::ifstream(at("/uid")) >> out->uid; return 0; }
#define open openAt
#define fopen fopenAt
#define rename renameAt
#define flock flockAt
#define write slowWrite
#define pwrite slowWrite
#define fgetxattr labelOf
#define getsockopt peerOf
""",
    "sys/system_properties.h": """#pragma once
#define PROP_VALUE_MAX 92
inline int __system_property_get(const char* name, char* value) {
    std::ifstream((at("/props/") + name).c_str()).getline(value, PROP_VALUE_MAX);
    return int(strlen(value));
}
""",
}
GET, TRY, SAVE, WATCH = 1, 2, 3, 4
OK, FAILED, INVALID = 0, 1, 6
ORANGE, BLUE = (255, 128, 0), (0, 64, 255)
STEADY, BREATHE, RAINBOW = 0, 1, 5
OFF = [(0, 0, 0), (0, 0, 0)]


def settings(on=1, effect=STEADY, speed=50, level=100, zones=3, when=0, msr=ORANGE, ic=BLUE, quiet=0, start=1380, end=420):
    return bytes([on, effect, speed, level, zones, when, *msr, *ic, quiet, *start.to_bytes(2, "big"), *end.to_bytes(2, "big")])


def led(rgb, level=1.0):
    """화면의 색이 LED에 나가는 값(max_brightness 255)."""
    return tuple(max(1, round(255 * (c / 255 * level) ** 2.2)) if c * level else 0 for c in rgb)


@unittest.skipUnless(CXX[0], "c++가 없어요")
class LightTest(unittest.TestCase):
    def test_settings_conditions_and_effects(self):
        """설정 확인, 켜는 때, 효과와 밝기의 계산(light.hpp)."""
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "light_test"
            build = subprocess.run([*CXX, str(ROOT / "tests" / "light_test.cpp"), "-o", str(binary)], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(binary)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


@unittest.skipIf(os.name == "nt" or not CXX[0], "c++와 유닉스 소켓이 있어야 해요")
class ServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tools = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tools.cleanup)
        cls.tools = Path(tools.name)
        for name, text in HOST.items():
            (cls.tools / name).parent.mkdir(exist_ok=True)
            (cls.tools / name).write_text(text)
        for name, sources in (("npay-light", [LIGHT / "service.cpp"]), ("npay-reader", [READER / "service.cpp", READER / "reader.cpp"])):
            build = subprocess.run([*CXX, "-I", str(cls.tools), "-include", "host.h", *map(str, sources), "-o", str(cls.tools / name)],
                                   capture_output=True, text=True)
            assert build.returncode == 0, build.stdout + build.stderr

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.file = self.root / "data/misc/npay-light/settings"
        self.file.parent.mkdir(parents=True)
        (self.root / "props").mkdir()
        self.uid(10123)
        self.leds = {"msr": [], "ic": []}
        for node in build_rom.LEDS:
            at = self.root / ("sys" + node["path"])
            at.mkdir(parents=True)
            (at / "brightness").write_text("0\n")
            (at / "max_brightness").write_text("255\n")
            self.leds[node["zone"]].append(at / "brightness")
        self.running = {}
        self.addCleanup(lambda: [self.stop(name, signal.SIGKILL) for name in list(self.running)])

    def uid(self, uid):
        (self.root / "uid").write_text(str(uid))

    def start(self, name="npay-light"):
        """init처럼 소켓을 만들어 번호를 넘긴다."""
        path = self.root / name
        path.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(str(path))
            self.running[name] = subprocess.Popen(
                [self.tools / name], pass_fds=[s.fileno()],
                env={**os.environ, f"ANDROID_SOCKET_{name.replace('-', '_')}": str(s.fileno()), "NPAY_ROOT": str(self.root), "TZ": "KST-9"})
        self.connect(name).close()

    def stop(self, name="npay-light", how=signal.SIGTERM):
        process = self.running.pop(name)
        process.send_signal(how)
        return process.wait(5)

    def connect(self, name="npay-light"):
        """listen하기 전이면 잠깐 기다린다."""
        for _ in range(500):
            self.assertIsNone(self.running[name].poll(), f"{name}이 스스로 끝났어요")
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(5)
            try:
                s.connect(str(self.root / name))
                return s
            except ConnectionRefusedError:
                s.close()
                time.sleep(.01)
        self.fail(f"{name}이 받지 않아요")

    def send(self, data, size=19, name="npay-light"):
        with self.connect(name) as s:
            s.sendall(data)
            answer = s.recv(size, socket.MSG_WAITALL)
        self.assertEqual((len(answer), answer[:1]), (size, b"\1"))
        return answer[1], answer[2:]

    def ask(self, op, body=bytes(17), status=OK):
        got, answer = self.send(bytes([1, op]) + body)
        self.assertEqual(got, status)
        return answer

    def app(self, zone, *rgb, status=OK):
        """다른 앱이 SDK로 LED를 켠다(npay-reader의 요청 5와 6)."""
        self.assertEqual(self.send(bytes([1, {"msr": 5, "ic": 6}[zone], *rgb]), 5, "npay-reader"), (status, bytes(3)))

    def seen(self, zone="msr"):
        return tuple(int(path.read_text().split()[0]) for path in self.leds[zone])

    def both(self):
        return [self.seen("msr"), self.seen("ic")]

    def until(self, check, seconds=3.0):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, self.both())
            time.sleep(.01)

    def test_first_start_and_save(self):
        self.start()
        first = self.ask(GET)
        self.assertEqual((first[:6], first[6:9], first[12:]), (bytes([0, 0, 50, 60, 7, 0]), first[9:12], bytes([0, 5, 100, 1, 164])))
        self.assertEqual((self.both(), self.file.exists()), (OFF, False))

        new = settings(level=50)
        self.assertEqual(self.ask(SAVE, new), new)
        self.assertEqual(self.both(), [led(ORANGE, .5), led(BLUE, .5)])
        self.assertEqual((self.file.read_bytes(), os.listdir(self.file.parent)), (new, ["settings"]))
        self.assertEqual(self.ask(GET), new)
        self.assertEqual(self.ask(WATCH), bytes([128, 64, 0, 0, 32, 128, *bytes(11)]))  # 감마를 걸기 전의 색

        # 같은 설정은 다시 쓰지 않고, 시험해 보는 것(try)도 적지 않는다
        before = self.file.stat()
        self.ask(SAVE, new)
        self.assertEqual(self.ask(TRY, settings(ic=ORANGE)), settings(ic=ORANGE))
        self.assertEqual(self.both(), [led(ORANGE)] * 2)
        self.assertEqual((self.file.stat().st_ino, self.file.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.ask(SAVE, settings(ic=ORANGE))  # 이미 켜 둔 것이어도 적는다
        self.assertEqual(self.file.read_bytes(), settings(ic=ORANGE))

        self.ask(SAVE, settings(on=0))
        self.assertEqual((self.both(), self.file.read_bytes()), (OFF, settings(on=0)))
        self.assertEqual(self.ask(WATCH), bytes(17))

    def test_wrong_requests_change_nothing(self):
        self.start()
        now = self.ask(SAVE, settings())
        wrong = [bytes([1, op]) + now for op in (0, GET, WATCH, 5, 255)] + [bytes([2, SAVE]) + settings(level=10)]
        wrong += [bytes([1, op]) + settings(**bad) for op in (TRY, SAVE) for bad in
                  ({"on": 2}, {"effect": 8}, {"speed": 101}, {"level": 0}, {"level": 101}, {"zones": 0}, {"zones": 4}, {"zones": 8},
                   {"when": 3}, {"quiet": 2}, {"start": 1440}, {"end": 65535})]
        for data in wrong:
            self.assertEqual(self.send(data), (INVALID, bytes(17)), data)
        for uid in (0, 1001, 9999, 20000, 99000, 1020000):
            self.uid(uid)
            self.assertEqual(self.send(bytes([1, TRY]) + settings(level=10)), (INVALID, bytes(17)), uid)
        for uid in (1000, 2000, 10000, 19999, 1010123):  # 1010123은 두 번째 사용자의 앱
            self.uid(uid)
            self.assertEqual(self.ask(GET), now)
        self.assertEqual((self.both(), self.file.read_bytes()), ([led(ORANGE), led(BLUE)], now))

    def test_starts_by_itself(self):
        """앱이 없어도 저장한 대로 켠다. 파일이 잘못이면 처음 값으로 시작한다."""
        self.file.write_bytes(settings(zones=1))
        self.start()
        self.until(lambda: self.both() == [led(ORANGE), (0, 0, 0)])
        self.stop()
        for bad in (b"", settings()[:16], settings() + b"\0", settings(zones=4)):
            self.file.write_bytes(bad)
            self.start()
            self.assertEqual((self.ask(GET)[:6], self.both()), (bytes([0, 0, 50, 60, 7, 0]), OFF))
            self.stop()

    def test_effect_moves_smoothly(self):
        self.start()
        self.ask(SAVE, settings(effect=RAINBOW, speed=100))
        looks, color, start = self.root / "looks", self.seen(), time.monotonic()
        size = looks.stat().st_size + 40  # 스무 장. 한 장에 두 곳을 본다
        self.until(lambda: looks.stat().st_size >= size, 9)  # 가만히 있을 때처럼 1초에 두 장이면 10초가 걸린다
        self.assertGreater(time.monotonic() - start, .9)  # 1초에 스무 장까지
        self.until(lambda: self.seen() != color)

        # 빠르기를 바꿔도 하던 데서 이어진다. 막대를 끄는 동안 불빛이 튀지 않는다
        self.ask(TRY, settings(effect=BREATHE, speed=100, msr=(255, 0, 0)))
        self.until(lambda: self.seen()[0] > 200)
        for speed in range(80, -1, -20):
            self.ask(TRY, settings(effect=BREATHE, speed=speed, msr=(255, 0, 0)))
            self.assertGreater(self.seen()[0], 60)

    def test_a_still_light_is_left_alone(self):
        """가만히 있으면 0.5초마다 보기만 하고, 꺼 두면 요청이 올 때까지 아무것도 하지 않는다."""
        self.start()
        for new, most in ((settings(), 6), (settings(on=0), 0)):  # 1.2초에 두세 번, 한 번에 두 곳
            self.ask(SAVE, new)
            looks = self.root / "looks"
            files = [path for zone in self.leds.values() for path in zone]
            before, written = looks.stat().st_size, [path.stat().st_mtime_ns for path in files]
            time.sleep(1.2)
            self.assertLessEqual(looks.stat().st_size - before, most)
            self.assertEqual([path.stat().st_mtime_ns for path in files], written)

    def test_screen_and_night(self):
        """조건은 0.5초 안에 따르고, 설정 화면이 보고 있는 동안(마지막 watch 뒤 2초까지)에는 보지 않는다."""
        screen, on = self.root / "props/debug.tracing.screen_state", [led(ORANGE), led(BLUE)]
        self.start()
        self.ask(SAVE, settings(when=1))
        self.assertEqual(self.both(), on)  # 속성이 아직 없으면 켜진 것으로 본다
        screen.write_text("1")
        self.until(lambda: self.both() == OFF, 1.5)
        screen.write_text("2")
        self.until(lambda: self.both() == on, 1.5)
        self.ask(SAVE, settings(when=2))
        self.assertEqual(self.both(), OFF)

        self.assertEqual(self.ask(WATCH)[:6], bytes([*ORANGE, *BLUE]))
        self.assertEqual(self.both(), on)
        start = time.monotonic()
        self.until(lambda: self.both() == OFF, 3.5)
        self.assertGreater(time.monotonic() - start, 1.8)

        now = datetime.now(timezone(timedelta(hours=9)))  # 서비스에 준 TZ
        minute = now.hour * 60 + now.minute
        self.ask(SAVE, settings(quiet=1, start=(minute - 60) % 1440, end=(minute + 60) % 1440))
        self.assertEqual(self.both(), OFF)
        self.ask(SAVE, settings(quiet=1, start=(minute + 60) % 1440, end=(minute - 60) % 1440))
        self.assertEqual(self.both(), on)

    def test_other_apps_come_first(self):
        self.start("npay-reader")
        self.start()
        for effect in (STEADY, BREATHE):
            self.ask(SAVE, settings(effect=effect, zones=7, msr=ORANGE, ic=ORANGE))
            self.app("msr", 0, 0, 255)
            time.sleep(.7)
            self.assertEqual(self.seen(), (0, 0, 255))
            answer = self.ask(WATCH)
            self.assertEqual((answer[:3], answer[6]), (bytes([0, 0, 255]), 1))  # LED에 나가는 색과, MSR을 다른 앱이 쓴다는 표시
            self.assertNotEqual(self.seen("ic"), (0, 0, 0))  # 다른 곳은 그대로 켜 둔다
            self.app("msr", *led(ORANGE))  # 그 앱이 내가 쓰던 색으로 바꿔도 계속 비켜 준다
            self.ask(TRY, settings(effect=effect, zones=7, msr=BLUE, ic=BLUE))
            self.assertEqual((self.seen(), self.ask(WATCH)[6]), (led(ORANGE), 1))
            self.app("msr", 0, 0, 0)
            self.until(lambda: self.seen() != (0, 0, 0), 1.5)
            self.assertEqual(self.ask(WATCH)[6], 0)

        # 지금 나가는 색과 똑같은 색을 시켜도 그 앱의 것이다
        self.ask(SAVE, settings())
        self.app("msr", *led(ORANGE))
        self.ask(TRY, settings(msr=BLUE))
        self.assertEqual((self.seen(), self.ask(WATCH)[6]), (led(ORANGE), 1))
        # 이 서비스가 죽었다 떠도 앱의 색은 그대로다
        self.app("msr", 0, 0, 255)
        self.stop(how=signal.SIGKILL)
        self.start()
        self.assertEqual((self.ask(WATCH)[6], self.seen()), (1, (0, 0, 255)))
        self.app("msr", 0, 0, 0)

        # 꺼 두면 건드리지 않는다. 다른 앱이 켜 둔 것은 끄지 않고, 켤 때도 그 앱이 먼저다
        self.app("ic", 0, 9, 0)
        self.ask(SAVE, settings(on=0))
        self.assertEqual(self.both(), [(0, 0, 0), (0, 9, 0)])
        self.app("msr", 1, 2, 3)
        self.stop()
        self.start()
        answer = self.ask(WATCH)
        self.assertEqual((self.both(), answer[6]), ([(1, 2, 3), (0, 9, 0)], 3))
        self.ask(SAVE, settings())
        self.assertEqual(self.both(), [(1, 2, 3), (0, 9, 0)])
        self.app("ic", 0, 0, 0)
        self.until(lambda: self.both() == [(1, 2, 3), led(BLUE)], 1.5)
        self.leds["ic"][2].with_name("max_brightness").unlink()
        self.app("ic", 4, 5, 6, status=FAILED)  # 하다 만 요청은 그 곳을 차지하지 않는다
        self.until(lambda: self.both() == [(1, 2, 3), led(BLUE)], 1.5)
        self.assertEqual(self.stop(), 0)
        self.assertEqual(self.both(), [(1, 2, 3), (0, 0, 0)])  # 끝날 때도 내가 켠 것만 끈다

    def test_the_two_services_do_not_mix_colors(self):
        """한쪽이 세 색을 다루는 동안 다른 쪽은 쓰지 않는다. 그래서 둘이 같은 때에 써도 세 값은 늘 한쪽의 색이다."""
        import fcntl  # Windows에는 없다
        self.start("npay-reader")
        self.start()
        self.ask(SAVE, settings(effect=RAINBOW, speed=100))
        with self.connect("npay-reader") as app:
            with open(self.leds["msr"][0]) as red:
                fcntl.flock(red, fcntl.LOCK_EX)
                before = self.seen()
                app.sendall(bytes([1, 5, 1, 2, 3]))
                time.sleep(.3)
                self.assertEqual(self.seen(), before)
            self.assertEqual(app.recv(5, socket.MSG_WAITALL), bytes([1, OK, 0, 0, 0]))
        for i in range(15):
            time.sleep(.007 * i)
            color = (100 + i, 50 + i, 200 - i)
            self.app("msr", *color)
            time.sleep(.06)
            self.assertEqual(self.seen(), color)
            self.app("msr", 0, 0, 0)

    def test_stop_and_crash(self):
        self.start()
        for new in (settings(), settings(effect=RAINBOW)):
            self.ask(SAVE, new)
            self.assertNotEqual(self.both(), OFF)
            self.assertEqual(self.stop(), 0)
            self.assertEqual(self.both(), OFF)
            self.start()
            self.until(lambda: self.both() != OFF, 1.5)
        self.stop(how=signal.SIGKILL)  # 갑자기 죽으면 불이 남는다. 다시 떠서 다른 앱의 것으로 보지 않는다
        self.assertNotEqual(self.both(), OFF)
        self.start()
        self.ask(TRY, settings())
        self.assertEqual((self.both(), self.ask(WATCH)[6]), ([led(ORANGE), led(BLUE)], 0))

        # 켜 보기만 하다(try) 죽었으면 파일에는 꺼 두었다고 적혀 있다. 다시 떠서 남은 불을 끈다
        self.ask(SAVE, settings(on=0))
        self.ask(TRY, settings())
        self.stop(how=signal.SIGKILL)
        self.assertNotEqual(self.both(), OFF)
        self.start()
        self.assertEqual((self.ask(WATCH), self.both()), (bytes(17), OFF))

    def test_slow_app_does_not_stop_the_light(self):
        self.start()
        self.ask(SAVE, settings(effect=RAINBOW, speed=100))
        with self.connect() as silent, self.connect() as half:
            half.sendall(b"\1\1")
            start = time.monotonic()
            self.ask(GET)
            self.assertLess(time.monotonic() - start, 1)
            before = self.seen()
            self.until(lambda: self.seen() != before, 1.5)
            for s in (silent, half):
                self.assertEqual(s.recv(19, socket.MSG_WAITALL), bytes([1, INVALID]) + bytes(17))
        for _ in range(3):
            self.connect().close()  # 답을 받지 않고 끊는다
        self.ask(GET)

    def test_failures_are_reported(self):
        self.start()
        now = settings()
        self.file.parent.rmdir()
        self.assertEqual(self.ask(SAVE, now, FAILED), now)  # 적을 수 없어도 켜는 것은 된다
        self.assertEqual(self.both(), [led(ORANGE), led(BLUE)])
        self.file.parent.mkdir()
        self.ask(SAVE, now)  # 적지 못한 것은 같은 설정이어도 다시 적는다
        self.assertEqual(self.file.read_bytes(), now)
        green = self.leds["ic"][1]
        for path in (green.with_name("max_brightness"), green):  # LED가 없는 단말
            self.stop()
            path.unlink()
            self.start()
            self.assertEqual(self.ask(GET), now)
            for op, body in ((WATCH, bytes(17)), (TRY, now), (SAVE, now)):
                self.ask(op, body, FAILED)
            self.assertEqual(self.seen(), led(ORANGE))  # 되는 곳은 켠다


class TemplateTest(unittest.TestCase):
    def test_start_order(self):
        """init은 rc 파일을 이름 순서로 읽어, on boot에 띄우면 npay-reader.rc가 LED 파일의 주인을 바꾸기 전이다."""
        rc = (LIGHT / "npay-light.rc").read_text(encoding="utf-8")
        self.assertIn("on property:init.svc.npay-reader=running\n    start npay-light\n", rc)
        self.assertEqual((rc.count("start npay-light"), "\non boot\n" in rc), (1, False))
        reader = build_rom.render("reader/npay-reader.rc.j2", leds=build_rom.LEDS)
        self.assertLess(reader.rindex("chmod 0640"), reader.index("    start npay-reader"))
        self.assertIn("on post-fs-data\n    mkdir /data/misc/npay-light 0700 system system\n    restorecon_recursive /data/misc/npay-light\n", rc)
        self.assertIn("service npay-light /system/bin/npay-light\n", rc)
        for line in ("disabled", "user system", "group system", "socket npay-light stream 0666 system shell"):
            self.assertIn(f"\n    {line}\n", rc)

    def test_policy(self):
        cil, contexts = ((LIGHT / name).read_text(encoding="utf-8") for name in ("npay-light.cil", "file_contexts"))
        # 이 프로젝트의 앱은 targetSdk가 35라 Android 17에서 priv_app이 아니라 priv_app_36이다. 둘을 묶은 이름으로 허용한다
        callers = [line for line in cil.splitlines() if "(unix_stream_socket (connectto))" in line]
        self.assertEqual(callers, [f"(allow {who} npay_light (unix_stream_socket (connectto)))" for who in ("priv_app_all", "shell")])
        self.assertIn("(typeattributeset mlstrustedsubject (npay_light))", cil)  # 앱에는 카테고리가 붙는다
        self.assertNotIn("typepermissive", cil)
        for path, label in (("/system/bin/npay-light", "npay_light_exec"), ("/dev/socket/npay-light", "npay_light_socket"),
                            ("/data/misc/npay-light(/.*)?", "npay_light_data")):
            self.assertRegex(contexts, rf"(?m)^{re.escape(path)} +u:object_r:{label}:s0$")
            self.assertIn(f"(type {label})", cil)
        # 두 서비스가 같은 LED를 잠근다
        reader = build_rom.render("reader/reader.cil.j2", leds=build_rom.LEDS)
        self.assertIn("(allow npay_reader npay_led (file (getattr open read write lock)))", reader)
        self.assertIn("(allow npay_light npay_led (file (open read write lock)))", cil)

    def test_sysconfig(self):
        """삼성의 PackageManager는 목록에 없는 시스템 앱을 읽지 않는다."""
        root = ET.fromstring((LIGHT / "npay-light-sysconfig.xml").read_bytes())
        self.assertEqual({(e.tag, e.get("package"), e.get("stopped")) for e in root},
                         {("allowed-system-preload", "kr.npay.connect.light", None), ("initial-package-state", "kr.npay.connect.light", "false")})


if __name__ == "__main__":
    unittest.main()
