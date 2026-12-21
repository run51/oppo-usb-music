#!/bin/bash
# OPPO USB Music - USB player installer (Raspberry Pi OS Lite 64-bit / Debian 13 or later, arm64 or amd64).
#
#   sudo ./install.sh --server http://192.168.1.20:8098 --music nfs://192.168.1.20/volume1/music [options]
#
# Installs, on a computer plugged into the OPPO UDP-205's USB DAC input (multichannel USB firmware):
#   - MPD with SACD / DVD-Audio disc images (Maxim Anisiutkin's build) and this project's channel-layout patch:
#     the prebuilt package of the "mpd-packages" release, or built here when there is none (30-60 min on a Pi 4);
#   - the music share, read only, where OPPO USB Music's libraries are (NFS or SMB);
#   - the agent (port 8095), which hands the DAC over between MPD and the renderers and tells the server;
#   - CamillaDSP and its ALSA plugin (parametric EQ, upsampling), unless --no-dsp;
#   - optional renderers: AirPlay (--airplay), Spotify Connect (--spotify), UPnP (--upnp);
#   - optional Roon output: Roon Labs' Roon Bridge (--roon), downloaded from Roon's own server (never bundled).
# Run it again to update or to add a renderer: what is already there is kept or refreshed.
#
# Options:
#   --server URL       OPPO USB Music's address, e.g. http://192.168.1.20:8098
#   --music URL        the music share: nfs://host/export/path or smb://host/share[/path]
#   --smb-user NAME    SMB user (asked for its password; without it the share is mounted as a guest)
#   --name NAME        the name AirPlay, Spotify and UPnP show (default: OPPO UDP-205)
#   --airplay --spotify --upnp   the renderers to install
#   --no-airplay --no-spotify --no-upnp   a renderer off (with --reuse: switched off and left installed)
#   --roon             Roon Bridge: the player becomes a Roon audio device (its name is set in Roon)
#   --no-roon          Roon Bridge off: removed again if this installer put it there
#   --no-dsp           no CamillaDSP
#   --mpd-deb FILE     install this MPD package (made by mpd-deb.sh) instead of downloading it
#   --reuse            the options of the last install (an update); the options given replace them
#   --yes              no questions (the missing values are an error)
# REBUILD_MPD=1 builds MPD here even when a package is there; SMB_PASS gives the SMB password without asking.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
ARGS="$*"                       # for the log (the options are read below)
LOG=/var/log/oppo-usb-music-install.log
SERVER="" MUSIC="" SMB_USER="" NAME="OPPO UDP-205" AIRPLAY=0 SPOTIFY=0 UPNP=0 ROON=0 DSP=1 YES=0 MPD_DEB=""
MOUNT=/mnt/music MPD_USER=mpd CARD=O71
CAMILLA_VERSION=4.1.3
ALSA_CDSP_REV=1a1b0a3e452f87372881ffaa9391a11d0ff6d541
MPD_PKG_URL=${MPD_PKG_URL:-https://github.com/run51/oppo-usb-music/releases/download/mpd-packages}
CONF_DIR=/etc/oppo-usb-music
# this player's version: VERSION in the bundle the app sends, else the server's, next to it in the repository
PLAYER_VERSION=$(cat "$HERE/VERSION" 2>/dev/null || sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$HERE/../server/server.py" 2>/dev/null)
PLAYER_VERSION=${PLAYER_VERSION:-unknown}
# Roon Bridge as the last install left it (a --no-roon removes it only when this installer had put it there)
PREV_ROON=$(sed -n 's/^ROON=//p' "$CONF_DIR/install.conf" 2>/dev/null | tail -1) || true
ROON_URL=${ROON_URL:-https://download.roonlabs.net/builds}   # Roon Labs' own download server

# say STEP TITLE: a step; with OUM_STEPS=1 (the app runs the install) also a line the app reads
say()  { local id=$1; shift; [ "${OUM_STEPS:-}" = 1 ] && echo "@@step $id"
         printf '\n\033[1m== %s\033[0m\n' "$*"; echo "== $*" >>"$LOG"; }
info() { printf '   %s\n' "$*"; echo "   $*" >>"$LOG"; }
warn() { printf '\033[33m   ! %s\033[0m\n' "$*"; echo "   ! $*" >>"$LOG"; }
die()  { printf '\033[31m   x %s\033[0m\n' "$*" >&2; echo "   x $*" >>"$LOG"; [ "${OUM_STEPS:-}" = 1 ] && echo "@@failed $*"; exit 1; }
ask()  { local v; [ "$YES" = 1 ] && die "missing: $1 (see --help)"; read -r -p "   $1: " v </dev/tty; echo "$v"; }

for a in "$@"; do   # --reuse first: the options given after it, wherever they are, replace the saved ones
  if [ "$a" = --reuse ]; then
    [ -f "$CONF_DIR/install.conf" ] || { echo "--reuse: no previous install ($CONF_DIR/install.conf)" >&2; exit 1; }
    . "$CONF_DIR/install.conf"
  fi
done
while [ $# -gt 0 ]; do
  case "$1" in
    --reuse) ;;
    --server) SERVER=${2:-}; shift ;;
    --music) MUSIC=${2:-}; shift ;;
    --smb-user) SMB_USER=${2:-}; shift ;;
    --name) NAME=${2:-}; shift ;;
    --airplay) AIRPLAY=1 ;;
    --spotify) SPOTIFY=1 ;;
    --upnp) UPNP=1 ;;
    --roon) ROON=1 ;;
    --no-airplay) AIRPLAY=0 ;;
    --no-spotify) SPOTIFY=0 ;;
    --no-upnp) UPNP=0 ;;
    --no-roon) ROON=0 ;;
    --no-dsp) DSP=0 ;;
    --mpd-deb) MPD_DEB=${2:-}; shift ;;
    --yes) YES=1 ;;
    -h|--help) sed -n '2,29p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option $1 (see --help)" ;;
  esac
  shift
