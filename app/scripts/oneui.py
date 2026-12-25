"""One UI 베이스 이미지(import_firmware.py)를 이 단말의 순정 boot·vendor 위에서 돌게 고친다. build_rom.py가 쓴다.

삼성 시스템은 자기 vendor에만 있는 확장(ISehHealth, ISehVibrator, ISehKeyMintExtension)을 늘 있다고 보고 null을 그대로
쓰거나 멈춘다. 단말의 vendor에는 없으므로 그 자리만 Android 표준 동작으로 돌린다. 네이티브와 DEX는 길이가 같은 바이트로
제자리에서 바꾸고, 바꾸기 전의 바이트를 모두 확인한다(Ext4Image.patch). 그래서 다른 판의 펌웨어에는 적용되지 않는다.
"""
import hashlib
from pathlib import Path
import re
import struct
import sys
import xml.etree.ElementTree as ET
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.i18n import t  # noqa: E402
from ogg_lead import lead  # noqa: E402

TEMPLATES = Path(__file__).resolve().parents[2] / "templates" / "oneui"
SYSTEM_EXT = "/system/system_ext/etc/"
SERVICES = "/system/framework/services.jar"
SEMWIFI = "/system/framework/semwifi-service.jar"
BOOTCHECKER = "/system/etc/init/bootchecker.rc"
PRISM = "/prism/etc/init/init.rc"
SALES_CODE = "/prism/etc/sales_code.dat"
# 쓸 일은 없지만 빼거나 끄면 안 된다. system_server가 부팅마다 이 앱을 확인하고, 없으면 풀 수 없는 잠금 화면을 띄운다
KNOXGUARD = "/system/priv-app/KnoxGuard/KnoxGuard.apk"
SYSTEMUI = "/system/system_ext/priv-app/SystemUI/SystemUI.apk"
WALLPAPERS = "/system/priv-app/wallpaper-res/wallpaper-res.apk"

# 새로 넣는 파일. {이미지 안 경로: templates/oneui의 파일}
FILES = {
    # 단말의 product·system_ext 파티션이 이미지 안의 폴더를 가리지 않게 한다
    SYSTEM_EXT + "init/config/skip_mount.cfg": "skip_mount.cfg",
    # Wi-Fi 태블릿용 One UI에 없는 기능(통화, NFC, 지문, UWB)을 단말 vendor가 있다고 해도 없는 것으로 둔다
    "/system/etc/permissions/npay-unavailable-features.xml": "unavailable-features.xml",
    # 램플러스 메뉴로 압축 메모리(zram)의 크기를 정한다
    "/system/bin/npay-ramplus": "npay-ramplus",
    "/system/etc/init/npay-ramplus.rc": "npay-ramplus.rc",
    "/system/etc/sysconfig/npay-ramplus.xml": "npay-ramplus-sysconfig.xml",  # 메뉴의 글을 바꾸는 오버레이를 삼성이 건너뛰지 않게 한다
    # 한 시간 넘게 쓰지 않을 때 자주 쓰는 앱을 컴파일한다
    "/system/bin/npay-dexopt": "npay-dexopt",
    "/system/etc/init/npay-dexopt.rc": "npay-dexopt.rc",
    # 화면에 보이는 앱을 빠른 코어로 그리게 한다
    "/system/bin/npay-power": "npay-power",
    "/system/etc/init/npay-power.rc": "npay-power.rc",
    # 단말의 GPS 서비스가 쓰는 폴더를 만든다
    "/system/etc/init/npay-gps.rc": "npay-gps.rc",
}

