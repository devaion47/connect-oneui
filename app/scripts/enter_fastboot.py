#!/usr/bin/env python3
"""Npay Connect의 USB Preloader에서 bootloader fastboot로 진입한다.

macOS·Linux는 Preloader의 직렬 포트(CDC ACM)로, Windows는 WinUSB에 묶인 Preloader(0E8D:2000)에
libusb로 직접 말한다. Windows의 libusb DLL은 mtkclient에 들어 있는 것을 쓴다.
"""
import argparse
import multiprocessing
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.i18n import t  # noqa: E402

if os.name != "nt":
    import select
    import termios
    import tty

from install_rom import Device, PRODUCT, run


def preloader_port(ports):
    matches = [p.device for p in ports if (p.vid, p.pid) == (0x0E8D, 0x2000)]
    if len(matches) > 1:
        raise ValueError(t("enter_fastboot.many_ports"))
    if matches:
        path = matches[0]
        try:
            return path, os.stat(path).st_ino
        except FileNotFoundError:
            pass  # The short-lived USB port disappeared during enumeration.
    return None


def select_fastboot(path):
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            original = termios.tcgetattr(fd)
            # TCSAFLUSH would discard a READY already queued by the Preloader.
            tty.setraw(fd, termios.TCSANOW)
            try:
                received = b""
                while select.select([fd], [], [], 2)[0]:
                    chunk = os.read(fd, 64)
                    if not chunk:
                        break
                    received = received[-4:] + chunk
                    if b"READY" in received:
                        if os.write(fd, b"FASTBOOT") != 8:
                            raise OSError(t("enter_fastboot.partial_write"))
                        print(t("enter_fastboot.requested"), flush=True)
                        return
            finally:
                termios.tcsetattr(fd, termios.TCSANOW, original)
        finally:
            os.close(fd)
    except (OSError, termios.error) as exc:
        print(t("enter_fastboot.port_closed", error=exc), file=sys.stderr)


def libusb_backend():
    """mtkclient가 Windows용으로 넣어 둔 libusb-1.0.dll. 없으면 pyusb가 찾는 것."""
    import usb.backend.libusb1
    try:
        import mtkclient
        dll = Path(mtkclient.__file__).resolve().parent / "Windows" / "libusb-1.0.dll"
    except ImportError:
        dll = None
    if dll and dll.is_file():
        return usb.backend.libusb1.get_backend(find_library=lambda _: str(dll))
    return usb.backend.libusb1.get_backend()


def preloader_usb(backend):
    """WinUSB에 묶인 Preloader 장치. (장치, 버스·주소) 또는 None."""
    import usb.core
    found = list(usb.core.find(find_all=True, idVendor=0x0E8D, idProduct=0x2000, backend=backend))
    if len(found) > 1:
        raise ValueError(t("enter_fastboot.many_preloaders"))
    return (found[0], (found[0].bus, found[0].address)) if found else None


def select_fastboot_usb(device, timeout):
    """CDC 직렬 설정을 보낸 뒤 READY를 받으면 FASTBOOT를 보낸다 (직렬 포트 경로와 같은 대화)."""
    import usb.core
    import usb.util
    try:
        try:
            config = device.get_active_configuration()
        except usb.core.USBError:
            device.set_configuration()
            config = device.get_active_configuration()
        interface = next((i for i in config if any(e.bmAttributes & 3 == 2 for e in i)), None)
        if interface is None:
            raise OSError(t("enter_fastboot.no_bulk"))
        usb.util.claim_interface(device, interface.bInterfaceNumber)
        bulk = [e for e in interface if e.bmAttributes & 3 == 2]
        incoming = next(e for e in bulk if e.bEndpointAddress & 0x80)
        outgoing = next(e for e in bulk if not e.bEndpointAddress & 0x80)
        # CDC SET_LINE_CODING(921600 8N1)과 SET_CONTROL_LINE_STATE(RTS). 값은 Windows에서 이 단말을
        # fastboot로 넘긴 기록이 있는 pigeon-brain/naver-connect-tool의 것을 따랐다.
        device.ctrl_transfer(0x21, 0x20, 0, 0, bytes.fromhex("00100e00000008"), timeout=1000)
        device.ctrl_transfer(0x21, 0x22, 2, 0, b"", timeout=1000)
        received = b""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                chunk = bytes(incoming.read(incoming.wMaxPacketSize, timeout=250))
            except usb.core.USBTimeoutError:
                continue
            received = received[-4:] + chunk
            if b"READY" in received:
                if outgoing.write(b"FASTBOOT", timeout=1000) != 8:
                    raise OSError(t("enter_fastboot.partial_write"))
                print(t("enter_fastboot.requested"), flush=True)
                return
    except (OSError, usb.core.USBError, StopIteration) as exc:
        print(t("enter_fastboot.usb_error", error=exc), file=sys.stderr)
    finally:
        try:
            usb.util.dispose_resources(device)
        except usb.core.USBError:
            pass