done

[ "$(id -u)" = 0 ] || die "run it with sudo"
: >>"$LOG"
echo "---- $(date) install.sh $ARGS" >>"$LOG"

# ---------------------------------------------------------------------------------------------- checks
say check "Checking this computer"
# read in a subshell: os-release defines NAME, which would replace the renderers' name
OS_ID=$(. /etc/os-release; echo "${ID:-}")
OS_CODENAME=$(. /etc/os-release; echo "${VERSION_CODENAME:-}")
OS_PRETTY=$(. /etc/os-release; echo "${PRETTY_NAME:-unknown}")
case "$OS_ID" in debian|raspbian) ;; *) warn "made for Debian / Raspberry Pi OS; this is $OS_PRETTY" ;; esac
case "$OS_CODENAME" in
  trixie) ;;
  buster|bullseye|bookworm)   # MPD 0.25 is C++23: gcc 13 or later
    die "Debian 13 (trixie) or later is needed, this is $OS_PRETTY (on a Raspberry Pi: the current Raspberry Pi OS Lite 64-bit)" ;;
  *) warn "tested on Debian 13 (trixie); this is ${OS_CODENAME:-?}" ;;
esac
DEB_ARCH=$(dpkg --print-architecture)    # not uname: a 32-bit Raspberry Pi OS can run a 64-bit kernel
case "$DEB_ARCH" in
  arm64) CAMILLA_ARCH=aarch64 ;;
  amd64) CAMILLA_ARCH=amd64 ;;
  *) die "64-bit only (arm64 or amd64); this system is $DEB_ARCH (on a Raspberry Pi: Raspberry Pi OS Lite 64-bit)" ;;
