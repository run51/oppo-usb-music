
## Install

- **The OPPO**: the USB DAC firmware and its player patch, from [OPPO UDP-205 USB DAC 7.1](https://github.com/run51/oppo-udp205-usb-dac-7.1/releases/latest) (all-in-one zip).
- **The server**, on Unraid: in the Unraid terminal, `wget -qO- https://raw.githubusercontent.com/run51/oppo-usb-music/main/server/install.sh | sh`, then Docker → Add Container → template "oppo-usb-music". Elsewhere: `oppo-usb-music-{V}.tar.gz` below, see the [README](https://github.com/run51/oppo-usb-music#installation).
- **The USB player**: Raspberry Pi OS Lite (64-bit) written with Raspberry Pi Imager (a user name, a password, SSH enabled), the Pi plugged into the network and the OPPO's USB DAC input; then, in the app: **Settings > USB player > Install a USB player**.
- **Android**: `oppo-usb-music-{V}.apk` below.

Already installed: **Settings > Updates** in the app.
