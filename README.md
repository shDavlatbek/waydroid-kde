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
* **Full resolution in a small window**: a 1080 × 2400 phone fits on a laptop
  screen. Android still renders every pixel, only the window is scaled.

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

### Good to know

* A resolution set earlier with `waydroid prop set persist.waydroid.width` (or
  `height`) conflicts with that of the device, so it is cleared on launch.
* To change the resolution or zoom of a running device, edit it and launch it again.
* The log is in `~/.local/state/waydroid-kde/waydroid-kde.log`.

`waydroid-kde` places a small Wayland proxy between Waydroid and KWin, which
requests the title bar and controls the window's size and scale. GPU buffers are
passed through as they are, and the Android images are not modified. See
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