esac
command -v systemctl >/dev/null || die "systemd is needed"
info "$OS_PRETTY, $DEB_ARCH"
if grep -q "$CARD" /proc/asound/cards 2>/dev/null; then
  info "the OPPO's USB DAC is there: $(grep "\[$CARD" /proc/asound/cards | sed 's/^ *//')"
else
  warn "the OPPO's USB DAC (card $CARD) is not seen now: switch the OPPO on, on its USB DAC input; the install goes on"
fi

[ -n "$SERVER" ] || SERVER=$(ask "OPPO USB Music's address (e.g. http://192.168.1.20:8098)")
[ -n "$MUSIC" ] || MUSIC=$(ask "the music share (nfs://host/export or smb://host/share)")
SERVER=${SERVER%/}
case "$SERVER" in http://*|https://*) ;; *) SERVER="http://$SERVER" ;; esac
case "$MUSIC" in nfs://*|smb://*) ;; *) die "--music: nfs://host/export or smb://host/share" ;; esac
# ---------------------------------------------------------------------------------------------- packages
say packages "Installing the packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >>"$LOG" 2>&1
PKGS="ca-certificates curl python3 alsa-utils mpc nfs-common cifs-utils gnupg dfu-util"   # dfu-util: the OPPO's USB DAC firmware
[ "$DSP" = 1 ] && PKGS="$PKGS git make gcc libc6-dev pkg-config libasound2-dev"    # the CamillaDSP ALSA plugin
apt-get install -y -qq --no-install-recommends $PKGS >>"$LOG" 2>&1 || die "apt-get failed (see $LOG)"
info "done"
if curl -s -m 5 "$SERVER/api/library" -o /dev/null; then info "OPPO USB Music answers at $SERVER"; else warn "OPPO USB Music does not answer at $SERVER (the install goes on)"; fi

# ---------------------------------------------------------------------------------------------- user, folders
id "$MPD_USER" >/dev/null 2>&1 || useradd --system --home-dir /var/lib/mpd --no-create-home --shell /usr/sbin/nologin "$MPD_USER"
usermod -a -G audio "$MPD_USER"
install -d -o "$MPD_USER" -g audio /var/lib/mpd /var/lib/mpd/music /var/lib/mpd/playlists
# what MPD does not index, in every library (MPD carries a folder's .mpdignore down to its sub-folders): a NAS's
# thumbnails (Synology @eaDir), recycle bins, macOS's resource files. A line starting with # is a comment there:
# "?recycle" stands for Synology's "#recycle".
printf '%s\n' '@eaDir' '?recycle' '?snapshot' '$RECYCLE.BIN' 'System Volume Information' '.AppleDouble' '._*' \
  >/var/lib/mpd/music/.mpdignore
install -d "$MOUNT"

# ---------------------------------------------------------------------------------------------- music share
say share "Mounting the music share ($MUSIC), read only"
REST=${MUSIC#*://}; HOST=${REST%%/*}; PATH_PART=/${REST#*/}
[ "$PATH_PART" != "/$REST" ] || die "--music: the share's path is missing ($MUSIC)"
sed -i "\#[[:space:]]$MOUNT[[:space:]]#d" /etc/fstab
fstab_escape() { printf '%s' "$1" | sed 's/ /\\040/g'; }      # a space in a share's name or path: \040 in fstab
case "$MUSIC" in
  nfs://*)
    echo "$HOST:$(fstab_escape "$PATH_PART") $MOUNT nfs ro,soft,nofail,_netdev,x-systemd.automount 0 0" >>/etc/fstab ;;
  smb://*)
    CRED=/etc/oppo-usb-music-smb
    if [ -n "$SMB_USER" ]; then
      if [ -z "${SMB_PASS:-}" ] && [ -f "$CRED" ] && grep -qx "username=$SMB_USER" "$CRED"; then
        :   # an update: the saved password stays
      else
        [ -n "${SMB_PASS:-}" ] || { read -r -s -p "   SMB password for $SMB_USER: " SMB_PASS </dev/tty; echo; }
        umask 077; printf 'username=%s\npassword=%s\n' "$SMB_USER" "$SMB_PASS" >"$CRED"; umask 022
      fi
      OPTS="credentials=$CRED"
    else
      OPTS="guest"
    fi
    # noserverino: the file numbers come from the Pi, not the server (a server on FUSE, as NTFS through ntfs-3g or
    # Unraid's user shares, may change its own)
    echo "//$HOST$(fstab_escape "$PATH_PART") $MOUNT cifs ro,$OPTS,iocharset=utf8,noserverino,nofail,_netdev,x-systemd.automount 0 0" >>/etc/fstab ;;
esac
systemctl daemon-reload
umount "$MOUNT" 2>/dev/null || true
if mount "$MOUNT" >>"$LOG" 2>&1 && [ -n "$(ls -A "$MOUNT" 2>/dev/null)" ]; then
  info "mounted: $(ls "$MOUNT" | head -8 | tr '\n' ' ')"
else
  warn "the share could not be mounted now (see $LOG); it is in /etc/fstab and mounted on first use"
fi

# ---------------------------------------------------------------------------------------------- MPD (SACD build)
say mpd "MPD with SACD disc images"
MPD_ID=$(sh "$HERE/mpd-pkg-id.sh")
PKG_FILE="mpd-sacd-oppo_${OS_CODENAME}_${DEB_ARCH}.deb"
pkg_matches() {   # is this .deb the build of this installer's files, for this system?
  dpkg-deb -f "$1" Version 2>/dev/null | grep -q "+oppo\.$MPD_ID~$OS_CODENAME\$" \
    && [ "$(dpkg-deb -f "$1" Architecture)" = "$DEB_ARCH" ]
}
MPD_PKG="" TMP=""
if [ -z "${REBUILD_MPD:-}" ] && dpkg-query -W -f='${Version}' mpd-sacd-oppo 2>/dev/null | grep -q "+oppo\.$MPD_ID~"; then
  info "already installed: $(/usr/local/bin/mpd --version | head -1), package $(dpkg-query -W -f='${Version}' mpd-sacd-oppo)"
else
  if [ -n "$MPD_DEB" ]; then
    [ -f "$MPD_DEB" ] || die "--mpd-deb: $MPD_DEB is not there"
    pkg_matches "$MPD_DEB" || die "--mpd-deb: $MPD_DEB is not the build this installer expects ($MPD_ID, $OS_CODENAME $DEB_ARCH)"
    MPD_PKG=$(realpath "$MPD_DEB")
  elif [ -z "${REBUILD_MPD:-}" ]; then
    TMP=$(mktemp -d); chmod 755 "$TMP"
    if curl -fsSL -o "$TMP/$PKG_FILE" "$MPD_PKG_URL/$PKG_FILE" 2>>"$LOG" \
       && curl -fsSL -o "$TMP/SHA256SUMS" "$MPD_PKG_URL/SHA256SUMS" 2>>"$LOG" \
       && (cd "$TMP" && grep " $PKG_FILE\$" SHA256SUMS | sha256sum -c --quiet - >>"$LOG" 2>&1); then
      if pkg_matches "$TMP/$PKG_FILE"; then MPD_PKG=$TMP/$PKG_FILE
      else info "the prebuilt package is another build than this installer's ($MPD_ID)"; fi
    else
      info "no prebuilt package for $OS_CODENAME $DEB_ARCH"
    fi
  fi
  if [ -n "$MPD_PKG" ]; then
    apt-get install -y -qq --allow-downgrades "$MPD_PKG" >>"$LOG" 2>&1 || die "the MPD package did not install (see $LOG)"
    info "installed: $(/usr/local/bin/mpd --version | head -1), package $(dpkg-query -W -f='${Version}' mpd-sacd-oppo)"
  elif [ -z "${REBUILD_MPD:-}" ] && /usr/local/bin/mpd --version 2>/dev/null | grep -q sacdiso; then
    info "already installed, built here: $(/usr/local/bin/mpd --version | head -1) (REBUILD_MPD=1 to build it again)"
  else
    info "building it here: 30-60 min on a Raspberry Pi 4"
    apt-get install -y -qq --no-install-recommends $(grep -v '^#' "$HERE/mpd-build-deps.txt") >>"$LOG" 2>&1 \
      || die "apt-get failed (see $LOG)"
    if dpkg-query -W mpd-sacd-oppo >/dev/null 2>&1; then dpkg -r mpd-sacd-oppo >>"$LOG" 2>&1; fi
    MPD_SRC=/usr/local/src/MPD-sacd sh "$HERE/build-mpd-sacd.sh" >>"$LOG" 2>&1 || die "MPD did not build (see $LOG)"
    info "built: $(/usr/local/bin/mpd --version | head -1)"
  fi
  if [ -n "$TMP" ]; then rm -rf "$TMP"; fi
fi
install -d /usr/local/etc
# The live-spectrum output (player/spectrum/install.sh) lives in mpd.conf between two markers: an update that rewrites
# the file from the template must put it back, else the TV player's spectrum analyser stops (MPD has no 'spectrum' output).
SPECTRUM_BLOCK=""
if [ -f /usr/local/etc/mpd.conf ] && grep -q '^# >>> oppo-spectrum' /usr/local/etc/mpd.conf; then
  SPECTRUM_BLOCK=$(sed -n '/^# >>> oppo-spectrum/,/^# <<< oppo-spectrum/p' /usr/local/etc/mpd.conf)
fi
install -m 644 "$HERE/mpd.conf" /usr/local/etc/mpd.conf
if [ "$DSP" = 1 ]; then
  cat >>/usr/local/etc/mpd.conf <<'EOF'

# The DSP path (CamillaDSP through its ALSA plugin), off by default: the output above stays bit-perfect and
# DSD native. OPPO USB Music switches between the two, track by track (PCM through the DSP, DSD always direct).
audio_output {
    type            "alsa"
    name            "OPPO (DSP)"
    device          "camilladsp"
    mixer_type      "none"
    dop             "no"
    auto_resample   "no"
    auto_channels   "no"
    auto_format     "no"
    start_silence   "4000"
    close_on_pause  "no"
    enabled         "no"
}
EOF
fi
if [ -n "$SPECTRUM_BLOCK" ]; then
  printf '\n%s\n' "$SPECTRUM_BLOCK" >>/usr/local/etc/mpd.conf
  info "kept the live-spectrum output of mpd.conf"
fi
sed "s/^User=.*/User=$MPD_USER/" "$HERE/mpd.service" >/etc/systemd/system/mpd.service
systemctl disable --now mpd.socket >/dev/null 2>&1 || true

# ---------------------------------------------------------------------------------------------- the agent
say agent "The agent (port 8095)"
install -d /usr/local/lib/oppo-pi-agent
install -m 755 "$HERE/agent/oppo-pi-agent.py" "$HERE/agent/cdsp-config" "$HERE/dac/oppo-dac-fw" /usr/local/lib/oppo-pi-agent/
install -m 755 "$HERE/agent/oppo-source" "$HERE/agent/oppo-spotify-event" /usr/local/bin/
cat >/etc/default/oppo-pi-agent <<EOF
# oppo-pi-agent (written by install.sh)
OPPO_MUSIC_URL=$SERVER
CARD=$CARD
MUSIC_MOUNT=$MOUNT
EOF
install -m 644 "$HERE/agent/oppo-pi-agent.service" /etc/systemd/system/oppo-pi-agent.service

# ---------------------------------------------------------------------------------------------- CamillaDSP
if [ "$DSP" = 1 ]; then
  say dsp "CamillaDSP $CAMILLA_VERSION and its ALSA plugin"
  if ! /usr/local/bin/camilladsp --version 2>/dev/null | grep -q "$CAMILLA_VERSION"; then
    TMP=$(mktemp -d)
    curl -fsSL -o "$TMP/c.tar.gz" "https://github.com/HEnquist/camilladsp/releases/download/v$CAMILLA_VERSION/camilladsp-linux-$CAMILLA_ARCH.tar.gz" \
      || die "CamillaDSP could not be downloaded"
    tar -xzf "$TMP/c.tar.gz" -C "$TMP" && install -m 755 "$TMP/camilladsp" /usr/local/bin/camilladsp
    rm -rf "$TMP"
  fi
  info "$(/usr/local/bin/camilladsp --version)"
  SRC=/usr/local/src/alsa_cdsp
  [ -d "$SRC/.git" ] || git clone -q https://github.com/scripple/alsa_cdsp.git "$SRC"
  git -C "$SRC" checkout -q -f "$ALSA_CDSP_REV"
  git -C "$SRC" apply "$HERE/dsp/alsa_cdsp-v4-formats.patch"     # CamillaDSP 2+ sample format names
  make -C "$SRC" >>"$LOG" 2>&1 || die "the CamillaDSP ALSA plugin did not build (see $LOG)"
  PLUGDIR=$(pkg-config --variable=libdir alsa)/alsa-lib
  install -d "$PLUGDIR"
  install -m 644 "$SRC/libasound_module_pcm_cdsp.so" "$PLUGDIR/"
  install -d -o "$MPD_USER" -g audio /usr/local/etc/camilladsp
  if [ -f /etc/asound.conf ] && ! grep -q "pcm.camilladsp" /etc/asound.conf; then cp /etc/asound.conf /etc/asound.conf.before-oppo-usb-music; fi
  install -m 644 "$HERE/dsp/asound.conf" /etc/asound.conf
  info "plugin in $PLUGDIR, ALSA device \"camilladsp\""
fi

# ---------------------------------------------------------------------------------------------- renderers
if [ "$AIRPLAY" = 1 ]; then
  say airplay "AirPlay (shairport-sync)"
  apt-get install -y -qq shairport-sync >>"$LOG" 2>&1 || die "shairport-sync did not install"
  [ -f /etc/shairport-sync.conf.orig ] || cp /etc/shairport-sync.conf /etc/shairport-sync.conf.orig
  cat >/etc/shairport-sync.conf <<EOF
// OPPO USB Music: AirPlay to the OPPO UDP-205's USB DAC (the original file: /etc/shairport-sync.conf.orig)
general = {
	name = "$NAME";
	output_backend = "alsa";
	ignore_volume_control = "yes";   // the amplifier sets the volume: the DAC gets the full signal
};
sessioncontrol = {
	run_this_before_play_begins = "/usr/local/bin/oppo-source airplay start";
	run_this_after_play_ends = "/usr/local/bin/oppo-source airplay stop";
	wait_for_completion = "yes";
	allow_session_interruption = "yes";
	session_timeout = 20;
};
alsa = {
	output_device = "hw:CARD=$CARD,DEV=0";
	output_format = "S32";
};
metadata = {
	enabled = "yes";
	include_cover_art = "yes";
	pipe_name = "/tmp/shairport-sync-metadata";
	pipe_timeout = 5000;
};
EOF
  systemctl enable shairport-sync >/dev/null 2>&1
fi

if [ "$SPOTIFY" = 1 ]; then
  say spotify "Spotify Connect (raspotify)"
  if ! dpkg -s raspotify >/dev/null 2>&1; then
    curl -fsSL https://dtcooper.github.io/raspotify/key.asc -o /usr/share/keyrings/raspotify_key.asc
    echo "deb [signed-by=/usr/share/keyrings/raspotify_key.asc] https://dtcooper.github.io/raspotify raspotify main" >/etc/apt/sources.list.d/raspotify.list
    apt-get update -qq >>"$LOG" 2>&1
    apt-get install -y -qq raspotify >>"$LOG" 2>&1 || die "raspotify did not install"
  fi
  [ -f /etc/raspotify/conf.orig ] || cp /etc/raspotify/conf /etc/raspotify/conf.orig
  cat >/etc/raspotify/conf <<EOF
# OPPO USB Music: Spotify Connect to the OPPO UDP-205's USB DAC (the original file: /etc/raspotify/conf.orig)
LIBRESPOT_NAME="$NAME"
LIBRESPOT_BACKEND=alsa
LIBRESPOT_DEVICE=hw:CARD=$CARD,DEV=0
LIBRESPOT_FORMAT=S32
LIBRESPOT_BITRATE=320
LIBRESPOT_DEVICE_TYPE=avr
LIBRESPOT_VOLUME_CTRL=fixed
LIBRESPOT_ONEVENT=/usr/local/bin/oppo-spotify-event
LIBRESPOT_QUIET=
LIBRESPOT_DISABLE_AUDIO_CACHE=
LIBRESPOT_DISABLE_CREDENTIAL_CACHE=
TMPDIR=/tmp
EOF
  systemctl enable raspotify >/dev/null 2>&1
fi

if [ "$UPNP" = 1 ]; then
  say upnp "UPnP renderer (upmpdcli)"
  if ! dpkg -s upmpdcli >/dev/null 2>&1; then
    case "$OS_ID" in raspbian) DIST=raspbian ;; *) [ "$DEB_ARCH" = arm64 ] && DIST=raspbian || DIST=debian ;; esac
    curl -fsSL https://www.lesbonscomptes.com/pages/lesbonscomptes.gpg -o /usr/share/keyrings/lesbonscomptes.gpg
    printf 'Types: deb\nURIs: http://www.lesbonscomptes.com/upmpdcli/downloads/%s/\nSuites: %s\nComponents: main\nSigned-By: /usr/share/keyrings/lesbonscomptes.gpg\n' \
      "$DIST" "$OS_CODENAME" >/etc/apt/sources.list.d/upmpdcli.sources
    # only what is asked for from that repository (it also has an mpd package: ours is built from source)
    printf 'Package: *\nPin: origin www.lesbonscomptes.com\nPin-Priority: 100\n' >/etc/apt/preferences.d/lesbonscomptes
    apt-get update -qq >>"$LOG" 2>&1
    apt-get install -y -qq upmpdcli >>"$LOG" 2>&1 || die "upmpdcli did not install"
  fi
  SED_NAME=$(printf '%s' "$NAME" | sed 's/[\\/&|]/\\&/g')
  sed -i "s|^#\?\s*friendlyname\s*=.*|friendlyname = $SED_NAME|; s/^#\?\s*mpdhost\s*=.*/mpdhost = localhost/; s/^#\?\s*mpdport\s*=.*/mpdport = 6600/; s/^#\?\s*checkcontentformat\s*=.*/checkcontentformat = 0/" /etc/upmpdcli.conf
  systemctl enable upmpdcli >/dev/null 2>&1
