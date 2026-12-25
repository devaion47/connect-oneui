한국어 · [English](how-it-works.en.md)

# 작동 원리

도구가 무엇을 어떤 순서로 하는지, 고쳐 쓰거나 배포할 때 무엇을 알아야 하는지 적었어요.

## 단말이 켜지는 순서

전원이 들어오면 칩에 새겨진 BROM이 Preloader를, Preloader가 bootloader를, bootloader가 Android를 켜요. Preloader는 전원이 들어올 때만 USB에 잠깐 보여요. 그래서 도구가 "어댑터를 뽑았다가 다시 꽂아 주세요"라고 해요.

| 모드 | USB ID | 쓰는 곳 |
| --- | --- | --- |
| Preloader | `0E8D:2000` | bootloader로 들어가기, BROM으로 내려가기 |
| BROM | `0E8D:0003` | 백업, 언락 |
| Fastboot(bootloader) | `0E8D:201C` | 상태 확인, `vbmeta_a` 쓰기 |
| Fastbootd | `18D1:4EE0` | `system_a` 쓰기, 데이터 포맷 |

## 단계별로 하는 일

1. **의존성 설치**: `app/toolchain.lock`에 버전과 SHA-256을 고정한 도구만 받아요.
2. **언락 전 백업**(`brom_unlock.py`): [mtkclient](https://github.com/bkerler/mtkclient)로 BROM에 들어가 저장장치(약 31GB)를 읽고 `SHA256SUMS`를 남겨요.
3. **언락**(`brom_unlock.py`): `seccfg` 파티션에 언락 상태를 써요. 쓰기 직전에 단말의 `seccfg`가 백업과 같은지 다시 봐요.
4. **순정 백업**(`stock_backup.py`): 백업에서 순정 `system_a`를 꺼내고, 모두 zip으로 묶어 다시 읽어 확인해요.
5. **설치**(`install_rom.py`): `system_a`와 `vbmeta_a`를 써요. '새로 설치'는 `userdata`와 `metadata`도 포맷해요. Preloader, bootloader, 커널, vendor는 건드리지 않아요.

'순정으로 되돌리기'는 순정 `system_a`와 `vbmeta_a`를 다시 쓰고 데이터를 포맷해요. 언락 상태는 그대로예요. '단말 업데이트'는 백업 없이 `system_a`만 써요. 쓰기 전에 `system_a`의 크기를 보고 One UI 9가 깔린 단말이 아니면 멈춰요.

## 이미지를 만드는 방법

1. `import_firmware.py`가 펌웨어 zip에서 삼성의 `system`, `product`, `system_ext`를 꺼내 이미지 하나로 합쳐요. 같은 zip이면 늘 같은 이미지가 나와요.
2. `build_rom.py`가 그 이미지를 단말의 순정 커널과 vendor에 맞게 고치고(`oneui.py`), 우리 프로그램을 넣어요. 우리 프로그램은 릴리즈의 `prebuilt/`에 미리 만들어져 있어서 컴파일러가 필요 없어요.
3. 만든 이미지의 SHA-256이 릴리즈를 만들 때의 값과 같은지 확인해요. 모두의 이미지가 같아야 무선 업데이트를 받을 수 있어요.

## 무선 업데이트

업데이트에는 새로 생긴 바이트만 들어 있어요. 나머지는 단말이 지금 쓰는 시스템에서 가져오라는 안내만 있어요. 그래서 크기가 작고 삼성 파일의 내용이 들어가지 않아요. 만들 때 삼성 내용이 섞이면 멈춰요(`ota_patch.py`).

단말은 `update.txt`의 서명을 이미지에 든 공개 키로 확인하고, 새 시스템을 만들어 해시를 확인한 뒤 그것으로 다시 켜요. 지금 `system_a`와 다른 1MiB 조각만 `/data`에 쓰고 나머지는 `system_a`에서 읽어서(`Table.java`) 오래 걸리지 않아요. 그렇게 할 수 없거나 지난번에 켜지지 않았으면 전체를 써요. `202612241208`에서 올라갈 때는 그 버전이 옛 방식을 쓰므로 전체를 써요. 제대로 켜지면 `system_a`에 옮겨 쓰고, 켜지지 않으면 이전 버전으로 돌아가요.

## 터미널에서 쓰기

창 대신 터미널에서도 같은 일을 할 수 있어요. 창이 켜져 있으면 그 창에 붙어요. Windows에서는 `work\mtk-venv\Scripts\python.exe`를 써요.

```sh
work/mtk-venv/bin/python -m app.cli           # 멈춘 곳부터 이어서
work/mtk-venv/bin/python -m app.cli status    # 지금 상태
work/mtk-venv/bin/python -m app.cli build     # 이미지 만들기
work/mtk-venv/bin/python -m app.cli update    # USB로 업데이트(데이터는 그대로)
work/mtk-venv/bin/python -m app.cli help      # 모든 명령
```

스크립트를 하나씩 쓸 수도 있어요. 단말에 쓰는 스크립트는 `--confirm`에 정해진 값을 넣어야 해요.

```sh
python app/scripts/import_firmware.py <펌웨어.zip> --out base.img
python app/scripts/build_rom.py --base base.img --out my-build
```

## 고쳐서 쓰기

- 이미지에 넣는 파일은 `templates/`, 넣는 코드는 `app/scripts/`에 있어요. 고친 뒤에는 `build_rom.py --modified`로 만들어요.
- `prebuilt/`에 든 프로그램(C++, Java, Kotlin)을 고쳤으면 `make_release.py`로 배포본을 새로 만들어야 해요.
- 켜지지 않을 때는 `build_rom.py --modified --boot-debug log`로 진단용 이미지를 만들어요. 케이블만 꽂으면 누구나 셸을 쓸 수 있으니 원인을 찾은 뒤에는 보통 이미지로 바꿔요.

## 배포본 만들기

자기 저장소에서 배포하려면 먼저 `NpayConnect.sh`와 `NpayConnect.ps1`의 주소를 바꿔요. 서명 키 두 개도 필요해요.

- `ota.pem`: 업데이트 서명 키예요. `ota_keys.py`로 한 번만 만들어요. **잃어버리거나 바꾸면 이미 설치한 단말은 무선으로 업데이트를 받지 못해요.**
- `npay-hwtest.p12`: 하드웨어 점검 앱의 서명 키예요.

```sh
python app/scripts/make_release.py --help
```

`--out`의 `upload/`에 있는 파일을 모두 GitHub 릴리즈에 올려요. 옆의 `build/`에는 삼성 파일이 든 이미지가 있으니 올리지 않아요. 다음 배포본의 업데이트를 만들 때 필요하니 보관해요.
