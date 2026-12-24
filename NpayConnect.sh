#!/bin/sh
# Connect One UI 설치 도우미 실행기 (macOS, Linux).
#
# 한 줄 설치:
#   curl -fsSL https://github.com/devaion47/connect-oneui/releases/latest/download/NpayConnect.sh | sh
# 릴리즈의 connect-oneui.tar.gz를 풀었으면 그 안에서 ./NpayConnect.sh 로 실행해요.
# nabi-chan의 npay-connect(https://github.com/nabi-chan/npay-connect)에서 가져와 고쳤어요(GPL-3.0).
#
# 0. 옆에 app/core.py가 없으면(파이프로 실행하면) 설치 모드예요. 코드를 받아 NPAY_HOME(기본 ~/connect-oneui)에
#    복사하고, 표시 파일 .npay-installed를 남긴 뒤 그곳의 실행기를 이어서 실행해요.
#    이미 설치돼 있으면 새로 받을지 물어요. 받으면 work/, out/, .npay-installed는 두고 나머지 코드만 바꿔요. .git이 있으면 멈춰요.
# 1. app/toolchain.lock에 고정한 Python 3.12를 OS 임시 폴더($TMPDIR 또는 /tmp)의 connect-oneui/toolchain/python/에
#    받아요(SHA-256 확인). 한 번 쓴 위치는 work/temp-root에 기억해요. 시작 화면이나 NPAY_TEMP로 바꿀 수 있어요.
# 2. 그 Python으로 work/mtk-venv를 만들고 requirements.txt를 설치해요(물어본 뒤).
# 3. 설치 도우미 창(GUI)을 백그라운드로 띄우고 끝나요. 창의 출력은 work/gui.log에 남아요.
#    창이 이미 켜져 있으면 새로 띄우지 않아요. 터미널에서는 python -m app.cli 로 그 창 세션에 붙을 수 있어요.
#
# 질문은 /dev/tty에서 읽어요. 터미널이 없으면 예로 진행해요.
#
# 환경 변수: NPAY_HOME(설치 위치, 기본 ~/connect-oneui), NPAY_VENV(Python 환경 위치, 기본 work/mtk-venv),
#   NPAY_LANG(ko|en), NPAY_YES=1(질문에 모두 예), NPAY_NO_GUI=1(Python 환경까지만 준비하고 창은 띄우지 않음)
# 테스트용: NPAY_ARCHIVE_URL(코드 tar.gz 주소, file:// 가능), NPAY_SKIP_SETUP=1(Python·venv 준비 전에 끝냄)
set -u

case ${NPAY_LANG:-} in
    ko*) LANG_KO=1 ;;
    en*) LANG_KO=0 ;;
    *)
        LANG_KO=0
        if [ "$(uname)" = Darwin ]; then
            defaults read -g AppleLanguages 2>/dev/null | grep -q '"\{0,1\}ko' && LANG_KO=1
        fi
        case ${LC_ALL:-${LC_MESSAGES:-${LANG:-}}} in ko*) LANG_KO=1 ;; esac
        ;;
esac

# msg "한국어" "English"
msg() { if [ "$LANG_KO" = 1 ]; then printf '%s\n' "$1"; else printf '%s\n' "$2"; fi; }
fail() { msg "$1" "$2" >&2; exit 1; }
ask() { # ask "질문" "question" → 예면 0
    [ "${NPAY_YES:-}" = 1 ] && return 0
    if [ "$LANG_KO" = 1 ]; then printf '%s [Y/n] ' "$1"; else printf '%s [Y/n] ' "$2"; fi
    # curl | sh 에서는 표준 입력이 스크립트 자체라서 터미널에서 직접 읽어요.
    answer=
    if (: </dev/tty) 2>/dev/null; then read -r answer </dev/tty || answer=; else echo; fi
    case $answer in n | N | no | No | ㅜ) return 1 ;; esac
    return 0
}