# AidlVibratorHal의 메서드 19개는 첫 명령(bti c) 바로 뒤에서 삼성 확장을 얻어 null 확인 없이 부른다. 그 자리(sub sp, sp, #…)를
# 같은 클래스 표준 구현(AOSP AidlHalWrapper의 같은 이름 메서드)으로 가는 분기로 바꾼다. VibratorManagerService가 생성자에서
# 부르므로 고치지 않으면 system_server가 계속 죽는다. (위치, 옛 명령, 새 명령)
VIBRATOR = [
    (0x1ABF4, "ff8301d1", "b3ecff17"), (0x1ACF4, "ff8301d1", "7fecff17"), (0x1ADF4, "ff8301d1", "4becff17"),
    (0x1AEF4, "ff8301d1", "17ecff17"), (0x1AFF4, "ff8301d1", "e3ebff17"), (0x1B0F4, "ff8301d1", "afebff17"),
    (0x1B1F4, "ff8301d1", "7bebff17"), (0x1B2F4, "ff8301d1", "47ebff17"), (0x1B3F4, "ff4302d1", "13ebff17"),
    (0x1B5B4, "ff4301d1", "afeaff17"), (0x1B6A4, "ff4301d1", "7feaff17"), (0x1B794, "ff4301d1", "4feaff17"),
    (0x1B894, "ff8301d1", "1beaff17"), (0x1B9A4, "ff8301d1", "e3e9ff17"), (0x1BAB4, "ff8301d1", "abe9ff17"),
    (0x1BBC4, "ff4301d1", "73e9ff17"), (0x1BCB4, "ff4301d1", "43e9ff17"), (0x1BDA4, "ff4301d1", "13e9ff17"),
    (0x1BE94, "ff0302d1", "e3e8ff17"),
]
# get_rot_value(): 삼성 KeyMint 확장이 없으면 멈추는 대신 빈 값(Ok(Vec::new()))을 돌려준다. vold는 이 값을 로그에만 쓴다.
# metadata 암호화를 쓰는 단말에서 두 번째 부팅부터 /data를 열지 못하는 것을 막는다.
#   mov x25, xzr; mov x21, #1; mov x22, xzr; b <돌려주는 자리>
# 확장을 찾는 호출도 지운다. 없는 것을 기다리느라 시작할 때마다 5초가 걸렸다(2026-12-22 실기). 결과 자리를 비우면 위의 길로 간다.
#   bl <확장 얻기> → str xzr, [sp, #0x28]
KEYSTORE = [(0x162A40, "e81b40f940f6ffd000382891430b00d0", "f9031faa350080d2f6031faae2ffff17"),
            (0x1627FC, "24cf0194", "ff1700f9")]
# zygote는 자식을 만들 때마다 열어 둔 파일이 허용 목록(FileDescriptorAllowlist)에 있는지 보고, 없으면 멈춘다. 삼성은 부팅 때 읽는
# jar 세 개(mediatek-*.jar)를 system_ext에 두는데, 여기서는 system_ext가 이미지 안의 폴더라 진짜 경로가 달라진다.
# 첫 실기 부팅에서 이 때문에 zygote가 5초마다 다시 시작했다(2026-12-22). 비교하는 글자 22자를 새 경로의 앞 22자로 바꾼다.
#   "/system_ext/framework/" → "/system/system_ext/fra"(뒤이어 .jar로 끝나는지도 본다)
ZYGOTE64 = [(0xA4271, b"/system_ext/framework/\0".hex(), b"/system/system_ext/fra\0".hex())]
ZYGOTE32 = [(0xAA091, ZYGOTE64[0][1], ZYGOTE64[0][2])]
# 단말의 vendor에 없는 삼성 보안 서비스를 부르는 함수. 부를 때마다 5초를 기다리므로 바로 "없음"(0)을 돌려준다. 블루투스는
# VaultKeeper를 29초 기다리다 19초 제한에 걸려 켜질 때마다 멈췄고, 설정의 PIN 화면은 engmode를 기다렸다(2026-12-22 실기).
# {라이브러리: (함수의 위치, 옛 명령 둘)}. 새 명령은 mov x0, xzr; ret
ABSENT = {"/system/lib64/libvkmanager.so": (0x6BF0, "100000d0119a41f9"),
          "/system/lib64/lib.engmode.samsung.so": (0x11F00, "100000f011f241f9"),
          "/system/lib64/librtts_client.so": (0x5EF0, "100000f0118a41f9")}
# 삼성은 FM 라디오 장치의 연결 이름을 "fm"으로 부르고, 표준(AOSP)과 단말의 오디오 HAL은 비워 둔다. audioserver가 이 장치 두 개를
# 알아보지 못해 HAL의 설정을 통째로 버리면 스피커와 마이크도 없어진다(2026-12-22 실기). 표에 든 이름을 표준처럼 비운다
RADIO = {"lib64/libaudioclient_aidl_conversion.so": 0xEEAA, "lib64/libaudio_aidl_conversion_common_cpp.so": 0xB3CC,
         "lib64/libaudio_aidl_conversion_common_ndk.so": 0xB03A, "lib/libaudioclient_aidl_conversion.so": 0xDC7D,
         "lib/libaudio_aidl_conversion_common_cpp.so": 0xA63F, "lib/libaudio_aidl_conversion_common_ndk.so": 0xA41D}
