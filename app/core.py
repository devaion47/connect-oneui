"""Npay Connect 설치 흐름. 터미널(app.cli)과 창(app.gui)이 같은 흐름을 쓴다.

의존성 설치 → 언락 전 백업 → 부트로더 언락 → 순정 백업 → ROM 설치를 차례로 진행한다.
ROM 빌드는 단계가 아니라 따로 하는 작업이다(run_build). ROM 설치가 만든 빌드 중 하나를 고르고, 없으면 그 자리에서 만든다.
단계와, 오래 걸리거나 기기에 쓰는 하위 단계가 끝날 때마다 work/run-state.json에 체크포인트를 남긴다.
기기에 쓰는 명령의 확인 문자열은 채워 주지 않는다. 사용자가 직접 입력한 문자열을 스크립트에 넘긴다.
화면 문구는 모두 i18n 키(app/locales)로 쓴다. macOS·Linux·Windows에서 같은 코드가 돈다.

명령 실행은 app/runner.py(Runner), 1단계 의존성 설치는 app/setup_tools.py(SetupTools), 산출물·도구 폴더는 app/folders.py에 있다.
"""
import json
import os
import re
import shutil
import time
import urllib.request
import zipfile
from pathlib import Path

from . import archive, env, folders
from .folders import check_output_dir, default_output_dir
from .i18n import t
from .runner import Progress, Runner, fmt_bytes, fmt_dur, quiet_run
from .setup_tools import SetupTools
from .ui import Abort, Cancelled

ROOT = env.ROOT
STATE_PATH = ROOT / "work" / "run-state.json"
SESSIONS = ROOT / "work" / "sessions"  # 산출물 폴더를 아직 정하지 않았을 때만 쓴다(Flow.sessions_root)
OUT = ROOT / "out"  # 산출물 폴더를 정하기 전(테스트 등)에만 쓴다.
# 배포본에 든 우리 프로그램과 그 목록(app/scripts/make_release.py). 저장소를 그대로 받은 폴더에는 없다.
PREBUILT = ROOT / "prebuilt" / "prebuilt.json"

STEP_NAMES = ["setup", "dump", "unlock", "backup", "install"]
# ROM 빌드는 설치 단계가 아니라 따로 하는 작업이다(창의 'ROM 빌드' 메뉴, app.cli build).
# 설치 단계에서 만든 빌드 중 하나를 고르고, 없으면 그 자리에서 만든다. 제목은 steps.<이름>.*를 쓴다.
BUILD = "build"
# 이미 One UI 9를 쓰는 단말을 USB로 업데이트하는 일(창의 '단말 업데이트' 메뉴, app.cli update). 이것도 단계가 아니다.
UPDATE = "update"
DOWNLOADS = Path.home() / "Downloads"
FIRMWARE_PARTS = ("AP_X133DXU5CZK3_", "CSC_KOO_X133KOO5CZK3_")  # import_firmware.ARCHIVES와 같다
FIRMWARE_NAME = "SM-X133 KOO X133DXU5CZK3"  # 찾을 때 쓰는 모델, 지역, 버전
FIRMWARE_POLL = 2  # 다운로드 폴더를 다시 보는 간격(초)
FIRMWARE_BYTES = 4 << 30  # 이보다 작은 zip은 열어 보지 않는다
JOBS = {BUILD: 240, UPDATE: 900}  # {이름: 예상 초}. 창 오른쪽 위의 남은 시간에 쓴다
# 제목은 언어가 바뀔 수 있어 키로 둔다. 화면은 step_title()·step_detail()로 읽는다.
STEPS = [(name, f"steps.{name}.title") for name in STEP_NAMES]
BROM_FILES = ["seccfg-before.bin", "stock-vbmeta_a.bin", "emmc_boot1.bin", "emmc_boot2.bin", "emmc_user_full.bin"]
STOCK_FILES = ["lpdump-a.txt", "stock-system_a.img", "device.json"]
# userdata를 뺀 언락 전 백업의 표시 파일(app/scripts/brom_unlock.py의 SKIP_MARKER)과 뒷부분 임시 파일.
SKIP_MARKER = "userdata-skipped.json"
SKIP_PARTS = [SKIP_MARKER, "emmc_user_full.bin.tail"]
WRITE_STEPS = ("unlock", "install")  # 기기에 쓰는 단계(seccfg 언락, A 슬롯 기록)
USER_BYTES = 31272730624
STOCK_SYSTEM_BYTES = 1649479680


def step_title(name):
    return t(f"steps.{name}.title")


def step_detail(name):
    return t(f"steps.{name}.detail")


def has_all(folder, names):
    return folder is not None and all((Path(folder) / n).is_file() for n in names)


def has_any(folder, names):
    return folder is not None and any((Path(folder) / n).exists() for n in names)


def from_other_rom(folder):
    """백업이 다른 ROM(LineageOS 등)을 설치한 뒤의 것인지. 그런 ROM은 vbmeta_a의 검증을 끄고 쓰므로 flags가 0이 아니다."""
    with (Path(folder) / "stock-vbmeta_a.bin").open("rb") as f:
        head = f.read(124)
    return head[:4] == b"AVB0" and any(head[120:124])