# ------------------------------------------------------------ 0. 한 줄 설치
install_here() {
    DEST=${NPAY_HOME:-$HOME/connect-oneui}
    URL=${NPAY_ARCHIVE_URL:-https://github.com/devaion47/connect-oneui/releases/latest/download/connect-oneui.tar.gz}
    [ -e "$DEST/.git" ] && fail "${DEST}에 .git이 있어서 덮어쓰지 않아요. 그 폴더의 NpayConnect.sh를 실행해 주세요." \
        "$DEST has .git, so it will not be overwritten. Run NpayConnect.sh in that folder."
    if [ -d "$DEST" ] && [ -n "$(ls -A "$DEST")" ] && [ ! -e "$DEST/.npay-installed" ] && [ ! -f "$DEST/app/core.py" ]; then
        fail "${DEST}가 비어 있지 않아요. NPAY_HOME으로 다른 위치를 정해 주세요." \
            "$DEST is not empty. Choose another location with NPAY_HOME."
    fi
    if [ -e "$DEST/.npay-installed" ] && [ -f "$DEST/NpayConnect.sh" ] && [ -f "$DEST/app/core.py" ] &&
        ! ask "${DEST}에 이미 설치돼 있어요. 최신 버전을 받을까요? (아니요: 있는 것을 열어요)" \
            "Already installed in $DEST. Get the latest version? (no: open the installed one)"; then
        exec sh "$DEST/NpayConnect.sh" </dev/null
    fi
    msg "Connect One UI를 받아 ${DEST}에 설치해요 ($URL)." "Installing Connect One UI into $DEST ($URL)."
    ask "계속할까요?" "Continue?" || fail "설치를 취소했어요." "Installation cancelled."

    TMPD=$(mktemp -d "${TMPDIR:-/tmp}/connect-oneui-install.XXXXXX") || fail "임시 폴더를 만들지 못했어요." "Could not create a temporary folder."
    trap 'rm -rf "$TMPD"' EXIT
    trap 'exit 1' INT TERM
    # curl 8.14는 --retry와 함께 쓰면 404에도 0을 돌려줘서 받은 파일도 확인해요.
    curl -fL --retry 3 -sS -o "$TMPD/code.tar.gz" "$URL" && [ -s "$TMPD/code.tar.gz" ] ||
        fail "코드를 받지 못했어요: $URL" "Could not download the code: $URL"
    mkdir "$TMPD/src" && tar -xzf "$TMPD/code.tar.gz" -C "$TMPD/src" || fail "받은 파일을 풀지 못했어요." "Could not unpack the download."
    SRC=
    for d in "$TMPD/src"/*; do [ -f "$d/app/core.py" ] && [ -f "$d/NpayConnect.sh" ] && SRC=$d; done
    [ -n "$SRC" ] || fail "받은 파일에 Connect One UI 코드가 없어요." "The download does not contain Connect One UI."
    rm -rf "$SRC/work" "$SRC/out" "$SRC/.npay-installed" "$SRC/.git"

    mkdir -p "$DEST" && DEST=$(cd "$DEST" && pwd) || fail "${DEST}를 만들지 못했어요." "Could not create $DEST."
    for f in "$DEST"/* "$DEST"/.[!.]* "$DEST"/..?*; do
        [ -e "$f" ] || [ -h "$f" ] || continue
        case ${f##*/} in work | out | .npay-installed) continue ;; esac
        rm -rf "$f" || fail "${f}를 지우지 못했어요." "Could not remove $f."
    done
    cp -R "$SRC/." "$DEST/" || fail "${DEST}에 복사하지 못했어요." "Could not copy into $DEST."
    printf 'installed_at=%s\nsource=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$URL" >"$DEST/.npay-installed" ||
        fail "$DEST/.npay-installed를 쓰지 못했어요." "Could not write $DEST/.npay-installed."

    rm -rf "$TMPD"
    trap - EXIT INT TERM
    exec sh "$DEST/NpayConnect.sh" </dev/null
}
# 파이프로 실행하면 $0이 sh라서 옆에 app/core.py가 없어요.
if [ ! -f "$0" ] || [ ! -f "$(dirname "$0")/app/core.py" ]; then install_here; fi

