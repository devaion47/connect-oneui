"""app/env.py의 호스트 테스트. 기기와 네트워크는 쓰지 않는다."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import env, toolchain  # noqa: E402

FIXES = {"venv", "toolchain", "libusb", "e2fsprogs", "winusb"}


class EnvTest(unittest.TestCase):
    def test_report_items_have_known_fixes(self):
        items = env.report()
        self.assertTrue(items)
        for item in items:
            self.assertEqual(item.ok, item.fix is None, item)
            if item.fix:
                self.assertIn(item.fix, FIXES)
        names = {i.name for i in items}
        self.assertTrue({"adb, fastboot", "requirements"} <= names)
        self.assertFalse(any("mise" in i.name or "mise" in i.group for i in items))

    def test_tools_only_count_when_installed_from_the_lock(self):
        # PATH에 다른 adb가 있어도 임시 폴더 toolchain의 고정 버전이 없으면 없다고 본다.
        with mock.patch.object(toolchain, "is_installed", return_value=False), \
                mock.patch.object(env, "runs", return_value=True):
            items = {i.name: i for i in env.report()}
        self.assertFalse(items["adb, fastboot"].ok)
        self.assertEqual(items["adb, fastboot"].fix, "toolchain")

    def test_refresh_puts_toolchain_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            with mock.patch.object(toolchain, "bin_dirs", return_value=[bin_dir]), \
                    mock.patch.dict(os.environ, {"PATH": "/usr/bin"}):
                env.refresh()
                self.assertEqual(os.environ["PATH"].split(os.pathsep)[0], str(bin_dir))

    def test_base_python_prefers_the_launcher_python(self):
        with mock.patch.object(toolchain, "python_exe", return_value=Path("/x/python3")):
            self.assertEqual(env.base_python(), str(Path("/x/python3")))

    def test_winusb_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "oem1.inf").write_text("[Devices.NTamd64]\n%D%=USB_Install,USB\\VID_0E8D&PID_2000\n"
                                        "[USB_Install.Services]\nAddService = WinUSB,0x00000002,WinUSB_ServiceInstall\n")
            (d / "oem2.inf").write_bytes(('USB\\VID_0E8D&PID_201C\r\nAddService=WinUSB,2,x\r\n'
                                          'HKR,,DeviceInterfaceGUIDs,0x10000,"{F72FE0D4-CBCB-407D-8814-9ED673D0DD6B}"\r\n')
                                         .encode("utf-16"))
            (d / "oem3.inf").write_text("USB\\VID_18D1&PID_4EE0\nAddService=WinUSB,2,x\n")  # Android GUID 없음
            (d / "oem4.inf").write_text("USB\\VID_0E8D&PID_00031\nAddService=WinUSB,2,x\n")  # 다른 PID
            self.assertEqual(env.winusb_missing(d), ["BROM", "Fastbootd"])

    def test_winusb_template_matches_detection(self):
        """winusb.ps1이 만드는 INF를 env의 판정이 준비된 것으로 본다."""
        ps1 = (env.ROOT / "app" / "scripts" / "winusb.ps1").read_text(encoding="utf-8-sig")
        template = ps1.split("$template = @'", 1)[1].split("'@", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            for i, (key, name) in enumerate(env.USB_MODES.items()):
                vid, pid = key.split(":")
                guid = env.ANDROID_GUID if name.startswith("Fastboot") else "{00000000-0000-0000-0000-000000000000}"
                text = template.replace("@NAME@", name.lower()).replace("@VID@", vid).replace("@PID@", pid) \
                    .replace("@GUID@", guid).replace("@TITLE@", name)
                Path(tmp, f"oem{i}.inf").write_text(text)
            self.assertEqual(env.winusb_missing(tmp), [])

    def test_winusb_inf_is_written_with_lf(self):
        """libwdi는 --external INF를 텍스트 모드로 읽어 크기를 비교하므로 CRLF면 실패한다(실제 Windows 보고)."""
        ps1 = (env.ROOT / "app" / "scripts" / "winusb.ps1").read_text(encoding="utf-8-sig")
        body = ps1.split("function New-Inf", 1)[1].split("\n}", 1)[0]
        write = [line for line in body.splitlines() if "WriteAllText" in line]
        self.assertEqual(len(write), 1)
        self.assertIn('-replace "`r`n", "`n"', write[0])


if __name__ == "__main__":
    unittest.main()