fi
# Roon Bridge (RAATServer): Roon Labs' own installer, downloaded here, never bundled. It installs /opt/RoonBridge and a
# systemd service "roonbridge" (as root; its identity and settings in /var/roon, kept when it is removed).
if [ "$ROON" = 1 ]; then
  say roon "Roon Bridge (Roon audio device)"
  case "$DEB_ARCH" in arm64) ROON_ARCH=armv8 ;; amd64) ROON_ARCH=x64 ;; esac
  if [ -x /opt/RoonBridge/start.sh ] && systemctl cat roonbridge.service >/dev/null 2>&1; then
    info "already installed: Roon Bridge $(cat /opt/RoonBridge/VERSION 2>/dev/null | tr '\n' ' ')"
  else
    # what Roon's check.sh asks for: bzip2 (unpacking), libasound2, libstdc++, ICU (the name of its package follows the release)
    ICU=$(apt-cache search --names-only '^libicu[0-9]+$' 2>/dev/null | awk '{print $1}' | sort -V | tail -1) || true
    ASND=$(apt-cache search --names-only '^libasound2t64$' 2>/dev/null | awk '{print $1}')
    apt-get install -y -qq --no-install-recommends bzip2 libstdc++6 "${ASND:-libasound2}" ${ICU:-libicu-dev} >>"$LOG" 2>&1 \
      || die "the packages Roon Bridge needs did not install (see $LOG)"
    TMP=$(mktemp -d)
    curl -fsSL -o "$TMP/roonbridge-installer.sh" "$ROON_URL/roonbridge-installer-linux$ROON_ARCH.sh" \
      || { rm -rf "$TMP"; die "Roon Bridge's installer could not be downloaded from $ROON_URL"; }
    # the installer asks "install?" (and "delete /opt/RoonBridge?" if a broken one is there): yes to both
    (cd "$TMP" && printf 'y\ny\n' | bash ./roonbridge-installer.sh >>"$LOG" 2>&1) \
      || { rm -rf "$TMP"; die "Roon Bridge's installer failed (see $LOG)"; }
    rm -rf "$TMP"
    info "installed: Roon Bridge $(cat /opt/RoonBridge/VERSION 2>/dev/null | tr '\n' ' ')"
  fi
  systemctl is-active --quiet roonbridge && info "roonbridge: running; in Roon: Settings > Audio, enable the device named after this computer" \
    || warn "roonbridge is not running: journalctl -u roonbridge"
