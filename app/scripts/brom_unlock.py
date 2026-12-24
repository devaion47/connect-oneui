#!/usr/bin/env python3
"""Npay Connect를 Preloader에서 BROM·DA로 내려 언락 전 백업과 seccfg 언락을 한다.

mtkclient가 설치된 Python으로 실행한다. 2026-12 macOS 실기기에서 확인한 경로이며
macOS에서는 BROM 단계의 USB 접근에 root가 필요하다.
"""
import argparse
import contextlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.archive import set_size, set_sparse, supports_sparse  # noqa: E402
from app.i18n import t  # noqa: E402
from ext4img import Ext4Image  # noqa: E402
from f2fs import MAGIC as F2FS_MAGIC, F2fs  # noqa: E402

USER_SIZE = 0x748000000
BOOT_SIZE = 0x400000
CONFIRM = "UNLOCK-SECCFG"
CRASH_ATTEMPTS = 3
BACKUP_FILES = ("seccfg-before.bin", "stock-vbmeta_a.bin", "emmc_boot1.bin", "emmc_boot2.bin",
                "emmc_user_full.bin")
# --skip-userdata로 받으면 USER 사본의 userdata 구간은 읽지 않고 0(희소 파일의 빈 곳)으로 둔다.
# 크기와 GPT는 전체 사본과 같아서 뒤 단계(순정 백업, 설치 전 확인)가 그대로 쓴다. 이 표시 파일이 그 구간을 적는다.
SKIP_MARKER = "userdata-skipped.json"
SKIP_PARTITION = "userdata"
SKIP_ENV = "NPAY_SKIP_USERDATA"
COMMANDS = {
    "probe": ["printgpt"],
    # boot1·boot2는 길이를 주지 않으면 mtkclient가 USER 크기로 읽으려 한다.
    "backup": ["printgpt",
               "r seccfg ./seccfg-before.bin",
               "r vbmeta_a ./stock-vbmeta_a.bin",
               f"rf ./emmc_boot1.bin --parttype boot1 --length {BOOT_SIZE:#x}",
               f"rf ./emmc_boot2.bin --parttype boot2 --length {BOOT_SIZE:#x}",
               "rf ./emmc_user_full.bin"],
    "unlock": ["da seccfg unlock",
               "r seccfg ./seccfg-after.bin"],
    # metadata에는 진단용 빌드의 기록(npay-log)이, expdb에는 부트로더와 커널이 멈출 때의 기록이 남는다.
    "logs": ["r metadata ./metadata.bin",
             "r expdb ./expdb.bin"],
}


def require(ok, message):
    print(t("brom_unlock.check.ok" if ok else "brom_unlock.check.fail", item=message))
    if not ok:
        sys.exit(1)


def region(image, offset, length):
    with open(image, "rb") as rf:
        rf.seek(offset)
        return rf.read(length)


def seccfg_state(data):
    magic, version, size, lock, verity, _runtime, end = struct.unpack_from("<7I", data)
    if (magic, version, size, end) != (0x4D4D4D4D, 4, 0x3C, 0x45454545):
        raise ValueError(t("brom_unlock.seccfg.not_v4"))
    return lock, verity


def gpt_partitions(image):
    """USER 사본의 기본 GPT를 CRC까지 확인하고 {이름: (오프셋, 길이)}와 백업 헤더 LBA를 돌려준다."""
    head = region(image, 0x200, 0x200)
    signature, _revision, size, crc = struct.unpack_from("<8sIII", head)
    backup_lba, = struct.unpack_from("<Q", head, 32)
    entries_lba, count, entry_size, entries_crc = struct.unpack_from("<QIII", head, 72)
    if signature != b"EFI PART" or not 92 <= size <= 0x200:
        raise ValueError(t("brom_unlock.gpt.no_header"))
    if zlib.crc32(head[:16] + bytes(4) + head[20:size]) != crc:
        raise ValueError(t("brom_unlock.gpt.header_crc"))
    if entry_size != 128 or not 0 < count <= 256:
        raise ValueError(t("brom_unlock.gpt.entry_format"))
    entries = region(image, entries_lba * 512, count * entry_size)
    if zlib.crc32(entries) != entries_crc:
        raise ValueError(t("brom_unlock.gpt.entry_crc"))
    partitions = {}
    for i in range(0, len(entries), entry_size):
        entry = entries[i:i + entry_size]
        if any(entry[:16]):
            first, last = struct.unpack_from("<QQ", entry, 32)
            partitions[entry[56:].decode("utf-16le").rstrip("\0")] = (first * 512, (last - first + 1) * 512)
    return partitions, backup_lba