# 돌비 라이브러리가 모드별 값을 읽는 자리. 순정 vendor의 경로를 import_firmware.py의 VENDOR_FILES가 넣는 자리로 바꾼다
DOLBY = {"lib64": [(0x7A16, b"/vendor/etc/dolby/dax-default.xml\0".hex(), b"/system/etc/dolby/dax-default.xml\0".hex())]}
DOLBY["lib"] = [(0x8670, *DOLBY["lib64"][0][1:])]
# 삼성은 램플러스 메뉴의 값을 persist.sys.zram.ram_expand_size에 두고 단말을 끌 때마다 다시 적는다. init은 zram을 4096MB에 이 값을
# 더한 크기로 만들고 저장공간의 스왑 파일도 켜려 하는데, 이 단말의 커널에는 그 기능이 없다. 늘 0인 속성(PROPS)을 대신 읽게 한다
INIT = [(0x38081, b"ram_expand_size".hex(), b"npay_extra_size".hex())]
# lmkd는 같은 값으로 앱을 닫을 때를 정하고, 값이 없으면 약 0.1초마다 다시 준비한다. npay-ramplus가 적는 진짜 크기를 읽게 한다
LMKD = [(0x7921, b"ram_expand_size".hex(), b"npay_total_size".hex())]
NATIVE = {"/system/lib64/libvibratorservice.so": VIBRATOR, "/system/bin/keystore2": KEYSTORE,
          "/system/lib64/libandroid_runtime.so": ZYGOTE64, "/system/lib/libandroid_runtime.so": ZYGOTE32,
          "/system/bin/init": INIT, "/system/bin/lmkd": LMKD, **{f"/system/{lib}/libprofileparamstorage.so": rows for lib, rows in DOLBY.items()},
          **{path: [(at, old, "e0031faac0035fd6")] for path, (at, old) in ABSENT.items()},
          **{f"/system/{path}": [(at, b"fm\0".hex(), bytes(3).hex())] for path, at in RADIO.items()}}
# --boot-debug permissive에서만: init이 SELinux를 enforcing으로 바꾸는 대신 permissive로 둔다(security_setenforce(0)).
PERMISSIVE = [(0x16F420, "20008052", "00008052")]
# --ota-url에서만: init이 이미지로 켜졌다고 알리는 속성을 ro.gsid.image_running에서 ro.npay.image_running으로 바꾼다. 업데이트는 새
# system을 이미지로 한 번 켜 보는데, 원래 이름이면 gatekeeperd가 사용자 번호를 다르게 써서 화면 잠금의 PIN이 맞지 않는다.
ON_IMAGE = [(0x1C837, "67736964", "6e706179")]

# services.jar 안의 classes.dex(압축하지 않음). 위치는 jar 파일의 처음부터다.
HEALTH = [
    # HealthServiceWrapperAidl.<init>: onRegistration(null, ext) → onRegistration(health, ext)
    #   invoke-virtual {v10, v6, v1} → {v10, v7, v1}
    (0x824FC0, "6e3076d06a01", "6e3076d07a01"),
    # 배터리 상태(health) HAL이 다시 등록됐을 때 확장이 없으면 예외를 던지지 않고 돌아간다: if-eqz v3의 갈 곳을 return-void로
    (0x8249E4, "38031c00", "38031b00"),
    # HealthRegCallbackAidl.onRegistration: 확장이 없으면 표준 IHealth에서 값을 한 번 읽어 BatteryService에 넘긴다.
    # 배터리가 없는 단말이라 값이 바뀌지 않으므로 콜백은 등록하지 않는다. 기록용 Trace 호출이 있던 자리를 쓴다.
    #   iget-object v5, v5, mServiceInfoCallback;  if-eqz v5 → 34(return-void);  if-eqz v7 → 14
    #   instance-of v1, v6, ISehHealth;  if-nez v1 → 35(원래 등록 경로);  const/4 v6, 0;  goto 35
    #   14: check-cast v6, IHealth$Stub$Proxy;  v6 = v6.getHealthInfo()
    #   v1 = new SehHealthInfo();  v1.aospHealthInfo = v6;  v1.batteryOnline = 1;  v5.update(v1)
    (0x8246B8,
     "22017e351b0208000300702017f021006e201ff061001a02ec2d6e2020f021006e201ff071006e1031f001000c011a0232c27120a73c1200545519a239050300",
     "545519a238051e003807080020610c3739011900120628161f06af056e10d21806000c0622010e377010fff601005b16d3b712105910d9b76e20374f15000000"),
    # 같은 메서드의 원래 등록 경로에 남은 기록용 코드. 뒤에서 쓰는 v2(로그 태그)만 채우고 비운다.
    (0x824720,
     "22057e351b06b41d0300702017f065006e201ff075006e1031f005000c057120a73c5200",
     "1a0232c2" + "0000" * 16),
    # UsbDeviceManager가 USB 상태를 처리할 때마다 단말에 없는 삼성 USB 기능을 확인하고, 없으면 같은 처리를 다시 부르던 것을 막는다
    (0xFB570C, "1b03777401007120b12b3700", "124632630a00000000000000"),
    # SystemServer가 PC·점검용 명령 서비스(SatsService)를 만들지 않게 한다. 이 서비스는 TEXTS에서 끈 ddexe에 5초마다 끝없이 연결해
    # 보며 기록을 남긴다(2026-12-23 실기). 이미지 안에 이 서비스를 쓰는 앱은 없다. 만드는 곳은 framework.jar지만 그 파일을 고치면
    # 미리 컴파일한 시스템 전체를 못 쓰게 되므로 부르는 쪽을 건너뛴다: const-string/jumbo v0 → goto/16 +0x1d; nop
    (0x239A50, "1b006a710100", "29001d000000"),
    # InputManagerService.checkInputFeature: 두 번 두드려 켜기(비트 1)를 지원한다고 답한다. 설정의 메뉴가 이 답을 보고 나온다. 두드림은
    # npay-tap이 찾는다. 기록용 코드 자리를 쓴다: or-int/lit8 v3, v3, 1; goto +0x16(return v3); nop
    (0x83BEDA, "71103eef03000c00", "de03030128160000"),
]

