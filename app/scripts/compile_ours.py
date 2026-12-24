#!/usr/bin/env python3
"""이미지에 넣을 우리 프로그램과 앱을 컴파일하고 서명해 prebuilt/에 둔다. 배포본을 만드는 사람만 쓴다(make_release.py).

컴파일러가 만드는 파일은 컴퓨터마다 다르고 서명 키도 만드는 사람만 가진다. 받는 사람이 저마다 컴파일하면 이미지가 모두 달라져
무선 업데이트를 받을 수 없다. 그래서 여기서 만든 것을 배포본에 함께 넣고, build_rom.py는 그것을 넣기만 한다.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app.i18n import t  # noqa: E402
from build_rom import BASE, HWTEST_SOURCES, OTA_DEVICE, PREBUILT, PREBUILT_FILES, TEMPLATES, digest, note, require  # noqa: E402
import ota_image  # noqa: E402

LOOK = TEMPLATES / "look"  # 우리 메뉴들이 함께 쓰는 삼성 설정의 모양
# 점검 앱과 우리 앱들의 서명 키. 처음 만들 때 만들고 다음부터 같은 키를 쓴다. 키가 바뀌면 이미 설치한 앱이 업데이트되지 않는다.
HWTEST_ALIAS = "npay-hwtest"
HWTEST_KEYSTORE = ROOT / "work" / "keys" / "npay-hwtest.p12"
OTA_KEY = HWTEST_KEYSTORE.with_name("ota.pem")  # 무선 업데이트의 서명 키(ota_keys.py)


def ndk_clang(ndk):
    """NDK의 arm64/API 35 clang++. Windows NDK에서는 .cmd 래퍼다."""
    name = "aarch64-linux-android35-clang++" + (".cmd" if os.name == "nt" else "")
    candidates = list(Path(ndk).glob(f"toolchains/llvm/prebuilt/*/bin/{name}"))
    require(len(candidates) == 1, t("build_rom.tools.ndk_toolchain"))
    return candidates[0]


def classpath_arg(tmp, name, *paths):
    """kotlinc의 -classpath를 인자 파일(@파일)로 넘긴다. Windows의 kotlinc.bat은 인자를 %~1로 하나씩 다시 읽어
    따옴표 없는 ;를 구분자로 보므로, 경로 목록이 둘로 쪼개져 뒤 경로가 소스 파일로 넘어갔다(exit status 1).
    kotlinc는 인자 파일을 UTF-8로 읽고, 따옴표 안의 역슬래시는 다음 글자를 그대로 넣는다."""
    value = os.pathsep.join(str(p) for p in paths)
    argfile = tmp / f"{name}.classpath.args"
    argfile.write_text('-classpath "' + value.replace("\\", "\\\\").replace('"', '\\"') + '"\n', encoding="utf-8")
    return f"@{argfile}"


def compile_sdk(kotlinc, android_jar, dest):
    """sdk/src/main/kotlin을 dest/npay-hardware-sdk.jar로 컴파일한다. build_hwtest.py도 쓴다."""
    subprocess.run([kotlinc, "-jvm-target", "1.8", "-classpath", android_jar,
                    ROOT / "sdk/src/main/kotlin", "-d", dest / "npay-hardware-sdk.jar"], check=True)
    return dest / "npay-hardware-sdk.jar"


def compile_with_runtime(args, tmp, name, sources, sdk, out):
    """SDK jar를 classpath에 두고 sources를 Kotlin 런타임과 함께 out jar로 컴파일한다(진단기, 점검 앱)."""
    subprocess.run([args.kotlinc, "-jvm-target", "1.8", classpath_arg(tmp, name, args.android_jar, sdk),
                    sources, "-include-runtime", "-no-reflect", "-d", out], check=True)


def dex(args, output, *jars):
    """d8로 jar들을 dex로 바꾼다. output이 .jar면 jar 하나, 폴더면 classes*.dex가 생긴다."""
    subprocess.run([args.d8, "--release", "--min-api", "35", "--lib", args.android_jar, "--output", output, *jars],
                   check=True)


NDK_FLAGS = ["-std=c++17", "-O2", "-fstack-protector-strong", "-Wall", "-Wextra", "-Werror", "-static-libstdc++",
             "-fPIE", "-pie", "-Wl,-z,relro,-z,now,-z,max-page-size=16384", "-s"]


def compile_hardware(dest, args, tmp):
    """카드 리더, IR LED, LED 조명, 두드려 켜기, 화면 색 서비스와 SDK, 진단기."""
    note("reader")
    subprocess.run([ndk_clang(args.ndk), *NDK_FLAGS,
                    TEMPLATES / "reader/service.cpp", TEMPLATES / "reader/reader.cpp", "-o", dest / "npay-reader"], check=True)
    note("ir")
    subprocess.run([ndk_clang(args.ndk), *NDK_FLAGS, TEMPLATES / "ir/service.cpp",
                    "-lcamera2ndk", "-llog", "-o", dest / "npay-ir"], check=True)
    note("light")
    subprocess.run([ndk_clang(args.ndk), *NDK_FLAGS, TEMPLATES / "light/service.cpp", "-o", dest / "npay-light"], check=True)
    note("tap")
    subprocess.run([ndk_clang(args.ndk), *NDK_FLAGS, TEMPLATES / "tap/service.cpp", "-llog", "-o", dest / "npay-tap"], check=True)
    note("display")
    subprocess.run([ndk_clang(args.ndk), *NDK_FLAGS, TEMPLATES / "display/service.cpp", TEMPLATES / "display/camera.cpp",
                    "-lbinder_ndk", "-lcamera2ndk", "-lmediandk", "-llog", "-o", dest / "npay-display"], check=True)
    note("sdk")
    sdk = compile_sdk(args.kotlinc, args.android_jar, dest)
    note("diag")
    cli = tmp / "cli-runtime.jar"
    compile_with_runtime(args, tmp, "diag", ROOT / "sdk/src/cli/kotlin", sdk, cli)
    dex(args, dest / "npay-diag.jar", sdk, cli)


def build_tool(d8, name):
    """d8 옆의 Build Tools 도구(aapt2, zipalign, apksigner). Windows에서는 .exe·.bat이다."""
    suffix = {"aapt2": ".exe", "zipalign": ".exe", "apksigner": ".bat"}[name] if os.name == "nt" else ""
    return Path(shutil.which(str(d8)) or d8).resolve().with_name(name + suffix)


def jdk_tool(name):
    """JDK의 도구(keytool, javac). PATH에 없으면 JAVA_HOME에서 찾는다."""
    return shutil.which(name) or str(Path(os.environ.get("JAVA_HOME", "")) / "bin" / (name + ".exe" if os.name == "nt" else name))


def ensure_keystore(path):
    """점검 앱 서명 키(PKCS12)와 암호 파일(<키>.pass). 없으면 만들고, 있으면 그대로 쓴다. 암호 파일 경로를 돌려준다."""
    password = path.with_name(path.name + ".pass")
    if path.exists():
        require(password.is_file(), t("build_rom.hwtest.no_password", path=password))
        return password
    path.parent.mkdir(parents=True, exist_ok=True)
    password.write_text(secrets.token_urlsafe(32), encoding="utf-8")
    os.chmod(password, 0o600)
    subprocess.run([jdk_tool("keytool"), "-genkeypair", "-noprompt", "-keystore", path, "-storetype", "PKCS12",
                    "-storepass:file", password, "-alias", HWTEST_ALIAS, "-keyalg", "RSA", "-keysize", "3072",
                    "-validity", "36500", "-dname", "CN=Npay Connect hardware test"], check=True)
    os.chmod(path, 0o600)
    print(t("build_rom.hwtest.key_created", path=path))
    return password


def version_code(version):
    major, minor, patch = (int(v) for v in version.split("."))
    return major * 10000 + minor * 100 + patch


def build_hwtest(dest, args, tmp):
    """하드웨어 점검 앱 APK를 만든다: kotlinc(SDK 포함) → d8 → aapt2 compile(res)·link(매니페스트) →
    classes.dex 넣기 → zipalign → apksigner. dest/npay-hwtest.apk를 돌려준다."""
    sdk = dest / "npay-hardware-sdk.jar"
    runtime = tmp / "hwtest-runtime.jar"
    note("hwtest")
    compile_with_runtime(args, tmp, "hwtest", ROOT / "sdk/src/hwtest/kotlin", sdk, runtime)
    dex_dir = tmp / "hwtest-dex"
    dex_dir.mkdir()
    dex(args, dex_dir, sdk, runtime)
    version = (ROOT / "sdk" / "VERSION").read_text(encoding="utf-8").strip()
    note("hwtest_apk")
    flat, base = tmp / "hwtest-res.zip", tmp / "hwtest-base.apk"
    subprocess.run([build_tool(args.d8, "aapt2"), "compile", "--dir", "res", "-o", flat], cwd=HWTEST_SOURCES, check=True)  # build_resources와 같은 까닭
    subprocess.run([build_tool(args.d8, "aapt2"), "link", "-o", base, "-I", args.android_jar,
                    "--manifest", HWTEST_SOURCES / "AndroidManifest.xml", "--min-sdk-version", "35", "--target-sdk-version", "35",
                    "--version-code", str(version_code(version)), "--version-name", version, flat], check=True)
    put_dexes(base, dex_dir)
    return align_and_sign(args, base, tmp / "hwtest-aligned.apk", dest / "npay-hwtest.apk")


def put_dexes(base, dex_dir):
    """d8이 만든 classes*.dex를 APK에 넣는다."""
    dexes = sorted(dex_dir.glob("classes*.dex"))
    require(dexes, t("build_rom.hwtest.no_dex"))
    with zipfile.ZipFile(base, "a") as apk:
        for f in dexes:
            info = zipfile.ZipInfo(f.name, (1980, 1, 1, 0, 0, 0))  # 같은 입력이면 같은 APK가 되게 시각을 고정한다
            info.compress_type = zipfile.ZIP_DEFLATED
            apk.writestr(info, f.read_bytes())


def align_and_sign(args, base, aligned, out):
    """zipalign한 뒤 점검 앱 키(args.hw_test_keystore)로 서명하고 확인한다. 서명한 APK(out)를 돌려준다."""
    subprocess.run([build_tool(args.d8, "zipalign"), "-f", "4", base, aligned], check=True)
    password = ensure_keystore(args.hw_test_keystore)
    signer = build_tool(args.d8, "apksigner")
    subprocess.run([signer, "sign", "--v4-signing-enabled", "false", "--ks", args.hw_test_keystore,
                    "--ks-pass", f"file:{password}", "--ks-key-alias", HWTEST_ALIAS, "--out", out, aligned], check=True)
    subprocess.run([signer, "verify", out], check=True)
    return out


def build_resources(args, tmp, name, folder, out):
    """코드 없이 자원만 든 APK(out): aapt2 compile(res) → aapt2 link(매니페스트) → zipalign → apksigner."""
    note(name)
    flat, base = tmp / f"{name}-res.zip", tmp / f"{name}-base.apk"
    # Windows의 aapt2는 --dir에 든 한글 경로를 열지 못해, 그 위 폴더에서 이름만 준다
    subprocess.run([build_tool(args.d8, "aapt2"), "compile", "--dir", "res", "-o", flat], cwd=folder, check=True)
    subprocess.run([build_tool(args.d8, "aapt2"), "link", "-o", base, "-I", args.android_jar,
                    "--manifest", folder / "AndroidManifest.xml", "--min-sdk-version", "35",
                    "--target-sdk-version", "35", flat], check=True)
    return align_and_sign(args, base, tmp / f"{name}-aligned.apk", out)


def javac(args, tmp, name, *sources):
    """Java 소스를 컴파일해 jar 하나로 묶는다. Windows의 d8.bat은 긴 명령을 받지 못해 클래스 파일을 하나씩 넘길 수 없다."""
    classes, jar = tmp / f"{name}-classes", tmp / f"{name}-classes.jar"
    subprocess.run([jdk_tool("javac"), "--release", "11", "-nowarn", "-Xlint:-options", "-encoding", "UTF-8", "-cp", args.android_jar,
                    "-d", classes, *sources], check=True)
    with zipfile.ZipFile(jar, "w") as z:
        for path in sorted(classes.rglob("[!.]*.class")):
            z.write(path, path.relative_to(classes).as_posix())
    return jar


def build_app(args, tmp, name, app, shared, out):
    """app 폴더(AndroidManifest.xml, res, java)와 함께 쓰는 소스(shared), 메뉴들이 함께 쓰는 모양(LOOK의 res, java)으로 서명한 APK(out)를 만든다."""
    aapt2 = build_tool(args.d8, "aapt2")
    flat, look, base, generated, dex_dir = (tmp / f"{name}-{part}" for part in ("res.zip", "look.zip", "base.apk", "r", "dex"))
    for folder, compiled in ((app, flat), (LOOK, look)):
        subprocess.run([aapt2, "compile", "--dir", "res", "-o", compiled], cwd=folder, check=True)  # build_resources와 같은 까닭
    shared = [*shared, *sorted((LOOK / "java").rglob("*.java"))]
    subprocess.run([aapt2, "link", "-o", base, "-I", args.android_jar, "--manifest", app / "AndroidManifest.xml",
                    "--min-sdk-version", "35", "--target-sdk-version", "35", "--version-code", "1", "--version-name", "1",
                    "--java", generated, flat, look], check=True)
    dex_dir.mkdir()
    dex(args, dex_dir, javac(args, tmp, name, *shared, *sorted((app / "java").rglob("*.java")), *generated.rglob("[!.]*.java")))
    put_dexes(base, dex_dir)
    return align_and_sign(args, base, tmp / f"{name}-aligned.apk", out)


def build_ota(dest, args, tmp):
    """무선 업데이트의 root 쪽 프로그램(dest/npay-ota.jar)과 업데이트 앱(dest/npay-update.apk). 둘이 함께 쓰는 클래스가 있다."""
    note("ota")
    shared = sorted((ota_image.TEMPLATES / "java").rglob("*.java"))
    dex(args, dest / "npay-ota.jar", javac(args, tmp, "ota", *shared))
    return build_app(args, tmp, "update", ota_image.TEMPLATES / "app", shared, dest / "npay-update.apk")


def build_light(dest, args, tmp):
    """설정의 LED 조명 화면(dest/npay-light.apk). 색은 compile_hardware가 만드는 npay-light 서비스가 낸다."""
    note("light_app")
    return build_app(args, tmp, "light", TEMPLATES / "light/app", [], dest / "npay-light.apk")


def build_display(dest, args, tmp):
    """설정의 화면 색 메뉴(dest/npay-display.apk). 색은 compile_hardware가 만드는 npay-display 서비스가 바꾼다."""
    note("display_app")
    return build_app(args, tmp, "display", TEMPLATES / "display/app", [], dest / "npay-display.apk")


def compile_all(args, out):
    """out에 PREBUILT_FILES와 공개 키, prebuilt.json을 만든다. 서명 키가 없으면 컴파일하기 전에 멈춘다."""
    require(not out.exists(), t("compile_ours.out_exists", path=out))
    info, der = ota_image.prepare(args, OTA_DEVICE, BASE.rom, BASE.version)
    with tempfile.TemporaryDirectory() as scratch:
        stage, tmp = Path(scratch) / "prebuilt", Path(scratch) / "tmp"
        stage.mkdir()
        tmp.mkdir()
        compile_hardware(stage, args, tmp)
        build_hwtest(stage, args, tmp)
        build_light(stage, args, tmp)
        build_display(stage, args, tmp)
        build_resources(args, tmp, "ramplus", TEMPLATES / "oneui/ramplus", stage / "npay-ramplus.apk")
        build_ota(stage, args, tmp)
        (stage / "ota.der").write_bytes(der)
        files = {name: digest(stage / name) for name in PREBUILT_FILES}
        (stage / "prebuilt.json").write_text(json.dumps({"ota": info, "files": files}, indent=2) + "\n", encoding="utf-8")
        shutil.copytree(stage, out)
    return info


def add_arguments(p):
    """컴파일 도구와 서명 키. make_release.py도 같은 인자를 쓴다."""
    p.add_argument("--ndk", type=Path, default=Path(os.environ.get("ANDROID_NDK_HOME", ".")), help=t("compile_ours.help.ndk"))
    p.add_argument("--android-jar", type=Path, default=Path(os.environ.get("ANDROID_HOME", ".")) /
                   "platforms/android-35/android.jar", help=t("compile_ours.help.android_jar"))
    p.add_argument("--d8", default="d8", help=t("compile_ours.help.d8"))
    p.add_argument("--kotlinc", default="kotlinc", help=t("compile_ours.help.kotlinc"))
    p.add_argument("--hw-test-keystore", type=Path, default=HWTEST_KEYSTORE, metavar="P12", help=t("compile_ours.help.hw_test_keystore"))
    p.add_argument("--ota-url", type=ota_image.url, required=True, metavar="https://…", help=t("compile_ours.help.ota_url"))
    p.add_argument("--ota-key", type=Path, default=OTA_KEY, metavar="PEM", help=t("compile_ours.help.ota_key"))
    p.add_argument("--ota-version", type=ota_image.version, metavar="N", help=t("compile_ours.help.ota_version"))


def main():
    p = argparse.ArgumentParser(description=t("compile_ours.help.description"))
    p.add_argument("--out", type=Path, default=PREBUILT, help=t("compile_ours.help.out"))
    add_arguments(p)
    args = p.parse_args()
    print(compile_all(args, args.out.resolve())["version"])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        raise SystemExit(str(e))