class State:
    """체크포인트. 값을 바꿀 때마다 파일에 바로 쓴다."""

    def __init__(self, path=STATE_PATH):
        self.path = Path(path)
        self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        self._save()

    def delete(self, *keys):
        for key in keys:
            self.data.pop(key, None)
        self._save()

    def clear(self):
        self.data = {}
        self.path.unlink(missing_ok=True)

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)



class Flow(Runner, SetupTools):
    def __init__(self, ui, state_path=STATE_PATH):
        self.ui = ui
        self.state = State(state_path)
        self.session = self.session_unzipped = self.serial = self.release = None
        self.installed = False  # 이번 실행에서 ROM을 기록했다(이전 빌드 정리를 묻는다)
        self.password = None
        self.run_start = time.monotonic()
        os.environ["PYTHONUNBUFFERED"] = "1"  # 자식 스크립트의 출력을 바로 보여 준다.
        self.load_state()

    # ------------------------------------------------------------ 상태

    def load_state(self):
        st = self.state
        p = st.get("session")
        self.session = Path(p) if p and Path(p).is_dir() else None
        p = st.get("session_unzipped")
        self.session_unzipped = Path(p) if p and Path(p).is_dir() else None
        self.serial = st.get("serial")
        p = st.get("release")
        self.release = Path(p) if p and (Path(p) / "manifest.json").is_file() else None

    def step_status(self, step):
        return self.state.get(f"step_{step}")

    def next_step(self):
        return self.state.get("next")

    def estimate(self, step):
        """단계의 예상 소요 시간(초). 이미 끝난 하위 단계는 빼고 계산한다."""
        st, s = self.state, self.session
        if step == "setup":
            return 120
        if step == "dump":
            if has_all(s, BROM_FILES + ["SHA256SUMS"]):
                return 60
            if has_all(s, BROM_FILES):
                return 600
            # USER 31GB 읽기 약 80분 + probe. userdata를 빼면 약 11GB라 3분의 1쯤이다.
            return 2100 if st.get("unlock_backup_scope") == "skip_userdata" else 5400
        if step == "unlock":
            if st.get("unlock_mode") == "unlocked" or (s and (s / "seccfg-after.bin").exists()):
                return 120
            return 300
        if step == "backup":
            if st.get("backup_zip"):
                return 60
            return 900 if has_all(s, STOCK_FILES) else 1200
        if step == "install":
            return 600
        return 0

    def report_overall(self, current):
        total = left = 0
        hit = False
        index = cur = 0
        for i, step in enumerate(STEP_NAMES):
            e = self.estimate(step)
            total += e
            if step == current:
                hit, index, cur = True, i, e
            if hit:
                left += e
        fraction = (total - left) / total if total else 0
        self.ui.overall(fraction, index, time.monotonic() - self.run_start, cur, left)

    def report_steps(self, current=None, current_state="running"):
        states = {}
        for step in STEP_NAMES:
            s = self.step_status(step)
            states[step] = current_state if step == current else {"done": "done", "skipped": "skipped"}.get(s, "pending")
        self.ui.steps(states, current)

    # ------------------------------------------------------------ 흐름

    def plan_start(self, mode, start=None):
        """mode: resume·next(체크포인트의 다음 단계), restart, from. 시작할 단계를 돌려준다. 다 끝난 흐름이면 None."""
        if mode == "restart":
            self.state.clear()
            self.load_state()
            return "setup"
        if mode == "from":
            if start not in STEP_NAMES:
                raise Abort(t("flow.unknown_step", step=start))
            return start
        nxt = self.next_step()
        if nxt == "finished":
            return None
        return nxt if nxt in STEP_NAMES else "setup"

    @staticmethod
    def default_output_dir():
        return default_output_dir()

    def ask_output_dir(self):
        """산출물(빌드)과 백업 zip을 둘 폴더. 프로그램 폴더는 새 버전을 받을 때 바뀌므로 그 밖이어야 한다."""
        current = self.state.get("output_dir")
        if current:
            return Path(current)
        while True:
            default = os.environ.get("NPAY_OUTPUT_DIR") or self.default_output_dir()
            try:
                picked = check_output_dir(self.ui.ask_path(t("flow.output.ask"), default, "dir"))
            except Abort as exc:
                self.ui.warn(str(exc))
                continue
            self.state.set("output_dir", str(picked))
            return picked

    def out_root(self):
        """ROM 빌드를 두는 폴더."""
        out = self.state.get("output_dir")
        return Path(out) / "builds" if out else OUT

    def run_flow(self, start, single=False):
        """start 단계부터 진행한다. single이면 그 단계 하나만 하고 체크포인트의 다음을 그다음 단계로 옮긴다
        (창의 '다음' 버튼). 단계마다 진행할지 묻는 질문은 끝까지 이어 갈 때(터미널)만 한다."""
        self.run_start = time.monotonic()
        self.ask_output_dir()
        started = False
        for index, step in enumerate(STEP_NAMES):
            if step == start:
                started = True
            if not started:
                continue
            self.state.set("next", step)
            self.report_steps(step)
            self.ui.heading(t("flow.heading", index=index + 1, total=len(STEP_NAMES), title=step_title(step),
                              detail=step_detail(step)))
            self.report_overall(step)
            if not single and not self.ui.ask(t("flow.step.ask"), True):
                self.state.set(f"step_{step}", "skipped")
                continue
            try:
                result = getattr(self, f"step_{step}")()
            except (Abort, Cancelled):
                self.report_steps(step, "failed")
                raise
            self.state.set(f"step_{step}", "skipped" if result == "skipped" else "done")
            if single and index + 1 < len(STEP_NAMES):
                following = STEP_NAMES[index + 1]
                self.state.set("next", following)
                self.report_steps()
                self.report_overall(following)
                return
        self.state.set("next", "finished")
        self.state.set("finished_at", time.strftime("%Y-%m-%d %H:%M"))
        self.report_steps()
        self.ui.overall(1.0, len(STEP_NAMES) - 1, time.monotonic() - self.run_start, 0, 0)
        self.cleanup()
        parts = [t("flow.finished", elapsed=fmt_dur(time.monotonic() - self.run_start))]
        if self.release:
            parts.append(t("flow.finished.release", release=self.rel(self.release)))
        if self.serial:
            parts.append(t("flow.finished.device", serial=self.serial))
        self.ui.say(" · ".join(parts))

    @staticmethod
    def rel(path):
        try:
            return str(Path(path).relative_to(ROOT))
        except ValueError:
            return str(path)

    # 1. 의존성(step_setup)은 SetupTools(app/setup_tools.py)에 있다.

    # ------------------------------------------------------------ 세션과 기기

    def sessions_root(self):
        """세션 폴더(언락 전 백업, 로그, 순정 복구 파일)를 두는 곳. 산출물 폴더의 sessions/이고, 정하기 전이면 work/sessions다.
        프로그램 폴더 밖이라 새 버전을 받아도 남는다."""
        out = self.state.get("output_dir")
        return Path(out) / "sessions" if out else SESSIONS

    def pick_session(self):
        if self.session:
            return
        default = os.environ.get("NPAY_SESSION") or ""
        z = self.state.get("backup_zip")
        if not default and z and Path(z).is_file():
            default = z
        default = default or str(self.sessions_root() / time.strftime("npay-%Y%m%d-%H%M%S"))
        self.ui.say(t("session_pick.explain"))
        picked = Path(os.path.expanduser(self.ui.ask_path(t("session_pick.question"), default, "dir_or_zip"))).resolve()
        if picked.suffix == ".zip":
            if not picked.is_file():
                raise Abort(t("session_pick.no_zip", path=picked))
            self.unzip_session(picked)
        else:
            picked.mkdir(parents=True, exist_ok=True)
            self.session = picked
        self.state.set("session", str(self.session))
        self.ui.say(t("session_pick.chosen", path=self.session))

    def unzip_session(self, zip_path):
        root = self.sessions_root()
        dest = root / zip_path.stem
        if dest.is_dir():
            self.session = archive.find_session(dest)
        else:
            self.ui.say(t("session_pick.unzip.explain", dest=dest))
            self.need_space(root, 34, t("session_pick.unzip.purpose"))
            if not self.ui.ask(t("session_pick.unzip.ask"), True):
                raise Abort(t("session_pick.unzip.abort"))
            root.mkdir(parents=True, exist_ok=True)
            self.session = self.file_task(t("session_pick.unzip.label"), archive.unzip, zip_path, dest)
        self.session_unzipped = dest
        self.state.set("session_unzipped", str(dest))
        self.state.set("session_zip", str(zip_path))

    def device_serial(self):
        p = self.session / "device.json" if self.session else None
        return json.loads(p.read_text(encoding="utf-8"))["serial"] if p and p.is_file() else None

    def ensure_bootloader(self, known=True):
        """기기를 bootloader fastboot로 들이고 시리얼을 정한다. known이 아니면 백업이나 체크포인트의 단말이 아니어도 되고, 다른
        단말이면 맞는지 물은 뒤 이번에만 쓴다."""
        if not env.runs("fastboot", "--version"):
            raise Abort(t("session_pick.no_fastboot"))
        self.ui.notice(t("session_pick.fastboot.notice"))
        while self.script("enter_fastboot", label=t("session_pick.fastboot.label"), expect=90)[0]:
            if not self.ui.ask(t("session_pick.fastboot.retry"), True):
                raise Abort(t("session_pick.fastboot.failed"))
        rows = [r.split() for r in quiet_run(["fastboot", "devices"], capture_output=True, text=True)
                .stdout.splitlines() if r.strip()]
        if len(rows) != 1:
            raise Abort(t("session_pick.fastboot.not_one", rows=rows))
        found = rows[0][0]
        if not known:
            if self.serial != found and not self.ui.ask(t("session_pick.serial.confirm", serial=found), True):
                raise Abort(t("session_pick.serial.unconfirmed"))
            self.serial = found
            return
        recorded = self.device_serial()
        if recorded and recorded != found:
            raise Abort(t("session_pick.serial.session_mismatch", found=found, recorded=recorded))
        if not self.serial:
            if not self.ui.ask(t("session_pick.serial.confirm", serial=found), True):
                raise Abort(t("session_pick.serial.unconfirmed"))
            self.serial = found
            self.state.set("serial", found)
        elif self.serial != found:
            raise Abort(t("session_pick.serial.checkpoint_mismatch", saved=self.serial, found=found))

    def probe_device(self):
        _, out = self.must(self.script("install_rom", "probe", "--serial", self.serial, capture=True),
                           t("session_pick.probe_failed"))
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    def write_sums(self):
        if (self.session / "SHA256SUMS").exists():
            return
        self.ui.say(t("dump.sums.explain"))
        names = BROM_FILES + ([SKIP_MARKER] if (self.session / SKIP_MARKER).is_file() else [])
        self.file_task(t("dump.sums.label"), archive.write_sums, self.session, names)

    # ------------------------------------------------------------ 2. 언락 전 백업

    def ask_backup_scope(self):
        """언락 전 백업 범위. 전체(기본) 또는 userdata 제외. 고른 값은 체크포인트에 남겨 다음 질문의 기본값으로 쓴다."""
        scopes = ["full", "skip_userdata"]
        saved = self.state.get("unlock_backup_scope")
        self.ui.say(t("dump.scope.explain"))
        if not archive.supports_sparse(self.session):
            self.ui.warn(t("dump.scope.no_sparse", path=self.session))
        choice = self.ui.choose(t("dump.scope.question"), [t("dump.scope.full"), t("dump.scope.skip_userdata")],
                                scopes.index(saved) if saved in scopes else 0)
        self.state.set("unlock_backup_scope", scopes[choice])
        return scopes[choice] == "skip_userdata"

    def step_dump(self):
        self.pick_session()
        s = self.session
        if self.state.get("unlock_backup") == "started" and not has_all(s, BROM_FILES + ["SHA256SUMS"]):
            self.discard_partial_dump(s)

        if has_all(s, BROM_FILES):
            self.ui.say(t("dump.exists"))
            self.must(self.script("brom_unlock", "check", "--session", s), t("dump.check_failed"))
        else:
            if has_any(s, BROM_FILES):
                raise Abort(t("dump.some_files", path=s))
            self.probe_brom(s)
            self.backup_brom(s)
        self.write_sums()
        self.state.set("unlock_backup", "done")

    def discard_partial_dump(self, s):
        """중간에 끊긴 언락 전 백업을 지운다. 백업은 이어 받을 수 없고, 아직 언락 전이므로 지우고 다시 읽어도 잃는 것이 없다."""
        left = [f"{n} ({fmt_bytes((s / n).stat().st_size)})" for n in BROM_FILES if (s / n).exists()]
        self.ui.warn(t("dump.partial.warn", files=", ".join(left)))
        if not self.ui.ask(t("dump.partial.ask"), True):
            raise Abort(t("dump.partial.abort"))
        for n in BROM_FILES + SKIP_PARTS:
            (s / n).unlink(missing_ok=True)

    def probe_brom(self, s):
        """BROM으로 들어가 기기를 확인한다(probe). 한 번 성공하면 체크포인트에 남겨 다시 하지 않는다."""
        if self.state.get("unlock_probe"):
            self.ui.say(t("dump.probe.done_before"))
            return
        self.ui.say(t("dump.probe.explain"))
        self.ui.notice(t("dump.probe.notice"))
        while self.script("brom_unlock", "probe", "--session", s, label=t("dump.probe.label"), expect=90,
                          sudo="mac")[0]:
            self.ui.notice(t("dump.probe.retry_notice"))
            if not self.ui.ask(t("dump.probe.retry"), True):
                raise Abort(t("dump.probe.failed"))
        self.state.set("unlock_probe", True)

    def backup_brom(self, s):
        """백업 범위를 묻고 BROM에서 eMMC를 읽어 언락 전 백업을 만든다."""
        skip = self.ask_backup_scope()
        self.ui.say(t("dump.skip_backup.explain" if skip else "dump.backup.explain"))
        self.ui.notice(t("dump.skip_backup.notice" if skip else "dump.backup.notice"))
        self.need_space(s, 32, t("dump.backup.purpose"))
        if not self.ui.ask(t("dump.backup.ask"), True):
            raise Abort(t("dump.backup.declined"))
        self.state.set("unlock_backup", "started")
        marker = s / SKIP_MARKER

        def total():
            # userdata를 빼면 brom_unlock이 GPT를 읽고 쓴 표시 파일의 오프셋까지가 앞부분이다.
            # 희소 파일이 안 되는 디스크는 그 뒤 0 채우기까지 파일이 USER 전체 크기로 자라므로 끝을 USER 전체로 둔다.
            try:
                skipped = json.loads(marker.read_text(encoding="utf-8"))
                return skipped["offset"] if skipped.get("sparse", True) else USER_BYTES
            except (OSError, ValueError, KeyError):
                return USER_BYTES
        self.must(self.script("brom_unlock", "backup", "--session", s, *(["--skip-userdata"] if skip else []),
                              label=t("dump.backup.label"), expect=1800 if skip else 5100,
                              watch=s / "emmc_user_full.bin", total=total if skip else USER_BYTES, sudo="mac"),
                  t("dump.backup.failed"))

    # ------------------------------------------------------------ 3. 언락

    def confirm_unlocked(self):
        self.ui.say(t("unlock.confirm.explain"))
        self.ensure_bootloader()
        values = self.probe_device()
        if values.get("unlocked") != "yes" or values.get("secure") != "no":
            raise Abort(t("unlock.confirm.failed"))
        self.ui.say(t("unlock.confirm.ok"))
        self.state.set("unlock_confirmed", True)

    def step_unlock(self):
        self.pick_session()
        s = self.session
        if (s / "seccfg-after.bin").exists():
            self.ui.say(t("unlock.recorded"))
            self.must(self.script("brom_unlock", "check", "--session", s), t("unlock.recorded.check_failed"))
            if not self.state.get("unlock_confirmed"):
                self.confirm_unlocked()
            return
        mode = self.state.get("unlock_mode")
        if mode:
            self.ui.say(t("unlock.mode.saved", mode=t(f"unlock.mode.{mode}")))
        else:
            choice = self.ui.choose(t("unlock.mode.question"), [
                t("unlock.choice.locked"), t("unlock.choice.unlocked"), t("unlock.choice.unknown")])
            if choice == 2:
                self.ensure_bootloader()
                value = self.probe_device().get("unlocked")
                if value not in ("yes", "no"):
                    raise Abort(t("unlock.mode.read_failed"))
                mode = "unlocked" if value == "yes" else "locked"
            else:
                mode = "locked" if choice == 0 else "unlocked"
            self.state.set("unlock_mode", mode)
        if mode == "unlocked":
            self.ui.say(t("unlock.already"))
            return
        if not has_all(s, BROM_FILES + ["SHA256SUMS"]):
            raise Abort(t("unlock.need_dump"))
        self.ui.say(t("unlock.write.explain"))
        typed = self.confirm_write("UNLOCK-SECCFG", t("unlock.write.detail"))
        self.ui.notice(t("unlock.write.notice"))
        self.must(self.script("brom_unlock", "unlock", "--session", s, "--confirm", typed, label=t("unlock.write.label"),
                              expect=90, sudo="mac", cancellable=False), t("unlock.write.failed"))
        self.confirm_unlocked()

    # ------------------------------------------------------------ 4. 순정 백업

    def archive_backup(self, fresh):
        z = self.state.get("backup_zip")
        if z and Path(z).is_file():
            self.ui.say(t("backup.zip.existing", path=z))
            return
        self.serial = self.serial or self.device_serial()
        if not self.serial:
            raise Abort(t("backup.no_serial"))
        default = True
        if self.session_unzipped and not fresh:
            self.ui.say(t("backup.zip.from_zip", zip=self.state.get("session_zip")))
            default = False
        if not self.ui.ask(t("backup.zip.ask", serial=self.serial), default):
            return
        folder = self.ask_output_dir() / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / f"npay-connect-{self.serial}.zip"
        if dest.exists():
            self.ui.say(t("backup.zip.already", path=dest))
        else:
            self.need_space(folder, 6, t("backup.zip.purpose"))
            self.ui.say(t("backup.zip.verify_explain"))
            packing = Progress(self.ui, t("backup.zip.packing"), True)
            checking = Progress(self.ui, t("backup.zip.checking"), True, after=packing)
            ok = False
            try:
                archive.make_zip(self.session, dest, packing, checking)
                ok = True
            except (OSError, ValueError, zipfile.BadZipFile) as exc:
                raise Abort(str(exc)) from exc
            finally:
                packing.finish(ok)
                checking.finish(ok)
        self.state.set("backup_zip", str(dest))
        self.ui.say(t("backup.zip.done", path=dest))

    def step_backup(self):
        self.pick_session()
        s = self.session
        if not has_all(s, BROM_FILES):
            raise Abort(t("backup.need_dump"))
        if from_other_rom(s):
            self.ui.warn(t("backup.other_rom"))
        self.serial = self.serial or self.device_serial()
        if has_all(s, STOCK_FILES):
            self.ui.say(t("backup.stock.exists"))
            self.archive_backup(fresh=False)
            return
        if has_any(s, STOCK_FILES):
            raise Abort(t("backup.stock.some", path=s))
        if not (s / "SHA256SUMS").exists():
            self.ui.say(t("backup.sums.missing"))
            if not self.ui.ask(t("backup.sums.ask"), False):
                raise Abort(t("backup.sums.abort"))
            self.write_sums()
        if not self.serial:
            self.ui.say(t("backup.serial.read"))
            self.ensure_bootloader()
        self.need_space(s, 2, "stock-system_a.img")
        self.must(self.script("stock_backup", "--session", s, "--serial", self.serial, label=t("backup.stock.label"),
                              expect=240, watch=s / "stock-system_a.img", total=STOCK_SYSTEM_BYTES),
                  t("backup.stock.failed"))
        self.archive_backup(fresh=True)

    # ------------------------------------------------------------ ROM 빌드

    @staticmethod
    def release_label(path, manifest, when):
        """빌드 목록의 한 줄: 이름(폴더), 버전, 진단용인지, 만든 시각."""
        extras = [t("build.release.version", version=(manifest.get("ota") or {}).get("version", "?"))]
        if (manifest.get("options") or {}).get("boot_debug"):
            extras.append(t("build.release.boot_debug"))
        return t("build.release.row", name=Path(path).name, extras=", ".join(extras), when=when)

    @staticmethod
    def release_choice(path, manifest, when):
        """설치할 빌드 목록의 한 칸: 첫 줄은 이름, 둘째 줄은 버전·만든 시각."""
        name, _, rest = Flow.release_label(path, manifest, when).partition(" — ")
        return f"{name}\n{rest.replace(', ', ' · ')}"

    def pick_release(self):
        """설치에 쓸 빌드를 고른다. 만든 빌드 목록 끝에 '새로 빌드하기'를 두고(기본값은 마지막으로 쓴 빌드),
        빌드가 하나도 없으면 지금 만들지 묻는다. 고른(만든) 빌드가 있으면 True."""
        rows = archive.releases(self.out_root())
        if not rows:
            if not self.ui.ask(t("build.none.ask"), True, labels=(t("build.none.yes"), t("common.no"))):
                return False
            self.build_rom()
            return True
        paths = [p for p, _, _ in rows]
        current = next((p for p in paths if self.release and p.resolve() == Path(self.release).resolve()), None)
        installed = self.state.get("installed_release")
        options = [self.release_choice(*r) + (t("build.release.installed") if str(r[0]) == installed else "")
                   for r in rows] + [t("build.release.new")]
        choice = self.ui.choose(t("build.release.choose"), options, paths.index(current) if current else 0)
        if choice == len(rows):
            self.build_rom()
            return True
        self.release = paths[choice]
        self.state.set("release", str(self.release))
        return True

    def prebuilt(self):
        """배포본에 든 우리 프로그램의 목록(prebuilt.json). 저장소를 그대로 받은 폴더에는 없어 빌드할 수 없다."""
        try:
            return json.loads(PREBUILT.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Abort(t("build.no_prebuilt")) from exc

    @staticmethod
    def newest_version(ota):
        """릴리즈에 올라온 업데이트의 버전. 알 수 없으면(인터넷 없음 등) 0이다. 알리는 데만 쓰므로 서명은 확인하지 않는다."""
        try:
            with urllib.request.urlopen(ota["server"] + "update.txt", timeout=8) as reply:
                text = reply.read(1 << 16).decode("utf-8")
        except (OSError, ValueError):
            return 0
        found = re.search(r"(?m)^version=([0-9]{1,16})$", text)
        return int(found[1]) if found else 0

    def check_new_version(self, ota):
        """새 배포본이 있으면 만들기 전에 알린다. 받는 일은 실행기가 한다."""
        newest = self.newest_version(ota)
        if newest > ota["version"] and not self.ui.ask(t("build.new_version.ask", newest=newest, version=ota["version"]), False,
                                                       labels=(t("build.new_version.go"), t("common.stop"))):
            raise Cancelled()

    @staticmethod
    def find_firmware():
        """다운로드 폴더에 있는 펌웨어 zip. 큰 zip의 파일 목록만 보고, 여러 개면 가장 나중에 받은 것이다. 없으면 None."""
        found = []
        try:
            for path in DOWNLOADS.glob("*.zip"):
                try:
                    info = path.stat()
                    if info.st_size < FIRMWARE_BYTES:
                        continue
                    with zipfile.ZipFile(path) as z:
                        names = [n.rsplit("/", 1)[-1] for n in z.namelist()]
                except (OSError, zipfile.BadZipFile):  # 받는 중이거나 읽을 수 없는 파일
                    continue
                if all(any(n.startswith(part) for n in names) for part in FIRMWARE_PARTS):
                    found.append((info.st_mtime, path))
        except OSError:  # macOS에서 다운로드 폴더의 접근을 거절했다
            return None
        return max(found)[1] if found else None

    def wait_firmware(self):
        """사용자가 브라우저로 펌웨어를 받는 동안 다운로드 폴더를 지켜본다. 다 받은 zip만 목록이 읽혀서 받는 중인 파일은 잡히지 않는다."""
        self.ui.copy(FIRMWARE_NAME)
        self.ui.notice(t("build.firmware.waiting", name=FIRMWARE_NAME, path=DOWNLOADS))
        self.ui.busy(True)
        while not (found := self.find_firmware()):
            if self.ui.cancel_requested():
                raise Cancelled()
            time.sleep(FIRMWARE_POLL)
        self.ui.say(t("build.firmware.arrived", path=found))
        return str(found)

    def pick_firmware(self):
        """사용자가 가진 삼성 펌웨어 zip으로 만든 베이스 이미지. 빌드하지 못해 남은 이미지가 있으면 다시 쓸지 묻는다."""
        image = folders.BASE_DIR / "oneui-9.img"
        if image.exists() and self.ui.choose(t("build.base.question", path=self.rel(image)),
                                             [t("build.base.use"), t("build.base.rebuild")], 0) == 0:
            return image
        found = self.find_firmware()
        if found:
            answer = self.ui.ask_path(t("build.firmware.found"), str(found), "file")
        elif self.ui.choose(t("build.firmware.none"), [t("build.firmware.wait"), t("build.firmware.pick")], 0) == 0:
            answer = self.wait_firmware()
        else:
            answer = self.ui.ask_path(t("build.firmware.file"), "", "file")
        firmware = Path(os.path.expanduser(answer)).resolve()
        if not firmware.is_file():
            raise Abort(t("build.firmware.missing", path=firmware))
        temporary = image.with_name(image.name + ".tmp")  # Windows에서는 멈춘 스크립트가 지우지 못하고 끝난다(약 14GB)
        shutil.rmtree(temporary, ignore_errors=True)
        self.need_space(folders.BASE_DIR, 16, t("build.firmware.purpose"))
        image.unlink(missing_ok=True)
        try:
            rc, out = self.script("import_firmware", firmware, "--out", image, label=t("build.firmware.label"), expect=90, capture=True)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)
        if rc:  # 창의 안내에는 기록이 보이지 않아, 스크립트가 마지막에 쓴 까닭을 함께 알린다
            raise Abort(" ".join([t("build.firmware.failed"), *out.strip().splitlines()[-1:]]))
        return image

    def run_build(self):
        """'ROM 빌드' 메뉴(app.cli build): 설치 단계와 따로 새 빌드를 하나 만든다. 체크포인트의 단계는 건드리지 않는다."""
        self.run_start = time.monotonic()
        self.ask_output_dir()
        self.report_steps()
        self.ui.heading(t("build.heading", title=step_title(BUILD), detail=step_detail(BUILD)))
        self.build_rom()

    def build_rom(self):
        """펌웨어 zip으로 새 빌드를 만든다. 고를 것은 없다. 만든 빌드를 설치에 쓸 빌드(release)로 정하고 경로를 돌려준다."""
        ota = self.prebuilt()["ota"]
        env.refresh()
        self.check_new_version(ota)
        self.ui.warn(t("build.notice"))
        base = self.pick_firmware()
        out = self.out_root() / f"oneui-9-{ota['version']}"
        if out.exists():
            out = out.with_name(out.name + time.strftime("-%H%M%S"))
        self.out_root().mkdir(parents=True, exist_ok=True)
        self.need_space(self.out_root(), 6, t("build.space.purpose"))
        try:
            rc, text = self.script("build_rom", "--base", base, "--out", out, label=t("build.label"), expect=120, capture=True)
        finally:  # Windows에서는 멈춘 스크립트가 임시 폴더(build_rom.work_folder)를 지우지 못하고 끝난다
            shutil.rmtree(out.with_name(f".{out.name}.tmp"), ignore_errors=True)
        if rc:
            self.ui.say(t("build.failed.keep_image", path=self.rel(base)))
            raise Abort(" ".join([t("build.failed"), *text.strip().splitlines()[-1:]]))
        self.release = out
        self.state.set("release", str(out))
        base.unlink()
        self.ui.say(t("build.cleanup", path=self.rel(base)))
        self.ui.say(t("build.done", path=self.rel(out)))
        return out

    # ------------------------------------------------------------ 5. 설치

    def release_manifest(self):
        try:
            return json.loads((Path(self.release) / "manifest.json").read_text(encoding="utf-8")) or {}
        except (OSError, ValueError, TypeError):
            return {}

    def ask_install_action(self):
        """업데이트(userdata 유지), 새로 설치, 순정 복구 중 하나와 거기에 쓸 빌드를 고른다. 순정 복구는 백업만 쓰므로 빌드를 묻지 않는다.
        설치한 기록이 없으면 업데이트할 수 있는 단말인지 알 수 없다고 알린다."""
        choice = self.ui.choose(t("install.action.question"), [
            t("install.action.update"), t("install.action.install"), t("install.action.restore")],
            0 if self.state.get("installed_release") else 1)
        action = ["update", "install", "restore"][choice]
        if action != "restore" and not self.pick_release():  # 만든 빌드 중 고르거나, 없으면 지금 만든다
            raise Abort(t("install.need_build", path=self.out_root()))
        if action == "update" and not self.state.get("installed_release"):
            self.ui.warn(t("install.update.unknown"))
        return action

    def take_boot_log(self):
        """진단용 빌드가 켜졌는지 묻고, 아니면 단말에 남은 기록을 BROM으로 읽어 온다(읽기만).
        답하지 않았거나 읽지 못했으면 체크포인트에 남아, 다음에 이 단계가 단말을 건드리기 전에 다시 묻는다."""
        if not self.state.get("boot_log"):
            return
        if not self.ui.ask(t("install.boot_log.ask"), True, labels=(t("install.boot_log.started"), t("install.boot_log.take"))):
            folder = self.ask_output_dir() / "bootlogs" / time.strftime("%Y%m%d-%H%M%S")
            folder.mkdir(parents=True, exist_ok=True)
            self.ui.notice(t("install.boot_log.notice"))
            while self.script("brom_unlock", "logs", "--session", folder, label=t("install.boot_log.label"), expect=90, sudo="mac")[0]:
                self.ui.notice(t("dump.probe.retry_notice"))
                if not self.ui.ask(t("install.boot_log.retry"), True):
                    return
            self.ui.say(t("install.boot_log.done", path=folder))
        self.state.delete("boot_log")

    def pick_backup(self):
        """설치에 쓸 순정 백업을 고른다. 쓰기 전에 단말을 확인하고 되돌릴 때도 쓰므로 다 있어야 한다."""
        self.pick_session()
        if not has_all(self.session, BROM_FILES + STOCK_FILES + ["SHA256SUMS"]):
            raise Abort(t("install.need_backup"))

    def step_install(self):
        self.pick_backup()
        self.take_boot_log()
        self.write_rom(self.ask_install_action())

    def pick_update(self):
        """업데이트에 쓸 이 도구 버전의 빌드. 만들어 둔 것이 있으면 그것을 쓰고, 없으면 펌웨어 zip으로 만든다."""
        ota = self.prebuilt()["ota"]
        for path, manifest, _when in archive.releases(self.out_root()):
            if (manifest.get("ota") or {}).get("version") == ota["version"]:
                self.check_new_version(ota)
                self.ui.say(t("update.reuse", path=self.rel(path)))
                self.release = path
                self.state.set("release", str(path))
                return
        self.build_rom()

    def run_update(self):
        """'단말 업데이트' 메뉴(app.cli update): 필요한 도구를 확인하고, 이 버전의 이미지를 만들어 데이터를 둔 채 쓴다.
        순정 백업은 쓰지 않는다. 체크포인트의 단계는 건드리지 않는다. 단말에 쓰기 직전의 확인은 설치 단계와 같다."""
        self.run_start = time.monotonic()
        self.ask_output_dir()
        self.report_steps()
        self.ui.heading(t("build.heading", title=step_title(UPDATE), detail=step_detail(UPDATE)))
        if not self.ui.ask(t("update.ask"), True, labels=(t("update.start"), t("common.stop"))):
            raise Cancelled()
        self.step_setup()
        # 이 컴퓨터로 설치한 기록이 없으면 다른 ROM일 수 있다. 데이터를 둔 채 바꾸면 켜지지 않으므로 먼저 묻는다
        if not (self.state.get("installed_release") or (self.session and (self.session / "installed.json").is_file())) \
                and not self.ui.ask(t("update.unknown"), False, danger=True, labels=(t("update.installed"), t("common.no"))):
            raise Abort(t("update.not_oneui"))
        self.pick_update()
        self.write_rom("update", backups=False)

    def write_rom(self, action, backups=True):
        """단말을 bootloader로 들여 백업·이미지와 대조하고, 확인을 받은 뒤 쓴다. action은 update, install, restore.
        backups가 아니면 백업 없이 update만 한다."""
        s = self.session
        given = ("--backups", s) if backups else ()
        if backups and from_other_rom(s):
            self.ui.warn(t("install.restore.other_rom" if action == "restore" else "backup.other_rom"))
        self.ensure_bootloader(known=backups)
        values = self.probe_device()
        self.ui.say(" · ".join(f"{k}={v}" for k, v in values.items()))
        if action != "restore":  # restore는 쓰기 전에 스스로 백업과 단말을 확인한다
            if backups:
                self.ui.say(t("install.preflight.explain"))
            self.must(self.script("install_rom", "preflight", "--serial", self.serial, *given, "--release",
                                  self.release, label=t("install.preflight.label"), expect=240), t("install.preflight.failed"))
        expected = {"update": "KEEP-USERDATA:", "install": "ERASE-USERDATA:", "restore": "RESTORE-A:"}[action] + self.serial
        typed = self.confirm_write(expected, t(f"install.detail.{action}" if backups else "update.detail"))
        self.state.set("install_action", action)
        if action == "restore":
            self.must(self.script("install_rom", "restore", "--serial", self.serial, "--backups", s, "--confirm", typed,
                                  label=t("install.restore.label"), expect=600, cancellable=False),
                      t("install.restore.failed"))
            self.state.delete("installed_release", "boot_log")  # 순정으로 돌아갔다
            self.ui.say(t("install.restore.done"))
            return
        # 백업 해시 대조(쓰기·복구용 약 1.7GB, 통과한 파일은 기억) 뒤 system 기록(약 3분), vbmeta 기록, 재부팅.
        self.must(self.script("install_rom", action, "--serial", self.serial, *given, "--release",
                              self.release, "--confirm", typed, label=action, expect=600, cancellable=False),
                  t("install.write.failed", action=action))
        self.state.set("installed_release", str(self.release))  # 빌드 목록의 '마지막으로 설치함'
        self.state.set("boot_log", bool((self.release_manifest().get("options") or {}).get("boot_debug")))
        self.installed = True
        self.ui.say(t("install.done"))
        self.take_boot_log()

    # ------------------------------------------------------------ 정리

    def cleanup(self):
        if self.session_unzipped and self.session_unzipped.is_dir():
            if self.ui.ask(t("flow.cleanup.unzipped", path=self.session_unzipped), True):
                shutil.rmtree(self.session_unzipped)
                self.state.delete("session", "session_unzipped")
                self.ui.say(t("flow.cleanup.deleted"))
        elif self.session and self.session.is_dir() and self.state.get("backup_zip") \
                and Path(self.state.get("backup_zip")).is_file():
            if self.ui.ask(t("flow.cleanup.session", path=self.session, zip=self.state.get("backup_zip")), False):
                shutil.rmtree(self.session)
                self.state.delete("session")
                self.ui.say(t("flow.cleanup.session_deleted"))
        if not (self.installed and self.release):
            return
        for d in sorted(self.out_root().glob("*")):
            if d.is_dir() and d != self.release and \
                    self.ui.ask(t("flow.cleanup.build", release=self.rel(self.release), path=self.rel(d)), False):
                shutil.rmtree(d)
                self.ui.say(t("flow.cleanup.deleted"))