ROOT=$(cd "$(dirname "$0")" && pwd)
LOCK=$ROOT/app/toolchain.lock
# 임시 작업 폴더(app/toolchain.py의 temp_root와 같은 규칙): NPAY_TEMP → 시작 화면에서 고른 폴더(work/temp-root
# 둘째 줄이 chosen) → 기억해 둔 위치(파일이 남아 있을 때) → OS 임시 폴더/connect-oneui. 도구는 그 아래 toolchain/에 둬요.
# 맥에서 exFAT 디스크로 옮긴 코드에는 ._ 파일이 섞여 있어, 창과 빌드가 그것까지 코드로 읽는다.
for dir in app sdk templates tests; do
    [ ! -d "$ROOT/$dir" ] || find "$ROOT/$dir" -name '._*' -type f -exec rm -f {} +
done
TEMP_ROOT=${NPAY_TEMP:-}
CHOSEN=
if [ -z "$TEMP_ROOT" ] && [ -f "$ROOT/work/temp-root" ]; then
    saved=$(sed -n 1p "$ROOT/work/temp-root")
    if [ -n "$saved" ] && [ "$(sed -n 2p "$ROOT/work/temp-root")" = chosen ]; then
        TEMP_ROOT=$saved
        CHOSEN=chosen
        mkdir -p "$TEMP_ROOT"
    elif [ -d "$saved" ] && [ -n "$(ls -A "$saved" 2>/dev/null)" ]; then
        TEMP_ROOT=$saved
    fi
fi
[ -n "$TEMP_ROOT" ] || TEMP_ROOT=$(printf '%s' "${TMPDIR:-/tmp}" | sed 's:/*$::')/connect-oneui
TC=$TEMP_ROOT/toolchain
mkdir -p "$ROOT/work" && printf '%s\n' "$TEMP_ROOT" $CHOSEN >"$ROOT/work/temp-root"
VENV=${NPAY_VENV:-$ROOT/work/mtk-venv}
REQ=$ROOT/requirements.txt

if [ "${NPAY_SKIP_SETUP:-}" = 1 ]; then
    msg "NPAY_SKIP_SETUP=1이라 Python 준비를 건너뛰어요." "NPAY_SKIP_SETUP=1: skipping Python setup."
    exit 0
fi

platform() {
    os=$(uname -s)
    arch=$(uname -m)
    case $os in Darwin) os=macos ;; Linux) os=linux ;; *) return 1 ;; esac
    case $arch in arm64 | aarch64) arch=arm64 ;; x86_64 | amd64) arch=x64 ;; *) return 1 ;; esac
    echo "$os-$arch"
}

sha256_of() {
    if command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1" | cut -d' ' -f1; else sha256sum "$1" | cut -d' ' -f1; fi
}

PLATFORM=$(platform) || fail "지원하지 않는 시스템이에요: $(uname -sm)" "Unsupported system: $(uname -sm)"
LINE=$(awk -v p="$PLATFORM" '$1 == "python" && $3 == p { print $2, $4, $5; exit }' "$LOCK")
[ -n "$LINE" ] || fail "toolchain.lock에 ${PLATFORM}용 Python이 없어요." "toolchain.lock has no Python for $PLATFORM."
set -- $LINE
PY_VERSION=$1 PY_URL=$2 PY_SHA=$3
PY_HOME=$TC/python/$PY_VERSION
PY=$PY_HOME/bin/python3