# semwifi-service.jar 안의 classes.dex(압축하지 않음). 위치는 jar 파일의 처음부터다.
# 퀵 셰어는 Wi-Fi Direct 주소(SemWifiP2pServiceImpl.mP2pFactoryMac)를 블루투스로 알리고 상대가 그 주소로 연결한다. 순정은 삼성
# vendor의 Wi-Fi HAL에 묻는데 단말에는 그 HAL이 없어 늘 null이다. wlan0에서 계산하면 p2p0의 진짜 주소와 달라 연결하지 못한다
# (GitHub 이슈로 받은 분석과 수정이며, 그 단말에서 갤럭시 폰과 양방향으로 주고받았다)
P2P_MAC = [
    # setP2pFactoryMacAddress: p2p0의 주소를 읽어 원래의 저장하는 자리로 간다. 없거나 6바이트가 아니면 그냥 돌아간다
    #   v0 = NetworkInterface.getByName("p2p0");  if-eqz v0 → 17(return-void);  v0 = v0.getHardwareAddress();  if-eqz v0 → 17
    #   if (v0.length != 6) goto 17;  v1 = "SemWifiP2pService";  goto 48
    (0x26B038,
     "545013311a01cd51390008001a0542957120c00551000e006e10ca4e00000c00390008001a0552997120c00551000e00",
     "1a003fa071101e8e00000c00380011006e101f8e00000c0038000b0021021263333207001a01cd512834000000000e00"),
    # getP2pFactoryMacAddress: 주소는 Wi-Fi를 켤 때마다 바뀌므로 예전 값을 돌려주지 않고 부를 때마다 읽는다. if-nez v0 → nop; nop
    (0x269F32, "39001200", "00000000"),
    # handleBootCompleted: 부팅 때 미리 읽던 것을 뺀다. 여기에는 예외를 받는 곳이 없어, 그 순간 p2p0이 사라지면 system_server가
    # 죽는다. 위에서 부를 때마다 읽으므로 필요 없다. invoke-virtual setP2pFactoryMacAddress → nop 세 개
    (0x26AA5A, "6e10fe3e0000", "000000000000"),
]

# 화면 모서리. SystemUI가 모서리를 둥글게 그리는 스위치(bool/config_enableRoundedCorner)를 켠다. 자원 표(resources.arsc)는 압축하지
# 않았고, 위치는 apk의 처음부터다
CORNER = [(0x4DF86E8, "c80d081200000000", "c80d0812ffffffff")]
# 네 모서리가 함께 쓰는 그림의 크기를 단말이 알리는 값(17픽셀)에 맞춘다: 8dp → 17px. dp로 두면 화면 확대를 바꿀 때 달라진다.
# 압축된 자료라 비트로 바꾼다. (시작 비트, 옛 비트, 새 비트)
#   앞에서 "01 08 00", "00 …" 베껴 오기 → 글자 00, 글자 11, "00 00 …" 베껴 오기. 두 번째 자리는 이곳을 베껴 가므로 함께 바뀐다
CORNER_IMAGES = (b"res/drawable/rounded.xml",)
CORNER_SIZE = (1981, "00001101010101101010110", "0010110111111101011010110")

