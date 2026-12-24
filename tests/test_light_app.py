"""templates/light/app(LED 조명 앱)의 호스트 테스트: 설정 17바이트, 서비스와 주고받는 말, 화면과 일꾼 스레드, 타일, 매니페스트와 문구.

앱의 Settings, Daemon, Worker, LightActivity, LightTile을 그대로 컴파일하고 Android 클래스와 Screen만 작은 대역으로 바꾼다. npay-light의
자리에는 설계와 같은 말을 하는 파이썬 서버를 둔다. 화면의 모습은 여기서 보지 않는다. JDK가 없으면 Java를 쓰는 시험은 건너뛴다.
"""
from pathlib import Path
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_ota_device import jdk  # noqa: E402

LIGHT = ROOT / "templates" / "light"
APP = LIGHT / "app"
A = "{http://schemas.android.com/apk/res/android}"
GET, TRY, SAVE, WATCH = 1, 2, 3, 4
WARM = (255, 180, 107)
FIRST = bytes([0, 0, 50, 60, 7, 0, *WARM, *WARM, 0, *(1380).to_bytes(2, "big"), *(420).to_bytes(2, "big")])  # 서비스의 처음 값
LAYOUTS = {path: ET.parse(path).getroot() for path in sorted((APP / "res").glob("layout*/*.xml"))}
IDS = sorted({node.get(A + "id").removeprefix("@+id/") for root in LAYOUTS.values() for node in root.iter() if node.get(A + "id")})

