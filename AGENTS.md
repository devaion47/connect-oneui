# AGENTS.md

이 저장소에서 일하는 사람과 코딩 에이전트를 위한 안내예요. 사용자용 소개는 [README.md](README.md), 동작은 [docs/how-it-works.md](docs/how-it-works.md)에 있어요.

## 구조

흐름 하나(`app/core.py`)를 창(`app/gui.py`)과 터미널(`app/cli.py`)이 같이 써요. 단말을 다루는 일은 `app/scripts/`의 독립 스크립트가 하고, 흐름은 그것을 하위 프로세스로 불러요.

| 경로 | 역할 |
| --- | --- |
| `NpayConnect.sh`, `NpayConnect.ps1` | 실행기. 릴리즈의 묶음을 받아 설치하고 Python 환경을 만든 뒤 창을 띄워요. `NpayConnect.exe`는 `.ps1`을 담은 작은 프로그램이고 `app/scripts/windows_launcher.py`가 만들어요 |
| `app/core.py`, `runner.py`, `setup_tools.py`, `folders.py` | 설치 흐름과 체크포인트, 명령 실행, 도구 준비, 폴더 |
| `app/gui*.py`, `app/fonts/` | PySide6 창. 색과 글꼴은 `gui_theme.py`에 모아요 |
| `app/cli.py`, `app/session.py` | 터미널 화면, 창과 터미널의 연결 |
| `app/i18n.py`, `app/locales/` | 화면 문구(한국어, 영어) |
| `app/toolchain.py`, `app/toolchain.lock` | 받는 도구의 버전, 주소, SHA-256 |
| `brom_unlock.py`, `enter_fastboot.py`, `stock_backup.py`, `install_rom.py`, `winusb.ps1` | 백업, 언락, 설치 |
| `import_firmware.py`, `odin.py`, `erofs.py`, `f2fs.py`, `ext4_writer.py`, `oneui_policy.py` | 펌웨어 zip으로 베이스 이미지 만들기 |
| `build_rom.py`, `oneui.py`, `ext4img.py`, `ota_image.py`, `ogg_lead.py` | 베이스를 단말에 맞게 고치고 우리 파일 넣기 |
| `make_release.py`, `compile_ours.py`, `ota_patch.py`, `ota_format.py`, `ota_keys.py` | 배포본 만들기(배포하는 사람만 써요) |
| `templates/`, `sdk/` | 이미지에 넣는 파일과 우리 프로그램의 소스, 카드 리더 SDK와 점검 앱 |
| `prebuilt/` | 컴파일한 우리 프로그램. 저장소에는 없고 릴리즈의 묶음에만 있어요 |
| `tests/` | 단말 없이 하는 시험 |

`work/`(설정, 로그, Python 환경)는 저장소에 넣지 않아요. 백업과 빌드는 프로그램 폴더 밖(기본 `~/Documents/connect-oneui`)에 둬요.

## 규칙

- **기기 안전:** 기기에 쓰기 전 경고(예/아니요)는 사용자에게 물어 답을 받고, 에이전트가 스스로 '예'라고 답하지 않아요. 스크립트의 `--confirm` 값과 관리자 암호도 마찬가지예요. 단말 화면을 자동 조작하지 않아요.
- **삼성 파일:** 펌웨어, 거기서 꺼낸 파일, 그것으로 만든 이미지는 저장소나 릴리즈에 넣지 않아요. 삼성의 정책 규칙이나 속성 값이 필요하면 코드에 옮겨 적지 않고 사용자의 펌웨어에서 꺼내요. 업데이트 파일은 `ota_patch.py`가 만든 것만 올려요.
- **서명 키:** `ota.pem`과 `npay-hwtest.p12`는 저장소나 서버에 올리지 않고, 지우거나 새로 만들지 않아요. `ota.pem`이 바뀌면 이미 설치한 단말은 무선으로 업데이트를 받지 못해요.
- **개인 정보:** 시리얼, 백업 해시, 세션 로그(ME_ID, SOC_ID, eMMC CID)는 저장소에 넣지 않아요.
- **같은 이미지:** 같은 펌웨어와 같은 코드면 바이트까지 같은 이미지가 나와야 해요. 시각이나 파일 순서가 섞이지 않게 해요. 달라지면 단말이 무선 업데이트를 받지 못해요.
- **버전 고정:** 도구는 `app/toolchain.lock`, Python 패키지는 `requirements.txt`에 정확한 버전으로 고정하고 공식 체크섬과 대조해요.
- **세 운영체제:** macOS, Linux, Windows의 분기를 함께 고쳐요. `NpayConnect.ps1`은 ASCII와 CRLF로 두고 한국어 문구는 base64로 넣어요. 실제로 돌려 보지 못한 것은 그렇다고 적어요.
- **문구:** 화면의 글은 `t("<화면>.<문구>")`와 `app/locales/<ko|en>/<화면>.json`으로 써요. 한국어는 해요체이고, 두 언어의 키와 자리표시자는 같아야 해요.
- **주석:** 코드의 주석과 docstring은 한국어 "~다"체로 써요. 이미지에 들어가는 셸, rc, cil, xml, C++의 주석은 영어예요.
- **문서:** 한국어 문서와 `.en.md`를 함께 고치고 줄 수를 맞춰요.

## 시험

```sh
QT_QPA_PLATFORM=offscreen work/mtk-venv/bin/python -m unittest discover -s tests
```

창을 고쳤으면 `QT_QPA_PLATFORM=offscreen`에서 `widget.grab().save(...)`로 그려서 눈으로 확인해요. 사용자 화면에는 띄우지 않아요.
