"""templates/ota/app(업데이트 앱)의 호스트 테스트: 확인, 다운로드, root 쪽에 넘기기, 다시 켜진 뒤까지.

앱의 Updater, Fetch, Root를 그대로 컴파일하고 Android 클래스만 작은 대역으로 바꾼다. 꾸러미는 진짜 tests/ota_server.py가 만들고,
앱의 부탁은 진짜 npay-ota 스크립트와 npay-ota.jar가 받는다. 화면의 단추는 UpdateActivity만 따로 돌려 본다. 화면 배치와 알림의 모습,
작업 예약은 여기서 보지 않는다.
JDK가 없거나 Windows면 건너뛴다.
"""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app" / "scripts"), str(ROOT), str(ROOT / "tests")]
import ota_keys  # noqa: E402
from test_ota_device import NEW_SIZE, OTA, Device, World, jdk  # noqa: E402

STUBS = {
    "android/content/Context.java": """package android.content;
public class Context {
    public static final int MODE_PRIVATE = 0;
    public static final java.io.File ROOT = new java.io.File(System.getenv("NPAY_OTA_ROOT"));
    public Context createDeviceProtectedStorageContext() { return this; }
    public java.io.File getFilesDir() { return new java.io.File(ROOT, "data/user_de/0/kr.npay.connect.update/files"); }
    public SharedPreferences getSharedPreferences(String name, int mode) { return new SharedPreferences(new java.io.File(ROOT, name + ".prefs")); }
    public Context getApplicationContext() { return this; }
    public <T> T getSystemService(Class<T> type) {
        try { return type.getConstructor().newInstance(); } catch (ReflectiveOperationException e) { throw new Error(e); }
    }
}""",
    "android/content/SharedPreferences.java": """package android.content;
import java.io.*;
public class SharedPreferences {
    private final java.util.Properties all = new java.util.Properties();
    private final File file;
    SharedPreferences(File file) {
        this.file = file;
        try (InputStream in = new FileInputStream(file)) { all.load(in); } catch (IOException e) { }
    }
    public boolean contains(String k) { return all.containsKey(k); }
    public String getString(String k, String d) { return all.getProperty(k, d); }
    public long getLong(String k, long d) { return Long.parseLong(all.getProperty(k, "" + d)); }
    public boolean getBoolean(String k, boolean d) { return Boolean.parseBoolean(all.getProperty(k, "" + d)); }
    public Editor edit() { return new Editor(); }
    public class Editor {
        public Editor putString(String k, String v) { all.setProperty(k, v); return this; }
        public Editor putLong(String k, long v) { return putString(k, "" + v); }
        public Editor putBoolean(String k, boolean v) { return putString(k, "" + v); }
        public Editor remove(String k) { all.remove(k); return this; }
        public void apply() { try (OutputStream out = new FileOutputStream(file)) { all.store(out, null); } catch (IOException e) { throw new Error(e); } }
    }
}""",
    "android/net/ConnectivityManager.java": """package android.net;
public class ConnectivityManager {
    public Object getActiveNetwork() { return new java.io.File(android.content.Context.ROOT, "offline").exists() ? null : this; }
}""",
    "android/app/AlarmManager.java": """package android.app;
public class AlarmManager {
    public static class AlarmClockInfo { public long getTriggerTime() { return System.currentTimeMillis() + Long.getLong("alarm") * 60_000; } }
    public AlarmClockInfo getNextAlarmClock() { return Long.getLong("alarm") == null ? null : new AlarmClockInfo(); }
}""",
    "android/os/SystemProperties.java": """package android.os;
import java.nio.file.*;
public class SystemProperties {
    public static String get(String name) {
        Path path = android.content.Context.ROOT.toPath().resolve("props/" + name);
        try { return Files.exists(path) ? Files.readString(path) : ""; } catch (java.io.IOException e) { throw new Error(e); }
    }
}""",
    "android/os/storage/StorageManager.java": """package android.os.storage;
import java.util.UUID;
public class StorageManager {
    public static final UUID UUID_DEFAULT = null;
    public long getAllocatableBytes(UUID u) { return Long.getLong("free", 1L << 40); }
    public void allocateBytes(UUID u, long bytes) { System.setProperty("allocated", "" + bytes); }
}""",
    "kr/npay/connect/update/Drive.java": """package kr.npay.connect.update;
import java.net.URL;
/** 한 줄에 하나씩 시키고, 그때마다 화면에 보일 값을 한 줄로 답한다. */
public class Drive {
    public static void main(String[] a) throws Exception {
        Updater u = new Updater(new android.content.Context(), new java.io.File(android.content.Context.ROOT, "system/etc/npay-ota"));
        java.util.Scanner in = new java.util.Scanner(System.in);
        while (in.hasNextLine()) {
            String[] w = in.nextLine().split(" ");
            switch (w[0]) {
                case "check": u.check(URL::openConnection); break;
                case "download": u.want(); u.download(URL::openConnection, () -> w.length > 1 && u.have() >= Long.parseLong(w[1])); break;
                case "pause": u.pause(); break;
                case "install": u.install(); break;
                case "restart": u.restart(); break;
                case "tidy": u.tidy(); break;
                case "booted": u.booted(); break;
                case "go": System.setProperty("going", "" + u.goOn()); break;
                case "watch": {
                    int[] looks = {0};
                    int until = Integer.parseInt(w[1]), stop = Integer.parseInt(w[2]);
                    System.setProperty("going", Updater.watch(() -> ++looks[0] < until, () -> looks[0] >= stop) + " " + looks[0]);
                    break;
                }
                case "alarm": System.setProperty("alarm", w[1]); break;
                case "late": u.saved.edit().putLong("step_at", System.currentTimeMillis() - 31 * 60_000).apply(); break;
                case "free": System.setProperty("free", w[1]); break;
            }
            State s = u.state();
            System.out.println(String.join("\\t", "kind=" + s.kind, "problem=" + s.problem, "version=" + s.version, "newVersion=" + s.newVersion,
                "notes=" + s.notes.replace("\\n", "/"), "have=" + s.have, "total=" + s.total, "download=" + s.download, "missing=" + s.missing,
                "percent=" + s.percent, "onImage=" + s.onImage, "last=" + String.join(" ", s.last), "wants=" + u.wantsDownload(),
                "retry=" + u.mayRetry(), "going=" + System.getProperty("going", ""), "allocated=" + System.getProperty("allocated", "")));
        }
    }
}""",
}