# 글로 된 파일에서 한 번 나오는 글을 바꾼다. (경로, 옛 글, 새 글)
TEXTS = [
    # 앱을 빼면 그 앱이 "시스템만 보낼 수 있다"고 선언하던 신호 283개도 빠진다. 남은 앱이 그 신호를 받겠다고 하면 Android 14부터의
    # 규칙(내보낼지 밝히기)에 걸려 멈춘다. 퀵 셰어가 이래서 계속 중단됐다(2026-12-22 실기). 이 규칙만 끈다
    ("/system/etc/compatconfig/services-platform-compat-config.xml",
     '<compat-change enableSinceTargetSdk="34" id="161145287" name="DYNAMIC_RECEIVER_EXPLICIT_EXPORT_REQUIRED" />',
     '<compat-change disabled="true" enableSinceTargetSdk="34" id="161145287" name="DYNAMIC_RECEIVER_EXPLICIT_EXPORT_REQUIRED" />'),
    # 단말에 조도 센서가 없다. 자동 밝기가 켜진 채로 시작하면 밝기가 제멋대로인 것처럼 보인다
    ("/system/etc/floating_feature.xml", "<SEC_FLOATING_FEATURE_SETTINGS_SUPPORT_AUTO_BRIGTNESS>TRUE<",
     "<SEC_FLOATING_FEATURE_SETTINGS_SUPPORT_AUTO_BRIGTNESS>FALSE<"),
    # PC와 모뎀 명령을 주고받는 서비스. 이 단말에 없는 USB 직렬 포트를 1초마다 열어 보고 그때마다 거부 기록을 남긴다
    ("/system/etc/init/init.rilwificommon.rc", "service DR-daemon /system/bin/ddexe\n    class main\n",
     "service DR-daemon /system/bin/ddexe\n    class main\n    disabled\n"),
    # 돌비 라이브러리는 소리를 섞을 때마다 이 이름의 속성을 찾는다. 순정 vendor에서만 읽을 수 있는 이름이라, 그대로 두면 소리가 나는
    # 동안 1초에 수백 번씩 거부 기록을 남긴다(2026-12-23 실기). 누구나 읽을 수 있는 이름표를 붙인다. 값은 없다
    ("/system/etc/selinux/plat_property_contexts", "\nvendor.                 u:object_r:vendor_default_prop:s0\n",
     "\nvendor.                 u:object_r:vendor_default_prop:s0\nvendor.dolby.           u:object_r:exported_default_prop:s0\n"),
]

# 이미지 안의 파일을 다른 이름으로 하나 더 둔다. 순정에서는 vendor에 있고, 없으면 첫 소리에서 audioserver가 멈춘다.
COPIES = {"/system/etc/audio_effects_sec.xml": "/system/etc/audio_effects.xml"}

# 쉬던 앰프는 재생을 시작하고 39ms 뒤에야 소리를 낸다(2026-12-23 실기, 마이크로 잰 값). 앰프는 소리가 끝나고 1초 뒤에 꺼져서, 터치
# 소리는 통째로, 잠금 해제 소리는 두 번 가운데 첫 번째가 사라졌다. 앰프를 켜고 재생을 시작하기까지의 간격이 1.6~7.8ms로
# 달라서 45ms까지 잃을 수 있다. 그 사이에 지나갈 무음(ms)을 이 짧은 소리들 앞에 넣는다.
# 키보드 소리는 칠 때마다 늦게 들리면 안 되어서 그대로 두고, 치는 동안 앰프를 켜 둔다(PROPS)
AMP_START = 55
SOUNDS = [f"/system/media/audio/ui/{name}.ogg" for name in (
    "Effect_Tick", "Lock", "Unlock", "Unlock_VA_Mode", "S_HW_Touch", "S_HW_Touch_Calm", "S_HW_Touch_Fun", "S_HW_Touch_Retro",
    "TW_Touch", "TW_Touch_Calm", "TW_Touch_Fun", "TW_Touch_Retro")]