elif [ "$PREV_ROON" = 1 ] && [ -d /opt/RoonBridge ]; then
  # turned off since: removed as Roon's own uninstaller does (service and /opt/RoonBridge), /var/roon kept for a return
  systemctl disable --now roonbridge >/dev/null 2>&1 || true
  rm -f /etc/systemd/system/roonbridge.service
  rm -rf /opt/RoonBridge
  systemctl daemon-reload
  info "roonbridge: removed (/var/roon kept)"
fi
# a renderer turned off since (Settings › USB player): its service stopped, its package left in place
for pair in "AIRPLAY shairport-sync" "SPOTIFY raspotify" "UPNP upmpdcli"; do
  set -- $pair
  if [ "${!1}" != 1 ] && systemctl list-unit-files "$2.service" >/dev/null 2>&1 && systemctl is-enabled --quiet "$2" 2>/dev/null; then
    systemctl disable --now "$2" >/dev/null 2>&1 && info "$2: off"
  fi
done

# ---------------------------------------------------------------------------------------------- start
say start "Starting"
# what an update (--reuse) installs again, and this player's version (the agent reads it as it starts, and tells the app)
install -d "$CONF_DIR"
{
  echo "# OPPO USB Music: the options of the last install (install.sh --reuse)"
  for v in SERVER MUSIC SMB_USER NAME AIRPLAY SPOTIFY UPNP ROON DSP; do printf '%s=%q\n' "$v" "${!v}"; done
} >"$CONF_DIR/install.conf"
echo "$PLAYER_VERSION" >"$CONF_DIR/version"
systemctl daemon-reload
systemctl enable mpd oppo-pi-agent >/dev/null 2>&1
systemctl restart mpd oppo-pi-agent
for s in shairport-sync raspotify upmpdcli; do systemctl is-enabled "$s" >/dev/null 2>&1 && systemctl restart "$s" || true; done
sleep 3
OK=1
systemctl is-active --quiet mpd && info "MPD: running ($(mpc version 2>/dev/null || echo '?'))" || { warn "MPD is not running: journalctl -u mpd"; OK=0; }
systemctl is-active --quiet oppo-pi-agent && curl -s -m 3 http://127.0.0.1:8095/status >/dev/null \
  && info "agent: running" || { warn "the agent does not answer: journalctl -u oppo-pi-agent"; OK=0; }
mpc outputs 2>/dev/null | sed 's/^/   /' || true

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
say done "Done"
info "OPPO USB Music finds this player by itself (Settings > USB player); its address: $(hostname).local or $IP."
info "The libraries you tick there are linked into MPD's music folder by the agent and indexed by themselves."
[ "$OK" = 1 ] || warn "something did not start: see above and $LOG"
info "USB player $PLAYER_VERSION"
[ "${OUM_STEPS:-}" = 1 ] && echo "@@done $OK $IP"
exit 0
