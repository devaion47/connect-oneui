[한국어](README.md) · English

# Connect One UI

A tool that puts Samsung **One UI 9** (Android 17) on the **Npay Connect** payment terminal. A setup window walks you through the stock backup, the bootloader unlock, and the install, one step at a time.

![Setup window](docs/screenshots/step2-reading-en.png)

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

## Buttons in the window

![Install screen](docs/screenshots/main-en.png)

The color behind the terminal on the left shows the current state. Gray is waiting, blue is working, orange means there is something for you to do, green is done, and red is stopped.

| Button | What it does | When you can press it |
| --- | --- | --- |
| **Next** | Does the one step written on the button, then stops. Press it again for the next step | While idle |
| **Stop** | Stops the current work. Next does that step again | While working, but not while it writes to the terminal |
| **Back** | Goes back one step. What is already written to the terminal stays | While idle, from step 2 |
| **Start over** | Appears in place of Next after all steps. Clears your progress and opens the first screen | After everything is done |
| **Reset** (top right) | Clears your progress and opens the first screen. Backups, builds, and the terminal stay as they are | While idle |
| **Show log / Hide log** | Opens or closes the detailed log. It opens by itself while working and after a stop | Any time |
| **Install** (top tab) | The five install steps | When no update or build is running |
| **Update device** (top tab) | Moves a terminal that runs One UI 9 to the new version and keeps your data. It asks before it starts | While idle |
| **ROM builds** (top tab) | The images you have made. The number shows how many | While idle |
| **New build**, **Folder** | On the ROM builds screen, make a new image or open the folder of an image | While idle |

## Steps

| Step | What it does | Writes to the terminal |
| --- | --- | --- |
| 1. Dependencies | Prepares adb, fastboot, and the USB drivers for Windows | No |
| 2. Pre-unlock backup | Reads the whole storage. About 80 minutes, or about 30 without user data | No |
| 3. Bootloader unlock | Unlocks the bootloader | **Yes** |
| 4. Stock backup | Makes the files needed to go back, then zips and checks them | No |
| 5. Install ROM | Makes a One UI image from the firmware zip and installs it | **Yes** |

The tool always asks before it writes to the terminal, and does not write if the serial number or the backup does not match. You can close the window and continue later.

### First screen

![First screen](docs/screenshots/start-en.png)

1. Choose **Install on a terminal** if this is your first time.
2. Choose the folder for backups. The disk needs plenty of free space.
3. **Start** opens the install screen. Nothing is done yet.

### 1. Dependencies

![Dependencies](docs/screenshots/step1-en.png)

Press **Next**. The tool looks for missing programs and asks whether to install them. On Windows, an administrator prompt appears for the USB driver. Choose Yes. You don't need to connect the terminal yet.

### 2. Pre-unlock backup

![Screen asking you to replug the adapter](docs/screenshots/step2-adapter-en.png)

1. Connect the terminal to the computer over USB and press **Next**.
2. When the screen turns orange, leave USB connected, unplug **only the 12 V adapter**, and plug it back in after 3 seconds. The terminal's screen stays off, which is normal. If it doesn't work the first time, you can try as often as you need.
3. Choose what to back up. **Everything** is the default. **Skip userdata** is faster, but the original user data will not come back when you return to stock.
4. If it asks you to replug the adapter, do it once more.

![Reading the storage](docs/screenshots/step2-reading-en.png)

Do not touch the cable or the adapter while it reads. This backup can't be resumed, so if it is cut off it starts from the beginning. Keep the computer from going to sleep.

### 3. Bootloader unlock

![Confirmation before writing to the terminal](docs/screenshots/step3-en.png)

1. It asks whether the bootloader is locked. Choose **Locked** the first time, or **Not sure** if you don't know.
2. A red confirmation appears. This is the first step that writes to the terminal, so No is the default. Read it and choose **Proceed**.
3. Replug the adapter when asked. You may need to do it once more when the tool checks the unlock.

### 4. Stock backup

![Packing the backup](docs/screenshots/step4-en.png)

This makes the files needed to go back to stock and packs them in one zip. When it finishes, copy the zip to another disk too. **It is the only way back to stock.**

If you come from another ROM, such as LineageOS, choose the backup made before that ROM was installed. A new backup made now also lets you install One UI, but it cannot bring back stock.

### 5. Install ROM

![Choosing how to install](docs/screenshots/step5-choose-en.png)

1. Choose how to install. The first time, it is **Install**.
2. Choose an image you already made, or make one from the Samsung firmware zip. The tool finds the zip in your Downloads folder.
3. The tool checks the backup, the image, and the terminal, then shows a red confirmation. **Proceed** starts writing.

![Writing to the terminal](docs/screenshots/step5-writing-en.png)

You can't stop while it writes. Do not unplug the adapter or the cable, and do not close the window.

![Finished](docs/screenshots/finished-en.png)