# build_rom.py가 product의 build.prop에 넣는다.
PROPS = {
    # 앱을 빼고 옮겼으므로 권한 목록이 어긋나도 부팅을 멈추지 않고 기록만 한다
    "ro.control_privapp_permissions": "log",
    # 처음 몇 번 앱이 죽어도 공장 초기화를 권하는 화면으로 넘어가지 않게 한다
    "persist.sys.disable_rescue": "true",
    # 순정 값(sec_charging)은 삼성 vendor만 아는 USB 구성이고, mtp를 넣어도 시스템이 sec_charging으로 되돌린다. 둘 중 하나로
    # 시작하면 나중에 USB 디버깅을 켜도 sec_charging,adb가 되어 연결되지 않는다. adb로 시작하면 껐다 켜도 adb로 돌아온다.
    # 첫 부팅에 켜진 USB 디버깅은 npay-defaults가 --adb 값대로 정리한다
    "persist.sys.usb.config": "adb",
    # 판매용 기기의 값(LO). 없으면 앱이 죽거나 멈출 때마다 개발용 기기처럼 전체 진단 기록(dumpstate)을 eMMC에 쓴다
    "ro.boot.debug_level": "0x4f4c",
    # 압축 메모리의 크기(MB). 램플러스 메뉴에서 바꾸면 npay-ramplus가 고친다. 4096이면 lmkd가 A11과 같은 때에 앱을 닫는다
    "persist.sys.zram.npay_total_size": "4096",
    # init은 4096MB에 이 값을 더해 처음 크기로 삼는다. 메뉴의 값을 읽던 때에는 켜질 때마다 8GB로 만들었다가 4GB로 줄이느라 1초가
    # 더 걸렸다(2026-12-23 실기)
    "persist.sys.zram.npay_extra_size": "0",
    # 배터리 잔량 계산 서비스를 끄는 순정 vendor의 스위치. 배터리가 없어 5초마다 죽고 다시 시작한다
    "persist.sys.xc.fuelgauged": "0",
    # 소리를 쓰는 사이사이에 일부러 쉬는 것을 끈다. 삼성은 한 번에 16ms씩 섞는데 단말 HAL의 버퍼는 10.7ms뿐이라, 쉬는 동안 버퍼가
    # 비어 소리가 끊기고 찢어졌다(2026-12-23 실기: 소리가 나는 동안 1초에 약 25번)
    "af.thread.throttle": "false",
    # 한 번에 섞는 소리의 길이(One UI에 있는 설정, 기본 20ms). 단말의 HAL은 한 번에 256프레임(5.3ms)만 받는데 기본값이면 768프레임씩
    # 섞고, 세 토막 가운데 첫 토막만 나가고 두 토막은 무음이 되어 스피커가 지직거리고 먹먹했다. 5로 두면 섞는 양이 HAL과 같아진다
    # (2026-12-23 실기: 스피커로 나가는 신호를 되받아 재면 틀린 표본이 32% → 0%)
    "persist.audio.normal_playback_period_ms": "5",
    # 마지막 소리 뒤에 앰프를 켜 두는 시간. 순정의 1초로는 잠깐 쉬었다 친 키보드 소리가 앰프가 켜지는 동안 사라진다(SOUNDS의 설명).
    # 켜 둔 동안 CPU를 7%쯤 쓰므로 계속 켜 두지는 않는다
    "ro.audio.flinger_standbytime_ms": "30000",
    # 화면 뒤에 남겨 둘 앱의 수. A11 4GB 모델의 값(14)으로는 10분에 70번씩 앱을 닫았다가 다시 켜서 느려졌다(2026-12-23 실기).
    # 8GB 모델의 값으로 늘리면 다시 켜는 일이 약 70% 준다. 메모리가 모자랄 때 앱을 닫는 규칙은 그대로다
    "ro.slmk.dha_empty_max": "30",
    # vendor의 화면 밝기 서비스가 라이선스가 없다는 디버그 줄을 1초에 두 번씩 남긴다(쉴 때 로그의 절반). 정보 등급부터만 남긴다
    "persist.log.tag.AALService": "I",
}

PRODUCT_PROP = "/system/product/etc/build.prop"
NAMES = ("brand", "device", "manufacturer", "model", "name")


class OneUiError(ValueError):
    pass


def require(ok, path):
    if not ok:
        raise OneUiError(t("oneui.unexpected", path=path))


def identity(prop):
    """단말이 펌웨어의 모델(SM-X133)로 보이게 하는 속성. 값은 product의 build.prop(prop)에 있는 펌웨어 자신의 것이다.

    삼성 계정, Galaxy Store, Play 스토어가 이 이름을 본다. 순정은 vendor의 이름을 먼저 보게 해 두어
    (ro.product.property_source_order) 그대로 두면 단말의 이름이 나온다. HAL이 쓰는 이름(ro.hardware, ro.board.platform,
    ro.product.vendor.*)과 시리얼은 단말의 것을 그대로 둔다."""
    values = dict(line.split("=", 1) for line in prop.splitlines() if "=" in line and not line.startswith("#"))
    sources = {f"ro.product.{name}": f"ro.product.product.{name}" for name in NAMES}
    sources["ro.build.fingerprint"] = "ro.product.build.fingerprint"
    require(values.keys() >= set(sources.values()), PRODUCT_PROP)
    return {name: values[source] for name, source in sources.items()}


def csc(fs):
    """판매 지역 코드(CSC) 속성. 값은 이미지에 든 펌웨어 자신의 것이다(KOO, KOREA, KR).

    부팅 때 삼성의 scs가 같은 파일을 읽어 같은 값을 정한다. scs가 막히거나 실패해도 삼성 계정과 Galaxy Store가 지역을
    알도록 미리 둔다. scs는 값이 이미 있으면 자기 것과 견주어 같을 때만 다음 단계로 가므로, 다른 값을 적으면 안 된다."""
    code = fs.read(SALES_CODE).decode().strip()
    require(re.fullmatch("[A-Z0-9]{3}", code), SALES_CODE)
    path = f"/optics/configs/carriers/{code}/conf/customer.xml"
    sales, country, iso = (ET.fromstring(fs.read(path)).findtext("GeneralInfo/" + tag) for tag in ("SalesCode", "Country", "CountryISO"))
    require(sales == code and country and iso, path)
    return {"ro.csc.sales_code": code, "ro.csc.country_code": country, "ro.csc.countryiso_code": iso}


