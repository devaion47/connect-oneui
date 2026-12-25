[한국어](README.md) · English

# Connect One UI

A tool that puts Samsung **One UI 9** (Android 17) on the **Npay Connect** payment terminal. A setup window walks you through the stock backup, the bootloader unlock, and the install, one step at a time.

![Setup window](docs/screenshots/main-en.png)

> **Read this first.** Unlocking and installing erase the data on the terminal and make its payment features unusable. Payment keys and the state of the secure chip are not backed up, so payments may not come back even after you return to stock.

- **This is not an official tool.** It is a personal project with no ties to Naver Pay, Samsung Electronics, or the terminal's maker. Trademarks only identify the products.
- **Use it only on a terminal you own or have permission to modify.** Modifying a rented or contracted terminal may be prohibited.
- **There is no warranty.** You are responsible for the results, including damage, data loss, and contract issues ([GPL-3.0](LICENSE), sections 15 and 16).

## What you need

| Item | Details |
| --- | --- |
| Terminal | Npay Connect (certification number `R-R-Npay-NPC0108`) and its rated 12 V adapter |
| Cable | A USB cable that carries data |
| Computer | Windows 10/11 (x64), macOS, or Linux (x64), with about 70 GB free |
| Samsung firmware | The zip of `X133DXU5CZK3` for the Korean Galaxy Tab A11 Wi-Fi (SM-X133), about 6.5 GB. It is not included. Download it yourself in a browser. Leave it zipped in your Downloads folder: the tool finds it, or waits until the download is complete |

macOS needs [Homebrew](https://brew.sh).

## Getting started

**Windows**: download [NpayConnect.exe](https://github.com/devaion47/connect-oneui/releases/latest/download/NpayConnect.exe) and double-click it. It is not signed, so a "Windows protected your PC" window may appear. If you got the file from this repository's releases, choose More info, then Run anyway. One line in PowerShell does the same.

```powershell
irm https://github.com/devaion47/connect-oneui/releases/latest/download/NpayConnect.ps1 | iex
```

**macOS and Linux**

```sh
curl -fsSL https://github.com/devaion47/connect-oneui/releases/latest/download/NpayConnect.sh | sh
```

The program goes in `C:\connect-oneui` (`~/connect-oneui` on macOS and Linux). When you run it again, it asks whether to get the latest version. Backups and builds are kept separately in `connect-oneui` in your documents folder, so they survive removing the program.

## Steps

| Step | What it does | Writes to the terminal |
| --- | --- | --- |
| 1. Dependencies | Prepares adb, fastboot, and the USB drivers for Windows | No |
| 2. Pre-unlock backup | Reads the whole storage. About 80 minutes, or about 30 without user data | No |
| 3. Bootloader unlock | Unlocks the bootloader | **Yes** |
| 4. Stock backup | Makes the files needed to go back, then zips and checks them | No |
| 5. Install ROM | Makes a One UI image from the firmware zip and installs it | **Yes** |

The tool always asks before it writes to the terminal, and does not write if the serial number or the backup does not match. You can close the window and continue later. You can also make the image ahead of time, without the terminal, under ROM builds.

Keep the backup zip safe. It is the only way back to stock. If you come from another ROM, such as LineageOS, choose the backup made before that ROM was installed. A new backup made now also lets you install One UI, but it cannot bring back stock.

## Updates

After installing, get updates over the air in **Settings > Software update** on the terminal. Your apps and data stay. The update files are in this repository's releases, and only files with the right signature are installed.

If you skipped too many versions to update over the air, the terminal tells you. In that case, make a new image on your computer and choose Update in step 5.

## What changes

- Only the system changes. The stock kernel and drivers stay. The terminal shows up as an SM-X133.
- **Settings > LED light**: controls the color and effects of the front LEDs.
- **Settings > Display > Screen color**: changes the color temperature. It can be warmer only at night or follow the light in the room. To follow the light it opens the camera for a moment every 5 minutes, but no picture is saved or sent.
- **Double tap to wake and touch sensitivity**: the Samsung settings also work on this terminal.
- **RAM Plus**: choose 2 GB or 4 GB of compressed memory. It does not use storage.
- **Hardware check**: an app for checking the screen, sound, cameras, and card reader yourself.
- Torn or missing sounds, screen corners, and the vibration and GPS services were fixed for this terminal.

## What has been checked

Installing, the screen, sound, Wi-Fi, Bluetooth, cameras, double tap to wake, screen color, and over-the-air updates were checked on one terminal (2026-12-22 to 25). Making the image on Windows with `NpayConnect.exe` was also checked (2026-12-24). These have not been checked yet.

- Over-the-air updates from GitHub releases (only from another server)
- The whole install using this release, and Linux
- Returning to stock
- Reading real cards with the card reader, GPS, and the effect of touch sensitivity

Banking and payment apps may not open, because the bootloader is unlocked.

## Samsung files

The releases contain no Samsung files and no images made from them. They only have this tool and the programs we wrote, and the image is made on your computer from your firmware. Do not share the image you make.

## Changing the tool

You are free to change the code. If the image made by your code differs from the release, the build stops. `build_rom.py --modified` makes it anyway, but that image cannot get updates over the air. See [How it works](docs/how-it-works.en.md) for details.

If something goes wrong, see [Troubleshooting](docs/troubleshooting.en.md).

## Credits and license

This tool is a modified version of [npay-connect by nabi-chan](https://github.com/nabi-chan/npay-connect). The backup, the unlock, the setup window, and the card reader service come from that project. If you want LineageOS, use the original tool. In December 2026 it was changed to support only One UI 9, gained firmware conversion, over-the-air updates, and LED control, and got a new window design.

It is released under [GPL-3.0](LICENSE), the same as the original. The Pretendard font is under the [SIL Open Font License 1.1](app/fonts/OFL.txt).