class Server(ThreadingHTTPServer):
    """올린 폴더를 내놓는 서버. 이어받기(Range)를 알고, 시험하는 고장을 낸다."""
    daemon_threads = True

    def __init__(self, folder):
        super().__init__(("127.0.0.1", 0), Handler)
        self.folder, self.asked, self.cut, self.ranges, self.changed = folder, [], None, True, {}
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, client_address):
        pass  # 앱이 다운로드를 멈추면 연결이 먼저 닫힌다

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}/"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        s = self.server
        path, start = self.path[1:], int((self.headers["Range"] or "bytes=0-")[6:-1]) if s.ranges else 0
        s.asked.append((path, self.headers["Range"], self.headers["User-Agent"]))
        if path not in s.changed and not (s.folder / path).is_file() or [p for p, *_ in s.asked].count(path) > 50:
            return self.send_error(404)  # 같은 파일을 끝없이 달라고 하는 앱도 여기서 멈춰서, 시험이 매달리지 않고 실패한다
        data = s.changed[path] if path in s.changed else (s.folder / path).read_bytes()
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(data) - start))
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        self.end_headers()
        self.wfile.write(data[start:][:s.cut] if path.endswith(".bin") else data)  # cut보다 길면 연결이 도중에 끊긴다
        self.close_connection = True

    def log_message(self, *args):
        pass