def try_port(path, timeout):
    # A disconnected macOS serial driver can stall even on a nonblocking open.
    worker = multiprocessing.get_context("spawn").Process(target=select_fastboot, args=(path,))
    worker.start()
    try:
        worker.join(timeout)
    finally:
        if worker.is_alive():
            worker.kill()
        worker.join()
        worker.close()


def enter_fastboot(comports, timeout, usb_backend=None):
    """comports: pyserial의 목록 함수. usb_backend가 있으면(Windows) 직렬 포트 대신 USB로 찾는다."""
    deadline = time.monotonic() + timeout
    previous_port = None
    rebooted_serial = None
    last_status = t("enter_fastboot.not_found")
    print(t("enter_fastboot.connect"), flush=True)
    while time.monotonic() < deadline:
        port = preloader_usb(usb_backend) if usb_backend else preloader_port(comports())
        rows = [line.split() for line in run(["fastboot", "devices"], 3).splitlines() if line.strip()]
        if len(rows) > 1 or (port and rows):
            raise ValueError(t("enter_fastboot.many_targets"))
        if rows:
            if len(rows[0]) != 2 or rows[0][1] != "fastboot":
                raise ValueError(t("enter_fastboot.check_list", row=" ".join(rows[0])))
            serial = rows[0][0]
            if rebooted_serial and serial != rebooted_serial:
                raise ValueError(t("enter_fastboot.serial_changed"))
            device = Device(serial)
            try:
                userspace = device.var("is-userspace")
                product = device.var("product")
            except (ValueError, subprocess.TimeoutExpired) as exc:
                last_status = t("enter_fastboot.checking", error=exc)
            else:
                if (userspace, product) == ("no", PRODUCT):
                    print(t("enter_fastboot.entered", product=product))
                    return
                if (userspace, product) != ("yes", "Npay_connect"):
                    raise ValueError(t("enter_fastboot.unexpected", product=product, userspace=userspace))
                if not rebooted_serial:
                    device.fb("reboot", "bootloader")
                    rebooted_serial = serial
                    last_status = t("enter_fastboot.rebooted")
        elif port and port != previous_port and not rebooted_serial:
            last_status = t("enter_fastboot.no_answer")
            print(t("enter_fastboot.detected"), flush=True)
            if usb_backend:
                select_fastboot_usb(port[0], min(3, max(0, deadline - time.monotonic())))
            else:
                try_port(port[0], min(3, max(0, deadline - time.monotonic())))
        previous_port = port
        time.sleep(0.1)
    raise ValueError(t("enter_fastboot.timeout", status=last_status))


def main():
    parser = argparse.ArgumentParser(description=t("enter_fastboot.help.description"))
    parser.add_argument("--timeout", type=int, default=90, metavar="SECONDS", help=t("enter_fastboot.help.timeout"))
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error(t("enter_fastboot.timeout_positive"))
    backend = None
    comports = None
    if os.name == "nt":
        try:
            backend = libusb_backend()
        except ImportError:
            sys.exit(t("enter_fastboot.need_pyusb"))
        if backend is None:
            sys.exit(t("enter_fastboot.need_libusb"))
    else:
        try:
            from serial.tools.list_ports import comports
        except ImportError:
            sys.exit(t("enter_fastboot.need_pyserial"))
    try:
        enter_fastboot(comports, args.timeout, backend)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