The terminal restarts when it is done. The first start can take about 15 minutes, so do not unplug the adapter.

## Making the image ahead of time

![ROM builds screen](docs/screenshots/builds-en.png)

On the **ROM builds** tab, **New build** makes an image without the terminal. You can choose it in step 5. Making it before the terminal arrives makes the install faster.

## Updates

After installing, get updates over the air in **Settings > Software update** on the terminal. Your apps and data stay. The update files are in this repository's releases, and only files with the right signature are installed.

If an update can't be installed over the air, the terminal tells you. In that case, get the new version of the tool and press **Update device** at the top of the window. It makes the image and writes it to the terminal over USB. Your apps and data stay. You need the stock backup from the first install and the Samsung firmware zip.

![Starting an update](docs/screenshots/update-en.png)

## What to do when something happens

![Stopped screen](docs/screenshots/stopped-en.png)

When the tool stops, the screen turns red and the log opens. The red lines give the reason. Fix it and press **Next** to do that step again.

| What happened | What to do |
| --- | --- |
| You replugged the adapter but the terminal is not found | Leave USB connected, unplug the adapter, and plug it back in after 3 seconds. If that fails, check that the cable carries data and try another USB port |
| The terminal is not found, only on Windows | Go to step 1 with **Back** and install the USB driver again. Choose Yes in the administrator prompt |
| The backup was cut off | Press **Next** and agree to delete the leftover files. The backup starts from the beginning |
| It says there is not enough disk space | Free up space, or press **Reset** and choose another folder |
| The window or the computer was closed | Open the tool again and answer **Yes** to "Continue where you left off?" |
| **Stop** can't be pressed | It is writing to the terminal. Leave the adapter and the cable until it finishes |
| `preflight failed` | Nothing has been written to the terminal yet. Look at the line just above it in the log. Often the backup is from another terminal |
| The install failed | Replug the adapter, press **Next**, and choose the same way again |
| The terminal doesn't start after installing | Wait about 15 minutes. If it still doesn't start, choose **Install** again in step 5. If the recovery screen asks to erase data, do not erase it |
| The terminal tells you to update with a computer | Get the new version of the tool and press **Update device** |
| You want to go back to stock | Choose **Return to stock** in step 5. It erases the data, and it has not been checked on a real terminal yet |

Every error message is in [Troubleshooting](docs/troubleshooting.en.md). If you are still stuck, open an [issue](https://github.com/devaion47/connect-oneui/issues) with the step and the red lines. Remove the terminal's serial number and other IDs from the log first.

## What changes

- Only the system changes. The stock kernel and drivers stay. The terminal shows up as an SM-X133.
- **Settings > LED light**: controls the color and effects of the front LEDs.
- **Settings > Display > Screen color**: changes the color temperature. It can be warmer only at night or follow the light in the room. To follow the light it opens the camera for a moment every 5 minutes, but no picture is saved or sent.
- **Double tap to wake and touch sensitivity**: the Samsung settings also work on this terminal.
- **RAM Plus**: choose 2 GB or 4 GB of compressed memory. It does not use storage.
- **Quick Share**: exchanges files with Galaxy phones. It does not connect to AirDrop on an iPhone.
- **Hardware check**: an app for checking the screen, sound, cameras, and card reader yourself.
- Torn or missing sounds, screen corners, and the vibration and GPS services were fixed for this terminal.

## What has been checked

Installing, the screen, sound, Wi-Fi, Bluetooth, cameras, double tap to wake, screen color, receiving with Quick Share, and updates over USB and over the air were checked on one terminal (2026-12-22 to 25). Making the image on Windows with `NpayConnect.exe` was also checked (2026-12-24). These have not been checked yet.

- Over-the-air updates from GitHub releases (only from another server)
- The whole install using this release, and Linux
- The whole Update device process in the new window (only the same update script, run in a terminal)
- Sending with Quick Share, Smart View, and Samsung Cloud sync
- Returning to stock
- Reading real cards with the card reader, GPS, and the effect of touch sensitivity

Banking and payment apps may not open, because the bootloader is unlocked.

## Samsung files

The releases contain no Samsung files and no images made from them. They only have this tool and the programs we wrote, and the image is made on your computer from your firmware. Do not share the image you make.

## Changing the tool

You are free to change the code. If the image made by your code differs from the release, the build stops. `build_rom.py --modified` makes it anyway, but that image cannot get updates over the air. See [How it works](docs/how-it-works.en.md) for details.

## Credits and license

This tool is a modified version of [npay-connect by nabi-chan](https://github.com/nabi-chan/npay-connect). The backup, the unlock, the setup window, and the card reader service come from that project. If you want LineageOS, use the original tool. In December 2026 it was changed to support only One UI 9, gained firmware conversion, over-the-air updates, and LED control, and got a new window design.

It is released under [GPL-3.0](LICENSE), the same as the original. The Pretendard font is under the [SIL Open Font License 1.1](app/fonts/OFL.txt).