def check_backup(session, expect_lock=None):
    """기기에 접근하지 않고 세션 폴더의 백업 파일만 읽어 확인한다."""
    user = session / "emmc_user_full.bin"
    before = session / "seccfg-before.bin"
    vbmeta = session / "stock-vbmeta_a.bin"
    for name in ("emmc_boot1.bin", "emmc_boot2.bin"):
        path = session / name
        require(path.is_file() and path.stat().st_size == BOOT_SIZE, t("brom_unlock.item.size", name=name, size=f"{BOOT_SIZE:,}"))
        require(region(path, 0, 9) == b"EMMC_BOOT", t("brom_unlock.item.boot_header", name=name))
    require(user.is_file() and user.stat().st_size == USER_SIZE, t("brom_unlock.item.size", name="emmc_user_full.bin", size=f"{USER_SIZE:,}"))
    partitions, backup_lba = gpt_partitions(user)
    require(True, t("brom_unlock.item.gpt", count=len(partitions)))
    require((backup_lba + 1) * 512 == USER_SIZE and region(user, USER_SIZE - 0x200, 8) == b"EFI PART",
            t("brom_unlock.item.backup_gpt"))
    require("seccfg" in partitions and "vbmeta_a" in partitions, t("brom_unlock.item.partitions"))
    lock, verity = seccfg_state(before.read_bytes())
    require(True, t("brom_unlock.item.seccfg_state", file="seccfg-before.bin", lock=lock, verity=verity))
    require(region(user, *partitions["seccfg"]) == before.read_bytes(),
            t("brom_unlock.item.seccfg_match"))
    require(vbmeta.read_bytes()[:4] == b"AVB0", t("brom_unlock.item.vbmeta_header"))
    require(region(user, *partitions["vbmeta_a"]) == vbmeta.read_bytes(),
            t("brom_unlock.item.vbmeta_match"))
    require(any(session.glob("preloader_*.bin")), t("brom_unlock.item.preloader"))
    marker = session / SKIP_MARKER
    if marker.exists():
        skipped = json.loads(marker.read_text(encoding="utf-8"))
        want = partitions.get(SKIP_PARTITION)
        require(skipped.get("partition") == SKIP_PARTITION and want is not None
                and (skipped.get("offset"), skipped.get("length")) == want,
                t("brom_unlock.item.userdata_skipped", size=f"{want[1] if want else 0:,}"))
    if expect_lock is not None:
        require((lock, verity) == expect_lock, t("brom_unlock.item.before_state", lock=expect_lock[0], verity=expect_lock[1]))


def check_unlocked(session):
    before = (session / "seccfg-before.bin").read_bytes()
    after = (session / "seccfg-after.bin").read_bytes()
    lock, verity = seccfg_state(after)
    require((lock, verity) == (3, 0), t("brom_unlock.item.seccfg_state", file="seccfg-after.bin", lock=lock, verity=verity))
    require(len(after) == len(before) and after[:0xC] == before[:0xC] and after[0x3C:] == before[0x3C:],
            t("brom_unlock.item.after_rest"))