STUBS = {
    "android/net/LocalSocketAddress.java": """package android.net;
public class LocalSocketAddress {
    public enum Namespace { ABSTRACT, RESERVED, FILESYSTEM }
    final String name;
    public LocalSocketAddress(String name, Namespace space) { this.name = space + ":" + name; }
}""",
    "android/net/LocalSocket.java": """package android.net;
import java.io.*;
public class LocalSocket implements Closeable {
    private final java.net.Socket real = new java.net.Socket();
    public void connect(LocalSocketAddress to) throws IOException {
        if (!to.name.equals("RESERVED:npay-light")) throw new IOException(to.name);
        real.connect(new java.net.InetSocketAddress("127.0.0.1", Integer.getInteger("port")));
    }
    public void setSoTimeout(int ms) throws IOException { real.setSoTimeout(ms); }
    public OutputStream getOutputStream() throws IOException { return real.getOutputStream(); }
    public InputStream getInputStream() throws IOException { return real.getInputStream(); }
    public void close() throws IOException { real.close(); }
}""",
    "android/app/Activity.java": """package android.app;
import android.view.*;
import java.util.concurrent.*;
/** 창이 없는 대역. 주 스레드는 한 줄짜리 실행기다. */
public class Activity {
    public static final ExecutorService MAIN = Executors.newSingleThreadExecutor();
    protected void onCreate(android.os.Bundle saved) { }
    protected void onStart() { }
    protected void onStop() { }
    protected void onDestroy() { }
    public void onWindowFocusChanged(boolean focused) { }
    public void setContentView(int id) { }
    public View findViewById(int id) { return new View(id); }
    public boolean isInMultiWindowMode() { return false; }
    public WindowManager getWindowManager() { return new WindowManager(); }
    public void runOnUiThread(Runnable work) { MAIN.execute(work); }
    public void finish() { }
}""",
    "android/graphics/Insets.java": "package android.graphics; public class Insets { public final int left = 1, top = 2, right = 3, bottom = 4; }",
    "android/os/Bundle.java": "package android.os; public class Bundle { }",
    "android/view/View.java": """package android.view;
public class View {
    public static final int VISIBLE = 0, GONE = 8;
    public interface OnClickListener { void onClick(View view); }
    public interface OnApplyWindowInsetsListener { WindowInsets onApplyWindowInsets(View view, WindowInsets insets); }
    private final int id;
    public View(int id) { this.id = id; }
    public void setOnClickListener(OnClickListener listener) { }
    public void setOnApplyWindowInsetsListener(OnApplyWindowInsetsListener listener) { listener.onApplyWindowInsets(this, WindowInsets.CONSUMED); }
    public void setPadding(int left, int top, int right, int bottom) { System.out.println("padding " + id + " " + left + " " + top + " " + right + " " + bottom); }
    public void setVisibility(int visibility) { }
}""",
    "android/view/WindowInsets.java": """package android.view;
public class WindowInsets {
    public static final WindowInsets CONSUMED = new WindowInsets();
    public android.graphics.Insets getInsets(int types) { return new android.graphics.Insets(); }
    public static class Type { public static int systemBars() { return 1; } public static int displayCutout() { return 2; } }
}""",
    "android/view/WindowManager.java": """package android.view;
public class WindowManager {
    public WindowManager getCurrentWindowMetrics() { return this; }
    public WindowManager getMaximumWindowMetrics() { return this; }
    public WindowManager getBounds() { return this; }
    public int width() { return 800; }
}""",
    "android/service/quicksettings/Tile.java": """package android.service.quicksettings;
public class Tile {
    public static final int STATE_UNAVAILABLE = 0, STATE_INACTIVE = 1, STATE_ACTIVE = 2;
    private int state;
    public void setState(int state) { this.state = state; }
    public void updateTile() { System.out.println("tile " + state); }
}""",
    "android/service/quicksettings/TileService.java": """package android.service.quicksettings;
public class TileService {
    private final Tile tile = new Tile();
    public Tile getQsTile() { return tile; }
    public void onStartListening() { }
    public void onClick() { }
    public void onDestroy() { }
}""",
    "kr/npay/connect/light/R.java": """package kr.npay.connect.light;
class R {
    static class layout { static final int light = 0; }
    static class string { static final int failed = 0, no_answer = 1; }
    static class id { static final int %s; }
}""" % ", ".join(f"{name} = {i}" for i, name in enumerate(IDS)),
    "kr/npay/connect/light/Screen.java": """package kr.npay.connect.light;
final class Screen {
    interface Out { void put(Settings s, boolean done); }
    static Out out;
    Screen(android.view.View root, Out out) { Screen.out = out; }
    void show(Settings s) { System.out.println("settings " + Drive.hex(s.bytes())); }
    void light(byte[] now) { System.out.println("light " + Drive.hex(now)); }
    void problem(int reason) { System.out.println("problem " + (reason == R.string.failed ? "failed" : "no_answer")); }
}""",
    "kr/npay/connect/light/Drive.java": """package kr.npay.connect.light;
import android.app.Activity;
/** 한 줄에 하나씩 시킨다. 화면과 타일에 보일 것은 그때그때 한 줄로 나온다. */
public class Drive {
    private static LightActivity activity;

    private static byte[] bytes(String hex) { return new java.math.BigInteger("01" + hex, 16).toByteArray(); }
    private static Settings settings(String hex) { return Settings.read(java.util.Arrays.copyOfRange(bytes(hex), 1, 1 + Settings.SIZE)); }
    static String hex(byte[] b) { StringBuilder s = new StringBuilder(); for (byte v : b) s.append(String.format("%02x", v)); return s.toString(); }

    public static void main(String[] a) {
        LightTile tile = new LightTile();
        java.util.Scanner in = new java.util.Scanner(System.in);
        while (in.hasNextLine()) {
            String[] w = in.nextLine().split(" ");
            Settings s = w.length > 1 ? settings(w[1]) : null;
            switch (w[0]) {
                case "read": System.out.println(String.join(" ", "" + s.on, "" + s.effect, "" + s.speed, "" + s.level, "" + s.zones, "" + s.when,
                    String.format("%06x %06x", s.color[0], s.color[1]), "" + s.quiet, "" + s.from, "" + s.until, hex(s.bytes()))); break;
                case "uses": System.out.println(s.usesColor() + " " + s.keepsColor() + " " + s.usesSpeed() + " " + Settings.needsBoth(s.effect) + " " + s.isBoth() + " " + s.isSame()); break;
                case "paint": s.paint(Integer.parseInt(w[2]), Integer.parseInt(w[3], 16)); System.out.println(hex(s.bytes())); break;
                case "place": s.place(Integer.parseInt(w[2]), Integer.parseInt(w[3])); System.out.println(hex(s.bytes())); break;
                case "listen": tile.onStartListening(); break;
                case "click": tile.onClick(); break;
                default: Activity.MAIN.execute(() -> screen(w[0], s));
            }
        }
        Activity.MAIN.execute(() -> { if (activity != null) activity.onDestroy(); });
        Activity.MAIN.shutdown();
        tile.onDestroy();
    }

    private static void screen(String what, Settings s) {
        switch (what) {
            case "open": activity = new LightActivity(); activity.onCreate(null); activity.onStart(); break;
            case "stop": activity.onStop(); break;
            case "start": activity.onStart(); break;
            case "focus": activity.onWindowFocusChanged(true); break;
            case "try": Screen.out.put(s, false); break;
            case "save": Screen.out.put(s, true); break;
            case "busy": Screen.out.put(s, true); java.util.concurrent.locks.LockSupport.parkNanos(600_000_000); break;  // 고른 뒤에 화면을 그리느라 바쁘다
        }
    }
}""",
}


