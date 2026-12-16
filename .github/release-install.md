
## Install

- **The OPPO**: jailbroken. Its USB DAC 7.1 firmware and player patch are then installed from the app's setup assistant (or by hand from [OPPO UDP-205 USB DAC 7.1](https://github.com/run51/oppo-udp205-usb-dac-7.1/releases/latest)).
- **The server**, on Unraid: in the Unraid terminal, `wget -qO- https://raw.githubusercontent.com/run51/oppo-usb-music/main/server/install.sh | sh`, then Docker → Add Container → template "oppo-usb-music"; open the page: the setup assistant starts. Elsewhere: `oppo-usb-music-{V}.tar.gz` below, see the [README](https://github.com/run51/oppo-usb-music#installation).
- **The server, on a Synology** (DSM 7): add our package source `https://run51.github.io/synology-packages/index.json` once (Package Center › Settings › Package Sources, with SynoCommunity's for "Python 3.11"; Trust Level: Any publisher), then install **OPPO USB Music** from Package Center, which offers each new version. `oppo-usb-music-{V}.spk` below is for Manual Install (Package Center offers no updates for it until the source is added). Then give the app read access to your music's shared folder (see the [README](https://github.com/run51/oppo-usb-music#on-a-synology)).
- **The USB player**: Raspberry Pi OS Lite (64-bit) written with Raspberry Pi Imager (a user name, a password, SSH enabled), the Pi plugged into the network and the OPPO's USB DAC input; then, in the app: **Settings > USB player > Install a USB player**.
- **Android**: the `.apk` below (it finds the server by itself and tells you of new versions).

Already installed: **Settings > Updates** in the app.