def give_back(session):
    """sudo로 만든 파일을 사용자의 것으로 돌려준다."""
    if os.environ.get("SUDO_UID"):
        owner = int(os.environ["SUDO_UID"]), int(os.environ.get("SUDO_GID", -1))
        for path in (session, *session.rglob("*")):
            os.chown(path, *owner)


def device_stage(session, phase, expect_seccfg=None, skip_userdata=False):
    """한 DA 세션에서 명령 목록을 실행하고 출력을 세션 폴더의 로그에도 남긴다."""
    if sys.platform == "darwin" and os.geteuid() != 0:
        sys.exit(t("brom_unlock.need_sudo"))
    (session / ".state").unlink(missing_ok=True)  # 이전 DA 세션의 상태로 재접속을 시도하지 않게 한다.
    log = session / f"{phase}-{time.strftime('%Y%m%d-%H%M%S')}.log"
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as commands:
        commands.write("\n".join(COMMANDS[phase]) + "\n")
    argv = [sys.executable, str(Path(__file__).resolve()), "_mtk", commands.name]
    if expect_seccfg:
        argv.append(str(expect_seccfg.resolve()))
    print(t("brom_unlock.log_path", path=log))
    print(t("brom_unlock.replug"), flush=True)
    try:
        with open(log, "wb") as out, subprocess.Popen(
                argv, cwd=session, env=dict(os.environ, PYTHONUNBUFFERED="1", **{SKIP_ENV: "1" if skip_userdata else ""}),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
            started, line_start = time.monotonic(), True
            while True:
                chunk = proc.stdout.read1(4096)
                if not chunk:
                    break
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                # 로그에는 줄마다 경과 시간을 붙인다. crash 뒤 재열거까지 걸린 시간으로 BROM 진입과
                # 일반 재부팅을 구분할 근거를 남긴다. \r로 덮어쓰는 진행 표시는 그대로 둔다.
                for part in chunk.splitlines(keepends=True):
                    if line_start:
                        out.write(f"[{time.monotonic() - started:8.2f}s] ".encode())
                    out.write(part)
                    line_start = part.endswith(b"\n")
    finally:
        os.unlink(commands.name)
        give_back(session)
    if proc.returncode:
        print(t("brom_unlock.mtk_exit", code=proc.returncode))
    return proc.returncode


def open_metadata(image):
    """metadata 사본을 읽기만 하게 연다. 파일 시스템은 순정 fstab이 정한 것이다(확인한 단말은 F2FS)."""
    data = image.read_bytes()
    if data[1024:1028] == F2FS_MAGIC:
        return contextlib.nullcontext(F2fs(SimpleNamespace(at=lambda at, n: data[at:at + n].ljust(n, b"\0"))))
    return Ext4Image(image, read_only=True)


def save_boot_log(folder):
    """metadata 사본에서 진단용 빌드가 남긴 /npay-log만 꺼낸다. 없거나 읽지 못한 것은 사본에만 남는다."""
    image, log = folder / "metadata.bin", folder / "npay-log"
    if not image.is_file():
        sys.exit(t("brom_unlock.logs.failed"))
    try:
        with open_metadata(image) as fs:
            for boot in fs.listdir("/npay-log"):
                (log / boot).mkdir(parents=True, exist_ok=True)
                for name in fs.listdir(f"/npay-log/{boot}"):
                    try:
                        (log / boot / name).write_bytes(fs.read(f"/npay-log/{boot}/{name}"))
                    except ValueError:  # 쓰던 중에 전원이 끊긴 파일
                        print(t("brom_unlock.logs.unreadable", name=f"{boot}/{name}"))
        print(t("brom_unlock.logs.saved", path=log))
    except ValueError:
        print(t("brom_unlock.logs.none", path=image))
    give_back(folder)


def fill_zeros(out, start, end, chunk=64 << 20, every=1 << 30):
    """out의 start부터 end까지 0을 쓴다. 1GiB마다 진행을 한 줄씩 알린다."""
    print(t("brom_unlock.skip.filling", total=f"{(end - start) / (1 << 30):.1f}"), flush=True)
    out.seek(start)
    zeros = bytes(chunk)
    done, shown = 0, 0
    while done < end - start:
        n = min(chunk, end - start - done)
        out.write(zeros if n == chunk else bytes(n))
        done += n
        if done - shown >= every or done == end - start:
            shown = done
            print(t("brom_unlock.skip.filled", done=f"{done / (1 << 30):.1f}", total=f"{(end - start) / (1 << 30):.1f}"),
                  flush=True)


def dump_user_without_userdata(handler, filename):
    """USER 전체 대신 userdata 앞과 뒤만 읽어, 같은 크기에 userdata 구간만 0인 사본을 만든다.
    앞부분은 사본에 바로 받고(진행 막대가 이 파일 크기를 본다), 뒷부분은 따로 받아 제자리에 붙인다.
    희소 파일이 되는 파일 시스템(APFS·ext4·NTFS)은 그 구간을 비워 두고 바로 끝난다(NTFS는 희소 표시를 먼저 한다).
    안 되는 곳(exFAT 등)은 파일 시스템이 말없이 0을 써 채워 멈춘 듯 보이므로, 직접 조금씩 채우며 진행을 알린다."""
    _data, gpt = handler.mtk.daloader.get_gpt()
    found = [p for p in (gpt.partentries if gpt else []) if p.name == SKIP_PARTITION]
    if len(found) != 1:
        handler.error(t("brom_unlock.skip.no_partition", name=SKIP_PARTITION))
        sys.exit(6)
    page = handler.config.pagesize
    start, length = found[0].sector * page, found[0].sectors * page
    end, size = start + length, handler.mtk.daloader.daconfig.storage.flashsize
    if not 0 < start < end <= size:
        handler.error(t("brom_unlock.skip.no_partition", name=SKIP_PARTITION))
        sys.exit(6)
    sparse = supports_sparse(Path(filename).resolve().parent)
    # 표시 파일을 먼저 쓴다. 설치 도우미가 이 값으로 진행 막대의 끝을 정한다(희소 파일이 안 되면 USER 전체 크기).
    Path(SKIP_MARKER).write_text(json.dumps({"partition": SKIP_PARTITION, "offset": start, "length": length,
                                             "sparse": sparse}) + "\n", encoding="utf-8")
    print(t("brom_unlock.skip.plan", offset=f"{start:#x}", length=f"{length:#x}", read=f"{size - length:#x}"),
          flush=True)
    tail = Path(filename).with_name(Path(filename).name + ".tail")
    parts = [(0, start, Path(filename))] + ([(end, size - end, tail)] if end < size else [])
    for offset, count, path in parts:
        if not handler.da_ro(start=offset, length=count, filename=str(path), parttype="user") \
                or not path.is_file() or path.stat().st_size != count:
            handler.error(t("brom_unlock.skip.read_failed", offset=f"{offset:#x}", length=f"{count:#x}"))
            sys.exit(7)
    with open(filename, "r+b") as out:
        if not (sparse and set_sparse(out)):
            fill_zeros(out, start, end)
        if tail.exists():
            out.seek(end)
            with open(tail, "rb") as src:
                while chunk := src.read(8 << 20):
                    out.write(chunk)
        set_size(out, size)  # userdata 구간은 쓰지 않아 0으로 읽힌다
    tail.unlink(missing_ok=True)
    print(t("brom_unlock.skip.done", file=filename), flush=True)


def run_mtkclient(command_list, expect_seccfg=None):
    """자식 프로세스: mtkclient에 이 단말용 순서를 끼워 넣고 명령 목록을 실행한다."""
    sys.modules["mfusepy"] = None  # import 시 ImportError가 되어 mtkclient의 선택적 FUSE 경로가 꺼진다.
    import usb.core
    from mtkclient.Library.DA.mtk_da_handler import DaHandler
    from mtkclient.mtk import main

    # mtkclient는 import할 때 sys.stdout·stderr를 UTF-8 TextIOWrapper로 다시 감싼다. 그 래퍼는 Windows에서 \n을 \r\n으로
    # 바꾸고 출력을 쌓아 두었다 내보내서, 창이 \r을 진행 줄 다시 쓰기로 보고 줄을 지웠고 출력도 몰아서 왔다.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(newline="\n", write_through=True)

    kernel_driver_active = usb.core.Device.is_kernel_driver_active

    def is_kernel_driver_active(self, interface):
        # Preloader(0E8D:2000)는 root 없이도 통신이 됐다. 커널 드라이버를 떼면 장치가 다시
        # 열거되어 짧은 Preloader 창을 놓칠 수 있다.
        if (self.idVendor, self.idProduct) == (0x0E8D, 0x2000):
            return False
        return kernel_driver_active(self, interface)

    usb.core.Device.is_kernel_driver_active = is_kernel_driver_active

    original_configure_da = DaHandler.configure_da

    def configure_da(self, mtk):
        # 이 단말의 Preloader는 target config를 0으로 보고하면서 DA 서명을 강제한다
        # (0x7024 DAA_SIG_VERIFY_FAILED). BROM은 DAA를 꺼진 것으로 보고해 mtkclient가
        # RAM Preloader 추출을 건너뛰고, DA 2단계가 DRAM 설정 없이 멈춘다.
        if mtk is None or mtk.reinited or mtk.config.preloader is not None:
            return original_configure_da(self, mtk)
        if mtk.config.is_brom:
            self.error(t("brom_unlock.mtk.brom_first"))
            sys.exit(4)
        # 실기기에서 BROM에 닿은 것은 crash mode 0뿐이다. crash 뒤 기기가 BROM이 아니라 새
        # Preloader로 돌아온 적이 있고(원인 미확인), 그때 mtkclient 기본 동작대로 mode 1로
        # 넘어가면 장치가 끊긴 채 남았다. 그래서 mode 0만 쓰고, Preloader로 돌아오면 다시 시도한다.
        for attempt in range(1, CRASH_ATTEMPTS + 1):
            self.info(t("brom_unlock.mtk.crash", attempt=attempt, total=CRASH_ATTEMPTS))
            mtk = mtk.crasher(mode=0)
            if mtk.config.is_brom:
                break
            self.info(t("brom_unlock.mtk.not_brom"))
        else:
            self.error(t("brom_unlock.mtk.no_handshake"))
            sys.exit(2)
        self.info(t("brom_unlock.mtk.handshake_ok"))
        # kamakiri의 인터페이스 대상 control transfer는 macOS에서 root로 커널 CDC 드라이버를
        # 떼어야 허용된다. 그 뒤 같은 기기의 RAM에 남은 Preloader를 읽어 DRAM 설정(EMI)에 쓴다.
        mtk = mtk.bypass_security()
        self.mtk = mtk
        preloader = self.dump_preloader_ram(write_preloader_to_file=True)
        if not preloader:
            self.error(t("brom_unlock.mtk.no_preloader"))
            sys.exit(3)
        self.info(t("brom_unlock.mtk.preloader_read", size=len(preloader)))
        mtk.config.preloader = preloader
        return original_configure_da(self, mtk)

    DaHandler.configure_da = configure_da

    if expect_seccfg:
        original_handle_da_cmds = DaHandler.handle_da_cmds

        def handle_da_cmds(self, mtk, cmd, args):
            # seccfg를 바꾸기 직전, 기기의 현재 seccfg가 보존해 둔 언락 전 사본과 같은지 확인한다.
            # 다른 기기이거나 상태가 달라졌으면 쓰지 않고 끝낸다.
            if cmd == "da" and getattr(args, "subcmd", None) == "seccfg":
                expected = Path(expect_seccfg).read_bytes()
                current = bytes(self.da_read_partition(partitionname="seccfg", display=False))
                if not expected or current != expected:
                    self.error(t("brom_unlock.mtk.seccfg_differs"))
                    sys.exit(5)
                self.info(t("brom_unlock.mtk.seccfg_matches"))
            return original_handle_da_cmds(self, mtk, cmd, args)

        DaHandler.handle_da_cmds = handle_da_cmds

    if os.environ.get(SKIP_ENV) == "1":
        handle_before_skip = DaHandler.handle_da_cmds

        def handle_da_cmds_skipping(self, mtk, cmd, args):
            if cmd == "rf" and Path(getattr(args, "filename", "") or "").name == "emmc_user_full.bin":
                return dump_user_without_userdata(self, args.filename)
            return handle_before_skip(self, mtk, cmd, args)

        DaHandler.handle_da_cmds = handle_da_cmds_skipping

    # 실패한 시도가 남긴 0E8D 장치는 전원을 끊어야 사라진다. 그 전에 시작하면 handshake가 반복 실패한다.
    # Windows에는 시스템 libusb가 없어 mtkclient에 든 DLL을 지정한다(지정하지 않으면 NoBackendError).
    from enter_fastboot import libusb_backend
    backend = libusb_backend()
    announced = False
    while usb.core.find(idVendor=0x0E8D, backend=backend) is not None:
        if not announced:
            print(t("brom_unlock.usb.still_there"), flush=True)
            announced = True
        time.sleep(0.2)
    if announced:
        print(t("brom_unlock.usb.gone"), flush=True)
    sys.argv = [sys.argv[0], "script", command_list]
    main()


def main():
    parser = argparse.ArgumentParser(description=t("brom_unlock.help.description"))
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("probe", "backup", "check", "unlock", "logs"):
        command = sub.add_parser(name, help=t(f"brom_unlock.help.{name}"))
        command.add_argument("--session", type=Path, required=True, metavar="DIR",
                             help=t("brom_unlock.help.session"))
        if name == "backup":
            command.add_argument("--skip-userdata", action="store_true", help=t("brom_unlock.help.skip_userdata"))
        if name == "unlock":
            command.add_argument("--confirm", required=True, metavar=CONFIRM,
                                 help=t("brom_unlock.help.confirm"))
    args = parser.parse_args()
    session = args.session
    try:
        if args.command == "probe":
            session.mkdir(parents=True, exist_ok=True)
            sys.exit(device_stage(session, "probe"))
        if args.command == "backup":
            session.mkdir(parents=True, exist_ok=True)
            existing = [name for name in (*BACKUP_FILES, SKIP_MARKER) if (session / name).exists()]
            if existing:
                sys.exit(t("brom_unlock.backup_exists", files=", ".join(existing)))
            device_stage(session, "backup", skip_userdata=args.skip_userdata)
            check_backup(session)
        elif args.command == "logs":
            session.mkdir(parents=True, exist_ok=True)
            code = device_stage(session, "logs")
            save_boot_log(session)
            sys.exit(code)
        elif args.command == "check":
            check_backup(session)
            if (session / "seccfg-after.bin").exists():
                check_unlocked(session)
        else:
            if args.confirm != CONFIRM:
                sys.exit(t("brom_unlock.need_confirm", confirm=CONFIRM))
            if (session / "seccfg-after.bin").exists():
                sys.exit(t("brom_unlock.after_exists"))
            check_backup(session, expect_lock=(1, 0))
            device_stage(session, "unlock", session / "seccfg-before.bin")
            check_unlocked(session)
            print(t("brom_unlock.unlocked"))
    except (OSError, ValueError, struct.error) as exc:
        sys.exit(t("brom_unlock.failed", error=exc))


if __name__ == "__main__":
    if len(sys.argv) in (3, 4) and sys.argv[1] == "_mtk":
        run_mtkclient(*sys.argv[2:])
    else:
        main()
