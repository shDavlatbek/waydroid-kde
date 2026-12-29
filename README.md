<img align="left" src="data/AppIcon.png" width="64">

# Waydroid

Waydroid uses a container-based approach to boot a full Android system on a
regular GNU/Linux system.

## Overview

Waydroid uses Linux namespaces (user, pid, uts, net, mount, ipc) to run a
full Android system in a container and provide Android applications on
any GNU/Linux-based platform.

The Android system inside the container has direct access to any needed hardware.

The Android runtime environment ships with a minimal customized Android system
image based on [LineageOS](https://lineageos.org/). The image is currently based
on Android 13.

## Waydroid Device Manager for KDE Plasma

This fork adds `waydroid-kde`, which runs Android much like the emulator of
Android Studio does:

![Device manager next to a running device](kde/screenshot.png)

*(Taken with a test pattern in place of Android)*

* **Virtual devices**: pick a hardware profile (Pixel, Galaxy, tablets, desktop,
  TV) or enter any resolution and density.
* **A real title bar**: KWin draws its usual one, so the window moves, minimizes
  and closes like any other. Closing it shuts Android down.
* **Buttons next to the screen**: power, volume, mute, rotate, screenshot, back, home
  and notifications.
* **Full resolution in a small window**: a 1080 × 2400 phone fits on a laptop
  screen. Android still renders every pixel, only the window is scaled.
* **Window mode**: switch it on for a device to have apps open in windows that you
  can move and resize, instead of full screen.

It needs a Plasma **Wayland** session, version 5.27 or later. All devices share
the same apps and data, and one runs at a time.

### Install it

On Debian, Ubuntu, Kubuntu and KDE neon, first add the Waydroid repository, which
has the `python3-gbinder` dependency:
`curl -s https://repo.waydro.id | sudo bash`

Then download both `.deb` files from the
[latest release](https://github.com/shDavlatbek/waydroid-kde/releases/latest)
into one folder, and run there:

    sudo apt install ./waydroid_*_all.deb ./waydroid-kde_*_all.deb

On other distributions install PyQt6 and the dependencies of Waydroid, remove the
packaged `waydroid`, and run `sudo make install` in this repository.

Open **Waydroid Device Manager** from the application menu. It offers to download
Android on the first start. There is also a command line:

    waydroid-kde list
    waydroid-kde run "Pixel 9"
    waydroid-kde stop

### Buttons

They work like the ones of a phone: hold a volume button to keep changing it, or the
power button for the power menu.

* *Rotate* switches between portrait and landscape. Android restarts for that if the
  window would not fit the screen otherwise, or if the image is older than September 2026.
* *Screenshot* saves to `Pictures/Screenshots` inside of Android.
* Android has the button for recent apps in its own navigation bar, as Waydroid does
  not let that key through.

To hide the buttons, edit the device.

### Window mode

The *Window Mode* button turns Waydroid's multi-window mode on or off for the
selected device. It suits tablet and desktop devices best. When it is on:

* Inside the window of the device, apps open as windows on the Android desktop.
* Apps that you start from the application menu of KDE get their own window on your
  desktop, with a title bar drawn by Android. They can move within an area as large
  as the device. Press *Show* in the device manager to get back to the whole screen.

Android has to restart to change the mode. The device manager offers to do so, and
the first launch after a change starts Android twice.

### Good to know

* A resolution set earlier with `waydroid prop set persist.waydroid.width` (or
  `height`) conflicts with that of the device, so it is cleared on launch. Likewise
  the *Window Mode* of the device replaces `persist.waydroid.multi_windows`.
* Closing the window of the device shuts Android down, closing that of a single app
  does not.
* The log is in `~/.local/state/waydroid-kde/waydroid-kde.log`.

`waydroid-kde` places a small Wayland proxy between Waydroid and KWin, which
requests the title bar, adds the buttons, and controls the window's size and scale. GPU
buffers are passed through as they are, and the Android images are not modified. See
[proxy.py](kde/waydroid_kde/proxy.py).

## Install

See install instructions [here](https://docs.waydro.id/usage/install-on-desktops)

## Documentation

Our documentation can be found at [docs.waydro.id](https://docs.waydro.id)

## Reporting bugs

If you have found an issue with Waydroid, please [file a bug](https://github.com/Waydroid/waydroid/issues/new/choose).

## Get in Touch

If you want to get in contact with the developers please feel free to join the
*Waydroid* groups in [Matrix](https://matrix.to/#/#waydroid:matrix.org) or [Telegram](https://t.me/WayDroid).

Our website can be found at [waydro.id](https://waydro.id/)