def source(name):
    return (APP / f"java/kr/npay/connect/light/{name}.java").read_text(encoding="utf-8")


def changed(**values):
    """처음 값에서 자리 몇 개만 바꾼 17바이트. b3=100이면 셋째 자리가 100이다."""
    data = bytearray(FIRST)
    for name, value in values.items():
        data[int(name[1:])] = value
    return bytes(data)


class Service(socketserver.TCPServer):
    """npay-light의 대역. 진짜처럼 한 번에 하나씩, 연결마다 요청 하나에 답한다."""
    allow_reuse_address = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.now, self.asked, self.status, self.slow, self.silent = FIRST, [], 0, 0, False
        threading.Thread(target=self.serve_forever, args=(.02,), daemon=True).start()

    def handle_error(self, request, client_address):
        pass  # 기다리다 지친 앱이 먼저 끊으면 답을 쓰지 못한다

    def ops(self):
        return [op for _, op, _ in self.asked]


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        s, at = self.server, time.monotonic()
        request = self.request.recv(100)  # 진짜 서비스는 오래 기다리지 않는다. 19바이트가 한 번에 와야 한다
        op, body = request[1], request[2:]
        s.asked.append((at, op, body))
        if op in (TRY, SAVE) and not s.status and not s.silent:
            s.now = body
        settings = s.now
        time.sleep(s.slow)
        if s.silent:
            return
        if request[0] != 1 or len(body) != 17 or op not in (GET, TRY, SAVE, WATCH) or op in (GET, WATCH) and any(body):
            s.asked.append((at, "wrong", request))
        self.request.sendall(bytes([1, 0 if op == GET else s.status]) + (bytes([255, 0, 7, 0, 128, 255, 2]).ljust(17, b"\0") if op == WATCH else settings))


class JavaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        javac, cls.java = jdk("javac"), jdk("java")
        if not javac or not cls.java:
            raise unittest.SkipTest("JDK가 없다")
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        tmp = Path(folder.name)
        for name, text in STUBS.items():
            path = tmp / "stubs" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        subprocess.run([javac, "--release", "11", "-nowarn", "-Xlint:-options", "-encoding", "UTF-8", "-d", tmp / "app", *(tmp / "stubs").rglob("*.java"),
                        *(APP / f"java/kr/npay/connect/light/{name}.java" for name in ("Settings", "Daemon", "Worker", "LightActivity", "LightTile"))], check=True)
        cls.classes = str(tmp / "app")

    def setUp(self):
        self.service = Service()
        self.addCleanup(self.service.server_close)
        self.addCleanup(self.service.shutdown)
        self.app = subprocess.Popen([self.java, "-XX:TieredStopAtLevel=1", f"-Dport={self.service.server_address[1]}", "-cp", self.classes,
                                     "kr.npay.connect.light.Drive"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.lines, self.more = [], threading.Condition()
        reader = threading.Thread(target=self.read)
        reader.start()
        self.addCleanup(self.app.stdout.close)
        self.addCleanup(reader.join)
        self.addCleanup(self.app.kill)
        self.addCleanup(self.app.wait, 10)  # 닫힌 화면이나 타일의 스레드가 남아 있으면 끝나지 않는다
        self.addCleanup(self.app.stdin.close)

    def read(self):
        for line in self.app.stdout:
            with self.more:
                self.lines.append(line.rstrip("\n"))
                self.more.notify()

    def tell(self, *words):
        print(*(w.hex() if isinstance(w, bytes) else w for w in words), file=self.app.stdin, flush=True)

    def wait(self, start, seconds=10):
        """start로 시작하는 줄이 나올 때까지 기다려 그 줄의 나머지를 돌려준다. 그 앞의 줄은 버린다."""
        def found():
            while self.lines:
                line = self.lines.pop(0)
                if line.startswith(start):
                    return line[len(start):].strip() or True
        with self.more:
            result = self.more.wait_for(found, seconds)
        self.assertTrue(result, f"{start}가 나오지 않았다")
        return result

    def ask(self, *words):
        self.tell(*words)
        return self.wait("")

    def until(self, check, seconds=10):
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, self.service.ops()[-20:])
            time.sleep(.005)


class SettingsTest(JavaTest):
    def test_table(self):
        """설계의 표: 자리마다 가장 작은 값, 가장 큰 값, 처음 값. 색은 빨강, 초록, 파랑의 순서이고 카드 긁는 곳이 먼저다."""
        self.assertEqual(self.ask("read", FIRST), f"false 0 50 60 7 0 ffb46b ffb46b false 1380 420 {FIRST.hex()}")
        fields = {0: ("on", 0, 1), 1: ("effect", 0, 7), 2: ("speed", 0, 100), 3: ("level", 1, 100), 4: ("zones", 1, 7), 5: ("when", 0, 2), 12: ("quiet", 0, 1)}
        order = ["on", "effect", "speed", "level", "zones", "when", "msr", "ic", "quiet", "from", "until", "bytes"]
        for at, (name, *ends) in fields.items():
            for value in ends:
                data = changed(**{f"b{at}": value})
                answer = dict(zip(order, self.ask("read", data).split()))
                shown = str(bool(value)).lower() if name in ("on", "quiet") else str(value)
                self.assertEqual((answer[name], answer["bytes"]), (shown, data.hex()), name)
        data = bytes([1, 7, 100, 1, 3, 2, 1, 2, 255, 253, 254, 128, 1, 5, 159, 0, 1])
        self.assertEqual(self.ask("read", data), f"true 7 100 1 3 2 0102ff fdfe80 true 1439 1 {data.hex()}")

    def test_what_an_effect_uses(self):
        names = "color keeps speed both".split()
        uses = {effect: dict(zip(names, self.ask("uses", changed(b1=effect)).split())) for effect in range(8)}
        self.assertEqual([e for e in uses if uses[e]["color"] == "false"], [5])  # 무지개
        self.assertEqual([e for e in uses if uses[e]["keeps"] == "false"], [5, 7])  # 무지개, 두 색 오가기. 빛이 고른 색에 머물지 않는다
        self.assertEqual([e for e in uses if uses[e]["speed"] == "false"], [0])  # 켜 두기
        self.assertEqual([e for e in uses if uses[e]["both"] == "true"], [6, 7])  # 번갈아 켜기, 두 색 오가기
        places = {zones: self.ask("uses", changed(b4=zones)).split()[4:] for zones in (1, 2, 3, 5, 6, 7)}
        self.assertEqual([z for z in places if places[z][0] == "true"], [3, 7])
        self.assertEqual([z for z in places if places[z][1] == "true"], [5, 6, 7])

    def test_colors_of_the_two_places(self):
        apart = changed(b4=3)
        self.assertEqual(self.ask("paint", apart, 0, "0102ff"), changed(b4=3, b6=1, b7=2, b8=255).hex())
        self.assertEqual(self.ask("paint", apart, 1, "0102ff"), changed(b4=3, b9=1, b10=2, b11=255).hex())
        for zone in (0, 1):  # 같은 색으로 켤 때는 어느 쪽을 고르든 두 값이 같다
            self.assertEqual(self.ask("paint", FIRST, zone, "0102ff"), changed(b6=1, b7=2, b8=255, b9=1, b10=2, b11=255).hex())

    def test_places(self):
        two = changed(b4=3, b6=1, b7=2, b8=3, b9=4, b10=5, b11=6)
        same = {0: (1, 2, 3), 1: (4, 5, 6)}
        for zone, (r, g, b) in same.items():  # 같은 색으로 바꾸면 고르고 있던 곳의 색이 남는다
            self.assertEqual(self.ask("place", two, 7, zone), changed(b4=7, b6=r, b7=g, b8=b, b9=r, b10=g, b11=b).hex())
        for zones in (1, 2, 3):  # 한 곳만 켜도 다른 곳의 색을 잊지 않는다
            self.assertEqual(self.ask("place", two, zones, 0), (two[:4] + bytes([zones]) + two[5:]).hex())


class ScreenTest(JavaTest):
    def test_watches_while_the_screen_shows(self):
        self.tell("open")
        self.assertEqual(self.wait("settings"), FIRST.hex())
        self.assertEqual(self.wait("light")[:14], "ff00070080ff02")
        self.service.asked.clear()
        time.sleep(1)
        self.tell("stop")
        time.sleep(.2)
        times = [at for at, op, _ in self.service.asked if op == WATCH]
        self.assertGreater(len(times), 9)  # 1초에 15~20번. 바쁜 PC에서는 조금 줄 수 있다
        self.assertGreater(min(b - a for a, b in zip(times, times[1:])), .045)
        self.assertEqual(set(self.service.ops()), {WATCH})  # 설정은 한 번만 묻는다
        self.service.asked.clear()
        time.sleep(.3)
        self.assertEqual(self.service.asked, [])
        self.service.now = changed(b0=1)
        self.tell("start")  # 다시 열면 그사이 바뀐 것을 받는다
        self.assertEqual(self.wait("settings"), changed(b0=1).hex())

    def test_only_the_last_of_many_tries(self):
        self.tell("open")
        self.wait("light")
        self.service.slow = .15
        self.service.asked.clear()
        levels = list(range(1, 41))
        for level in levels:
            self.tell("try", changed(b3=level))
            time.sleep(.01)
        self.tell("save", changed(b3=77))
        self.until(lambda: self.service.now == changed(b3=77))
        tries = [body[3] for _, op, body in self.service.asked if op == TRY]
        self.assertTrue(0 < len(tries) < 10 and tries == sorted(tries), tries)
        time.sleep(.5)
        self.assertEqual({op for op in self.service.ops() if op != WATCH}, {TRY, SAVE})
        self.assertNotIn(TRY, self.service.ops()[self.service.ops().index(SAVE):])  # 놓은 뒤에는 끄는 동안의 값을 보내지 않는다

    def test_a_try_does_not_swallow_the_save_before_it(self):
        self.tell("open")
        self.wait("light")
        self.service.slow = .4
        self.service.asked.clear()
        self.until(lambda: self.service.asked)  # 일꾼이 답을 기다리는 동안 둘이 이어서 온다
        self.tell("save", changed(b3=10))
        self.tell("try", changed(b3=11))
        self.until(lambda: self.service.now == changed(b3=11))
        self.assertEqual([(op, body[3]) for _, op, body in self.service.asked if op in (TRY, SAVE)], [(SAVE, 11)])

    def test_saves_even_when_the_screen_closes_at_once(self):
        self.tell("open")
        self.wait("light")
        self.tell("save", changed(b0=1))
        self.tell("stop")
        self.app.stdin.close()
        self.until(lambda: self.service.now == changed(b0=1))
        self.assertIn(SAVE, self.service.ops())

    def test_changes_made_outside_the_screen(self):
        self.tell("open")
        self.wait("light")
        self.service.now = changed(b0=1)  # 빠른 설정의 타일이 켰다
        self.tell("focus")
        self.assertEqual(self.wait("settings"), changed(b0=1).hex())
        self.service.slow = .2
        self.service.asked.clear()
        self.tell("focus")
        self.until(lambda: GET in self.service.ops())
        self.service.now = FIRST  # 묻는 사이에 타일이 껐다
        self.tell("focus")
        self.wait("settings " + FIRST.hex())

    def test_a_late_answer_does_not_undo_a_choice(self):
        self.tell("open")
        self.wait("light")
        self.service.slow = .2
        self.service.asked.clear()
        self.tell("focus")
        self.until(lambda: GET in self.service.ops())
        self.tell("busy", changed(b3=77))  # 묻는 사이에 골랐다. 화면은 이미 보낸 뒤에야 지난 답을 본다
        self.assertEqual(self.wait("settings"), changed(b3=77).hex())

    def test_room_for_the_system_bars(self):
        """내비게이션 바의 자리는 스크롤하는 내용의 끝에 둔다. ScrollView에 두면 흐려지는 띠의 아래에서 글자가 다시 나타나 잘려 보인다."""
        self.tell("open")
        self.assertEqual(self.wait(f"padding {IDS.index('page')} "), "1 2 3 0")
        self.assertEqual(self.wait(f"padding {IDS.index('choices')} "), "0 0 0 4")
        for path, root in LAYOUTS.items():
            for scroll in root.iter("ScrollView"):
                self.assertIn("@layout/choices", [node.get("layout") for node in scroll.iter("include")], path)

    def test_no_answer(self):
        self.service.silent = True
        self.tell("open")
        self.assertEqual(self.wait("problem"), "no_answer")
        time.sleep(2.5)
        times = [at for at, *_ in self.service.asked]
        self.assertTrue(2 <= len(times) <= 4, times)
        self.assertGreater(min(b - a for a, b in zip(times, times[1:])), .95)  # 1초에 한 번만 다시 해 본다
        self.service.now, self.service.silent = changed(b0=1), False
        self.assertEqual(self.wait("settings", 3), changed(b0=1).hex())
        self.wait("light")
        self.service.silent = True  # 보고 있는 동안 서비스가 죽어도 같다
        self.assertEqual(self.wait("problem"), "no_answer")
        self.assertNotIn("wrong", self.service.ops())

    def test_a_service_that_hangs(self):
        self.service.slow = 3
        self.tell("open")
        start = time.monotonic()
        self.assertEqual(self.wait("problem"), "no_answer")
        self.assertLess(time.monotonic() - start, 2.9)
        self.service.slow = 0

    def test_a_service_that_cannot_do_it(self):
        self.tell("open")
        self.wait("light")
        self.service.status = 1  # LED에 쓰지 못한다. 그래도 설정은 알려 준다
        self.tell("save", changed(b0=1))
        self.assertEqual(self.wait("problem"), "failed")
        time.sleep(1.5)
        self.assertEqual(self.lines, ["problem failed"])  # 됐다가 안 됐다가 하지 않는다
        self.service.status = 0
        self.assertEqual(self.wait("settings", 3), FIRST.hex())  # 바꾸지 못한 것은 서비스의 값으로 돌아온다


class TileTest(JavaTest):
    def test_tile(self):
        self.service.now = changed(b1=5, b3=33, b12=1)
        time.sleep(.2)
        self.assertEqual(self.service.asked, [])
        self.tell("listen")
        self.assertEqual(self.wait("tile"), "1")
        self.assertEqual(self.service.ops(), [GET])  # 보일 때 한 번만 묻는다
        for on, state in ((1, "2"), (0, "1")):
            self.tell("click")
            self.assertEqual(self.wait("tile"), state)
            self.assertEqual(self.service.now, changed(b0=on, b1=5, b3=33, b12=1))  # 켜고 끄는 것만 바뀐다
        self.assertEqual(self.service.ops(), [GET, GET, SAVE, GET, SAVE])
        self.service.silent = True
        self.tell("click")
        self.assertEqual(self.wait("tile"), "0")


class ResourcesTest(unittest.TestCase):
    """화면을 켜 보지 않아도 알 수 있는 것: 설정 앱이 읽는 값과 두 언어의 문구."""

    @staticmethod
    def values(folder):
        """{이름: 문구, 배열 이름: 문구 목록}"""
        return {node.get("name"): [item.text for item in node] if len(node) else node.text or ""
                for path in sorted((APP / "res" / folder).glob("*.xml")) for node in ET.parse(path).getroot() if node.tag.endswith(("string", "array"))}

    def text(self, value, words):
        return words[value[len("@string/"):]] if value.startswith("@string/") else value

    def test_manifest(self):
        root = ET.parse(APP / "AndroidManifest.xml").getroot()
        self.assertEqual((root.get("package"), root.findall("uses-permission")), ("kr.npay.connect.light", []))
        activity, tile = root.find(".//activity"), root.find(".//service")
        meta = {m.get(A + "name").removeprefix("com.android.settings."): m.get(A + "value") or m.get(A + "resource") for m in activity.iter("meta-data")}
        self.assertEqual((meta["category"], meta["order"]), ("com.android.settings.category.ia.homepage", "-305000"))  # 디스플레이(-310000)의 바로 아래
        self.assertEqual({node.get(A + "name") for node in activity.iter("action")},
                         {"com.android.settings.action.IA_SETTINGS", "android.service.quicksettings.action.QS_TILE_PREFERENCES"})
        self.assertEqual((tile.get(A + "permission"), tile.find(".//action").get(A + "name")),
                         ("android.permission.BIND_QUICK_SETTINGS_TILE", "android.service.quicksettings.action.QS_TILE"))
        english, korean = self.values("values"), self.values("values-ko")
        self.assertEqual([[words[meta[name][len("@string/"):]] for name in ("title", "summary")] for words in (korean, english | korean, english)],
                         [["LED 조명", "색 · 밝기 · 효과"]] * 2 + [["LED lighting", "Color · brightness · effects"]])
        self.assertTrue({"RGB", "무드등", "조명", "불빛"} <= set(re.split(", *", korean[meta["keywords"][len("@string/"):]])))

    def test_texts(self):
        english, korean = self.values("values"), self.values("values-ko")
        self.assertEqual({k for k in english if isinstance(english[k], str)}, {k for k in korean if isinstance(korean[k], str)})
        for name in korean:
            self.assertEqual(*(sorted(re.findall(r"%\d*\$?[ds]", str(words[name]))) for words in (english, korean)), name)
        for words in (english, korean):
            self.assertNotRegex(str(words), "MSR|msr|sysfs|서비스|service|daemon")

    def test_effects_and_places_in_the_order_of_the_numbers(self):
        arrays, korean = self.values("values"), self.values("values-ko")
        self.assertEqual([self.text(name, korean) for name in arrays["effects"]],
                         ["켜 두기", "숨쉬기", "깜빡이기", "두근두근", "촛불", "무지개", "번갈아 켜기", "두 색 오가기"])
        self.assertEqual(arrays["effect_details"], [name + "_detail" for name in arrays["effects"]])
        self.assertEqual(arrays["effect_pictures"], [name.replace("@string/", "@drawable/effect_") for name in arrays["effects"]])
        places, times = (re.search(name + r" = \{(.+?)\}", source("Screen"))[1].split(", ") for name in ("PLACES", "TIMES"))
        self.assertEqual(dict(zip([self.text(name, korean) for name in arrays["places"]], places, strict=True)),
                         {"두 곳 같은 색": "7", "두 곳 다른 색": "3", "카드 긁는 곳만": "1", "IC카드 꽂는 곳만": "2"})
        self.assertEqual(arrays["place_pictures"], ["@drawable/place_" + name for name in ("same", "different", "swipe", "chip")])
        labels = {node.get(A + "id"): node.get(A + "text") for root in LAYOUTS.values() for node in root.iter("RadioButton")}
        self.assertEqual([self.text(labels[name.replace("R.id.", "@+id/")], korean) for name in times], ["항상", "화면이 켜져 있을 때만", "화면이 꺼져 있을 때만"])

    def test_slots_where_the_device_has_them(self):
        """앞에서 본 단말의 화면 오른쪽에, 맨 위부터 가운데까지 카드 긁는 홈이 있고 그 아래에 IC카드 틈이 있다. 숫자는 단말 높이의 몇 배째인가다."""
        swipe, chip = (0, .49), (.56, .85)
        half = float(re.search(r"HEIGHT = (\d+)", source("Stage"))[1])
        found = {"Stage": [(float(end) + half) / half / 2 for ends in re.findall(r"\{(-?\d+), (-?\d+)\}", source("Stage")) for end in ends]}
        for name in ("same", "different", "swipe", "chip"):  # 그림의 몸체는 x가 11~37, y가 7~45이고, 켠 곳은 굵은 선이다. 선의 둥근 끝은 1.5씩 더 나간다
            lines = [tuple(map(float, line)) for path in ET.parse(APP / f"res/drawable/place_{name}.xml").getroot() if path.get(A + "strokeWidth") == "3"
                     for line in re.findall(r"M([\d.]+),([\d.]+)V([\d.]+)", path.get(A + "pathData"))]
            self.assertEqual({x for x, *_ in lines}, {33}, name)
            found[name] = [(end - 7) / 38 for _, top, bottom in lines for end in (top - 1.5, bottom + 1.5)]
        for name, slots in {"Stage": (swipe, chip), "same": (swipe, chip), "different": (swipe, chip), "swipe": (swipe,), "chip": (chip,)}.items():
            for end, place in zip(found[name], sum(slots, ()), strict=True):
                self.assertAlmostEqual(end, place, delta=.02, msg=name)

    def test_swatches(self):
        arrays, korean = self.values("values"), self.values("values-ko")
        colors = [tuple(bytes.fromhex(color[1:])) for color in arrays["swatches"]]
        self.assertTrue(10 <= len(set(colors)) == len(colors) == len(arrays["swatch_names"]) <= 12)
        self.assertEqual({max(color) for color in colors}, {255})  # 밝기는 따로 고른다. 색은 늘 가장 밝게 둔다
        self.assertEqual(self.text(arrays["swatch_names"][colors.index(WARM)], korean), "따뜻한 흰색")
        service = re.sub(r"\s", "", (LIGHT / "light.hpp").read_text(encoding="utf-8"))
        self.assertIn("{%d,%d,%d},{%d,%d,%d}" % (*WARM, *WARM), service)  # 서비스의 처음 색은 견본에 있어서 고른 것으로 보인다

    def test_android_does_not_restore_the_switches(self):
        """화면이 다시 만들어지면 Android가 스위치를 되돌리는데, 그때 Screen은 아직 받은 설정이 없다. 값은 늘 서비스가 준다."""
        self.assertEqual({switch.get(A + "id"): switch.get(A + "saveEnabled") for root in LAYOUTS.values() for switch in root.iter("Switch")},
                         {"@+id/on": "false", "@+id/quiet": "false"})

    def test_sliders(self):
        bars = {bar.get(A + "id"): (int(bar.get(A + "min", 0)), int(bar.get(A + "max"))) for root in LAYOUTS.values() for bar in root.iter("SeekBar")}
        self.assertEqual(bars, {"@+id/hue": (0, 359), "@+id/depth": (0, 100), "@+id/level": (1, 100), "@+id/speed": (0, 100)})


if __name__ == "__main__":
    unittest.main()
