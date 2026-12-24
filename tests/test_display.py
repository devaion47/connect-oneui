"""templates/display(설정의 화면 색)의 호스트 테스트: 계산과 확인 규칙, 앱과 서비스가 나눠 가진 숫자, 문구, 보낼 것을 차례로 보내는 일꾼."""
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_ota_device import jdk  # noqa: E402

DISPLAY = ROOT / "templates" / "display"
APP = DISPLAY / "app"
JAVA = APP / "java/kr/npay/connect/display"
A = "{http://schemas.android.com/apk/res/android}"

DAEMON = """package kr.npay.connect.display;
/** 서비스의 대역. 첫 요청과 60을 고른 요청은 되지 않는다. */
final class Daemon {
    static final int GET = 1, TRY = 2, KEEP = 3, UNDO = 4;
    static int calls;
    static State call(int op, byte[] settings) throws java.io.IOException {
        State s = State.read(java.util.Arrays.copyOf(settings, State.SIZE + State.MORE), 0);
        int warmth = op == GET ? 0 : s.warmth;
        try { Thread.sleep(50); } catch (InterruptedException e) { }
        System.out.println("call " + op + " " + warmth);
        if (calls++ == 0 || warmth == 60) throw new java.io.IOException();
        s.warmth = warmth;
        s.seconds = op == TRY ? 10 : 0;
        return s;
    }
}"""
DRIVE = """package kr.npay.connect.display;
public class Drive {
    static State warmth(int w) { State s = new State(); s.warmth = w; return s; }
    public static void main(String[] a) throws Exception {
        State s = new State();
        s.warmth = 100; s.night = true; s.nightWarmth = 33; s.from = 1439; s.until = 255; s.ambient = true;
        byte[] sent = java.util.Arrays.copyOf(s.bytes(), State.SIZE + State.MORE);
        sent[8] = 7; sent[9] = 2; sent[10] = (byte) 130;
        State got = State.read(sent, 0);
        if (!java.util.Arrays.equals(got.bytes(), s.bytes()) || got.from != 1439 || got.until != 255 || got.seconds != 7 || got.room != 2 || got.shift != 30
                || s.isOriginal() || !new State().isOriginal()) throw new Error("bytes");
        java.util.concurrent.ExecutorService main = java.util.concurrent.Executors.newSingleThreadExecutor();
        Worker w = new Worker(new Worker.Listener() {
            public void state(State s) { System.out.println("state " + s.warmth + " " + s.seconds); }
            public void problem(boolean now) { if (now) System.out.println("problem"); }
        }, main);
        w.start();
        Thread.sleep(1300);
        for (int i = 0; i <= 20; i++) w.put(Daemon.TRY, warmth(70 + i));  // 막대를 끄는 동안
        Thread.sleep(300);
        w.put(Daemon.TRY, warmth(60));
        Thread.sleep(1300);
        w.put(Daemon.KEEP, warmth(80));
        w.stop();
        w.close();  // 화면이 바로 닫혀도 마지막 것은 간다
        Thread.sleep(300);
        main.shutdown();
    }
}"""


class DisplayTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("c++"), "c++가 없다")
    def test_numbers_for_the_hardware(self):
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "display_test"
            subprocess.run(["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-fno-sanitize-recover=all", ROOT / "tests/display_test.cpp", "-o", program], check=True)
            subprocess.run([program], check=True)

    def test_worker(self):
        javac, java = jdk("javac"), jdk("java")
        if not javac or not java:
            self.skipTest("JDK가 없다")
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in (("Daemon", DAEMON), ("Drive", DRIVE)):
                (Path(tmp) / f"{name}.java").write_text(text, encoding="utf-8")
            subprocess.run([javac, "-encoding", "UTF-8", "-d", tmp, JAVA / "State.java", JAVA / "Worker.java",
                            *(f"{tmp}/{name}.java" for name in ("Daemon", "Drive"))], check=True)
            said = subprocess.run([java, "-cp", tmp, "kr.npay.connect.display.Drive"], check=True, capture_output=True, text=True, timeout=30).stdout.split("\n")[:-1]
        self.assertEqual(said[:4], ["call 1 0", "problem", "call 1 0", "state 0 0"])
        self.assertEqual(said[-8:-6], ["call 2 90", "state 90 10"])
        self.assertLessEqual(len(said), 13)  # 밀린 것은 마지막 하나로 합친다
        self.assertEqual(said[-6:], ["call 2 60", "problem", "call 1 0", "state 0 0", "call 3 80", "state 80 0"])  # 되지 않은 것은 다시 보내지 않는다

    def test_app_and_service_agree(self):
        service, daemon = (DISPLAY / "service.cpp").read_text(encoding="utf-8"), (JAVA / "Daemon.java").read_text(encoding="utf-8")
        self.assertIn("get = 1, tryOut, keep, undo", service)
        self.assertIn("GET = 1, TRY = 2, KEEP = 3, UNDO = 4", daemon)
        self.assertIn('"npay-display"', daemon)
        self.assertIn("socket npay-display stream", (DISPLAY / "npay-display.rc").read_text())
        self.assertIn("kNeutral = 50, kWarmest = 100;", (DISPLAY / "display.hpp").read_text())
        state, header = (JAVA / "State.java").read_text(encoding="utf-8"), (DISPLAY / "display.hpp").read_text()
        self.assertIn("NEUTRAL = 50, SIZE = 8, MORE = 3;", state)
        self.assertIn("sizeof(Settings) == 8", header)
        self.assertIn("sizeof(Settings) + 3>", service)
        self.assertIn("int warmth = NEUTRAL, nightWarmth = 75, from = 21 * 60, until = 7 * 60;", state)
        for text in ("nightWarmth = 75;", "from{1260 >> 8, 1260 & 255}, until{420 >> 8, 420 & 255}"):
            self.assertIn(text, header)
        self.assertIn("unknown, looking, known, failed", service)
        self.assertIn("UNKNOWN = 0, LOOKING = 1, KNOWN = 2, FAILED = 3;", state)
        bars = {node.get(A + "id"): node.get(A + "max") for node in ET.parse(APP / "res/layout/display.xml").getroot().iter("SeekBar")}
        self.assertEqual(bars, {"@+id/warmth": "100", "@+id/night_warmth": "100"})

    def test_blending_does_not_overflow(self):
        """vendor 라이브러리는 프레임 수와 레지스터 값(13비트까지)을 32비트로 곱한다. 2026-12-24에 0x7fffffff를 줘서 화면이 검어졌다."""
        service = (DISPLAY / "service.cpp").read_text(encoding="utf-8")
        for frames in re.search(r"kFrames = (\d+), kSlowFrames = (\d+);", service).groups():
            self.assertTrue(0 < int(frames) * 8192 < 1 << 31)
        calls = re.findall(r"call\((kSet\w+), \{(.*?)\}\)", service)
        self.assertEqual([name for name, _ in calls], ["kSetMode", "kSetRgbGain"])
        self.assertTrue(all(values.endswith(", frames") for _, values in calls))

    def test_no_picture_leaves_the_camera(self):
        camera = re.sub(r'//.*|"[^"\n]*"', "", (DISPLAY / "camera.cpp").read_text(encoding="utf-8"))
        self.assertNotRegex(camera, r"\b(fopen|open|write|socket|send|ofstream)\s*\(")

    def test_policy_does_not_need_the_vendor(self):
        """vendor의 정책에 있는 이름이 optional 밖에 있으면 init이 정책을 만들지 못한다."""
        lines = (DISPLAY / "npay-display.cil").read_text().splitlines()
        self.assertEqual([line for line in lines if "hal_mtk" in line and not line.startswith(";")],
                         ["(optional npay_display_pq (typeattributeset hal_mtk_pq_client (npay_display)))"])

    def test_menu_and_texts(self):
        root = ET.parse(APP / "AndroidManifest.xml").getroot()
        self.assertEqual(root.findall("uses-permission"), [])
        self.assertIn("com.android.settings.category.ia.display", [m.get(A + "value") for m in root.iter("meta-data")])
        ko, en = ([s.get("name") for s in ET.parse(APP / f"res/{folder}/strings.xml").getroot()] for folder in ("values-ko", "values"))
        self.assertEqual(ko, en)
        used = set(re.findall(r"(?:@string/|R\.string\.)(\w+)", "".join(p.read_text(encoding="utf-8") for p in (
            APP / "AndroidManifest.xml", APP / "res/layout/display.xml", JAVA / "Screen.java"))))
        self.assertEqual(used, set(ko) - {"left"})


if __name__ == "__main__":
    unittest.main()