def byte_edits(rows):
    return [(offset, bytes.fromhex(old), bytes.fromhex(new)) for offset, old, new in rows]


# ------------------------------------------------------------------ DEX

def seal_dex(dex):
    """고친 dex의 서명(SHA-1)과 체크섬(Adler-32)을 다시 계산한다. v41은 dex 여러 개가 이어져 있고 각자 자기 값을 갖는다."""
    start = 0
    while start < len(dex):
        size, = struct.unpack_from("<I", dex, start + 32)
        require(dex[start:start + 4] == b"dex\n" and size >= 112 and start + size <= len(dex), "classes.dex")
        body = memoryview(dex)[start:start + size]
        dex[start + 12:start + 32] = hashlib.sha1(body[32:]).digest()
        struct.pack_into("<I", dex, start + 8, zlib.adler32(body[12:]))
        start += size


def zip_member(jar, name):
    """jar·apk에 든 파일의 (데이터 위치, 든 크기, 압축 방식, CRC가 적힌 위치들)."""
    end = jar.rfind(b"PK\x05\x06")
    count, at = struct.unpack_from("<H4xI", jar, end + 10)
    for _ in range(count):
        flags, method, crc, size, _full, name_len, extra, comment, header = struct.unpack_from("<HH4xIIIHHH8xI", jar, at + 8)
        if jar[at + 46:at + 46 + name_len] == name:
            local_name, local_extra = struct.unpack_from("<HH", jar, header + 26)
            start = header + 30 + local_name + local_extra
            place = start + size + 4 if flags & 8 else header + 14  # flag 8이면 데이터 뒤에 적는다
            require(method in (0, 8) and struct.unpack_from("<I", jar, place)[0] == crc, name.decode())
            return start, size, method, (place, at + 16)
        at += 46 + name_len + extra + comment
    raise OneUiError(t("oneui.unexpected", path=name.decode()))


def changes(old, new):
    """길이가 같은 두 내용에서 다른 구간들. Ext4Image.patch의 edits 모양이다."""
    out, at = [], 0
    for match in re.finditer(rb"[^\0]+", (int.from_bytes(old, "big") ^ int.from_bytes(new, "big")).to_bytes(len(old), "big")):
        at, end = match.span()
        out.append((at, old[at:end], new[at:end]))
    return out


def replace_bytes(data, start, rows, path):
    """rows의 위치는 jar·apk 파일의 처음부터다. data는 그 안의 start에 있다."""
    for offset, old, new in byte_edits(rows):
        require(offset >= start and data[offset - start:offset - start + len(old)] == old, path)
        data[offset - start:offset - start + len(old)] = new


def replace_bits(data, start, old, new, path):
    """압축된 자료(deflate)의 비트를 바꾼다. 길이가 달라지면 뒤가 밀리고, 끝의 남는 비트를 넘으면 멈춘다."""
    bits = int.from_bytes(data, "little")
    rest = bits >> start
    require(rest & (1 << len(old)) - 1 == int(old[::-1], 2), path)
    bits = bits & (1 << start) - 1 | (int(new[::-1], 2) | rest >> len(old) << len(new)) << start
    require(bits.bit_length() <= len(data) * 8, path)
    data[:] = bits.to_bytes(len(data), "little")


def patch_zip(fs, path, name, change):
    """jar·apk 안의 파일 하나를 제자리에서 고치고 CRC를 맞춘다. change(자료, 자료의 위치)는 든 그대로의 bytearray를 고친다.
    (옛 CRC, 새 CRC)"""
    jar = fs.read(path)
    at, size, method, crc_places = zip_member(jar, name)
    old, new = jar[at:at + size], bytearray(jar[at:at + size])
    change(new, at)
    full = [zlib.decompress(data, -15) if method else data for data in (old, new)]
    require(len(new) == size and len(full[0]) == len(full[1]), path)
    crcs = tuple(map(zlib.crc32, full))
    edits = [(at + offset, *values) for offset, *values in changes(old, bytes(new))]
    fs.patch(path, edits + [(place, *(struct.pack("<I", crc) for crc in crcs)) for place in crc_places])
    return crcs


def patch_dex(fs, path, rows):
    """jar 안의 classes.dex를 고치고 dex 자신의 확인 값도 맞춘다. (옛 CRC, 새 CRC)"""
    def change(dex, start):
        replace_bytes(dex, start, rows, path)
        seal_dex(dex)
    return patch_zip(fs, path, b"classes.dex", change)


