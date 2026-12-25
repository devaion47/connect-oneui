[한국어](how-it-works.md) · English

# How it works

What the tool does and in what order, and what to know before you change it or release your own.

## How the terminal starts

When power comes on, the BROM built into the chip starts the Preloader, the Preloader starts the bootloader, and the bootloader starts Android. The Preloader shows up on USB only briefly after power-on. That is why the tool asks you to unplug the adapter and plug it back in.

| Mode | USB ID | Used for |
| --- | --- | --- |
| Preloader | `0E8D:2000` | Entering the bootloader, going down to BROM |
| BROM | `0E8D:0003` | Backup and unlock |
| Fastboot (bootloader) | `0E8D:201C` | Checking state, writing `vbmeta_a` |
| Fastbootd | `18D1:4EE0` | Writing `system_a`, formatting data |

## What each step does

1. **Dependencies**: downloads only the tools whose version and SHA-256 are pinned in `app/toolchain.lock`.
2. **Pre-unlock backup** (`brom_unlock.py`): enters BROM with [mtkclient](https://github.com/bkerler/mtkclient), reads the storage (about 31 GB), and writes `SHA256SUMS`.
3. **Unlock** (`brom_unlock.py`): writes the unlocked state to the `seccfg` partition. Right before writing, it checks again that the terminal's `seccfg` matches the backup.
4. **Stock backup** (`stock_backup.py`): extracts the stock `system_a` from the backup, zips everything, and reads it back to check it.
5. **Install** (`install_rom.py`): writes `system_a` and `vbmeta_a`. Install also formats `userdata` and `metadata`. The Preloader, bootloader, kernel, and vendor are not touched.

Return to stock writes the stock `system_a` and `vbmeta_a` back and formats the data. The bootloader stays unlocked. Update device writes only `system_a` and needs no backup. Before writing, it checks the size of `system_a` and stops if the terminal does not run One UI 9.

## How the image is made

1. `import_firmware.py` takes Samsung's `system`, `product`, and `system_ext` out of the firmware zip and joins them into one image. The same zip always gives the same image.
2. `build_rom.py` adapts that image to the terminal's stock kernel and vendor (`oneui.py`) and adds our programs. Those are already built in the release's `prebuilt/`, so no compiler is needed.
3. It checks that the image's SHA-256 matches the one from when the release was made. Everyone needs the same image to get updates over the air.

## Over-the-air updates

An update holds only the bytes that are new. For the rest, it only says where to find them in the system the terminal is running. That keeps it small and free of Samsung's content. If any Samsung content gets in, making the update stops (`ota_patch.py`).

The terminal checks the signature of `update.txt` with the public key in the image, builds the new system, checks its hash, and restarts into it. Only the 1 MiB pieces that differ from the current `system_a` are written to `/data` and the rest is read from `system_a` (`Table.java`), so it does not take long. If that is not possible, or the last update did not start, the whole system is written. An update from `202612241208` writes the whole system, because that version still uses the old way. If it starts properly, it is copied to `system_a`. If not, the terminal goes back to the previous version.

## Using the terminal

You can do the same things from a command line instead of the window. If the window is open, the command attaches to it. On Windows, use `work\mtk-venv\Scripts\python.exe`.

```sh
work/mtk-venv/bin/python -m app.cli           # continue where it stopped
work/mtk-venv/bin/python -m app.cli status    # current state
work/mtk-venv/bin/python -m app.cli build     # make an image
work/mtk-venv/bin/python -m app.cli update    # update over USB, keeping data
work/mtk-venv/bin/python -m app.cli help      # all commands
```

You can also run the scripts one by one. Scripts that write to the terminal need a set value in `--confirm`.

```sh
python app/scripts/import_firmware.py <firmware.zip> --out base.img
python app/scripts/build_rom.py --base base.img --out my-build
```

## Changing it

- Files that go in the image are in `templates/`, and the code that adds them is in `app/scripts/`. After a change, build with `build_rom.py --modified`.
- If you change a program that ships in `prebuilt/` (C++, Java, Kotlin), make a new release with `make_release.py`.
- If it does not start, make a diagnostic image with `build_rom.py --modified --boot-debug log`. Anyone with a cable can get a shell on it, so go back to a normal image once you find the cause.

## Making a release

To release from your own repository, first change the addresses in `NpayConnect.sh` and `NpayConnect.ps1`. You also need two signing keys.

- `ota.pem`: signs updates. Make it once with `ota_keys.py`. **If you lose or change it, terminals that are already installed can no longer update over the air.**
- `npay-hwtest.p12`: signs the hardware check app.

```sh
python app/scripts/make_release.py --help
```

Upload every file in `upload/` under `--out` to a GitHub release. The `build/` folder next to it holds an image with Samsung files, so do not upload it. Keep it, because the next release needs it to make updates.