class App:
    """앱의 프로세스 하나. 새로 만들면 앱이 죽었다가 다시 뜬 것과 같다."""

    def __init__(self, test, device):
        self.process = subprocess.Popen([device.world.java, "-XX:TieredStopAtLevel=1", "-Dnpay.spare=1000", "-Dnpay.rest=1", "-Dnpay.look=1", "-cp", test.classes, "kr.npay.connect.update.Drive"],
                                        env=os.environ | {"NPAY_OTA_ROOT": str(device.root)}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        test.addCleanup(self.close)

    def __call__(self, command, *names):
        """명령 하나를 시키고 화면의 값 가운데 names를 돌려준다. 하나면 값만, 없으면 (kind, problem)이다."""
        print(command, file=self.process.stdin, flush=True)
        values = dict(field.split("=", 1) for field in self.process.stdout.readline().rstrip("\n").split("\t"))
        found = tuple(values[name] for name in names or ("kind", "problem"))
        return found[0] if len(names) == 1 else found

    def close(self):
        self.process.communicate()


@unittest.skipIf(os.name == "nt", "단말의 셸을 흉내 낸다")
class AppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        javac, java = jdk("javac"), jdk("java")
        if not javac or not java:
            raise unittest.SkipTest("JDK가 없다")
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        tmp = Path(folder.name)
        cls.world = World(tmp, javac, java)
        for name, text in STUBS.items():
            path = tmp / "stubs" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        app = OTA / "app/java/kr/npay/connect/update"
        subprocess.run([javac, "--release", "11", "-nowarn", "-Xlint:-options", "-encoding", "UTF-8", "-cp", cls.world.classes, "-d", tmp / "app",
                        *(tmp / "stubs").rglob("*.java"), *(app / f"{name}.java" for name in ("Fetch", "Root", "State", "Updater"))], check=True)
        cls.classes = f"{tmp / 'app'}{os.pathsep}{cls.world.classes}"

    def setUp(self):
        self.site = Path(self.enterContext(tempfile.TemporaryDirectory())) / "site"
        shutil.copytree(self.world.site, self.site)
        self.server = Server(self.site)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.world.server = self.server.url
        self.device = Device(self.world, Path(self.enterContext(tempfile.TemporaryDirectory())))
        for path in self.device.box.iterdir():  # 아직 아무것도 받지 않았다
            path.unlink()
        self.small, self.whole = (int(self.world.index[name].split()[2]) for name in ("delta." + self.world.sums["A"], "full"))

    def app(self):
        return App(self, self.device)

    def answer(self):
        """inotifyd가 하는 일: 앱이 request를 쓰면 npay-ota를 부른다."""
        d = self.device
        script = (OTA / "npay-ota").read_text(encoding="utf-8").replace("sleep 60", ":").replace("/sys/power/", f"{d.root}/").replace("/data/local/tmp/", f"{d.root}/")
        script, found = re.subn(r"CLASSPATH=\S+ /system/bin/app_process /system/bin",
                                f"{self.world.java} -Dnpay.spare={d.spare} -Dnpay.healthy=1 -Dnpay.step=1 -cp {self.world.classes}", script)
        self.assertEqual(found, 1)
        subprocess.run(["sh", "-c", script, "npay-ota", "y", str(d.box), "request"], stderr=subprocess.DEVNULL, check=True,
                       env={"NPAY_OTA_ROOT": str(d.root), "PATH": f"{self.world.tools}:/usr/bin:/bin"})

    def files(self, suffix=""):
        return sorted(path.name for path in self.device.box.iterdir() if path.name.endswith(suffix))

    def ready(self):
        app = self.app()
        app("check")
        self.assertEqual(app("download"), ("READY", ""))
        return app

    def test_whole_update(self):
        app, d = self.app(), self.device
        self.assertEqual(app("show"), ("UNKNOWN", ""))
        self.assertEqual(app("check", "kind", "problem", "version", "newVersion", "notes", "download", "wants"),
                         ("AVAILABLE", "", "202612220900", "202612231030", "첫 줄/둘째 줄", str(self.small), "true"))
        self.assertEqual(app("download", "kind", "have", "total"), ("READY", str(self.small), str(self.small)))
        self.assertEqual({agent for *_, agent in self.server.asked}, {"npay-update"})  # 모델이나 빌드 이름을 서버에 알리지 않는다
        self.assertEqual(app("install", "kind", "allocated"), ("INSTALLING", str(NEW_SIZE + 1000)))  # 답을 기다리는 동안 단추를 다시 누를 수 없다
        self.answer()
        self.assertEqual((app("show"), d.status()), (("RESTART", ""), "0"))
        self.server.asked.clear()
        self.assertEqual((app("check"), self.server.asked), (("RESTART", ""), []))
        app("restart")
        self.answer()
        self.assertEqual((d.root / "reboots").read_text(), "svc power reboot\nreboot\n")
        self.assertEqual(d.power_on(), ("B", True))
        app = self.app()
        self.assertEqual(app("show", "kind", "problem", "version", "onImage"), ("CURRENT", "", "202612231030", "true"))
        self.assertEqual(app("show", "last").split()[:3], ["ok", "202612220900", "202612231030"])
        app("tidy")
        self.assertEqual(self.files(), ["update.txt"])
        app("restart")  # 업데이트에 쓴 저장공간을 비우는 단추
        self.answer()
        self.assertEqual(len((d.root / "reboots").read_text().splitlines()), 4)
        self.assertEqual(d.power_on(), ("B", False))
        self.assertEqual(self.app()("check", "kind", "problem", "onImage"), ("CURRENT", "", "false"))

    def test_new_version_that_does_not_run(self):
        d = self.device
        self.ready()("install")
        self.answer()
        files = self.files()
        self.assertEqual(d.power_on(hangs=True), ("B", True))
        app = self.app()  # 시험하는 동안에는 새 버전의 앱이 돌지만, 옛 버전이 다시 쓸 파일을 지우지 않는다
        app("check")
        app("tidy")
        self.assertEqual(self.files(), files)
        self.assertEqual(d.power_on(), ("A", False))
        app = self.app()
        self.assertEqual(app("show", "kind", "problem", "wants"), ("READY", "returned", "false"))
        app("install")
        self.answer()
        self.assertEqual((app("show"), d.power_on()), (("RESTART", ""), ("B", True)))

    def test_download_goes_on_where_it_stopped(self):
        app = self.app()
        app("check")
        self.assertEqual(app("download 1000000", "kind"), "WAITING")  # 시스템이 작업을 멈췄다
        self.assertEqual(app("pause", "kind", "wants"), ("PAUSED", "false"))
        app = self.app()
        kind, have = app("show", "kind", "have")
        self.assertTrue(kind == "PAUSED" and 1_000_000 <= int(have) < self.small)
        self.server.asked.clear()
        self.server.cut = 700_000  # 연결이 몇 번 끊겨도 그 자리에서 이어 받는다
        self.assertEqual(app("download"), ("READY", ""))
        self.assertTrue(all(headers for path, headers, _ in self.server.asked[1:]), self.server.asked)
        self.server.asked.clear()
        app("download")
        self.assertEqual(self.server.asked, [])

    def test_server_without_ranges(self):
        app = self.app()
        app("check")
        app("download 500000")
        self.server.ranges = False
        self.assertEqual(app("download"), ("READY", ""))

    def test_reasons_that_time_can_change(self):
        app = self.app()
        (self.device.root / "offline").touch()
        self.server.folder = self.site / "none"
        self.assertEqual(app("check", "kind", "problem", "retry"), ("UNKNOWN", "no_network", "true"))
        (self.device.root / "offline").unlink()
        self.assertEqual(app("check", "problem", "retry"), ("server", "true"))
        self.server.folder = self.site
        self.assertEqual(app("check"), ("AVAILABLE", ""))

    def test_refused_lists(self):
        app = self.app()
        good = (self.site / "update.txt").read_bytes()
        for change, problem in (((b"version=2026", b"version=2027"), "signature"), ((b"npay-ota-index 1", b"npay-ota-index 2"), "signature")):
            self.server.changed["update.txt"] = good.replace(*change)
            self.assertEqual(app("check", "kind", "problem", "retry"), ("UNKNOWN", problem, "false"))
        self.server.changed.clear()
        self.device.release("A", base="CZL1")
        self.assertEqual(self.app()("check", "kind", "problem", "retry"), ("UNKNOWN", "needs_pc", "false"))
        self.assertEqual(self.files(), [])
        self.device.release("A", version=202612240000)  # 서버의 것이 더 오래됐으면 새 버전이 없는 것과 같다
        self.assertEqual(self.app()("check"), ("CURRENT", ""))

    def test_storage(self):
        app = self.app()
        app("check")
        app("free 1000")
        need = self.small + NEW_SIZE + 1000  # 받을 파일, 새 system의 이미지, 여유
        self.assertEqual(app("download", "problem", "missing", "retry"), ("no_space", str(need - 1000), "false"))
        self.assertEqual(self.files(".bin"), [])
        app(f"free {need}")
        self.assertEqual(app("download"), ("READY", ""))
        app("free 0")
        self.assertEqual(app("install", "kind", "problem", "missing"), ("READY", "no_space", str(NEW_SIZE + 1000)))
        self.assertFalse((self.device.box / "request").exists())
        app("free 999999999")
        app("install")
        self.device.spare = 1 << 60  # root 쪽이 잰 자리가 모자란다
        self.answer()
        kind, problem, missing = app("show", "kind", "problem", "missing")
        self.assertTrue((kind, problem) == ("READY", "no_space") and int(missing) > 1 << 59)

    def test_damaged_download(self):
        app = self.app()
        app("check")
        part = max((self.site / "parts").iterdir(), key=lambda p: p.stat().st_size if p.stem in self.delta_parts() else 0)
        data = bytearray(part.read_bytes())
        data[100] ^= 1
        self.server.changed[f"parts/{part.name}"] = bytes(data)
        self.assertEqual(app("download", "problem", "retry"), ("damaged", "false"))
        self.assertNotIn(part.name, self.files())
        self.server.changed.clear()
        self.assertEqual(app("download"), ("READY", ""))

    def test_file_that_is_shorter_than_the_list_says(self):
        """서버에 반만 올라갔거나 빈 파일을 끝없이 다시 받지 않는다. 이어받기를 모르는 서버에서도 몇 번 해 보고 멈춘다."""
        app = self.app()
        app("check")
        part = self.site / "parts" / f"{min(self.delta_parts())}.bin"
        for ranges, end in ((False, -1000), (True, -1000), (True, 0)):
            with self.subTest(ranges=ranges, end=end):
                self.server.ranges, self.server.changed[f"parts/{part.name}"] = ranges, part.read_bytes()[:end]
                self.server.asked.clear()
                self.assertEqual(app("download", "problem", "retry"), ("server", "true"))
                self.assertLess(sum(path == f"parts/{part.name}" for path, *_ in self.server.asked), 10)
        self.server.changed.clear()  # 마저 올리면 받는다
        self.assertEqual(app("download"), ("READY", ""))

    def delta_parts(self):
        plan = self.site / "plans" / (self.world.index["delta." + self.world.sums["A"]].split()[0] + ".txt")
        return {line.split()[2] for line in plan.read_text().splitlines() if line.startswith("part ")}

    def test_answers_of_the_root_side(self):
        app, d = self.ready(), self.device
        part = d.box / max(self.files(".bin"), key=lambda name: (d.box / name).stat().st_size)
        os.truncate(part, part.stat().st_size - 1)
        part.write_bytes(part.read_bytes() + b"\0")  # 받은 뒤 저장장치가 바꿨다. 크기는 같다
        app("install")
        self.answer()
        self.assertEqual((app("show"), self.files(".bin")), (("AVAILABLE", "damaged"), []))
        self.assertEqual(app("download"), ("READY", ""))  # 속성에 남아 있는 옛 답은 다시 받아들이지 않는다
        with open(d.system, "r+b") as f:  # 설치된 system이 서버가 아는 것과 다르다
            f.write(b"changed by hand")
        app("install")
        self.answer()
        self.assertEqual(app("show", "kind", "problem", "download"), ("AVAILABLE", "fetch_full", str(self.whole)))
        app = self.app()
        self.assertEqual(app("download", "kind", "have"), ("READY", str(self.whole)))
        app("install")
        self.answer()
        self.assertEqual((app("show"), d.power_on()), (("RESTART", ""), ("B", True)))

    def test_reason_found_before_the_app_hears_of_the_start(self):
        """켜졌다는 알림은 잠금을 푼 뒤 몇 초 더 있다가 온다. 그 전에 화면을 열어 까닭을 봤어도 까닭은 남아야 한다."""
        app, d = self.ready(), self.device
        app("install")
        self.answer()
        shutil.rmtree(d.root / "props")
        d.worker("boot")  # 순정 첫 단계 init이 이미지를 쓰지 않았다
        app = self.app()
        self.assertEqual((app("show"), app("booted")), (("READY", "not_started"),) * 2)
        shutil.rmtree(d.root / "props")
        d.worker("boot")  # 한 번 더 켜면 지난 일이다
        self.assertEqual(self.app()("booted"), ("READY", ""))

    def test_list_that_changed_after_the_user_saw_it(self):
        app = self.ready()
        path = self.device.box / "update.txt"
        text = path.read_bytes()[:path.read_bytes().index(b"\nsignature.") + 1].replace("첫 줄".encode(), "다른 줄".encode())
        path.write_bytes(text + f"signature.{self.world.key_id}={ota_keys.sign(self.world.key, text)}\n".encode())
        app("install")
        self.assertIn(hashlib.sha256((self.site / "update.txt").read_bytes()).hexdigest(), (self.device.box / "request").read_text())
        self.answer()
        self.assertEqual(app("show"), ("READY", "changed"))

    def test_next_update_waits_for_the_restart(self):
        """업데이트가 끝나고 아직 다시 켜지 않은 동안에는 /data에 이미지가 남아 있어 다음 것을 설치할 수 없다."""
        app, d = self.ready(), self.device
        (d.root / "props").mkdir(exist_ok=True)
        (d.root / "props/ro.npay.image_running").write_text("1")
        (d.root / "props/npay.update.state").write_text("idle")
        self.assertEqual(app("show"), ("READY", ""))  # 단추 하나가 다시 켜고 이어서 설치한다
        app("free 0")
        (d.root / "props/npay.update.state").write_text("failed io 1 0")  # 옮기다가 실패했다. 다시 켜면 이어서 한다
        self.assertEqual(app("show", "problem"), "unfinished")

    def on_image(self, state="idle"):
        """지난 업데이트가 끝났지만 아직 다시 켜지 않은 단말."""
        props = self.device.root / "props"
        props.mkdir(exist_ok=True)
        (props / "ro.npay.image_running").write_text("1")
        (props / "npay.update.state").write_text(state)

    def reboots(self):
        path = self.device.root / "reboots"
        return path.read_text().count("svc power reboot") if path.exists() else 0

    def restarted(self):
        """지난 업데이트를 마치고 켜진 앱. root 쪽은 아직 답하지 않는다."""
        shutil.rmtree(self.device.root / "props")
        app = self.app()
        app("booted")
        return app

    def test_one_press_does_everything(self):
        app, d = self.ready(), self.device
        self.on_image()
        self.assertEqual(app("install"), ("INSTALLING", ""))
        self.assertEqual(app("go", "going"), "true")
        self.answer()
        self.assertEqual((self.reboots(), d.status()), (1, None))  # 다시 켜기만 했다
        app = self.restarted()
        self.assertEqual(app("go", "kind", "going"), ("INSTALLING", "true"))
        self.assertNotIn("request", self.files())
        d.worker("boot")
        self.assertEqual(app("go", "kind", "going"), ("INSTALLING", "true"))
        self.answer()
        self.assertEqual((app("show"), self.reboots()), (("RESTART", ""), 1))
        self.assertEqual(app("go", "going"), "true")
        self.answer()
        self.assertEqual((self.reboots(), d.power_on()), (2, ("B", True)))
        app = self.app()
        app("booted")
        self.assertEqual(app("go", "kind", "going"), ("CURRENT", "false"))  # 마지막 다시 시작은 스스로 하지 않는다
        self.assertNotIn("request", self.files())

    def test_restart_is_asked_once(self):
        """부탁한 뒤 정말 꺼지기까지 몇 초가 걸린다. 그사이에 다시 보아도 '다시 시작하세요'라고 알리지 않고 기다린다."""
        app = self.ready()
        app("install")
        self.answer()
        self.assertEqual(app("go", "going"), "true")
        self.answer()
        self.assertEqual((app("go", "going"), self.reboots()), ("true", 1))
        self.assertNotIn("request", self.files())

    def test_watch(self):
        """예약한 작업을 기다리지 않고 작업 하나 안에서 되풀이해 본다. 끝나면 바로 멈추고, 제한 시간 전에 스스로 그만둔다."""
        app = self.app()
        self.assertEqual(app("watch 3 999", "going"), "false 3")
        self.assertEqual(app("watch 999 2", "going"), "true 2")
        self.assertEqual(app("watch 999 999", "going"), "true 160")

    def test_failed_version_is_not_installed_again(self):
        app, d = self.ready(), self.device
        app("install")
        self.answer()
        app("go")
        self.answer()
        d.power_on(hangs=True)
        self.assertEqual(d.power_on(), ("A", False))
        app = self.app()
        app("booted")
        self.assertEqual(app("go", "kind", "problem", "going"), ("READY", "returned", "false"))
        self.assertNotIn("request", self.files())

    def test_old_press_is_forgotten(self):
        app = self.ready()
        self.on_image()
        app("install")
        self.answer()
        app("late")
        app = self.restarted()
        self.device.worker("boot")
        self.assertEqual(app("go", "kind", "going"), ("READY", "false"))
        self.assertNotIn("request", self.files())

    def test_still_on_the_image_after_the_restart(self):
        app = self.ready()
        self.on_image()
        app("install")
        self.answer()
        self.on_image("failed io 1 0")
        app = self.app()
        app("booted")
        self.assertEqual(app("go", "problem", "going"), ("unfinished", "false"))
        self.assertNotIn("request", self.files())

    def test_alarm_stops_every_restart(self):
        app = self.ready()
        app("alarm 59")
        self.assertEqual(app("install"), ("READY", "alarm_soon"))
        self.assertNotIn("request", self.files())
        app("alarm 61")
        self.assertEqual(app("install"), ("INSTALLING", ""))
        self.answer()
        app("alarm 59")
        self.assertEqual(app("go", "kind", "problem", "going"), ("RESTART", "alarm_soon", "false"))
        self.assertNotIn("request", self.files())
        app("restart")  # 사용자가 직접 누르는 것은 막지 않는다
        self.answer()
        self.assertEqual(self.reboots(), 1)

    def test_alarm_after_the_first_restart(self):
        app = self.ready()
        self.on_image()
        app("install")
        self.answer()
        app = self.restarted()
        self.device.worker("boot")
        app("alarm 30")
        self.assertEqual(app("go", "kind", "problem", "going"), ("READY", "alarm_soon", "false"))
        self.assertNotIn("request", self.files())


BUTTONS = {
    "android/Manifest.java": "package android; public class Manifest { public static class permission { public static final String POST_NOTIFICATIONS = \"notify\"; } }",
    "android/app/Activity.java": """package android.app;
import android.view.View;
/** 창이 없는 대역. 주 스레드는 한 줄짜리 실행기다. */
public class Activity extends android.content.Context {
    public static final java.util.concurrent.ExecutorService MAIN = java.util.concurrent.Executors.newSingleThreadExecutor(r -> new Thread(r, "main thread"));
    protected void onCreate(android.os.Bundle saved) { }
    protected void onStart() { }
    protected void onStop() { }
    protected void onDestroy() { }
    @SuppressWarnings("unchecked") public <T extends View> T findViewById(int id) { return (T) new android.widget.Switch(); }
    public void setContentView(int id) { }
    public View getWindow() { return new View(); }
    public android.view.WindowManager getWindowManager() { return new android.view.WindowManager(); }
    public boolean isInMultiWindowMode() { return false; }
    public void finish() { }
    public void startActivity(android.content.Intent intent) { }
    public void runOnUiThread(Runnable work) { MAIN.execute(work); }
    public int checkSelfPermission(String name) { return Boolean.getBoolean(name) ? 0 : -1; }
    public void requestPermissions(String[] names, int code) { System.out.println("permission " + names[0] + " on " + Thread.currentThread().getName()); }
}""",
    "android/app/AlertDialog.java": """package android.app;
/** 묻자마자 yes 속성대로 답한다. */
public class AlertDialog {
    public interface Click { void onClick(Object dialog, int which); }
    public static class Builder {
        private Click yes;
        public Builder(Activity owner) { }
        public Builder setTitle(int id) { return this; }
        public Builder setMessage(int id) { return this; }
        public Builder setNegativeButton(int id, Click click) { return this; }
        public Builder setPositiveButton(int id, Click click) { yes = click; return this; }
        public void show() { System.out.println("ask"); if (Boolean.getBoolean("yes")) yes.onClick(this, -1); }
    }
}""",
    "android/content/Context.java": "package android.content; public class Context { }",
    "android/content/Intent.java": "package android.content; public class Intent { public Intent(String action) { } }",
    "android/content/pm/PackageManager.java": "package android.content.pm; public class PackageManager { public static final int PERMISSION_GRANTED = 0; }",
    "android/graphics/Insets.java": "package android.graphics; public class Insets { public int left, top, right, bottom; }",
    "android/os/Build.java": "package android.os; public class Build { public static class VERSION { public static String SECURITY_PATCH = \"\"; } }",
    "android/os/Bundle.java": "package android.os; public class Bundle { }",
    "android/os/Handler.java": "package android.os; public class Handler { public Handler(Looper l) { } public void postDelayed(Runnable r, long ms) { } public void removeCallbacks(Runnable r) { } }",
    "android/os/Looper.java": "package android.os; public class Looper { public static Looper getMainLooper() { return null; } }",
    "android/os/storage/StorageManager.java": "package android.os.storage; public class StorageManager { public static final String ACTION_MANAGE_STORAGE = \"\"; }",
    "kr/npay/connect/look/Page.java": "package kr.npay.connect.look; public class Page extends android.view.View { public void hideBack() { } }",
    "android/view/View.java": """package android.view;
public class View {
    public static final int VISIBLE = 0, GONE = 8;
    public interface Insets { WindowInsets apply(View view, WindowInsets insets); }
    public interface Click { void onClick(View view); }
    public void setOnApplyWindowInsetsListener(Insets listener) { }
    public void setOnClickListener(Click listener) { }
    public void setPadding(int left, int top, int right, int bottom) { }
    public void setVisibility(int visibility) { }
    public void setHideOverlayWindows(boolean hide) { }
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
    "android/widget/Switch.java": """package android.widget;
public class Switch extends android.view.View {
    public interface Change { void onChange(Switch s, boolean on); }
    public void setChecked(boolean on) { }
    public void setOnCheckedChangeListener(Change listener) { }
}""",
    "kr/npay/connect/update/R.java": """package kr.npay.connect.update;
class R {
    static class id { static final int page = 0, back = 1, auto = 2; }
    static class layout { static final int update = 0; }
    static class string { static final int ask_install_title = 0, ask_install = 1, ask_install_twice = 8, install = 2, ask_restart_title = 3, ask_restart = 4, ask_restart_new = 5, restart_now = 6, later = 7; }
}""",
    "kr/npay/connect/update/Parts.java": """package kr.npay.connect.update;
/** 화면 뒤의 것들. 부탁받은 일을 한 줄로 적기만 한다. */
class Parts { static void say(String what) { System.out.println(what + " on " + Thread.currentThread().getName()); } }
class State { String patch; }
class Root { static boolean isOnImage() { return false; } }
class Notices { static void clear(android.content.Context c) { } }
class Screen {
    interface Actions { void check(); void download(); void pause(); void install(); void restart(); void freeSpace(); }
    Screen(android.view.View root, Actions act) { }
    void show(State s) { }
}
class UpdateJob {
    static void daily(android.content.Context c) { }
    static void download(android.content.Context c, long bytes) { Parts.say("job"); }
    static void cancelDownload(android.content.Context c) { }
    static void follow(android.content.Context c) { Parts.say("follow"); }
}
class Updater {
    final Saved saved = new Saved();
    static Updater of(android.content.Context c) { return new Updater(); }
    State state() { return new State(); }
    long size() { return 1; }
    void check(Opener net) { }
    interface Opener { Object open(java.net.URL url) throws java.io.IOException; }
    void want() { Parts.say("want"); }
    void pause() { }
    void install() { Parts.say("install"); }
    void restart() { Parts.say("restart"); }
    static class Saved {
        boolean getBoolean(String k, boolean d) { return d; }
        Saved edit() { return this; }
        Saved putBoolean(String k, boolean v) { return this; }
        void apply() { }
    }
}""",
    "kr/npay/connect/update/Press.java": """package kr.npay.connect.update;
public class Press {
    public static void main(String[] a) throws Exception {
        UpdateActivity screen = new UpdateActivity();
        android.app.Activity.MAIN.submit(() -> {
            screen.onCreate(null);
            switch (a[0]) { case "download": screen.download(); break; case "install": screen.install(); break; case "restart": screen.restart(); break; }
        }).get();
        screen.onDestroy();  // 일꾼은 맡은 일을 마치고 끝난다
        Thread.sleep(200);
        android.app.Activity.MAIN.shutdown();
    }
}""",
}


class ButtonsTest(unittest.TestCase):
    """UpdateActivity의 단추가 무엇을 하는지. 화면과 그 뒤의 것들은 대역이다."""

    @classmethod
    def setUpClass(cls):
        javac, cls.java = jdk("javac"), jdk("java")
        if not javac or not cls.java:
            raise unittest.SkipTest("JDK가 없다")
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        tmp = Path(folder.name)
        for name, text in BUTTONS.items():
            path = tmp / "stubs" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        subprocess.run([javac, "--release", "11", "-nowarn", "-Xlint:-options", "-encoding", "UTF-8", "-d", tmp / "app", *(tmp / "stubs").rglob("*.java"),
                        OTA / "app/java/kr/npay/connect/update/UpdateActivity.java"], check=True)
        cls.classes = str(tmp / "app")

    def press(self, button, yes=True, allowed=False):
        """단추를 누르고, 일어난 일을 순서 없이 돌려준다."""
        found = subprocess.run([self.java, "-XX:TieredStopAtLevel=1", f"-Dyes={yes}", f"-Dnotify={allowed}", "-cp", self.classes, "kr.npay.connect.update.Press", button],
                               capture_output=True, text=True, timeout=20)
        self.assertEqual((found.returncode, found.stderr), (0, ""))
        return sorted(line.split(" on ")[0] for line in found.stdout.splitlines()), found.stdout

    def test_asks_to_notify(self):
        """다 받았을 때와 설치가 끝났을 때 알릴 수 있게, 두 단추 모두에서 묻는다. 스스로 받아 둔 업데이트는 '지금 설치'만 누른다.
        데이터를 두고 올라온 단말에는 이미지의 기본 권한이 주어지지 않아서, 묻지 않으면 알림이 하나도 보이지 않는다."""
        self.assertEqual(self.press("download")[0], ["job", "permission notify", "want"])
        did, text = self.press("install")
        self.assertEqual(did, ["ask", "follow", "install", "permission notify"])
        self.assertIn("permission notify on main thread\n", text)

    def test_does_not_ask_twice(self):
        self.assertEqual(self.press("download", allowed=True)[0], ["job", "want"])
        self.assertEqual(self.press("install", allowed=True)[0], ["ask", "follow", "install"])

    def test_later(self):
        """'나중에'를 고르면 아무 일도 하지 않는다."""
        for button in ("install", "restart"):
            self.assertEqual(self.press(button, yes=False)[0], ["ask"])
        self.assertEqual(self.press("restart")[0], ["ask", "restart"])


if __name__ == "__main__":
    unittest.main()