def update_profile(fs, path, old, new):
    """컴파일 프로필(.prof)이 고친 jar를 계속 가리키게 한다. 자주 쓰는 메서드만 먼저 컴파일해 첫 부팅이 빨라진다."""
    data = fs.read(path)
    require(data[:8] == b"pro\x00015\0" and struct.unpack_from("<I", data, 12)[0] == 0, path)
    offset, _size, inflated = struct.unpack_from("<III", data, 16)
    require(inflated == 0, path)  # 0이면 압축하지 않은 구간이다
    count, at, edits = *struct.unpack_from("<H", data, offset), offset + 2, []
    for _ in range(count):
        checksum, _types, _methods, name = struct.unpack_from("<IIIH", data, at)
        require(checksum == old, path)
        edits.append((at, struct.pack("<I", old), struct.pack("<I", new)))
        at += 14 + name
    fs.patch(path, edits)


# ------------------------------------------------------------------ 글로 된 파일

def complete_mapping(text):
    """vendor가 선언하지 않는 삼성 속성을 선언해 둔다. 없으면 init이 정책을 컴파일하지 못하고 부트로더로 돌아간다."""
    names = re.findall(r"^\(expandtypeattribute \((\S+)\) true\)$", text, re.M)
    return text.rstrip("\n") + "\n" + "".join(f"(typeattribute {name})\n" for name in names)


def without_bootchecker(text):
    """부팅이 늦으면 단말을 다시 켜는 삼성 서비스를 뺀다. 첫 부팅은 앱을 컴파일하느라 오래 걸린다."""
    kept, skipping = [], False
    for line in text.splitlines():
        if line and not line[0].isspace():
            skipping = line.startswith("service bootchecker")
        if not skipping and line.strip() not in ("restart bootchecker", "start bootchecker-bootc"):
            kept.append(line)
    return "\n".join(kept) + "\n"


def without_omr(text):
    """이 단말에 없는 omr 파티션을 기다리는 부분을 뺀다. init이 부팅 때마다 5초를 기다린다."""
    head, rest = text.split("on property:", 1)
    require(head.startswith("on fs\n    wait /dev/block/by-name/omr\n"), PRISM)
    return "on property:" + rest


# ------------------------------------------------------------------ 적용

def swap_text(old, new, path):
    def change(text):
        require(text.count(old) == 1, path)
        return text.replace(old, new)
    return change


def edit_text(w, path, change):
    before = w.fs.read(path).decode()
    after = change(before)
    require(after != before, path)
    w.rewrite(path, after.encode())


def adapt(w, permissive=False, ota=False):
    """w(build_rom.ImageWriter)의 이미지를 이 단말에 맞게 고친다."""
    fs = w.fs
    fs.stat(KNOXGUARD)  # 없으면 여기서 멈춘다
    w.mkdir(SYSTEM_EXT + "init/config")
    for path, source in FILES.items():
        w.put(path, (TEMPLATES / source).read_bytes(), 0o755 if path.startswith("/system/bin/") else 0o644)
    for path, source in COPIES.items():
        w.put(path, fs.read(source))
    for path in SOUNDS:
        w.rewrite(path, lead(fs.read(path), AMP_START))
    for name in sorted(fs.listdir(SYSTEM_EXT + "selinux/mapping")):
        # 단말 vendor의 정책 버전에 맞는 파일 하나만 쓰인다. 이 펌웨어 자신의 버전(202604)에는 이미 선언돼 있다
        if not name.endswith(".compat.cil") and name != "202604.cil":
            edit_text(w, SYSTEM_EXT + "selinux/mapping/" + name, complete_mapping)
    extra = {"/system/bin/init": PERMISSIVE * permissive + ON_IMAGE * ota}
    for path, rows in NATIVE.items():
        fs.patch(path, byte_edits(rows + extra.get(path, [])))
        w.record(path)
    for path, rows in ((SERVICES, HEALTH), (SEMWIFI, P2P_MAC)):
        update_profile(fs, path + ".prof", *patch_dex(fs, path, rows))
        w.record(path)
        w.record(path + ".prof")
    patch_zip(fs, SYSTEMUI, b"resources.arsc", lambda data, start: replace_bytes(data, start, CORNER, SYSTEMUI))
    for name in CORNER_IMAGES:
        patch_zip(fs, SYSTEMUI, name, lambda data, _start: replace_bits(data, *CORNER_SIZE, SYSTEMUI))
    w.record(SYSTEMUI)
    for path, old, new in TEXTS:
        edit_text(w, path, swap_text(old, new, path))
    edit_text(w, BOOTCHECKER, without_bootchecker)
    edit_text(w, PRISM, without_omr)