# ------------------------------------------------------------ 1. Python
if [ ! -x "$PY" ] || [ "$(cat "$PY_HOME/.sha256" 2>/dev/null)" != "$PY_SHA" ]; then
    ask "Python $PY_VERSION(약 30MB)을 임시 폴더에 설치할까요?" \
        "Install Python $PY_VERSION (about 30 MB) in the temp folder?" ||
        fail "Python 없이는 진행할 수 없어요." "Cannot continue without Python."
    mkdir -p "$TC/.downloads" "$TC/python"
    ARCHIVE=$TC/.downloads/python-$PY_VERSION.tar.gz
    curl -fL --retry 3 -sS -o "$ARCHIVE" "$PY_URL" || fail "Python을 받지 못했어요: $PY_URL" "Could not download Python: $PY_URL"
    GOT=$(sha256_of "$ARCHIVE")
    if [ "$GOT" != "$PY_SHA" ]; then
        rm -f "$ARCHIVE"
        fail "Python 파일의 SHA-256이 달라요 (기대 $PY_SHA, 받은 파일 $GOT)." \
            "The Python download's SHA-256 does not match (expected $PY_SHA, got $GOT)."
    fi
    TMP=$TC/python/.tmp-$$
    rm -rf "$TMP" && mkdir -p "$TMP"
    tar -xzf "$ARCHIVE" -C "$TMP" || fail "Python을 풀지 못했어요." "Could not unpack Python."
    rm -f "$ARCHIVE"
    printf '%s\n' "$PY_SHA" > "$TMP/python/.sha256"
    rm -rf "$PY_HOME"
    mv "$TMP/python" "$PY_HOME" && rm -rf "$TMP"
    "$PY" -V >/dev/null 2>&1 || fail "받은 Python이 실행되지 않아요." "The downloaded Python does not run."
fi

# ------------------------------------------------------------ 2. Python 환경
venv_ok() {
    [ -x "$VENV/bin/python" ] || return 1
    commit=$(grep -o '[0-9a-f]\{40\}' "$REQ" | head -1)
    "$VENV/bin/python" -c '
import importlib.metadata as m, sys
import mtkclient, serial, usb, lz4.frame, Cryptodome, jinja2, PySide6
sys.exit(sys.argv[1] not in m.distribution("mtkclient").read_text("direct_url.json"))' "$commit" >/dev/null 2>&1
}
if ! venv_ok; then
    msg "Python 환경($VENV)에 requirements.txt의 패키지가 없어요." \
        "The Python environment ($VENV) does not have the packages in requirements.txt."
    ask "지금 만들고 설치할까요? (약 1.3GB)" "Create it and install them now? (about 1.3 GB)" ||
        fail "Python 환경 없이는 창을 열 수 없어요." "Cannot open the window without the Python environment."
    [ -x "$VENV/bin/python" ] || "$PY" -m venv "$VENV" || fail "Python 환경을 만들지 못했어요." "Could not create the Python environment."
    "$VENV/bin/python" -m pip install -r "$REQ" || fail "requirements.txt를 설치하지 못했어요." "Could not install requirements.txt."
    venv_ok || fail "Python 환경을 확인하지 못했어요." "Could not verify the Python environment."
fi
VENV_PY=$VENV/bin/python
if [ "${NPAY_NO_GUI:-}" = 1 ]; then
    msg "Python 환경을 준비했어요. 창은 띄우지 않아요(NPAY_NO_GUI=1)." "The Python environment is ready. Not opening the window (NPAY_NO_GUI=1)."
    exit 0
fi

# ------------------------------------------------------------ 3. 창
cd "$ROOT" || exit 1
if PYTHONPATH=$ROOT "$VENV_PY" -c 'import sys
from app import session
c = session.connect()
sys.exit(0 if c else 1)' >/dev/null 2>&1; then
    msg "설치 도우미 창이 이미 켜져 있어요. 터미널에서는 $VENV_PY -m app.cli status 로 볼 수 있어요." \
        "The setup window is already running. From a terminal, use $VENV_PY -m app.cli status."
    exit 0
fi
mkdir -p "$ROOT/work"
PYTHONPATH=$ROOT nohup "$VENV_PY" -m app.gui >"$ROOT/work/gui.log" 2>&1 &
msg "설치 도우미 창을 띄웠어요 (pid $!, 기록 work/gui.log). 이 터미널은 닫아도 돼요." \
    "Opened the setup window (pid $!, log work/gui.log). You can close this terminal."
