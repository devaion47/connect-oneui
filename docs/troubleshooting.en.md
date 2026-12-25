[한국어](troubleshooting.md) · English

# Troubleshooting

Look for the message you see on screen. After fixing the cause, press Next to continue from the step that stopped.

Details are under Show log in the window, and also in `work/logs/` in the program folder. The backup and unlock logs (`probe-…log`, `backup-…log`, `unlock-…log`) contain the terminal's unique numbers, so do not post them publicly.

## Starting up

| Message or symptom | What to do |
| --- | --- |
| A "Windows protected your PC" window appears | The program is not signed. If you got the file from this repository's releases, choose More info, then Run anyway. |
| `Could not download the code`, `Could not download Python` | Check your internet connection and firewall, then run it again. |
| `SHA-256 … does not match` | The download is damaged. Run it again. |
| `<folder> is not empty` | The install folder has other files. Set `NPAY_HOME` to an empty folder and run it again. |
| The window does not appear | Look for the error in `work/gui.log` in the program folder (also `work\gui.err.log` on Windows). |
| `This folder has no prebuilt programs (prebuilt)` | You downloaded GitHub's "Source code". Install with the launcher from a release. |

## USB connection

### `Timed out. The target device was not found.`

Leave USB plugged in, unplug the 12 V adapter, and plug it back in after 3 seconds. If the screen is off, hold the power button for more than 3 seconds. If that does not help, check that the cable carries data and try another USB port.

### `More than one USB target`

Unplug other Android devices and leave only the terminal.

### `A 0E8D device is still on USB` or `Could not confirm the BROM handshake`

Unplug the adapter, wait for the message that the 0E8D device is gone, and plug it back in. It often fails the first time, and trying several times is fine.

### `Not all WinUSB drivers were installed` (Windows)

Run step 1 again and choose Yes when Windows asks for permission. If it keeps happening, look at `work\drivers\winusb.log`.

### `This step can't continue without the administrator password` (macOS)

The backup and the unlock need direct access to USB, which requires your computer's password. Continue again and enter it.

## Backup and unlock

| Message | What to do |
| --- | --- |
| `Not enough disk space` | Free up space or choose a folder on another disk. The backup needs about 32 GB. |
| `The last pre-unlock backup stopped midway` | It cannot be resumed. Delete the leftover files and start again. |
| `Backup check failed` | If you have not unlocked yet, back up again to a new folder. If you have, use the backup zip you kept. |
| `The device's seccfg differs from the saved pre-unlock copy` | You may have chosen another terminal's backup. Nothing was written to the terminal. |
| `Not unlocked=yes, secure=no` | Unplug the adapter, plug it back in, and press Next to check again. |
| `Invalid stock vbmeta_a` | An older copy of the tool stops here when the backup was made after another ROM, such as LineageOS, had been installed. Get the tool again and continue. If the message still appears, the backup file is damaged. |
| `The connected device differs from the one in the session's device.json` | Choose the backup folder or zip of this terminal. |

## Making the image

| Message | What to do |
| --- | --- |
| `This firmware cannot be used` | You need the zip of `X133DXU5CZK3` for the Korean SM-X133. Choose it without unzipping. |
| `The firmware file is damaged or in an unknown format` | Download the firmware again. |
| `The new image does not match the known values` | Check that the zip is unmodified and try again. |
| `The image SHA-256 does not match any known base image` | Build again and choose Make it again from the firmware zip. |
| `The image is not the same as the released one` | If you did not change the tool, install it again. If you did, see [Changing it](how-it-works.en.md#changing-it). |

## Installing

### `preflight failed`

This check runs before anything is written, so the terminal is unchanged. The message just above it gives the cause. Usually the backup belongs to another terminal, or the bootloader is not unlocked.

### `… failed. Check the device mode`

1. Unplug the adapter and plug it back in.
2. Press Next and choose the same option again. It writes everything from the start.
3. If it keeps failing, choose Return to stock.

Installing does not touch the Preloader or the bootloader, so you can reconnect even if it stops halfway. `Failed to fetch first 1048576 bytes of super partition` is not a failure, and you can ignore it.

### `This differs from the installed ROM, so it cannot be updated without erasing the data`

The terminal has a system other than One UI 9. Choose Install. This erases the data.

### It does not start

The first start can take a while, so wait about 15 minutes. If it still does not start, choose Install again or Return to stock. If the recovery screen offers to erase the data, **do not do it.** That also erases other information the terminal needs.

This tool was checked on only one terminal, with kernel 6.6.82. A terminal with different firmware may not start.

## Over-the-air updates

| Message | What to do |
| --- | --- |
| `Couldn't reach the update server` | Check the internet connection and the terminal's date and time, then try again later. |
| `The signature of this update could not be confirmed, so it was not used` | You may be on public Wi-Fi that needs a sign-in. Try another network. |
| A message about free space | Free up the amount shown on screen. |
| It tells you to update with a computer | You skipped too many versions, or the update adds Samsung apps. Get the new version of the tool and press Update device at the top of the window. Your data stays. |
| It went back to the previous version | If the power was cut during the update, install it again. Otherwise the new version may have a problem. |
| It stopped at the bootloader screen after restarting | Unplug the adapter and plug it back in. It starts with the previous version. |

Images made with `--modified` cannot get updates over the air.

## Good to know

- The terminal has no battery, so it always shows 100%.
- There is no LTE and no Samsung camera app. You can take pictures with another camera app.
- Banking and payment apps may not open on a terminal with an unlocked bootloader.
- `Return to stock` has not been tried on a real terminal yet.
