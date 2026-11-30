#!/usr/bin/env python3
"""
OPPO USB Music: a music app for the OPPO UDP-203 / UDP-205. Browse a music folder by artist, album and composer with
the album covers, and play it on the OPPO: SACD disc images (ISO) and audio files (FLAC, DSF / DFF, WAV, ALAC,
AIFF…), mixed in one play queue, and optionally Tidal (personal account).

A small service meant to run in a container on the file server (e.g. Unraid), next to the music: it indexes the
folders itself, so browsing is instant. Audio files are sent to the OPPO as continuous DLNA streams (WAV for PCM, DSF
for DSD) through its DLNA renderer: gapless, quick to start, with seeking. SACD disc images play over DLNA too with
the oppo-dv-mkv mod ("DLNA Disc Images" on), else from the NFS share the OPPO mounts.

Standard library only. Pillow (cover thumbnails) and ffmpeg (dynamic range, some decoding) are installed once on
first use when missing; tidalapi only with the Tidal tab on.

Settings: from the page (gear icon, saved in DATA_DIR/settings.json; saving restarts the service). The
environment variables below are the defaults, used until settings are saved from the page; MUSIC_ROOT, PORT,
DATA_DIR and PUSH_PORT are only read from the environment. Without an OPPO address the service starts anyway and the
page opens its settings.
  OPPO_HOST      address of the OPPO (IP control on, network standby)
  OPPO_IP_CONTROL  optional "host[:port]" for the IP control protocol (port 23), e.g. an oppo-multiplexer shared
                 with other controllers: the player accepts a single IP control connection. Empty: OPPO_HOST, port 23.
                 HTTP (port 436) always uses OPPO_HOST.
  APP_ADDRESS    this server's address as the OPPO reaches it (the DLNA streams and covers are served from it)
  NFS_SERVER     address of the NFS server the OPPO mounts (SACD images without the mod; default APP_ADDRESS)
  NFS_EXPORT     NFS export that holds the music, e.g. /mnt/user/Music
  MUSIC_ROOT     where that folder is mounted inside the container (default /music)
  LIBRARIES      folders to index, relative to the export, separated by "|" (default: all of it)
  PORT           HTTP port of the page and of the DLNA streams (default 8098: keep the same port outside the container)
  PUSH_PORT      port the OPPO sends its event notifications to (default 4360)
  DATA_DIR       settings, caches, thumbnails (default /data)
  AUDIO_FILES    0 to list SACD disc images only (default 1: audio files too)
  DENON_ADDRESS  optional Denon amplifier (host[:port]): the page shows its input, decoding and volume
  ZIDOO_HOST     optional Zidoo player (host[:port]) plugged into the OPPO's USB DAC input: the Zidoo tab browses
                 its music and plays it through the OPPO
  SSH_RESTART    1: a jailbroken player (jb_overlay, SSH) can be restarted from the page
  VIDINFO_PORT   port of oppo-dv-mkv's vidinfo on the player (8436; 0: off): what the player really outputs
  TIDAL_ENABLED  1 to add the Tidal tab (your own account; uses the unofficial tidalapi library, installed once)
  TIDAL_QUALITY  hires (up to 24/192, default) or lossless (16/44.1)
  TIDAL_CACHE    folder (in the container) for Tidal tracks played from the share (default /cache)
  TIDAL_CACHE_NFS  the same folder as a path inside the NFS export (default "OPPO USB Music cache")
  TIDAL_CACHE_GB   size cap of that folder in GB (default 10, 2 to 200)
"""
import base64
import bisect
import collections
import datetime
import difflib
import hashlib
import html
import importlib
import io
import json
import os
import math
import random
import re
import shutil
import signal
import socket
import sqlite3
import struct
import uuid
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "0.17.0"
ENV = os.environ.get
MUSIC_ROOT = os.path.abspath(ENV("MUSIC_ROOT", "/music"))
PORT = int(ENV("PORT", "8098"))
DATA_DIR = ENV("DATA_DIR", "/data")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")


def env_libraries(value):
    return [x.strip().strip("/") for x in (value or "").split("|") if x.strip().strip("/")]


# Settings: the container's environment variables are the defaults; what is saved from the page's settings
# (DATA_DIR/settings.json) replaces them. Saving restarts the service so that everything uses the new values.
DEFAULTS = {
    "oppo_host": ENV("OPPO_HOST", "").strip(),
    "oppo_ip_control": ENV("OPPO_IP_CONTROL", "").strip(),
    "nfs_server": ENV("NFS_SERVER", "").strip(),
    "nfs_export": "/" + ENV("NFS_EXPORT", "").strip().strip("/") if ENV("NFS_EXPORT", "").strip().strip("/") else "",
    "libraries": env_libraries(ENV("LIBRARIES", "")),
    "audio_files": ENV("AUDIO_FILES", "1") == "1",
    "dlna_discs": ENV("DLNA_DISCS", "1") == "1",
    "rescan_minutes": float(ENV("RESCAN_MINUTES", "5")),
    "app_address": ENV("APP_ADDRESS", "").strip(),
    "dr_analysis": ENV("DR_ANALYSIS", "1") == "1",
    # Optional Denon amplifier: address of its control (an RS-232 bridge "host:port", or its IP control), the
    # inputs where the OPPO's HDMI and analog outputs arrive, and the highest volume the page may set (dB).
    "denon_address": ENV("DENON_ADDRESS", "").strip(),
    "denon_hdmi_input": ENV("DENON_HDMI_INPUT", "HDP").strip().upper(),
    "denon_analog_input": ENV("DENON_ANALOG_INPUT", "V.AUX").strip().upper(),
    "denon_max_volume": float(ENV("DENON_MAX_VOLUME", "-10")),
    # What the page's volume slider (and the Android app's volume keys) drive: "denon", "oppo" (the OPPO's own volume,
    # its output then set to Variable by the app) or "none"; empty: the Denon when one is set up, else none. The
    # OPPO's volume ceiling (0-100), set in the player itself.
    "volume_control": ENV("VOLUME_CONTROL", "").strip().lower(),
    "oppo_max_volume": int(float(ENV("OPPO_MAX_VOLUME", "70"))),
    # Optional Zidoo player whose USB audio output is plugged into the OPPO's USB DAC input (address[:port]): the
    # Zidoo tab browses its music and plays it through the OPPO.
    "zidoo_host": ENV("ZIDOO_HOST", "").strip(),
    # Optional Raspberry Pi (or any Linux box) running MPD, wired by USB to the OPPO's USB DAC input (multichannel XMOS
    # firmware): address[:port] of its MPD. Then MPD plays everything (library files, SACD disc images, the queue), the
    # OPPO being the DAC; the Denon's multichannel analog input takes what has more than two channels.
    "pi_host": ENV("PI_HOST", "").strip(),
    "denon_multich_input": ENV("DENON_MULTICH_INPUT", "V.AUX").strip().upper(),
    # Internet radio: the country put forward (its lossless and big stations first; "" for none)
    "radio_country": ENV("RADIO_COUNTRY", "FR").strip().upper(),
    # Jailbroken OPPO: restart it over SSH (root) when it is stuck, like the Emby plugin does.
    "ssh_restart": ENV("SSH_RESTART", "0") == "1",
    "ssh_password": ENV("SSH_PASSWORD", "oppo"),
    # Tidal (the owner's account, personal use): off by default. Quality "hires" (up to 24/192) or "lossless"
    # (16/44.1). The cache folder where tracks are written for the OPPO, as this container sees it and as a path
    # inside the NFS export (as the OPPO sees it), and its size cap in GB.
    "tidal_enabled": ENV("TIDAL_ENABLED", "0") == "1",
    "tidal_quality": "lossless" if ENV("TIDAL_QUALITY", "").strip().lower() == "lossless" else "hires",
    "tidal_cache_dir": ENV("TIDAL_CACHE", "").strip() or "/cache",
    "tidal_cache_nfs": ENV("TIDAL_CACHE_NFS", "").strip().strip("/") or "OPPO USB Music cache",
    "tidal_cache_gb": ENV("TIDAL_CACHE_GB", "10"),
}
try:
    DEFAULTS["tidal_cache_gb"] = max(2, min(200, int(float(DEFAULTS["tidal_cache_gb"]))))
except ValueError:
    DEFAULTS["tidal_cache_gb"] = 10


def read_settings():
    settings = dict(DEFAULTS)
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        settings.update({k: v for k, v in saved.items() if k in DEFAULTS})
        settings["saved"] = True
    except (OSError, ValueError):
        settings["saved"] = False
    return settings


SETTINGS = read_settings()
OPPO_HOST = SETTINGS["oppo_host"]
# oppo-dv-mkv's vidinfo on the player: what it really decodes and sends out (0: never asked)
VIDINFO_PORT = int(ENV("VIDINFO_PORT", "8436") or 0)
OPPO_IP_CONTROL = SETTINGS["oppo_ip_control"]
NFS_SERVER = SETTINGS["nfs_server"]
NFS_EXPORT = SETTINGS["nfs_export"].strip().strip("/")
LIBRARIES = [x.strip().strip("/") for x in SETTINGS["libraries"] if x and x.strip().strip("/")]
AUDIO_FILES = bool(SETTINGS["audio_files"])
# Albums of FLAC and DSF files and Tidal queues as continuous streams over DLNA (gapless, no NFS mount, about 2.5 s to
# start: measured 2026-11-24 on DSF, where the OPPO's own playlist stopped its decoder for 0.75 s between files and took
# 11 s to start). STREAM_ALL=0: only what is above 96 kHz, as before 0.13.0.
STREAM_ALL = ENV("STREAM_ALL", "1").strip() != "0"
# Set up: the OPPO, and what plays (the Pi, or the OPPO itself through the NFS share)
CONFIGURED = bool(OPPO_HOST and ((NFS_SERVER and NFS_EXPORT) or SETTINGS["pi_host"]))
# Address of this service as the OPPO reaches it (the official app announces its phone's address).
# In a bridged container the local address is not reachable from the LAN: by default, the NFS server's.
APP_ADDRESS = SETTINGS["app_address"] or NFS_SERVER          # neither (the Pi without a share): see after local_ip()
# SACD disc images over DLNA (needs the oppo-dv-mkv mod with "DLNA Disc Images" on): this service serves the
# ISO itself and sends its address to the OPPO's DLNA renderer. About twice as fast to start as mounting the
# NFS share (10 s instead of 20 s, 2026-11-20); the share stays the fallback. Audio files keep the official
# app's playlist method: the renderer cannot queue the next track (no SetNextAVTransportURI).
DLNA_DISCS = bool(SETTINGS["dlna_discs"])
# Base URL of this service as the OPPO reaches it (host port of the container).
DLNA_BASE = (ENV("DLNA_BASE", "") or "http://%s:%d" % (APP_ADDRESS, PORT)).rstrip("/")
DLNA_HITS = {}   # disc image URL path -> requests received from the player
# Keys of the OPPO remote that the page may send (IP control codes).
REMOTE_KEYS = set("POW PON POF EJT HOM SET TTL MNU OSD OPT NUP NDN NLT NRT SEL RET PRE REV PLA PAU FWD NXT STP "
                  "RED GRN BLU YLW AUD SUB ANG RPT ZOM DIM PUP PDN CLR GOT VUP VDN MUT SRC HDR M3D ATB SAP PUR".split()
                  + ["NU%d" % i for i in range(10)])
PUSH_PORT = int(ENV("PUSH_PORT", "4360"))
RESCAN_MINUTES = float(SETTINGS["rescan_minutes"])   # when the page opens, look for changes at most this often (0: never)   # the OPPO sends its event notifications to the app on this port
HERE = os.path.dirname(os.path.abspath(__file__))
OPPO_MOUNT = "/mnt/nfs1"  # where the OPPO exposes an NFS mount

AUDIO = {".flac", ".dsf", ".dff", ".wav", ".aif", ".aiff", ".ape", ".m4a", ".mp3", ".ogg", ".wv", ".alac", ".aac"}
DISC = {".iso"}
IMAGES = {".jpg", ".jpeg", ".png"}
SKIP_DIRS = {"@eadir", "#recycle", "lost.dir", "$recycle.bin", ".trash", "@tmp"}
COVER_NAMES = ["folder", "cover", "front", "albumart", "album", "thumb"]
TAG_RE = re.compile(r"\s*\[([^\]]*)\]+")
YEAR_RE = re.compile(r"\s*\((\d{4})(?:[,\s][^)]*)?\)")
TRACK_NO_RE = re.compile(r"^\s*(?:\d{1,2}[-.]\s*)?\d{1,3}(?:\s*[-._]\s*|\s+)")


def log(*args):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *args, flush=True)


# ------------------------------------------------------------------------------------------ index

def short_id(text):
    return hashlib.sha1(text.encode("utf-8", "surrogateescape")).hexdigest()[:12]


def split_name(name):
    """'Album (1985) [SACD] [24-96]' -> ('Album', 1985, ['SACD', '24-96'])."""
    tags = [t.strip() for t in TAG_RE.findall(name) if t.strip()]
    rest = TAG_RE.sub("", name)
    m = YEAR_RE.search(rest)
    year = int(m.group(1)) if m else None
    rest = YEAR_RE.sub("", rest)
    return re.sub(r"\s{2,}", " ", rest).strip(" -_") or name, year, tags


def track_title(filename, artist):
    base = os.path.splitext(filename)[0]
    title = TRACK_NO_RE.sub("", base, count=1) or base
    for prefix in (artist + " - ", artist + " – "):
        if title.lower().startswith(prefix.lower()):
            title = title[len(prefix):]
    return title.strip() or base


class TagCache:
    """Tags read from the audio files, kept in DATA_DIR/tags.json by path, with the file's modification time
    and size: a restart does not read every file again."""
    PATH = os.path.join(DATA_DIR, "tags.json")
    VERSION = 3                      # read again when the tags read change (2: composer, label, MusicBrainz id; 3: DR)
    lock, data, dirty = threading.Lock(), None, False

    @classmethod
    def _load(cls):
        if cls.data is None:
            try:
                with open(cls.PATH, encoding="utf-8") as f:
                    saved = json.load(f)
                cls.data = saved.get("files", {}) if saved.get("version") == cls.VERSION else {}
            except (OSError, ValueError, AttributeError):
                cls.data = {}
        return cls.data

    @classmethod
    def get(cls, path, st):
        with cls.lock:
            hit = cls._load().get(path)
        return hit[2] if hit and hit[0] == st.st_mtime and hit[1] == st.st_size else None

    @classmethod
    def put(cls, path, st, info):
        with cls.lock:
            cls._load()[path] = [st.st_mtime, st.st_size, info]
            cls.dirty = True

    @classmethod
    def save(cls):
        with cls.lock:
            if not cls.dirty:
                return
            try:
                os.makedirs(DATA_DIR, exist_ok=True)
                with open(cls.PATH + ".tmp", "w", encoding="utf-8") as f:
                    json.dump({"version": cls.VERSION, "files": cls.data}, f, ensure_ascii=False)
                os.replace(cls.PATH + ".tmp", cls.PATH)
                cls.dirty = False
            except OSError as ex:
                log("cannot keep the tags", repr(ex))


def audio_info(path, fresh=False):
    """Tags and format of a FLAC or DSF file: title, track, artist, album, genre, composer (list), label,
    MusicBrainz release id, duration (s), channels, rate, bits. FLAC: STREAMINFO and VORBIS_COMMENT metadata
    blocks. DSF: "fmt " chunk and the ID3v2 tag the header points to. Other formats: {}."""
    try:
        st = os.stat(path)
    except OSError:
        return {}
    cached = None if fresh else TagCache.get(path, st)
    if cached is not None:
        return cached
    info = {}
    try:
        with open(path, "rb") as f:
            ext = os.path.splitext(path)[1].lower()
            if ext == ".flac" and f.read(4) == b"fLaC":
                info = flac_info(f)
            elif ext in (".dsf", ".dff"):
                magic = f.read(4)
                info = dsf_info(f) if magic == b"DSD " else dff_info(f) if magic == b"FRM8" else {}
    except (OSError, ValueError, IndexError, struct.error) as ex:
        log("cannot read the tags of", path, repr(ex))
    info["albumTags"] = 1                    # read since the album artist is read too (older entries: read again)
    TagCache.put(path, st, info)
    return info


def flac_info(f):
    info, last = {}, False
    while not last:
        head = f.read(4)
        if len(head) < 4:
            break
        last, kind, size = bool(head[0] & 0x80), head[0] & 0x7F, int.from_bytes(head[1:4], "big")
        if kind == 0:                                   # STREAMINFO
            b = f.read(size)
            v = int.from_bytes(b[10:18], "big")
            rate, channels, bits, samples = v >> 44, ((v >> 41) & 7) + 1, ((v >> 36) & 31) + 1, v & 0xFFFFFFFFF
            info.update(rate=rate, channels=channels, bits=bits, duration=round(samples / rate, 2) if rate else None)
        elif kind == 4:                                 # VORBIS_COMMENT
            b = f.read(size)
            p = 4 + int.from_bytes(b[0:4], "little")
            count, p = int.from_bytes(b[p:p + 4], "little"), p + 4
            for _ in range(count):
                n = int.from_bytes(b[p:p + 4], "little")
                k, _, value = b[p + 4:p + 4 + n].decode("utf-8", "replace").partition("=")
                p += 4 + n
                k = k.upper()
                value = value.strip()
                if k in ("TITLE", "ARTIST", "ALBUM", "GENRE") and value:
                    info.setdefault(k.lower(), value)
                elif k in ("ALBUMARTIST", "ALBUM ARTIST", "ALBUM_ARTIST") and value:
                    info.setdefault("albumartist", value)
                elif k == "DYNAMIC RANGE":                   # written by Music Import (TT DR, as measured here)
                    m = re.match(r"^(?:DR\s*)?(\d+(?:\.\d+)?)$", value, re.I)
                    if m:
                        info["dr"] = float(m.group(1))
                elif k == "COMPOSER" and value:
                    info.setdefault("composer", []).append(value)
                elif k in ("LABEL", "ORGANIZATION", "PUBLISHER") and value:
                    info.setdefault("label", value)
                elif k == "MUSICBRAINZ_ALBUMID" and re.match(r"^[0-9a-f-]{36}$", value):
                    info["mbRelease"] = value
                elif k == "TRACKNUMBER" and value:
                    m = re.match(r"\d+", value.strip())
                    if m:
                        info["track"] = int(m.group(0))
        else:
            f.seek(size, 1)
    return info


DSF_BLOCK = 4096                 # bytes per channel in a DSF data block


def flac_streaminfo(path):
    """Rate, channels, bits and samples (exact length) from a FLAC file's STREAMINFO block; None when unreadable."""
    try:
        with open(path, "rb") as f:
            b = f.read(42)
    except OSError:
        return None
    if len(b) < 42 or b[:4] != b"fLaC" or b[4] & 0x7F != 0:
        return None
    v = int.from_bytes(b[18:26], "big")
    if not v >> 44:
        return None
    return {"rate": v >> 44, "channels": ((v >> 41) & 7) + 1, "bits": ((v >> 36) & 31) + 1, "samples": v & 0xFFFFFFFFF}


def dsf_streaminfo(path):
    """A DSF file for a stream: rate (2822400 for DSD64), channels, channel type, samples (bits per channel, whole bytes:
    the few bits of a last odd byte are left out), the offset of its DSD data, its block size; None when unreadable."""
    try:
        with open(path, "rb") as f:
            b = f.read(92)
    except OSError:
        return None
    if len(b) < 92 or b[:4] != b"DSD " or b[28:32] != b"fmt ":
        return None
    fmt_size = struct.unpack("<Q", b[32:40])[0]
    ver, fid, ctype, channels, rate, bits, samples, block = struct.unpack("<IIIIIIQI", b[40:76])
    data = 28 + fmt_size
    if fid != 0 or bits != 1 or block != DSF_BLOCK or not channels or not rate:
        return None
    try:
        with open(path, "rb") as f:
            f.seek(data)
            if f.read(4) != b"data":
                return None
    except OSError:
        return None
    return {"rate": rate, "channels": channels, "ctype": ctype, "bits": 1, "dsd": True,
            "samples": samples // 8 * 8, "data": data + 12}


def dsf_info(f):
    head = f.read(24)                                   # rest of the "DSD " chunk
    meta_at = struct.unpack("<Q", head[16:24])[0]
    fmt = f.read(52)
    info = {}
    if fmt[:4] == b"fmt ":
        channels, rate, bits = struct.unpack("<III", fmt[24:36])
        samples = struct.unpack("<Q", fmt[36:44])[0]
        info.update(channels=channels, rate=rate, bits=bits, duration=round(samples / rate, 2) if rate else None)
    if meta_at:
        f.seek(meta_at)
        info.update(id3_text(f.read(256 * 1024)))
    return info


def dff_info(f):
    """DSDIFF ("FRM8" … "DSD "): chunks of id (4) + size (8, big-endian). PROP/SND holds "FS  " (rate) and
    "CHNL" (channels); the "DSD " chunk is the sound (its size gives the duration); "ID3 " the tags."""
    head = f.read(12)
    if head[8:12] != b"DSD ":
        return {}
    end, pos = 12 + int.from_bytes(head[0:8], "big"), 16
    info, channels, rate, sound = {}, None, None, None
    while pos + 12 <= end:
        f.seek(pos)
        h = f.read(12)
        if len(h) < 12:
            break
        cid, size = h[:4], int.from_bytes(h[4:12], "big")
        if cid == b"PROP":
            data = f.read(min(size, 8192))
            q = 4 if data[:4] == b"SND " else len(data)
            while q + 12 <= len(data):
                sid, n = data[q:q + 4], int.from_bytes(data[q + 4:q + 12], "big")
                if sid == b"FS  ":
                    rate = int.from_bytes(data[q + 12:q + 16], "big")
                elif sid == b"CHNL":
                    channels = int.from_bytes(data[q + 12:q + 14], "big")
                q += 12 + n + (n & 1)
        elif cid == b"DSD ":
            sound = size
        elif cid == b"ID3 ":
            info.update(id3_text(f.read(min(size, 256 * 1024))))
        pos += 12 + size + (size & 1)
    if channels:
        info["channels"] = channels
    if rate:
        info.update(rate=rate, bits=1)
        if sound and channels:
            info["duration"] = round(sound * 8 / channels / rate, 2)
    return info


def id3_text(b):
    """Title, artist, album and track of an ID3v2.3 / 2.4 tag (text frames only)."""
    out = {}
    if b[:3] != b"ID3":
        return out
    version = b[3]
    size = sum((b[6 + i] & 0x7F) << (7 * (3 - i)) for i in range(4))
    p, end = 10, min(len(b), 10 + size)
    names = {"TIT2": "title", "TPE1": "artist", "TPE2": "albumartist", "TALB": "album", "TRCK": "track", "TCON": "genre", "TCOM": "composer",
             "TPUB": "label"}
    while p + 10 <= end and b[p:p + 4].strip(b"\0"):
        fid = b[p:p + 4].decode("latin-1")
        n = (sum((b[p + 4 + i] & 0x7F) << (7 * (3 - i)) for i in range(4)) if version >= 4
             else int.from_bytes(b[p + 4:p + 8], "big"))
        data, p = b[p + 10:p + 10 + n], p + 10 + n
        if fid in names and data:
            enc, raw = data[0], data[1:]
            codec = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}.get(enc, "latin-1")
            values = [v.strip() for v in raw.decode(codec, "replace").split("\0") if v.strip()]
            value = values[0] if values else ""
            if fid == "TCOM":
                if values:
                    out["composer"] = values
            elif fid == "TRCK":
                m = re.match(r"\d+", value)
                if m:
                    out["track"] = int(m.group(0))
            elif value:
                out[names[fid]] = value
    return out


def file_signal(path):
    """What the player decodes for an audio file, from the file itself (the OPPO does not report it for
    files): "FLAC 24/96 · 5.1", "DSD64 · 5.1"."""
    info = audio_info(path)
    rate, bits, ch = info.get("rate"), info.get("bits"), channel_label(info.get("channels"))
    ext = os.path.splitext(path)[1].lower()
    if bits == 1 and rate:
        fmt = "DSD%d" % round(rate / 44100)
    elif ext == ".flac" and rate and bits:
        fmt = "FLAC %d/%s" % (bits, ("%g" % (rate / 1000)))
    else:
        fmt = ext.lstrip(".").upper() or None
    return " · ".join(x for x in (fmt, ch) if x) or None


def fold(text):
    """Lower case without accents ("Dvořák" -> "dvorak")."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def title_key(text):
    """Title or name to compare: no accents, no bracketed part, no punctuation, no leading "the"."""
    s = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", fold(text)).replace("&", " and ")
    s = re.sub(r"[^0-9a-z]+", " ", s).strip()
    return re.sub(r"^the ", "", s)


COMPOSER_PLACEHOLDERS = {"various composers", "various", "various artists", "unknown", "[unknown]", "n/a", "none", "null",
                         "unknown composer", "anonymous composer"}


def composer_names(values):
    """Composers of a tag or of a SACD text, one name each: "Elton John and Bernie Taupin", "John/Taupin",
    "Rodgers; Hart" are split, "Mozart, Wolfgang Amadeus" becomes "Wolfgang Amadeus Mozart", names in capitals
    are written normally, placeholders ("Various Composers") are dropped."""
    out, seen = [], set()
    for value in values or []:
        value = re.sub(r"[()\[\]]", " ", str(value or ""))
        # separators: ; / & "and", and a dash with a space ("Aznavour - Garvarentz"; not "Jean-Michel", "blink-182")
        for part in re.split(r"\s*[;/]\s*|\s+&\s+|\s+and\s+|\s+[-\u2013]\s*|\s*[-\u2013]\s+", value):
            part = re.sub(r"\s+", " ", part).strip(" ,-")
            m = re.match(r"^([^,\s]+),\s*([^,]+)$", part)
            if m and (" " in m.group(2).strip() or "." in m.group(2)):
                names = [m.group(2).strip() + " " + m.group(1)]
            else:
                names = part.split(",")
            for name in names:
                name = re.sub(r"\s+", " ", name).strip(" -")
                # life dates after the name ("Antonio Vivaldi 1678-1741", "Elliott Carter 1908", "(1685-1750)")
                name = re.sub(r"\s*\(?\b\d{4}\s*(?:[-\u2013]\s*(?:\d{4})?)?\)?$", "", name).strip(" ,-")
                if (name.isupper() or name.islower()) and len(name) > 3:     # "CHARLES AZNAVOUR", "zappa franck"
                    name = " ".join(w[:1].upper() + w[1:].lower() for w in name.split(" "))
                key = re.sub(r"[^0-9a-z]+", " ", fold(name)).strip()
                if len(key) < 2 or fold(name) in COMPOSER_PLACEHOLDERS or key in seen:
                    continue
                seen.add(key)
                out.append(name)
    # a last name alone ("John/Taupin") next to the full name ("Elton John and Bernie Taupin"): the full name only
    lasts = {composer_key(n).split()[-1] for n in out if len(composer_key(n).split()) > 1}
    return [n for n in out if len(composer_key(n).split()) > 1 or composer_key(n) not in lasts]


def composer_key(name):
    return re.sub(r"[^0-9a-z]+", " ", fold(name)).strip()


def composer_sort(name):
    """Composers are sorted by last name ("Bach Johann Sebastian"), bands by name."""
    words = composer_key(name).split()
    if len(words) < 2 or words[0] == "the":
        return " ".join(words)
    return " ".join(words[-1:] + words[:-1])


def clean_label(value):
    """Label of a tag or a SACD text, without the phonogram and year ("(P) 2004 Fantasy, Inc." -> "Fantasy, Inc.")."""
    v = re.sub(r"^\s*(?:\(p\)|\u2117|\(c\)|\u00a9|p\b)?\s*(?:\d{4}\b)?\s*[,.-]?\s*", "", str(value or ""), flags=re.I)
    v = re.split(r",\s+(?:a division|under exclusive|une division)", v, flags=re.I)[0].strip(" ,")
    return "" if fold(v) in ("", "publisher name unavailable", "unknown", "none") or len(v) < 2 else v


def channel_label(n):
    return {1: "mono", 2: "2.0", 3: "3.0", 4: "4.0", 5: "5.0", 6: "5.1", 7: "6.1", 8: "7.1"}.get(n, "%dch" % n) if n else None


SOURCE_TAGS = {"bra": "Blu-ray Audio", "br": "Blu-ray Audio", "blu-ray": "Blu-ray Audio", "bluray": "Blu-ray Audio",
               "dvda": "DVD-Audio", "dvd-a": "DVD-Audio", "dvd": "DVD-Audio", "quad": "Quad"}
TECH_TAG_RE = re.compile(r"^(\d+ch|\d\.\d|\d{2}[-/]\d{2,3}(\.\d)?|\d{2,3}k?(hz)?)$", re.I)


def display_tags(tags):
    """Folder name tags as shown: sources unified (BRA, BR, Blu-ray → "Blu-ray Audio"; DVDA, DVD-A →
    "DVD-Audio"; QUAD → "Quad") and technical ones dropped (24-96, 6ch, 5.1), as they are read from the
    files themselves. Anything else is kept ("2003 remix")."""
    out = []
    for tag in tags:
        rest = []
        for word in tag.split():
            key = word.lower()
            base = re.sub(r"-\d{2,3}$", "", key)           # "QUAD-192" → quad (the rate is technical)
            if base in SOURCE_TAGS:
                if SOURCE_TAGS[base] not in out:
                    out.append(SOURCE_TAGS[base])
            elif not TECH_TAG_RE.match(word):
                rest.append(word)
        if rest and " ".join(rest) not in out:
            out.append(" ".join(rest))
    return out


def is_skipped(name):
    return name.startswith(".") or name.lower() in SKIP_DIRS


def scan_skip():
    """The Tidal cache folder when it lies inside MUSIC_ROOT (tidal_cache_dir, or tidal_cache_nfs seen through the music
    mount): never indexed nor watched (its files change with every Tidal track)."""
    roots, out = (MUSIC_ROOT, os.path.realpath(MUSIC_ROOT)), set()
    for p in (SETTINGS.get("tidal_cache_dir"), os.path.join(MUSIC_ROOT, SETTINGS.get("tidal_cache_nfs") or "")):
        for q in ({os.path.normpath(os.path.abspath(p)), os.path.realpath(p)} if p else ()):
            if q not in roots and q.startswith(tuple(r.rstrip(os.sep) + os.sep for r in roots)):
                out.add(q)
    return out


def find_cover(folder, entries):
    """Best image in a folder: folder/cover/front… first, then any image whose name says front/cover."""
    images = [e for e in entries if os.path.splitext(e)[1].lower() in IMAGES and not e.startswith(".")]
    if not images:
        return None
    lower = {e.lower(): e for e in images}
    for stem in COVER_NAMES:
        for ext in (".jpg", ".jpeg", ".png"):
            if stem + ext in lower:
                return os.path.join(folder, lower[stem + ext])
    for key in ("front", "cover", "folder"):
        for e in sorted(images):
            if key in e.lower():
                return os.path.join(folder, e)
    return os.path.join(folder, sorted(images)[0]) if len(images) == 1 else None


def cover_for(folder, entries, artist_dir):
    """Cover of an album folder: its own image, an art/scans subfolder, then the parent folder (CD1/CD2…)."""
    found = find_cover(folder, entries)
    if found:
        return found
    for sub in entries:
        if sub.lower() in ("art", "artwork", "scans", "covers", "cover", "images"):
            path = os.path.join(folder, sub)
            if os.path.isdir(path):
                try:
                    found = find_cover(path, os.listdir(path))
                except OSError:
                    found = None
                if found:
                    return found
    parent = os.path.dirname(folder)
    if parent != folder and parent.startswith(artist_dir) and parent != artist_dir:
        try:
            return find_cover(parent, os.listdir(parent))
        except OSError:
            return None
    return None


class Library:
    def __init__(self):
        self.lock = threading.Lock()
        self.artists = []
        self.composers = []
        self.albums = {}
        self._tracks = None      # tracks index (search), built on demand
        self.scanned_at = None
        self.scanning = False
        self.error = None
        self.problems = []       # what the last scan could not use: [{"kind": …, "path": …}]
        self.scan_seconds = None
        self.progress = None     # (artist folders read, total) while a scan runs

    INDEX = os.path.join(DATA_DIR, "library-index.json")

    def load_index(self):
        """At start: the albums of the last scan, kept in DATA_DIR, so the library is there at once while the first
        scan runs (a scan of a big library takes minutes: it used to show nothing meanwhile)."""
        try:
            with open(self.INDEX, encoding="utf-8") as f:
                data = json.load(f)
            albums = data["albums"]
            for album in albums.values():
                apply_edits(album)
            artists = group_artists(albums)
            composers = group_composers(albums, artists)
            with self.lock:
                if not self.albums:
                    self.artists, self.albums, self.composers = artists, albums, composers
                    self.scanned_at = data.get("scannedAt")
            log("library: %d albums of the last scan shown while this one runs" % len(albums))
        except FileNotFoundError:
            pass
        except Exception as ex:
            log("library index not usable:", repr(ex)[:120])

    def save_index(self, albums):
        try:
            tmp = self.INDEX + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"scannedAt": self.scanned_at, "albums": albums}, f, ensure_ascii=False)
            os.replace(tmp, self.INDEX)
        except (OSError, TypeError, ValueError) as ex:
            log("library index not saved:", repr(ex)[:120])

    def scan(self):
        with self.lock:
            if self.scanning:
                return
            self.scanning = True
        started = time.time()
        artists, albums, problems = {}, {}, []
        try:
            roots, skip = LIBRARIES or [""], scan_skip()
            todo = []
            for lib in roots:
                base = os.path.join(MUSIC_ROOT, lib)
                if not os.path.isdir(base):
                    log("library folder not found:", base)
                    problems.append({"kind": "missing_folder", "path": lib or "/"})
                    continue
                for artist_name in sorted(os.listdir(base), key=str.casefold):
                    artist_dir = os.path.join(base, artist_name)
                    if is_skipped(artist_name) or not os.path.isdir(artist_dir) or os.path.normpath(artist_dir) in skip:
                        continue
                    todo.append((lib, artist_name, artist_dir))
            said = time.time()
            for n, (lib, artist_name, artist_dir) in enumerate(todo):
                self.progress = (n, len(todo), artist_name)
                if time.time() - said >= 20:
                    said = time.time()
                    log("indexing: %d of %d artist folders, %d albums so far" % (n, len(todo), len(albums)))
                self._scan_artist(lib, artist_name, artist_dir, artists, albums, problems, skip)
            for album in albums.values():
                apply_edits(album)
                album["dr"] = DR.album(album)
                album["composers"] = album["tagComposers"] or AlbumInfo.composers_of(album["id"])
            artist_list = group_artists(albums)
            composer_list = group_composers(albums, artist_list)
            TagCache.save()
            with self.lock:
                self.artists, self.albums, self.composers = artist_list, albums, composer_list
                self._tracks = None
                self.scanned_at = time.time()
                self.error = None
                self.problems = problems
                self.scan_seconds = round(time.time() - started, 1)
            log("indexed %d artists, %d albums in %.1f s" % (len(artist_list), len(albums), time.time() - started))
            self.save_index(albums)
            threading.Timer(20, DR.start).start()   # new files: measure their dynamic range in the background
            threading.Timer(40, Enrich.start).start()   # artists, albums and composers looked up online
        except Exception as ex:  # keep the previous index
            log("scan failed:", repr(ex))
            self.error = str(ex)
        finally:
            self.scanning = False
            self.progress = None
        threading.Thread(target=Thumbs.warm, args=(list(albums.values()),), daemon=True).start()

    def _scan_artist(self, lib, artist_name, artist_dir, artists, albums, problems, skip=()):
        for folder, dirs, files in os.walk(artist_dir):
            dirs[:] = sorted((d for d in dirs if not is_skipped(d) and os.path.normpath(os.path.join(folder, d)) not in skip),
                             key=str.casefold)
            if folder[len(artist_dir):].count(os.sep) >= 4:
                dirs[:] = []
            discs = sorted((f for f in files if os.path.splitext(f)[1].lower() in DISC), key=str.casefold)
            tracks = sorted((f for f in files if os.path.splitext(f)[1].lower() in AUDIO), key=str.casefold)
            if not AUDIO_FILES:
                tracks = []
            if not discs and not tracks:
                continue
            rel_dir = os.path.relpath(folder, MUSIC_ROOT)
            below = os.path.relpath(folder, artist_dir)
            parts = [] if below == "." else below.split(os.sep)
            title, year, tags = split_name(parts[0] if parts else artist_name)
            for p in parts[1:]:
                sub_title, sub_year, sub_tags = split_name(p)
                title += " · " + sub_title
                year = year or sub_year
                tags += [t for t in sub_tags if t not in tags]
            artist_shown = artist_name
            if not parts:
                # Album folder directly in the library ("Artist – Album"): split the name.
                m = re.match(r"^(.+?)\s+[–-]\s+(.+)$", artist_name)
                if m:
                    artist_shown = m.group(1).strip()
                    title, year, tags = split_name(m.group(2))
            exts = {os.path.splitext(f)[1].lower() for f in tracks}
            fmt = "SACD" if discs else ("DSD" if exts & {".dsf", ".dff"} else
                                        (sorted(exts)[0][1:].upper() if len(exts) == 1 else "MIX"))
            cover = cover_for(folder, dirs + files, artist_dir)
            album_id = short_id(rel_dir)
            if not cover:
                fetched = os.path.join(COVERS_DIR, album_id + ".jpg")   # found online (Covers)
                cover = fetched if os.path.isfile(fetched) else None
            # Audio files: channel layout of the first track, shown on the album card ("FLAC 5.1").
            # Disc image: its areas (multichannel 5.1 / 5.0 and stereo 2.0), for the filters.
            mb_release = None
            if discs:
                channels = None
                toc = sacd_toc(os.path.join(folder, discs[0])) or {}
                if not toc:
                    problems.append({"kind": "iso_unreadable", "path": os.path.join(rel_dir, discs[0])})
                layouts = [x["channels"] for x in toc.get("areas") or [] if x.get("channels")]
                genre, hires, label = toc.get("genre") or "", True, toc.get("label") or ""
                meta = {"title": toc.get("textTitle") or "", "artist": toc.get("textArtist") or "", "catalog": toc.get("catalog") or ""}
                tocs = [toc] + [sacd_toc(os.path.join(folder, d)) or {} for d in discs[1:]]
                composers = composer_names(t.get("composer") for x in tocs for t in x.get("tracks") or [])
                n_tracks = sum(len(x.get("tracks") or []) for x in tocs)
            else:
                first = audio_info(os.path.join(folder, tracks[0]))
                if "albumTags" not in first:     # read before the album artist was: read this one again
                    first = audio_info(os.path.join(folder, tracks[0]), fresh=True)
                meta = {"title": first.get("album") or "", "artist": first.get("albumartist") or first.get("artist") or "", "catalog": ""}
                channels = channel_label(first.get("channels"))
                layouts = [channels] if channels else []
                genre = clean_genre(first.get("genre"))
                hires = fmt == "DSD" or (first.get("bits") or 0) > 16 or (first.get("rate") or 0) > 48000
                label, mb_release = clean_label(first.get("label")), first.get("mbRelease")
                n_tracks = len(tracks)
                composers = composer_names(c for f in tracks for c in audio_info(os.path.join(folder, f)).get("composer") or [])
            try:
                added = int(os.stat(folder).st_mtime)
            except OSError:
                added = 0
            # a cover found online is kept in DATA_DIR: absolute path (os.path.join keeps it)
            folder_cover = (cover if cover.startswith(COVERS_DIR) else os.path.relpath(cover, MUSIC_ROOT)) if cover else None
            albums[album_id] = {
                "id": album_id, "artist": artist_shown, "artistId": None, "lib": lib,
                "title": title, "year": year, "tags": display_tags(tags), "format": fmt, "channels": channels,
                "layouts": layouts, "added": added, "dir": rel_dir, "genre": genre, "hires": hires,
                "cover": folder_cover, "folder_cover": folder_cover, "label": label, "mbRelease": mb_release,
                "tagComposers": composers, "n": n_tracks, "meta": meta,
                # what the folders and tags say, before the edits made in the app
                "orig": {"title": title, "artist": artist_shown, "year": year, "genre": genre},
                "discs": [{"name": os.path.splitext(d)[0], "file": d} for d in discs],
                "tracks": [{"n": i + 1, "title": track_title(f, artist_shown), "file": f} for i, f in enumerate(tracks)],
            }

    def refresh_dr(self):
        with self.lock:
            for album in self.albums.values():
                album["dr"] = DR.album(album)

    def refresh_edits(self):
        """After an edit: apply the edits again and regroup the artists (no rescan)."""
        with self.lock:
            for album in self.albums.values():
                apply_edits(album)
            self.artists = group_artists(self.albums)
            self.composers = group_composers(self.albums, self.artists)
            self._tracks = None

    def refresh_people(self):
        """After an album was looked up online: its composers (when the tags give none), regrouped."""
        with self.lock:
            for album in self.albums.values():
                album["composers"] = album["tagComposers"] or AlbumInfo.composers_of(album["id"])
            self.composers = group_composers(self.albums, self.artists)
            self._tracks = None

    def tracks_index(self):
        """Every track, for the search and the tracks list: [album id, disc (-1: audio files), number, title,
        composer, seconds]. Built once after each scan or edit (tags and tables of contents are cached)."""
        with self.lock:
            if self._tracks is not None:
                return self._tracks
            albums = list(self.albums.values())
        out = []
        for a in albums:
            names = Edits.get(a["id"]).get("tracks") or {}
            mb = (AlbumInfo.cached(a["id"]) or {}).get("trackComposers") or []
            flat = [x for medium in mb for x in medium]
            if a["discs"]:
                same = [len(m) for m in mb] == AlbumInfo.our_counts(a)
                for i, d in enumerate(a["discs"]):
                    for t in (sacd_toc(os.path.join(MUSIC_ROOT, a["dir"], d["file"])) or {}).get("tracks") or []:
                        comp = ", ".join(composer_names([t.get("composer")]))
                        if not comp and same and 0 < t["n"] <= len(mb[i]):
                            comp = ", ".join(mb[i][t["n"] - 1])
                        out.append([a["id"], i, t["n"], names.get("d%d:%d" % (i, t["n"])) or t.get("title") or "", comp, t.get("duration")])
            for t in a["tracks"]:
                tag = audio_info(os.path.join(MUSIC_ROOT, a["dir"], t["file"]))
                comp = ", ".join(composer_names(tag.get("composer")))
                if not comp and len(flat) == len(a["tracks"]):
                    comp = ", ".join(flat[t["n"] - 1])
                out.append([a["id"], -1, t["n"], names.get("f:%d" % t["n"]) or tag.get("title") or t["title"], comp, tag.get("duration")])
        with self.lock:
            self._tracks = out
        return out

    def summary(self):
        with self.lock:
            colors = Thumbs.all_colors() if Thumbs.PIL else {}
            albums = []
            for a in self.albums.values():
                c = colors.get(a["id"]) or {}
                albums.append({k: a[k] for k in ("id", "artist", "artistId", "title", "year", "tags", "format", "channels",
                                                 "layouts", "added", "genre", "hires", "dr", "composers")}
                              | {"cover": bool(a["cover"]), "inFolder": in_folder(a), "count": len(a["discs"]) or len(a["tracks"]), "n": a.get("n") or 0,
                                 "col": c.get("col"), "deep": c.get("deep"), "bg": c.get("bg")})
            return {"artists": [{"id": a["id"], "name": a["name"], "cover": a["cover"], "albums": a["albums"],
                                 "photo": Artists.has_photo(a["id"]) or os.path.isfile(Artists.path(a["id"], "custom.jpg"))}
                                for a in self.artists],
                    "composers": [{"id": c["id"], "name": c["name"], "albums": c["albums"], "cover": c["cover"],
                                   "photo": Artists.has_photo(c["id"]) or os.path.isfile(Artists.path(c["id"], "custom.jpg"))}
                                  for c in self.composers],
                    "albums": albums, "scannedAt": self.scanned_at, "scanning": self.scanning, "error": self.error,
                    "scanProgress": list(self.progress) if self.progress else None,
                    "audioFiles": AUDIO_FILES, "version": VERSION, "configured": CONFIGURED, "enriching": Enrich.running,
                    "queueStreams": STREAM_ALL,       # the play queue takes every format but disc images (stage B)
                    "denon": bool(DENON), "zidoo": bool(ZIDOO), "pi": bool(PI), "sshRestart": bool(SETTINGS["ssh_restart"]) and not PI,
                    "radioCountry": SETTINGS["radio_country"]}

    def stats(self):
        """The library's state for the settings page: titles per format, what the scan could not use."""
        with self.lock:
            albums = list(self.albums.values())
            formats = collections.Counter(a["format"] for a in albums)
            return {
                "artists": len(self.artists), "albums": len(albums),
                "tracks": sum(len(a["tracks"]) for a in albums), "discs": sum(len(a["discs"]) for a in albums),
                "formats": dict(formats),
                "multichannel": sum(1 for a in albums if any((x or "").startswith(("5", "6", "7", "4", "3")) for x in a["layouts"])),
                "noCover": sorted((a["artist"] + " — " + a["title"] for a in albums if not a["cover"]), key=str.casefold),
                "problems": list(self.problems), "scannedAt": self.scanned_at, "scanSeconds": self.scan_seconds,
                "scanning": self.scanning, "error": self.error, "covers": Covers.state(), "dr": DR.state(),
                "drAlbums": sum(1 for a in albums if a.get("dr") is not None), "drPossible": len(albums)}

    def album(self, album_id):
        with self.lock:
            return self.albums.get(album_id)

    def artist(self, artist_id):
        """An artist or a composer (same id when a composer is also an artist of the library), with the albums
        of their works ("composed")."""
        with self.lock:
            found = next((dict(a) for a in self.artists if a["id"] == artist_id), None)
            composer = next((c for c in self.composers if c["id"] == artist_id), None)
            if found:
                found["composed"] = [i for i in (composer or {}).get("albums", []) if i not in found["albums"]]
            elif composer:
                found = dict(composer) | {"composer": True, "composed": []}
            return found

    def appears_on(self, artist_id):
        """Albums where this artist is credited (performer, composer, …) but is not the main artist — from the
        cached MusicBrainz credits, so it covers albums whose info has been fetched. Returns album ids (the page
        already has every album); sorted by year."""
        ids = Appears.index(self).get(artist_id, [])
        with self.lock:
            ids = [i for i in ids if i in self.albums]
            ids.sort(key=lambda i: (self.albums[i].get("year") or 9999, self.albums[i]["title"].casefold()))
        return ids


class Edits:
    """What was changed in the app for each album (title, artist, year, genre, track titles, cover), kept in
    DATA_DIR/edits.json by album id: the music files and folders are never modified, which also works for SACD
    disc images (no tags)."""
    path, lock, data = None, threading.Lock(), None

    @classmethod
    def all(cls):
        with cls.lock:
            if cls.data is None:
                try:
                    with open(os.path.join(DATA_DIR, "edits.json"), encoding="utf-8") as f:
                        cls.data = json.load(f)
                except (OSError, ValueError):
                    cls.data = {}
            return cls.data

    @classmethod
    def get(cls, album_id):
        return dict(cls.all().get(album_id) or {})

    @classmethod
    def put(cls, album_id, edit):
        data = cls.all()
        with cls.lock:
            if edit:
                data[album_id] = edit
            else:
                data.pop(album_id, None)
            os.makedirs(DATA_DIR, exist_ok=True)
            tmp = os.path.join(DATA_DIR, "edits.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, os.path.join(DATA_DIR, "edits.json"))


def apply_edits(album):
    e, o = Edits.get(album["id"]), album["orig"]
    album["title"] = e.get("title") or o["title"]
    album["artist"] = e.get("artist") or o["artist"]
    album["year"] = e.get("year") or o["year"]
    album["genre"] = e.get("genre") or o["genre"]
    custom = os.path.join(COVERS_DIR, e["cover"]) if e.get("cover") else None
    album["cover"] = custom if custom and os.path.isfile(custom) else album["folder_cover"]
    album["edited"] = bool(e)


def group_artists(albums):
    """Artists from the albums (after the edits): sorted, each with its albums by year and a cover."""
    artists = {}
    for album_id, a in albums.items():
        key = a["artist"].casefold()
        if key not in artists:
            artists[key] = {"id": short_id(a["lib"] + "/" + a["artist"]), "name": a["artist"],
                            "sort": re.sub(r"^(the|les|le|la)\s+", "", key), "albums": []}
        artists[key]["albums"].append(album_id)
        a["artistId"] = artists[key]["id"]
        a["artist"] = artists[key]["name"]
    artist_list = sorted(artists.values(), key=lambda x: x["sort"])
    for x in artist_list:
        x["albums"].sort(key=lambda i: (albums[i]["year"] or 9999, albums[i]["title"].casefold()))
        x["cover"] = next((i for i in x["albums"] if albums[i]["cover"]), None)
    return artist_list


def group_composers(albums, artists):
    """Composers of the albums (tags, SACD texts, else MusicBrainz), each with its albums by year and a cover. A
    composer who is also an artist of the library has the artist's id (one page for both)."""
    by_name = {composer_key(a["name"]): a["id"] for a in artists}
    # A last name alone ("John", "Taupin" of "John/Taupin") goes with the only full name that ends with it.
    full = collections.defaultdict(set)
    for a in albums.values():
        for name in a.get("composers") or []:
            words = composer_key(name).split()
            if len(words) > 1:
                full[words[-1]].add(name)
    people = {}
    for album_id, a in albums.items():
        for name in a.get("composers") or []:
            key = composer_key(name)
            if " " not in key and len(full.get(key, ())) == 1:
                name = next(iter(full[key]))
                key = composer_key(name)
            if not key:
                continue
            if key not in people:
                people[key] = {"id": by_name.get(key) or short_id("composer/" + key), "name": name,
                               "sort": composer_sort(name), "albums": []}
            if album_id not in people[key]["albums"]:
                people[key]["albums"].append(album_id)
    composer_list = sorted(people.values(), key=lambda x: x["sort"])
    for x in composer_list:
        x["albums"].sort(key=lambda i: (albums[i]["year"] or 9999, albums[i]["title"].casefold()))
        x["cover"] = next((i for i in x["albums"] if albums[i]["cover"]), None)
    return composer_list


LIB = Library()


def library_signature():
    """Modification times of the folders indexed (not of the files): adding, removing or renaming an
    album, a track or a cover changes the time of the folder that holds it."""
    roots = [os.path.join(MUSIC_ROOT, lib) for lib in LIBRARIES] or [MUSIC_ROOT]
    sig, skip = [], scan_skip()
    for root in roots:
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not is_skipped(d) and os.path.normpath(os.path.join(folder, d)) not in skip]
            if folder[len(root):].count(os.sep) >= 5:
                dirs[:] = []
            try:
                sig.append((folder, os.stat(folder).st_mtime))
            except OSError:
                pass
    return sig


class Watch:
    """New albums appear by themselves: when the page asks for the library, and the last look is older than
    RESCAN_MINUTES, the folders are compared with the last scan in the background, and rescanned if they
    changed. Nothing runs while nobody uses the page, so the disk can sleep."""
    signature, checked_at, checking = None, 0.0, False
    lock = threading.Lock()

    @classmethod
    def after_scan(cls):
        cls.signature, cls.checked_at = library_signature(), time.time()

    @classmethod
    def maybe_check(cls):
        if RESCAN_MINUTES <= 0 or LIB.scanning or time.time() - cls.checked_at < RESCAN_MINUTES * 60:
            return
        with cls.lock:
            if cls.checking:
                return
            cls.checking, cls.checked_at = True, time.time()
        threading.Thread(target=cls._check, daemon=True).start()

    @classmethod
    def _check(cls):
        try:
            if library_signature() != cls.signature:
                log("the music folder changed: rescanning")
                LIB.scan()
                cls.after_scan()
                if PI:
                    PI.library_changed()
        except Exception as ex:
            log("music folder check failed:", repr(ex))
        finally:
            cls.checking = False


# ------------------------------------------------------------------------------------ SACD tracks

SACD_CHARSETS = {1: "latin-1", 2: "latin-1", 3: "shift_jis", 4: "euc_kr", 5: "gb2312", 6: "big5", 7: "latin-1"}
TOC_CACHE = {}


def sacd_toc(path):
    """Track list of a SACD disc image, read from its tables of contents (Scarlet Book): 2048-byte sectors,
    master TOC "SACDMTOC" at sector 510 pointing to the stereo ("TWOCHTOC") and multichannel ("MULCHTOC")
    areas. Each area holds "SACDTRL2" (track start times and lengths, minute/second/frame at 75 frames
    per second) and "SACDTTxt" (track titles). Returns {"area": "mch"|"2ch", "tracks": [...]}, or None."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, st.st_mtime, st.st_size)
    if key in TOC_CACHE:
        return TOC_CACHE[key]
    result = None
    try:
        with open(path, "rb") as f:
            layout = (2048, 0)

            def sectors(n, count=1):
                size, head = layout          # raw dumps use 2064-byte sectors: 12-byte header + 2048 + 4
                f.seek(n * size)
                raw = f.read(size * count)
                return raw if size == 2048 else b"".join(raw[i + head:i + head + 2048] for i in range(0, len(raw), size))

            master = sectors(510)
            if master[:8] != b"SACDMTOC":
                layout = (2064, 12)
                master = sectors(510)
            if master[:8] == b"SACDMTOC":
                areas, formats = {}, []
                for name, start_at, size_at in (("mch", 72, 86), ("2ch", 64, 84)):
                    start = int.from_bytes(master[start_at:start_at + 4], "big")
                    size = int.from_bytes(master[size_at:size_at + 2], "big")
                    if start and 0 < size <= 64:
                        data = sectors(start, size)
                        tracks = sacd_area_tracks(data)
                        if tracks:
                            areas[name] = tracks
                            formats.append(sacd_area_format(data))
                area = "mch" if "mch" in areas else ("2ch" if "2ch" in areas else None)
                if area:
                    genre = SACD_GENRES[master[43]] if master[40] == 1 and master[43] < len(SACD_GENRES) else ""
                    text = sectors(511)
                    catalog = master[24:40].split(b"\0")[0].decode("latin-1", "replace").strip()
                    result = {"area": area, "areas": formats, "tracks": areas[area], "genre": genre,
                              "label": sacd_publisher(text), "catalog": catalog if re.search(r"[0-9A-Za-z]{3}", catalog) else "",
                              "textTitle": sacd_text(text, (16, 32)), "textArtist": sacd_text(text, (18, 34))}
    except (OSError, ValueError, IndexError) as ex:
        log("cannot read the SACD tracks of", path, repr(ex))
    TOC_CACHE[key] = result
    return result


def clean_genre(value):
    """First genre of a tag ("Jazz, Vocal" -> "Jazz"), empty for placeholders such as "null" or "Unknown"."""
    genre = re.split(r"[;,/|]", str(value or ""))[0].strip()
    return "" if genre.lower() in ("", "null", "none", "unknown", "other", "genre", "misc", "<unknown>") else genre


# Album genre of a SACD (master TOC, bytes 40-43: table 1 = the Scarlet Book's general list, then the index).
SACD_GENRES = ["", "", "Adult Contemporary", "Alternative Rock", "Children's Music", "Classical", "Contemporary Christian",
               "Country", "Dance", "Easy Listening", "Erotic", "Folk", "Gospel", "Hip Hop", "Jazz", "Latin", "Musical",
               "New Age", "Opera", "Operetta", "Pop", "Rap", "Reggae", "Rock", "Rhythm & Blues", "Sound Effects",
               "Soundtrack", "Spoken Word", "World Music", "Blues"]


def sacd_area_format(area):
    """Audio format of an area: sampling ("fs code" 4 = 64 x 44.1 kHz: DSD64, the only one SACD defines),
    channels (2, 5 or 6 = 5.1) and coding (frame format 0: DST lossless compression; 2, 3: plain DSD)."""
    fs_code, frame_format, channels = area[20], area[21] & 0x0F, area[32]
    return {"dsd": {4: 64}.get(fs_code), "channels": channel_label(channels), "dst": frame_format == 0}


def sacd_area_tracks(area):
    if area[:8] not in (b"TWOCHTOC", b"MULCHTOC"):
        return None
    count = area[69]
    if not 0 < count < 256:
        return None
    charset = SACD_CHARSETS.get(area[90], "latin-1")   # first text channel
    blocks = {area[i:i + 8]: i for i in range(0, len(area), 2048)}

    def msf(b):
        return round(b[0] * 60 + b[1] + b[2] / 75, 2)

    tracks = [{"n": i + 1, "title": None, "start": None, "duration": None} for i in range(count)]
    times = blocks.get(b"SACDTRL2")
    if times is not None:
        for i, t in enumerate(tracks):
            t["start"] = msf(area[times + 8 + 4 * i:times + 11 + 4 * i])
            t["duration"] = msf(area[times + 8 + 1020 + 4 * i:times + 1031 + 4 * i])
    text = blocks.get(b"SACDTTxt")
    if text is not None:
        for i, t in enumerate(tracks):
            pos = int.from_bytes(area[text + 8 + 2 * i:text + 10 + 2 * i], "big")
            if not pos:
                continue
            p = text + pos
            items, p = area[p], p + 4
            for _ in range(items):
                kind = area[p]
                end = area.index(b"\0", p + 2)
                value = area[p + 2:end].decode(charset, "replace").strip()
                if kind == 1 and value:          # 1 title, 2 performer, 3 songwriter, 4 composer, 5 arranger
                    t["title"] = value
                elif kind == 2 and value:
                    t["performer"] = value
                elif kind == 4 and value:
                    t["composer"] = value
                elif kind == 3 and value:
                    t["songwriter"] = value
                p = (end + 4) & ~3               # items are padded to 4 bytes
    for t in tracks:
        if "composer" not in t and t.get("songwriter"):
            t["composer"] = t["songwriter"]
        t.pop("songwriter", None)
    return tracks


def sacd_text(text, pointers):
    """A field of the SACD master text (album title 16 / artist 18, disc title 32 / artist 34): the first not empty."""
    if text[:8] != b"SACDText":
        return ""
    for at in pointers:
        pos = int.from_bytes(text[at:at + 2], "big")
        if 0 < pos < len(text):
            end = text.find(b"\0", pos)
            value = text[pos:end if end > 0 else len(text)].decode("latin-1", "replace").strip()
            if value and value.isprintable():
                return value
    return ""


def sacd_publisher(text):
    """Album publisher (label) of the master text ("SACDText", first channel): position at byte 20."""
    if text[:8] != b"SACDText":
        return ""
    for at in (20, 36):                  # album publisher, else disc publisher
        pos = int.from_bytes(text[at:at + 2], "big")
        if 0 < pos < len(text):
            end = text.find(b"\0", pos)
            value = text[pos:end if end > 0 else len(text)].decode("latin-1", "replace").strip()
            if value:
                return clean_label(value)
    return ""


def disc_tracks(album, disc):
    """Tracks of a disc image, with the titles changed in the app."""
    d = album["discs"][disc]
    toc = sacd_toc(os.path.join(MUSIC_ROOT, album["dir"], d["file"]))
    names = Edits.get(album["id"]).get("tracks") or {}
    return [t | {"title": names.get("d%d:%d" % (disc, t["n"])) or t.get("title")} for t in toc["tracks"]] if toc else []


# ----------------------------------------------------------------------------------------- covers

class Thumbs:
    PIL = None
    ready = threading.Event()

    @classmethod
    def setup(cls):
        """Pillow is optional: import it, or install it once into DATA_DIR (pip, no root needed)."""
        target = os.path.join(DATA_DIR, "pylib")
        sys.path.insert(0, target)
        try:
            from PIL import Image  # noqa: F401
            cls.PIL = Image
        except ImportError:
            if ENV("AUTO_PILLOW", "1") != "0":
                log("installing Pillow into", target, "(once) for cover thumbnails…")
                try:
                    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                                    "--target", target, "--root-user-action", "ignore", "pillow"],
                                   check=True, timeout=300)
                    importlib.invalidate_caches()  # the folder was empty when first scanned
                    from PIL import Image  # noqa: F401
                    cls.PIL = Image
                except Exception as ex:
                    log("Pillow unavailable, original covers will be served:", repr(ex))
        cls.ready.set()

    @classmethod
    def path(cls, album, size):
        src = os.path.join(MUSIC_ROOT, album["cover"])
        try:
            stamp = int(os.stat(src).st_mtime)
        except OSError:
            return None, None
        if not cls.PIL:
            return src, stamp
        out = os.path.join(DATA_DIR, "thumbs", "%s-%d-%d.jpg" % (album["id"], size, stamp))
        if not os.path.exists(out):
            try:
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with cls.PIL.open(src) as im:
                    im = im.convert("RGB")
                    im.thumbnail((size, size))
                    tmp = out + ".tmp"
                    im.save(tmp, "JPEG", quality=82, optimize=True)
                    os.replace(tmp, out)
            except Exception as ex:
                log("thumbnail failed for", src, repr(ex))
                return src, stamp
        return out, stamp

    @classmethod
    def warm(cls, albums):
        """Builds the grid thumbnails (and the cover colours) after a scan, so browsing does not wake the music
        disk later."""
        cls.ready.wait(600)
        if not cls.PIL:
            return
        for a in albums:
            if a["cover"]:
                cls.path(a, 300)
                cls.colors(a, save=False)
        cls.save_colors()

    COLORS, colors_dirty, colors_lock = None, False, threading.Lock()

    @classmethod
    def all_colors(cls):
        with cls.colors_lock:
            if cls.COLORS is None:
                try:
                    with open(os.path.join(DATA_DIR, "colors.json"), encoding="utf-8") as f:
                        cls.COLORS = json.load(f)
                except (OSError, ValueError):
                    cls.COLORS = {}
            return cls.COLORS

    @classmethod
    def save_colors(cls):
        with cls.colors_lock:
            if not cls.colors_dirty:
                return
            try:
                tmp = os.path.join(DATA_DIR, "colors.json.tmp")
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(cls.COLORS, f)
                os.replace(tmp, os.path.join(DATA_DIR, "colors.json"))
                cls.colors_dirty = False
            except OSError as ex:
                log("cannot keep the cover colours", repr(ex))

    @classmethod
    def colors(cls, album, save=True):
        """Colours of a cover for the page: an accent readable on the dark page, a deep shade, and a tiny blurred
        picture for the backdrop. Computed once from the thumbnail (Pillow), kept in DATA_DIR/colors.json."""
        if not cls.PIL or not album.get("cover"):
            return None
        path, stamp = cls.path(album, 300)
        if not path:
            return None
        known = cls.all_colors().get(album["id"])
        if known and known.get("stamp") == stamp:
            return known
        try:
            import base64
            import colorsys
            import io
            image_filter = importlib.import_module("PIL.ImageFilter")
            with cls.PIL.open(path) as im:
                im = im.convert("RGB")
                small = im.resize((48, 48))
                tiny = im.resize((28, 28)).filter(image_filter.GaussianBlur(2.2))
            q = small.quantize(colors=8)
            pal = q.getpalette()
            best, best_score = (0.1, 0.5, 0.3), -1
            for count, idx in sorted(q.getcolors(), reverse=True):
                r, g, b = pal[idx * 3: idx * 3 + 3]
                h, l, sat = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
                score = count * (0.25 + sat) * (0.3 if l < 0.12 or l > 0.92 else 1)
                if score > best_score:
                    best, best_score = (h, l, sat), score
            h, l, sat = best
            sat = max(sat, 0.42) if sat > 0.08 else sat         # near-grey covers stay neutral
            hexa = lambda c: "#%02x%02x%02x" % tuple(round(x * 255) for x in c)
            buf = io.BytesIO()
            try:
                tiny.save(buf, "WEBP", quality=60)
                kind = "webp"
            except Exception:
                buf = io.BytesIO()
                tiny.save(buf, "JPEG", quality=70)
                kind = "jpeg"
            colors = {"stamp": stamp, "col": hexa(colorsys.hls_to_rgb(h, 0.70, min(sat, 0.85))),
                      "deep": hexa(colorsys.hls_to_rgb(h, 0.16, min(sat, 0.55))),
                      "bg": "data:image/%s;base64,%s" % (kind, base64.b64encode(buf.getvalue()).decode())}
        except Exception as ex:
            log("cover colours failed for", album.get("title"), repr(ex))
            return None
        with cls.colors_lock:
            cls.COLORS[album["id"]] = colors
            cls.colors_dirty = True
        if save:
            cls.save_colors()
        return colors


# ------------------------------------------------------------------------------------------- OPPO

def app_uuid():
    """Stable identity of this control app for the OPPO (the official app uses its install id)."""
    global APP_UUID
    if not APP_UUID:
        path = os.path.join(DATA_DIR, "app_uuid")
        try:
            with open(path) as f:
                APP_UUID = f.read().strip()
        except OSError:
            pass
        if not APP_UUID:
            APP_UUID = uuid.uuid4().hex[:16]
            try:
                os.makedirs(DATA_DIR, exist_ok=True)
                with open(path, "w") as f:
                    f.write(APP_UUID)
            except OSError:
                pass
    return APP_UUID


APP_UUID = None


class Oppo:
    ip_lock = threading.Lock()

    def __init__(self, host):
        self.host = host
        self._now = None         # what we launched: {"album": id, "disc"/"track": …}, kept in DATA_DIR
        self.status = {}
        self.status_at = 0
        self.status_lock = threading.Lock()
        self.info, self.info_at = None, 0
        self.sacd, self.sacd_at = None, 0
        self._source, self.source_until = None, 0.0    # the input the player is on (see source), and until when it holds
        self.source_misses = 0                         # answers to #QIS in a row that said nothing (see keep_source)

    @property
    def now(self):
        if self._now is None:
            try:
                with open(os.path.join(DATA_DIR, "now.json"), encoding="utf-8") as f:
                    self._now = json.load(f) or False
            except (OSError, ValueError):
                self._now = False
        return self._now or None

    @now.setter
    def now(self, value):
        self._now = value or False
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(os.path.join(DATA_DIR, "now.json"), "w", encoding="utf-8") as f:
                json.dump(value, f)
        except OSError:
            pass

    def http(self, endpoint, args=None, timeout=20):
        """HTTP API on port 436 (JSON in the query string). Raw socket: the OPPO may prefix stray '@…' lines."""
        query = ("?" + urllib.parse.quote(json.dumps(args, ensure_ascii=False))) if args is not None else ""
        with socket.create_connection((self.host, 436), timeout=timeout) as s:
            s.sendall(("GET /%s%s HTTP/1.0\r\nHost: %s\r\n\r\n" % (endpoint, query, self.host)).encode("utf-8"))
            data = b""
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        body = data[data.find(b"\r\n\r\n") + 4:] if b"\r\n\r\n" in data else data
        text = body.decode("utf-8", "replace")
        start = text.find("{")
        try:
            return json.loads(text[start:]) if start >= 0 else {}
        except ValueError:
            return {}

    def http_post(self, endpoint, args, timeout=10):
        """POST with the URL-encoded JSON as the body, like the official app's playlist commands.
        Returns (HTTP status code, JSON reply)."""
        body = urllib.parse.quote(json.dumps(args, ensure_ascii=False)).encode("ascii")
        with socket.create_connection((self.host, 436), timeout=timeout) as s:
            s.sendall(("POST /%s HTTP/1.1\r\nHost: %s:436\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                       % (endpoint, self.host, len(body))).encode("ascii") + body)
            data = b""
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        m = re.search(rb"HTTP/1\.[01] (\d{3})", data)
        text = data.decode("utf-8", "replace")
        start = text.find("{", text.find("\r\n\r\n"))
        try:
            reply = json.loads(text[start:]) if start >= 0 else {}
        except ValueError:
            reply = {}
        return (int(m.group(1)) if m else 0), reply

    def connect_id(self):
        return "%s:%d" % (APP_ADDRESS, PUSH_PORT)

    def msg_id(self):
        return "%s_%d" % (app_uuid(), time.time() * 1000)

    def http_raw(self, endpoint, args=None, timeout=40):
        query = ("?" + urllib.parse.quote(json.dumps(args, ensure_ascii=False))) if args is not None else ""
        with socket.create_connection((self.host, 436), timeout=timeout) as s:
            s.sendall(("GET /%s%s HTTP/1.0\r\nHost: %s\r\n\r\n" % (endpoint, query, self.host)).encode("utf-8"))
            data = b""
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        return data[data.find(b"\r\n\r\n") + 4:] if b"\r\n\r\n" in data else b""

    def list_folder(self, path, tries=3, entries=False):
        """Names in a folder as the OPPO lists them ("getfilelist", binary). The OPPO only plays a file from a
        folder it has listed, and only lists a folder after its parents, like browsing on screen: the path is
        walked down from the mount point. An empty answer is retried."""
        rel = path[len(OPPO_MOUNT):].strip("/")
        chain = [OPPO_MOUNT]
        for part in rel.split("/") if rel else []:
            chain.append(chain[-1] + "/" + part)
        names = []
        for folder in chain:
            for attempt in range(tries):
                names = parse_file_entries(self.http_raw("getfilelist", {"path": folder, "fileType": 1, "mediaType": 3, "flag": 1}))
                if names:
                    break
                time.sleep(1)
        return names if entries else [name for name, kind, sub in names]

    def ip_endpoint(self):
        """Where the IP control protocol goes: OPPO_IP_CONTROL ("host[:port]", e.g. an oppo-multiplexer),
        else the player itself on port 23."""
        if not OPPO_IP_CONTROL:
            return self.host, 23
        host, sep, port = OPPO_IP_CONTROL.rpartition(":")
        if sep and host and ":" not in host and port.isdigit():
            return host, int(port)
        return OPPO_IP_CONTROL, 23

    def ip(self, *commands, timeout=4, until=None):
        """IP control (port 23), several queries over one connection: ip("#QPL") -> "OK PLAY",
        ip("#QPL", "#QTK") -> ["OK PLAY", "OK 01/12"]. Verbose modes 2/3 answer "@QPL OK PLAY" among "@UTC…"
        updates, modes 0/1 answer "@OK PLAY". The player accepts one connection at a time.
        until(command, reply): asked after each answer; True sends nothing more on this connection (the answers of
        the queries left are None)."""
        replies = []
        with Oppo.ip_lock:
            for attempt in range(2):
                try:
                    replies = []
                    with socket.create_connection(self.ip_endpoint(), timeout=timeout) as s:
                        pending = ""
                        for command in commands:
                            s.sendall(command.encode("ascii") + b"\r")
                            reply, deadline = None, time.time() + timeout
                            while reply is None and time.time() < deadline:
                                lines = pending.replace("\n", "\r").split("\r")
                                pending = lines.pop()
                                for line in lines:
                                    if line.startswith("@" + command[1:4] + " "):
                                        reply = line[4:].strip()
                                    elif line.startswith("@OK") or line.startswith("@ER"):
                                        reply = line[1:].strip()
                                    if reply is not None:
                                        break
                                if reply is None:
                                    s.settimeout(max(0.1, deadline - time.time()))
                                    try:
                                        chunk = s.recv(512)
                                    except socket.timeout:
                                        break
                                    if not chunk:
                                        break
                                    pending += chunk.decode("latin-1")
                            replies.append(reply)
                            if reply is None or (until and until(command, reply)):
                                # Not answering (standby, busy): an oppo-multiplexer waits its timeout for
                                # each query, so the following ones would only hold it up longer.
                                break
                    break
                except OSError:
                    if attempt:
                        raise
                    time.sleep(0.6)
        replies += [None] * (len(commands) - len(replies))
        return replies[0] if len(commands) == 1 else replies

    def port_open(self, timeout=2):
        """True when the HTTP port (436) accepts a connection: the player's main software runs. It is closed
        in standby (and after a power cut until a control app announces itself, see notify_login)."""
        try:
            with socket.create_connection((self.host, 436), timeout=timeout):
                return True
        except OSError:
            return False

    def notify_login(self):
        """The OPPO only opens its HTTP interface (port 436) once a control app has announced itself
        with this UDP message, e.g. after the player restarted."""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.sendto(b"NOTIFY OREMOTE LOGIN", (self.host, 7624))
        except OSError as ex:
            log("login notice failed:", repr(ex))

    def awake(self):
        try:
            return bool(self.http("getmainfirmwareversion", timeout=3).get("success"))
        except OSError:
            return False

    def wake(self, timeout=60):
        if self.awake():
            return True
        self.notify_login()
        time.sleep(1.5)
        if self.awake():
            return True
        try:
            self.ip("#PON")
        except OSError as ex:
            log("power on failed:", repr(ex))
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(2)
            self.notify_login()
            if self.awake():
                return True
        return False

    BUSY = ("PLAY", "PAUSE", "FFWD", "FREV", "SFWD", "SREV", "STEP", "LOADING", "DISC MENU")
    START_TIMEOUT = 12                # a playlist of files must play within this many seconds of its initAndPlay
    RETRY_SETTLE = 1.5                # between the STOP of a playlist start that was not taken and the second try
    halted_at = 0.0                   # time of the last stop key or of the last stop before another play request

    def wait_started(self, timeout):
        """After a play command the player answered "success": check that it really plays. A stuck player (after
        a frozen DLNA renderer, for instance) accepts everything and stays on its home menu."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self.busy_state() in self.BUSY:
                    return
            except OSError:
                pass
            time.sleep(1)
        log("the OPPO accepted the playback but did not start it")
        self.now = None
        self.status_at = 0
        raise RuntimeError("not_started")

    def state(self):
        """#QPL, or "INPUT" while the player is on another input than its own (see source): #QPL then answers PLAY
        although nothing of ours plays. The input is asked on the same connection when what is known of it is too old;
        never of a player that does not answer #QPL (standby)."""
        if time.time() < self.source_until:
            reply, source = self.ip("#QPL", timeout=3), self._source
        else:
            reply, qis = self.ip("#QPL", "#QIS", timeout=3)
            source = self.keep_source(qis) if reply is not None else None
        state = (reply or "").replace("OK ", "", 1)
        return self.INPUT if state and source and source["id"] else state

    # ------------------------------------------------------------------ input source (#QIS, #SIS)

    # "#QIS" answers "OK 0 BD-PLAYER", "#SIS n" answers "OK n NAME" and switches at once (measured on the UDP-205,
    # 2026-11-23). On OPTICAL-IN, COAXIAL-IN and USB-AUDIO-IN "#QPL" answers PLAY although nothing of ours plays
    # (HOME MENU on the HDMI inputs); a start sent then was first held up by "stopping the current playback" (13.7 s).
    # In standby only #QPW answers.
    SOURCES = ("BD-PLAYER", "HDMI-IN", "ARC-HDMI-OUT", "OPTICAL-IN", "COAXIAL-IN", "USB-AUDIO-IN", "HDMI-IN-BYPASS")
    INPUT = "INPUT"                   # the state of the status and of busy_state on another input than the player's own
    SOURCE_TTL = 3                    # the input read from the player is used for this many seconds
    SOURCE_RETRY = (5, 600)           # a player that did not answer #QIS usefully is asked again after 5 s, then 10 s,
                                      # 20 s… up to 10 min between two tries (see keep_source)
    SOURCE_SETTLE = 1.0               # after "#SIS 0" before a start
    SOURCE_STOP_WAIT = 4              # switching to an input: what we play is stopped first, waited for this long at most
    SOURCE_GRACE = 15                 # the status leaves alone what was started less than this many seconds ago

    @classmethod
    def parse_source(cls, reply):
        """"OK 3 OPTICAL-IN" (#QIS, #SIS) -> {"id": 3, "name": "OPTICAL-IN"}; None for any other answer."""
        m = re.match(r"OK (\d+)\b\s*(.*)$", reply or "")
        if not m or int(m.group(1)) >= len(cls.SOURCES):
            return None
        n = int(m.group(1))
        return {"id": n, "name": m.group(2).strip() or cls.SOURCES[n]}

    def keep_source(self, reply):
        """Remembers the answer to #QIS or #SIS for SOURCE_TTL s. No usable answer (the player starting up, older
        firmware, a controller in between that drops the query): unknown, and asked again less and less often
        (SOURCE_RETRY: the wait doubles at each miss), since every try waits for the answer and an oppo-multiplexer
        holds up the other controllers 10 s for each unanswered query. An answer (to #QIS or #SIS) or the player
        coming back from standby (forget_source) starts over."""
        source = self.parse_source(reply)
        self.source_misses = 0 if source else self.source_misses + 1
        hold = self.SOURCE_TTL if source else min(self.SOURCE_RETRY[1], self.SOURCE_RETRY[0] * 2 ** min(self.source_misses - 1, 16))
        self._source, self.source_until = source, time.time() + hold
        return source

    def forget_source(self):
        """Standby (or the player's software not running): the input is unknown, and asked at once when the player is
        back, however often it had not answered before."""
        self._source, self.source_until, self.source_misses = None, 0.0, 0

    def on_input(self, command, reply):
        """For ip(until=): the answer to #QIS says another input than the player's own. Nothing more is asked then:
        whether the player answers #QTK, #QCE… there is not known, and an unanswered query costs its timeout (10 s
        for every controller behind an oppo-multiplexer)."""
        return command == "#QIS" and bool((self.parse_source(reply) or {}).get("id"))

    def source(self, fresh=False, on=False):
        """The input the player is on: {"id": 0..6, "name": "BD-PLAYER"…}, None when unknown (standby, no answer).
        Kept SOURCE_TTL s (fresh: asked again, unless the player just failed to answer #QIS). Never asked of a player
        in standby: only #QPW answers then, and an oppo-multiplexer would wait its timeout for the query (on: the
        caller has just seen #QPW answer ON)."""
        if time.time() < self.source_until and not (fresh and self._source):
            return self._source
        if not on and not self.powered():
            return None
        return self.keep_source(self.ip("#QIS", timeout=3))

    def powered(self):
        """#QPW says ON. Standby ("OK OFF") forgets what was known of the input (forget_source); no answer at all (a
        slow multiplexer, another controller on port 23) changes nothing."""
        power = self.ip("#QPW", timeout=3)
        if power is not None and not power.endswith("ON"):
            self.forget_source()
            self.pure = None                      # not known again until the next toggle
        return (power or "").endswith("ON")

    def left_player(self, now, source):
        """The player is on another input: what we had started (now) is over, as after the stop key. Nothing is sent
        to the player but the renderer's Stop for a stream of ours. Not when OPPO.now changed meanwhile (a start)."""
        if not now or self.now is not now:
            return
        log("the OPPO is on %s: what we had started there is over" % source["name"])
        if now.get("kind") == "tidal":
            TIDAL_PLAYER.release(now)
        if now.get("kind") == "queue":
            QUEUE.release(now)
        if now.get("mode") == "stream":
            STREAMS.stop()
        self.now = None

    def check_input(self):
        """Before a play request looks at what plays (the same album: a jump): on another input nothing of ours plays,
        whatever OPPO.now and the renderer say. The start that follows switches back (to_player)."""
        try:
            source = self.source()
            if source and source["id"]:
                self.left_player(self.now, source)
        except OSError:
            pass

    def to_player(self):
        """Before a start (stop_playback): on another input, back to the player's own ("#SIS 0", a short settle)
        instead of stopping a playback that is not one. Returns the input that was left, None when there was none."""
        source = self.source(fresh=True)
        if not source or not source["id"]:
            return None
        reply = self.ip("#SIS 0", timeout=6)
        back = self.parse_source(reply)
        if back and not back["id"]:
            self.keep_source(reply)
            log("input %s: switched back to %s before the start" % (source["name"], back["name"]))
            if ZIDOO and source["id"] == Zidoo.USB_INPUT:
                threading.Thread(target=ZIDOO.pause_quietly, args=("the OPPO plays",), daemon=True).start()
            time.sleep(self.SOURCE_SETTLE)
        else:
            self.source_until = 0.0              # asked again by the next look at the player
            log("input %s: the switch back to the player's own input was not taken (%r)" % (source["name"], reply))
        return source

    def set_source(self, n):
        """POST /api/oppo/source: switches the player to input n ("#SIS n"). Switching away from its own input stops
        what we play first, through the stop key's path (the play queue, a Tidal queue, a stream of ours, a disc
        image), and waits until it has stopped; so is anything else the player plays (a disc, a film started by
        another controller: IP control STOP, never the renderer's Stop). From another input there is nothing to stop
        on the player. Nothing is stopped before the player has said which input it is on: a player (or a controller
        in between) that does not answer #QIS would not take "#SIS n" either, and the music would have stopped for
        nothing.
        ValueError bad_source; RuntimeError oppo_unreachable (standby included), source_failed."""
        if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n < len(self.SOURCES):
            raise ValueError("bad_source")
        if not self.powered():
            raise RuntimeError("oppo_unreachable")
        current = self.source(fresh=True, on=True) if n else None
        if n and not current:
            log("input %s: not switched, the OPPO does not say which input it is on" % self.SOURCES[n])
            raise RuntimeError("source_failed")
        ours = bool(self.now or Starting.count or STREAMS.starting is not None or STREAMS.current is not None
                    or QUEUE.state == "engaged")
        if current and current["id"]:
            self.left_player(self.now, current)
        elif n and (ours or self.plays()):
            log("input %s: stopping what plays first%s" % (self.SOURCES[n], "" if ours else " (not started here)"))
            self.key("stop")
            deadline = time.time() + self.SOURCE_STOP_WAIT
            while time.time() < deadline:
                try:
                    if self.busy_state() not in self.BUSY:
                        break
                except OSError:
                    pass
                time.sleep(0.3)
        before = current or self._source          # back to the player's own input (n = 0): the input it leaves
        reply = self.ip("#SIS %d" % n, timeout=6)
        source = self.parse_source(reply)
        if not source or source["id"] != n:
            self.source_until = 0.0
            log("input %s: not taken (%r)" % (self.SOURCES[n], reply))
            raise RuntimeError("source_failed")
        self.keep_source(reply)
        self.status_at = 0
        log("input: %s" % source["name"])
        if ZIDOO and before and before["id"] == Zidoo.USB_INPUT and n != Zidoo.USB_INPUT:
            threading.Thread(target=ZIDOO.pause_quietly, args=("the OPPO left its USB input",), daemon=True).start()
        return source

    def plays(self):
        """True when the player plays something, ours or not (a disc, a film started by another controller)."""
        try:
            return self.busy_state() in self.BUSY
        except OSError:
            return False

    MC_PLAYING, MC_PAUSED = 0, 56     # getmusicplayinfo e_play_status (measured on the UDP-205, 2026-11-22)

    play_requested = 0.0              # time of the last play request from the page or the API

    # #QPL answers that report nothing playing; IP control is wrong in some of these cases (see http_activity)
    IDLE = ("STOP", "FULL STOP", "HOME MENU", "MEDIA CENTER", "NO DISC", "SCREEN SAVER", "CLOSE")
    _disc_clock = None

    idle_since = None                 # first status poll at which the HTTP API confirmed that nothing plays
    _codes_logged = set()

    def http_activity(self, tk=None):
        """What really plays, from the HTTP API: (state, "audio" | "disc" | None, playinfo). state: "PLAY" or
        "PAUSE"; None when the API confirms that nothing plays; "UNKNOWN" when it did not answer usefully (the
        caller then keeps what it knew: one failed request must not drop the current album).
        IP control says nothing plays in three cases seen on 2026-11-22: after next / previous sent by IP
        control during a playlist of files ("NO DISC", "STOP"), while the screen saver runs during a SACD
        ("SCREEN SAVER"), and while a disc image starts over DLNA ("HOME MENU"). getglobalinfo is right then;
        track and times from IP control (#QTK, #QCE…) stay right too."""
        try:
            g = self.http("getglobalinfo", timeout=3)
            flags = ("is_audio_playing", "is_disc_playing", "is_bdmv_playing", "is_video_playing")
            if not isinstance(g, dict) or not any(k in g for k in flags):
                return "UNKNOWN", None, None
            if g.get("is_audio_playing"):
                try:
                    p = self.http("getmusicplayinfo", timeout=3).get("playinfo") or {}
                except (OSError, ValueError, AttributeError):
                    return "UNKNOWN", "audio", None
                code = p.get("e_play_status")
                if code == self.MC_PAUSED:
                    return "PAUSE", "audio", p
                if code != self.MC_PLAYING and code not in self._codes_logged:
                    self._codes_logged.add(code)
                    log("media center: unknown play status", code, "(taken as playing)")
                return "PLAY", "audio", p
            if g.get("is_disc_playing") or g.get("is_bdmv_playing") or g.get("is_video_playing"):
                # only with a current track: a disc that is loaded but stopped answers "00/00"
                reply = tk if tk is not None else self.ip("#QTK", timeout=3)
                m = re.search(r"(\d+)/(\d+)", reply or "")
                if not m:
                    return "UNKNOWN", "disc", None
                return ("PLAY", "disc", None) if int(m.group(1)) and int(m.group(2)) else (None, None, None)
        except (OSError, ValueError, AttributeError):
            return "UNKNOWN", None, None
        return None, None, None

    def disc_state(self, ce):
        """PLAY, or PAUSE when the track's elapsed time (#QCE) has not moved for 2.5 s: when IP control is wrong
        about a disc, nothing else says whether it is paused."""
        sec, t = hms(ce), time.time()
        last = self._disc_clock
        if not last or last[0] != sec:
            self._disc_clock = (sec, t)
            return "PLAY"
        return "PAUSE" if sec is not None and t - last[1] >= 2.5 else "PLAY"

    def busy_state(self):
        """#QPL, corrected by the HTTP API when IP control wrongly reports that nothing plays, and by the DLNA renderer
        while it plays one of our continuous streams. "INPUT" on another input than the player's own (see state):
        neither busy nor one of IDLE."""
        state = self.state()
        if state not in self.IDLE:
            return state
        now = self.now
        if now and now.get("mode") == "stream":
            real = STREAMS.transport()
            if real in ("PLAY", "PAUSE"):
                return real
        real = self.http_activity()[0]
        if real == "UNKNOWN":
            return "PLAY"                 # cannot tell: act as if it plays (stop it before a new start)
        return real or state

    def stop_playback(self, timeout=15):
        """While something plays, the OPPO refuses to mount the share and keeps listing the playing folder:
        stop it first, like pressing STOP, and wait until it has stopped. Returns what it stopped (for the log of a
        stream start): the player's state ("PLAY"…), "stream" for one of our streams, None when nothing played.
        On another input than its own, the player is switched back first (to_player): what #QPL calls PLAY there is not
        a playback to stop."""
        stopped = None
        self.halted_at = time.time()             # a playlist start still waiting to play is not sent again (launch_playlist)
        try:
            now = self.now
            if now and now.get("kind") == "tidal":
                TIDAL_PLAYER.release(now)        # what replaces a Tidal queue stops its caching
            if now and now.get("kind") == "queue":
                QUEUE.release(now)               # and what replaces the play queue ends it (its downloads too)
            if now and now.get("mode") == "stream":
                # One of our WAV streams over DLNA: the renderer's Stop (IP control STOP does not stop a DLNA file).
                # Never for a disc image (see below). Then only IP control and the HTTP API say whether anything else
                # plays (the renderer's last poll, a second old, still said PLAYING).
                STREAMS.stop()
                self.now, stopped = None, "stream"
                # The renderer needs a moment after its Stop: a playlist sent a second later stayed frozen on its
                # silent lead-in (2026-11-22, start track already cached). Wait until it reports stopped, then settle.
                deadline = time.time() + 6
                while time.time() < deadline and self.dlna_state() in ("PLAYING", "TRANSITIONING", "PAUSED_PLAYBACK"):
                    time.sleep(0.5)
                time.sleep(2.0)
            if self.to_player():
                self.now = None                  # nothing of ours plays on another input
            state = self.busy_state()
            if state not in self.BUSY:
                return stopped
            log("stopping the current playback first (%s)" % state)
            stopped = state
            # Never send the renderer's Stop while a disc image plays over DLNA: the disc kept playing, ignored
            # IP control STOP, and the renderer stayed in TRANSITIONING until the player was unplugged
            # (2026-11-20). IP control STOP stops a disc image normally.
            deadline, sent = time.time() + timeout, 0
            while time.time() < deadline:
                if time.time() - sent >= 4:      # STOP is ignored while a disc image loads: repeat it
                    self.ip("#STP")
                    sent = time.time()
                time.sleep(0.7)
                state = self.busy_state()
                if state not in self.BUSY:
                    time.sleep(1.5)              # let it settle back on the network browser
                    break
            else:
                log("still busy after STOP:", state)
        except OSError as ex:
            log("stop before play failed:", repr(ex))
        self.now = None
        self.status_at = 0
        return stopped

    def prepare(self):
        if not self.wake():
            raise RuntimeError("oppo_unreachable")
        self.stop_playback()
        self.http("signin", {"appIconType": 1, "appIpAddress": APP_ADDRESS or local_ip(self.host)})
        self.http("loginNfsServer", {"serverName": NFS_SERVER})
        r = self.http("mountNfsSharedFolder", {"server": NFS_SERVER, "folder": NFS_EXPORT}, timeout=30)
        if not r.get("success"):
            raise RuntimeError("mount_failed")

    # ------------------------------------------------------------------ DLNA renderer (port 49152)

    _av_control = None

    def dlna(self, action, args="", timeout=8):
        """UPnP AVTransport action on the OPPO's DLNA renderer. Returns the SOAP answer (text)."""
        if not self._av_control:
            with urllib.request.urlopen("http://%s:49152/dmr_oppo.xml" % self.host, timeout=timeout) as r:
                desc = r.read().decode("utf-8", "replace")
            m = re.search(r"service:AVTransport:1</serviceType>.*?<controlURL>([^<]+)</controlURL>", desc, re.S)
            path = m.group(1).strip() if m else "/AVTransport/control"
            self._av_control = path if path.startswith("http") else "http://%s:49152%s%s" % (self.host, "" if path.startswith("/") else "/", path)
        body = ('<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:%s xmlns:u="urn:schemas-upnp-org:service:AVTransport:1">'
                '<InstanceID>0</InstanceID>%s</u:%s></s:Body></s:Envelope>' % (action, args, action)).encode("utf-8")
        req = urllib.request.Request(self._av_control, data=body, method="POST", headers={
            "Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": '"urn:schemas-upnp-org:service:AVTransport:1#%s"' % action})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")

    def dlna_state(self):
        """CurrentTransportState of the renderer (STOPPED, NO_MEDIA_PRESENT, PLAYING, TRANSITIONING…), None if it does not answer."""
        try:
            m = re.search(r"<CurrentTransportState>([^<]*)<", self.dlna("GetTransportInfo", timeout=4))
            return m.group(1).strip() if m else None
        except (OSError, ValueError) as ex:
            log("DLNA renderer not answering:", repr(ex))
            return None

    def play_disc_dlna(self, album, disc, name):
        """Sends the disc image to the DLNA renderer and waits for it to play. False: use the NFS share."""
        if not self.wake():
            raise RuntimeError("oppo_unreachable")
        self.stop_playback()
        # The renderer reports TRANSITIONING during and after every disc image played by the mod, and still
        # takes a new link then (2026-11-20): only a renderer that does not answer is skipped here; a wedged one
        # is caught below, when it does not request the image.
        if self.dlna_state() is None:
            log("DLNA renderer not answering, using the NFS share")
            return False
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.splitext(name)[0]).strip("_")[:60] or "disc"
        path = "/dlna/%s/%d/%s.iso" % (album["id"], disc, safe)
        url = DLNA_BASE + path
        DLNA_HITS[path] = 0
        title = "%s - %s" % (album.get("artist") or "", album.get("title") or "")
        didl = ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" xmlns:dc="http://purl.org/dc/elements/1.1/" '
                'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/"><item id="1" parentID="0" restricted="1"><dc:title>%s</dc:title>'
                '<upnp:class>object.item.audioItem.musicAlbum</upnp:class><res protocolInfo="http-get:*:video/iso:*">%s</res></item></DIDL-Lite>'
                % (html.escape(title), html.escape(url)))
        started = time.time()
        deadline, last_hits = started + 40, 0
        try:
            self.dlna("SetAVTransportURI", "<CurrentURI>%s</CurrentURI><CurrentURIMetaData>%s</CurrentURIMetaData>" % (html.escape(url), html.escape(didl)))
            self.dlna("Play", "<Speed>1</Speed>")
        except (OSError, ValueError) as ex:
            log("DLNA refused:", repr(ex))
            return False
        while time.time() < deadline:
            time.sleep(1)
            try:
                st = self.state()
                if st not in ("PLAY", "PAUSE") and DLNA_HITS.get(path):
                    st = self.http_activity()[0] or st
            except OSError:
                st = ""
            if st in ("PLAY", "PAUSE"):
                log("disc image playing over DLNA in %.0f s (%d requests): %s" % (time.time() - started, DLNA_HITS.get(path, 0), name))
                return True
            if time.time() - started > 8 and not DLNA_HITS.get(path):
                break   # the player did not ask for the image: mod off, port not reachable…
            hits = DLNA_HITS.get(path, 0)
            if hits != last_hits:
                # still reading the image: a slow disk is not a failure (up to 90 s), and falling back to the NFS
                # share then would pull the player's interface away from the disc that is starting
                last_hits, deadline = hits, max(deadline, min(started + 90, time.time() + 10))
        log("no playback over DLNA (%d requests), using the NFS share: %s" % (DLNA_HITS.get(path, 0), name))
        # No renderer Stop here either (see stop_playback): the NFS path stops a late-starting disc by IP control.
        return False

    def playing_disc(self, album, disc):
        """True when this disc image is what the OPPO is playing now."""
        now = self.now
        if not now or now.get("album") != album["id"] or now.get("disc") != disc:
            return False
        try:
            return self.busy_state() in self.BUSY
        except OSError:
            return False

    def goto_track(self, n):
        """Jump to track n of the playing disc: "#SRH Tn" (search to title/track n), and if the player
        refuses it, NEXT / PREVIOUS until "#QTK" reports track n."""
        reply = self.ip("#SRH T%d" % n, timeout=6) or ""
        if reply.startswith("OK"):
            log("track %d: SRH accepted" % n)
            self.status_at = 0
            return "srh"
        log("SRH T%d answered %r, stepping instead" % (n, reply))
        for _ in range(2 * 255):
            m = re.search(r"(\d+)/(\d+)", self.ip("#QTK") or "")
            if not m or not int(m.group(2)):
                raise RuntimeError("track_failed")
            current, total = int(m.group(1)), int(m.group(2))
            if not 1 <= n <= total:
                raise ValueError("bad_track")
            if current == n:
                log("track %d: reached by stepping" % n)
                self.status_at = 0
                return "steps"
            self.ip("#NXT" if n > current else "#PRE")
            time.sleep(0.8)
        raise RuntimeError("track_failed")

    def goto_track_when_playing(self, n, timeout=45):
        """After starting a disc image (about 15 s to load), jump to the requested track."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(1.5)
            try:
                tk = self.ip("#QTK") or ""
                st = self.state()
                if st in self.IDLE:               # IP control may say HOME MENU while the image plays
                    st = self.http_activity(tk)[0] or st
                m = re.search(r"(\d+)/(\d+)", tk)
                if st == "PLAY" and m and int(m.group(1)) and int(m.group(2)):   # "01/04": zero-padded
                    self.goto_track(n)
                    return
            except (OSError, RuntimeError, ValueError) as ex:
                log("jump to track %d failed:" % n, repr(ex))
                return
        log("jump to track %d: the disc did not start" % n)

    def play(self, album, disc=None, track=None, restart=False):
        self.play_requested = time.time()    # holds the DR measurement off the disk while this starts
        with Starting():                     # an operation of the play queue waits for this start (PlayQueue.ground)
            return self.play_now(album, disc, track, restart)

    def play_now(self, album, disc, track, restart):
        QUEUE.cancel_start()                 # a play queue still starting from idle gives up: this request came later
        self.check_input()                   # on another input nothing of ours plays: a full start, never a jump
        if not album["discs"]:
            return self.play_audio(album, track or 1)
        if track and not restart and self.playing_disc(album, disc or 0):
            self.goto_track(track)          # same disc already playing: just change track
            return
        name = album["discs"][disc or 0]["file"]
        if DLNA_DISCS and self.play_disc_dlna(album, disc or 0, name):
            self.now = {"album": album["id"], "disc": disc or 0, "startTrack": track or 1, "at": time.time(), "dlna": True}
            self.status_at = 0
            if track and track > 1:
                threading.Thread(target=self.goto_track_when_playing, args=(track,), daemon=True).start()
            return
        self.play_requested = time.time()    # the NFS start comes late (after up to 90 s over DLNA)
        self.prepare()
        media_type = 1            # disc image: played like a disc (SACD)
        folder = OPPO_MOUNT + "/" + album["dir"].replace(os.sep, "/")
        names = self.list_folder(folder)
        if name not in names:
            log("not visible on the OPPO:", folder, "/", name, "(listed %d entries)" % len(names))
            raise RuntimeError("not_found_on_oppo")
        r = self.http("playnormalfile", {"path": folder + "/" + name, "index": names.index(name), "type": media_type,
                                         "appDeviceType": 2, "extraNetPath": NFS_SERVER, "playMode": 0}, timeout=40)
        if not r.get("success"):
            raise RuntimeError("play_failed")
        self.now = {"album": album["id"], "disc": (disc or 0) if media_type == 1 else None,
                    "startTrack": track or 1, "at": time.time()}
        self.status_at = 0
        self.wait_started(25)          # a disc image loads for about 15 s
        if media_type == 1 and track and track > 1:
            threading.Thread(target=self.goto_track_when_playing, args=(track,), daemon=True).start()

    def track_item(self, album, folder, name):
        """One file of the player's playlist, with the fields the official app sends for an NFS file."""
        play_url = folder + "/" + name
        info = audio_info(os.path.join(MUSIC_ROOT, album["dir"], name))
        cover = urllib.parse.quote(json.dumps({"type": 0, "fullName": play_url}, ensure_ascii=False))
        return playlist_item(play_url, name, info.get("album") or album["title"], info.get("artist") or album["artist"],
                             "http://%s:436/getUsbMediaCover?%s" % (self.host, cover))

    def start_playlist(self, items, index, now, pause=2.0):
        """initAndPlay items[index], then the whole list as the player's playlist (newTracks, then addTracks by 100).
        now: what plays, kept once the player has the first item (with the playlist id). pause: the official app sends
        the list 2 s later; a playlist that starts with the 0.5 s lead-in gets it at once (as in the test of
        2026-11-22: the lead-in would end first)."""
        playlist_id = str(int(time.time() * 1000))
        args = {"connectId": self.connect_id(), "msgId": self.msg_id(), "appUuid": app_uuid(), "isRandom": False,
                "playType": "initAndPlay", "playlistId": playlist_id, "index": index, "fileType": "0",
                "totalCount": len(items)}
        args.update({k: items[index][k] for k in ("playUrl", "id", "name", "album", "artist", "genre", "coverUrl",
                                                  "artistId", "albumId", "duration", "itemType", "shareUrl",
                                                  "patitionInfo", "deviceName")})
        try:
            log("initAndPlay", items[index]["name"], "->", self.http("playcontrolcommand", args, timeout=10))
        except socket.timeout:
            log("initAndPlay", items[index]["name"], "-> no answer (the official app does not wait for it)")
        self.now = dict(now, playlistId=playlist_id, at=time.time())
        self.status_at = 0
        if pause:
            time.sleep(pause)
        for start in range(0, len(items), 100):
            if start == 0:
                cmd = {"connectId": self.connect_id(), "msgId": self.msg_id(), "sceneMode": "none", "appUuid": app_uuid(),
                       "groupList": [], "command": "newTracks", "playlistId": playlist_id, "position": -1,
                       "fileType": "0", "tracks": items[:100]}
            else:
                cmd = {"connectId": self.connect_id(), "msgId": self.msg_id(), "command": "addTracks",
                       "playlistId": playlist_id, "position": start, "fileType": "0", "type": 0,
                       "tracks": items[start:start + 100]}
            code, reply = self.http_post("playlistcontrolcommand", cmd)
            log(cmd["command"], len(cmd["tracks"]), "tracks ->", code, reply)
            if code != 200:
                break
            time.sleep(0.5)
        return playlist_id

    def launch_playlist(self, items, index, now, pause=2.0, sent=None):
        """A playlist of files from start to "it plays": start_playlist, then wait_started. The first start right after
        the player woke from standby was accepted (initAndPlay and newTracks: success) and never played: the player
        stayed on the silent lead-in at 0 s, and the very next start worked (2026-11-23). So a start that is not taken
        is stopped (#STP, a short settle) and the same playlist is sent once more. Never when the start was cancelled
        meanwhile: the stop key, or another play request (both leave halted_at). Never either unless the HTTP API
        shows that the start was not taken (start_missed): wait_started also gives up when IP control does not answer.
        sent (PlayQueue.start): called with the playlist id after each start_playlist, and with None before the
        second try; when it answers False the caller's start was cancelled: nothing more is done here (False)."""
        for last in (False, True):
            since = time.time()
            playlist_id = self.start_playlist(items, index, now, pause)
            if sent and not sent(playlist_id):
                return False
            try:
                self.wait_started(self.START_TIMEOUT)
                return True
            except RuntimeError:
                if last or self.halted_at >= since or not self.start_missed(index):
                    raise
            log("start not taken: trying once more")
            if sent and not sent(None):
                return False
            try:
                self.ip("#STP")
            except OSError as ex:
                log("stop before the second try failed:", repr(ex))
            time.sleep(self.RETRY_SETTLE)
            if self.halted_at >= since:           # stopped, or something else was started, during the settle
                raise RuntimeError("not_started")

    def start_missed(self, index):
        """wait_started gave up on the playlist started at item `index`: True only when the HTTP API shows that the
        start was not taken: nothing plays, or the playlist still sits on its start item at 0 s. wait_started only
        knows "it plays" through #QPL, so it gives up as well when IP control gives no usable answer while the
        playlist plays; with no answer of the API either, or anything else playing, we cannot tell: an album that
        plays must never be stopped and sent again (the rule of PlayQueue.busy)."""
        state, kind, p = self.http_activity()
        if state is None:
            return True
        if state == "UNKNOWN" or kind != "audio" or not isinstance(p, dict):
            return False
        return p.get("cur_idx") == index + 1 and not p.get("cur_time")

    def play_audio(self, album, track):
        """Audio files (FLAC, DSF…) the way the official app plays them from a network share on recent
        firmware ("PlayAndSync"): /playcontrolcommand "initAndPlay", then the files as the player's playlist
        (/playlistcontrolcommand "newTracks", then "addTracks" by 100). Starting them with /playnormalfile instead
        froze the player. FLAC albums up to 96 kHz start with the silent lead-in (Silence): playlist [lead-in, start
        track … last track], so the OPPO is gapless from the first change; the OPPO's index is then ours + 1. An album
        with a file above 96 kHz is played as one continuous stream over DLNA instead (the OPPO pauses between 24/192
        files); DSD and other files keep the plain playlist (initAndPlay the chosen file, the list 2 s later)."""
        if not AUDIO_FILES:
            raise RuntimeError("audio_files_disabled")
        now = self.now
        if now and now.get("kind") == "audio" and now.get("album") == album["id"]:
            if now.get("mode") == "stream":
                if STREAMS.jump(track - 1):           # same album streaming: seek to the track
                    self.now = dict(self.now or now, startTrack=track, at=time.time())
                    return
            elif track in (now.get("order") or []):
                try:
                    busy = self.busy_state() in self.BUSY
                except OSError:
                    busy = False
                if busy:                          # same album playing: jump inside the player's playlist
                    self.play_index(now["playlistId"], (now.get("lead") or 0) + now["order"].index(track))
                    self.now = dict(now, startTrack=track, at=time.time())
                    return
        entries = local_stream_entries(album)
        if entries:
            try:
                session = STREAMS.start(LocalStream(album, entries), track - 1)
            except RuntimeError as ex:
                if str(ex) not in STREAM_FALLBACK:
                    raise
                log("no stream over DLNA (%s): the OPPO's own playlist instead (with its pauses between 24/192 files)" % ex)
            else:
                self.now = {"album": album["id"], "disc": None, "kind": "audio", "mode": "stream", "token": session.token,
                            "order": [e["n"] for e in entries], "startTrack": track, "at": time.time()}
                self.status_at = 0
                return
        self.prepare()
        folder = OPPO_MOUNT + "/" + album["dir"].replace(os.sep, "/")
        listed = {name for name, kind, sub in self.list_folder(folder, entries=True) if kind == 2}
        tracks = [t for t in album["tracks"] if t["file"] in listed]
        wanted = album["tracks"][track - 1]
        if wanted not in tracks:
            log("not visible on the OPPO:", folder, "/", wanted["file"],
                "(%d of %d files listed)" % (len(tracks), len(album["tracks"])))
            raise RuntimeError("not_found_on_oppo")
        index = tracks.index(wanted)
        lead = None
        if wanted["file"].lower().endswith(".flac"):
            fmt = flac_streaminfo(os.path.join(MUSIC_ROOT, album["dir"], wanted["file"]))
            lead = Silence.item(fmt, album["title"], album["artist"]) if fmt else None
        if lead:
            tracks, index = tracks[index:], 0
        items = ([lead] if lead else []) + [self.track_item(album, folder, t["file"]) for t in tracks]
        self.launch_playlist(items, index, {"album": album["id"], "disc": None, "kind": "audio", "mode": "native",
                                            "order": [t["n"] for t in tracks], "lead": 1 if lead else 0, "startTrack": track},
                             pause=0 if lead else 2)

    def previous_rebuilds(self, now):
        """"previous" on the first track of a playlist that starts with the lead-in: the tracks before it are not in
        the OPPO's playlist, so it is built again from the previous track. True when done (False: send #PRE)."""
        try:
            idx = (self.http("getmusicplayinfo", timeout=3).get("playinfo") or {}).get("cur_idx")
        except (OSError, ValueError, AttributeError):
            return False
        order = now.get("order") or []
        if not isinstance(idx, int) or not order or idx > (now.get("lead") or 0) + 1:
            return False
        if now.get("kind") == "tidal":
            return TIDAL_PLAYER.previous(now)
        album = LIB.album(now.get("album"))
        if not album or order[0] <= 1:
            return False
        log("previous: playlist built again from track", order[0] - 1)
        with Starting():
            self.play_audio(album, order[0] - 1)
        return True

    def play_index(self, playlist_id, index):
        """index: 0-based in the player's playlist (the lead-in included)."""
        r = self.http("playcontrolcommand", {"connectId": self.connect_id(), "msgId": self.msg_id(), "playType": "play",
                                             "playlistId": playlist_id, "index": index, "fileType": "0"}, timeout=10)
        log("play index", index, "->", r)
        self.status_at = 0

    def send_tracks(self, playlist_id, command, position, tracks):
        """One change of the playlist being played, as measured on 2026-11-22 (no interruption): "addTracks" inserts
        tracks at the 0-based index position; "newTracks" with the playing playlist's own id replaces the whole list
        (position -1) and keeps cur_idx, so the caller keeps every item up to the current one unchanged. True when
        the player took it."""
        cmd = {"connectId": self.connect_id(), "msgId": self.msg_id(), "appUuid": app_uuid(), "command": command,
               "playlistId": playlist_id, "fileType": "0", "position": position, "tracks": tracks}
        cmd.update({"sceneMode": "none", "groupList": []} if command == "newTracks" else {"type": 0})
        code, reply = self.http_post("playlistcontrolcommand", cmd)
        log(command, "at", position, len(tracks), "tracks ->", code, reply)
        return code == 200 and reply.get("success") is not False

    SACD_PRIORITY_OSD = 1520                     # "SACD Priority" in the player's setup menu labels
    SACD_PRIORITIES = ["mch", "stereo", "cd"]    # its options, in order: Multi-Channel, Stereo, CD Mode

    def setup_item(self, osd_id, wait=8):
        """A setting of the player's setup menu, read like the official app: /getsetupmenu makes the player
        write its menu database (announced by the SETUP_CREATE_DB_SUCCESS notification), /getsetupdbfile
        sends it (SQLite). setupInfo row: menu, sub-menu of the options, item index, current option."""
        since = time.time()
        self.http("getsetupmenu", timeout=6)
        while time.time() < since + wait:
            if any(e["at"] >= since and e["msg"].get("msg_type") == "SETUP_CREATE_DB_SUCCESS" for e in list(PUSH_EVENTS)):
                break
            time.sleep(0.3)
        data = self.http_raw("getsetupdbfile", timeout=20)
        if data[:15] != b"SQLite format 3":
            raise RuntimeError("setup_unavailable")
        path = os.path.join(DATA_DIR, "setupmenu.db")
        with open(path, "wb") as f:
            f.write(data)
        db = sqlite3.connect(path)
        try:
            row = db.execute("SELECT CUR_MENU_ID, CHILD_MENU_ID, ITEM_IDX, CHILD_ITEM_IDX FROM setupInfo "
                             "WHERE ITEM_OSD_ID = ?", (osd_id,)).fetchone()
        finally:
            db.close()
        if not row:
            raise RuntimeError("setup_unavailable")
        return {"menu": row[0], "options": row[1], "index": row[2], "value": row[3]}

    def sacd_priority(self, fresh=False):
        """Which area of a SACD the player plays: "mch" (multichannel), "stereo" or "cd" (the CD layer)."""
        if fresh or not self.sacd or time.time() - self.sacd_at > 600:
            self.sacd, self.sacd_at = self.setup_item(self.SACD_PRIORITY_OSD), time.time()
        v = self.sacd["value"]
        return self.SACD_PRIORITIES[v] if 0 <= v < len(self.SACD_PRIORITIES) else None

    def set_sacd_priority(self, name):
        """Change the setting like the official app (/setupsync: options sub-menu, parent menu and item,
        option index). The player applies it when a disc starts: a disc image playing is restarted at the
        same track."""
        if name not in self.SACD_PRIORITIES:
            raise ValueError("bad_priority")
        if not self.sacd:
            self.sacd_priority()
        item, value = self.sacd, self.SACD_PRIORITIES.index(name)
        r = self.http("setupsync", {"menu_id": item["options"], "parent_index": item["index"], "parent_id": item["menu"],
                                    "value": value, "connectId": self.connect_id()}, timeout=10)
        if not r.get("success"):
            raise RuntimeError("setup_failed")
        self.sacd = dict(item, value=value)
        log("SACD priority:", name)
        now = self.now
        if now and now.get("disc") is not None:
            album = LIB.album(now["album"])
            st = self.get_status()
            if album and st.get("state") in self.BUSY:
                self.play(album, now["disc"], st.get("track") or None, restart=True)
                return True
        return False

    def key(self, name):
        commands = {"play": "#PLA", "pause": "#PAU", "next": "#NXT", "prev": "#PRE", "stop": "#STP",
                    # repeat modes (#SRP): one track, whole disc, off, shuffle, random
                    "repeat_one": "#SRP TT", "repeat_all": "#SRP ALL", "repeat_off": "#SRP OFF",
                    "shuffle": "#SRP SHF", "random": "#SRP RND"}
        if name == "toggle":
            name = "pause" if (self.get_status().get("state") == "PLAY") else "play"
        if name in REMOTE_KEYS:                   # remote control key, by its IP control code ("NUP", "SEL"…)
            return self.remote_key(name)
        if name not in commands:
            raise ValueError("unknown_key")
        now = self.now
        if name == "stop":
            self.halted_at = time.time()          # a playlist start still waiting to play is not sent again
        if now and now.get("kind") == "queue" and name in ("pause", "next", "prev", "stop"):
            QUEUE.touched()                       # no early jump of the play queue across this key
        if now and now.get("kind") == "queue" and now.get("mode") == "stream" and name in ("next", "prev"):
            reply = "OK" if QUEUE.stream_key(name) else "ER"    # the item after or before in the list as it is now
            self.status_at = 0
            return reply
        if now and now.get("mode") == "stream" and name in ("play", "pause", "next", "prev", "stop"):
            reply = STREAMS.key(name)             # our continuous stream: the DLNA renderer
            if name == "stop":
                TIDAL_PLAYER.stop()
                self.now = None
            self.status_at = 0
            return reply
        if now and now.get("kind") == "queue" and name in ("next", "prev") and QUEUE.key(name):
            self.status_at = 0                    # the play queue sent its own jump (a changed next item, the first item)
            return "OK"
        if name == "prev" and now and now.get("lead") and self.previous_rebuilds(now):
            self.status_at = 0
            return "OK"
        reply = self.ip(commands[name])
        if name == "stop":
            self.stop_starting()
            self.now = None
        self.status_at = 0
        return reply

    @staticmethod
    def stop_starting():
        """STOP while no stream of ours is in OPPO.now: a stream start may be under way (OPPO.now is only set once it
        plays, and the start's own stop of what played has cleared it). STREAMS.stop supersedes it at any step (the token
        before the stream is sent, the generation after) and stops the renderer once our stream is loaded; IP control
        STOP does not stop a DLNA file. The same goes for a play queue starting from idle (PlayQueue.cancel_start)."""
        TIDAL_PLAYER.stop()
        QUEUE.release(OPPO.now)
        QUEUE.cancel_start()
        if STREAMS.starting is not None or STREAMS.current is not None:
            STREAMS.stop()

    pure = None                                  # Pure Audio as the last #PUR answered (no query exists): None unknown

    def set_pure(self, on):
        """Pure Audio (video and front display off) on or off. IP control only toggles it (#PUR), and its answer says
        the state reached ("OK ON" / "OK OFF"): a second toggle when the first one went the wrong way."""
        if self.pure is not None and self.pure == bool(on):
            return self.pure
        # The player refuses a toggle that comes too soon after the last one ("ER OVERTIME", nothing changed): it is
        # sent again a moment later; so is the second toggle (measured 2026-11-30).
        for _ in range(6):
            reply = self.ip("#PUR", timeout=4) or ""
            if "OVERTIME" in reply:
                time.sleep(1.5)
                continue
            m = re.search(r"OK\s+(ON|OFF)", reply)
            if not m:
                self.pure = None
                log("Pure Audio: no answer to #PUR (%r)" % reply)
                raise RuntimeError("pure_failed")
            self.pure = m.group(1) == "ON"
            if self.pure == bool(on):
                break
            time.sleep(1.5)
        else:
            raise RuntimeError("pure_failed")
        log("Pure Audio:", "on" if self.pure else "off")
        return self.pure

    def remote_key(self, code):
        """A key of the OPPO remote: IP control "#CODE"; if refused, /sendremotekey like the official app.
        Power on (POW, PON) also wakes the HTTP interface. Our continuous stream takes the transport keys itself
        (IP control does not drive a DLNA file), "previous" keeps the lead-in rules, and next / previous of the play
        queue go through its own rules (PlayQueue.key)."""
        now = self.now
        transport = {"PLA": "play", "PAU": "pause", "NXT": "next", "PRE": "prev", "STP": "stop"}
        if now and code in transport and (now.get("mode") == "stream" or (code == "PRE" and now.get("lead"))
                                          or (now.get("kind") == "queue" and code in ("NXT", "PRE"))):
            return self.key(transport[code])
        if code in ("POW", "PON"):
            self.notify_login()
        if code == "STP":
            self.halted_at = time.time()
        if now and now.get("kind") == "queue" and code in ("PAU", "STP"):
            QUEUE.touched()                       # as in key(); NXT and PRE of the play queue went through it above
        try:
            reply = self.ip("#" + code) or ""
            if code == "PUR":
                m = re.search(r"OK\s+(ON|OFF)", reply)
                if m:
                    self.pure = m.group(1) == "ON"
        except OSError:
            reply = ""
        if not reply.startswith("OK"):
            try:
                r = self.http("sendremotekey", {"key": code}, timeout=5)
                reply = "OK" if r.get("success") else (reply or "ER")
            except OSError:
                pass
        if code == "STP":
            self.stop_starting()
            self.now = None
        self.status_at = 0
        return reply

    def seek(self, seconds):
        """Go to a position in the current track, like the official app's seek bar (/setplaytime, h/m/s).
        If the player refuses it, IP control "#SRH C h:mm:ss" (time in the current chapter or track)."""
        seconds = max(0, int(seconds))
        now = self.now
        if now and now.get("mode") == "stream":
            STREAMS.seek_in_track(seconds)
            self.status_at = 0
            return
        if now and now.get("kind") == "queue":
            QUEUE.touched()                       # no early jump of the play queue on the position before this seek
        h, m, s = seconds // 3600, seconds // 60 % 60, seconds % 60
        try:
            ok = bool(self.http("setplaytime", {"h": h, "m": m, "s": s}, timeout=6).get("success"))
        except OSError:
            ok = False
        if not ok:
            reply = self.ip("#SRH C %d:%02d:%02d" % (h, m, s), timeout=6) or ""
            if not reply.startswith("OK"):
                raise RuntimeError("seek_failed")
        self.status_at = 0

    def audio_status(self, st, now, p=None):
        """Track, times and title of an audio playlist we started (local files or the Tidal cache), from
        /getmusicplayinfo: cur_idx is 1-based, and the silent lead-in, when the playlist starts with it, is 1."""
        if p is None:
            try:
                p = self.http("getmusicplayinfo", timeout=3).get("playinfo") or {}
            except (OSError, ValueError):
                return
        order, idx, lead = now.get("order") or [], p.get("cur_idx"), now.get("lead") or 0
        QUEUE.follow(now, p)                      # the play queue's picture of this playlist, when it has one
        cur, total, title, k = p.get("cur_time"), p.get("total_time"), (p.get("id3info") or {}).get("title"), None
        if isinstance(idx, int) and 0 < idx <= len(order) + lead:
            k = order[max(0, idx - 1 - lead)]
            if idx <= lead:                       # the lead-in: its start track comes next
                cur, total, title = 0, None, None
        elif order:
            # no cur_idx (an answer during a track change): #QTK n/total is the player's own index, the lead-in included
            n = st.get("track")
            if isinstance(n, int) and 0 < n and st.get("tracks") == len(order) + lead:
                k = order[max(0, n - 1 - lead)]
            elif lead or now.get("kind") == "tidal":
                st["track"] = st["tracks"] = None     # not our playlist's numbering: nothing rather than a wrong track
        if isinstance(cur, int):
            st["elapsed"] = cur
            st["remaining"] = max(0, total - cur) if isinstance(total, int) and total else None
        if now.get("kind") == "tidal":
            if k is not None:
                TIDAL_PLAYER.describe(st, now, k)
            return
        album = LIB.album(now["album"])
        if k is not None:
            st["track"], st["tracks"] = k, (len(album["tracks"]) if album and lead else len(order))
        if album and st["track"] and st["track"] <= len(album["tracks"]):
            st["signal"] = file_signal(os.path.join(MUSIC_ROOT, album["dir"], album["tracks"][st["track"] - 1]["file"]))
        renamed = (Edits.get(album["id"]).get("tracks") or {}).get("f:%d" % st["track"]) if album and st["track"] else None
        if renamed:
            title = renamed
        if not title and album and st["track"] and st["track"] <= len(album["tracks"]):
            title = album["tracks"][st["track"] - 1]["title"]
        st["title"] = title or os.path.splitext(os.path.basename(p.get("file_path") or ""))[0] or None

    def stream_status(self, st, now):
        """Track and times of our continuous stream, from the DLNA renderer's position. While it gives none (a stream sent,
        a seek), what the last status said of the same album, never the renderer's own numbers (the position in the
        whole stream)."""
        where = STREAMS.where()
        if not where:
            prev = self.status or {}
            same = (prev.get("now") or {}).get("album") == now.get("album") and (prev.get("now") or {}).get("kind") == now.get("kind")
            for k in ("track", "tracks", "title", "signal", "elapsed", "remaining"):
                st[k] = prev.get(k) if same else None
            return
        pos, elapsed, length = where
        st["elapsed"], st["remaining"] = int(elapsed), max(0, int(round(length - elapsed)))
        if now.get("kind") == "tidal":
            TIDAL_PLAYER.describe(st, now, pos)
            return
        album = LIB.album(now["album"])
        if not album or not 0 <= pos < len(album["tracks"]):
            return
        t = album["tracks"][pos]
        st["track"], st["tracks"] = t["n"], len(album["tracks"])
        path = os.path.join(MUSIC_ROOT, album["dir"], t["file"])
        st["signal"] = file_signal(path)
        st["title"] = ((Edits.get(album["id"]).get("tracks") or {}).get("f:%d" % t["n"]) or audio_info(path).get("title")
                       or t["title"])

    def playing_info(self):
        """Title / album / artist of what plays when it was not started from this page (disc, or the
        OPPO's own menus), from the HTTP API like the official app. Cached a few seconds."""
        if time.time() - self.info_at < 5:
            return self.info
        info = None
        try:
            g = self.http("getglobalinfo", timeout=3)
            kind = g.get("cur_media_type")
            if g.get("is_disc_playing") and kind in (6, 7, 8, 9):
                endpoint = {6: "getcddadiscinfo", 7: "getsacddiscinfo", 8: "gethdcddiscinfo", 9: "getdtscddiscinfo"}[kind]
                r = self.http(endpoint, timeout=3)
                d, t = r.get("discInfo") or {}, r.get("trackInfo") or {}
                info = {"title": t.get("trackTitle") or d.get("trackTitle"), "album": d.get("discTitle") or t.get("trackAlbum"),
                        "artist": d.get("discArtist") or t.get("trackPerformer"), "kind": t.get("trackType")}
            elif g.get("is_audio_playing"):
                p = self.http("getmusicplayinfo", timeout=3).get("playinfo") or {}
                id3 = p.get("id3info") or {}
                name = os.path.splitext(os.path.basename(p.get("file_path") or ""))[0]
                info = {"title": id3.get("title") or name or None, "album": id3.get("album"), "artist": id3.get("artist"),
                        "kind": None}
        except (OSError, ValueError, AttributeError):
            info = None
        self.info, self.info_at = info, time.time()
        return info

    def get_status(self):
        """Shared, at most every 1.5 s: transport state, track x/y and times, from IP control. source: the input the
        player is on ({"id", "name"}; None in standby, when it is not reachable or does not say). On another input
        than its own, state is "INPUT" and now is None: what #QPL answers there (PLAY on the digital inputs) is not a
        playback of ours."""
        with self.status_lock:
            if time.time() - self.status_at < 1.5:
                return self.status
            before = self.now
            st = {"reachable": False, "state": None, "track": None, "tracks": None, "elapsed": None,
                  "remaining": None, "title": None, "repeat": None, "signal": None, "now": before, "source": None}
            try:
                # In standby the OPPO answers none of these queries, and an oppo-multiplexer waits 10 s for
                # each one, holding up the other controllers (the remote's "power on" failed behind them).
                # It does answer #QPW at once, also in standby; its HTTP port may stay open then.
                if not self.port_open():
                    self.forget_source()
                    # On but with its HTTP interface closed (it restarted and no control app announced itself since):
                    # #QPW, at most every 30 s (a player without power leaves it unanswered, holding a multiplexer),
                    # and if it is on, the login notice that opens port 436.
                    if time.time() - getattr(self, "login_asked_at", 0) > 30:
                        self.login_asked_at = time.time()
                        if (self.ip("#QPW", timeout=3) or "").endswith("ON"):
                            log("the OPPO is on with its HTTP interface closed: announcing ourselves (it opens port 436)")
                            self.notify_login()
                    raise OSError("player off, HTTP port closed")
                # Standby is reported as before (not reachable), so that the page does not show the
                # last album as playing.
                power = self.ip("#QPW", timeout=3)
                if not (power or "").endswith("ON"):
                    if power is not None:
                        self.forget_source()                  # standby: asked again as soon as the player is back
                    raise OSError("player off or not answering (#QPW: %s)" % power)
                # The input (#QIS) comes right after #QPL on the same connection, and nothing more is asked on
                # another input than the player's own (on_input): the track and the times are not used then, and
                # whether the player answers these queries there is not known (it ignored #QHS during music, which
                # held an oppo-multiplexer 10 s per query). A player that does not answer #QIS is asked the rest on a
                # second connection, and is then left alone for a while (keep_source).
                asked = bool(self._source) or time.time() >= self.source_until
                rest = ("#QTK", "#QCE", "#QCR", "#QRP")
                replies = self.ip("#QPL", *((("#QIS",) if asked else ()) + rest), timeout=3, until=self.on_input)
                state, qis, (tk, ce, cr, rp) = replies[0], replies[1] if asked else None, replies[-4:]
                st["reachable"] = state is not None
                source = None
                if asked and state is not None:
                    source = self.keep_source(qis)
                    if qis is None:
                        tk, ce, cr, rp = self.ip(*rest, timeout=3)
                    elif source and source["id"]:
                        tk = ce = cr = rp = None
                st["source"] = source
                state = (state or "").replace("OK ", "", 1)
                playinfo, confirmed_idle = None, False
                if state and source and source["id"]:
                    # Another input than the player's own: nothing of ours plays, whatever #QPL answers (PLAY on the
                    # digital inputs, HOME MENU on the HDMI ones). What we had started before the switch is over; not
                    # what was started a moment ago: a start whose "#SIS 0" was refused goes on, and the player goes
                    # back to its own input by itself once it plays.
                    state = self.INPUT
                    self.idle_since = None
                    if before and time.time() - (before.get("at") or 0) > self.SOURCE_GRACE:
                        self.left_player(before, source)
                if state in self.IDLE:
                    # IP control may be wrong (screen saver, after next / previous, a disc image starting)
                    real, kind, playinfo = self.http_activity(tk)
                    if real == "UNKNOWN":         # keep what was shown before this unanswered check
                        previous = (self.status or {}).get("state")
                        real = previous if previous in ("PLAY", "PAUSE") else None
                    elif kind == "disc":
                        real = self.disc_state(ce)
                    elif real is None:
                        confirmed_idle = True
                    if real:
                        state = real
                now = self.now
                if now and now.get("mode") == "stream" and state in self.IDLE + ("PLAY", "PAUSE"):
                    real = STREAMS.transport()    # our WAV over DLNA: the renderer knows
                    if real in ("PLAY", "PAUSE"):
                        state, confirmed_idle = real, False
                    elif real is None and state in self.IDLE:
                        confirmed_idle = True
                st["state"] = state or None
                if state in ("PLAY", "PAUSE", "FFWD", "FREV", "SFWD", "SREV", "STEP"):
                    self.idle_since = None
                    m = re.search(r"(\d+)/(\d+)", tk or "")
                    if m:
                        st["track"], st["tracks"] = int(m.group(1)), int(m.group(2)) or None
                    # On a SACD, #QCE / #QCR are the current track's elapsed / remaining time (#QEL / #QRE: whole disc).
                    st["elapsed"], st["remaining"] = hms(ce), hms(cr)
                    # "#QRP": "OK 00 Off", "01 Repeat One", "02 Repeat Chapter", "03 Repeat All", "04 Repeat Title",
                    # "05 Shuffle", "06 Random"
                    m = re.search(r"OK (\d\d)", rp or "")
                    if m:
                        st["repeat"] = {0: "off", 1: "one", 2: "one", 3: "all", 4: "one", 5: "shuffle",
                                        6: "random"}.get(int(m.group(1)))
                    now = self.now
                    album = LIB.album(now["album"]) if now and now.get("disc") is not None else None
                    if album and st["track"]:
                        tracks = disc_tracks(album, now["disc"])
                        if 0 < st["track"] <= len(tracks):
                            st["title"] = tracks[st["track"] - 1]["title"]
                    if album:
                        # SACD: what the player decodes ("DSD 5.1", "DSD 2.0": the area depends on its
                        # SACD Priority setting). Answered at once while a disc plays.
                        qat = (self.ip("#QAT", timeout=3) or "").replace("OK", "", 1).strip()
                        if qat and not qat.startswith("ER"):
                            st["signal"] = re.sub(r"\s*\d+/\d+\s*", " ", qat).strip()
                    if now and now.get("kind") == "queue":
                        QUEUE.status(st, now, playinfo)    # its own streams too (stage B)
                    elif now and now.get("mode") == "stream":
                        self.stream_status(st, now)
                    elif now and now.get("kind") in ("audio", "tidal"):
                        self.audio_status(st, now, playinfo)
                    elif not now:
                        st["info"] = self.playing_info()
                elif state in ("STOP", "FULL STOP", "HOME MENU", "MEDIA CENTER", "NO DISC", "SCREEN SAVER", "CLOSE", "OFF"):
                    # Forget the album only once the HTTP API has said for 10 s that nothing plays (IP control
                    # alone is not trusted any more), and not while a disc image loads (~15 s)
                    if confirmed_idle or state == "OFF":
                        self.idle_since = self.idle_since or time.time()
                    else:
                        self.idle_since = None
                    if self.now and time.time() - self.now.get("at", 0) > 40 and self.idle_since \
                            and time.time() - self.idle_since >= 10:
                        if self.now.get("kind") == "tidal":
                            TIDAL_PLAYER.release(self.now)   # stopped on the player: that queue stops caching (not
                                                             # a new one starting meanwhile)
                        elif self.now.get("kind") == "queue":
                            QUEUE.release(self.now)
                        self.now = None
            except OSError:
                pass
            st["now"] = QUEUE.present(self.now)   # a play queue shows its current item as the album or Tidal queue it is from
            if st["state"] == self.INPUT:
                st["now"] = None                  # also when a start set OPPO.now during this look at the player
            st["denon"] = DENON.view() if DENON else None
            st["volume"] = volume_view()
            st["pure"] = self.pure if st.get("reachable") else None
            st["chain"] = signal_chain(st) if st.get("state") in ("PLAY", "PAUSE") else None
            st["alert"] = SOUND_WATCH.update(st) if VIDINFO_PORT else None
            if st["now"] and st["now"].get("kind") == "tidal":
                st["album"] = TIDAL_PLAYER.status_album(st["now"], st)
            else:
                album = LIB.album(st["now"]["album"]) if st["now"] else None
                st["album"] = {"id": album["id"], "title": album["title"], "artist": album["artist"],
                               "cover": bool(album["cover"])} if album else None
            self.status, self.status_at = st, time.time()
            return st


def parse_file_list(data):
    return [name for name, kind, sub in parse_file_entries(data)]


def parse_file_entries(data):
    """getfilelist answer: "FLAG", then per entry: name (uint32 LE length + UTF-8), kind (1 folder, 2 file),
    sub-type (file: 0 audio, 1 video/disc image, 2 picture; folder: 5), then for audio files two more strings
    (artist, album). It ends with two uint32 counters. Returns [(name, kind, sub-type)]."""
    names, p = [], 4 if data[:4] == b"FLAG" else 0

    def text():
        nonlocal p
        n = int.from_bytes(data[p:p + 4], "little")
        value = data[p + 4:p + 4 + n].decode("utf-8", "replace")
        p += 4 + n
        return value

    while p + 12 <= len(data):
        n = int.from_bytes(data[p:p + 4], "little")
        if n <= 0 or n > 1024 or p + 12 + n > len(data):
            break
        name = text()
        kind, sub = int.from_bytes(data[p:p + 4], "little"), int.from_bytes(data[p + 4:p + 8], "little")
        p += 8
        names.append((name, kind, sub))
        if kind == 2 and sub == 0:
            text()
            text()
        elif kind not in (1, 2) or (kind == 2 and sub not in (1, 2)):
            break  # unknown layout: stop rather than misread
    return names


def hms(reply):
    m = re.search(r"(\d+):(\d+):(\d+)", reply or "")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) if m else None


def local_ip(peer):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((peer, 9))
            return s.getsockname()[0]
    except OSError:
        return "0.0.0.0"


if not APP_ADDRESS and SETTINGS["pi_host"]:
    # the Pi without an NFS share nor an address set: the one this service reaches the Pi from (right with the host's
    # network; a bridged container needs the address set)
    APP_ADDRESS = local_ip(SETTINGS["pi_host"].rpartition(":")[0] or SETTINGS["pi_host"])
    if not ENV("DLNA_BASE", ""):
        DLNA_BASE = "http://%s:%d" % (APP_ADDRESS, PORT)


OPPO = Oppo(OPPO_HOST)


# -------------------------------------------------------------------- silent lead-in and continuous streams

NATIVE_MAX_RATE = 96000          # above, files play as one continuous stream (the OPPO pauses between 24/192 files)


def playlist_item(play_url, name, album, artist, cover_url=""):
    """One item of the OPPO's playlist with the fields the official app sends: a file of the NFS share (path under the
    mount point) or a link (http://…)."""
    nfs = play_url.startswith(OPPO_MOUNT + "/")
    return {"playUrl": play_url, "appUuid": app_uuid(),
            "id": play_url.replace(OPPO_MOUNT, NFS_SERVER + "/" + NFS_EXPORT, 1) if nfs else play_url,
            "name": name, "album": album or "", "artist": artist or "", "genre": "Unknown genre", "coverUrl": cover_url or "",
            "index": 0, "artistId": 0, "albumId": 0, "duration": 0, "itemType": "23", "shareUrl": "",
            "mediaType": 0, "canPlay": True, "patitionInfo": "", "deviceName": "", "isMQA": False}


class Silence:
    """Silent FLAC files of 0.5 s served at /silence/<rate>-<bits>-<channels>.flac: the first item of the OPPO playlists
    of files (Tidal cache, local albums up to 96 kHz). The OPPO prepares the next file only once a playlist has changed
    track (measured 2026-11-22): after this lead-in it is gapless from the first real change. A link is fine for it
    (the tracks themselves must be files). Made once per format by ffmpeg, kept in DATA_DIR/silence."""
    SECONDS = 0.5
    DIR = os.path.join(DATA_DIR, "silence")
    NAME_RE = re.compile(r"^(32000|44100|48000|88200|96000)-(16|24)-([1-8])\.flac$")
    LAYOUTS = {1: "mono", 2: "stereo", 3: "3.0", 4: "quad", 5: "5.0", 6: "5.1", 7: "6.1", 8: "7.1"}
    lock = threading.Lock()

    @classmethod
    def name(cls, fmt):
        """File name for a first track of this format ({rate, bits, channels}), None when there is none."""
        name = "%d-%d-%d.flac" % (fmt.get("rate") or 0, 16 if (fmt.get("bits") or 16) <= 16 else 24, fmt.get("channels") or 2)
        return name if cls.NAME_RE.match(name) else None

    @classmethod
    def path(cls, name):
        """The file, made when missing; None for an unknown name or without ffmpeg."""
        m = cls.NAME_RE.match(name or "")
        if not m:
            return None
        path = os.path.join(cls.DIR, name)
        with cls.lock:
            if os.path.isfile(path):
                return path
            if not DR.ensure_ffmpeg():
                return None
            rate, bits, channels = int(m.group(1)), int(m.group(2)), int(m.group(3))
            part = path + ".part"
            try:
                os.makedirs(cls.DIR, exist_ok=True)
                subprocess.run([DR.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                                "-i", "anullsrc=r=%d:cl=%s" % (rate, cls.LAYOUTS[channels]), "-t", str(cls.SECONDS), "-c:a", "flac"]
                               + (["-sample_fmt", "s16"] if bits == 16 else ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"])
                               + ["-f", "flac", part], check=True, capture_output=True, timeout=60)
                os.replace(part, path)
            except (OSError, subprocess.SubprocessError) as ex:
                log("cannot make the silent lead-in", name, repr(ex))
                return None
            return path

    @classmethod
    def item(cls, fmt, album, artist):
        """The lead-in's playlist item for a first track of this format; None: no lead-in."""
        name = cls.name(fmt)
        if not name or not cls.path(name):
            return None
        return playlist_item(DLNA_BASE + "/silence/" + name, "silence", album, artist)


def local_stream_entries(album):
    """A local album played as continuous streams over DLNA: its tracks as stream entries, FLAC (decoded to PCM, exact
    lengths from STREAMINFO) and DSF (their DSD joined byte for byte). STREAM_ALL off: only an album of FLAC files with
    one above 96 kHz. None: the OPPO's own playlist (another kind of file, a header that cannot be read)."""
    entries, high = [], False
    for i, t in enumerate(album["tracks"]):
        path = os.path.join(MUSIC_ROOT, album["dir"], t["file"])
        name = t["file"].lower()
        si = (flac_streaminfo(path) if name.endswith(".flac") else
              dsf_streaminfo(path) if name.endswith(".dsf") and STREAM_ALL else None)
        if not si or not si["samples"]:
            return None
        high |= si["rate"] > NATIVE_MAX_RATE and not si.get("dsd")
        entries.append(dict(si, pos=i, n=t["n"], path=path))
    return entries if high or STREAM_ALL else None


class LocalStream:
    """A local album as the source of a continuous stream (positions: indexes of its tracks)."""
    def __init__(self, album, entries):
        self.entries, self.count = entries, len(entries)
        self.title, self.artist, self.album = album["title"], album["artist"], album["title"]
        self.cover = DLNA_BASE + "/api/cover/%s?s=600" % album["id"] if album.get("cover") else ""

    def entry(self, pos, wait=False):
        return self.entries[pos] if 0 <= pos < self.count else None

    def path(self, pos, timeout):
        return self.entries[pos]["path"]


WAV_SUBTYPE_PCM = bytes.fromhex("0100000000001000800000aa00389b71")
WAV_MASKS = {1: 0x4, 2: 0x3, 3: 0x7, 4: 0x33, 5: 0x37, 6: 0x3F, 7: 0x70F, 8: 0x63F}


def wav_header(rate, channels, bits, samples):
    """RIFF/WAVE header, WAVE_FORMAT_EXTENSIBLE (what the OPPO's renderer played in the test of 2026-11-22)."""
    block = channels * bits // 8
    data = samples * block
    fmt = struct.pack("<HHIIHHHHI16s", 0xFFFE, channels, rate, rate * block, block, bits, 22, bits,
                      WAV_MASKS.get(channels, 0), WAV_SUBTYPE_PCM)
    riff = 4 + 8 + len(fmt) + 8 + data
    return (b"RIFF" + struct.pack("<I", min(riff, 0xFFFFFFFF)) + b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
            + b"data" + struct.pack("<I", min(data, 0xFFFFFFFF)))


class Session:
    """What StreamSession (PCM in a WAV) and DsdSession (DSD in a DSF) share: the entries of one stream (tracks, or a
    part of a track longer than a stream: offset, its first sample in the track), each with its source position, its
    length in the stream, the whole track's length, a late flag and, for DSF, where the file's data starts; starts: where
    each entry starts in the stream. The lists change while the stream plays, always under cond, and the readers (HTTP
    ranges, resolve) take an entry's values under cond (entry_at):
    - resolve() gives a late entry its exact length (Tidal: the manifests are asked while the stream plays; see
      StreamSession);
    - cut(i) ends the stream before entry i (another format, no room left, the play queue changed);
    - extend() appends entries of the stream's format, remap() gives the entries a newer source: an open stream (the play
      queue's, declared with SLACK s of room past its content) takes the tracks added to the queue while it plays,
      gapless, as long as no reader has gone where they go (reach: the last entry a reader started; silence_from: the
      first sample served as silence past the real end).
    The header keeps the length declared at the start (declared), never shorter than the content: past the real end
    comes silence, and the player moves on at the real end (StreamPlayer.watch)."""
    WAIT = 90
    SLACK = 7200            # s of room past the content of an open stream (the WAV's 32-bit sizes may allow less)
    LISTS = ("positions", "samples", "offsets", "totals", "late", "datas")

    def setup(self, source, entries):
        self.token = uuid.uuid4().hex
        self.source, self.cond = source, threading.Condition()
        for name in self.LISTS:
            setattr(self, name, [])
        self.take(entries)
        self.restart()
        self.epoch, self.reach, self.silence_from = 0, -1, None
        self.missing, self.waited = set(), set()
        self.loaded = None                          # when it was sent to the renderer (StreamPlayer.load)
        self.edited = None                          # cut after a reader had gone past (see StreamPlayer.watch)
        self.alive, self.resolver = None, None
        self.requests = 0                           # HTTP requests of the renderer (the first ones are logged)
        self.served, self.served_at = 0, 0.0        # bytes sent to the renderer, and when last (see flowing)
        self.flow_noted = False
        self.end = self.positions[-1] + 1           # the track after the last one ("next")
        cut = self.offsets[-1] + self.samples[-1]
        self.follow = (self.positions[-1], cut) if cut < self.totals[-1] else (self.end, 0)   # where the next stream starts

    def take(self, entries):
        """Appends entries to the lists (their lengths in whole grains: DSD in bytes of 8 samples)."""
        g = self.GRAIN
        for e in entries:
            self.positions.append(e["pos"])
            self.samples.append(int(e["samples"]) // g * g)
            self.offsets.append(int(e.get("offset") or 0) // g * g)
            self.totals.append(int(e.get("total") or e["samples"]))
            self.late.append(bool(e.get("late")))
            self.datas.append(int(e.get("data") or 0))

    def restart(self):
        """starts and resolved (the entries before it have their exact lengths) from the lists."""
        starts = [0]
        for n in self.samples:
            starts.append(starts[-1] + n)
        self.starts = starts
        self.resolved = next((i for i, late in enumerate(self.late) if late), len(self.late))

    def pending(self):
        return sum(self.late)

    def flowing(self):
        """The renderer reads the stream's sound (over 1 MB sent, the last bytes less than 3 s ago): it plays it, whatever
        its transport state says. On 2026-11-24, after the receiver on HDMI 2 was switched on, the renderer played a
        stream (the audio driver's "Real Play Notify" 2.4 s after the start) but never reported PLAYING: the start
        took it for failed after 20 s and replaced it by the OPPO's own playlist (33 s in all)."""
        return self.served > 1_000_000 and time.time() - self.served_at < 3

    def length(self):
        """The stream's length in seconds as known now (the real one once every length is exact)."""
        return self.starts[-1] / self.rate

    def tail(self):
        """The real end is known and silence follows it (lengths learned while it played, a cut, an open stream)."""
        return self.resolved >= len(self.samples) and self.starts[-1] < self.declared

    def past_end(self, seconds):
        """The renderer at seconds plays the silence after the real end."""
        return self.tail() and seconds >= self.length() + 1

    def start_of(self, i):
        return self.starts[i] / self.rate

    def length_of(self, i):
        return self.samples[i] / self.rate

    def index_at(self, seconds):
        i = bisect.bisect_right(self.starts, int(seconds * self.rate)) - 1
        return max(0, min(i, len(self.samples) - 1))

    def exact_upto(self, i, timeout=None):
        """Waits until entries 0..i have their exact lengths; False when not in time."""
        with self.cond:
            return self.cond.wait_for(lambda: self.resolved > i or i >= len(self.samples), timeout or self.WAIT)

    def cut(self, i):
        """The stream ends before entry i (under cond): the next stream starts there."""
        self.end = self.positions[i]
        self.follow = (self.end, 0)
        for name in self.LISTS:
            del getattr(self, name)[i:]
        self.restart()
        self.cond.notify_all()

    def remap(self, source, positions):
        """The entries are read from source from here, at these positions (under cond)."""
        self.source, self.positions = source, list(positions)
        self.end = self.positions[-1] + 1
        cut = self.offsets[-1] + self.samples[-1]
        self.follow = (self.positions[-1], cut) if cut < self.totals[-1] else (self.end, 0)
        self.epoch += 1
        self.cond.notify_all()

    def extend(self, entries):
        """Appends entries of the stream's format, after its last one (under cond; see the class)."""
        self.take(entries)
        self.restart()
        self.end = self.positions[-1] + 1
        self.follow = (self.end, 0)
        self.epoch += 1
        self.ensure_resolver()
        self.cond.notify_all()

    def entry_at(self, sample):
        """(i, position, source, start, stop, offset, data) of the entry holding sample, once the lengths before it are
        exact; None past the real end (silence). Notes reach and silence_from."""
        with self.cond:
            deadline = time.time() + self.WAIT
            while True:
                i = bisect.bisect_right(self.starts, sample) - 1
                if i < self.resolved:
                    self.reach = max(self.reach, i)
                    return (i, self.positions[i], self.source, self.starts[i], self.starts[i + 1], self.offsets[i],
                            self.datas[i])
                if self.resolved >= len(self.samples):
                    self.silence_from = sample if self.silence_from is None else min(self.silence_from, sample)
                    return None
                left = deadline - time.time()
                if left <= 0:
                    log("stream: exact lengths not known in time: the stream ends at track %d"
                        % (self.positions[self.resolved] + 1))
                    self.cut(self.resolved)
                    continue
                self.cond.wait(min(left, 1.0))

    def ensure_resolver(self):
        """Under cond: the resolver thread runs while late entries are pending (started again when extend adds some)."""
        if self.alive and self.resolver is None and self.resolved < len(self.samples):
            self.resolver = threading.Thread(target=self.resolve, daemon=True)
            self.resolver.start()

    def resolve(self):
        """Asks for the exact lengths of the late entries, in order, while the stream is wanted (alive()). A failure ends
        the stream where the lengths are known."""
        while True:
            with self.cond:
                i = self.resolved
                if i >= len(self.samples):
                    self.resolver = None
                    return
                pos, src, epoch = self.positions[i], self.source, self.epoch
            if not self.alive():
                with self.cond:
                    self.resolver = None
                return
            try:
                e = src.exact(pos)
            except Exception as ex:
                with self.cond:
                    if epoch == self.epoch and i == self.resolved and i < len(self.samples):
                        log("stream: track %d: no exact length (%r): the stream ends before it" % (pos + 1, ex))
                        self.cut(i)
                    self.resolver = None
                return
            with self.cond:
                if epoch != self.epoch or i != self.resolved or i >= len(self.samples):
                    continue                        # remapped, extended or cut meanwhile: asked again
                self.settle(i, e)

    def settle(self, i, e):
        """Late entry i gets its exact entry e (under cond): its exact length; None (refused): left out; another format,
        or no room for it in the declared length: the stream ends before it."""
        pos = self.positions[i]
        if not e:
            for name in self.LISTS:
                del getattr(self, name)[i]
            log("stream: track %d left out (refused)" % (pos + 1))
        elif (bool(e.get("dsd")) != (self.GRAIN == 8) or int(e["rate"]) != self.rate
              or int(e.get("channels") or 2) != self.channels or (e.get("bits") or 16) > self.bits):
            log("stream: track %d is %s/%g: the stream ends before it" % (pos + 1, e.get("bits"), e["rate"] / 1000))
            self.cut(i)
            return
        else:
            self.samples[i] = int(e["samples"]) // self.GRAIN * self.GRAIN
            self.totals[i] = int(e["samples"])
            self.late[i] = False
            self.restart()
            if self.starts[-1] > self.declared:
                j = bisect.bisect_left(self.starts, self.declared + 1) - 1     # the first entry ending past it
                log("stream: track %d does not fit in the declared length: the stream ends before it"
                    % (self.positions[j] + 1))
                self.cut(j)
                return
        self.restart()
        self.cond.notify_all()


class StreamSession(Session):
    """One continuous WAV of consecutive tracks of one format, served at /stream/<token>.wav (see Session). A byte range
    restarts the decoder at its sample (ffmpeg -ss is sample-exact on FLAC); each track gives exactly its sample count,
    padded with silence when its file ends early or never comes (a Tidal track still downloading is waited for WAIT
    seconds).
    Late entries (Tidal, since 0.13.1): a track whose exact length needs a manifest is given its catalogue length plus
    LATE_MARGIN, so the stream starts without them (21 manifests, one request at a time, held a Tidal album's start for
    9 s); resolve() asks for them in order while the stream plays and the reader waits for the exact lengths before the
    sample it is asked for (entry_at)."""
    PREROLL = 65536          # samples decoded before a range's first one and dropped: ffmpeg's -ss into the last few
                             # thousand samples of a FLAC gives no audio at all (measured with ffmpeg 9.0)
    EXT, MIME = "wav", "audio/wav"
    GRAIN = 1
    # 16-bit tracks in a 24-bit stream (tracks of one rate and channel count share a stream since 0.13.0): ffmpeg's
    # pcm_s24le of a 16-bit FLAC is its samples shifted by 8 bits, every value kept

    def describe(self):
        return "%d/%s" % (self.bits, "%g" % (self.rate / 1000))

    def __init__(self, source, entries, rate, bits, channels, open_end=False):
        self.rate, self.bits, self.channels = rate, bits, channels
        self.block = channels * bits // 8
        self.setup(source, entries)
        content = self.starts[-1]
        self.declared = max(content, min(StreamPlayer.MAX_BYTES // self.block, content + self.SLACK * rate)) \
            if open_end else content
        self.header = wav_header(rate, channels, bits, self.declared)
        self.size = len(self.header) + self.declared * self.block
        self.duration = self.declared / rate

    def read(self, start, end, write):
        """Writes bytes start..end (inclusive) of the WAV (silence past the real end)."""
        left, pos = end - start + 1, start
        if pos < len(self.header):
            part = self.header[pos:pos + left]
            write(part)
            left, pos = left - len(part), pos + len(part)
        sample, skip = divmod(pos - len(self.header), self.block)
        while left > 0:
            got = self.entry_at(sample)
            if got is None:
                while left > 0:
                    n = min(left, 1 << 16)
                    write(bytes(n))
                    left -= n
                break
            i, track_pos, src, first_sample, stop, offset, _ = got
            want = min(left, (stop - sample) * self.block - skip)
            self.track(track_pos, src, offset, sample - first_sample, skip, want, write)
            left -= want
            skip = 0
            sample = stop

    def track(self, pos, src, offset, first, skip, want, write):
        """want bytes of track pos of src (offset: the entry's first sample in it) from the entry's sample first (skip
        bytes into it), as raw PCM. The decoder starts PREROLL samples earlier and that part is dropped. No -ar / -ac: the
        tracks of a stream share their format, and -ac N would remix a 3- or 4-channel layout into ffmpeg's default one.
        A file that came late (over 1 s) is logged, once per track: it tells whether the renderer ever catches up with
        the caching (only the start track is cached before a start)."""
        asked = time.time()
        path = src.path(pos, self.WAIT)
        waited = time.time() - asked
        if waited > 1 and pos not in self.waited:
            self.waited.add(pos)
            log("stream: track %d: the renderer waited %.1f s for its file" % (pos + 1, waited))
        proc = None
        try:
            if path:
                first += offset
                seek = max(0, first - self.PREROLL)
                skip += (first - seek) * self.block
                args = [DR.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error"]
                if seek:
                    args += ["-ss", "%.6f" % (seek / self.rate)]
                args += ["-i", path, "-map", "0:a:0", "-f", "s%dle" % self.bits, "-acodec", "pcm_s%dle" % self.bits, "-"]
                proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                while skip > 0:
                    chunk = proc.stdout.read(min(skip, 1 << 16))
                    if not chunk:
                        break
                    skip -= len(chunk)
                while want > 0:
                    chunk = proc.stdout.read(min(want, 1 << 16))
                    if not chunk:
                        break
                    write(chunk)
                    want -= len(chunk)
            if want > 0 and pos not in self.missing:
                self.missing.add(pos)
                log("stream: track %d %s: %.1f s of silence instead" % (pos + 1, "ended early" if path else "not available",
                                                                        want / self.block / self.rate))
            while want > 0:
                n = min(want, 1 << 16)
                write(bytes(n))
                want -= n
        finally:
            if proc:
                proc.kill()
                proc.wait()


class DsdSession(Session):
    """One continuous DSF of consecutive DSF tracks of one rate and channel count, served at /stream/<token>.dsf (see
    Session; samples: DSD bits per channel, in whole bytes). Nothing is decoded: each channel's DSD bytes of the tracks
    are joined (each file's padding in its last block left out) and cut again into DSF blocks of 4096 bytes; the player
    decodes one stream, with no stop between tracks (its own playlist stopped its decoder for 0.75 s between files,
    2026-11-24). DSF sizes are 64-bit: no length limit. Past the end of the last track: DSD silence (0x69)."""
    EXT, MIME = "dsf", "audio/x-dsf"
    HEADER = 92
    SILENCE = 0x69
    GRAIN = 8

    def __init__(self, source, entries, rate, bits, channels, open_end=False):
        self.rate, self.bits, self.channels = rate, 1, channels
        self.ctype = int(entries[0].get("ctype") or (2 if channels == 2 else 0))
        self.setup(source, entries)
        content = self.starts[-1]
        self.declared = content + self.SLACK * rate // 8 * 8 if open_end else content
        chan = self.declared // 8                                       # bytes per channel
        self.blocks = -(-chan // DSF_BLOCK)
        data = self.blocks * DSF_BLOCK * channels
        self.size = self.HEADER + data
        self.header = (b"DSD " + struct.pack("<QQQ", 28, self.size, 0) +
                       b"fmt " + struct.pack("<QIIIIIIQII", 52, 1, 0, self.ctype, channels, rate, 1, self.declared,
                                             DSF_BLOCK, 0) +
                       b"data" + struct.pack("<Q", 12 + data))
        self.block = 1                                                  # unused (PCM bytes per sample)
        self.duration = self.declared / rate

    def describe(self):
        return "DSD%d" % round(self.rate / 44100)

    def chan(self, files, ch, j, n):
        """n bytes of channel ch of the joined DSD from its byte j (within one block of the stream)."""
        out = bytearray()
        while n > 0:
            got = self.entry_at(j * 8)
            if got is None:
                out += bytes((self.SILENCE,)) * n
                break
            i, pos, src, start, stop, offset, data = got
            off = j - start // 8 + offset // 8                          # byte of the channel in the track's file
            m = min(n, (stop - j * 8) // 8, DSF_BLOCK - off % DSF_BLOCK)
            key = (id(src), pos)
            if key not in files:
                path = src.path(pos, 0)
                try:
                    files[key] = open(path, "rb") if path else None
                except OSError:
                    files[key] = None
            f = files[key]
            chunk = b""
            if f:
                f.seek(data + (off // DSF_BLOCK) * DSF_BLOCK * self.channels + ch * DSF_BLOCK + off % DSF_BLOCK)
                chunk = f.read(m)
            if len(chunk) < m:
                if pos not in self.missing:
                    self.missing.add(pos)
                    log("stream: track %d %s: DSD silence instead" % (pos + 1, "ended early" if f else "not available"))
                chunk += bytes((self.SILENCE,)) * (m - len(chunk))
            out += chunk
            j, n = j + m, n - m
        return out

    def read(self, start, end, write):
        """Writes bytes start..end (inclusive) of the DSF."""
        files = {}
        try:
            a, b = start, end + 1
            if a < self.HEADER:
                write(self.header[a:min(b, self.HEADER)])
                a = self.HEADER
            buf = bytearray()
            while a < b:
                k, r = divmod(a - self.HEADER, DSF_BLOCK * self.channels)
                ch, off = divmod(r, DSF_BLOCK)
                m = min(b - a, DSF_BLOCK - off)
                buf += self.chan(files, ch, k * DSF_BLOCK + off, m)
                a += m
                if len(buf) >= 1 << 16:
                    write(bytes(buf))
                    buf = bytearray()
            if buf:
                write(bytes(buf))
        finally:
            for f in files.values():
                if f:
                    f.close()


def rel_time(text):
    """Seconds of a UPnP time "H:MM:SS[.mmm]", None when it is not one."""
    m = re.match(r"^\s*(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)\s*$", text or "")
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None


STREAM_FALLBACK = ("dlna_unavailable", "dlna_refused", "not_started")    # StreamPlayer.start errors: the OPPO's playlist instead


class StreamPlayer:
    """Plays a queue (local album, Tidal) as continuous streams through the OPPO's DLNA renderer, which has no
    SetNextAVTransportURI: one stream per run of consecutive tracks of one kind, rate and channel count (WAV for PCM,
    DSF for DSD); a WAV at most MAX_BYTES (its sizes are 32-bit: the renderer played and sought a 3.9 GB WAV on
    2026-11-24 but refused RF64 and a WAV with unknown sizes; a longer track is cut into parts); when a stream ends
    the next one is sent. Track changes are seeks; the current track comes from the renderer's position, polled every second
    while a stream of ours plays. The renderer's Stop is only sent to a stream of ours (never to a disc image: it wedged
    the renderer). The renderer reports STOPPED or TRANSITIONING for a moment while it loads or seeks: a stream is taken
    as stopped on the player only after STOP_POLLS polls in a row in another state than PLAYING or PAUSED_PLAYBACK
    (TRANSITIONING: TRANSITIONING_POLLS), never during SETTLE_LOAD / SETTLE_SEEK s after a load or a seek."""
    MAX_BYTES = 3_900_000_000       # 24/192 stereo: 56 min (2 GB until 0.13.0: 31 min)
    KEEP = 8
    SETTLE_LOAD, SETTLE_SEEK, STOP_POLLS, TRANSITIONING_POLLS = 10, 5, 5, 30

    def __init__(self):
        self.lock = threading.RLock()
        self.load_lock = threading.Lock()            # a stream sent to the renderer vs a stop: one at a time
        self.sessions = collections.OrderedDict()    # token -> StreamSession (the last few: the renderer may ask again)
        self.source = self.current = None
        self.generation = 0
        self.polled, self.polled_at = (None, None), 0.0      # (transport state, seconds) from the renderer
        self.last_seconds, self.loaded_at, self.switching, self.sought = None, 0.0, False, None
        self.settle_until = 0.0
        self.starting = None                         # token of the start in progress (see start)
        self.expect = None                           # (low, high, until): the position believed after a load or a seek
        self.local = threading.local()               # .starting: this thread is the OPPO side of a start

    def session(self, token):
        with self.lock:
            return self.sessions.get(token)

    def build(self, source, pos, offset=0):
        """The stream starting at queue position pos (offset: the sample of that track to start at): the following tracks
        of the same format, up to MAX_BYTES; a track longer than that alone is cut into parts, one per stream. A refused or
        unknown track is left out; a track whose exact length is not known yet (Tidal, entry "exact": False) starts the
        next stream, where it is waited for. None when nothing is left."""
        # A stream: tracks of one kind (PCM, DSD), rate and channel count. 16- and 24-bit PCM tracks share a 24-bit
        # stream (the 16-bit samples shifted, every value kept), so a 16/44 track next to a 24/44 one goes on without a
        # stop; a change of rate or kind starts a new stream (no resampling: the samples stay the recorded ones).
        entries, key, bits, count = [], None, 0, 0
        late = hasattr(source, "exact")             # Tidal: the tracks after the first may come as late entries
        while pos < source.count:
            e = source.entry(pos, like=entries[0]) if late and entries else source.entry(pos)
            if e and e.get("exact") is False:
                if entries:
                    break
                e = source.entry(pos, wait=True)
            if e and e.get("samples"):
                dsd, ch = bool(e.get("dsd")), int(e.get("channels") or 2)
                k = ("dsd" if dsd else "pcm", int(e["rate"]), ch)
                b = 1 if dsd else 16 if (e.get("bits") or 16) <= 16 else 24
                length = int(e["samples"]) - offset
                if length > 0:
                    if key and k != key:
                        break
                    nb = max(bits, b)
                    limit = None if dsd else self.MAX_BYTES // (ch * nb // 8)     # PCM samples per stream (WAV: 32-bit)
                    if key and limit is not None and count + length > limit:
                        break
                    part = length if limit is None else min(length, limit - count)   # only a first entry is cut
                    key, bits, count = k, nb, count + part
                    entries.append(dict(e, pos=pos, offset=offset, samples=part, total=int(e["samples"])))
                    if part < length:
                        break                                          # its next part: the next stream
            pos, offset = pos + 1, 0
        if not entries:
            return None
        session = (DsdSession if key[0] == "dsd" else StreamSession)(source, entries, key[1], bits, key[2],
                                                                     open_end=getattr(source, "open_end", False))
        with self.lock:
            self.sessions[session.token] = session
            while len(self.sessions) > self.KEEP:
                self.sessions.popitem(last=False)
        made = time.time()

        def alive():
            """The stream is current, or about to be sent (at most 60 s after it was built)."""
            with self.lock:
                current = self.current
            cancelled = getattr(source, "cancelled", None)
            return not (cancelled and cancelled()) and (current is session or (session.loaded is None and time.time() - made < 60))
        with session.cond:
            session.alive = alive
            session.ensure_resolver()
        return session

    def didl(self, session, url):
        src = session.source
        ms = int(session.duration * 1000)
        duration = "%d:%02d:%02d.%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)
        return ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" xmlns:dc="http://purl.org/dc/elements/1.1/" '
                'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/"><item id="1" parentID="0" restricted="1">'
                '<dc:title>%s</dc:title><dc:creator>%s</dc:creator><upnp:artist>%s</upnp:artist><upnp:album>%s</upnp:album>'
                '<upnp:albumArtURI>%s</upnp:albumArtURI><upnp:class>object.item.audioItem.musicTrack</upnp:class>'
                '<res protocolInfo="http-get:*:%s:DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000" '
                'duration="%s">%s</res></item></DIDL-Lite>'
                % tuple(html.escape(str(x or "")) for x in (src.title, src.artist, src.artist, src.album, src.cover,
                                                            session.MIME, duration, url)))

    def load(self, session, generation, took=None):
        """Sends a stream to the renderer and plays it, unless the queue was stopped or replaced meanwhile (generation):
        False then, nothing sent. took: a dict given the seconds of the two SOAP calls ("uri", "play")."""
        url = DLNA_BASE + "/stream/%s.%s" % (session.token, session.EXT)
        with self.load_lock:
            with self.lock:
                if generation != self.generation:
                    return False
                self.settle_until = time.time() + self.SETTLE_LOAD
            t0 = time.time()
            OPPO.dlna("SetAVTransportURI", "<CurrentURI>%s</CurrentURI><CurrentURIMetaData>%s</CurrentURIMetaData>"
                      % (html.escape(url), html.escape(self.didl(session, url))))
            t1 = time.time()
            OPPO.dlna("Play", "<Speed>1</Speed>")
            if took is not None:
                took.update(uri=t1 - t0, play=time.time() - t1)
            with self.lock:
                if generation != self.generation:
                    return False
                self.current, self.loaded_at, self.last_seconds, self.sought = session, time.time(), None, None
                self.expect = (0, 3, self.loaded_at + self.SETTLE_LOAD)
                self.source = session.source        # the play queue's next stream may come from a newer list
                session.loaded = self.loaded_at
                self.settle_until = time.time() + self.SETTLE_LOAD
        late = session.pending()
        log("stream: tracks %d-%d, %s, %d ch, %.0f s, %.0f MB%s" % (
            session.positions[0] + 1, session.positions[-1] + 1, session.describe(),
            session.channels, session.duration, session.size / 1e6,
            ", %d exact lengths asked while it plays" % late if late else ""))
        return True

    def start(self, source, pos, ready=None):
        """Plays source from queue position pos; returns the first stream. The slow steps run at the same time (one
        after the other, a 24/192 Tidal album took 22 s to start): the OPPO side in a thread (wake, stop what plays, the
        renderer answering), ready() in another when given (Tidal: the start track's file cached, so the renderer gets
        audio at once), and the stream built here (Tidal: the manifests of the following tracks). The stream is sent only
        once all of them are done: stopping what plays may stop a stream of ours (STREAMS.stop: a new generation), so the
        new stream's generation is taken after that, and nothing reaches the renderer for it before the stop. As the
        stop no longer waits for the rest, what played is stopped even when this start then fails (ready()'s error,
        nothing_to_play: first_playable and local_stream_entries make them rare). A stop meanwhile (STREAMS.stop from
        anything but the start's own stop of what played; the stop key goes through it even while OPPO.now shows no
        stream: Oppo.stop_starting), another start, or the source cancelled (a Tidal queue stopped: checked before the
        stream is sent and while waiting for PLAYING, the renderer then stopped) supersedes it. A failed start stops its
        own stream only while no newer start has taken over (stop's token). Errors: ffmpeg_missing (checked first), then
        ready()'s (tidal_not_playable, aborted…), the build's (nothing_to_play), the OPPO side's (oppo_unreachable,
        dlna_unavailable); then dlna_refused, not_started (dlna_unavailable, dlna_refused, not_started: STREAM_FALLBACK),
        superseded. One log line gives the time of each step."""
        if not DR.ensure_ffmpeg():
            raise RuntimeError("ffmpeg_missing")
        t0, marks, errors, token = time.time(), {}, {}, object()
        with self.lock:
            self.starting = token

        def oppo():
            self.local.starting = True              # its stop of a stream of ours does not supersede this start
            try:
                if not OPPO.wake():
                    raise RuntimeError("oppo_unreachable")
                marks["stopped"] = OPPO.stop_playback()
                if OPPO.dlna_state() is None:
                    raise RuntimeError("dlna_unavailable")
            except Exception as ex:
                errors["oppo"] = ex
            marks["oppo"] = time.time() - t0

        def first():
            try:
                ready()
            except Exception as ex:
                errors["ready"] = ex
            marks["ready"] = time.time() - t0
        outcome = "failed"
        try:
            threads = [threading.Thread(target=f, daemon=True) for f in ((oppo, first) if ready else (oppo,))]
            for th in threads:
                th.start()
            try:
                session = self.build(source, pos)
            except Exception as ex:
                session, errors["build"] = None, ex
            marks["build"] = time.time() - t0
            for th in threads:
                th.join()
            for step in ("ready", "build"):
                if step in errors:
                    raise errors[step]
            if not session:
                raise RuntimeError("nothing_to_play")
            if "oppo" in errors:
                raise errors["oppo"]
            with self.lock:
                if self.starting is not token or (hasattr(source, "cancelled") and source.cancelled()):
                    raise RuntimeError("superseded")
                self.generation += 1
                generation, self.source = self.generation, source
            try:
                loaded = self.load(session, generation, marks)
            except Exception as ex:
                log("the DLNA renderer refused the stream:", repr(ex))
                if not self.stop(notify=False, token=token):
                    raise RuntimeError("superseded")
                raise RuntimeError("dlna_refused")
            if "play" in marks:                     # load returned False before sending: no SOAP times
                marks["sent"] = time.time() - t0
            deadline, seen = time.time() + 20, []
            while loaded and time.time() < deadline:
                time.sleep(0.5)
                if generation != self.generation:
                    break
                if hasattr(source, "cancelled") and source.cancelled():
                    self.stop(notify=False, token=token)       # a Tidal queue stopped while its stream loaded
                    raise RuntimeError("superseded")
                state = self.poll()[0]
                if not seen or seen[-1] != state:
                    seen.append(state)
                if state == "PLAYING" or session.flowing():
                    if state != "PLAYING":
                        session.flow_noted = True
                        log("stream: the DLNA renderer says %s but reads the stream: taken as playing" % state)
                    threading.Thread(target=self.watch, args=(generation,), daemon=True).start()
                    outcome = "playing %.1f s" % (time.time() - t0)
                    return session
            if not loaded or generation != self.generation:
                raise RuntimeError("superseded")
            log("the DLNA renderer did not play the stream (states seen: %s; %.1f MB read)"
                % (" > ".join(str(x) for x in seen) or "none", session.served / 1e6))
            if not self.stop(notify=False, token=token):
                raise RuntimeError("superseded")
            raise RuntimeError("not_started")
        except Exception as ex:
            outcome = "failed: %s (%.1f s)" % (ex if isinstance(ex, RuntimeError) else type(ex).__name__, time.time() - t0)
            raise
        finally:
            with self.lock:
                if self.starting is token:
                    self.starting = None
            log(self.timing(marks, errors, outcome))

    @staticmethod
    def timing(marks, errors, outcome):
        """The log line of a stream start: when each step was done, in seconds from its beginning."""
        def step(key, name, failed_name):
            if key not in marks:
                return None
            failed = errors.get(key)
            if not failed:
                return "%s %.1f s" % (name, marks[key])
            return "%s %.1f s (%s)" % (failed_name, marks[key], failed if isinstance(failed, RuntimeError) else type(failed).__name__)
        stopped = marks.get("stopped")
        oppo = step("oppo", "OPPO ready", "OPPO failed")
        if oppo and stopped:
            oppo += " (stopped %s)" % ("our stream" if stopped == "stream" else stopped)
        parts = [step("ready", "first track", "first track failed"), step("build", "tracks known", "tracks failed"), oppo,
                 "sent %.1f s (SetAVTransportURI %.1f s, Play %.1f s)" % (marks["sent"], marks["uri"], marks["play"])
                 if "sent" in marks else None, outcome]
        return "stream start: " + ", ".join(p for p in parts if p)

    def poll(self):
        """(transport state, seconds into the stream) from the renderer, kept for the status. Right after a load or a
        seek the renderer may still give the position before it (a stream change on 2026-11-24 read 439 s, the end of
        the stream before, and was taken for the end of the new one): until it gives one near where it should be
        (expect), or for SETTLE_LOAD / SETTLE_SEEK s at most, the position is unknown (None)."""
        try:
            m = re.search(r"<CurrentTransportState>([^<]*)<", OPPO.dlna("GetTransportInfo", timeout=4))
            state = m.group(1).strip() if m else None
            m = re.search(r"<RelTime>([^<]*)<", OPPO.dlna("GetPositionInfo", timeout=4))
            seconds = rel_time(m.group(1)) if m else None
        except Exception:                           # no answer, or not a SOAP answer
            state, seconds = None, None
        with self.lock:
            if self.expect and seconds is not None:
                low, high, until = self.expect
                if low <= seconds <= high or time.time() >= until:
                    self.expect = None
                else:
                    seconds = None              # still the position before a load or a seek
            self.polled, self.polled_at = (state, seconds), time.time()
            if state in ("PLAYING", "PAUSED_PLAYBACK") and seconds is not None:
                self.last_seconds = seconds
        return state, seconds

    EARLY_CUT = 0.3     # s before the real end of a stream cut while it played: the next one is sent then

    @staticmethod
    def next_of(source, session):
        """(source, position, offset) of the stream after session; None at the end of the queue. A source that decides
        it itself (the play queue: from its list as it is now) has after()."""
        with session.cond:
            own, (pos, offset) = session.source, session.follow
        if hasattr(own, "after"):
            return own.after(session)
        return (source, pos, offset) if pos < source.count else None

    def watch(self, generation):
        """While a stream of ours plays: polls the renderer; at the end of a stream sends the next one (see the class).
        A stream whose real end is followed by silence (late lengths, an open stream of the play queue, a cut) is polled
        every 0.25 s in its last 3 s, the moment each whole second of the renderer's position starts is noted (the
        position is then known to a poll, never ahead), and the next stream (or the stop) is sent once the real end is
        passed; for a stream cut after a reader had gone past (the renderer may hold the old next track:
        PlayQueue.restream), EARLY_CUT s before it, so that nothing past the cut is heard."""
        misses = idle = 0
        tick, ticked, fast = (None, 0.0), None, False     # (whole second the renderer gave, when first seen), of session
        while True:
            time.sleep(0.25 if fast else 1)
            with self.lock:
                if generation != self.generation:
                    return
                if self.switching:                  # a stream is being sent (a jump)
                    idle, fast = 0, False
                    continue
                session, source = self.current, self.source
            state, seconds = self.poll()
            if state is None:
                misses += 1
                if misses >= 60:
                    log("stream: the DLNA renderer stopped answering")
                    return self.end(generation)
                continue
            misses = 0
            at = time.time()
            if ticked is not session:
                tick, ticked = (None, 0.0), session
            if state == "PLAYING" and seconds is not None and seconds != tick[0]:
                tick = (seconds, at)
            early = fast = False
            if session and state == "PLAYING" and tick[0] is not None and session.tail():
                # the position underestimated by at most a poll: past the real end once it says so
                left = session.length() - (tick[0] + min(1.0, at - tick[1]))
                fast, early = left <= 3, left <= (self.EARLY_CUT if session.edited else -0.05)
            # Past the real end of a stream whose lengths were learned while it played: its silence is not waited for.
            tail = early or bool(session and state == "PLAYING" and seconds is not None and session.past_end(seconds))
            reading = bool(session and state not in ("PLAYING", "PAUSED_PLAYBACK") and session.flowing())
            if reading and not session.flow_noted:
                session.flow_noted = True
                log("stream: the DLNA renderer says %s but reads the stream: taken as playing" % state)
            if not tail and (state in ("PLAYING", "PAUSED_PLAYBACK") or reading or at < self.settle_until):
                idle = 0
                continue
            idle += 1
            last = self.last_seconds
            ended = tail or bool(session and last is not None and session.length() - last <= 6)
            if ended and state in ("STOPPED", "NO_MEDIA_PRESENT", "PLAYING"):
                pass                                # the stream has ended: the next one at once
            elif idle < (self.TRANSITIONING_POLLS if state == "TRANSITIONING" and not ended else self.STOP_POLLS):
                continue
            target = None
            if ended and session:
                try:
                    target = self.next_of(source, session)
                except Exception as ex:
                    log("stream: no next stream:", repr(ex)[:200])
            if target:
                with self.lock:
                    if generation != self.generation:
                        return
                    self.switching = True
                try:
                    following = self.build(*target)
                    if following:
                        if not self.load(following, generation):
                            return                  # stopped or replaced meanwhile
                        self.announce(following)
                        idle, fast = 0, False
                        continue
                except Exception as ex:
                    log("stream: the next tracks could not be sent:", repr(ex)[:200])
                finally:
                    with self.lock:
                        self.switching = False
            log("stream: %s" % ("end of the queue" if ended else "stopped on the player (%s)" % state))
            if tail:                                # the renderer would play on past the real end
                with self.load_lock:
                    with self.lock:
                        if generation != self.generation:
                            return
                    try:
                        OPPO.dlna("Stop")
                    except Exception as ex:
                        log("stream stop: renderer not answering:", repr(ex))
            return self.end(generation)

    def end(self, generation):
        with self.lock:
            if generation != self.generation:
                return
            self.generation += 1
            source, self.current, self.source = self.source, None, None
            self.polled, self.polled_at = (None, None), 0.0
        if hasattr(source, "stopped"):
            source.stopped()

    def announce(self, session):
        """A new stream of the queue: OPPO.now follows it."""
        now = OPPO.now
        if now and now.get("mode") == "stream" and now.get("token") in self.sessions:
            OPPO.now = dict(now, token=session.token)
        OPPO.status_at = 0

    def transport(self):
        """"PLAY", "PAUSE", None (stopped) or "UNKNOWN" (no answer) for our stream, from the last poll (the renderer is
        asked again when it is older than 3 s). While a stream of ours is current, a load or a seek settling and
        TRANSITIONING count as playing (see the class)."""
        with self.lock:
            switching, fresh, state = self.switching, time.time() - self.polled_at < 3, self.polled[0]
            session, settling = self.current, time.time() < self.settle_until
        current = session is not None
        if switching or (current and settling and state != "PAUSED_PLAYBACK"):
            return "PLAY"
        if not fresh:
            state = self.poll()[0]
        if state == "PLAYING" or (state == "TRANSITIONING" and current):
            return "PLAY"
        if current and state != "PAUSED_PLAYBACK" and session.flowing():
            return "PLAY"                           # it reads our stream: it plays it (see Session.flowing)
        if state == "PAUSED_PLAYBACK":
            return "PAUSE"
        return "UNKNOWN" if state is None else None

    def where(self, source=False):
        """(queue position, seconds into that track, its length) of what the renderer plays, None when unknown. The
        renderer gives whole seconds: right after a seek to a track, the track sought is taken. source: the stream's
        source first, read with the position (the play queue gives a stream a newer source while it plays)."""
        with self.lock:
            stale = self.polled_at < self.loaded_at
        if stale:                                   # polled before the current stream was sent
            self.poll()
        with self.lock:
            session, seconds, sought = self.current, self.polled[1], self.sought
        if not session or seconds is None:
            return None
        with session.cond:                          # the play queue may change the lists meanwhile
            i = session.index_at(seconds)
            if sought and sought[0] is session and sought[1] < len(session.positions) \
                    and abs(seconds - session.start_of(sought[1])) < 1.5:
                i = sought[1]
            got = (session.positions[i], max(0.0, seconds - session.start_of(i) + session.offsets[i] / session.rate),
                   session.totals[i] / session.rate)
            src = session.source
        return (src,) + got if source else got

    def seek(self, seconds):
        """DLNA Seek (REL_TIME) into the current stream: with milliseconds, else whole seconds (rounded up)."""
        ms, whole = int(round(seconds * 1000)), int(math.ceil(seconds))
        for target in ("%d:%02d:%02d.%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000),
                       "%d:%02d:%02d" % (whole // 3600, whole // 60 % 60, whole % 60)):
            try:
                if "SeekResponse" in OPPO.dlna("Seek", "<Unit>REL_TIME</Unit><Target>%s</Target>" % target):
                    with self.lock:
                        self.settle_until = time.time() + self.SETTLE_SEEK
                        self.expect = (seconds - 1.5, seconds + 3, self.settle_until)
                    return True
            except Exception as ex:
                log("DLNA seek to %s refused: %r" % (target, ex))
        raise RuntimeError("seek_failed")

    def switch(self, source, pos, generation, offset=0):
        """A new stream from queue position pos (offset: sample in that track) instead of the current one. False when
        nothing is left there, or when the queue was stopped or replaced meanwhile."""
        with self.lock:
            self.switching = True
        try:
            following = self.build(source, pos, offset)
            if not following or not self.load(following, generation):
                return False
            self.announce(following)
        finally:
            with self.lock:
                self.switching = False
        return True

    def jump(self, pos):
        """Plays queue position pos: a seek when it is in the current stream, else a new stream from it. False when
        no stream of ours plays."""
        with self.lock:
            session, source, generation = self.current, self.source, self.generation
        if not session or not source or not 0 <= pos < source.count:
            return False
        if hasattr(source, "jumped"):
            source.jumped(pos)                      # Tidal: that track is cached first
        i = next((i for i, p in enumerate(session.positions) if p == pos and not session.offsets[i]), None)
        if i is not None and session.pending():     # its start is known once the lengths before it are exact
            session.exact_upto(i, 20)
            i = next((i for i, p in enumerate(session.positions) if p == pos and not session.offsets[i]
                      and i < session.resolved), None)
        if i is not None:
            self.seek(session.start_of(i))
            with self.lock:
                self.sought = (session, i)
            return True
        return self.switch(source, pos, generation)

    def seek_in_track(self, seconds):
        where = self.where()
        with self.lock:
            session, source, generation = self.current, self.source, self.generation
        if not where or not session:
            raise RuntimeError("seek_failed")
        i = session.positions.index(where[0])
        sample = int(max(0.0, min(seconds, session.totals[i] / session.rate - 1)) * session.rate)
        if session.offsets[i] <= sample < session.offsets[i] + session.samples[i]:
            self.seek(session.start_of(i) + (sample - session.offsets[i]) / session.rate)
        elif not self.switch(source, where[0], generation, sample):      # another part of a track cut in parts
            raise RuntimeError("seek_failed")

    def key(self, name):
        """play, pause, stop, next, prev on our stream."""
        if name == "play":
            OPPO.dlna("Play", "<Speed>1</Speed>")
        elif name == "pause":
            OPPO.dlna("Pause")
        elif name == "stop":
            self.stop()
        else:
            where = self.where()
            with self.lock:
                session = self.current
            if not where or not session:
                return "ER"
            i = session.positions.index(where[0])
            if name == "next":
                target = session.positions[i + 1] if i + 1 < len(session.positions) else session.end
            else:
                target = session.positions[i - 1] if i > 0 else where[0] - 1
            if target < 0 or not self.jump(target):
                return "ER"
        return "OK"

    def stop(self, notify=True, token=None):
        """Stops our stream: the renderer's Stop, only when what it plays is a stream of ours. notify: the source is told
        (a Tidal queue stops caching). A start in progress is superseded, unless this is a start's own stop of what
        played (its OPPO side: see start). token: a start's own stop after its stream failed; nothing is done (False)
        when a newer start took the token over: its load replaces this stream, and the newer start must not be
        superseded by an older one's cleanup."""
        with self.load_lock:
            with self.lock:
                if token is not None and self.starting is not token:
                    return False
                self.generation += 1
                if token is None and not getattr(self.local, "starting", False):
                    self.starting = None
                source, self.current, self.source = self.source, None, None
                self.polled, self.polled_at, self.settle_until, self.expect = (None, None), 0.0, 0.0, None
            try:
                m = re.search(r"<CurrentURI>([^<]*)<", OPPO.dlna("GetMediaInfo", timeout=4))
                uri = html.unescape(m.group(1)) if m else ""
                if uri.startswith(DLNA_BASE + "/stream/"):
                    OPPO.dlna("Stop")
                    log("stream stopped")
            except Exception as ex:
                log("stream stop: renderer not answering:", repr(ex))
        if notify and hasattr(source, "stopped"):
            source.stopped()
        return True


# ------------------------------------------------------------------------------ what the player really plays

class PlayerInfo:
    """oppo-dv-mkv's vidinfo on the player (GET http://OPPO:8436/info): its "audio" block says what the audio decoder
    plays and what each output gets (HDMI 1 and 2, S/PDIF, the analogue DAC), read from the audio driver's own kernel
    lines (vidinfo since 2026-11-24). Asked at most every 1.5 s, and only by a status of something playing. Not there
    (a player without the mod, vidinfo off, an older vidinfo with no "audio"): asked again only after 5 minutes (30 s
    after a slow answer)."""
    def __init__(self):
        self.lock = threading.Lock()
        self.data, self.at, self.down_until, self.legacy_until = None, 0.0, 0.0, 0.0

    def fetch(self, path):
        with urllib.request.urlopen("http://%s:%d%s" % (OPPO_HOST, VIDINFO_PORT, path), timeout=3) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    def audio(self):
        if not VIDINFO_PORT or not OPPO_HOST:
            return None
        t = time.time()
        with self.lock:
            if self.data is not None and t - self.at < 1.5:
                return self.data
            if t < self.down_until:
                return None
        try:
            # /audio (vidinfo since 2026-11-24 evening): the kernel log only. /info also runs the player's driver
            # queries (about a second each, hundreds of log lines): asked every few seconds during music, they made
            # the vidinfo of that afternoon lose the audio driver's lines of a start (a FLAC 5.1 shown as DSD).
            info = None
            if t >= self.legacy_until:
                try:
                    info = self.fetch("/audio")
                except urllib.error.HTTPError as ex:
                    if ex.code != 404:
                        raise
                    self.legacy_until = t + 600            # an older vidinfo: /info, and /audio asked again later
            if info is None:
                info = self.fetch("/info")
            a = info.get("audio")
            if not isinstance(a, dict):
                raise ValueError("no audio block")
            a = dict(a, uptime=info.get("uptime"))
        except Exception as ex:
            slow = isinstance(ex, (socket.timeout, TimeoutError)) or "timed out" in str(ex)
            with self.lock:
                self.data, self.down_until = None, time.time() + (30 if slow else 300)
            return None
        with self.lock:
            self.data, self.at = a, time.time()
        return a


PLAYER_INFO = PlayerInfo()


class SoundWatch:
    """status["alert"]: the sound cut on its way to the receiver while a track plays: the output feeding it muted
    (the card's verdict "muted"), the Denon on and set to the player's HDMI input. Held 10 s first: a Denon just switched
    on gets its sound about 5 s after its HDMI link comes up (the player then logs "AMUTE 2: AUDIO MUTE OFF",
    2026-11-24). Reported once per play: a log line, the player's own log at that moment saved in DATA_DIR/logs
    (oppo-sound-lost-*.txt, the 10 latest kept: to find the cause), and the page's warning with "Restart the OPPO".
    Cleared when the sound is back or nothing plays."""
    HOLD = 10.0

    def __init__(self):
        self.since, self.alert, self.reported, self.fine = None, None, False, 0

    def update(self, st):
        state, chain, den = st.get("state"), st.get("chain") or {}, st.get("denon") or {}
        if state not in ("PLAY", "PAUSE"):
            self.since, self.alert, self.reported, self.fine = None, None, False, 0
            return None
        if state == "PAUSE":
            return self.alert
        cut = chain.get("verdict") == "muted" and den.get("power") == "ON" and den.get("output") == "hdmi"
        if not cut:
            self.since = None
            if self.alert:
                self.fine += 1
                if self.fine >= 2:
                    log("sound back on", self.alert["port"])
                    self.alert, self.reported = None, False
            return self.alert
        self.fine, t = 0, time.time()
        if self.since is None:
            self.since = t
        if self.alert is None and not self.reported and t - self.since >= self.HOLD:
            self.reported = True
            port = "HDMI 2" if chain.get("hdmi2") else "HDMI 1"
            name = time.strftime("oppo-sound-lost-%Y%m%d-%H%M%S.txt")
            self.alert = {"kind": "muted", "at": int(t), "port": port, "title": st.get("title"), "log": name}
            log("sound cut: %s muted while %r plays, the Denon on and on its HDMI input; the player's log: %s"
                % (port, st.get("title"), name))
            threading.Thread(target=self.save, args=(name, dict(st)), daemon=True).start()
        return self.alert

    @staticmethod
    def save(name, st):
        try:
            folder = os.path.join(DATA_DIR, "logs")
            os.makedirs(folder, exist_ok=True)
            parts = ["# OPPO USB Music %s: the sound was cut on its way to the receiver" % VERSION,
                     "# status: " + json.dumps({k: st.get(k) for k in ("state", "title", "signal", "chain", "denon", "now")}, default=str)]
            # /info also reads the driver's status (HDMI 1, which /audio does not cover): what the films' sound loss
            # showed (the sound sent to the TV, 2026-11-24)
            for path in ("/info", "/log?n=4096&all=1"):
                try:
                    with urllib.request.urlopen("http://%s:%d%s" % (OPPO_HOST, VIDINFO_PORT, path), timeout=8) as r:
                        parts.append("# vidinfo %s:\n%s" % (path, r.read().decode("utf-8", "replace")))
                except Exception as ex:
                    parts.append("# vidinfo %s: %r" % (path, ex))
            with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                f.write("\n".join(parts))
            for old in sorted(n for n in os.listdir(folder) if n.startswith("oppo-sound-lost-"))[:-10]:
                os.remove(os.path.join(folder, old))
        except OSError as ex:
            log("cannot save the player's log", repr(ex))


SOUND_WATCH = SoundWatch()


def channel_count(layout):
    """"5.1" -> 6, "2.0" -> 2; 0 when unknown."""
    m = re.match(r"^(\d)\.(\d)$", str(layout or ""))
    return int(m.group(1)) + int(m.group(2)) if m else 0


def signal_chain(st):
    """status["chain"]: what the player really decodes and what goes out (PlayerInfo), and whether the output to the
    receiver (HDMI 2; HDMI 1 when HDMI 2 carries nothing) gets the source as it is: "verdict" native, converted ("why":
    dsd_pcm, pcm_dsd, rate, channels) or muted (playing with that output's sound cut). None without vidinfo or while
    its audio decoder plays nothing: the page then shows what the files say, with no verdict. "pending": a start whose
    sound has not come yet (no verdict on what the outputs still say of the last one)."""
    a = PLAYER_INFO.audio()
    if not a or not a.get("playing"):
        return None
    norm = {"LPCM": "PCM"}
    src, outs, start = a.get("source") or {}, a.get("outputs") or {}, a.get("start") or {}
    dec = {"codec": norm.get(src.get("codec"), src.get("codec")), "rate": src.get("rate"), "channels": src.get("channels")}
    ports = {}
    for name in ("hdmi1", "hdmi2"):
        h = outs.get(name)
        ports[name] = dict(h, codec=norm.get(h.get("codec"), h.get("codec"))) if isinstance(h, dict) else None
    out = ports["hdmi2"] or ports["hdmi1"]
    up, cmd = a.get("uptime"), start.get("command_at")
    pending = bool(STREAMS.switching) or (cmd is not None and start.get("playing_at") is None
                                          and isinstance(up, (int, float)) and up - cmd < 8)
    verdict = why = None
    if out and dec["codec"] and not pending:
        if out.get("muted") and st.get("state") == "PLAY":
            verdict = "muted"
        else:
            dsd_in, dsd_out = dec["codec"] == "DSD", out.get("codec") == "DSD"
            n_in, n_out = channel_count(dec["channels"]), out.get("channels") or 0
            if dsd_in != dsd_out and not dsd_in:
                pass                                  # PCM made DSD: never done by the OPPO, the output lines are stale
            elif dsd_in != dsd_out:
                verdict, why = "converted", "dsd_pcm"
            elif dec["rate"] and out.get("rate") and dec["rate"] != out["rate"]:
                verdict, why = "converted", "rate"
            elif n_in and n_out and n_in != n_out:
                verdict, why = "converted", "channels"
            else:
                verdict = "native"
    return {"decoder": a.get("decoder"), "decoded": dec, "hdmi1": ports["hdmi1"], "hdmi2": ports["hdmi2"],
            "analog": outs.get("analog"), "spdif": outs.get("spdif"), "pending": pending, "verdict": verdict, "why": why,
            "start": {"seconds": start.get("seconds"), "wait": bool(start.get("rate_change_wait"))}
            if start.get("seconds") is not None else None}


STREAMS = StreamPlayer()


# ------------------------------------------------------------------------------------------- HTTP

# ------------------------------------------------------------------------------------ favorites, history

class Store:
    """A small JSON list kept in DATA_DIR (favorites, listening history), shared by every device."""
    def __init__(self, name, limit=None):
        self.path, self.limit, self.lock, self.items = os.path.join(DATA_DIR, name), limit, threading.Lock(), None

    def get(self):
        with self.lock:
            if self.items is None:
                try:
                    with open(self.path, encoding="utf-8") as f:
                        self.items = json.load(f)
                except (OSError, ValueError):
                    self.items = []
            return list(self.items)

    def put(self, items):
        with self.lock:
            self.items = items[:self.limit] if self.limit else items
            try:
                os.makedirs(DATA_DIR, exist_ok=True)
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.items, f)
                os.replace(tmp, self.path)
            except OSError as ex:
                log("cannot save", self.path, repr(ex))


FAVORITES = Store("favorites.json")          # album ids
HISTORY = Store("history.json", limit=60)    # [{"album": id, "at": time}], most recent first


def remember_played(album_id):
    HISTORY.put([{"album": album_id, "at": int(time.time())}] + [h for h in HISTORY.get() if h.get("album") != album_id])


# ------------------------------------------------------------------------------------ covers found online

COVERS_DIR = os.path.join(DATA_DIR, "covers")


class Covers:
    """Covers of the albums that have none, from MusicBrainz (release group search) and the Cover Art Archive,
    kept in DATA_DIR/covers/<album id>.jpg: the music folders are not modified. One request per second, as
    MusicBrainz asks."""
    running, done, found, total, lock = False, 0, 0, 0, threading.Lock()
    AGENT = "OppoMusic/%s" % VERSION

    @classmethod
    def state(cls):
        return {"running": cls.running, "done": cls.done, "found": cls.found, "total": cls.total}

    @classmethod
    def start(cls):
        with cls.lock:
            if cls.running:
                return False
            cls.running = True
        threading.Thread(target=cls._run, daemon=True).start()
        return True

    mb_lock, mb_last = threading.Lock(), 0.0

    @classmethod
    def _get(cls, url, timeout=15, accept="application/json"):
        """GET with the service's User-Agent. MusicBrainz allows one request per second: its requests are spaced,
        and retried twice when it answers 503 (rate limit)."""
        req = urllib.request.Request(url, headers={"User-Agent": cls.AGENT, "Accept": accept})
        if "musicbrainz.org" not in url:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        for attempt in range(3):
            with cls.mb_lock:
                wait = cls.mb_last + 1.1 - time.time()
                if wait > 0:
                    time.sleep(wait)
                cls.mb_last = time.time()
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return r.read()
            except urllib.error.HTTPError as ex:
                if ex.code != 503 or attempt == 2:
                    raise
                time.sleep(2 * (attempt + 1))

    @classmethod
    def _run(cls):
        try:
            with LIB.lock:
                missing = [a for a in LIB.albums.values() if not a["cover"]]
            cls.done, cls.found, cls.total = 0, 0, len(missing)
            os.makedirs(COVERS_DIR, exist_ok=True)
            for album in missing:
                try:
                    q = 'releasegroup:"%s" AND artist:"%s"' % (album["title"].replace('"', " "), album["artist"].replace('"', " "))
                    data = json.loads(cls._get("https://musicbrainz.org/ws/2/release-group/?fmt=json&limit=3&query=" + urllib.parse.quote(q)))
                    groups = [g for g in data.get("release-groups") or [] if int(g.get("score") or 0) >= 90]
                    for group in groups[:2]:
                        time.sleep(1.1)
                        try:
                            image = cls._get("https://coverartarchive.org/release-group/%s/front-500" % group["id"], timeout=30, accept="image/*")
                        except urllib.error.HTTPError:
                            continue
                        if image[:3] == b"\xff\xd8\xff" or image[:8] == b"\x89PNG\r\n\x1a\n":
                            path = os.path.join(COVERS_DIR, album["id"] + ".jpg")
                            with open(path, "wb") as f:
                                f.write(image)
                            album["folder_cover"] = path
                            if not Edits.get(album["id"]).get("cover"):
                                album["cover"] = path
                            cls.found += 1
                            log("cover found online for", album["artist"], "-", album["title"])
                            break
                except (OSError, ValueError, KeyError) as ex:
                    log("cover search failed for", album["artist"], "-", album["title"], repr(ex))
                cls.done += 1
                time.sleep(1.1)
        finally:
            cls.running = False


# ------------------------------------------------------------------------------- SACD sound (for DR)

class SacdImage:
    """Reads the sound of a SACD disc image without changing it (Scarlet Book, as read by sacd-ripper): area TOC,
    track sectors (SACDTRL1), audio sectors. 2048-byte sectors, or raw 2064-byte ones (12-byte header)."""
    def __init__(self, path):
        self.f = open(path, "rb")
        self.size, self.head = 2048, 0
        if self.sectors(510)[:8] != b"SACDMTOC":
            self.size, self.head = 2064, 12
        self.master = self.sectors(510)
        if self.master[:8] != b"SACDMTOC":
            raise ValueError("not a SACD image")

    def close(self):
        self.f.close()

    def sectors(self, lsn, count=1):
        self.f.seek(lsn * self.size)
        raw = self.f.read(self.size * count)
        if self.size == 2048:
            return raw
        return b"".join(raw[i + self.head:i + self.head + 2048] for i in range(0, len(raw), self.size))

    def area(self, name):
        """{"channels", "dst", "tracks": [(start sector, length)]} of the "mch" or "2ch" area, or None."""
        start_at, size_at = (72, 86) if name == "mch" else (64, 84)
        start = int.from_bytes(self.master[start_at:start_at + 4], "big")
        size = int.from_bytes(self.master[size_at:size_at + 2], "big")
        if not start or not 0 < size <= 64:
            return None
        toc = self.sectors(start, size)
        if toc[:8] not in (b"TWOCHTOC", b"MULCHTOC"):
            return None
        count = toc[69]
        blocks = {toc[i:i + 8]: i for i in range(0, len(toc), 2048)}
        trl1 = blocks.get(b"SACDTRL1")
        if trl1 is None or not 0 < count < 256:
            return None
        starts = [int.from_bytes(toc[trl1 + 8 + 4 * i:trl1 + 12 + 4 * i], "big") for i in range(count)]
        lengths = [int.from_bytes(toc[trl1 + 1028 + 4 * i:trl1 + 1032 + 4 * i], "big") for i in range(count)]
        return {"channels": toc[32], "dst": (toc[21] & 0x0F) == 0, "tracks": list(zip(starts, lengths))}

    def frames(self, start, length):
        """Audio frames of a track (1/75 s each): the audio packets of its sectors, a frame starting at each packet
        flagged frame_start. Sector header byte: packet count (bits 7-5), frame info count (4-2), DST (0)."""
        current, started = bytearray(), False
        for first in range(start, start + length, 256):
            data = self.sectors(first, min(256, start + length - first))
            for off in range(0, len(data), 2048):
                s = data[off:off + 2048]
                h = s[0]
                packets, frame_infos, dst = h >> 5, (h >> 2) & 7, h & 1
                p, infos = 1, []
                for _ in range(packets):
                    infos.append((s[p] >> 7, (s[p] >> 3) & 7, ((s[p] & 7) << 8) | s[p + 1]))
                    p += 2
                p += frame_infos * (4 if dst else 3)
                for frame_start, data_type, size in infos:
                    if data_type == 2:                  # audio (3: supplementary data, 7: padding)
                        if frame_start:
                            if started and current:
                                yield bytes(current)
                            current, started = bytearray(), True
                        if started:
                            current += s[p:p + size]
                    p += size
        if current:
            yield bytes(current)


def dff(channels, dst, frames):
    """A DSDIFF file (DSD or DST) holding these frames, for ffmpeg."""
    def chunk(cid, body):
        return cid + struct.pack(">Q", len(body)) + body + (b"\0" if len(body) % 2 else b"")
    ids = {2: [b"SLFT", b"SRGT"], 5: [b"MLFT", b"MRGT", b"C   ", b"LS  ", b"RS  "],
           6: [b"MLFT", b"MRGT", b"C   ", b"LFE ", b"LS  ", b"RS  "]}.get(channels) or [b"C%03d" % i for i in range(channels)]
    name = b"DST Encoded" if dst else b"not compressed"
    cmpr = (b"DST " if dst else b"DSD ") + bytes([len(name)]) + name + (b"\0" if (len(name) + 1) % 2 else b"")
    prop = b"SND " + chunk(b"FS  ", struct.pack(">I", 2822400)) + chunk(b"CHNL", struct.pack(">H", channels) + b"".join(ids)) \
        + chunk(b"CMPR", cmpr)
    if dst:
        audio = chunk(b"DST ", chunk(b"FRTE", struct.pack(">IH", len(frames), 75)) + b"".join(chunk(b"DSTF", x) for x in frames))
    else:
        audio = chunk(b"DSD ", b"".join(frames))
    body = b"DSD " + chunk(b"FVER", struct.pack(">I", 0x01050000)) + chunk(b"PROP", prop) + audio
    return b"FRM8" + struct.pack(">Q", len(body)) + body


# ------------------------------------------------------------------------------------ dynamic range

class DR:
    """Dynamic range of the albums, measured like the TT DR meter (foobar2000's DR Meter, also used by Roon):
    3-second blocks; per channel, the RMS (x sqrt 2) of the loudest 20 % of the blocks and the second highest
    block peak; DR = their ratio in dB, averaged over the channels (the LFE of a 5.1 is left out). An album's DR
    is the mean of its tracks' DR, rounded. ffmpeg decodes (FLAC, DSF/DFF converted to PCM, WAV…) and gives the
    level of each block (astats); it is installed in the container when missing (Alpine). Results are kept in
    DATA_DIR/dr.json by file (path, size, date). SACD disc images are not measured yet."""
    ffmpeg = ENV("FFMPEG", "") or shutil.which("ffmpeg")
    lock = threading.Lock()
    data = None
    running, done, total, current, error = False, 0, 0, "", None

    @classmethod
    def load(cls):
        with cls.lock:
            if cls.data is None:
                try:
                    with open(os.path.join(DATA_DIR, "dr.json"), encoding="utf-8") as f:
                        cls.data = json.load(f)
                except (OSError, ValueError):
                    cls.data = {}
            return cls.data

    @classmethod
    def save(cls):
        with cls.lock:
            try:
                tmp = os.path.join(DATA_DIR, "dr.json.tmp")
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(cls.data, f)
                os.replace(tmp, os.path.join(DATA_DIR, "dr.json"))
            except OSError as ex:
                log("cannot save the DR values:", repr(ex))

    @staticmethod
    def key(path):
        try:
            st = os.stat(path)
        except OSError:
            return None
        return "%s|%d|%d" % (os.path.relpath(path, MUSIC_ROOT), st.st_size, int(st.st_mtime))

    @classmethod
    def track(cls, path):
        """DR of a file (float), from the cache; None if not measured."""
        k = cls.key(path)
        v = cls.load().get(k) if k else None
        return v.get("dr") if isinstance(v, dict) else None

    @classmethod
    def disc(cls, path):
        """DR of each track of a SACD disc image (list of floats), None if not measured."""
        k = cls.key(path)
        v = cls.load().get(k) if k else None
        return v.get("tracks") if isinstance(v, dict) and isinstance(v.get("tracks"), list) else None

    @classmethod
    def album(cls, album):
        if album["discs"]:
            values = []
            for d in album["discs"]:
                tracks = cls.disc(os.path.join(MUSIC_ROOT, album["dir"], d["file"]))
                if tracks is None:
                    return None
                values += [v for v in tracks if v is not None]
        else:
            values = [cls.track(os.path.join(MUSIC_ROOT, album["dir"], t["file"])) for t in album["tracks"]]
            if any(v is None for v in values):
                return None
        return int(round(sum(values) / len(values))) if values else None

    @staticmethod
    def levels(text, peaks, rms):
        """Adds the block levels printed by ffmpeg's astats (one line per channel and block) to the lists."""
        for line in text.splitlines():
            m = re.match(r"lavfi\.astats\.(\d+)\.(Peak|RMS)_level=(.+)$", line.strip())
            if not m:
                continue
            try:
                db = float(m.group(3))
            except ValueError:
                db = float("-inf")
            (peaks if m.group(2) == "Peak" else rms)[int(m.group(1))].append(0.0 if math.isinf(db) else 10 ** (db / 20))

    @staticmethod
    def value(peaks, rms, channels):
        """DR from the block levels of each channel (TT DR meter), the LFE of a 5.1 left out."""
        results = []
        for ch in sorted(peaks):
            if channels == 6 and ch == 4:
                continue
            p, r = sorted(peaks[ch], reverse=True), sorted(rms[ch], reverse=True)
            if not p or not r:
                continue
            top = r[:max(1, int(round(len(r) * 0.2)))]
            rms20 = math.sqrt(sum(x * x for x in top) / len(top)) * math.sqrt(2)
            peak = p[1] if len(p) > 1 else p[0]
            if rms20 > 0 and peak > 0:
                results.append(20 * math.log10(peak / rms20))
        return round(sum(results) / len(results), 2) if results else None

    SHM = "/dev/shm" if os.path.isdir("/dev/shm") else "/tmp"

    @classmethod
    def measure_sacd(cls, path):
        """DR of each track of a disc image: its multichannel area (the one played here), else the stereo one.
        The sound is read in slices of 30 s (whole 3-second blocks), each slice made into a DSDIFF in memory
        (/dev/shm), measured by ffmpeg and deleted: the disc image stays as it is and nothing is written to disk."""
        img = SacdImage(path)
        try:
            area = img.area("mch") or img.area("2ch")
            if not area:
                return None
            channels, dst = area["channels"], area["dst"]
            temp = os.path.join(cls.SHM, "oppo-music-dr-%d.dff" % os.getpid())
            block = 3 * 2822400 // 8
            args_af = ("asetnsamples=n=%d:p=0,astats=metadata=1:reset=1:measure_overall=none:measure_perchannel=Peak_level+RMS_level,"
                       "ametadata=print:file=-" % block)
            results = []
            for start, length in area["tracks"]:
                cls.wait_while_playing()
                peaks, rms = collections.defaultdict(list), collections.defaultdict(list)
                pending, size = [], 0

                def flush():
                    with open(temp, "wb") as f:
                        f.write(dff(channels, dst, pending))
                    try:
                        out = subprocess.run([cls.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "iff", "-i", temp,
                                              "-map", "0:a:0", "-af", args_af, "-f", "null", "-"], capture_output=True, timeout=1800,
                                             preexec_fn=lambda: os.nice(15)).stdout.decode("ascii", "replace")
                    finally:
                        try:
                            os.remove(temp)
                        except OSError:
                            pass
                    cls.levels(out, peaks, rms)

                for frame in img.frames(start, length):
                    pending.append(frame)
                    size += len(frame)
                    # whole 3-second blocks (225 frames), about 16 MB at most in memory
                    if len(pending) % 225 == 0 and size >= 16 * 1024 * 1024:
                        cls.wait_while_playing()
                        flush()
                        pending, size = [], 0
                if pending:
                    flush()
                results.append(cls.value(peaks, rms, channels))
            return results
        finally:
            img.close()

    @classmethod
    def state(cls):
        return {"available": bool(cls.ffmpeg), "running": cls.running, "done": cls.done, "total": cls.total,
                "current": cls.current, "error": cls.error, "paused": cls.running and cls.paused}

    @classmethod
    def ensure_ffmpeg(cls):
        if cls.ffmpeg:
            return True
        if not os.path.exists("/sbin/apk") or os.geteuid() != 0:
            cls.error = "ffmpeg_missing"
            return False
        log("installing ffmpeg in the container (once) for the dynamic range…")
        try:
            subprocess.run(["/sbin/apk", "add", "--no-cache", "--quiet", "ffmpeg"], check=True, timeout=600,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except (OSError, subprocess.SubprocessError) as ex:
            log("ffmpeg could not be installed:", repr(ex))
            cls.error = "ffmpeg_install_failed"
            return False
        cls.ffmpeg = shutil.which("ffmpeg")
        return bool(cls.ffmpeg)

    @classmethod
    def measure(cls, path):
        """Runs ffmpeg on a file and computes its DR (float), or None."""
        info = audio_info(path)
        rate, channels = info.get("rate") or 0, info.get("channels") or 0
        ext = os.path.splitext(path)[1].lower()
        if ext in (".dsf", ".dff") and rate:
            rate //= 8                       # ffmpeg's DSD decoders give PCM at a 1/8 of the DSD rate
        args = [cls.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", path, "-map", "0:a:0"]
        if not rate:
            rate = 48000
            args += ["-ar", str(rate)]
        block = 3 * rate
        args += ["-af", "asetnsamples=n=%d:p=0,astats=metadata=1:reset=1:measure_overall=none:measure_perchannel=Peak_level+RMS_level,"
                        "ametadata=print:file=-" % block, "-f", "null", "-"]
        peaks, rms = collections.defaultdict(list), collections.defaultdict(list)
        try:
            out = subprocess.run(args, capture_output=True, timeout=1800, preexec_fn=lambda: os.nice(15)).stdout.decode("ascii", "replace")
        except (OSError, subprocess.SubprocessError) as ex:
            log("DR: ffmpeg failed on", path, repr(ex))
            return None
        cls.levels(out, peaks, rms)
        return cls.value(peaks, rms, channels)

    @classmethod
    def start(cls):
        if not SETTINGS.get("dr_analysis", True):
            return False
        with cls.lock:
            if cls.running:
                cls.pending = True        # a run paused for hours must still measure what was added meanwhile
                return False
            cls.running, cls.pending = True, False
        threading.Thread(target=cls._run, daemon=True).start()
        return True

    paused = pending = busy_seen = False
    checked_at = 0.0

    @classmethod
    def playing(cls):
        """Should the measure wait? A play request less than 2 minutes ago, or the player busy: polled at most
        every 30 s, reusing the status the page or the app keep fresh (no polling of an idle player for nothing)."""
        if time.time() - OPPO.play_requested < 120:
            return True
        if time.time() - cls.checked_at < 30:
            return cls.busy_seen
        st = OPPO.status if OPPO.status and time.time() - OPPO.status_at < 30 else None
        if st is None:
            try:
                st = OPPO.get_status()
            except Exception:
                st = {}
        cls.checked_at, cls.busy_seen = time.time(), (st or {}).get("state") in Oppo.BUSY
        return cls.busy_seen

    @classmethod
    def wait_while_playing(cls):
        """The measure reads the music disk at full speed. On 2026-11-22 it slowed a disc image start over DLNA
        past the 40 s limit (76 requests instead of 34): wait while the OPPO plays, and for 2 minutes after a
        play request. A player in standby does not hold it up."""
        while cls.playing():
            if not cls.paused:
                log("DR: paused while the OPPO plays")
            cls.paused = True
            time.sleep(30)
            cls.checked_at = 0            # ask again after each wait
        if cls.paused:
            log("DR: resuming, the OPPO plays nothing")
        cls.paused = False

    @classmethod
    def _run(cls):
        try:
            if not cls.ensure_ffmpeg():
                with cls.lock:
                    cls.running = False
                return
            while True:
                cls.pending = False
                cls.error = None
                with LIB.lock:
                    files = [os.path.join(MUSIC_ROOT, a["dir"], t["file"]) for a in LIB.albums.values() for t in a["tracks"]]
                    images = [os.path.join(MUSIC_ROOT, a["dir"], d["file"]) for a in LIB.albums.values() for d in a["discs"]]
                data = cls.load()
                todo = [(f, False) for f in files if cls.key(f) and cls.key(f) not in data] \
                    + [(f, True) for f in images if cls.key(f) and cls.key(f) not in data]
                cls.done, cls.total = 0, len(todo)
                if todo:
                    log("DR: measuring %d file(s) and disc image(s)" % len(todo))
                started, last_save = time.time(), time.time()
                for path, image in todo:
                    cls.wait_while_playing()
                    cls.current = os.path.relpath(path, MUSIC_ROOT)
                    k0 = cls.key(path)            # before: the measure can pause for hours inside an image
                    try:
                        tagged = None if image else audio_info(path).get("dr")
                        entry = {"tracks": cls.measure_sacd(path)} if image else {"dr": tagged if tagged is not None else cls.measure(path)}
                    except (OSError, ValueError, subprocess.SubprocessError) as ex:
                        log("DR: cannot measure", path, repr(ex))
                        entry = {"tracks": None} if image else {"dr": None}
                    k = cls.key(path)
                    if k != k0:
                        log("DR: %s changed while it was measured, measuring it again" % cls.current)
                        with cls.lock:
                            cls.pending = True    # the run loops and takes the new file
                        k = None
                    if k:
                        with cls.lock:
                            data[k] = entry | {"at": int(time.time())}
                    cls.done += 1
                    if image or time.time() - last_save > 30:
                        cls.save()
                        LIB.refresh_dr()            # an album shows its DR as soon as all its tracks are measured
                        last_save = time.time()
                if todo:
                    cls.save()
                    log("DR: %d file(s) and disc image(s) measured in %d s" % (len(todo), time.time() - started))
                LIB.refresh_dr()
                with cls.lock:
                    if not cls.pending:
                        cls.running = False   # under the lock: a start() after this begins a new run
                        break
        except Exception as ex:
            log("DR analysis failed:", repr(ex))
            cls.error = str(ex)
            with cls.lock:
                cls.running = False
        finally:
            cls.current = ""              # running is cleared above: never over a run started meanwhile


# ------------------------------------------------------------------------------------ artist pages

class Artists:
    """Presentation of the artists: identity, dates and places, genres, links (MusicBrainz), biography (Wikipedia
    in French and English, TheAudioDB as a fallback), portrait and wide photo (TheAudioDB, else Wikipedia).
    Kept in DATA_DIR/artists (one JSON and its pictures per artist), fetched when a page is first opened and in
    the background after each scan. Only names and MusicBrainz ids are sent."""
    DIR = os.path.join(DATA_DIR, "artists")
    AUDIODB = "https://www.theaudiodb.com/api/v1/json/123/"   # public free key
    lock, warming, fetching = threading.Lock(), False, set()

    @classmethod
    def path(cls, artist_id, ext="json"):
        return os.path.join(cls.DIR, "%s.%s" % (artist_id, ext))

    @classmethod
    def cached(cls, artist_id):
        try:
            with open(cls.path(artist_id), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    @classmethod
    def has_photo(cls, artist_id):
        return os.path.isfile(cls.path(artist_id, "photo.jpg"))

    @classmethod
    def _json(cls, url, timeout=20):
        return json.loads(Covers._get(url, timeout=timeout))

    @classmethod
    def _image(cls, url, target, size):
        """Downloads a picture to target (JPEG, at most size px wide with Pillow)."""
        try:
            data = Covers._get(url, timeout=40, accept="image/*")
        except OSError as ex:
            log("picture download failed:", url, repr(ex))
            return False
        if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n" or data[8:12] == b"WEBP"):
            log("not a picture:", url, data[:16])
            return False
        if Thumbs.PIL is not None:
            try:
                import io
                with Thumbs.PIL.open(io.BytesIO(data)) as img:
                    img = img.convert("RGB")
                    img.thumbnail((size, size))
                    img.save(target, "JPEG", quality=88)
                return True
            except Exception as ex:
                log("picture not usable:", url, repr(ex))
                return False
        with open(target, "wb") as f:
            f.write(data)
        return True

    @classmethod
    def candidates(cls, name):
        try:
            # no field: the name, the sort name and the aliases ("Jean-Sébastien Bach" finds Johann Sebastian Bach)
            data = cls._json("https://musicbrainz.org/ws/2/artist/?fmt=json&limit=10&query=" + urllib.parse.quote('"%s"' % name.replace('"', " ")))
        except (OSError, ValueError) as ex:
            return {"error": "musicbrainz_unreachable", "detail": str(ex), "results": []}
        return {"results": [{"id": a.get("id"), "name": a.get("name"), "type": a.get("type") or "", "country": a.get("country") or "",
                             "disambiguation": a.get("disambiguation") or "", "score": int(a.get("score") or 0),
                             "begin": (a.get("life-span") or {}).get("begin") or "", "end": (a.get("life-span") or {}).get("end") or ""}
                            for a in data.get("artists") or []]}

    SEARCH = 4          # version of the search: artists not found (or without a photo) are looked up again

    @classmethod
    def search(cls, name, titles=()):
        """MusicBrainz id of an artist. First the artist who published one of their albums of the library, with
        the same or a very close name: this finds "Eagles" for "The Eagles" (not a 1960s group of that name) and
        "Alice in Chains" for a misspelt "Alice in Chain". Else the name, then without a leading "The". None, or
        {"error": …} when MusicBrainz cannot be reached."""
        bare = re.sub(r"^the\s+", "", name.replace("_", " "), flags=re.I).strip()
        want = {title_key(name), title_key(bare)}
        words = re.findall(r"[^\W_]+", bare)
        for title in list(titles)[:3]:
            short = AlbumInfo.search_titles(title)[-1]
            q = 'releasegroup:"%s"' % short.replace('"', " ") + (" AND artist:(%s)" % " ".join(words) if words else "")
            try:
                data = cls._json("https://musicbrainz.org/ws/2/release-group/?fmt=json&limit=25&query=" + urllib.parse.quote(q))
            except (OSError, ValueError) as ex:
                return {"error": "musicbrainz_unreachable", "detail": str(ex)}
            best = None
            for g in data.get("release-groups") or []:
                if int(g.get("score") or 0) < 80 or title_key(g.get("title")) != title_key(short):
                    continue
                for credit in g.get("artist-credit") or []:
                    a = credit.get("artist") or {}
                    key = title_key(a.get("name"))
                    ratio = 1.0 if key in want else difflib.SequenceMatcher(None, key, title_key(bare)).ratio()
                    if a.get("id") and ratio >= 0.8 and (best is None or ratio > best[0]):
                        best = (ratio, a["id"])
            if best:
                return best[1]
        for query in [name] + ([bare] if bare.casefold() != name.casefold() else []):
            found = cls.candidates(query)
            if found.get("error"):
                return {"error": found["error"], "detail": found.get("detail", "")}
            close = [a for a in found.get("results", []) if a["score"] >= 90]
            exact = [a for a in close if title_key(a["name"]) in want]
            if exact or close:
                return (exact or close)[0]["id"]
        return None

    @classmethod
    def to_look_up(cls, artist, info):
        """Never looked up; or not chosen by hand and either found without a photo by an older search (maybe the
        wrong artist), or not found a month ago."""
        if info is None:
            return True
        if info.get("chosen"):
            return False
        return (info.get("v") != cls.SEARCH and not info.get("photo")) or (
            not info.get("mbid") and time.time() - info.get("fetchedAt", 0) > 30 * 86400)

    @classmethod
    def wiki_intro(cls, lang, title):
        try:
            data = cls._json("https://%s.wikipedia.org/w/api.php?action=query&prop=extracts&exintro=1&explaintext=1&redirects=1&format=json&titles=%s"
                             % (lang, urllib.parse.quote(title)))
        except (OSError, ValueError):
            return None
        for page in (data.get("query") or {}).get("pages", {}).values():
            text = (page.get("extract") or "").strip()
            if text:
                return {"text": text, "source": "Wikipedia", "url": "https://%s.wikipedia.org/wiki/%s" % (lang, urllib.parse.quote(page.get("title", title).replace(" ", "_")))}
        return None

    @classmethod
    def fetch(cls, artist, mbid=None):
        """Looks the artist up and keeps what was found. mbid: the MusicBrainz artist chosen by the user."""
        os.makedirs(cls.DIR, exist_ok=True)
        old = cls.cached(artist["id"]) or {}
        mbid = mbid or old.get("chosen")
        if not mbid:
            titles = [a["title"] for a in (LIB.album(i) for i in artist.get("albums") or []) if a]
            mbid = cls.search(artist["name"], titles)
            if isinstance(mbid, dict):       # MusicBrainz unreachable or limiting: nothing kept, tried again later
                log("artist info: MusicBrainz unreachable for", artist["name"], mbid.get("detail", ""))
                return (old or {"name": artist["name"]}) | {"error": mbid["error"]}
        info = {"name": artist["name"], "fetchedAt": int(time.time()), "chosen": old.get("chosen"), "mbid": mbid, "v": cls.SEARCH}
        if mbid:
            try:
                mb = cls._json("https://musicbrainz.org/ws/2/artist/%s?fmt=json&inc=url-rels+genres" % mbid)
            except (OSError, ValueError) as ex:
                log("artist info: MusicBrainz unreachable for", artist["name"], repr(ex))
                return (old or {"name": artist["name"]}) | {"error": "musicbrainz_unreachable"}
            span = mb.get("life-span") or {}
            info.update({"mbName": mb.get("name"), "type": mb.get("type") or "", "disambiguation": mb.get("disambiguation") or "",
                         "begin": span.get("begin") or "", "end": span.get("end") or "", "ended": bool(span.get("ended")),
                         "area": (mb.get("area") or {}).get("name") or "", "beginArea": (mb.get("begin-area") or {}).get("name") or "",
                         "genres": [g["name"] for g in sorted(mb.get("genres") or [], key=lambda g: -(g.get("count") or 0))][:10]})
            links, wikidata = {}, None
            for rel in mb.get("relations") or []:
                url = (rel.get("url") or {}).get("resource") or ""
                if rel.get("type") == "official homepage" and "official" not in links:
                    links["official"] = url
                elif rel.get("type") in ("discogs", "allmusic"):
                    links[rel["type"]] = url
                elif rel.get("type") == "wikidata":
                    wikidata = url.rstrip("/").rsplit("/", 1)[-1]
            bios, wiki_image = {}, None
            if wikidata:
                try:
                    entity = cls._json("https://www.wikidata.org/wiki/Special:EntityData/%s.json" % wikidata)["entities"][wikidata]
                except (OSError, ValueError, KeyError):
                    entity = {}
                for lang in ("fr", "en"):
                    title = ((entity.get("sitelinks") or {}).get(lang + "wiki") or {}).get("title")
                    if title:
                        bio = cls.wiki_intro(lang, title)
                        if bio:
                            bios[lang] = bio
                            links.setdefault("wikipedia", bio["url"])
                images = [c["mainsnak"]["datavalue"]["value"] for c in (entity.get("claims") or {}).get("P18", [])
                          if (c.get("mainsnak") or {}).get("datavalue")]
                if images:
                    wiki_image = "https://commons.wikimedia.org/wiki/Special:FilePath/%s?width=1000" % urllib.parse.quote(images[0].replace(" ", "_"))
            try:
                adb = (cls._json(cls.AUDIODB + "artist-mb.php?i=" + mbid).get("artists") or [{}])[0] or {}
            except (OSError, ValueError, TypeError):
                adb = {}
            for lang, key in (("fr", "strBiographyFR"), ("en", "strBiographyEN")):
                if lang not in bios and (adb.get(key) or "").strip():
                    bios[lang] = {"text": adb[key].strip(), "source": "TheAudioDB", "url": "https://www.theaudiodb.com/artist/%s" % adb.get("idArtist", "")}
            info["bio"], info["links"] = bios, links
            if not os.path.isfile(cls.path(artist["id"], "custom.jpg")):
                # portrait: TheAudioDB, else Wikipedia, else the wide photo (shown cropped, in a circle); the next
                # one when a download fails
                sources = [adb.get("strArtistThumb"), wiki_image, adb.get("strArtistFanart"), adb.get("strArtistWideThumb")]
                info["photo"] = any(url and cls._image(url, cls.path(artist["id"], "photo.jpg"), 900) for url in sources)
            fanart = adb.get("strArtistFanart") or adb.get("strArtistWideThumb")
            info["fanart"] = bool(fanart) and cls._image(fanart, cls.path(artist["id"], "fanart.jpg"), 1920)
        tmp = cls.path(artist["id"], "json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(info, f, ensure_ascii=False)
        os.replace(tmp, cls.path(artist["id"]))
        log("artist info:", artist["name"], "->", mbid or "not found", "| bio:", ",".join(info.get("bio") or {}) or "-",
            "| photo:", "yes" if info.get("photo") else "no", "| wide photo:", "yes" if info.get("fanart") else "no")
        return info

    @classmethod
    def get(cls, artist, refresh=False, mbid=None):
        info = cls.cached(artist["id"])
        if cls.to_look_up(artist, info) or refresh or mbid:
            with cls.lock:
                if artist["id"] in cls.fetching:
                    return info or {"name": artist["name"], "pending": True}
                cls.fetching.add(artist["id"])
            try:
                info = cls.fetch(artist, mbid)
            finally:
                cls.fetching.discard(artist["id"])
        return info


# ------------------------------------------------------------------------------------ album information

CREDIT_GROUPS = (
    ("performers", ("conductor", "performing orchestra", "chorus master", "concertmaster", "vocal", "instrument", "performer")),
    ("writing", ("composer", "lyricist", "writer", "librettist", "arranger", "orchestrator", "instrument arranger",
                 "vocal arranger", "translator")),
    ("production", ("producer", "recording", "engineer", "audio", "sound", "balance", "mix", "mastering", "remixer",
                    "programming", "editor")),
    ("artwork", ("art direction", "design/illustration", "design", "graphic design", "illustration", "photography",
                 "artwork", "liner notes", "booklet editor", "creative direction")),
)
CREDIT_ORDER = {role: (g, i) for g, (name, roles) in enumerate(CREDIT_GROUPS) for i, role in enumerate(roles)}
CREDIT_GROUP = {role: name for name, roles in CREDIT_GROUPS for role in roles}
CREDIT_MODIFIERS = {"additional", "guest", "minor", "solo", "task", "primary"}
# MusicBrainz adds the family of an instrument ("drums (drum set)" and "membranophone"): the family is dropped
INSTRUMENT_FAMILIES = {"membranophone", "idiophone", "chordophone", "aerophone", "electrophone", "plucked string instruments",
                       "bowed string instruments", "wind instruments", "brass instruments", "woodwind instruments",
                       "keyboard instruments", "percussion instruments", "string instruments"}
STUDIO_RELS = ("recorded at", "mixed at", "engineered at", "remixed at", "mastered at", "produced at", "edited at")


def track_ranges(labels, order):
    """Track labels as ranges in album order: "1–4, 6" (single disc) or "1.1–1.3, 2.4"."""
    idx = sorted({order.index(x) for x in labels if x in order})
    if not idx:
        return ""
    runs, start, prev = [], idx[0], idx[0]
    for i in idx[1:]:
        if i != prev + 1:
            runs.append((start, prev))
            start = i
        prev = i
    runs.append((start, prev))
    return ", ".join(order[a] if a == b else "%s%s%s" % (order[a], "–" if b > a + 1 else ", ", order[b]) for a, b in runs)


class AlbumInfo:
    """What MusicBrainz, Wikidata and Wikipedia say about an album: the release (label, catalog number, date,
    country, medium), the credits (performers, composers, production, artwork: from the release, its recordings
    and their works), the studios, and an introduction (Wikipedia in French, else English; TheAudioDB as a
    fallback). The release is the one chosen with "Identify", else the best match of a search (title, artist,
    number of tracks, SACD medium for disc images). Kept in DATA_DIR/albums/<album id>.json; only titles,
    names and MusicBrainz ids are sent."""
    DIR = os.path.join(DATA_DIR, "albums")
    INC = ("artist-credits+labels+recordings+release-groups+artist-rels+place-rels+url-rels+work-rels"
           "+recording-level-rels+work-level-rels+release-group-level-rels")
    lock, fetching, memo = threading.Lock(), set(), {}
    SEARCH = 5                                   # version of the search: albums not found are looked up again

    @classmethod
    def path(cls, album_id):
        return os.path.join(cls.DIR, album_id + ".json")

    @classmethod
    def cached(cls, album_id):
        try:
            with open(cls.path(album_id), encoding="utf-8") as f:
                info = json.load(f)
        except (OSError, ValueError):
            info = None
        cls.memo[album_id] = (info or {}).get("composers") or []
        return info

    @classmethod
    def composers_of(cls, album_id):
        """Composers MusicBrainz gives for the album (its works), read once."""
        if album_id not in cls.memo:
            cls.cached(album_id)
        return cls.memo.get(album_id) or []

    @staticmethod
    def our_counts(album):
        if album["discs"]:
            return [len(disc_tracks(album, i)) for i in range(len(album["discs"]))]
        return [len(album["tracks"])]

    @staticmethod
    def search_titles(title, artist=""):
        """The album title as found, then cleaned of what folder names add (2026-11-29, 44 SACDs not found): a year
        before ("1981 - Speak & Spell") or after ("The Division Bell 1994", "461 Ocean Boulevard. 2004 SACD"), a disc
        number ("· Disc1", "The Lamb Lies Down on Broadway 2"), the artist's name ("Eric Clapton-Slowhand"), and
        symbols without spaces ("Genius+Soul=Jazz"); then without what follows a dash or is in brackets ("Brothers
        In Arms - 20th Anniversary Edition" -> "Brothers In Arms")."""
        t = unicodedata.normalize("NFKC", title)
        t = t.translate(str.maketrans("АВЕКМНОРСТХаеосрх", "ABEKMHOPCTXaeocpx"))        # look-alike Cyrillic letters
        if artist:
            t = re.sub(r"^\s*" + re.escape(artist) + r"\s*[-\u2013:]\s*", "", t, flags=re.I)
        t = re.sub(r"^\s*(19|20)\d\d\s*[-\u2013.]\s+", "", t)
        t = re.sub(r"^\s*\d{1,2}\s*[-.)]?\s+(?=[^\W\d])", "", t)                         # "1 Emergency On Planet Earth"
        t = re.sub(r"\s*[\u00b7|]\s*(disc|cd|disque)\s*\d+\s*$", "", t, flags=re.I)
        t = re.sub(r"\s+(19|20)\d\d\s*[-\u2013]\s*(19|20)\d\d\s*$", "", t)            # "... 1981-1996"
        t = re.sub(r"[\s.,]+((19|20)\d\d)?\s*(sacd|hybrid|remaster(ed)?|mch|multichannel)?\s*$", "", t, flags=re.I) if re.search(r"[\s.,]((19|20)\d\d|sacd)\s*$", t, re.I) else t
        t = re.sub(r"\s+\d\s*$", "", t)                                                # "... Broadway 2"
        t = re.sub(r"\s*([+=&])\s*", r" \1 ", t).strip()
        clean = re.sub(r"\s+", " ", t).strip()
        short = re.sub(r"\s*[\(\[\{].*?[\)\]\}]", "", clean).strip()
        short = re.split(r"\s+[-\u2013:]\s+", short)[0].strip()
        out = []
        for x in (title, clean, short):
            if x and x.casefold() not in [y.casefold() for y in out]:
                out.append(x)
        return out

    @classmethod
    def find(cls, album):
        """Best MusicBrainz release for the album, or None. OSError / ValueError: MusicBrainz unreachable.
        Order: the disc's catalog number (SACD), then the album's own metadata (FLAC/DSF tags ALBUM + ALBUMARTIST,
        SACD master text), then the folder names (cleaned). A MusicBrainz id in the tags is used before (fetch)."""
        meta = album.get("meta") or {}
        if meta.get("catalog"):
            found = cls._find_catno(album, meta["catalog"])
            if found:
                return found
        tries = []
        if meta.get("title") and meta.get("artist"):
            tries.append(dict(album, title=meta["title"], artist=meta["artist"]))
        tries.append(album)
        for which in tries:
            for query_title in cls.search_titles(which["title"], which["artist"]):
                found = cls._find(which, query_title)
                if found:
                    return found
        return None

    @classmethod
    def _find_catno(cls, album, catalog):
        """The release with this catalog number, when its artist or title matches the album (by folder or metadata)."""
        meta = album.get("meta") or {}
        artists = {title_key(x) for x in (album["artist"], meta.get("artist")) if x} - {""}
        titles = {title_key(x) for x in (album["title"], meta.get("title")) if x} - {""}
        ours = cls.our_counts(album)
        flat = re.sub(r"[\s-]+", "", catalog).casefold()
        barcode = flat.isdigit() and 12 <= len(flat) <= 14      # many SACDs store their EAN / UPC there
        queries = ['barcode:%s' % flat] + (['barcode:%s' % flat[1:]] if len(flat) == 13 and flat[0] == "0" else []) if barcode \
            else list(dict.fromkeys(['catno:"%s"' % catalog.replace('"', " "), 'catno:"%s"' % flat]))
        for query in queries:
            data = json.loads(Covers._get("https://musicbrainz.org/ws/2/release/?fmt=json&limit=10&query=" + urllib.parse.quote(query)))
            for r in data.get("releases") or []:
                if barcode:
                    if (r.get("barcode") or "").lstrip("0") != flat.lstrip("0"):
                        continue
                else:
                    cats = {re.sub(r"[\s-]+", "", (li.get("catalog-number") or "")).casefold() for li in r.get("label-info") or []}
                    if flat not in cats:
                        continue
                a, t = title_key(mb_artist(r.get("artist-credit"))), title_key(r.get("title"))
                counts = [m.get("track-count") or 0 for m in r.get("media") or []]
                if (any(x and (x in a or a in x) for x in artists) or any(x and (x in t or t in x) for x in titles)
                        or counts == ours or (len(ours) == 1 and sum(counts) == ours[0])):
                    return r["id"]
        return None

    @classmethod
    def _find(cls, album, query_title):
        q = 'release:"%s" AND artist:"%s"' % (query_title.replace('"', " "), album["artist"].replace('"', " "))
        data = json.loads(Covers._get("https://musicbrainz.org/ws/2/release/?fmt=json&limit=25&query=" + urllib.parse.quote(q)))
        keys = {title_key(x) for x in (album["title"], query_title)} - {""}
        artist, ours = title_key(album["artist"]), cls.our_counts(album)
        sacd, bluray = album["format"] == "SACD", "Blu-ray Audio" in (album.get("tags") or [])
        best, best_rank = None, None
        for r in data.get("releases") or []:
            t, a = title_key(r.get("title")), title_key(mb_artist(r.get("artist-credit")))
            if int(r.get("score") or 0) < 80 or not t or not a or not keys or not artist:
                continue
            if not any(t == k or t.startswith(k + " ") or k.startswith(t + " ") for k in keys):
                continue
            if not (artist in a or a in artist):
                continue
            media = r.get("media") or []
            counts = [m.get("track-count") or 0 for m in media]
            formats = " ".join(m.get("format") or "" for m in media).lower()
            rank = (counts == ours or (len(ours) == 1 and sum(counts) == ours[0]),
                    ("sacd" in formats) if sacd else ("blu-ray" in formats) if bluray else ("cd" in formats or "digital" in formats),
                    t in keys, (r.get("status") or "") == "Official", int(r.get("score") or 0))
            if best_rank is None or rank > best_rank:
                best, best_rank = r, rank
        return best["id"] if best else None

    @classmethod
    def save(cls, album_id, info):
        os.makedirs(cls.DIR, exist_ok=True)
        tmp = cls.path(album_id) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(info, f, ensure_ascii=False)
        os.replace(tmp, cls.path(album_id))
        cls.memo[album_id] = info.get("composers") or []

    @classmethod
    def fetch(cls, album, release=None):
        old = cls.cached(album["id"]) or {}
        query = album["artist"] + " | " + album["title"]
        chosen = bool(release)
        if not release and old.get("chosen"):
            release, chosen = old.get("release"), True
        if not release and album.get("mbRelease"):
            release = album["mbRelease"]                  # MusicBrainz id in the tags (Picard)
        if not release:
            try:
                release = cls.find(album)
            except (OSError, ValueError) as ex:
                log("album info: MusicBrainz unreachable for", album["artist"], "-", album["title"], repr(ex))
                return (old or {}) | {"error": "musicbrainz_unreachable"}
            if not release:
                info = {"notFound": True, "query": query, "fetchedAt": int(time.time()), "v": cls.SEARCH}
                cls.save(album["id"], info)
                log("album info:", album["artist"], "-", album["title"], "-> not found on MusicBrainz")
                return info
        try:
            r = json.loads(Covers._get("https://musicbrainz.org/ws/2/release/%s?fmt=json&inc=%s" % (release, cls.INC), timeout=40))
        except (OSError, ValueError) as ex:
            log("album info: MusicBrainz unreachable for", album["artist"], "-", album["title"], repr(ex))
            return (old or {}) | {"error": "musicbrainz_unreachable"}
        info = cls.parse(r)
        info.update({"release": release, "chosen": chosen, "query": query, "fetchedAt": int(time.time())})
        info["about"], links = cls.about(info.get("group"), r.get("release-group") or {})
        info["links"] = links | {"musicbrainz": "https://musicbrainz.org/release/" + release}
        cls.save(album["id"], info)
        log("album info:", album["artist"], "-", album["title"], "->", release, "| credits:", sum(len(c["people"]) for c in info["credits"]),
            "| about:", ",".join(info["about"]) or "-", "| composers:", len(info["composers"]))
        return info

    @classmethod
    def parse(cls, r):
        group = r.get("release-group") or {}
        media = r.get("media") or []
        order = ["%d" % (t + 1) if len(media) == 1 else "%d.%d" % (m + 1, t + 1)
                 for m, medium in enumerate(media) for t in range(len(medium.get("tracks") or []))]
        found, studios = {}, []                  # (role, detail, name) -> track labels (None: the whole release)
        composers = collections.Counter()
        track_composers = []

        def add(rel, label):
            role = rel.get("type") or ""
            name = (rel.get("artist") or {}).get("name") or ""
            if not role or not name:
                return
            attrs = [a for a in rel.get("attributes") or [] if a not in CREDIT_MODIFIERS]
            if role in ("instrument", "vocal") and attrs:
                details = [a for a in attrs if a not in INSTRUMENT_FAMILIES] or attrs
            else:
                details = [" ".join(attrs)] if attrs and role not in ("instrument", "vocal") else [""]
            for detail in details:
                key = (role, detail, name)
                if label is None:
                    found[key] = None
                elif found.get(key, ()) is not None:
                    found.setdefault(key, set()).add(label)

        def place(rel):
            name = (rel.get("place") or {}).get("name")
            if rel.get("type") in STUDIO_RELS and name and name not in studios:
                studios.append(name)

        for rel in r.get("relations") or []:
            if rel.get("target-type") == "artist":
                add(rel, None)
            elif rel.get("target-type") == "place":
                place(rel)
        i = 0
        for medium in media:
            per_medium = []
            for tr in medium.get("tracks") or []:
                label, names = order[i], []
                i += 1
                for rel in (tr.get("recording") or {}).get("relations") or []:
                    kind = rel.get("target-type")
                    if kind == "artist":
                        add(rel, label)
                    elif kind == "place":
                        place(rel)
                    elif kind == "work" and rel.get("type") == "performance":
                        for wrel in (rel.get("work") or {}).get("relations") or []:
                            if wrel.get("target-type") == "artist":
                                add(wrel, label)
                                who = (wrel.get("artist") or {}).get("name")
                                if wrel.get("type") == "composer" and who and who not in names:
                                    names.append(who)
                per_medium.append(names)
                composers.update(names)
            track_composers.append(per_medium)
        # Composers known only as "writer" (songs): used when no work gives a composer.
        if not composers:
            for (role, detail, name), labels in found.items():
                if role == "writer":
                    composers[name] += len(labels) if labels else len(order)
        whole = set(order)
        credits = {}
        for (role, detail, name), labels in found.items():
            entry = credits.setdefault((role, detail), {"group": CREDIT_GROUP.get(role, "other"), "role": role, "detail": detail, "people": []})
            covered = labels is None or labels >= whole
            entry["people"].append({"name": name, "tracks": "" if covered else track_ranges(labels, order),
                                    "n": len(order) if covered else len(labels)})
        for entry in credits.values():
            entry["people"].sort(key=lambda p: (-p["n"], p["name"].casefold()))
            for p in entry["people"]:
                del p["n"]
        ranked = sorted(credits.values(), key=lambda e: (CREDIT_ORDER.get(e["role"], (9, 99)), -len(e["people"]), e["detail"]))
        labels = []
        for li in r.get("label-info") or []:
            name = (li.get("label") or {}).get("name") or ""
            if name and not any(x["name"] == name and x["catalog"] == (li.get("catalog-number") or "") for x in labels):
                labels.append({"name": name, "catalog": li.get("catalog-number") or ""})
        formats = []
        for m in media:
            f = m.get("format") or ""
            if f and f not in formats:
                formats.append(f)
        return {"group": group.get("id"), "title": r.get("title") or "", "artist": mb_artist(r.get("artist-credit")),
                "date": r.get("date") or "", "country": r.get("country") or "", "originalDate": group.get("first-release-date") or "",
                "type": group.get("primary-type") or "", "medium": " + ".join(formats), "labels": labels, "studios": studios,
                "credits": ranked, "composers": [n for n, _ in composers.most_common()],
                "trackComposers": track_composers}

    @classmethod
    def about(cls, group_id, group):
        """Introduction of the album (Wikipedia from the release group's Wikidata item, else TheAudioDB) and links."""
        about, links, wikidata = {}, {}, None
        for rel in group.get("relations") or []:
            url = (rel.get("url") or {}).get("resource") or ""
            if rel.get("type") == "wikidata":
                wikidata = url.rstrip("/").rsplit("/", 1)[-1]
            elif rel.get("type") in ("discogs", "allmusic") and rel["type"] not in links:
                links[rel["type"]] = url
        if wikidata:
            try:
                entity = Artists._json("https://www.wikidata.org/wiki/Special:EntityData/%s.json" % wikidata)["entities"][wikidata]
            except (OSError, ValueError, KeyError):
                entity = {}
            for lang in ("fr", "en"):
                title = ((entity.get("sitelinks") or {}).get(lang + "wiki") or {}).get("title")
                if title:
                    text = Artists.wiki_intro(lang, title)
                    if text:
                        about[lang] = text
                        links.setdefault("wikipedia", text["url"])
        if group_id and not about:
            try:
                adb = (Artists._json(Artists.AUDIODB + "album-mb.php?i=" + group_id).get("album") or [{}])[0] or {}
            except (OSError, ValueError, TypeError):
                adb = {}
            for lang, key in (("fr", "strDescriptionFR"), ("en", "strDescriptionEN")):
                if (adb.get(key) or "").strip():
                    about[lang] = {"text": adb[key].strip(), "source": "TheAudioDB",
                                   "url": "https://www.theaudiodb.com/album/%s" % adb.get("idAlbum", "")}
        return about, links

    @classmethod
    def to_look_up(cls, album, info):
        """Never looked up, or not found but worth another try: renamed since, the search changed, a month later."""
        if info is None:
            return True
        return bool(info.get("notFound")) and (info.get("query") != album["artist"] + " | " + album["title"]
                                               or info.get("v") != cls.SEARCH or time.time() - info.get("fetchedAt", 0) > 30 * 86400)

    @classmethod
    def get(cls, album, refresh=False, release=None):
        info = cls.cached(album["id"])
        if cls.to_look_up(album, info) or refresh or release:
            with cls.lock:
                if album["id"] in cls.fetching:
                    return info or {"pending": True}
                cls.fetching.add(album["id"])
            try:
                info = cls.fetch(album, release)
            finally:
                cls.fetching.discard(album["id"])
            if info and not info.get("error"):
                LIB.refresh_people()
        return info


# ------------------------------------------------------------------------------------ lyrics

class Lyrics:
    """Lyrics of a track from LRCLIB (lrclib.net: free, no account), synced (LRC) when available. Only the
    title, artist, album and duration are sent. Kept in DATA_DIR/lyrics; a track without lyrics is asked again
    after two weeks."""
    DIR = os.path.join(DATA_DIR, "lyrics")
    URL = "https://lrclib.net/api/"
    LRC_RE = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")

    @staticmethod
    def describe(album, disc, n):
        """Title, artist and duration of a track (with the edits)."""
        if disc is not None:
            tracks = disc_tracks(album, disc)
            if not 0 < n <= len(tracks):
                return None
            t = tracks[n - 1]
            return {"title": t.get("title") or "", "artist": t.get("performer") or album["artist"], "duration": t.get("duration")}
        if not 0 < n <= len(album["tracks"]):
            return None
        tr = album["tracks"][n - 1]
        tag = audio_info(os.path.join(MUSIC_ROOT, album["dir"], tr["file"]))
        title = (Edits.get(album["id"]).get("tracks") or {}).get("f:%d" % n) or tag.get("title") or tr["title"]
        return {"title": title, "artist": tag.get("artist") or album["artist"], "duration": tag.get("duration")}

    @classmethod
    def parse_lrc(cls, text):
        lines = []
        for raw in (text or "").splitlines():
            stamps = cls.LRC_RE.findall(raw)
            words = cls.LRC_RE.sub("", raw).strip()
            for m, s in stamps:
                lines.append([round(int(m) * 60 + float(s.replace(":", ".")), 2), words])
        return sorted(lines, key=lambda x: x[0]) or None

    @classmethod
    def get(cls, album, disc, n):
        track = cls.describe(album, disc, n)
        if not track or not track["title"]:
            return {"found": False}
        key = "%s-%s-%d" % (album["id"], "f" if disc is None else "d%d" % disc, n)
        path = os.path.join(cls.DIR, key + ".json")
        try:
            with open(path, encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("title") == track["title"] and (cached.get("found") or time.time() - cached.get("at", 0) < 14 * 86400):
                return cached
        except (OSError, ValueError):
            pass
        params = {"track_name": track["title"], "artist_name": track["artist"], "album_name": album["title"]}
        if track["duration"]:
            params["duration"] = str(round(track["duration"]))
        try:
            try:
                r = json.loads(Covers._get(cls.URL + "get?" + urllib.parse.urlencode(params), timeout=15))
            except urllib.error.HTTPError as ex:
                if ex.code != 404:
                    raise
                r = None
            if not r:
                results = json.loads(Covers._get(cls.URL + "search?" + urllib.parse.urlencode(
                    {"track_name": track["title"], "artist_name": track["artist"]}), timeout=15)) or []
                d = track["duration"]
                close = [x for x in results if not d or abs((x.get("duration") or 0) - d) <= 3]
                close.sort(key=lambda x: (not x.get("syncedLyrics"), not x.get("plainLyrics")))
                r = close[0] if close else None
        except (OSError, ValueError) as ex:
            log("lyrics: LRCLIB unreachable for", track["artist"], "-", track["title"], repr(ex))
            return {"error": "lyrics_unreachable"}
        info = {"at": int(time.time()), "title": track["title"], "artist": track["artist"], "found": bool(r),
                "instrumental": bool(r and r.get("instrumental")), "synced": cls.parse_lrc(r.get("syncedLyrics")) if r else None,
                "plain": (r.get("plainLyrics") or "").strip() if r else "", "source": "LRCLIB"}
        try:
            os.makedirs(cls.DIR, exist_ok=True)
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(info, f, ensure_ascii=False)
            os.replace(path + ".tmp", path)
        except OSError as ex:
            log("cannot keep the lyrics", path, repr(ex))
        return info


# ------------------------------------------------------------------------------------ enrichment in the background

def sim_key(name):
    """An artist's name as a key of the similarity graph: no accents, no punctuation, no leading "the"
    ("[P.O.D.]" and "P.O.D." are one artist)."""
    k = re.sub(r"[^0-9a-z]+", "", fold(name))
    return k[3:] if k.startswith("the") and len(k) > 5 else k


def sim_keys(name):
    """The keys one artist can have in the graph: the sources write "&", "+" or "and" as they please (Tidal: "Trent
    Reznor and Atticus Ross", "Simon & Garfunkel"), and sim_key drops the "&" but keeps the word."""
    name = name or ""
    keys = [sim_key(name),
            sim_key(re.sub(r"\s*[&+]\s*", " and ", name)),
            sim_key(re.sub(r"\s+(?:and|&|\+)\s+|\s*[&+]\s*", " ", name, flags=re.I))]
    return [k for i, k in enumerate(keys) if k and k not in keys[:i]]


def same_artist(a, b):
    return bool(set(sim_keys(a)) & set(sim_keys(b)))


GENRE_FAMILIES = [
    ("metal", r"metal|djent|grindcore|\bdoom\b|thrash"),
    ("rock", r"\brock\b|punk|grunge|\bindie\b|alternati|shoegaze|britpop|hardcore|new wave|psyched"),
    ("electronic", r"electro|techno|house|trance|\bedm\b|ambient|downtempo|dubstep|breakbeat|big beat|\bdance\b|trip-?hop|chill|new age"),
    ("pop", r"\bpop\b|chanson|vari[eé]t"),
    ("hiphop", r"hip-?hop|\brap\b|\btrap\b|r&b|rnb|rhythm ?(and|&) ?blues"),
    ("jazz", r"jazz|bebop|\bswing\b|big band|fusion|bossa"),
    ("classical", r"classi|baroqu|op[eé]ra|symphon|orchestr|chamber|concerto|sonat|choral|romantic|renaissance|m[eé]di[eé]val"),
    ("blues", r"blues"), ("folk", r"folk|songwriter|americana|bluegrass|acousti|celti"),
    ("country", r"country|western"), ("soul", r"soul|funk|motown|disco|gospel"),
    ("reggae", r"reggae|\bska\b|\bdub\b|dancehall"), ("world", r"world|latin|afro|salsa|flamenco|samba|monde"),
    ("soundtrack", r"soundtrack|bande originale|\bscore\b|\bfilm\b|cin[eé]ma|\bost\b|musical"),
]


def genre_family(raw):
    """The family of a genre tag (same families as the page), or None."""
    g = fold(raw or "")
    if not g:
        return None
    return next((k for k, rx in GENRE_FAMILIES if re.search(rx, g)), "other")


class SimGraph:
    """Learned artist-similarity graph, kept when Tidal is unplugged: sim_key(artist) -> {other key: weight}.
    Fed by Tidal (track radios, similar artists), ListenBrainz (similar artists by MusicBrainz id) and each endless
    radio; read by the endless play to pick library albums of artists like the one playing. DATA_DIR/sim-graph.json;
    "done" remembers the seeds already learnt from. Only artist names and MusicBrainz ids are sent out."""
    PATH = os.path.join(DATA_DIR, "sim-graph.json")
    # Side projects and duos the sources do not know under their own name: {"name": "main artist"}. The alias gets the
    # main artist's neighbours (and the main artist first); the main artist gets the alias among its own.
    ALIASES_PATH = os.path.join(DATA_DIR, "sim-aliases.json")
    ALIASES_DEFAULT = {}
    lock = threading.Lock()
    edges, done, dirty, aliases = None, None, False, None

    @classmethod
    def _load(cls):
        if cls.edges is None:
            data = read_json(cls.PATH) or {}
            cls.edges, cls.done = data.get("edges") or {}, set(data.get("done") or [])
        if cls.aliases is None:
            raw = read_json(cls.ALIASES_PATH)
            if not isinstance(raw, dict):
                raw = dict(cls.ALIASES_DEFAULT)
                write_json(cls.ALIASES_PATH, raw)
            cls.aliases = {sim_key(a): sim_key(b) for a, b in raw.items() if sim_key(a) and sim_key(b)}

    @classmethod
    def learn(cls, seed, others, weight=1.0):
        """others: names, or (name, weight factor) pairs."""
        s = sim_key(seed)
        if not s:
            return
        with cls.lock:
            cls._load()
            for o in others:
                name, f = (o if isinstance(o, tuple) else (o, 1.0))
                k = sim_key(name)
                if not k or k == s:
                    continue
                a, b = cls.edges.setdefault(s, {}), cls.edges.setdefault(k, {})
                a[k] = round(min(50.0, a.get(k, 0.0) + weight * f), 3)
                b[s] = round(min(50.0, b.get(s, 0.0) + weight * f * 0.5), 3)
                if len(b) > 120:
                    cls.edges[k] = dict(sorted(b.items(), key=lambda kv: -kv[1])[:80])
            a = cls.edges.get(s) or {}
            if len(a) > 120:
                cls.edges[s] = dict(sorted(a.items(), key=lambda kv: -kv[1])[:80])
            cls.dirty = True

    @classmethod
    def similar(cls, name, limit=60):
        """[(key, weight)] of the artists like this one, best first."""
        with cls.lock:
            cls._load()
            mine = sim_keys(name)
            out = {}
            for k in mine:
                for o, w in (cls.edges.get(k) or {}).items():
                    out[o] = max(out.get(o, 0.0), w)
                main = cls.aliases.get(k)
                if main:
                    for o, w in (cls.edges.get(main) or {}).items():
                        out[o] = max(out.get(o, 0.0), round(w * 0.8, 3))
                    out[main] = 50.0
            for alias, target in cls.aliases.items():
                if target in mine and alias not in mine:
                    out[alias] = max(out.get(alias, 0.0), max(out.values(), default=1.0))
            for k in mine:
                out.pop(k, None)
            return sorted(out.items(), key=lambda kv: -kv[1])[:limit]

    @classmethod
    def seen(cls, token):
        with cls.lock:
            cls._load()
            return token in cls.done

    @classmethod
    def mark(cls, token):
        with cls.lock:
            cls._load()
            cls.done.add(token)
            cls.dirty = True

    @classmethod
    def save(cls):
        with cls.lock:
            if not cls.dirty or cls.edges is None:
                return
            tmp = cls.PATH + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"edges": cls.edges, "done": sorted(cls.done)}, f, ensure_ascii=False)
                os.replace(tmp, cls.PATH)
                cls.dirty = False
            except OSError as ex:
                log("similarity graph not saved:", ex)

    @classmethod
    def stats(cls):
        with cls.lock:
            cls._load()
            return {"artists": len(cls.edges), "links": sum(len(v) for v in cls.edges.values()) // 2, "learnt": len(cls.done)}


class Appears:
    """"Appears on": for each library artist, the albums where they are credited (performer, composer, …) without
    being the main artist. Built from the cached album credits (AlbumInfo), so coverage grows as albums are
    enriched. Rebuilt at most every 15 minutes; name-matched on the artist's casefolded name (same key the library
    groups artists by)."""
    lock = threading.Lock()
    data = None                                  # {artist_id: [album_id, ...]}
    at = 0.0
    TTL = 900

    @classmethod
    def index(cls, library):
        with cls.lock:
            if cls.data is not None and time.time() - cls.at < cls.TTL:
                return cls.data
        with library.lock:
            name_to_id = {}
            for ar in library.artists:
                name_to_id.setdefault(ar["name"].casefold(), ar["id"])
            album_main = {aid: a.get("artistId") for aid, a in library.albums.items()}
        idx = {}
        for aid in list(album_main):
            info = AlbumInfo.cached(aid)
            if not info:
                continue
            names = set()
            for c in info.get("credits") or []:
                for p in c.get("people") or []:
                    nm = (p.get("name") or "").casefold()
                    if nm:
                        names.add(nm)
            for n in info.get("composers") or []:
                if n:
                    names.add(n.casefold())
            main = album_main.get(aid)
            for n in names:
                pid = name_to_id.get(n)
                if pid and pid != main:
                    idx.setdefault(pid, set()).add(aid)
        idx = {k: list(v) for k, v in idx.items()}
        with cls.lock:
            cls.data, cls.at = idx, time.time()
        return idx

    @classmethod
    def invalidate(cls):
        with cls.lock:
            cls.data, cls.at = None, 0.0


class Enrich:
    """After a scan, slowly: the artists, then the albums, then the composers never looked up (their pages then
    open at once). What failed (MusicBrainz busy) is tried again five minutes later, pass after pass while there is
    progress (it stopped after three passes, leaving hundreds of albums waiting for the next scan, 2026-11-30)."""
    running, lock = False, threading.Lock()
    state = {"phase": None, "done": 0, "total": 0, "pass": 0, "waiting": False}

    @classmethod
    def start(cls):
        with cls.lock:
            if cls.running:
                return
            cls.running = True
        threading.Thread(target=cls._run, daemon=True).start()

    @classmethod
    def _run(cls):
        st, last_failed, stuck = cls.state, None, 0
        try:
            for attempt in range(200):
                failed = 0
                st.update(**{"pass": attempt + 1, "waiting": False})
                with LIB.lock:
                    artists = [dict(a) for a in LIB.artists]
                    albums = list(LIB.albums.values())
                    known = {a["id"] for a in LIB.artists}
                    composers = [dict(c) for c in LIB.composers if c["id"] not in known]
                for phase, items, cached, get, name, pause in (
                        ("artists", artists, Artists.cached, Artists.get, lambda x: x["name"], 3),
                        ("albums", albums, AlbumInfo.cached, AlbumInfo.get, lambda x: x["artist"] + " - " + x["title"], 2),
                        ("composers", composers, Artists.cached, Artists.get, lambda x: x["name"], 3)):
                    look = Artists.to_look_up if phase != "albums" else AlbumInfo.to_look_up
                    todo = [x for x in items if look(x, cached(x["id"]))]
                    st.update(phase=phase, done=0, total=len(todo))
                    for x in todo:
                        failed += cls._one(lambda: get(x), name(x))
                        st["done"] += 1
                        time.sleep(pause)
                if not failed:
                    break
                stuck = stuck + 1 if last_failed is not None and failed >= last_failed else 0
                if stuck >= 6:                    # no progress for six passes in a row: wait for the next scan
                    log("enrich: %d lookup(s) still failing, stopped until the next scan" % failed)
                    break
                last_failed = failed
                log("enrich: %d lookup(s) failed (MusicBrainz busy?), next try in 5 minutes" % failed)
                st["waiting"] = True
                time.sleep(300)
        finally:
            cls.running = False
            st.update(phase=None, waiting=False)

    @staticmethod
    def _one(fetch, what):
        try:
            info = fetch()
            return 1 if not info or info.get("error") else 0
        except Exception as ex:
            log("enrich failed for", what, repr(ex))
            return 1


# ------------------------------------------------------------------------------------ album edits

TRACK_KEY_RE = re.compile(r"^(f|d\d{1,2}):\d{1,3}$")


def save_album_edit(album, body):
    """Title, artist, year, genre and track titles changed in the app. An empty value, or the original one,
    removes the change. Returns an error code or None."""
    edit, orig = Edits.get(album["id"]), album["orig"]
    for key in ("title", "artist", "genre"):
        if key in body:
            value = re.sub(r"\s+", " ", str(body.get(key) or "")).strip()[:200]
            if value and value != (orig[key] or ""):
                edit[key] = value
            else:
                edit.pop(key, None)
    if "year" in body:
        raw = str(body.get("year") or "").strip()
        if raw and not (raw.isdigit() and 1000 <= int(raw) <= 2100):
            return "year:bad_number"
        if raw and int(raw) != orig["year"]:
            edit["year"] = int(raw)
        else:
            edit.pop("year", None)
    if isinstance(body.get("tracks"), dict):
        names = dict(edit.get("tracks") or {})
        for key, value in body["tracks"].items():
            if not TRACK_KEY_RE.match(str(key)):
                return "tracks:bad_key"
            value = re.sub(r"\s+", " ", str(value or "")).strip()[:200]
            if value:
                names[key] = value
            else:
                names.pop(key, None)
        if names:
            edit["tracks"] = names
        else:
            edit.pop("tracks", None)
    Edits.put(album["id"], edit)
    log("album edited:", album["orig"]["artist"], "-", album["orig"]["title"], "->", {k: v for k, v in edit.items() if k != "tracks"})
    return None


def cover_candidates(album, query=""):
    """Covers of the release groups that match the album on MusicBrainz (the Cover Art Archive images are
    loaded by the page itself)."""
    if query.strip():
        q = query.strip()
    else:
        q = 'releasegroup:"%s" AND artist:"%s"' % (album["title"].replace('"', " "), album["artist"].replace('"', " "))
    try:
        data = json.loads(Covers._get("https://musicbrainz.org/ws/2/release-group/?fmt=json&limit=12&query=" + urllib.parse.quote(q)))
    except (OSError, ValueError) as ex:
        return {"error": "musicbrainz_unreachable", "detail": str(ex), "results": []}
    results = []
    for g in data.get("release-groups") or []:
        artist = "".join((c.get("name") or "") + (c.get("joinphrase") or "") for c in g.get("artist-credit") or [])
        results.append({"id": g.get("id"), "title": g.get("title"), "artist": artist,
                        "year": (g.get("first-release-date") or "")[:4], "type": g.get("primary-type") or "",
                        "thumb": "https://coverartarchive.org/release-group/%s/front-250" % g.get("id")})
    return {"results": results, "query": q}


def mb_artist(credit):
    return "".join((c.get("name") or "") + (c.get("joinphrase") or "") for c in credit or [])


def identify_candidates(album, query=""):
    """Releases of MusicBrainz that may be the album, with what tells them apart (year, country, medium,
    number of tracks, and whether that number matches the album's)."""
    q = query.strip() or 'release:"%s" AND artist:"%s"' % (album["title"].replace('"', " "), album["artist"].replace('"', " "))
    try:
        data = json.loads(Covers._get("https://musicbrainz.org/ws/2/release/?fmt=json&limit=15&query=" + urllib.parse.quote(q)))
    except (OSError, ValueError) as ex:
        return {"error": "musicbrainz_unreachable", "detail": str(ex), "results": []}
    if album["discs"]:
        ours = [len(disc_tracks(album, i)) for i in range(len(album["discs"]))]
    else:
        ours = [len(album["tracks"])]
    results = []
    for r in data.get("releases") or []:
        media = r.get("media") or []
        counts = [m.get("track-count") or 0 for m in media]
        group = r.get("release-group") or {}
        results.append({
            "id": r.get("id"), "title": r.get("title"), "artist": mb_artist(r.get("artist-credit")),
            "date": r.get("date") or "", "country": r.get("country") or "",
            "format": " + ".join(sorted({m.get("format") or "?" for m in media})), "tracks": counts,
            "match": counts == ours or (len(ours) == 1 and sum(counts) == ours[0]),
            "type": group.get("primary-type") or "", "group": group.get("id"), "score": int(r.get("score") or 0)})
    results.sort(key=lambda x: (not x["match"], -x["score"]))
    return {"results": results, "query": q, "ours": ours}


def identify_apply(album, release_id, with_cover=False, replace=False):
    """Fills the album from a MusicBrainz release. By default only what is missing (year, genre): what the album
    already has is kept, and the cover is left alone (it is chosen with the buttons next to it). replace: also the
    title, the artist and the track titles (when the number of tracks matches), as before 0.12.2. with_cover: the
    release's cover too. Everything stays editable afterwards."""
    if not re.match(r"^[0-9a-f-]{36}$", release_id or ""):
        return "identify:bad_id", None
    try:
        r = json.loads(Covers._get("https://musicbrainz.org/ws/2/release/%s?fmt=json&inc=recordings+artist-credits+release-groups+genres" % release_id))
    except (OSError, ValueError):
        return "musicbrainz_unreachable", None
    group = r.get("release-group") or {}
    year = (group.get("first-release-date") or r.get("date") or "")[:4]
    genres = sorted(group.get("genres") or r.get("genres") or [], key=lambda g: -(g.get("count") or 0))
    genre = (genres[0].get("name") or "").title() if genres else ""
    if replace:
        body = {"title": r.get("title") or "", "artist": mb_artist(r.get("artist-credit")), "year": year if year.isdigit() else ""}
        if genre:
            body["genre"] = genre
    else:
        body = {}
        if not album.get("year") and year.isdigit():
            body["year"] = year
        if not album.get("genre") and genre:
            body["genre"] = genre
    media = [[t.get("title") or "" for t in m.get("tracks") or []] for m in r.get("media") or []]
    names, applied = {}, "none"
    if album["discs"]:
        ours = [len(disc_tracks(album, i)) for i in range(len(album["discs"]))]
        if [len(m) for m in media] == ours:
            names = {"d%d:%d" % (i, n + 1): title for i, m in enumerate(media) for n, title in enumerate(m)}
    else:
        flat = [title for m in media for title in m]
        if len(flat) == len(album["tracks"]):
            names = {"f:%d" % (n + 1): title for n, title in enumerate(flat)}
    if names and replace:
        body["tracks"] = names
        applied = "all"
    elif not replace:
        applied = "kept"
    error = save_album_edit(album, body)
    if error:
        return error, None
    cover = False
    if with_cover and group.get("id"):
        cover = set_album_cover(album, {"source": "mb", "group": group["id"]}) is None
    log("album identified:", album["orig"]["artist"], "-", album["orig"]["title"], "-> MusicBrainz", release_id)
    threading.Thread(target=lambda: AlbumInfo.get(LIB.album(album["id"]) or album, release=release_id), daemon=True).start()
    return None, {"tracks": applied, "cover": cover, "genre": body.get("genre", ""), "year": body.get("year", ""),
                  "filled": sorted(k for k in body if k != "tracks")}


def in_folder(album):
    """True when the album's folder itself holds a cover image (folder.jpg…), not only the app's own copy."""
    cover = album.get("folder_cover")
    return bool(cover) and not str(cover).startswith(COVERS_DIR)


class AlbumFiles:
    """Writes an album's cover into the music folder itself, so every player sees it (the user's choice, 2026-11-23):
    "folder.jpg" in the album's folder and the same picture in the tags of its FLAC and DSF files (mutagen, installed
    once into DATA_DIR/pylib like Pillow). Disc images (SACD ISO) only get folder.jpg. A folder.jpg already there is
    kept as ".folder-<time>.jpg.bak" (not an image name: never taken for a cover). Nothing is written when the music
    folder is read-only (the cover then stays the app's own, as before). The files of the album now playing are not
    rewritten (the OPPO reads them): only folder.jpg then."""
    lock, module = threading.Lock(), None

    @classmethod
    def load(cls):
        with cls.lock:
            if cls.module:
                return cls.module
            target = os.path.join(DATA_DIR, "pylib")
            if target not in sys.path:
                sys.path.insert(0, target)
            try:
                import mutagen
            except ImportError:
                log("installing mutagen into", target, "(once) to read and write the covers in the tags…")
                try:
                    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                                    "--target", target, "--root-user-action", "ignore", "mutagen"], check=True, timeout=600)
                    importlib.invalidate_caches()
                    import mutagen
                except Exception as ex:
                    log("mutagen unavailable:", repr(ex))
                    return None
            importlib.import_module("mutagen.flac")
            importlib.import_module("mutagen.dsf")
            importlib.import_module("mutagen.id3")
            cls.module = mutagen
            return mutagen

    @staticmethod
    def folder(album):
        return os.path.join(MUSIC_ROOT, album["dir"])

    @classmethod
    def tracks(cls, album):
        return [os.path.join(cls.folder(album), t["file"]) for t in album.get("tracks") or []
                if t["file"].lower().endswith((".flac", ".dsf"))]

    @classmethod
    def embedded(cls, album):
        """The front cover found in the tags of the album's files (the first file that has one), or None."""
        mutagen = cls.load()
        if not mutagen:
            return None
        for path in cls.tracks(album):
            try:
                if path.lower().endswith(".flac"):
                    pictures = mutagen.flac.FLAC(path).pictures
                    best = [x for x in pictures if x.type == 3] or pictures
                    if best:
                        return bytes(best[0].data)
                else:
                    tags = mutagen.dsf.DSF(path).tags
                    frames = tags.getall("APIC") if tags else []
                    best = [x for x in frames if x.type == 3] or frames
                    if best:
                        return bytes(best[0].data)
            except Exception as ex:
                log("cover in the tags not readable:", os.path.basename(path), repr(ex)[:120])
        return None

    @classmethod
    def write(cls, album, jpeg, embed=True):
        """folder.jpg (and the tags when embed) from JPEG bytes. Returns None, or "cover:read_only" when the music
        folder cannot be written (nothing changed there)."""
        folder = cls.folder(album)
        target = os.path.join(folder, "folder.jpg")
        try:
            if os.path.isfile(target):
                with open(target, "rb") as f:
                    same = f.read() == jpeg
                if not same:
                    os.replace(target, os.path.join(folder, ".folder-%d.jpg.bak" % time.time()))
            else:
                same = False
            if not same:
                with open(target + ".part", "wb") as f:
                    f.write(jpeg)
                os.replace(target + ".part", target)
                log("cover: folder.jpg written in", album["dir"])
            album["folder_cover"] = os.path.join(album["dir"], "folder.jpg")      # known at once, before the next scan
        except OSError as ex:
            log("cover: the music folder cannot be written (%s): the cover stays in the app only" % type(ex).__name__)
            return "cover:read_only"
        if embed and cls.tracks(album):
            threading.Thread(target=cls.embed, args=(album, jpeg), daemon=True).start()
        return None

    @classmethod
    def write_tags(cls, album):
        """The album's changes made in the app (title, artist, year, genre, track titles: Edits) written into the tags of
        its FLAC and DSF files, in the background: ALBUM, ALBUMARTIST, DATE, GENRE, and TITLE of the renamed tracks
        only. The tracks' own ARTIST is never touched (compilations). Not while the album plays; disc images have no
        tags."""
        if cls.tracks(album):
            threading.Thread(target=cls.tag, args=(album,), daemon=True).start()

    @classmethod
    def tag(cls, album):
        edit = Edits.get(album["id"])
        fields = {k: str(edit[k]) for k in ("title", "artist", "year", "genre") if edit.get(k)}
        names = {int(k[2:]): v for k, v in (edit.get("tracks") or {}).items() if k.startswith("f:")}
        if not fields and not names:
            return
        mutagen = cls.load()
        if not mutagen:
            return
        now = OPPO.now or {}
        if now.get("album") == album["id"] or QUEUE.uses(album["id"]):
            log("tags: %s is playing: its files are not rewritten now" % album["title"])
            return
        flac = {"title": "ALBUM", "artist": "ALBUMARTIST", "year": "DATE", "genre": "GENRE"}
        id3 = {"title": "TALB", "artist": "TPE2", "year": "TDRC", "genre": "TCON"}
        done = failed = 0
        for t in album.get("tracks") or []:
            path = os.path.join(cls.folder(album), t["file"])
            if not path.lower().endswith((".flac", ".dsf")):
                continue
            try:
                if path.lower().endswith(".flac"):
                    f = mutagen.flac.FLAC(path)
                    for k, v in fields.items():
                        f[flac[k]] = [v]
                    if t["n"] in names:
                        f["TITLE"] = [names[t["n"]]]
                else:
                    f = mutagen.dsf.DSF(path)
                    if f.tags is None:
                        f.add_tags()
                    for k, v in fields.items():
                        f.tags.setall(id3[k], [getattr(mutagen.id3, id3[k])(encoding=3, text=[v])])
                    if t["n"] in names:
                        f.tags.setall("TIT2", [mutagen.id3.TIT2(encoding=3, text=[names[t["n"]]])])
                f.save()
                done += 1
            except Exception as ex:
                failed += 1
                log("tags not written in", os.path.basename(path), repr(ex)[:160])
        log("tags: %s written in %d file(s) of %s%s" % (", ".join(sorted(fields)) or "track titles", done, album["title"],
                                                         ", %d failed" % failed if failed else ""))

    TAG_SIZE = 500                           # the tags get a 500 x 500 picture at most (folder.jpg keeps the full one)

    @classmethod
    def small(cls, jpeg):
        if Thumbs.PIL is None:
            return jpeg
        try:
            import io
            with Thumbs.PIL.open(io.BytesIO(jpeg)) as img:
                if max(img.size) <= cls.TAG_SIZE:
                    return jpeg
                img = img.convert("RGB")
                img.thumbnail((cls.TAG_SIZE, cls.TAG_SIZE))
                out = io.BytesIO()
                img.save(out, "JPEG", quality=90)
                return out.getvalue()
        except Exception:
            return jpeg

    @classmethod
    def embed(cls, album, jpeg):
        """The picture as the front cover in the tags of the album's FLAC and DSF files (the other pictures are kept)."""
        mutagen = cls.load()
        if not mutagen:
            return
        jpeg = cls.small(jpeg)
        now = OPPO.now or {}
        if now.get("album") == album["id"] or QUEUE.uses(album["id"]):
            log("cover: %s is playing: its files are not rewritten now (folder.jpg is in place)" % album["title"])
            return
        done = failed = 0
        for path in cls.tracks(album):
            try:
                if path.lower().endswith(".flac"):
                    f = mutagen.flac.FLAC(path)
                    keep = [x for x in f.pictures if x.type != 3]
                    pic = mutagen.flac.Picture()
                    pic.type, pic.mime, pic.desc, pic.data = 3, "image/jpeg", "", jpeg
                    f.clear_pictures()
                    for x in [pic] + keep:
                        f.add_picture(x)
                    f.save()
                else:
                    f = mutagen.dsf.DSF(path)
                    if f.tags is None:
                        f.add_tags()
                    for key in [k for k in f.tags.keys() if k.startswith("APIC") and f.tags[k].type == 3]:
                        del f.tags[key]
                    f.tags.add(mutagen.id3.APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=jpeg))
                    f.save()
                done += 1
            except Exception as ex:
                failed += 1
                log("cover not written in the tags of", os.path.basename(path), repr(ex)[:160])
        log("cover: written in the tags of %d file(s) of %s%s" % (done, album["title"], ", %d failed" % failed if failed else ""))


def store_cover(album, image, embed=True):
    """Saves an image as the album's own cover (JPEG, at most 1600 px when Pillow is there), and writes it into the
    music folder (folder.jpg; the files' tags too when embed)."""
    if not (image[:3] == b"\xff\xd8\xff" or image[:8] == b"\x89PNG\r\n\x1a\n" or image[8:12] == b"WEBP"):
        return "cover:not_an_image"
    os.makedirs(COVERS_DIR, exist_ok=True)
    name = "%s-custom-%d.jpg" % (album["id"], time.time())
    path = os.path.join(COVERS_DIR, name)
    if Thumbs.PIL is not None:
        try:
            import io
            with Thumbs.PIL.open(io.BytesIO(image)) as img:
                img = img.convert("RGB")
                img.thumbnail((1600, 1600))
                img.save(path, "JPEG", quality=90)
        except Exception as ex:  # unreadable image: refuse it
            log("cover image refused:", repr(ex))
            return "cover:not_an_image"
    else:
        with open(path, "wb") as f:
            f.write(image)
    edit = Edits.get(album["id"])
    old = edit.get("cover")
    edit["cover"] = name
    Edits.put(album["id"], edit)
    if old and old != name:
        try:
            os.remove(os.path.join(COVERS_DIR, old))
        except OSError:
            pass
    try:                                    # the same picture into the album's folder and files (AlbumFiles)
        with open(path, "rb") as f:
            AlbumFiles.write(album, f.read(), embed)
    except OSError:
        pass
    return None


def set_artist_photo(artist, body):
    """Upload of the artist's own photo, or back to the one found online (source "auto")."""
    import base64
    target = Artists.path(artist["id"], "custom.jpg")
    if body.get("source") == "auto":
        try:
            os.remove(target)
        except OSError:
            pass
        return None
    try:
        image = base64.b64decode(str(body.get("data") or "").split(",")[-1], validate=False)
    except ValueError:
        return "cover:not_an_image"
    if not image or len(image) > 25 * 1024 * 1024:
        return "cover:too_big" if image else "cover:not_an_image"
    if not (image[:3] == b"\xff\xd8\xff" or image[:8] == b"\x89PNG\r\n\x1a\n" or image[8:12] == b"WEBP"):
        return "cover:not_an_image"
    os.makedirs(Artists.DIR, exist_ok=True)
    if Thumbs.PIL is not None:
        try:
            import io
            with Thumbs.PIL.open(io.BytesIO(image)) as img:
                img = img.convert("RGB")
                img.thumbnail((900, 900))
                img.save(target, "JPEG", quality=88)
            return None
        except Exception:
            return "cover:not_an_image"
    with open(target, "wb") as f:
        f.write(image)
    return None


def set_album_cover(album, body):
    source = str(body.get("source") or "")
    if source == "folder":
        edit = Edits.get(album["id"])
        old = edit.pop("cover", None)
        Edits.put(album["id"], edit)
        if old:
            try:
                os.remove(os.path.join(COVERS_DIR, old))
            except OSError:
                pass
        return None
    if source == "tags":                    # the picture in the files' tags becomes folder.jpg (the tags are left alone)
        image = AlbumFiles.embedded(album)
        if not image:
            return "cover:no_embedded"
        return store_cover(album, image, embed=False)
    if source == "mb":
        group = str(body.get("group") or "")
        if not re.match(r"^[0-9a-f-]{36}$", group):
            return "cover:bad_id"
        for size in ("1200", "500"):
            try:
                return store_cover(album, Covers._get("https://coverartarchive.org/release-group/%s/front-%s" % (group, size), timeout=40))
            except OSError:
                continue
        return "cover:download_failed"
    if source == "upload":
        import base64
        try:
            image = base64.b64decode(str(body.get("data") or "").split(",")[-1], validate=False)
        except ValueError:
            return "cover:not_an_image"
        if not image or len(image) > 25 * 1024 * 1024:
            return "cover:too_big" if image else "cover:not_an_image"
        return store_cover(album, image)
    return "cover:bad_source"


class CoverBatch:
    """Batch "extract the cover from the files": for every album whose folder has no cover image, the picture in its
    files' tags becomes folder.jpg (as the album page's button does, the tags left alone). In the background; stops at
    once if the music folder is read-only. Albums with no picture in their tags are only counted."""
    lock = threading.Lock()
    state = {"running": False, "done": 0, "total": 0, "written": 0, "none": 0, "failed": 0, "readOnly": False, "at": 0}

    @classmethod
    def view(cls):
        with cls.lock:
            out = dict(cls.state)
        with LIB.lock:
            out["withoutFolder"] = sum(1 for a in LIB.albums.values() if not in_folder(a))
        return out

    @classmethod
    def start(cls):
        with cls.lock:
            if cls.state["running"]:
                return
            with LIB.lock:
                todo = [a for a in LIB.albums.values() if not in_folder(a)]
            cls.state.update(running=True, done=0, total=len(todo), written=0, none=0, failed=0, readOnly=False, at=int(time.time()))
        threading.Thread(target=cls.run, args=(todo,), daemon=True).start()

    @classmethod
    def run(cls, todo):
        for album in todo:
            try:
                err = set_album_cover(album, {"source": "tags"})
            except Exception as ex:           # noqa: BLE001 - one bad file: the next album
                log("covers: %s - %s failed: %r" % (album["artist"], album["title"], ex))
                err = "cover:failed"
            with cls.lock:
                cls.state["done"] += 1
                if err is None:
                    cls.state["written"] += 1
                elif err == "cover:no_embedded":
                    cls.state["none"] += 1
                else:
                    cls.state["failed"] += 1
                    if err == "cover:read_only":
                        cls.state["readOnly"] = True
                        break
        with cls.lock:
            cls.state["running"] = False
            st = dict(cls.state)
        log("covers: folder.jpg created for %d album(s), %d without a picture in their files, %d failed%s"
            % (st["written"], st["none"], st["failed"], " (music folder read-only)" if st["readOnly"] else ""))


# ------------------------------------------------------------------------------------------ settings

HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]*$")


def music_folders():
    """Folders at the top of the music root: the libraries the settings page offers."""
    skip = scan_skip()
    try:
        return sorted((d for d in os.listdir(MUSIC_ROOT) if not is_skipped(d) and not d.startswith(".")
                       and os.path.isdir(os.path.join(MUSIC_ROOT, d)) and os.path.join(MUSIC_ROOT, d) not in skip),
                      key=str.casefold)
    except OSError:
        return []


def settings_view():
    current = {k: SETTINGS[k] for k in DEFAULTS}
    return {"settings": current, "defaults": DEFAULTS, "saved": SETTINGS["saved"], "configured": CONFIGURED,
            "musicRoot": MUSIC_ROOT, "folders": music_folders(), "version": VERSION, "port": PORT}


def clean_settings(body):
    """Checks the settings sent by the page. Returns (settings, error code)."""
    def host(value, required):
        value = str(value or "").strip()
        if not value:
            return ("", None) if not required else (None, "required")
        h, sep, port = value.rpartition(":")
        name = h if sep and port.isdigit() else value
        return (value, None) if HOST_RE.match(name) else (None, "bad_address")
    out = {}
    out["pi_host"], err = host(body.get("pi_host", SETTINGS["pi_host"]), False)
    if err:
        return None, "pi_host:" + err
    # with the Pi, the NFS share is only the fallback (the OPPO playing by itself): not required
    for key, required in (("oppo_host", True), ("oppo_ip_control", False), ("nfs_server", not out["pi_host"]), ("app_address", False)):
        out[key], err = host(body.get(key), required)
        if err:
            return None, key + ":" + err
    export = "/" + str(body.get("nfs_export") or "").strip().strip("/")
    if export == "/" and not out["pi_host"]:
        return None, "nfs_export:required"
    out["nfs_export"] = "" if export == "/" else export
    cc = str(body.get("radio_country", SETTINGS["radio_country"]) or "").strip().upper()
    if cc and not re.match(r"^[A-Z]{2}$", cc):
        return None, "radio_country:bad_value"
    out["radio_country"] = cc
    folders = set(music_folders())
    libs = [str(x).strip().strip("/") for x in body.get("libraries") or [] if str(x).strip().strip("/")]
    unknown = [x for x in libs if x not in folders and not os.path.isdir(os.path.join(MUSIC_ROOT, x))]
    if unknown:
        return None, "libraries:not_found"
    out["libraries"] = libs
    out["audio_files"] = bool(body.get("audio_files"))
    out["dr_analysis"] = bool(body.get("dr_analysis", True))
    out["dlna_discs"] = bool(body.get("dlna_discs"))
    try:
        out["rescan_minutes"] = max(0.0, min(1440.0, float(body.get("rescan_minutes", 5))))
    except (TypeError, ValueError):
        return None, "rescan_minutes:bad_number"
    out["denon_address"], err = host(body.get("denon_address"), False)
    if err:
        return None, "denon_address:" + err
    for key, default in (("denon_hdmi_input", "HDP"), ("denon_analog_input", "V.AUX"), ("denon_multich_input", "V.AUX")):
        value = str(body.get(key) or (SETTINGS.get(key) if key == "denon_multich_input" else None) or default).strip().upper()
        if value not in DENON_SOURCES:
            return None, key + ":unknown_input"
        out[key] = value
    try:
        out["denon_max_volume"] = max(-60.0, min(18.0, float(body.get("denon_max_volume", -10))))
    except (TypeError, ValueError):
        return None, "denon_max_volume:bad_number"
    vc = str(body.get("volume_control", SETTINGS["volume_control"]) or "").strip().lower()
    if vc not in ("", "denon", "oppo", "none"):
        return None, "volume_control:bad_value"
    if vc == "denon" and not out["denon_address"]:
        return None, "volume_control:no_denon"
    out["volume_control"] = vc
    try:
        out["oppo_max_volume"] = max(1, min(100, int(float(body.get("oppo_max_volume", SETTINGS["oppo_max_volume"])))))
    except (TypeError, ValueError):
        return None, "oppo_max_volume:bad_number"
    out["zidoo_host"], err = host(body.get("zidoo_host", SETTINGS["zidoo_host"]), False)
    if err:
        return None, "zidoo_host:" + err
    out["ssh_restart"] = bool(body.get("ssh_restart"))
    out["ssh_password"] = str(body.get("ssh_password") or "oppo")[:64]
    # Tidal: a key the page does not send keeps its current value (a page without the Tidal section); a kept value
    # is only checked when Tidal is on
    out["tidal_enabled"] = bool(body.get("tidal_enabled", SETTINGS["tidal_enabled"]))

    def tidal(key, value):
        if key == "tidal_quality":
            value = str(value or "").strip().lower()
            return (value, None) if value in ("hires", "lossless") else (None, "unknown_quality")
        if key == "tidal_cache_dir":
            value = tidal_cache_path(value, out["libraries"])
            return (value, None) if value else (None, "bad_path")
        if key == "tidal_cache_nfs":
            value = str(value or "").strip().strip("/")
            return (None, "bad_path") if not value or ".." in value.split("/") or any(ord(c) < 32 for c in value) else (value, None)
        try:
            return max(2, min(200, int(float(value)))), None
        except (TypeError, ValueError, OverflowError):
            return None, "bad_number"
    for key in ("tidal_quality", "tidal_cache_dir", "tidal_cache_nfs", "tidal_cache_gb"):
        out[key], err = tidal(key, body.get(key, SETTINGS[key]))
        if err:
            if key in body or out["tidal_enabled"]:
                return None, key + ":" + err
            out[key] = SETTINGS[key]
    return out, None


def save_settings_and_restart(settings):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=1, ensure_ascii=False)
    os.replace(tmp, SETTINGS_FILE)
    log("settings saved: restarting")

    def restart():
        time.sleep(1.0)   # let the answer reach the page
        os.execv(sys.executable, [sys.executable] + sys.argv)
    threading.Thread(target=restart, daemon=True).start()


def probe_ip_control(host, ip_control):
    """For the settings page: connects to the IP control (or the oppo-multiplexer), sends #QPW (answered even in
    standby) and says what happened. Codes: ok (power on/off), refused, timeout, closed, silent, telnet (the
    jailbreak's Telnet holds port 23), unknown_host, no_route, unexpected."""
    target, port = host, 23
    if ip_control:
        h, sep, p = ip_control.rpartition(":")
        target, port = (h, int(p)) if sep and h and ":" not in h and p.isdigit() else (ip_control, 23)

    def once():
        try:
            s = socket.create_connection((target, port), timeout=5)
        except socket.gaierror as ex:
            return {"code": "unknown_host", "detail": str(ex)}
        except ConnectionRefusedError:
            return {"code": "refused"}
        except socket.timeout:
            return {"code": "timeout"}
        except OSError as ex:
            return {"code": "no_route", "detail": str(ex)}
        with s:
            try:
                s.sendall(b"#QPW\r")
            except OSError:
                return {"code": "closed"}
            data, deadline = b"", time.time() + 12   # an oppo-multiplexer may hold a query 10 s
            while time.time() < deadline:
                s.settimeout(max(0.1, deadline - time.time()))
                try:
                    chunk = s.recv(512)
                except socket.timeout:
                    break
                except OSError:
                    return {"code": "closed"}
                if not chunk:
                    return {"code": "closed"} if not data else {"code": "unexpected", "detail": data.decode("latin-1")[:80]}
                if not data and chunk[:1] == b"\xff":
                    return {"code": "telnet"}
                data += chunk
                for line in data.decode("latin-1").replace("\n", "\r").split("\r"):
                    line = line.strip()
                    if line.startswith(("@QPW", "@OK", "@ER")):
                        power = "on" if line.upper().endswith(" ON") else "off" if line.upper().endswith(" OFF") else ""
                        return {"code": "ok", "power": power, "detail": line}
            return {"code": "silent"} if not data else {"code": "unexpected", "detail": data.decode("latin-1")[:80]}

    result = once()
    if result["code"] in ("refused", "closed"):   # one connection at a time: our own query may have held it
        time.sleep(1.5)
        result = once()
    result["target"] = "%s:%d" % (target, port)
    return result


def test_share(host, server, export):
    """For the settings page: the OPPO mounts the NFS share and lists its root (codes: ok, oppo_off, busy, mount_failed)."""
    oppo = Oppo(host)
    if not oppo.wake(timeout=45):
        return {"code": "oppo_off"}
    try:
        if oppo.busy_state() in Oppo.BUSY:
            return {"code": "busy"}
    except OSError:
        pass
    oppo.http("signin", {"appIconType": 1, "appIpAddress": APP_ADDRESS or local_ip(host)})
    oppo.http("loginNfsServer", {"serverName": server})
    r = oppo.http("mountNfsSharedFolder", {"server": server, "folder": export.strip("/")}, timeout=30)
    if not r.get("success"):
        return {"code": "mount_failed", "detail": " / ".join(str(v) for k, v in r.items() if k != "success" and v)}
    names = oppo.list_folder(OPPO_MOUNT, tries=2)
    return {"code": "ok", "entries": names[:15], "count": len(names)}


# ------------------------------------------------------------------------------------ Denon amplifier (optional)

DENON_SOURCES = ("PHONO", "CD", "TUNER", "DVD", "HDP", "TV/CBL", "SAT", "VCR", "DVR-1", "DVR-2", "V.AUX", "NET/USB", "IPOD")
# What the unit reports it decodes (MS status), as shown in the page.
DENON_DECODING = {
    "DIRECT": "Direct", "PURE DIRECT": "Pure Direct", "STEREO": "Stereo", "STANDARD": "Standard",
    "DOLBY DIGITAL": "Dolby Digital", "DOLBY D EX": "Dolby Digital EX", "DOLBY D+": "Dolby Digital+", "DOLBY HD": "Dolby TrueHD",
    "DTS SURROUND": "DTS", "DTS ES DSCRT6.1": "DTS-ES Discrete", "DTS ES MTRX6.1": "DTS-ES Matrix", "DTS96/24": "DTS 96/24",
    "DTS HD": "DTS-HD", "DTS HD MSTR": "DTS-HD MA", "DTS EXPRESS": "DTS Express", "MPEG2 AAC": "AAC",
    "MULTI CH IN": "Multi-ch PCM", "MULTI CH IN 7.1": "PCM 7.1", "MULTI CH DIRECT": "Multi-ch Direct", "M DIRECT 7.1": "PCM 7.1 Direct",
    "MULTI CH PURE D": "Multi-ch Pure Direct", "MULTI CH PURE D 7.1": "PCM 7.1 Pure Direct", "DSD DIRECT": "DSD Direct",
    "DSD PURE DIRECT": "DSD Pure Direct", "DSD MULTI DRCT": "DSD Multi Direct", "DSD MULTI PURE": "DSD Multi Pure",
    "DOLBY PRO LOGIC": "Pro Logic", "DOLBY PL2": "Pro Logic II", "DOLBY PL2X": "Pro Logic IIx", "DOLBY PL2Z": "Pro Logic IIz",
    "DTS NEO:6": "DTS Neo:6", "NEURAL": "Neural", "5CH STEREO": "5ch Stereo", "7CH STEREO": "7ch Stereo", "AUDYSSEY DSX": "Audyssey DSX",
}


def denon_volume(code):
    """Master volume of a Denon status: "MV30" -> -50.0 dB, "MV305" -> -49.5 dB (code 80 = 0 dB); "99": minimum."""
    if not code.isdigit() or len(code) not in (2, 3) or code[:2] == "99":
        return None
    return int(code[:2]) - 80 + (0.5 if len(code) == 3 else 0.0)


def denon_volume_code(db):
    """The MV command for a level in dB, by 0.5 dB steps (-49.5 -> "MV305", -50 -> "MV30")."""
    half = round(db * 2) / 2
    whole = math.floor(half)
    return "MV%02d%s" % (whole + 80, "5" if half != whole else "")


class Denon:
    """A Denon amplifier or processor (AVP-A1HD and its family) through its RS-232 protocol, reached over TCP:
    a serial bridge (an Unfolded Circle dock's "RS232 TCP server", ser2net…) or the unit's own IP control. One
    connection kept open; a bridge may relay the unit's messages to every client, so the state also follows what
    a remote or Home Assistant do. The unit announces its changes by itself (volume knob, input…); a status query
    every 30 s keeps the state fresh. Commands end with CR and are 60 ms apart; in standby the unit answers only
    PW?; after PWON it needs 4 s of silence; each MV is followed by MVMAX (not a level)."""
    POLL_S = 30

    def __init__(self, address, hdmi_input, analog_input, max_volume, multich_input=None):
        host, sep, port = address.rpartition(":")
        self.host, self.port = (host, int(port)) if sep and port.isdigit() else (address, 23)
        self.hdmi_input, self.analog_input, self.max_volume = hdmi_input, analog_input, max_volume
        # the OPPO's 7.1 analog outputs (USB DAC input, multichannel): only used with the Pi
        self.multich_input = multich_input if multich_input and multich_input != analog_input else None
        self.lock, self.send_lock = threading.Lock(), threading.Lock()
        self.sock, self.last_send, self.quiet_until = None, 0.0, 0.0
        self.state = {"connected": False, "power": None, "source": None, "volume": None, "mute": None, "mode": None,
                      "inputMode": None, "at": 0}
        self.error_logged = None

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()
        threading.Thread(target=self._poll, daemon=True).start()

    def _run(self):
        backoff = 2
        while True:
            try:
                s = socket.create_connection((self.host, self.port), timeout=6)
                s.settimeout(None)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                with self.lock:
                    self.sock = s
                    self.state["connected"] = True
                log("Denon: connected to %s:%d" % (self.host, self.port))
                self.error_logged, backoff = None, 2
                threading.Thread(target=self.refresh, daemon=True).start()
                buf = b""
                while True:
                    data = s.recv(4096)
                    if not data:
                        raise OSError("connection closed")
                    buf += data
                    while b"\r" in buf:          # fragmented frames: cut on CR only
                        line, buf = buf.split(b"\r", 1)
                        self._parse(line.decode("ascii", "replace").strip())
            except OSError as ex:
                with self.lock:
                    if self.sock:
                        try:
                            self.sock.close()
                        except OSError:
                            pass
                    self.sock = None
                    self.state["connected"] = False
                if self.error_logged != str(ex):
                    log("Denon: %s:%d unreachable (%s), retrying" % (self.host, self.port, ex))
                    self.error_logged = str(ex)
                time.sleep(backoff)
                backoff = min(60, backoff * 2)

    def _parse(self, line):
        if not line:
            return
        st, value = self.state, None
        if line.startswith("PW"):
            st["power"] = line[2:]
        elif line.startswith("MVMAX"):
            return
        elif line.startswith("MV"):
            value = denon_volume(line[2:].strip())
            if value is not None:
                st["volume"] = value
        elif line.startswith("MU"):
            st["mute"] = line[2:] == "ON"
        elif line.startswith("SI"):
            st["source"] = line[2:]
        elif line.startswith("MS") and not line[2:].startswith("QUICK"):
            st["mode"] = line[2:]
        elif line.startswith("SD"):
            st["inputMode"] = line[2:]
        elif line.startswith("ZM"):
            if line[2:] == "OFF":
                st["power"] = "STANDBY"
        else:
            return
        st["at"] = time.time()

    def send(self, *commands):
        with self.send_lock:
            for command in commands:
                wait = max(self.last_send + 0.06, self.quiet_until) - time.time()
                if wait > 0:
                    time.sleep(wait)
                with self.lock:
                    s = self.sock
                if not s:
                    raise RuntimeError("denon_unreachable")
                try:
                    s.sendall((command + "\r").encode("ascii"))
                except OSError:
                    raise RuntimeError("denon_unreachable")
                self.last_send = time.time()
                if command == "PWON":
                    self.quiet_until = self.last_send + 4.0

    def refresh(self):
        try:
            self.send("PW?")
            time.sleep(0.3)
            if self.state.get("power") == "ON":
                self.send("SI?", "MV?", "MU?", "MS?", "SD?")
        except RuntimeError:
            pass

    def _poll(self):
        while True:
            time.sleep(self.POLL_S)
            if self.state["connected"]:
                self.refresh()

    def set_volume(self, db):
        db = max(-80.0, min(float(self.max_volume), float(db)))
        self.send(denon_volume_code(db))
        return db

    def set_output(self, output):
        source = (self.hdmi_input if output == "hdmi" else self.analog_input if output == "analog"
                  else self.multich_input if output == "multich" else None)
        if not source:
            raise ValueError("bad_output")
        self.send("SI" + source)
        threading.Timer(1.5, self.refresh).start()     # the decoding follows the new input

    def view(self):
        st = dict(self.state)
        src = st.get("source")
        st.update({"output": "hdmi" if src == self.hdmi_input else "analog" if src == self.analog_input
                   else "multich" if self.multich_input and src == self.multich_input else ("other" if src else None),
                   "inputs": {"hdmi": self.hdmi_input, "analog": self.analog_input, "multich": self.multich_input},
                   "maxVolume": self.max_volume,
                   "modeLabel": DENON_DECODING.get(st.get("mode") or "", (st.get("mode") or "").title() or None),
                   "name": "Denon"})
        return st


def probe_pi(address, libraries=None):
    """The Pi's MPD as the settings page shows it: its version (the SACD one?), its outputs, its database, and which
    libraries it sees (each chosen library must be a folder at the top of MPD's music)."""
    h, sep, port = address.rpartition(":")
    host, port = (h, int(port)) if sep and port.isdigit() else (address, 6600)
    mpd = MpdClient(host, port, timeout=5)
    try:
        stats = dict(mpd.command("stats"))
        version = mpd.version
        plugins = {v for k, v in mpd.command("decoders") if k == "plugin"}
        outputs = [{"name": o.get("outputname"), "enabled": o.get("outputenabled") == "1"}
                   for o in mpd.objects(mpd.command("outputs"), starts=("outputid",))]
        dirs = [o.get("directory") for o in mpd.objects(mpd.command("lsinfo", "")) if o.get("directory")]
    except MpdError as ex:
        text = str(ex)
        return {"code": "not_mpd" if "not an MPD" in text else "unreachable", "target": "%s:%d" % (host, port), "detail": text[:120]}
    finally:
        mpd._drop()
    libs = [str(x) for x in (libraries if isinstance(libraries, list) else LIBRARIES) if str(x).strip()]
    return {"code": "ok", "target": "%s:%d" % (host, port), "version": version, "sacd": "sacdiso" in plugins, "outputs": outputs,
            "songs": int(stats.get("songs") or 0), "albums": int(stats.get("albums") or 0), "dbUpdate": int(stats.get("db_update") or 0),
            "dirs": dirs, "libraries": [{"name": x, "seen": x in dirs} for x in libs]}


def probe_denon(address):
    """For the settings page: connects, asks PW? (answered even in standby), then the input; says what happened."""
    host, sep, port = address.rpartition(":")
    host, port = (host, int(port)) if sep and port.isdigit() else (address, 23)
    try:
        with socket.create_connection((host, port), timeout=4) as s:
            s.settimeout(0.4)
            s.sendall(b"PW?\r")
            time.sleep(0.1)
            s.sendall(b"SI?\r")
            buf, end = b"", time.time() + 2.5
            while time.time() < end:
                try:
                    data = s.recv(4096)
                except socket.timeout:
                    continue
                if not data:
                    break
                buf += data
            lines = [x.strip() for x in buf.decode("ascii", "replace").split("\r") if x.strip()]
    except socket.timeout:
        return {"code": "timeout", "target": "%s:%d" % (host, port)}
    except ConnectionRefusedError:
        return {"code": "refused", "target": "%s:%d" % (host, port)}
    except OSError as ex:
        return {"code": "unreachable", "target": "%s:%d" % (host, port), "detail": str(ex)}
    power = next((x[2:] for x in lines if x.startswith("PW")), None)
    source = next((x[2:] for x in lines if x.startswith("SI")), None)
    if not power:
        return {"code": "silent", "target": "%s:%d" % (host, port)}
    return {"code": "ok", "power": power, "source": source, "target": "%s:%d" % (host, port)}


DENON = (Denon(SETTINGS["denon_address"], SETTINGS["denon_hdmi_input"] or "HDP", SETTINGS["denon_analog_input"] or "V.AUX",
               float(SETTINGS["denon_max_volume"]), SETTINGS["pi_host"] and SETTINGS["denon_multich_input"])
         if SETTINGS["denon_address"] else None)
VOLUME_CONTROL = SETTINGS["volume_control"] or ("denon" if DENON else "none")
if VOLUME_CONTROL == "denon" and not DENON:
    VOLUME_CONTROL = "none"


class OppoVolume:
    """The OPPO's own volume (IP control #SVL / #QVL / #MUT), when the settings give it the volume. It acts in the
    player's DAC, on every input (USB and DSD included: measured 2026-11-30, vidinfo's DAC volume followed #SVL). The
    app puts the player's "Output Volume" on Variable (and back on Fixed when another control is chosen) and its own
    "Maximum Volume" to the ceiling of the settings, through the setup menu like the SACD priority. Switching to
    Variable brings back the last volume the player had: a cautious one is set at once. #QVL answers one step under
    the volume just set (60 -> 59): the value set is shown while #QVL is within one step of it."""
    OUTPUT_OSD, MAX_OSD = 2324, 2838         # "Output Volume" (Variable 0, Fixed 1), "Maximum Volume" (0-100)
    SAFE = 30                                # the volume set when the app puts the output on Variable
    lock = threading.Lock()
    volume, mute, at, target, pending = None, None, 0.0, None, None

    @classmethod
    def ceiling(cls):
        return int(SETTINGS["oppo_max_volume"])

    @classmethod
    def set_maximum(cls, value):
        """The player's "Maximum Volume" (0-100; it holds with the remote too). It is a gauge: setupsync wants the
        gauge's own menu as menu and parent, and its index there (measured 2026-11-30: the menu entry's ids are
        accepted but ignored)."""
        OPPO.setup_item(cls.OUTPUT_OSD)                # downloads the menu database
        db = sqlite3.connect(os.path.join(DATA_DIR, "setupmenu.db"))
        try:
            entry = db.execute("SELECT CHILD_MENU_ID FROM setupInfo WHERE ITEM_OSD_ID = ? AND CHILD_MENU_ID IS NOT NULL",
                               (cls.MAX_OSD,)).fetchone()
            gauge = db.execute("SELECT ITEM_IDX FROM setupInfo WHERE CUR_MENU_ID = ? AND ITEM_OSD_ID = ?",
                               (entry[0], cls.MAX_OSD)).fetchone() if entry else None
        finally:
            db.close()
        if not gauge:
            raise RuntimeError("setup_unavailable")
        r = OPPO.http("setupsync", {"menu_id": entry[0], "parent_index": gauge[0], "parent_id": entry[0],
                                    "value": int(value), "connectId": OPPO.connect_id()}, timeout=10)
        if not r.get("success"):
            raise RuntimeError("setup_failed")

    @classmethod
    def setup(cls, variable):
        """Output Volume Variable (+ a cautious volume, the ceiling) or Fixed. False if the player could not be set
        (off: tried again when it answers, see refresh)."""
        path = os.path.join(DATA_DIR, "oppo-volume.json")
        try:
            item = OPPO.setup_item(cls.OUTPUT_OSD)
            saved = read_json(path) or {}
            if not variable and saved.get("maxBefore") is not None:
                try:                                   # the player's own maximum as it was before (settable in Variable)
                    cls.set_maximum(saved["maxBefore"])
                except (OSError, RuntimeError, ValueError) as ex:
                    log("OPPO volume: maximum volume not given back:", ex)
            if variable and saved.get("maxBefore") is None:
                before = volume_probe().get("maximum")
                if before is not None:
                    write_json(path, dict(saved, maxBefore=before))
            if variable:
                OPPO.ip("#SVL %d" % min(cls.SAFE, cls.ceiling()), timeout=3)
            r = OPPO.http("setupsync", {"menu_id": item["options"], "parent_index": item["index"], "parent_id": item["menu"],
                                        "value": 0 if variable else 1, "connectId": OPPO.connect_id()}, timeout=10)
            if not r.get("success"):
                raise RuntimeError("setup_failed")
            if variable:
                OPPO.ip("#SVL %d" % min(cls.SAFE, cls.ceiling()), timeout=3)
                cls.target = min(cls.SAFE, cls.ceiling())
                try:
                    cls.set_maximum(cls.ceiling())
                except (OSError, RuntimeError) as ex:
                    log("OPPO volume: maximum volume not set:", ex)
            log("OPPO volume: output %s" % ("Variable (volume %d, ceiling %d)" % (min(cls.SAFE, cls.ceiling()), cls.ceiling())
                                            if variable else "Fixed"))
            cls.pending, cls.at = None, 0.0
            return True
        except (OSError, RuntimeError, ValueError) as ex:
            log("OPPO volume: output not set yet (%r), tried again when the player answers" % ex)
            cls.pending = variable
            return False

    @classmethod
    def refresh(cls, fresh=False):
        if not fresh and time.time() - cls.at < 4:
            return
        cls.at = time.time()
        if cls.pending is not None:
            cls.setup(cls.pending)
        try:
            reply = OPPO.ip("#QVL", timeout=3) or ""
        except OSError:
            return
        m = re.search(r"OK\s+(\d+|MUTE)", reply)
        if not m:
            return
        if m.group(1) == "MUTE":
            cls.mute = True
        else:
            cls.mute = False
            v = int(m.group(1))
            cls.volume = cls.target if cls.target is not None and abs(cls.target - v) <= 1 else v

    @classmethod
    def set(cls, volume):
        v = max(0, min(cls.ceiling(), int(round(float(volume)))))
        with cls.lock:
            OPPO.ip("#SVL %d" % v, timeout=3)
            cls.target, cls.volume, cls.mute, cls.at = v, v, False, time.time()
        return v

    @classmethod
    def set_mute(cls, on):
        cls.refresh(fresh=True)
        if bool(on) != bool(cls.mute):
            OPPO.ip("#MUT", timeout=3)
            cls.mute, cls.at = bool(on), time.time()

    @classmethod
    def view(cls):
        cls.refresh()
        return {"volume": cls.volume, "mute": cls.mute, "min": 0, "max": cls.ceiling(), "step": 1, "unit": ""}


def volume_mode_sync():
    """At start: the OPPO's output as the settings want it. Variable when the OPPO has the volume; back to Fixed only
    if this app had put it on Variable (DATA_DIR/oppo-volume.json remembers it). Tried every minute while the player
    does not answer."""
    path = os.path.join(DATA_DIR, "oppo-volume.json")
    done = (read_json(path) or {}).get("output")
    want = "variable" if VOLUME_CONTROL == "oppo" else ("fixed" if done == "variable" else None)
    if not want or want == done or not CONFIGURED:
        return
    for _ in range(240):
        time.sleep(20 if _ == 0 else 60)
        if not (getattr(OPPO, "status", None) or {}).get("reachable"):
            continue
        if OppoVolume.setup(want == "variable"):
            saved = read_json(path) or {}
            if want == "fixed":
                saved.pop("maxBefore", None)
            write_json(path, dict(saved, output=want, at=int(time.time())))
            return


def volume_probe():
    """The settings' Test of the OPPO volume: its output (Variable / Fixed), volume and maximum volume."""
    try:
        if not OPPO.powered():
            return {"code": "off"}
        item = OPPO.setup_item(OppoVolume.OUTPUT_OSD)
        out = {"code": "ok", "output": "variable" if item["value"] == 0 else "fixed", "volume": None, "mute": False,
               "maximum": None}
        db = sqlite3.connect(os.path.join(DATA_DIR, "setupmenu.db"))
        try:
            row = db.execute("SELECT CHILD_MENU_ID FROM setupInfo WHERE ITEM_OSD_ID = ? AND CHILD_MENU_ID IS NOT NULL",
                             (OppoVolume.MAX_OSD,)).fetchone()
            cur = db.execute("SELECT PROGRESS_CUR FROM extraInfo WHERE CUR_MENU_ID = ?", (row[0],)).fetchone() if row else None
            out["maximum"] = int(cur[0]) if cur and cur[0] is not None else None
        finally:
            db.close()
        m = re.search(r"OK\s+(\d+|MUTE)", OPPO.ip("#QVL", timeout=3) or "")
        if m:
            out.update(volume=None if m.group(1) == "MUTE" else int(m.group(1)), mute=m.group(1) == "MUTE")
        return out
    except (OSError, RuntimeError, sqlite3.Error) as ex:
        log("volume test:", repr(ex))
        return {"code": "unreachable"}


def power_chain(action, target="all"):
    """The home card's power button. "off": what plays stops, the OPPO goes to standby, and the amplifier too when it
    is on one of the OPPO's inputs (on another source, e.g. the TV, it is left on: someone may be using it), or when
    it is the only target. "on": the OPPO wakes (on its USB input with the Pi) and the amplifier is switched on (on
    its stereo input with the Pi: what plays then picks stereo or multichannel). Runs in the background (waking the
    OPPO can take a minute); returns what it is about to do."""
    if action not in ("on", "off") or target not in ("all", "oppo", "amp"):
        raise ValueError("bad_request")
    dn = DENON.view() if DENON else None
    plan = {"oppo": None, "amp": None}
    if target in ("all", "oppo"):
        plan["oppo"] = action
    if dn and target in ("all", "amp"):
        if action == "off" and dn.get("power") == "ON" and target == "all" and dn.get("output") not in ("hdmi", "analog", "multich"):
            plan["amp"], plan["ampSource"] = "left_on", dn.get("source")
        else:
            plan["amp"] = action

    def run():
        try:
            if plan["oppo"] == "off":
                try:
                    if pi_active():
                        PI.key("stop")
                    elif OPPO.get_status().get("state") in Oppo.BUSY:
                        OPPO.key("stop")
                except Exception as ex:          # noqa: BLE001 - the standby comes anyway
                    log("power off: stop:", repr(ex))
                time.sleep(0.8)
                OPPO.ip("#POF", timeout=5)
                OPPO.status_at = 0
                log("power: OPPO to standby")
            if plan["amp"] == "off" and DENON:
                DENON.send("PWSTANDBY")
                log("power: Denon to standby")
            elif plan["amp"] == "left_on":
                log("power: Denon left on (on %s, not an input of the OPPO)" % plan.get("ampSource"))
            if plan["amp"] == "on" and DENON and DENON.state.get("power") != "ON":
                DENON.send("PWON")
                log("power: Denon on")
                if PI:
                    time.sleep(4.5)               # it takes nothing else for 4 s after PWON
                    try:
                        DENON.set_output("analog")
                    except ValueError:
                        pass
            if plan["oppo"] == "on":
                if PI:
                    PI.oppo_on_usb()
                else:
                    OPPO.wake()
                OPPO.status_at = 0
                log("power: OPPO on")
        except Exception as ex:                   # noqa: BLE001
            log("power %s: %r" % (action, ex))
    threading.Thread(target=run, daemon=True).start()
    return dict(plan, ok=True)


def volume_view():
    """What the volume slider drives, for the page and the Android app's volume keys."""
    if VOLUME_CONTROL == "denon" and DENON:
        dn = DENON.view()
        return {"control": "denon", "available": bool(dn.get("connected")) and dn.get("power") == "ON",
                "volume": dn.get("volume"), "mute": dn.get("mute"), "min": -70.0, "max": float(dn.get("maxVolume")),
                "step": 1.0, "unit": "dB"}
    if VOLUME_CONTROL == "oppo":
        on = bool((getattr(OPPO, "status", None) or {}).get("reachable"))   # the last status (called while building it)
        if not on:
            return {"control": "oppo", "available": False, "volume": OppoVolume.volume, "mute": OppoVolume.mute,
                    "min": 0, "max": OppoVolume.ceiling(), "step": 1, "unit": ""}
        return dict(OppoVolume.view(), control="oppo", available=True)
    return {"control": "none", "available": False}


def volume_change(body):
    """POST /api/volume: {"volume": v} (dB for the Denon, 0-max for the OPPO), {"step": n} (n steps up or down) or
    {"mute": bool}."""
    view = volume_view()
    if view["control"] == "none":
        raise ValueError("volume_off")
    if not view.get("available"):
        raise RuntimeError("volume_unavailable")
    if "mute" in body:
        if view["control"] == "denon":
            DENON.send("MUON" if body.get("mute") else "MUOFF")
        else:
            OppoVolume.set_mute(bool(body.get("mute")))
        return volume_view()
    if "step" in body:
        base = view.get("volume")
        if base is None:
            raise RuntimeError("volume_unknown")
        target = float(base) + float(body.get("step") or 0) * float(view["step"])
    elif "volume" in body:
        target = float(body.get("volume"))
    else:
        raise ValueError("bad_request")
    target = max(float(view["min"]), min(float(view["max"]), target))
    if view["control"] == "denon":
        DENON.set_volume(target)
    else:
        OppoVolume.set(target)
    return dict(volume_view(), volume=target if view["control"] == "denon" else int(target))


# ------------------------------------------------------------------------------------------ Zidoo

class OppoDac:
    """What the OPPO's DAC (ES9038PRO) is given while the player is on its USB input, from its kernel log as vidinfo keeps
    it (GET /log): the USB receiver (XMOS) as its source, DSD or PCM (the DAC microcontroller's DSD line, about 2.6 s
    after the start of a track), muted or not, its volume (100: nothing taken off). The sample rate is not in it: the
    USB receiver and the DAC agree on it by themselves, so it comes from what the Zidoo says it sends. The log scrolls
    (the input is polled every 0.6 s, 3 lines each time): the first read takes the whole buffer, the next ones the
    last lines, and the state is kept from one read to the next. Learned 2026-11-25/26 on a UDP-205."""
    LINE = re.compile(r"^\s*([0-9]+\.[0-9]+)q?\s+(.*)$")

    def __init__(self):
        self.reset()

    def reset(self):
        self.state = {"source": None, "mode": None, "modeAt": None, "muted": None, "muteAt": None, "volume": None}
        self.last_t, self.uptime, self.full = 0.0, None, True

    USB_RATE = {0: 44100, 1: 48000, 2: 88200, 3: 96000, 4: 176400, 5: 192000, 6: 352800, 7: 384000, 8: 705600, 9: 768000}

    def poll(self):
        """vidinfo's "usb" block when it has one (GET /audio: no driver query; the XMOS receiver's own rate and DSD
        mode, kept apart from the log's flood), else the log as it scrolls."""
        try:
            with urllib.request.urlopen("http://%s:%d/audio" % (OPPO_HOST, VIDINFO_PORT), timeout=4) as r:
                u = json.loads(r.read().decode("utf-8", "replace")).get("usb")
        except (OSError, ValueError):
            u = None
        if isinstance(u, dict):
            d = u.get("dac") or {}
            return {"source": d.get("source"), "mode": d.get("mode"), "modeAge": d.get("mode_age"), "muted": d.get("muted"),
                    "muteAge": d.get("mute_age"), "volume": d.get("volume"), "usbRate": u.get("rate"),
                    "usbFormat": u.get("format"), "usbDsd": u.get("dsd"), "usbAge": u.get("age"),
                    # MQA recognised by the receiver (its "XU216_MQA_AUTH_STATE": 0 none; 2 and 3 seen on two MQA
                    # albums, 2026-11-26): the OPPO unfolds it itself, the USB rate is then the decoded one (48 -> 96 kHz)
                    "usbMqa": u.get("mqa"), "at": time.time()}
        return self.poll_log()

    def poll_log(self):
        with urllib.request.urlopen("http://%s:%d/log?n=%d&all=1" % (OPPO_HOST, VIDINFO_PORT, 4096 if self.full else 400), timeout=5) as r:
            lines = r.read().decode("utf-8", "replace").splitlines()
        m = re.search(r"uptime ([0-9.]+)", lines[0]) if lines else None
        uptime = float(m.group(1)) if m else None
        if uptime is None:
            raise RuntimeError("vidinfo_log")
        if self.uptime is not None and uptime < self.uptime - 5:
            self.reset()                      # the player started again: its earlier lines are gone
            return self.poll_log()
        since, st = self.last_t, self.state
        for line in lines[1:]:
            mm = self.LINE.match(line)
            if not mm:
                continue
            t, s = float(mm.group(1)), mm.group(2)
            if t <= since:
                continue
            self.last_t = max(self.last_t, t)
            if "ES9038_Set_Source(" in s:
                st["source"] = "USB" if s.split("ES9038_Set_Source(", 1)[1].startswith("1-XMOS") else "player"
            elif "vMCU_Set_DSD(" in s and ("--DSD" in s or "--PCM" in s):
                st["mode"], st["modeAt"] = ("DSD" if "--DSD" in s else "PCM"), t
            elif "ES9038_Mute_2CH(" in s:
                st["muted"], st["muteAt"] = "unMute" not in s, t
            elif "ES9038_Set_Volume_2CH(" in s:
                v = re.search(r"Set_Volume_2CH\(\s*(\d+)", s)
                if v:
                    st["volume"] = int(v.group(1))
        self.uptime, self.full = uptime, False
        return dict(st, modeAge=round(uptime - st["modeAt"], 1) if st["modeAt"] is not None else None,
                    muteAge=round(uptime - st["muteAt"], 1) if st["muteAt"] is not None else None, at=time.time())


def zidoo_rate(hz):
    """2822400 -> "DSD64", 96000 -> "96", 44100 -> "44.1"."""
    try:
        hz = int(hz or 0)
    except (TypeError, ValueError):
        return ""
    if hz >= 2822400:
        return "DSD%d" % round(hz / 44100)
    return ("%g" % (hz / 1000)) if hz else ""


def zidoo_signal(ext, codec, rate, bits, channels):
    """What a track of the Zidoo is, like the OPPO's signal line: "FLAC 24/96 · 5.1", "DSD64 · 2.0", "SACD DSD64 · 5.1"."""
    ext = (ext or "").lower()
    try:
        rate, bits = int(rate or 0), int(bits or 0)
    except (TypeError, ValueError):
        rate, bits = 0, 0
    dsd = rate >= 2822400 or bits == 1 or ext in ("dsf", "dff") or str(codec or "").upper().startswith(("DSD", "DST"))
    if dsd:
        fmt = (zidoo_rate(rate) if rate >= 2822400 else "DSD")
        if ext == "iso":
            fmt = "SACD " + fmt
        if str(codec or "").upper().startswith("DST"):
            fmt += " DST"
    elif rate and bits:
        fmt = "%s %d/%s" % (ext.upper() or "PCM", bits, zidoo_rate(rate))
    else:
        fmt = ext.upper() or None
    return " · ".join(x for x in (fmt, channel_label(channels)) if x) or None


class Zidoo:
    """A Zidoo player plugged into the OPPO's USB DAC input (tested: Z3000 PRO, firmware v1.3.75; Eversolo players
    share its API). The Zidoo tab browses its music library and plays it, the sound going Zidoo → USB → the OPPO's DAC
    → analog outputs → the Denon's analog input. Its HTTP API, port 9529: plain GET, no authentication, JSON (an error
    says "status": 4xx/8xx). Learned on the Z3000 PRO (2026-11-25):
    - its USB audio output is offered ("enable") only while the OPPO is on its USB input, a few seconds after it;
    - setOutInputList?tag=USB&index=<position among the outputs offered> switches it, outputInfo then names the DAC;
    - everSoloPlayInfo.everSoloPlayOutputInfo is what it really sends (PCM / DSD, rate);
    - it wakes up with Wake-on-LAN (getModel's net_mac, learned while it is on; about 15 s to answer), sent as a
      broadcast: from a container, only on the host's network (a Docker bridge does not pass it on).
    Nothing here asks the OPPO anything while it is in standby but #QPW (Oppo.powered)."""
    PORT = 9529
    MUSIC_APP = "com.zidoo.audioplayer"
    USB_INPUT = 5                       # Oppo.SOURCES: USB-AUDIO-IN
    STATES = {3: "PLAY", 4: "PAUSE"}    # getState "state"; anything else: stopped
    # setSacdPreferred?area= / volumeData.sacdArea: which area of a SACD image the Zidoo plays. Taken in the order of
    # the music player's "SACD preferred area" menu (Eversolo's manual: Stereo, Multichannel); the API itself says
    # nothing of the area playing (2026-11-25: same channels, bitrate and USB output, DSD64 2.0, either way)
    SACD_AREAS = {"stereo": 0, "mch": 1}
    POWER_TIMERS = {0: 0, 30: 3, 60: 5, 90: 6, 120: 7}   # minutes -> index of getTimePowerOff's list (0: off)
    # setLoopMode?loop= / getState loopModel, in the order of the music player's play modes (Zidoo's manual: sequential,
    # playlist loop, single track loop, shuffle)
    LOOP_MODES = ("order", "all", "one", "shuffle")

    def __init__(self, address):
        host, sep, port = address.rpartition(":")
        self.host, self.port = (host, int(port)) if sep and port.isdigit() else (address, self.PORT)
        self.file = os.path.join(DATA_DIR, "zidoo.json")
        self.img_dir = os.path.join(DATA_DIR, "zidoo-img")
        self.info = {}
        try:
            with open(self.file, encoding="utf-8") as f:
                self.info = json.load(f)
        except (OSError, ValueError):
            pass
        self.view, self.view_at, self.wanted_at, self.fails = {"on": None}, 0.0, 0.0, 0
        self.scene, self.scene_lock, self.chain_lock = None, threading.Lock(), threading.Lock()
        self.no_image = {}
        self.dac, self.dac_view, self.dac_at = OppoDac(), None, 0.0

    # ------------------------------------------------------------------ the API
    def get(self, path, timeout=5, **params):
        url = "http://%s:%d/%s" % (self.host, self.port, path.lstrip("/"))
        if params:
            url += "?" + urllib.parse.urlencode(params)
        try:
            with urllib.request.urlopen(url, timeout=timeout) as r:
                data = json.loads(r.read() or b"{}")
        except ValueError:
            raise RuntimeError("zidoo_bad_answer")
        if isinstance(data, dict) and data.get("status") not in (None, 200):
            raise RuntimeError("zidoo_refused")
        return data

    def save(self):
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(self.file + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.info, f)
            os.replace(self.file + ".tmp", self.file)
        except OSError as ex:
            log("Zidoo: could not save", self.file, repr(ex))

    def alive(self, timeout=2.5):
        """The Zidoo answers (on). Learns its model and MAC address (for Wake-on-LAN) on the way."""
        try:
            m = self.get("ZidooControlCenter/getModel", timeout=timeout)
        except (OSError, RuntimeError):
            return False
        info = {"mac": m.get("net_mac"), "model": m.get("model"), "firmware": m.get("firmware")}
        if info["mac"] and any(self.info.get(k) != v for k, v in info.items()):
            self.info.update(info)
            self.save()
        return True

    def wol(self):
        """Wake-on-LAN magic packets: to the Zidoo's address (works from a bridged container while the host still
        knows its MAC) and to the broadcast addresses (from a container on the host's network). False: MAC unknown."""
        mac = re.sub(r"[^0-9a-fA-F]", "", self.info.get("mac") or "")
        if len(mac) != 12:
            return False
        packet = b"\xff" * 6 + bytes.fromhex(mac) * 16
        targets = [(self.host, 9), (self.host, 7), ("255.255.255.255", 9)]
        try:
            ip = socket.gethostbyname(self.host)
            targets.append((".".join(ip.split(".")[:3] + ["255"]), 9))
        except OSError:
            pass
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for target in targets:
                try:
                    s.sendto(packet, target)
                except OSError:
                    pass
        return True

    def wake(self, timeout=75):
        if self.alive():
            return True
        if not self.wol():
            raise RuntimeError("zidoo_no_mac")
        log("Zidoo: Wake-on-LAN sent")
        deadline, sent = time.time() + timeout, time.time()
        while time.time() < deadline:
            time.sleep(2)
            if self.alive(timeout=2):
                return True
            if time.time() - sent > 10:
                self.wol()
                sent = time.time()
        return False

    # ------------------------------------------------------------------ what it plays
    def state_view(self):
        s = self.get("ZidooMusicControl/v2/getState", timeout=3)
        m = s.get("playingMusic") or {}
        out = (s.get("everSoloPlayInfo") or {}).get("everSoloPlayOutputInfo") or {}
        vol = s.get("volumeData") or {}
        rate = m.get("sampleRateNumber") or m.get("SampleRate")
        return {"on": True, "state": self.STATES.get(s.get("state"), "STOP"),
                "title": m.get("title"), "artist": m.get("artist"), "album": m.get("album"),
                "albumId": m.get("albumId"), "musicId": m.get("id"),
                "artistId": (str(m.get("artistIds") or "").split(",") or [None])[0] or None,
                "elapsed": round((s.get("position") or 0) / 1000.0, 1), "duration": round((s.get("duration") or 0) / 1000.0, 1),
                "signal": zidoo_signal(m.get("extension"), m.get("codec"), rate, m.get("bits"), m.get("channels")) if m else None,
                "ext": (m.get("extension") or "").lower() or None, "channels": m.get("channels"),
                "out": {"codec": out.get("outPutDecodec"), "rate": out.get("outPutSampleRate"),
                        "bits": out.get("outPutBits"), "channels": out.get("outPutChannels")},
                "volume": {"port": vol.get("volumeTag"), "value": vol.get("currenttVolume"), "max": vol.get("maxVolume"),
                           "mute": vol.get("isMute")},
                "sacdArea": vol.get("sacdArea"),
                "loop": self.LOOP_MODES[s["loopModel"]] if isinstance(s.get("loopModel"), int) and 0 <= s["loopModel"] < 4 else None,
                "at": time.time()}

    def start(self):
        threading.Thread(target=self._poll, daemon=True).start()

    def _poll(self):
        """Its state every 2 s while a page looks at the status (15 s at most while it does not answer); every 8 s
        while it plays with no page open, so that the OPPO's DAC lines (kept about 80 s in vidinfo's log) are read."""
        while True:
            wanted = time.time() - self.wanted_at <= 30
            if not wanted and self.view.get("state") not in ("PLAY", "PAUSE"):
                time.sleep(2)
                continue
            try:
                self.view, self.fails = self.state_view(), 0
                if not self.info.get("mac"):
                    self.alive()              # its MAC, for Wake-on-LAN once it sleeps
                if self.view.get("state") in ("PLAY", "PAUSE") and VIDINFO_PORT and OPPO_HOST and time.time() - self.dac_at > 3.5:
                    self.dac_at = time.time()
                    try:
                        self.dac_view = self.dac.poll()
                    except (OSError, RuntimeError, ValueError):
                        self.dac_view = None  # no vidinfo, the OPPO off: the chain without what its DAC says
            except (OSError, RuntimeError):
                self.fails += 1
                self.view = {"on": False, "at": time.time()}
            self.view_at = time.time()
            time.sleep((2 if wanted else 8) if self.view.get("on") else min(15, 3 * self.fails))

    def brief(self):
        """For /api/status (never waits for the Zidoo): its last known state and what a scene is doing."""
        self.wanted_at = time.time()
        v = dict(self.view)
        if self.dac_view and time.time() - self.dac_view["at"] < 15:
            v["dac"] = self.dac_view
        sc = self.scene
        if sc and (not sc["done"] or time.time() - sc["ended"] < 30):
            v["scene"] = self.scene_view()
        return v

    def refresh_soon(self):
        try:
            self.view, self.view_at = self.state_view(), time.time()
        except (OSError, RuntimeError):
            pass

    # ------------------------------------------------------------------ outputs
    def outputs(self):
        r = self.get("ZidooMusicControl/v2/getInputAndOutputList", timeout=4)
        info = r.get("outputInfo") or {}
        facts = {x.get("title", "").strip(" :："): x.get("value") for x in info.get("infolist") or []}
        outs = [{"tag": o.get("tag"), "name": o.get("name"), "enabled": bool(o.get("enable"))} for o in r.get("outputData") or []]
        cur = r.get("outputIndex")
        current = outs[cur]["tag"] if isinstance(cur, int) and 0 <= cur < len(outs) else None
        device = info.get("format") if current == "USB" and info.get("isConnect") else None
        return {"outputs": outs, "current": current, "device": device,
                "facts": [[k, v] for k, v in facts.items() if k and v]}

    def set_output(self, tag, wait=0):
        """Switches its audio output; the USB output waits (wait s at most) until it is offered (the OPPO on its USB
        input). RuntimeError zidoo_output_unavailable."""
        deadline = time.time() + wait
        while True:
            o = self.outputs()
            if o["current"] == tag:
                return o
            offered = [x for x in o["outputs"] if x["enabled"]]
            pos = next((i for i, x in enumerate(offered) if x["tag"] == tag), None)
            if pos is not None:
                self.get("ZidooMusicControl/v2/setOutInputList", tag=tag, index=pos)
                time.sleep(1.0)
                o = self.outputs()
                if o["current"] == tag:
                    log("Zidoo: output %s (%s)" % (tag, o["device"] or "-"))
                    return o
            if time.time() >= deadline:
                raise RuntimeError("zidoo_output_unavailable")
            time.sleep(1.5)

    # ------------------------------------------------------------------ the chain: Zidoo → USB → OPPO → Denon
    def oppo_on_usb(self, wake=True):
        """The OPPO on its USB input (switched there if needed: what it played stops)."""
        if not CONFIGURED:
            raise RuntimeError("oppo_not_configured")
        if not OPPO.powered():
            # In network standby its HTTP interface answers (Oppo.wake then takes it as on, which is enough for its
            # own playback, 2026-11-25): its input only changes once it is really on, so the power key, then #QPW
            # (answered in standby too) until it says ON.
            if not wake:
                raise RuntimeError("oppo_unreachable")
            log("Zidoo: switching the OPPO on")
            OPPO.remote_key("PON")
            deadline = time.time() + 40
            while not OPPO.powered():
                if time.time() > deadline:
                    raise RuntimeError("oppo_unreachable")
                time.sleep(1.5)
        src, deadline = None, time.time() + 20
        while True:                       # just switched on, it may not say its input at once
            src = OPPO.source(fresh=True, on=True)
            if src or time.time() > deadline:
                break
            time.sleep(1.5)
        if not src or src["id"] != self.USB_INPUT:
            OPPO.set_source(self.USB_INPUT)

    def denon_on(self, output):
        """The Denon on, on the input where the OPPO's analog (or HDMI) outputs arrive. Its volume is never touched."""
        if not DENON or not DENON.state.get("connected"):
            return False
        if DENON.state.get("power") != "ON":
            DENON.send("PWON")
            time.sleep(4.5)                       # the unit takes nothing else for 4 s after PWON
            DENON.refresh()
            time.sleep(0.5)
        if DENON.view().get("output") != output:
            DENON.set_output(output)
        return True

    def ensure_chain(self):
        """Before a play from the Zidoo tab: what is not already so (OPPO on USB, the Zidoo's output on USB, the Denon
        on its analog input) is done; nothing else is touched."""
        with self.chain_lock:
            self.oppo_on_usb()
            self.set_output("USB", wait=20)
            self.denon_on("analog")

    # ------------------------------------------------------------------ scenes (everything on / off)
    SCENES = {
        "on": ["zidoo", "oppo", "usb", "denon", "check"],
        "off": ["pause", "zidoo_off", "oppo_off", "denon_off"],
        "oppo": ["pause", "oppo_player", "denon_hdmi", "zidoo_off"],
    }

    def scene_view(self):
        sc = self.scene
        return {"kind": sc["kind"], "done": sc["done"], "error": sc["error"], "started": sc["started"],
                "seconds": round((sc["ended"] or time.time()) - sc["started"], 1),
                "steps": [dict(s) for s in sc["steps"]]} if sc else None

    def run_scene(self, kind):
        """Starts a scene in the background (one at a time); the page follows it through the status."""
        if kind not in self.SCENES:
            raise ValueError("bad_scene")
        with self.scene_lock:
            if self.scene and not self.scene["done"]:
                return self.scene_view()
            self.scene = {"kind": kind, "done": False, "error": None, "started": time.time(), "ended": 0.0,
                          "steps": [{"id": s, "state": "todo", "detail": None, "seconds": None} for s in self.SCENES[kind]]}
        threading.Thread(target=self._scene, args=(self.scene,), daemon=True).start()
        return self.scene_view()

    def _scene(self, sc):
        log("Zidoo: scene", sc["kind"])
        for step in sc["steps"]:
            step["state"], t0 = "run", time.time()
            try:
                result = self.step(step["id"])
                step["state"] = "skip" if result is False else "ok"
                if isinstance(result, str):
                    step["detail"] = result
            except (OSError, RuntimeError, ValueError) as ex:
                step["state"], step["detail"] = "fail", str(ex)
                sc["error"] = "%s:%s" % (step["id"], ex)
                log("Zidoo: scene %s, step %s failed: %r" % (sc["kind"], step["id"], ex))
            step["seconds"] = round(time.time() - t0, 1)
            if step["state"] == "fail" and step["id"] in ("zidoo", "oppo", "usb"):
                break                         # the rest needs that step
        sc["done"], sc["ended"] = True, time.time()
        self.refresh_soon()
        log("Zidoo: scene %s done in %.0f s%s" % (sc["kind"], sc["ended"] - sc["started"], " (" + sc["error"] + ")" if sc["error"] else ""))

    def step(self, name):
        if name == "zidoo":
            if not self.wake():
                # Wake-on-LAN from a container on a Docker bridge never reaches the network (2026-11-25): the
                # container must be on the host's network
                raise RuntimeError("zidoo_wol_failed")
            try:
                self.get("ZidooControlCenter/Apps/openApp", packageName=self.MUSIC_APP)
            except (OSError, RuntimeError):
                pass                          # the music app plays through the API anyway
            return self.info.get("model") or True
        if name == "oppo":
            self.oppo_on_usb()
            return "USB-AUDIO-IN"
        if name == "usb":
            o = self.set_output("USB", wait=25)
            return o["device"] or True
        if name == "denon":
            return DENON.analog_input if self.denon_on("analog") else False
        if name == "check":
            o = self.outputs()
            if o["current"] != "USB" or not o["device"]:
                raise RuntimeError("zidoo_no_dac")
            return o["device"]
        if name == "pause":
            if not self.alive():
                return False
            if self.STATES.get(self.get("ZidooMusicControl/v2/getState", timeout=3).get("state")) == "PLAY":
                self.get("ZidooMusicControl/v2/playOrPause")
                return True
            return False
        if name == "zidoo_off":
            if not self.alive():
                return False
            # its "Standby" key leaves it awake (it still answered 90 s later, 2026-11-25); "Poweroff" is the standby
            # its remote's power key gives (red light), from which Wake-on-LAN starts it again in about 15 s
            self.get("ZidooControlCenter/RemoteControl/sendkey", key="Key.PowerOn.Poweroff")
            return True
        if name == "oppo_off":
            if not CONFIGURED or not OPPO.powered():
                return False
            OPPO.remote_key("POF")
            return True
        if name == "denon_off":
            if not DENON or DENON.state.get("power") != "ON":
                return False
            DENON.send("PWSTANDBY")
            return True
        if name == "oppo_player":
            if not CONFIGURED or not OPPO.powered():
                return False
            src = OPPO.source(fresh=True, on=True)
            if src and src["id"]:
                OPPO.set_source(0)
                return True
            return False
        if name == "denon_hdmi":
            if not DENON or DENON.state.get("power") != "ON":
                return False
            if DENON.view().get("output") != "hdmi":
                DENON.set_output("hdmi")
            return DENON.hdmi_input
        raise ValueError("bad_step")

    # ------------------------------------------------------------------ the library
    @staticmethod
    def album_item(a):
        return {"id": a.get("id"), "title": a.get("name"), "artist": a.get("artist"), "year": a.get("pubDate") or None,
                "iso": str(a.get("directoryUri") or "").lower().endswith(".iso") or None}

    def albums(self, start, count, sort):
        params = {"new": {"sortNew": 0}, "az": {"sort": 0}, "year": {"sort": 4}}.get(sort, {"sortNew": 0})
        r = self.get("ZidooMusicControl/v2/getAlbums", start=start, count=count, **params)
        items = [self.album_item(a) for a in r.get("array") or []]
        self.warm("album", [a["id"] for a in items])
        return {"total": r.get("total") or 0, "items": items}

    def artists(self, start, count):
        r = self.get("ZidooMusicControl/v2/getArtists", start=start, count=count, sort=0)
        items = [{"id": a.get("id"), "name": a.get("name")} for a in r.get("array") or []]
        self.warm("artist", [a["id"] for a in items])
        return {"total": r.get("total") or 0, "items": items}

    def artist(self, artist_id):
        r = self.get("ZidooMusicControl/v2/getArtistAlbums", id=artist_id, start=0, count=200)
        items = [self.album_item(a) for a in r.get("array") or []]
        self.warm("album", [a["id"] for a in items])
        return {"total": r.get("total") or 0, "items": items}

    @staticmethod
    def track_item(m):
        rate = m.get("SampleRate") or m.get("sampleRateNumber")
        return {"id": m.get("id"), "n": m.get("number"), "disc": m.get("diskNumber") or 1, "title": m.get("title"),
                "artist": m.get("artist"), "album": m.get("album"), "albumId": m.get("albumId"),
                "duration": round((m.get("duration") or 0) / 1000.0), "ext": (m.get("extension") or "").lower(),
                "channels": m.get("channels") or 0, "channels2": m.get("channels_second") or 0,
                "signal": zidoo_signal(m.get("extension"), m.get("codec"), rate, m.get("bits"), m.get("channels")),
                "uri": m.get("uri")}

    def album(self, album_id):
        r = self.get("ZidooMusicControl/v2/getAlbumMusics", id=album_id, start=0, count=500)
        tracks = [self.track_item(m) for m in r.get("array") or []]
        if not tracks:
            raise RuntimeError("not_found")
        first, raw = tracks[0], (r.get("array") or [{}])[0]
        areas = sorted({x for x in (first["channels"], first["channels2"]) if x})
        iso = first["ext"] == "iso"
        match = oppo_disc_for(first["uri"]) if iso else None
        return {"id": album_id, "title": raw.get("album"), "artist": raw.get("albumArtist") or raw.get("artist"),
                "artistId": (raw.get("artistIdList") or [None])[0], "year": raw.get("date") or None,
                "genre": raw.get("genreName") or None, "duration": sum(x["duration"] for x in tracks), "tracks": tracks,
                "signal": first["signal"], "iso": iso, "areas": areas, "hybrid": iso and len(areas) > 1 and max(areas) > 2,
                "oppoAlbum": match[0]["id"] if match else None}

    def search(self, q):
        out = {}
        for key, path in (("albums", "searchAlbum"), ("artists", "searchArtist"), ("tracks", "searchMusic")):
            try:
                r = self.get("ZidooMusicControl/v2/" + path, key=q, start=0, count=30)
            except (OSError, RuntimeError):
                out[key] = []
                continue
            arr = r.get("array") or []
            out[key] = ([self.album_item(a) for a in arr] if key == "albums" else
                        [{"id": a.get("id"), "name": a.get("name")} for a in arr] if key == "artists" else
                        [self.track_item(m) for m in arr])
        return out

    def warm(self, kind, ids):
        """Fetches the covers of a list ahead (one at a time, in the background): the Zidoo sends 2000 px originals that
        take a while to cut down, the grid then fills at once."""
        todo = [i for i in ids if isinstance(i, int) and not os.path.isfile(os.path.join(self.img_dir, "%s-%d-300.jpg" % (kind, i)))]
        if not todo:
            return
        with self.scene_lock:
            queue = getattr(self, "warm_queue", None)
            if queue is None:
                queue = self.warm_queue = collections.deque()
                threading.Thread(target=self._warm, daemon=True).start()
            queue.extendleft(reversed([(kind, i) for i in todo[:200]]))

    def _warm(self):
        while True:
            try:
                kind, i = self.warm_queue.popleft()
            except IndexError:
                time.sleep(1)
                continue
            self.image(kind, i, 300)

    def image(self, kind, item_id, size):
        """A cover from the Zidoo (album, track), cut down to size (300 / 600 px) and kept in DATA_DIR/zidoo-img.
        None when it has none (remembered an hour)."""
        path = os.path.join(self.img_dir, "%s-%d-%d.jpg" % (kind, item_id, size))
        if os.path.isfile(path):
            return path
        if time.time() - self.no_image.get(path, 0) < 3600:
            return None
        # type: 0 a track, 1 an album, 2 an artist (its photo); the Zidoo sends the original whatever "target" says
        url = "http://%s:%d/ZidooMusicControl/v2/getImage?%s" % (self.host, self.port, urllib.parse.urlencode(
            {"id": item_id, "musicType": 0, "type": {"album": 1, "artist": 2}.get(kind, 0), "target": 32 if kind == "artist" else 16}))
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                data = r.read(20 * 1024 * 1024)
        except OSError:
            return None
        if not image_type(data):
            self.no_image[path] = time.time()
            return None
        os.makedirs(self.img_dir, exist_ok=True)
        Thumbs.ready.wait(5)
        try:
            if Thumbs.PIL:
                with Thumbs.PIL.open(io.BytesIO(data)) as im:
                    im = im.convert("RGB")
                    im.thumbnail((size, size))
                    im.save(path + ".tmp", "JPEG", quality=85)
            else:
                with open(path + ".tmp", "wb") as f:
                    f.write(data)
            os.replace(path + ".tmp", path)
        except Exception as ex:          # a cover Pillow cannot read: none
            log("Zidoo: cover %s %s unreadable: %r" % (kind, item_id, ex))
            self.no_image[path] = time.time()
            return None
        return path

    # ------------------------------------------------------------------ playing
    def play(self, album_id, music_id, index, zone=None):
        """An album of the Zidoo from one of its tracks (index: its position in the album, from 0). A SACD image:
        zone "stereo" or "mch" chooses its area first."""
        self.ensure_chain()
        if zone in self.SACD_AREAS:
            self.get("ZidooMusicControl/v2/setSacdPreferred", area=self.SACD_AREAS[zone])
        self.get("ZidooMusicControl/v2/playMusic", type=4, id=album_id, musicId=music_id or "",
                 musicType=0, trackIndex=max(0, int(index or 0)), sort=0)
        log("Zidoo: plays album %s from track %s%s" % (album_id, index, " (" + zone + ")" if zone else ""))
        threading.Timer(1.5, self.refresh_soon).start()

    def play_on_oppo(self, album_id, number):
        """A multichannel SACD image: the USB link carries 2 channels, so the OPPO plays the same disc image itself
        (OPPO USB Music's library), multichannel area, the Denon on HDMI. The Zidoo is paused. Returns OPPO USB Music's
        album id. RuntimeError not_in_library."""
        a = self.album(album_id)
        match = oppo_disc_for(a["tracks"][0]["uri"]) if a["iso"] else None
        if not match:
            raise RuntimeError("not_in_library")
        album, disc = match
        try:
            self.step("pause")
        except (OSError, RuntimeError):
            pass
        if not OPPO.wake():
            raise RuntimeError("oppo_unreachable")
        if OPPO.sacd_priority() != "mch":
            OPPO.set_sacd_priority("mch")
        self.denon_on("hdmi")
        OPPO.play_requested = time.time()
        OPPO.play(album, disc, max(1, int(number or 1)))
        remember_played(album["id"])
        log("Zidoo: %s - %s in multichannel on the OPPO" % (album["artist"], album["title"]))
        return album["id"]

    def key(self, name):
        if name in ("toggle", "play", "pause"):
            st = self.STATES.get(self.get("ZidooMusicControl/v2/getState", timeout=3).get("state"), "STOP")
            if name == "toggle" or (name == "play") != (st == "PLAY"):
                if st != "PLAY":
                    self.ensure_chain()
                self.get("ZidooMusicControl/v2/playOrPause")
        elif name in ("next", "prev"):
            self.get("ZidooMusicControl/v2/" + ("playNext" if name == "next" else "playLast"))
        elif name == "stop":
            self.get("ZidooControlCenter/RemoteControl/sendkey", key="Key.MediaStop")
        else:
            raise ValueError("unknown_key")
        threading.Timer(0.8, self.refresh_soon).start()

    def set_loop(self, mode):
        if mode not in self.LOOP_MODES:
            raise ValueError("bad_mode")
        self.get("ZidooMusicControl/v2/setLoopMode", loop=self.LOOP_MODES.index(mode))
        threading.Timer(0.5, self.refresh_soon).start()

    def queue(self, start, count):
        r = self.get("ZidooMusicControl/v2/getPlayQueue", start=start, count=count)
        return {"total": r.get("total") or 0, "start": start, "items": [self.track_item(m) for m in r.get("array") or []]}

    def play_queue(self, index, music_id):
        """Jumps to a track of its play queue (index: its position there)."""
        self.ensure_chain()
        self.get("ZidooMusicControl/v2/playQueueMusic", trackIndex=int(index), musicType=0, musicId=music_id or "", fileName="")
        threading.Timer(1.0, self.refresh_soon).start()

    def pause_quietly(self, why):
        """The OPPO left its USB input (an album of its own, another input): the Zidoo would go on playing into the void."""
        try:
            if self.STATES.get(self.get("ZidooMusicControl/v2/getState", timeout=3).get("state")) == "PLAY":
                self.get("ZidooMusicControl/v2/playOrPause")
                log("Zidoo: paused (%s)" % why)
                threading.Timer(1.0, self.refresh_soon).start()
        except (OSError, RuntimeError):
            pass

    def seek(self, seconds):
        self.get("ZidooMusicControl/v2/seekTo", time=int(max(0, float(seconds)) * 1000))
        threading.Timer(0.6, self.refresh_soon).start()

    def power(self, action, minutes=0):
        if action == "reboot":
            self.get("ZidooMusicControl/v2/setPowerOption", tag="reboot")
        elif action == "timer":
            index = self.POWER_TIMERS.get(int(minutes))
            if index is None:
                raise ValueError("bad_timer")
            self.get("ZidooMusicControl/v2/setTimePowerOff", index=index, time=int(minutes) * 60 if index else -1,
                     isCustom="false")
        else:
            raise ValueError("bad_action")

    def device(self):
        """The output and power sheet: its outputs, the timer, its model."""
        on = self.alive()
        out = {"model": self.info.get("model"), "firmware": self.info.get("firmware"), "on": on}
        if out["on"]:
            out.update(self.outputs())
            try:
                r = self.get("ZidooMusicControl/v2/getTimePowerOff", mode=0)
                out["timer"] = next((m for m, i in self.POWER_TIMERS.items() if i == r.get("index")), None)
            except (OSError, RuntimeError):
                out["timer"] = None
        return out


def oppo_disc_for(uri):
    """The OPPO USB Music album and disc of a disc image the Zidoo names ("/Music MCH/Artist/Album/x.iso", or
    "3-/Music MCH/…" with its device number): the same file of the shared music folder. None when not indexed."""
    rel = re.sub(r"^\d+-(?=/)", "", str(uri or "")).strip("/")
    folder, name = os.path.split(rel)
    key = (fold(folder), fold(name))
    with LIB.lock:
        albums = list(LIB.albums.values())
    for exact in (True, False):
        for a in albums:
            for i, d in enumerate(a.get("discs") or []):
                if exact and a["dir"] == folder and d["file"] == name:
                    return a, i
                if not exact and (fold(a["dir"]), fold(d["file"])) == key:
                    return a, i
    # the same file name in a folder of the same name (the Zidoo may see the share from another root)
    tail = (fold(os.path.basename(folder)), fold(name))
    for a in albums:
        for i, d in enumerate(a.get("discs") or []):
            if (fold(os.path.basename(a["dir"])), fold(d["file"])) == tail:
                return a, i
    return None


ZIDOO = Zidoo(SETTINGS["zidoo_host"]) if SETTINGS["zidoo_host"] else None


def zidoo_active(st=None):
    """The Zidoo is what plays (or is paused): the OPPO plays nothing of its own, it is on its USB input (or off).
    st: the OPPO's status when at hand; else what is known of its input."""
    if not ZIDOO:
        return False
    v = ZIDOO.view
    if not (v.get("on") and v.get("state") in ("PLAY", "PAUSE") and v.get("title")):
        return False
    if st is not None:
        return st.get("state") == "INPUT" or not st.get("reachable")
    return not OPPO.now and (OPPO._source or {}).get("id") == Zidoo.USB_INPUT


def zidoo_media(z):
    """The Zidoo playing, in the fields of the OPPO's status that the Android app's lock-screen controls read."""
    elapsed, duration = int(z.get("elapsed") or 0), int(z.get("duration") or 0)
    return {"reachable": True, "state": z.get("state"), "title": z.get("title"), "track": None, "tracks": None, "info": None,
            "album": {"id": "z%s" % z.get("albumId"), "title": z.get("album"), "artist": z.get("artist"), "cover": bool(z.get("albumId"))},
            "elapsed": elapsed, "remaining": max(0, duration - elapsed) if duration else None, "signal": z.get("signal")}


# ------------------------------------------------------------------------------------ Raspberry Pi (MPD)

class MpdError(RuntimeError):
    pass


def mpd_quote(arg):
    return '"' + str(arg).replace("\\", "\\\\").replace('"', '\\"') + '"'


class MpdClient:
    """Minimal client of MPD's text protocol (port 6600): one command connection, thread-safe, reconnected once when it
    dropped; an optional second connection held in "idle" that calls back with the subsystems that changed."""
    def __init__(self, host, port=6600, timeout=10.0):
        self.host, self.port, self.timeout = host, int(port), timeout
        self.lock = threading.Lock()
        self.sock = self.rfile = None
        self.version = None
        self.idle_stop = threading.Event()

    def _connect(self):
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        rfile = s.makefile("rb")
        hello = rfile.readline().decode("utf-8", "replace").strip()
        if not hello.startswith("OK MPD "):
            s.close()
            raise MpdError("not an MPD server: %r" % hello[:60])
        self.version = hello[7:]
        return s, rfile

    def _drop(self):
        for f in (self.rfile, self.sock):
            try:
                if f:
                    f.close()
            except OSError:
                pass
        self.sock = self.rfile = None

    @staticmethod
    def _read(rfile):
        pairs = []
        while True:
            line = rfile.readline()
            if not line:
                raise ConnectionError("MPD closed the connection")
            line = line.decode("utf-8", "replace").rstrip("\n")
            if line == "OK" or line == "list_OK":
                if line == "OK":
                    return pairs
                continue
            if line.startswith("ACK "):
                raise MpdError(line[4:])
            if line.startswith("binary: "):
                data = rfile.read(int(line[8:]))
                rfile.readline()
                pairs.append(("binary", data))
                continue
            k, sep, v = line.partition(": ")
            if sep:
                pairs.append((k, v))

    def _send(self, text):
        with self.lock:
            for attempt in (0, 1):
                try:
                    if self.sock is None:
                        self.sock, self.rfile = self._connect()
                    self.sock.sendall(text.encode("utf-8"))
                    return self._read(self.rfile)
                except MpdError:
                    raise
                except (OSError, ConnectionError) as ex:
                    self._drop()
                    if attempt:
                        raise MpdError("mpd_unreachable: %s" % ex)

    def command(self, cmd, *args):
        return self._send(cmd + "".join(" " + mpd_quote(a) for a in args) + "\n")

    def commands(self, cmds):
        """[(cmd, args...)] as one command list: MPD runs it at once (no listener sees half of it)."""
        return self._send("command_list_begin\n" + "".join(c[0] + "".join(" " + mpd_quote(a) for a in c[1:]) + "\n"
                                                           for c in cmds) + "command_list_end\n")

    @staticmethod
    def objects(pairs, starts=("file", "directory", "playlist")):
        out, cur = [], None
        for k, v in pairs:
            if k in starts:
                cur = {"type": k, k: v}
                out.append(cur)
            elif cur is not None:
                cur[k] = v
        return out

    def start_idle(self, callback, subsystems=("player", "playlist", "options", "update", "database")):
        def run():
            backoff = 1.0
            while not self.idle_stop.is_set():
                s = None
                try:
                    s, rfile = self._connect()
                    s.settimeout(None)
                    backoff = 1.0
                    callback({"connect"})
                    while not self.idle_stop.is_set():
                        s.sendall(("idle " + " ".join(subsystems) + "\n").encode())
                        changed = {v for k, v in self._read(rfile) if k == "changed"}
                        if changed:
                            callback(changed)
                except Exception as ex:          # noqa: BLE001 - the listener must survive anything
                    callback({"disconnect"})
                    if backoff == 1.0:
                        log("Pi: MPD unreachable (%s), retrying" % ex)
                    self.idle_stop.wait(backoff)
                    backoff = min(backoff * 2, 30.0)
                finally:
                    try:
                        if s:
                            s.close()
                    except OSError:
                        pass
        threading.Thread(target=run, name="mpd-idle", daemon=True).start()


class PiPlayer:
    """MPD (its SACD build, github.com/manisiutkin/MPD, with our channel-layout patches) on a Raspberry Pi wired by USB
    to the OPPO's USB DAC input (multichannel XMOS firmware 3.x): it plays everything, the library's files and its SACD
    disc images (either area, DST decoded to native DSD), the OPPO being the DAC. Its music folder holds this library's
    folders under the same names (links to a read-only mount of the same share), so a track's MPD URI is its path
    relative to the music root; a disc image's tracks are <image>/2C_AUDIO__TRACKnnn.iso (stereo area) and
    <image>/MC_AUDIO__TRACKnnn.iso (multichannel area). The queue is MPD's own (gapless, any format, mixed). The Denon
    follows what plays: its multichannel analog input for more than two channels, its stereo (XLR) input for two; its
    volume is never touched. MPD's database is only updated while nothing plays (an update can stop the current song).
    Phones play through the Pi too: AirPlay, Spotify Connect, Tidal Connect (renderers next to MPD; Android casts over
    UPnP to upmpdcli, which drives MPD). oppo-pi-agent on the Pi (port 8095) hands the DAC over between them and MPD and
    tells this service (POST /api/pi/source); a renderer taking it wakes the OPPO (USB input) and the Denon (stereo
    input); MPD about to play has the agent free the DAC first."""
    USB_INPUT = 5
    RENDERERS = ("airplay", "spotify", "tidal")
    ISO_TRACK = re.compile(r"^(?P<image>.+)/(?P<area>MC|2C)_AUDIO__TRACK(?P<n>\d{3})\.iso$")
    STATES = {"play": "PLAY", "pause": "PAUSE", "stop": "STOP"}

    def __init__(self, address):
        host, sep, port = address.rpartition(":")
        self.host, self.port = (host, int(port)) if sep and port.isdigit() else (address, 6600)
        self.mpd = MpdClient(self.host, self.port)
        self.lock, self.chain_lock = threading.Lock(), threading.Lock()
        self.st, self.song, self.at, self.reachable = {}, {}, 0.0, False
        self.areas = {}                       # image URI -> {"mch": [track URIs], "2ch": [...]}
        self.area_file = os.path.join(DATA_DIR, "pi-area.json")
        self.area = self._load_area()         # "mch" or "stereo": which area of a SACD plays
        self.dac, self.dac_state, self.dac_at = OppoDac(), None, 0.0
        self.update_wanted = False
        self.started_at = 0.0
        self.tidal = {}                       # URL token -> (TidalQueue, position)
        self.radio = {}                       # stream address -> station (RadioDirectory)
        self.started_radio_at = 0.0
        self.kbps, self.measuring = {}, set()  # stream address -> bitrate measured on it (kbit/s)
        self.endless_file = os.path.join(DATA_DIR, "pi-endless.json")
        self.radio_mix_file = os.path.join(DATA_DIR, "pi-radio-mix.json")
        try:
            with open(self.radio_mix_file, encoding="utf-8") as f:
                self.radio_mix = json.load(f).get("mix")
        except (OSError, ValueError, AttributeError):
            self.radio_mix = None
        if self.radio_mix not in self.RADIO_MIXES:
            self.radio_mix = "mix"
        self._extending = False
        try:
            with open(self.endless_file, encoding="utf-8") as f:
                self.endless = bool(json.load(f).get("on"))
        except (OSError, ValueError):
            self.endless = False
        self.agent = "http://%s:%d" % (self.host, int(ENV("PI_AGENT_PORT", "8095") or 8095))
        self.renderers, self.agent_down_until = {}, 0.0   # the agent's last word: {source, owner, renderers{…}}
        try:
            with open(os.path.join(DATA_DIR, "pi-radio.json"), encoding="utf-8") as f:
                self.last_radio = json.load(f)
        except (OSError, ValueError):
            self.last_radio = None
        self.dsp_file = os.path.join(DATA_DIR, "pi-dsp.json")
        self.dsp = self._load_dsp()

    # ------------------------------------------------------------------ life
    def start(self):
        self.mpd.start_idle(self._changed)
        threading.Thread(target=self._dac_poll, daemon=True).start()
        threading.Thread(target=self._agent_poll, daemon=True).start()
        threading.Thread(target=self.ensure_libraries, daemon=True).start()
        threading.Thread(target=self._dsp_sync, daemon=True).start()
        threading.Thread(target=self._sim_learn, daemon=True).start()

    def ensure_libraries(self):
        """This service's libraries in MPD's music folder on the Pi (the agent makes a link for a new one and updates
        MPD for it): a library ticked in the settings plays at once."""
        for attempt in range(6):
            got = self.agent_call("/libraries", {"names": LIBRARIES}, timeout=30) if LIBRARIES else {"seen": []}
            if got is not None:
                if got.get("made"):
                    log("Pi: libraries added to MPD:", ", ".join(got["made"]))
                if got.get("missing"):
                    log("Pi: libraries the Pi does not see on its share:", ", ".join(got["missing"]))
                return got
            time.sleep(20)                    # the agent not up yet (the Pi starting)
        return None
    # ------------------------------------------------------------------ the phones' renderers (oppo-pi-agent)
    def agent_call(self, path, body=None, timeout=4):
        """The agent's answer, or None (no agent on this Pi, or down: not asked again for 30 s)."""
        if time.time() < self.agent_down_until:
            return None
        try:
            req = urllib.request.Request(self.agent + path, data=json.dumps(body).encode() if body is not None else None,
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except (OSError, ValueError):
            self.agent_down_until = time.time() + 30
            return None

    def _agent_poll(self):
        """Every 5 s, as well as the agent's own calls (one may be lost, this service may have restarted)."""
        while True:
            got = self.agent_call("/status")
            if isinstance(got, dict):
                self.renderer_update(got)
            time.sleep(5)

    def renderer(self):
        """(source, its state) of the renderer playing now (AirPlay, Spotify Connect, Tidal Connect), or None."""
        r = self.renderers or {}
        src = r.get("source")
        one = (r.get("renderers") or {}).get(src) or {}
        return (src, one) if src in self.RENDERERS and one.get("active") else None

    def renderer_update(self, body):
        before = self.renderer()
        self.renderers = body if isinstance(body, dict) else {}
        now = self.renderer()
        if now and (not before or before[0] != now[0]):
            log("Pi: %s takes the DAC" % (now[1].get("name") or now[0]))
            threading.Thread(target=self.renderer_chain, daemon=True).start()
        elif before and not now:
            log("Pi: %s left the DAC" % (before[1].get("name") or before[0]))

    def renderer_chain(self):
        """A phone plays through a renderer: the OPPO on, on its USB input; the Denon on, on its stereo input."""
        try:
            with self.chain_lock:
                self.oppo_on_usb()
                self.denon_on()
            if DENON and DENON.state.get("connected") and DENON.state.get("power") == "ON" and DENON.view().get("output") != "analog":
                log("Pi: Denon on its stereo input (a phone plays)")
                DENON.set_output("analog")
        except (RuntimeError, ValueError, OSError) as ex:
            log("Pi: could not prepare the chain for the phone:", ex)

    def release(self):
        """Before MPD plays: a renderer holding the DAC lets it go (its session ends on the phone)."""
        got = self.agent_call("/release", {"for": "mpd"}, timeout=20)
        if got and got.get("freed") not in (None, "mpd"):
            log("Pi: %s released the DAC for MPD" % got.get("freed"))
        if self.renderers:
            self.renderers = dict(self.renderers, source=None)

    # ------------------------------------------------------------------ DSP (CamillaDSP on the Pi)
    # The direct MPD output is bit-perfect (and DSD-native). The "OPPO (DSP)" output routes PCM
    # through CamillaDSP (parametric EQ, headroom). DSP on -> enable the DSP output, disable the
    # direct one; DSP off -> the reverse. OPPO USB Music owns the config; the agent writes the plugin
    # template and pushes the EQ live over CamillaDSP's websocket while a track plays.
    DSP_OUTPUT = "OPPO (DSP)"
    DSP_TYPES = ("peaking", "lowshelf", "highshelf", "lowpass", "highpass", "notch")

    DSP_UPSAMPLE = (96000, 192000, 384000)

    @staticmethod
    def dsp_default():
        return {"on": False, "headroom": 0.0, "bands": [], "upsample": 0}

    def _load_dsp(self):
        try:
            with open(self.dsp_file, encoding="utf-8") as f:
                return self.dsp_normalize(json.load(f))
        except (OSError, ValueError):
            return self.dsp_default()

    def dsp_normalize(self, cfg):
        cfg = cfg if isinstance(cfg, dict) else {}
        out = {"on": bool(cfg.get("on")), "headroom": 0.0, "bands": [], "upsample": 0}
        try:
            out["headroom"] = max(-24.0, min(0.0, round(float(cfg.get("headroom") or 0.0), 2)))
        except (TypeError, ValueError):
            out["headroom"] = 0.0
        try:
            up = int(cfg.get("upsample") or 0)
        except (TypeError, ValueError):
            up = 0
        out["upsample"] = up if up in self.DSP_UPSAMPLE else 0
        for b in (cfg.get("bands") or [])[:24]:
            if not isinstance(b, dict):
                continue
            bt = str(b.get("type", "peaking")).lower()
            if bt not in self.DSP_TYPES:
                continue
            try:
                out["bands"].append({
                    "on": bool(b.get("on", True)), "type": bt,
                    "freq": max(10.0, min(22000.0, round(float(b.get("freq", 1000)), 2))),
                    "gain": max(-24.0, min(24.0, round(float(b.get("gain") or 0.0), 2))),
                    "q": max(0.1, min(20.0, round(float(b.get("q") or 0.707), 3)))})
            except (TypeError, ValueError):
                continue
        return out

    def dsp_save(self, cfg):
        tmp = self.dsp_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False)
        os.replace(tmp, self.dsp_file)

    def dsp_outputs(self):
        """(direct output, DSP output) from MPD, or (None, None). The DSP output may be absent on an old Pi."""
        try:
            outs = self.mpd.objects(self.mpd.command("outputs"), starts=("outputid",))
        except MpdError:
            return None, None
        direct = dsp = None
        for o in outs:
            if o.get("outputname") == self.DSP_OUTPUT:
                dsp = o
            else:
                direct = direct or o
        return direct, dsp

    DSD_URI = re.compile(r"\.(dsf|dff)$|\.iso/(2C|MC)_AUDIO__TRACK", re.I)

    def dsp_wanted(self, uri=None):
        """Whether a track goes through CamillaDSP: PCM when the EQ is on or an upsampling rate is set. DSD (DSF, DFF,
        SACD disc images) never does: it stays native on the direct output, whatever the settings."""
        cfg = self.dsp or {}
        if not (cfg.get("on") or cfg.get("upsample")):
            return False
        if uri is None:
            uri = (self.song or {}).get("file") or ""
        return not self.DSD_URI.search(uri or "")

    def dsp_follow(self, uri=None, restart=False):
        """Puts MPD on the output this track needs (see dsp_wanted). The swap pauses MPD: when it happened on a track
        already playing, that track starts again from its beginning (restart) or resumes. True if it swapped."""
        direct, dsp = self.dsp_outputs()
        if not dsp or not direct:
            return False
        want = self.dsp_wanted(uri)
        if want == (dsp.get("outputenabled") == "1") and (direct.get("outputenabled") == "1") != want:
            return False
        try:
            was = dict(self.mpd.command("status")).get("state")
        except MpdError:
            was = None
        if not self.dsp_route(want):
            return False
        if restart and was == "play":
            # The swap pauses MPD, a little later when CamillaDSP has to start: wait for it, then the track again
            # from its beginning (what went out on the wrong output was a fraction of a second).
            deadline = time.time() + 3
            while time.time() < deadline:
                time.sleep(0.2)
                try:
                    st = dict(self.mpd.command("status"))
                    if st.get("state") == "pause":
                        self.mpd.commands([("seekcur", "0"), ("play",)])
                    elif st.get("state") == "play" and float(st.get("elapsed") or 0) > 0.6:
                        break
                except (MpdError, ValueError):
                    break
        return True

    def dsp_agent_cfg(self, cfg):
        """What the Pi's CamillaDSP gets: the EQ only when it is on; the upsampling rate either way."""
        return cfg if cfg.get("on") else dict(cfg, headroom=0.0, bands=[])

    def dsp_route(self, on):
        """Engage the DSP output (disabling the direct one) or the reverse. False if the DSP output is absent."""
        direct, dsp = self.dsp_outputs()
        if not dsp or not direct:
            return False
        try:
            if on:
                self.mpd.commands([("enableoutput", dsp["outputid"]), ("disableoutput", direct["outputid"])])
            else:
                self.mpd.commands([("enableoutput", direct["outputid"]), ("disableoutput", dsp["outputid"])])
        except MpdError:
            return False
        return True

    def dsp_apply(self, cfg):
        cfg = self.dsp_normalize(cfg)
        self.dsp = cfg
        self.dsp_save(cfg)
        got = self.agent_call("/dsp", self.dsp_agent_cfg(cfg), timeout=8)
        try:
            st = dict(self.mpd.command("status"))
            song = dict(self.mpd.command("currentsong")) if st.get("songid") else {}
        except MpdError:
            st, song = {}, {}
        # A swap of MPD's output pauses the stream: resume it where it was.
        if self.dsp_follow(song.get("file") or "") and st.get("state") == "play":
            try:
                self.mpd.command("play")
            except MpdError:
                pass
        return self.dsp_state(agent=got)

    def dsp_state(self, agent="?"):
        _, dsp = self.dsp_outputs()
        if agent == "?":
            agent = self.agent_call("/dsp")
        return {"config": self.dsp,
                "available": bool(dsp),
                "engaged": bool(dsp and dsp.get("outputenabled") == "1"),
                "running": (agent or {}).get("running") if isinstance(agent, dict) else None,
                "live": (agent or {}).get("live") if isinstance(agent, dict) else None}

    def _dsp_sync(self):
        """On start / reconnect, push the saved DSP state to the Pi so it matches OPPO USB Music."""
        for _ in range(6):
            if self.agent_call("/dsp") is not None:
                try:
                    self.dsp_apply(self.dsp)
                except (MpdError, OSError):
                    pass
                return
            time.sleep(20)

    def _changed(self, subsystems):
        self.refresh()
        if subsystems & {"player", "connect"}:
            if self.st.get("state") in ("play", "pause"):
                self.dsp_follow(restart=True)     # PCM through the DSP, DSD on the direct output, track by track
            self.follow_denon()
            got = self.tidal_of(self.song.get("file"))
            if got:
                self.prefetch(*got)
            if self.endless and self.st.get("state") == "play":
                threading.Thread(target=self.radio_extend, daemon=True).start()
            if self.update_wanted and self.st.get("state") in ("stop", "pause"):
                self.update_db()

    def refresh(self):
        try:
            st = dict(self.mpd.command("status"))
            song = dict(self.mpd.command("currentsong")) if st.get("songid") else {}
            ok = True
        except MpdError:
            st, song, ok = {}, {}, False
        with self.lock:
            self.st, self.song, self.at, self.reachable = st, song, time.time(), ok
        return st, song

    def fresh(self, age=0.8):
        if time.time() - self.at > age:
            self.refresh()
        with self.lock:
            return self.st, self.song, self.reachable

    def _dac_poll(self):
        """What the OPPO's DAC is given (vidinfo), every 3.5 s while something plays: the signal chain's last steps."""
        while True:
            time.sleep(3.5)
            if self.st.get("state") != "play" or not VIDINFO_PORT:
                continue
            try:
                self.dac_state, self.dac_at = self.dac.poll(), time.time()
            except Exception:                    # noqa: BLE001 - the chain is only a view
                self.dac_state = None

    # ------------------------------------------------------------------ the library in MPD's terms
    def file_uri(self, album, t):
        return "/".join(x for x in (album["dir"].replace(os.sep, "/"), t["file"].replace(os.sep, "/")) if x)

    def image_uri(self, album, disc):
        return "/".join(x for x in (album["dir"].replace(os.sep, "/"), album["discs"][disc]["file"]) if x)

    def disc_areas(self, image):
        """The image's tracks in each area, from MPD's listing (cached)."""
        got = self.areas.get(image)
        if got is None:
            got = {"mch": [], "2ch": []}
            for o in self.mpd.objects(self.mpd.command("lsinfo", image), starts=("file",)):
                m = self.ISO_TRACK.match(o["file"])
                if m:
                    got["mch" if m.group("area") == "MC" else "2ch"].append(o["file"])
            if not got["mch"] and not got["2ch"]:
                raise RuntimeError("pi_not_in_library")
            self.areas[image] = got
        return got

    def area_for(self, image):
        a = self.disc_areas(image)
        if self.area == "stereo" and a["2ch"] or not a["mch"]:
            return "2ch", a["2ch"]
        return "mch", a["mch"]

    def album_uris(self, album, disc=None, track=None):
        if album["discs"]:
            image = self.image_uri(album, disc or 0)
            _, uris = self.area_for(image)
        else:
            uris = [self.file_uri(album, t) for t in album["tracks"]]
        if not uris:
            raise RuntimeError("pi_nothing_to_play")
        start = min(max(0, (track or 1) - 1), len(uris) - 1)
        return uris, start

    def locate(self, uri):
        """What a URI of MPD's is in the library: {album, disc, n, count, title, area} or None."""
        m = self.ISO_TRACK.match(uri or "")
        rel = m.group("image") if m else uri or ""
        d = rel
        while "/" in d:
            d = d.rsplit("/", 1)[0]
            album = LIB.album(short_id(d.replace("/", os.sep)))
            if not album:
                continue
            name = rel[len(d) + 1:]
            if m:
                disc = next((i for i, x in enumerate(album["discs"]) if x["file"].replace(os.sep, "/") == name), None)
                if disc is None:
                    return None
                n, area = int(m.group("n")), "mch" if m.group("area") == "MC" else "2ch"
                try:
                    count = len(self.disc_areas(rel)[area])
                except (MpdError, RuntimeError):
                    count = None
                tracks = disc_tracks(album, disc)
                toc = sacd_toc(os.path.join(MUSIC_ROOT, album["dir"], album["discs"][disc]["file"])) or {}
                # the titles of the TOC's area (the multichannel one when there is one): the other area's are the same
                # songs, in the same order on the discs seen so far
                title = tracks[n - 1]["title"] if 0 < n <= len(tracks) else None
                return {"album": album, "disc": disc, "n": n, "count": count or len(tracks) or None, "title": title,
                        "area": area, "tocArea": toc.get("area")}
            n = next((i + 1 for i, t in enumerate(album["tracks"]) if t["file"].replace(os.sep, "/") == name), None)
            if n is None:
                return None
            t = album["tracks"][n - 1]
            title = (Edits.get(album["id"]).get("tracks") or {}).get("f:%d" % n) or t.get("title")
            return {"album": album, "disc": None, "n": n, "count": len(album["tracks"]), "title": title, "area": None}
        return None

    # ------------------------------------------------------------------ the chain: Pi → USB → OPPO → Denon
    def oppo_on_usb(self):
        if not CONFIGURED:
            raise RuntimeError("oppo_not_configured")
        if not OPPO.powered():
            log("Pi: switching the OPPO on")
            OPPO.remote_key("PON")
            deadline = time.time() + 40
            while not OPPO.powered():
                if time.time() > deadline:
                    raise RuntimeError("oppo_unreachable")
                time.sleep(1.5)
        src, deadline = None, time.time() + 20
        while True:
            src = OPPO.source(fresh=True, on=True)
            if src or time.time() > deadline:
                break
            time.sleep(1.5)
        if not src or src["id"] != self.USB_INPUT:
            OPPO.set_source(self.USB_INPUT)
            time.sleep(1.0)                   # the XMOS comes back on the USB bus

    def denon_on(self):
        if not DENON or not DENON.state.get("connected"):
            return
        if DENON.state.get("power") != "ON":
            DENON.send("PWON")
            time.sleep(4.5)                   # it takes nothing else for 4 s after PWON
            DENON.refresh()
            time.sleep(0.5)

    def ensure_chain(self):
        self.release()
        with self.chain_lock:
            self.oppo_on_usb()
            self.denon_on()

    def follow_denon(self):
        """The Denon on the input of what plays: multichannel analog for more than two channels, stereo (XLR) for two."""
        st = self.st
        if not DENON or st.get("state") != "play" or not DENON.state.get("connected") or DENON.state.get("power") != "ON":
            return
        try:
            channels = int((st.get("audio") or "").rsplit(":", 1)[1])
        except (IndexError, ValueError):
            return
        output = "multich" if channels > 2 else "analog"
        sent = getattr(self, "denon_sent", None)
        if sent and sent[0] == output and time.time() - sent[1] < 5:
            return                            # just asked (the unit has not answered yet): not twice
        if DENON.view().get("output") != output:
            self.denon_sent = (output, time.time())
            log("Pi: Denon on its %s input (%d channels)" % ("multichannel" if output == "multich" else "stereo", channels))
            try:
                DENON.set_output(output)
            except ValueError:
                pass

    # ------------------------------------------------------------------ playback
    def play(self, album, disc=None, track=None):
        uris, start = self.album_uris(album, disc, track)
        self.ensure_chain()
        self.dsp_follow(uris[start] if 0 <= start < len(uris) else None)
        self.mpd.commands([("clear",)] + [("add", u) for u in uris] + [("play", start)])
        self.started_at = time.time()
        log("Pi: playing %d track(s) from %d: %s" % (len(uris), start + 1, uris[start]))
        self.refresh()

    def key(self, name):
        if self.renderer() and name in ("stop", "pause", "toggle"):
            self.release()                    # a phone plays: it cannot be paused from here, its session is ended
            return "OK"
        st, _, _ = self.fresh(0)
        state = st.get("state")
        cmds = {
            "toggle": [("pause", "1")] if state == "play" else [("play",)] if state == "stop" else [("pause", "0")],
            "play": [("play",)] if state == "stop" else [("pause", "0")],
            "pause": [("pause", "1")], "stop": [("stop",)], "next": [("next",)], "prev": [("previous",)],
            "repeat_all": [("repeat", "1"), ("single", "0")], "repeat_one": [("repeat", "1"), ("single", "1")],
            "repeat_off": [("repeat", "0"), ("single", "0"), ("random", "0")], "shuffle": [("random", "1")],
        }.get(name)
        if cmds is None:
            raise ValueError("bad_key")
        if name in ("toggle", "play") and state != "play":
            self.ensure_chain()
        self.mpd.commands(cmds)
        self.refresh()
        return "OK"

    def seek(self, position):
        self.mpd.command("seekcur", "%.1f" % max(0.0, float(position)))
        self.refresh()

    def sacd_priority(self):
        return self.area

    def set_sacd_priority(self, name):
        """The SACD area played from now on. A disc image playing switches at once: the same track, at the same moment,
        in the other area (stereo / multichannel side by side), and the rest of that disc in the queue follows."""
        if name not in ("mch", "stereo"):
            raise ValueError("bad_priority")
        self.area = name
        try:
            with open(self.area_file, "w", encoding="utf-8") as f:
                json.dump({"area": name}, f)
        except OSError:
            pass
        return self.switch_area("mch" if name == "mch" else "2ch")

    def other_area_uri(self, uri, area):
        """The same track of a disc image in the given area ("mch" / "2ch"), None when that area lacks it."""
        m = self.ISO_TRACK.match(uri or "")
        if not m or ("mch" if m.group("area") == "MC" else "2ch") == area:
            return None
        try:
            uris = self.disc_areas(m.group("image"))[area]
        except (MpdError, RuntimeError):
            return None
        want = "%s/%s_AUDIO__TRACK%s.iso" % (m.group("image"), "MC" if area == "mch" else "2C", m.group("n"))
        return want if want in uris else None

    def switch_area(self, area):
        st, song, ok = self.fresh(0)
        if not ok or st.get("state") not in ("play", "pause") or not st.get("song", "").isdigit():
            return False
        cur, paused = int(st["song"]), st.get("state") == "pause"
        target = self.other_area_uri(song.get("file"), area)
        if not target:
            return False
        elapsed = float(st.get("elapsed") or 0)
        cmds = [("add", target, cur + 1), ("play", cur + 1), ("seekcur", "%.2f" % elapsed), ("delete", cur)]
        if paused:
            cmds.append(("pause", "1"))
        self.mpd.commands(cmds)
        log("Pi: SACD area -> %s at %.1f s: %s" % (area, elapsed, target))
        # the rest of the queue from the same disc image follows (by Id: positions move as items are swapped)
        later = []
        for o in self.mpd.objects(self.mpd.command("playlistinfo"), starts=("file",))[cur + 1:]:
            other = self.other_area_uri(o.get("file"), area)
            if other:
                later.append((o["Id"], other))
        for oid, other in later:
            pos = next((int(o["Pos"]) for o in self.mpd.objects(self.mpd.command("playlistid", oid), starts=("file",))), None)
            if pos is not None:
                self.mpd.commands([("deleteid", oid), ("add", other, pos)])
        self.refresh()
        return True

    def _load_area(self):
        try:
            with open(self.area_file, encoding="utf-8") as f:
                a = json.load(f).get("area")
            return a if a in ("mch", "stereo") else "mch"
        except (OSError, ValueError):
            return "mch"

    # ------------------------------------------------------------------ Tidal through the Pi
    TIDAL_URL = re.compile(r"/pi/tidal/([0-9a-f]{32})\.flac$")

    def tidal_queue(self, kind, ident, ids, start=0, shuffle=False, start_id=None):
        """A TidalQueue of what the page asked for (the same tracks, cache folder and files a play on the OPPO uses)."""
        try:
            start = int(start or 0)
        except (TypeError, ValueError):
            raise ValueError("bad_request")
        key, folder, title, artist, album_id, tracks = TIDAL_PLAYER.build(kind, str(ident or ""), ids)
        if not tracks:
            raise RuntimeError("tidal_empty")
        if start_id:
            found = [i for i, t in enumerate(tracks) if str(t["id"]) == str(start_id)]
            if found:
                start = found[0]
        if shuffle:
            tracks = random.sample(tracks, len(tracks))
            seed = short_id(key + ":" + ",".join(str(t["id"]) for t in tracks))
            key, folder, start = key + ":shuffle:" + seed, "q" + seed, 0
        if not TIDAL_CACHE.state()["writable"]:
            raise RuntimeError("tidal_cache_unwritable")
        q = TidalQueue(key, folder, title, artist, album_id, tracks, TIDAL_CACHE.dir)
        q.order, q.mode = list(range(len(tracks))), "pi"
        os.makedirs(q.dir, exist_ok=True)         # as a play on the OPPO does: the album's folder of the cache
        TIDAL_CACHE.played(folder)
        return q, max(0, min(start, len(tracks) - 1))

    def tidal_uris(self, q):
        """One URL of this service per track (MPD fetches it; the file is cached on the first request)."""
        if len(self.tidal) > 20000:
            for k in list(self.tidal)[:5000]:
                del self.tidal[k]
        uris = []
        for pos in range(len(q.tracks)):
            token = uuid.uuid4().hex
            self.tidal[token] = (q, pos)
            uris.append("%s/pi/tidal/%s.flac" % (DLNA_BASE, token))
        return uris

    def tidal_of(self, uri):
        m = self.TIDAL_URL.search(uri or "")
        return self.tidal.get(m.group(1)) if m else None

    def prefetch(self, q, pos, ahead=2):
        """The next tracks cached while this one plays (MPD opens the next one a few seconds before the end)."""
        if getattr(q, "prefetching", False):
            return
        q.prefetching = True

        def run():
            try:
                for p in range(pos + 1, min(len(q.tracks), pos + 1 + ahead)):
                    TIDAL_PLAYER.ensure(q, p)
            except Exception as ex:          # noqa: BLE001 - the track is fetched again when MPD asks for it
                log("Pi: Tidal track not cached ahead:", repr(ex))
            finally:
                q.prefetching = False
        threading.Thread(target=run, daemon=True).start()

    def play_tidal(self, kind, ident, ids, start=0, shuffle=False, start_id=None):
        q, start = self.tidal_queue(kind, ident, ids, start, shuffle, start_id)
        self.ensure_chain()
        start, info = TIDAL_PLAYER.first_playable(q, start)   # the start track, else the next one Tidal gives
        TIDAL_PLAYER.ensure(q, start, info, strict=True)       # the first track there: MPD starts at once
        uris = self.tidal_uris(q)
        self.dsp_follow(uris[start] if 0 <= start < len(uris) else None)
        self.mpd.commands([("clear",)] + [("add", u) for u in uris] + [("play", start)])
        log("Pi: Tidal %s, %d track(s) from %d" % (q.key, len(uris), start + 1))
        self.prefetch(q, start)
        self.refresh()
        return {"ok": True, "mode": "pi", "start": start}

    # ------------------------------------------------------------------ internet radio
    def play_radio(self, st):
        url = RADIO.clicked(st)
        self.ensure_chain()
        self.radio[url] = st
        self.last_radio = dict(st, url=url)
        try:
            with open(os.path.join(DATA_DIR, "pi-radio.json"), "w", encoding="utf-8") as f:
                json.dump(self.last_radio, f, ensure_ascii=False)
        except OSError:
            pass
        self.started_radio_at = time.time()           # the bitrate MPD gives settles after a few seconds
        self.dsp_follow(url)
        self.mpd.commands([("clear",), ("add", url), ("play", 0)])
        log("Pi: radio %s (%s): %s" % (st["name"], st.get("label") or "?", url))
        self.refresh()
        return {"ok": True, "player": "pi"}

    def radio_of(self, uri):
        if not uri or not re.match(r"^https?://", uri) or self.TIDAL_URL.search(uri):
            return None
        st = self.radio.get(uri)
        if st is None:                        # this service restarted while MPD played it: the station by its address
            key = RadioDirectory.url_key(uri)
            st = next((x for x in list(RADIO.known.values()) + RADIO.favorites if RadioDirectory.url_key(x.get("url")) == key), None)
            if st is None and (self.last_radio or {}).get("url") == uri:
                st = self.last_radio
            if st is not None:
                self.radio[uri] = st
        return st or {"id": None, "name": None, "url": uri, "favicon": "", "quality": "standard", "label": "",
                      "country": "", "countrycode": "", "tags": [], "homepage": ""}

    def measure(self, url, ident):
        """MPD gives no bitrate for FLAC in Ogg: measured once on the stream itself (kept with the station's format)."""
        if url in self.kbps or url in self.measuring:
            return
        self.measuring.add(url)

        def run():
            try:
                k = stream_kbps(url)
                if k:
                    self.kbps[url] = k
                    if ident and ident in RADIO.formats:
                        RADIO.formats[ident]["kbps"] = k
            except Exception as ex:          # noqa: BLE001 - only a figure on the screen
                log("radio: bitrate not measured:", repr(ex))
            finally:
                self.measuring.discard(url)
        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------------ MPD's database
    def library_changed(self):
        """After a rescan that found changes: MPD's database too, at once unless it plays (stopped or paused), else when
        it stops or pauses (an update can cut the song playing)."""
        self.update_wanted = True
        st, _, ok = self.fresh(0)
        if ok and st.get("state") in ("stop", "pause"):
            self.update_db()

    def update_db(self):
        self.update_wanted = False
        self.areas.clear()
        self.agent_call("/libraries", {"names": LIBRARIES}, timeout=30) if LIBRARIES else None   # a new library: its link first
        try:
            for lib in LIBRARIES or [""]:
                self.mpd.command("update", lib) if lib else self.mpd.command("update")
            log("Pi: MPD's database updated")
        except MpdError as ex:
            log("Pi: MPD update failed:", ex)

    # ------------------------------------------------------------------ the queue (MPD's own)
    def item(self, o, added=None):
        radio = self.radio_of(o.get("file"))
        if radio:
            return {"uid": "m" + o.get("Id", ""), "source": "radio", "ids": {"station": radio.get("id")},
                    "title": radio.get("name") or o.get("Name") or o.get("file"), "artist": o.get("Title"), "album": None,
                    "albumId": None, "artistId": None, "cover": RADIO.logo_url(radio),
                    "duration": None, "added": added, "format": None, "state": "cached", "uri": o.get("file")}
        got = self.tidal_of(o.get("file"))
        if got:
            q, pos = got
            t, fmt = q.tracks[pos], q.fmt.get(pos)
            state = q.state[pos]
            return {"uid": "m" + o.get("Id", ""), "source": "tidal", "ids": {"track": t["id"]}, "title": t["title"],
                    "artist": t["artist"], "artistId": t.get("artistId"), "album": t["album"], "albumId": t.get("albumId"),
                    "cover": "/api/cover/t%s" % t["albumId"] if t.get("albumId") else None, "duration": t.get("duration"),
                    "added": added, "format": {"bits": fmt["bits"], "rate": fmt["rate"]} if fmt else None,
                    "state": state if state in ("cached", "downloading", "refused", "failed") else "missing", "uri": o.get("file")}
        loc = self.locate(o.get("file"))
        a = loc["album"] if loc else None
        fmt = None
        if o.get("Format"):
            p = o["Format"].split(":")
            if len(p) == 3 and p[1] != "dsd" and not p[0].startswith("dsd"):
                fmt = {"rate": int(p[0]) if p[0].isdigit() else None, "bits": int(p[1]) if p[1].isdigit() else None,
                       "channels": int(p[2]) if p[2].isdigit() else None}
        if fmt is None and loc and loc["disc"] is None:
            tag = audio_info(os.path.join(MUSIC_ROOT, loc["album"]["dir"], loc["album"]["tracks"][loc["n"] - 1]["file"]))
            if tag.get("rate"):
                fmt = {"rate": tag.get("rate"), "bits": tag.get("bits"), "channels": tag.get("channels")}
        title = (loc and loc["title"]) or re.sub(r"^(MCH|2CH) - \d+ - ", "", o.get("Title") or "") or os.path.basename(o.get("file", ""))
        return {"uid": "m" + o.get("Id", ""), "source": "local",
                "ids": {"album": a["id"], "track": loc["n"], **({"disc": loc["disc"], "area": loc["area"]} if loc["disc"] is not None else {})} if a else {},
                "title": title, "artist": (a and a["artist"]) or o.get("Artist"), "artistId": a and a.get("artistId"),
                "album": (a and a["title"]) or o.get("Album"), "albumId": a and a["id"],
                "cover": "/api/cover/%s" % a["id"] if a and a.get("cover") else None,
                "duration": float(o["duration"]) if o.get("duration") else None, "added": added, "state": "cached",
                "format": fmt, "uri": o.get("file")}

    def view(self, start=None, limit=None):
        if any(v is not None and not str(v).isdigit() for v in (start, limit)):
            raise ValueError("bad_request")
        st, _, _ = self.fresh(0)
        items = self.mpd.objects(self.mpd.command("playlistinfo"), starts=("file",))
        cur = int(st["song"]) if st.get("song", "").isdigit() and st.get("state") in ("play", "pause") else -1
        elapsed = float(st.get("elapsed") or 0)
        remaining = 0
        if cur >= 0:
            remaining = max(0, float(items[cur].get("duration") or 0) - elapsed) + sum(float(x.get("duration") or 0) for x in items[cur + 1:])
        first = max(0, cur) if start is None else int(start)
        page = items[first:first + (min(200, int(limit)) if limit is not None else 100)]
        return {"version": int(st.get("playlist") or 0), "index": cur, "count": len(items), "remaining": int(remaining),
                "from": first, "mode": "queue" if items else "idle", "items": [self.item(o) for o in page], "player": "pi"}

    def _answer(self):
        st, _, _ = self.fresh(0)
        return {"ok": True, "version": int(st.get("playlist") or 0),
                "index": int(st["song"]) if st.get("song", "").isdigit() else -1, "count": int(st.get("playlistlength") or 0)}

    @staticmethod
    def _id(uid):
        uid = str(uid or "")
        if not (uid.startswith("m") and uid[1:].isdigit()):
            raise QueueError("queue_item_unknown", 404)
        return uid[1:]

    def add(self, body):
        if body.get("tidal"):
            return self.add_tidal(body)
        local = body.get("local") or {}
        album = LIB.album(str(local.get("album", "")))
        if not album:
            raise QueueError("not_found", 404)
        track, disc = local.get("track"), local.get("disc")
        if album["discs"]:
            uris, _ = self.album_uris(album, int(disc or 0))
            if track is not None:
                if not 1 <= int(track) <= len(uris):
                    raise QueueError("bad_track", 400)
                uris = [uris[int(track) - 1]]
        else:
            if track is not None:
                if not 1 <= int(track) <= len(album["tracks"]):
                    raise QueueError("bad_track", 400)
                uris = [self.file_uri(album, album["tracks"][int(track) - 1])]
            else:
                uris, _ = self.album_uris(album)
        st, _, _ = self.fresh(0)
        playing = st.get("state") in ("play", "pause") and st.get("song", "").isdigit()
        if body.get("where") == "next" and playing:
            at = int(st["song"]) + 1
            self.mpd.commands([("add", u, at + i) for i, u in enumerate(uris)])
        else:
            self.mpd.commands([("add", u) for u in uris])
        if not playing:
            self.ensure_chain()
            n = int(self.fresh(0)[0].get("playlistlength") or 0)
            self.mpd.command("play", max(0, n - len(uris)))
        return self._answer()

    def add_tidal(self, body):
        td = body.get("tidal") or {}
        q, _ = self.tidal_queue(str(td.get("kind") or ""), td.get("id") or "", td.get("ids"))
        st, _, _ = self.fresh(0)
        playing = st.get("state") in ("play", "pause") and st.get("song", "").isdigit()
        if not playing:
            self.ensure_chain()
            first, info = TIDAL_PLAYER.first_playable(q, 0)
            TIDAL_PLAYER.ensure(q, first, info, strict=True)
        uris = self.tidal_uris(q)
        if body.get("where") == "next" and playing:
            at = int(st["song"]) + 1
            self.mpd.commands([("add", u, at + i) for i, u in enumerate(uris)])
        else:
            self.mpd.commands([("add", u) for u in uris])
        if not playing:
            n = int(self.fresh(0)[0].get("playlistlength") or 0)
            self.mpd.command("play", max(0, n - len(uris)))
        self.prefetch(q, -1)                  # its first tracks cached now
        return dict(self._answer(), added=len(uris))

    def move(self, body):
        self.mpd.command("moveid", self._id(body.get("uid")), int(body.get("to", 0)))
        return self._answer()

    def remove(self, body):
        self.mpd.command("deleteid", self._id(body.get("uid")))
        return self._answer()

    def clear(self, body=None):
        self.mpd.command("clear")
        return self._answer()

    def play_uid(self, body):
        self.ensure_chain()
        self.mpd.command("playid", self._id(body.get("uid")))
        return self._answer()

    # ------------------------------------------------------------------ status, in the OPPO's terms
    @staticmethod
    def audio_format(st):
        """MPD's "audio" field: "dsd64:6" (DSD) or "96000:24:6" (PCM; bits "f" for float) -> (dsd, rate Hz, bits, channels)."""
        p = (st.get("audio") or "").split(":")
        try:
            if len(p) == 2 and p[0].startswith("dsd"):
                return True, int(p[0][3:]) * 44100, 1, int(p[1])
            if len(p) == 3 and p[1] == "dsd":
                return True, int(p[0]) * 8, 1, int(p[2])
            if len(p) == 3:
                return False, int(p[0]), 32 if p[1] == "f" else int(p[1]), int(p[2])
        except ValueError:
            pass
        return None

    def signal(self, st, song, loc):
        f = self.audio_format(st)
        if not f:
            return None
        dsd, rate, bits, ch = f
        if dsd:
            fmt = "DSD%d" % round(rate / 2822400 * 64)
        else:
            ext = os.path.splitext(song.get("file", ""))[1].lstrip(".").upper() or "PCM"
            fmt = "%s %d/%s" % (ext, bits, "%g" % (rate / 1000))
        return " · ".join(x for x in (fmt, channel_label(ch)) if x)

    def chain(self, st, song):
        """For the signal chain card: what MPD sends over USB, what the OPPO's DAC is given (vidinfo), the verdict."""
        f = self.audio_format(st)
        if not f:
            return None
        dsd, hz, bits, ch = f
        channels = channel_label(ch)
        dac = self.dac_state if self.dac_state and time.time() - self.dac_at < 15 else None
        verdict = "pending"
        if dac:
            mode = (dac.get("mode") or "").upper()
            if dac.get("muted") and st.get("state") == "play":
                verdict = "muted"
            elif mode:
                verdict = "native" if (mode == "DSD") == dsd else "converted"
        return {"pi": {"codec": "DSD" if dsd else "PCM", "rate": hz, "bits": None if dsd else bits,
                       "channels": channels, "file": os.path.splitext(song.get("file", ""))[1].lstrip(".").upper()},
                "dac": dac, "verdict": verdict}

    RADIO_ADD = 10                            # tracks added each time the queue nears its end
    # What the radios and the endless play add: library only, half library / half Tidal, or mostly Tidal (discovery)
    RADIO_MIXES = {"library": RADIO_ADD, "mix": (RADIO_ADD + 1) // 2, "discover": 3}

    def set_radio_mix(self, mix):
        if mix not in self.RADIO_MIXES:
            raise ValueError("bad_mix")
        self.radio_mix = mix
        try:
            with open(self.radio_mix_file, "w", encoding="utf-8") as f:
                json.dump({"mix": mix}, f)
        except OSError:
            pass
        return mix

    def set_endless(self, on):
        self.endless = bool(on)
        try:
            with open(self.endless_file, "w", encoding="utf-8") as f:
                json.dump({"on": self.endless}, f)
        except OSError:
            pass
        if self.endless:
            threading.Thread(target=self.radio_extend, daemon=True).start()
        return self.endless

    def tidal_seed(self, song):
        """A Tidal track id to seed the radio from the song playing: its own if it is a Tidal track, else the best
        Tidal match of a library track (by artist and title)."""
        got = self.tidal_of(song.get("file"))
        if got:
            q, pos = got
            return str(q.tracks[pos]["id"])
        artist, title = (song.get("Artist") or "").strip(), (song.get("Title") or "").strip()
        title = re.sub(r"^(?:(?:MCH|2CH|5\.1|ST)\s*-\s*)?\d{1,3}\s*[-.]\s+", "", title, flags=re.I)   # "MCH - 01 - Rosanna"
        if not (TIDAL_ENABLED and artist and title):
            return None
        try:
            tracks = TIDAL_CATALOG.search("%s %s" % (artist, title)).get("tracks") or []
            if not tracks:                    # a title Tidal does not know as written: any track of the artist
                tracks = [tr for tr in TIDAL_CATALOG.search(artist).get("tracks") or [] if fold(tr.get("artist") or "") == fold(artist)]
        except Exception:                     # noqa: BLE001 - Tidal down: no radio this time
            return None
        ft = fold(title)
        best = next((tr for tr in tracks if fold(tr.get("artist") or "") == fold(artist) and ft in fold(tr.get("title") or "")), None)
        return str((best or (tracks[0] if tracks else {})).get("id") or "") or None

    def _library_by_key(self):
        """sim_key(artist) -> the library's artist, and the albums' genre family per artist key."""
        with LIB.lock:
            return {k: ar for ar in LIB.artists for k in sim_keys(ar["name"])}

    def _local_picks(self, artist, queued, want):
        """Library tracks for the endless play: albums of the artists the graph says are like this one (best first,
        with some chance), then of the same genre family. One track per artist, none already queued."""
        by_key = self._library_by_key()
        mine = sim_keys(artist)
        me = next((k for k in mine if k in by_key), mine[0] if mine else "")
        seen_ids = {by_key[k]["id"] for k in mine if k in by_key}
        keys = []
        for k, _ in SimGraph.similar(artist, 80):
            if k in by_key and by_key[k]["id"] not in seen_ids:
                seen_ids.add(by_key[k]["id"])
                keys.append(k)
        learnt = len(keys)
        top, rest = keys[:12], keys[12:]
        random.shuffle(top)
        random.shuffle(rest)
        keys = top + rest
        fam = None
        if me in by_key:
            with LIB.lock:
                fams = collections.Counter(genre_family(LIB.albums[i].get("genre")) for i in by_key[me]["albums"] if i in LIB.albums)
            fams.pop(None, None)
            fam = fams.most_common(1)[0][0] if fams else None
        if fam and fam != "other" and len(keys) < want * 2:      # the graph knows too little yet: the genre family
            with LIB.lock:
                same = [k for k, ar in by_key.items() if ar["id"] not in seen_ids and not seen_ids.add(ar["id"])
                        and any(genre_family((LIB.albums.get(i) or {}).get("genre")) == fam for i in ar["albums"])]
            random.shuffle(same)
            keys += same
        uris = []
        for k in keys:
            ids = list(by_key[k]["albums"])
            random.shuffle(ids)
            for album_id in ids[:2]:
                album = LIB.album(album_id)
                if not album or (not album["discs"] and len(album["tracks"]) < 2):
                    continue                  # one file for a whole album (or a single): not a track to slip in
                try:
                    all_uris, _ = self.album_uris(album)
                except Exception:                 # noqa: BLE001 - an image MPD does not know yet: another album
                    continue
                free = [u for u in all_uris if u not in queued]
                if free:
                    uris.append(random.choice(free))
                    break
            if len(uris) >= want:
                break
        return uris, learnt

    def radio_from(self, album, disc=None, track=None):
        """Radio from a library track: it plays alone, then tracks like it follow (library first, Tidal's radio mixed
        in when connected); the endless play is turned on so that it goes on."""
        uris, start = self.album_uris(album, disc, track)
        self._radio_start(uris[start], album["artist"])

    def radio_artist(self, artist):
        """Radio from a library artist: one of their tracks at random (disc images included), then tracks like them."""
        ids = list(artist["albums"])
        random.shuffle(ids)
        for album_id in ids:
            album = LIB.album(album_id)
            try:
                uris, _ = self.album_uris(album)
            except Exception:                     # noqa: BLE001 - an image MPD does not know yet: another album
                continue
            if not album["discs"] and len(album["tracks"]) < 2 and len(ids) > 1:
                continue                          # one file for a whole album: not the track to start a radio from
            return self._radio_start(random.choice(uris), artist["name"])
        raise RuntimeError("pi_nothing_to_play")

    def _radio_start(self, uri, artist):
        self.ensure_chain()
        self.dsp_follow(uri)
        self.mpd.commands([("clear",), ("add", uri), ("play", 0)])
        self.started_at = time.time()
        log("Pi: radio from", uri)
        self.set_endless(True)
        self.refresh()
        threading.Thread(target=self.radio_extend, args=(True, artist), daemon=True).start()

    def radio_extend(self, force=False, of_artist=None):
        """Roon-style endless play: on the last track of the queue, tracks like what plays are added, never clearing
        the queue. Library first (albums of similar artists, from the learned similarity graph, then of the same
        genre family), mixed with Tidal's track radio when Tidal is connected, which also teaches the graph."""
        if not (self.endless or force) or self._extending:
            return
        self._extending = True
        try:
            st, song, ok = self.fresh(0)
            if not ok or st.get("state") != "play" or not song:
                return
            try:
                index, count = int(st.get("song")), int(st.get("playlistlength") or 0)
            except (TypeError, ValueError):
                return
            if index < count - 1:             # more tracks still queued: nothing to do yet
                return
            if (song.get("file") or "").startswith(("http://", "https://")) and not self.tidal_of(song.get("file")):
                return                        # a radio station: nothing to extend
            got = self.tidal_of(song.get("file"))
            artist = of_artist or (got[0].tracks[got[1]].get("artist") if got else None) or song.get("AlbumArtist") or song.get("Artist") or ""
            items = self.mpd.objects(self.mpd.command("playlistinfo"), starts=("file",))
            queued_files, queued = {it.get("file") for it in items}, set()
            for it in items:
                g = self.tidal_of(it.get("file"))
                if g:
                    queued.add(str(g[0].tracks[g[1]]["id"]))
            ids = []
            tidal_on = TIDAL_ENABLED and TIDAL.status().get("connected")
            if tidal_on:
                seed = self.tidal_seed(song)
                if seed:
                    queued.add(seed)
                    radio = TIDAL_CATALOG.track_radio(seed).get("items") or []
                    names = collections.Counter(tr.get("artist") for tr in radio if tr.get("artist"))
                    if artist and names:      # what Tidal answers is kept: the graph works without Tidal later
                        SimGraph.learn(artist, [(n, min(3, c)) for n, c in names.items()])
                        SimGraph.save()
                    seen = set(queued)
                    for tr in radio:
                        tid = str(tr.get("id") or "")
                        if tid and tid not in seen:
                            seen.add(tid)
                            ids.append(tid)
            if self.radio_mix == "library":
                ids = []                      # Tidal's answer still taught the graph above
            local, learnt = self._local_picks(artist, queued_files, self.RADIO_ADD) if artist else ([], 0)
            n_local = min(len(local), self.RADIO_ADD if not ids else self.RADIO_MIXES.get(self.radio_mix, 5))
            local, ids = local[:n_local], ids[:self.RADIO_ADD - n_local]
            if local:
                self.mpd.commands([("add", u) for u in local])
            if ids:
                self.add_tidal({"tidal": {"kind": "tracks", "ids": ids}})
            if local or ids:
                log("Pi: endless radio after %s: %d library track(s) (%d similar artist(s) known), %d from Tidal"
                    % (artist or "?", len(local), learnt, len(ids)))
        except Exception as ex:               # noqa: BLE001 - the radio is a convenience
            log("Pi: endless radio failed:", repr(ex))
        finally:
            self._extending = False

    LISTENBRAINZ = ("https://labs.api.listenbrainz.org/similar-artists/json?algorithm="
                    "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30&artist_mbids=")

    def _sim_learn(self):
        """Background learner of the similarity graph, slow and polite: for each artist of the library, ListenBrainz's
        similar artists (by MusicBrainz id, no account); with Tidal connected, Tidal's similar artists, then the
        track radio of each Tidal favourite track and of one track of each library album. Nothing is played; each
        seed is asked once."""
        time.sleep(90)
        self.learn = {"phase": None, "done": 0, "total": 0}
        while True:
            try:
                with LIB.lock:
                    artists = [(a["id"], a["name"]) for a in LIB.artists]
                self.learn = {"phase": 1, "done": 0, "total": len(artists)}
                n = 0
                for artist_id, name in artists:               # 1. ListenBrainz
                    self.learn["done"] += 1
                    token = "lb:" + artist_id
                    mbid = (Artists.cached(artist_id) or {}).get("mbid")
                    if not mbid or SimGraph.seen(token):
                        continue
                    try:
                        rows = json.loads(Covers._get(self.LISTENBRAINZ + mbid, timeout=30))
                    except (OSError, ValueError) as ex:
                        log("similarity: ListenBrainz did not answer for", name, repr(ex))
                        time.sleep(60)
                        continue
                    rows = [r for r in rows if isinstance(r, dict) and r.get("name")][:40]
                    top = max((r.get("score") or 0 for r in rows), default=0) or 1
                    SimGraph.learn(name, [(r["name"], 0.5 + 2.5 * (r.get("score") or 0) / top) for r in rows])
                    SimGraph.mark(token)
                    n += 1
                    if n % 10 == 0:
                        SimGraph.save()
                    time.sleep(3)
                SimGraph.save()
                if TIDAL_ENABLED and TIDAL.status().get("connected"):
                    self.learn = {"phase": 2, "done": 0, "total": len(artists)}
                    for artist_id, name in artists:           # 2. Tidal's similar artists
                        self.learn["done"] += 1
                        token = "ta:" + artist_id
                        if SimGraph.seen(token):
                            continue
                        try:
                            found = TIDAL_CATALOG.search(name).get("artists") or []
                            hit = next((x for x in found if same_artist(x.get("name"), name)), None)
                            if hit:
                                similar = TIDAL_CATALOG.artist(str(hit["id"])).get("similar") or []
                                SimGraph.learn(name, [(x["name"], 2.0) for x in similar if x.get("name")])
                        except Exception as ex:   # noqa: BLE001 - one artist does not stop the others
                            if not self._learn_skip(token, name, ex):
                                continue
                        SimGraph.mark(token)
                        SimGraph.save()
                        time.sleep(20)
                    offset = 0
                    self.learn = {"phase": 3, "done": 0, "total": 0}
                    while True:                               # 3. the radio of each favourite track
                        page = TIDAL_CATALOG.favorites("tracks", offset, 100)
                        self.learn["total"] = page.get("total") or 0
                        for tr in page.get("items") or []:
                            self.learn["done"] += 1
                            token = "tr:%s" % tr.get("id")
                            if not tr.get("artist") or SimGraph.seen(token):
                                continue
                            try:
                                radio = TIDAL_CATALOG.track_radio(str(tr["id"])).get("items") or []
                                names = collections.Counter(x.get("artist") for x in radio if x.get("artist"))
                                SimGraph.learn(tr["artist"], [(k, min(3, c)) for k, c in names.items()])
                            except Exception as ex:   # noqa: BLE001 - one track does not stop the others
                                if not self._learn_skip(token, "%s - %s" % (tr["artist"], tr.get("title")), ex):
                                    continue
                            SimGraph.mark(token)
                            SimGraph.save()
                            time.sleep(20)
                        offset += 100
                        if offset >= (page.get("total") or 0):
                            break
                    with LIB.lock:                            # 4. the radio of one track of each library album
                        albums = [(i, a["artist"], [t.get("title") for t in a["tracks"] if t.get("title")]) for i, a in LIB.albums.items()]
                    self.learn = {"phase": 4, "done": 0, "total": len(albums)}
                    for album_id, name, titles in albums:
                        self.learn["done"] += 1
                        token = "al:" + album_id
                        if not titles or SimGraph.seen(token):
                            continue
                        title = re.sub(r"^(?:(?:MCH|2CH|5\.1|ST)\s*-\s*)?\d{1,3}\s*[-.]\s+", "", random.choice(titles), flags=re.I)
                        try:
                            found = TIDAL_CATALOG.search("%s %s" % (name, title)).get("tracks") or []
                            hit = next((x for x in found if same_artist(x.get("artist"), name)), None)
                            if hit:
                                radio = TIDAL_CATALOG.track_radio(str(hit["id"])).get("items") or []
                                names = collections.Counter(x.get("artist") for x in radio if x.get("artist"))
                                SimGraph.learn(name, [(k, min(3, c)) for k, c in names.items()])
                        except Exception as ex:   # noqa: BLE001 - one album does not stop the others
                            if not self._learn_skip(token, "%s - %s" % (name, title), ex):
                                continue
                        SimGraph.mark(token)
                        SimGraph.save()
                        time.sleep(20)
                st = SimGraph.stats()
                log("similarity graph: %d artists, %d links, %d seeds learnt" % (st["artists"], st["links"], st["learnt"]))
                self.learn = {"phase": None, "done": 0, "total": 0}
            except Exception as ex:               # noqa: BLE001 - learning is a convenience: tried again later
                log("similarity learner:", repr(ex))
                self.learn = {"phase": None, "done": 0, "total": 0}
            SimGraph.save()
            time.sleep(6 * 3600)

    def _learn_skip(self, token, what, ex):
        """A Tidal call of the learner failed for one seed. Gone from Tidal's catalogue (a favourite withdrawn, an
        album id that no longer resolves): marked as learnt, so it is not asked again; True. Anything else (network,
        rate limit): a pause, the seed stays for the next cycle; False."""
        if "notfound" in type(ex).__name__.lower() or "not found" in str(ex).lower():
            log("similarity: %s is not on Tidal any more, skipped" % what)
            return True
        log("similarity: Tidal failed for %s: %r" % (what, ex))
        time.sleep(60)
        return False

    def status(self):
        st, song, ok = self.fresh()
        state = self.STATES.get(st.get("state")) if ok else None
        out = {"reachable": ok, "state": state, "track": None, "tracks": None, "elapsed": None, "remaining": None,
               "title": None, "repeat": None, "signal": None, "now": None, "source": None, "player": "pi", "album": None,
               "endless": self.endless}
        if ok:
            out["repeat"] = ("shuffle" if st.get("random") == "1" else "one" if st.get("single") == "1" and st.get("repeat") == "1"
                             else "all" if st.get("repeat") == "1" else "off")
        radio = self.radio_of(song.get("file")) if state in ("PLAY", "PAUSE") and song else None
        got = self.tidal_of(song.get("file")) if state in ("PLAY", "PAUSE") and song else None
        ren = self.renderer() if state != "PLAY" else None
        if ren:
            src, r = ren
            meta, name = r.get("meta") or {}, r.get("name") or src
            cover = meta.get("coverUrl") or ("/api/pi/cover/%s?v=%s" % (src, str(meta["cover"]).rsplit("v=", 1)[-1]) if meta.get("cover") else None)
            out["state"] = "PAUSE" if meta.get("paused") else "PLAY"
            out.update(title=meta.get("title") or name, track=None, tracks=None)
            out["now"] = {"kind": "renderer", "player": "pi", "source": src, "name": name, "title": meta.get("title"),
                          "artist": meta.get("artist"), "songAlbum": meta.get("album"), "device": meta.get("device"), "art": cover}
            out["info"] = {"title": meta.get("title") or name, "artist": meta.get("artist") or name, "album": meta.get("album")}
            out["signal"] = name
            dac = self.dac_state if self.dac_state and time.time() - self.dac_at < 15 else None
            rate = (dac or {}).get("usbRate") or (44100 if src in ("airplay", "spotify") else None)
            mode = ((dac or {}).get("mode") or "").upper()
            out["chain"] = {"pi": {"codec": "PCM", "rate": rate, "bits": 16 if src in ("airplay", "spotify") else None, "channels": "2.0",
                                   "file": {"airplay": "ALAC", "spotify": "Ogg Vorbis", "tidal": "FLAC"}.get(src, "PCM"), "via": name},
                            "dac": dac, "verdict": ("native" if mode == "PCM" else "converted") if mode else "pending"}
        elif radio:
            name = radio.get("name") or song.get("Name") or song.get("file")
            raw = (song.get("Title") or "").strip()
            artist, sep, title = raw.partition(" - ")
            if not sep:
                artist, title = "", raw
            artist, title = artist.strip(), title.strip()
            art = SONG_ART.lookup(artist, title) if artist and title else None
            out["elapsed"] = int(float(st.get("elapsed") or 0))
            out.update(title=title or name, track=None, tracks=None)
            out["now"] = {"kind": "radio", "player": "pi", "station": RADIO.view(radio) | {"name": name}, "artist": artist or None,
                          "title": title or None, "art": art and art.get("art"), "songAlbum": art and art.get("album"),
                          "favorite": bool(radio.get("id")) and RADIO.is_favorite(radio["id"]),
                          "uid": "m" + song.get("Id", ""), "queueVersion": int(st.get("playlist") or 0)}
            out["info"] = {"title": title or name, "artist": artist or name, "album": name}
            f = self.audio_format(st)
            kbps = int(st.get("bitrate") or 0)
            if not kbps:
                kbps = self.kbps.get(song.get("file")) or 0
                if not kbps:
                    self.measure(song.get("file"), radio.get("id"))
            out["bitrate"] = kbps or None
            label = radio.get("label") or ("%d kbit/s" % kbps if kbps else "")
            lossless = radio.get("quality") == "lossless" or label.startswith("FLAC") or "flac" in (radio.get("url") or "").lower()
            if f and not f[0] and lossless:
                label = "FLAC %d/%s" % (f[2], "%g" % (f[1] / 1000))
            if f and not f[0] and kbps and radio.get("id") and time.time() - self.started_radio_at > 8:
                c = (radio.get("codec") or "").upper()
                codec = "FLAC" if lossless and kbps > 400 else ("AAC" if c in ("AAC", "AAC+") else c if c in ("MP3", "OGG") else None)
                if codec:
                    RADIO.learn(radio["id"], codec, f[2], f[1], kbps)
            out["signal"] = " · ".join(x for x in (label, "Radio") if x)
            out["chain"] = self.chain(st, song)
            if out["chain"]:
                out["chain"]["pi"]["file"] = label.split(" ")[0] if label else "Radio"
        elif got:
            q, pos = got
            elapsed = float(st.get("elapsed") or 0)
            duration = float(st.get("duration") or q.tracks[pos].get("duration") or 0)
            out["elapsed"], out["remaining"] = int(elapsed), (max(0, int(duration - elapsed)) if duration else None)
            out["position"], out["duration"] = round(elapsed, 2), (round(duration, 2) if duration else None)
            out.update(track=pos + 1, tracks=len(q.tracks), title=q.tracks[pos]["title"])
            out["now"] = TIDAL_PLAYER.now(q, pos, player="pi", uid="m" + song.get("Id", ""), queueVersion=int(st.get("playlist") or 0))
            out["album"] = TidalPlayer.status_album(out["now"], out)
            fmt = q.fmt.get(pos)
            out["signal"] = ("FLAC %d/%s · Tidal" % (fmt["bits"], "%g" % (fmt["rate"] / 1000))) if fmt else "Tidal"
            out["chain"] = self.chain(st, song)
            if out["chain"]:
                out["chain"]["pi"]["file"] = "FLAC"
        elif state in ("PLAY", "PAUSE") and song:
            loc = self.locate(song.get("file"))
            elapsed = float(st.get("elapsed") or 0)
            duration = float(st.get("duration") or song.get("duration") or 0)
            out["elapsed"], out["remaining"] = int(elapsed), (max(0, int(duration - elapsed)) if duration else None)
            out["position"], out["duration"] = round(elapsed, 2), (round(duration, 2) if duration else None)
            if loc:
                a = loc["album"]
                out.update(track=loc["n"], tracks=loc["count"], title=loc["title"] or song.get("Title"))
                out["now"] = {"album": a["id"], "disc": loc["disc"], "startTrack": loc["n"], "mode": "mpd", "player": "pi",
                              "queueVersion": int(st.get("playlist") or 0), "uid": "m" + song.get("Id", ""),
                              **({"kind": "audio"} if loc["disc"] is None else {"area": loc["area"]})}
                out["album"] = {"id": a["id"], "title": a["title"], "artist": a["artist"], "cover": bool(a["cover"])}
            else:
                out["title"] = song.get("Title") or os.path.basename(song.get("file", ""))
                out["info"] = {"title": out["title"], "artist": song.get("Artist"), "album": song.get("Album")}
            out["signal"] = self.signal(st, song, loc)
            out["chain"] = self.chain(st, song)
        # the OPPO itself (the page's source screen, the player's power): as the page knows it without the Pi
        oppo = OPPO.get_status() if CONFIGURED else {}
        out["pi"] = {"reachable": ok}
        out["reachable"], out["source"] = bool(oppo.get("reachable")), oppo.get("source")
        if not out["reachable"] and state in ("PLAY", "PAUSE"):
            out["reachable"] = True              # MPD plays: the page shows it even if the OPPO did not answer just now
        out["denon"] = DENON.view() if DENON else None
        out["volume"] = volume_view()
        out["pure"] = OPPO.pure if out.get("reachable") else None
        if state == "PLAY" and out.get("position") is not None:
            # MPD's position as of now: its status may be up to a second old (kept 0.8 s, then the OPPO's query above)
            pos = out["position"] + max(0.0, time.time() - self.at)
            out["position"] = round(min(out["duration"], pos) if out.get("duration") else pos, 2)
        return out


PI = PiPlayer(SETTINGS["pi_host"]) if SETTINGS["pi_host"] else None


def pi_active():
    """The Pi is the player: set up, and the Zidoo not playing through the OPPO's USB input at the same time."""
    return bool(PI) and not zidoo_active()


# ------------------------------------------------------------------------------------ Internet radio (Radio Browser)

class RadioDirectory:
    """Internet radio stations from Radio Browser (radio-browser.info: an open, community database of about 50 000
    stations, no account), played by MPD on the Pi. Answers are cached (6 h); a station seen in an answer is kept by its
    id, so the page only ever sends ids. Quality from the codec and the bitrate: "lossless" (FLAC, also FLAC in an Ogg
    stream, about 1400 kbit/s), "high" (AAC 192 kbit/s and up, MP3 and Vorbis/Opus 256 and up), else "standard".
    HLS streams are left out (MPD does not take them). Favourites (and stations added by their address) in
    DATA_DIR/radio.json; logos fetched once into DATA_DIR/radio-logos."""
    SERVERS = ["de1.api.radio-browser.info", "de2.api.radio-browser.info", "fi1.api.radio-browser.info",
               "at1.api.radio-browser.info", "nl1.api.radio-browser.info"]
    TTL = 6 * 3600
    # Genres: Radio Browser's tags are free and in every language; a genre gathers the usual ones
    GENRES = [
        ("jazz", "Jazz", "Jazz", ["jazz", "smooth jazz", "jazz & blues", "big band", "swing", "bebop"]),
        ("classical", "Classique", "Classical", ["classical", "classique", "klassik", "classic", "opera", "baroque", "orchestral"]),
        ("rock", "Rock", "Rock", ["rock", "classic rock", "hard rock", "alternative", "indie", "prog rock", "progressive rock"]),
        ("pop", "Pop", "Pop", ["pop", "hits", "top 40", "adult contemporary", "variety", "variété", "80s", "90s", "oldies"]),
        ("chanson", "Chanson française", "French chanson", ["chanson", "chanson française", "french", "variété française"]),
        ("electronic", "Électro", "Electronic", ["electronic", "electro", "house", "techno", "dance", "trance", "edm"]),
        ("chill", "Ambient et chill", "Ambient & chill", ["ambient", "chillout", "chill", "downtempo", "lounge", "relax"]),
        ("soul", "Soul et funk", "Soul & funk", ["soul", "funk", "r&b", "rnb", "disco", "motown"]),
        ("blues", "Blues", "Blues", ["blues"]),
        ("reggae", "Reggae", "Reggae", ["reggae", "dub", "ska", "dancehall"]),
        ("world", "Musiques du monde", "World music", ["world music", "world", "latin", "african", "afro", "musique du monde"]),
        ("metal", "Metal", "Metal", ["metal", "heavy metal", "death metal", "black metal"]),
        ("hiphop", "Hip-hop", "Hip-hop", ["hip hop", "hip-hop", "rap", "hiphop"]),
        ("folk", "Folk et country", "Folk & country", ["folk", "country", "acoustic", "americana", "bluegrass"]),
        ("talk", "Info et parole", "News & talk", ["news", "talk", "information", "info", "culture", "public radio"]),
    ]
    # Radio France's own high quality streams (AAC 192 kbit/s "hifi"), checked 28/11/2026
    RADIO_FRANCE = [
        ("fip", "FIP", "pop"), ("fipjazz", "FIP Jazz", "jazz"), ("fiprock", "FIP Rock", "rock"), ("fipgroove", "FIP Groove", "soul"),
        ("fipreggae", "FIP Reggae", "reggae"), ("fipelectro", "FIP Électro", "electronic"), ("fipworld", "FIP Monde", "world"),
        ("fipnouveautes", "FIP Nouveautés", "pop"), ("fippop", "FIP Pop", "pop"), ("fipmetal", "FIP Metal", "metal"),
        ("franceculture", "France Culture", "talk"), ("francemusique", "France Musique", "classical"),
        ("francemusiquebaroque", "France Musique Baroque", "classical"), ("francemusiqueopera", "France Musique Opéra", "classical"),
        ("francemusiquelacontemporaine", "France Musique La Contemporaine", "classical"),
        ("francemusiqueconcertsradiofrance", "France Musique Concerts", "classical"), ("francemusiquelajazz", "France Musique La Jazz", "jazz"),
        ("francemusiqueocoramonde", "France Musique Ocora Monde", "world"), ("franceinter", "France Inter", "talk"),
        ("franceinfo", "franceinfo", "talk"), ("mouv", "Mouv'", "hiphop"),
    ]
    # The big French stations (Radio Browser's own popularity is its users', not France's): each one's best stream
    BIG_FR = ["TSF Jazz", "Radio Classique", "Radio Nova", "RTL", "RTL2", "Europe 1", "Nostalgie", "RFM", "Chérie FM", "NRJ",
              "Skyrock", "Fun Radio", "RMC", "Europe 2", "Rire et Chansons", "Jazz Radio", "Radio Meuh", "OÜI FM", "Latina",
              "Sud Radio", "Radio FG", "M Radio", "Alouette", "Radio Nova Classics", "Djam Radio", "Radio Grenouille"]
    TIER = {"lossless": 0, "high": 1, "standard": 2}
    # hosts of other people's streams: their website is not the station's
    STREAM_HOSTS = {"radio.cloud", "live-streams.nl", "xdevel.com", "streamguys.com", "streamguys1.com", "zeno.fm", "radio.co",
                    "revma.com", "streamtheworld.com", "radioca.st", "shoutcast.com", "icecast.com", "infomaniak.ch", "ice.infomaniak.ch",
                    "audiostream.hu", "zetcast.net", "streamingpulse.com", "radioking.com", "radioking.io", "laut.fm", "mixlr.com",
                    "radiojar.com", "securenetsystems.net", "sharp-stream.com", "cesnet.cz", "net-radio.fr", "themediasite.co.uk",
                    "streamserver24.com", "centaury.cl", "rcs.revma.com", "listen2myradio.com", "caster.fm", "mediacp.eu"}
    # What tells the streams of one station apart, not the station: a format, a region, a bitrate, "radio"…
    NAME_NOISE = re.compile(r"\b(flac|aac\+?|acc|aacp|he-?aac|mobile|mp3|ogg|opus|vorbis|hd|hdr|hi-?fi|hq|lossless|hi-?res|uhd|ultra|meta|fixed|low|high|"
                            r"stream|streams|webradio|web|live|eu|us|uk|stereo|radio|radios|the|fm|\d{2,4}\s?k(bps|b)?|\d{2,4}\s?kbit/?s?)\b", re.I)
    NAME_ALIASES = {"paradise world etc mix": "paradise global mix", "paradise world etc": "paradise global mix",
                    "rp main": "paradise main mix", "rp mellow": "paradise mellow mix", "rp rock": "paradise rock mix",
                    "rp global": "paradise global mix", "rp beyond": "paradise beyond", "paradise main": "paradise main mix",
                    "paradise rock": "paradise rock mix", "paradise mellow": "paradise mellow mix", "paradise global": "paradise global mix",
                    "france info": "franceinfo", "mouv": "mouv", "fip electro": "fip electro", "fip world": "fip monde",
                    # Radio Paradise's Main Mix was called Eclectic; names written in one word
                    "paradise eclectic mix": "paradise main mix", "paradise eclectic": "paradise main mix",
                    "radioparadise globalmix": "paradise global mix", "radioparadise mainmix": "paradise main mix",
                    "radioparadise mellowmix": "paradise mellow mix", "radioparadise rockmix": "paradise rock mix",
                    "france musique concerts france": "france musique concerts"}

    def __init__(self, data_dir):
        self.file = os.path.join(data_dir, "radio.json")
        self.logo_dir = os.path.join(data_dir, "radio-logos")
        self.lock = threading.Lock()
        self.cache, self.known, self.server = {}, {}, 0
        RadioDirectory._known_ref = self.known
        self.favorites = self._load()
        self.extra = []
        # radio-extra.json (next to this file): FLAC and high quality streams found outside Radio Browser (hiresaudio.online,
        # lists of HQ streams, the Icecast directory), each one checked from the Pi: it answers, and its real format
        try:
            with open(os.path.join(HERE, "radio-extra.json"), encoding="utf-8") as f:
                listed = json.load(f)
        except (OSError, ValueError):
            listed = []
        for x in list(self.EXTRA) + [x for x in listed if isinstance(x, dict) and x.get("url") and x.get("name")]:
            st = dict({"favicon": "", "codec": "OGG", "bitrate": 0, "quality": "lossless", "label": "FLAC", "votes": 0, "tags": [],
                       "country": "", "countrycode": "", "homepage": ""}, **x)
            st["id"] = st.get("id") or "x" + short_id(st["url"])
            if st.get("genre") and not st["tags"]:
                st["tags"] = [st["genre"]]
            self.known[st["id"]] = st
            self.extra.append(st)
        self.rf = []
        for key, name, genre in self.RADIO_FRANCE:
            st = {"id": "rf-" + key, "name": name, "url": "https://icecast.radiofrance.fr/%s-hifi.aac" % key, "favicon": "",
                  "codec": "AAC", "bitrate": 192, "quality": "high", "label": "AAC 192", "country": "France", "countrycode": "FR",
                  "tags": [genre], "homepage": "https://www.radiofrance.fr", "votes": 100000, "genre": genre, "radiofrance": True}
            self.known[st["id"]] = st
            self.rf.append(st)
        self.rf_logos = False
        # the real format of the stations played here (MPD's), so their badge says it: DATA_DIR/radio-formats.json
        self.formats_file = os.path.join(data_dir, "radio-formats.json")
        try:
            with open(self.formats_file, encoding="utf-8") as f:
                self.formats = json.load(f)
        except (OSError, ValueError):
            self.formats = {}

    # ---------------------------------------------------------------- Radio Browser
    def api(self, path, params=None, ttl=None):
        key = path + "?" + urllib.parse.urlencode(sorted((params or {}).items()))
        hit = self.cache.get(key)
        if hit and time.time() - hit[0] < (self.TTL if ttl is None else ttl):
            return hit[1]
        last = None
        for i in range(len(self.SERVERS)):
            host = self.SERVERS[(self.server + i) % len(self.SERVERS)]
            req = urllib.request.Request("https://%s/json/%s%s" % (host, path, ("?" + urllib.parse.urlencode(params)) if params else ""),
                                         headers={"User-Agent": "OPPOMusic/%s" % VERSION})
            try:
                with urllib.request.urlopen(req, timeout=8) as r:
                    data = json.loads(r.read().decode("utf-8", "replace"))
                self.server = (self.server + i) % len(self.SERVERS)
                self.cache[key] = (time.time(), data)
                return data
            except (OSError, ValueError) as ex:
                last = ex
        if hit:
            return hit[1]                     # an older answer rather than nothing
        raise RuntimeError("radio_unavailable: %s" % last)

    # Lossless stations Radio Browser does not have (checked 28/11/2026: answers, FLAC in Ogg)
    EXTRA = [{"id": "x" + "h2o-annecy-flac", "name": "H2O Lac d'Annecy FLAC", "url": "http://master.net-radio.fr/h2oradio.flac",
              "country": "France", "countrycode": "FR", "tags": ["pop", "hits"], "homepage": "https://www.h2oradio.fr"}]

    @staticmethod
    def quality(codec, bitrate, name="", url=""):
        """Radio Browser's bitrate of a FLAC stream is often wrong (128, 0): a FLAC address or name says it too."""
        codec, bitrate, low = (codec or "").upper(), int(bitrate or 0), ((name or "") + " " + (url or "")).lower()
        if codec == "FLAC" or "flac" in low or (codec == "OGG" and bitrate >= 700):
            return "lossless", "FLAC"
        if codec in ("AAC", "AAC+") and bitrate >= 192:
            return "high", "AAC %d" % bitrate
        if codec in ("MP3", "OGG") and bitrate >= 256:
            return "high", "%s %d" % ("MP3" if codec == "MP3" else "OGG", bitrate)
        return "standard", ("%s %d" % (codec, bitrate) if codec and codec != "UNKNOWN" and bitrate else codec if codec != "UNKNOWN" else "")

    def station(self, s):
        q, label = self.quality(s.get("codec"), s.get("bitrate"), s.get("name"), s.get("url_resolved") or s.get("url"))
        st = {"id": s.get("stationuuid"), "name": (s.get("name") or "").strip(), "url": s.get("url_resolved") or s.get("url"),
              "favicon": s.get("favicon") or "", "codec": s.get("codec"), "bitrate": int(s.get("bitrate") or 0),
              "quality": q, "label": label, "country": s.get("country") or "", "countrycode": s.get("countrycode") or "",
              "tags": [x for x in (s.get("tags") or "").split(",") if x][:6], "homepage": s.get("homepage") or "",
              "votes": int(s.get("votes") or 0)}
        if st["id"]:
            self.known[st["id"]] = st
        return st

    def stations(self, params, limit=60, hq=False, ttl=None):
        p = dict({"hidebroken": "true", "order": "votes", "reverse": "true", "limit": str(limit * 3 if hq else limit)}, **params)
        out, seen = [], set()
        for s in self.api("stations/search", p, ttl):
            if s.get("hls") or not (s.get("url_resolved") or s.get("url")) or not self.base_name(s.get("name")):
                continue
            st = self.station(s)
            key = (st["name"].lower(), st["label"])
            if key in seen or (hq and st["quality"] == "standard"):
                continue
            seen.add(key)
            out.append(st)
        return out[:limit]

    def learn(self, ident, codec, bits, rate, kbps):
        """What MPD measured while a station played: kept, so its badge gives its real format from then on."""
        if not ident:
            return
        new = {"codec": codec, "bits": bits, "rate": rate, "kbps": kbps}
        old = self.formats.get(ident) or {}
        if all(old.get(k) == v for k, v in new.items() if k != "kbps") and abs((old.get("kbps") or 0) - kbps) < 64:
            return
        self.formats[ident] = dict(new, at=int(time.time()))
        try:
            tmp = self.formats_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.formats, f)
            os.replace(tmp, self.formats_file)
        except OSError:
            pass

    @classmethod
    def website(cls, st):
        """The station's website: its own, else the one its stream's address shows (icecast.rtl2.fr -> rtl2.fr), unless
        that is a stream host's; "" when none."""
        if st.get("homepage") and not re.search(r"//(www\.)?example\.(com|org|net)\b", st["homepage"]):
            return st["homepage"]
        host = (urllib.parse.urlsplit(st.get("url") or "").hostname or "").lower()
        labels = host.split(".")
        if len(labels) < 2 or re.match(r"^[\d.]+$", host):
            return ""
        keep = 3 if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in ("co", "com", "org", "net", "ac", "gov") else 2
        domain = ".".join(labels[-keep:])
        if domain in cls.STREAM_HOSTS:
            return ""
        # only when the address carries the station's name (not a host's or a provider's: its logo would be shown)
        label = re.sub(r"[^a-z0-9]", "", labels[-keep])
        name = re.sub(r"[^a-z0-9 ]", "", fold(st.get("name") or ""))
        words = [w for w in name.split() if len(w) >= 3 and w not in ("radio", "flac", "the", "web", "online", "live", "music")]
        if len(label) >= 3 and (label in name.replace(" ", "") or any(w in label for w in words)):
            return "https://" + domain
        return ""

    def view(self, st):
        """A station for the page (its logo through this service); its format as measured here when it played."""
        out = {k: st.get(k) for k in ("id", "name", "quality", "label", "country", "countrycode", "tags", "homepage", "custom", "radiofrance")} | {
            "logo": self.logo_url(st), "ownLogo": bool(self.own_logo(st.get("id"))[0]), "favorite": self.is_favorite(st.get("id"))}
        got = self.formats.get(st.get("id") or "")
        if got and got.get("codec") == "FLAC" and got.get("bits") and got.get("rate"):
            out.update(quality="lossless", label="FLAC %d/%s" % (got["bits"], "%g" % (got["rate"] / 1000)), measured=True)
        elif got and got.get("codec") in ("AAC", "MP3", "OGG") and got.get("kbps"):
            q, label = self.quality(got["codec"], got["kbps"])
            out.update(quality=q, label=label, measured=True)
        m = re.match(r"^FLAC (\d+)/", out.get("label") or "")
        out["hires"] = out["quality"] == "lossless" and bool(m) and int(m.group(1)) >= 24
        return out

    @classmethod
    def base_name(cls, name):
        """The station's name without what tells its streams apart: "Radio Paradise Main Mix (EU) FLAC+meta" and
        "RP MAIN" -> "paradise main mix"."""
        n = fold(name or "")
        n = re.sub(r"[\(\[\{][^\)\]\}]*[\)\]\}]?", " ", n)       # (EU), [Powered by …], {…}
        n = re.sub(r"powered by .*$", " ", n)
        n = re.sub(r"flac\b", " ", n)                                   # "bluesflac"
        n = re.sub(r"\b(aac|acc|mp3|ogg|opus|flac)[a-z0-9+]*\b", " ", n)   # "aac320lc"
        n = re.sub(r"\b\d{2,3}[.,]\d{1,2}\s?(fm|mhz)?\b|\b\d{2,3}\s?mhz\b", " ", n)   # "100.6 fm", "94mhz"
        n = cls.NAME_NOISE.sub(" ", n)                                    # mp3, aac, 192k… before the split below
        n = re.sub(r"(?<=[a-z])(?=\d)", " ", n)                          # "frequence3" -> "frequence 3"
        n = re.sub(r"\b(32|48|64|96|112|128|160|192|256|320|1411|1441)\s?k?\b", " ", n)   # bitrates without "k"
        n = cls.NAME_NOISE.sub(" ", n)
        n = re.sub(r"[^a-z0-9]+", " ", n).strip()
        return cls.NAME_ALIASES.get(n, n)

    @staticmethod
    def url_key(url):
        """A stream's address without what changes between its servers: the domain (not the host) and the path, unless the
        path says nothing ("/", "/stream", "/listen": then the host and port too)."""
        u = urllib.parse.urlsplit(url or "")
        host = (u.hostname or "").lower()
        path = u.path.rstrip("/")
        try:
            port = u.port if u.port not in (None, 80, 443) else ""
        except ValueError:
            port = ""
        if not re.search(r"[a-z0-9]{3,}\.(flac|ogg|aac|mp3|opus)$|/[a-z0-9_-]*\d*[a-z]{3,}[a-z0-9_-]*$", path, re.I) or \
                re.search(r"/(stream|listen|live|radio|;)?$", path, re.I):
            return "%s%s%s" % (host, ":%s" % port if port else "", path)
        domain = ".".join(host.split(".")[-2:])
        return domain + path

    @classmethod
    def ranked(cls, stations, limit=None):
        """Best quality first, then the most liked; one entry per station (its best stream: a station is often listed
        in MP3, AAC and FLAC, and the same stream under several names)."""
        def better(a, b):
            """a rather than b: better quality, then a checked exact format ("FLAC 24/48"), then more votes."""
            ka = (cls.TIER[a["quality"]], "/" not in (a.get("label") or ""), -a["votes"])
            kb = (cls.TIER[b["quality"]], "/" not in (b.get("label") or ""), -b["votes"])
            return ka < kb

        def merge(items, key):
            out = {}
            for st in items:
                k = key(st) or st["id"]
                cur = out.get(k)
                if cur is None:
                    out[k] = st
                    continue
                win, other = (st, cur) if better(st, cur) else (cur, st)
                # the stream kept takes the images and website the others had (one of them may still answer)
                pics = [u for u in [win.get("favicon")] + list(win.get("favicons") or []) + [other.get("favicon")]
                        + list(other.get("favicons") or []) if u]
                pics = list(dict.fromkeys(pics))
                merged = dict(win, votes=max(st["votes"], cur["votes"]), favicon=pics[0] if pics else "", favicons=pics[1:],
                              homepage=win.get("homepage") or other.get("homepage") or "")
                out[k] = merged
                if merged.get("id"):
                    cls_known = getattr(cls, "_known_ref", None)
                    if cls_known is not None:
                        cls_known[merged["id"]] = merged
            return list(out.values())
        once = merge(stations, lambda st: cls.url_key(st.get("url")))              # the same stream listed twice
        best = {st["id"]: st for st in merge(once, lambda st: cls.base_name(st["name"]))}   # a station in several streams
        out = sorted(best.values(), key=lambda st: (cls.TIER[st["quality"]], -st["votes"]))
        return out[:limit] if limit else out

    def big_french(self):
        """BIG_FR found in Radio Browser (names that start the same), each in its best quality, looked up in parallel."""
        def one(name):
            try:
                found = self.stations({"name": name, "countrycode": "FR"}, 20)
            except RuntimeError:
                return None
            want = self.base_name(name)
            same = [st for st in found if self.base_name(st["name"]) == want]
            if same:
                return self.ranked(same, 1)[0]
            if len(want) <= 2:
                return None                           # "M Radio" -> "m": only an exact name
            near = [st for st in found if self.base_name(st["name"]).startswith(want)]   # the main one: the shortest name
            return min(near, key=lambda st: (len(self.base_name(st["name"])), self.TIER[st["quality"]], -st["votes"])) if near else None
        threads, got = [], {}
        for name in self.BIG_FR:
            t = threading.Thread(target=lambda n=name: got.__setitem__(n, one(n)), daemon=True)
            t.start()
            threads.append(t)
        for t in threads:
            t.join(20)
        return [got[n] for n in self.BIG_FR if got.get(n)]

    def enrich_extra(self):
        """The checked stations of radio-extra.json have no logo nor website: Radio Browser's, for the same stream address."""
        todo = [x for x in self.extra if not x.get("favicon") and not x.get("favicons")]

        def one(x):
            try:
                got = self.api("stations/byurl", {"url": x["url"]})
            except RuntimeError:
                return
            for s in got or []:
                if s.get("favicon") and not x.get("favicon"):
                    x["favicon"] = s["favicon"]
                if s.get("homepage") and not x.get("homepage"):
                    x["homepage"] = s["homepage"]
        threads = []
        for x in todo:
            t = threading.Thread(target=one, args=(x,), daemon=True)
            t.start()
            threads.append(t)
            if len(threads) >= 8:
                threads.pop(0).join(15)
        for t in threads:
            t.join(15)

    def warm(self, country="FR"):
        """The home's answers asked once in the background (at start, then every 6 h when used): the tab opens at once."""
        try:
            self.enrich_extra()
            self.home(country)
            log("radio: directory ready")
        except Exception as ex:              # noqa: BLE001 - only a warm-up
            log("radio: directory not reachable yet:", repr(ex))

    def genre_info(self, key):
        return next((g for g in self.GENRES if g[0] == key), None)

    def radio_france(self):
        """Radio France's hifi streams, with the logos Radio Browser has for them (looked up once)."""
        if not self.rf_logos:
            self.rf_logos = True
            brand = {"fip": "https://charte.radiofrance.fr/images/fip/fip-avatar.png",
                     "mouv": "https://charte.radiofrance.fr/images/mouv/mouv-avatar.png"}
            try:
                for st in self.rf:
                    key = st["id"][3:]
                    alts = [brand["fip"]] if key.startswith("fip") else [brand[key]] if key in brand else []
                    for s in self.api("stations/search", {"name": st["name"], "countrycode": "FR", "limit": "30", "order": "votes",
                                                           "reverse": "true"}):
                        f = s.get("favicon") or ""
                        if f.startswith("http") and fold(s.get("name") or "").startswith(fold(st["name"])) and f not in alts:
                            alts.append(f)
                    if key == "franceinfo":
                        alts.append("https://www.radiofrance.fr/external/favicons/franceinfo/favicon.png")
                    st["favicon"], st["favicons"] = (alts[0], alts[1:]) if alts else ("", [])
                main = next((x for x in self.rf if x["id"] == "rf-francemusique"), None)
                for st in self.rf:                    # France Musique's webradios: its logo after their own
                    if main and st["id"].startswith("rf-francemusique") and st is not main:
                        st["favicons"] = list(st.get("favicons") or []) + [main["favicon"]] + list(main.get("favicons") or [])
                        st["favicon"] = st["favicon"] or st["favicons"].pop(0)
            except RuntimeError:
                self.rf_logos = False
        return self.rf

    def genre_stations(self, key, country="", limit=60):
        """A genre's stations (of a country, or the world), ranked."""
        g = self.genre_info(key)
        if not g:
            return []
        found = []
        for tag in g[3]:
            p = {"tag": tag, "tagExact": "true"}
            if country:
                p["countrycode"] = country
            found += self.stations(p, 60 if country else 80)
        if country == "FR" or not country:
            found += [st for st in self.radio_france() if st["genre"] == key]
        found += [x for x in self.extra if (x.get("genre") == key or any(t in g[3] for t in x["tags"]))
                  and (not country or x["countrycode"] == country)]
        return self.ranked(found, limit)

    def lossless(self, params=None):
        """Lossless stations (of a country): FLAC by codec, by a FLAC address in an Ogg stream, or by name."""
        params = params or {}
        found = self.stations(dict({"codec": "FLAC"}, **params), 60) + self.stations(dict({"codec": "OGG"}, **params), 150) \
            + self.stations(dict({"name": "flac"}, **params), 100)
        found += [x for x in self.extra if not params.get("countrycode") or x["countrycode"] == params["countrycode"]]
        return sorted({s["name"].lower(): s for s in found if s["quality"] == "lossless"}.values(), key=lambda s: -s["votes"])

    def genres_view(self, lang="fr"):
        return [{"key": g[0], "name": g[1] if lang == "fr" else g[2]} for g in self.GENRES]

    def home(self, country="", lang="fr"):
        """Each station once on the page, in its best stream and its highest section: lossless in the country, high
        resolution, Radio France, the country's big stations, lossless worldwide, high quality worldwide."""
        out = {"favorites": [self.view(s) for s in self.favorites], "genres": self.genres_view(lang), "country": country}
        lossless_all = self.ranked(self.lossless() + [x for x in self.extra if x["quality"] == "lossless"])
        high_all = self.ranked(self.stations({"bitrateMin": "192"}, 80, hq=True) + [x for x in self.extra if x["quality"] == "high"])
        best = {}                                     # base name -> best stream anywhere on the page
        for st in self.ranked(lossless_all + high_all):
            best.setdefault(self.base_name(st["name"]), st)
        shown = set()

        def take(stations, limit, keep=lambda v: True):
            got = []
            for st in stations:
                k = self.base_name(st["name"])
                if k in shown or (k in best and best[k] is not st and self.TIER[best[k]["quality"]] < self.TIER[st["quality"]]):
                    continue                          # already above, or a better stream of it exists
                v = self.view(st)
                if not keep(v):
                    continue
                shown.add(k)
                got.append(v)
                if len(got) >= limit:
                    break
            return got
        if country:
            out["localLossless"] = take(self.ranked(self.lossless({"countrycode": country})
                                                    + [x for x in self.extra if x["quality"] == "lossless" and x["countrycode"] == country]), 40)
        hires = take(lossless_all, 40, lambda v: v["hires"])
        out["hires"] = sorted(hires, key=lambda v: (-int(re.match(r"^FLAC (\d+)/", v["label"]).group(1)),
                                                    -float(re.match(r"^FLAC \d+/([\d.]+)", v["label"]).group(1))))
        if country == "FR":
            out["radioFrance"] = take(self.radio_france(), 30)
        if country:
            big = self.big_french() if country == "FR" else sorted(self.ranked(self.stations({"countrycode": country}, 80)),
                                                                   key=lambda st: -st["votes"])
            out["local"] = take(big, 40)
        out["lossless"] = take(lossless_all, 40)
        out["high"] = take([st for st in high_all if st["quality"] == "high"], 40)
        return out

    def genre(self, key, country="", lang="fr"):
        g = self.genre_info(key)
        if not g:
            return None
        out = {"key": key, "name": g[1] if lang == "fr" else g[2], "country": country}
        world = self.genre_stations(key, "", 120)
        if country:
            local = self.genre_stations(key, country, 40)
            out["local"] = [self.view(s) for s in local]
            seen = {self.base_name(s["name"]) for s in local}
            world = [s for s in world if self.base_name(s["name"]) not in seen]
        out["lossless"] = [self.view(s) for s in world if s["quality"] == "lossless"][:30]
        out["high"] = [self.view(s) for s in world if s["quality"] == "high"][:30]
        out["other"] = [self.view(s) for s in world if s["quality"] == "standard"][:30]
        return out

    def countries(self):
        """The countries with the most stations, for the explorer."""
        got = self.api("countries", {"order": "stationcount", "reverse": "true", "hidebroken": "true"})
        return [{"code": c.get("iso_3166_1"), "name": c.get("name"), "count": c.get("stationcount")}
                for c in got if c.get("iso_3166_1") and int(c.get("stationcount") or 0) >= 50][:60]

    def explore(self, country="", genre="", quality="", query=""):
        """Any station: by country, genre, quality and name; ranked (quality, then the most liked)."""
        query = str(query or "").strip()[:80]
        if genre:
            found = self.genre_stations(genre, country, 150)
            if query:
                found = [s for s in found if fold(query) in fold(s["name"])]
        else:
            p = {}
            if country:
                p["countrycode"] = country
            if query:
                p["name"] = query
            if quality in ("lossless", "hires"):
                found = self.lossless(p) + [x for x in self.extra if x["quality"] == "lossless" and (not country or x["countrycode"] == country)]
            else:
                found = self.stations(dict(p, **({"bitrateMin": "192"} if quality == "high" else {})), 150, hq=quality == "high")
            if country in ("", "FR"):
                found += [st for st in self.radio_france() if not query or fold(query) in fold(st["name"])]
            found += [x for x in self.extra if (not country or x["countrycode"] == country) and (not query or fold(query) in fold(x["name"]))]
        if quality in ("lossless", "hires"):
            found = [s for s in found if s["quality"] == "lossless"]
        elif quality == "high":
            found = [s for s in found if s["quality"] != "standard"]
        views = [self.view(s) for s in self.ranked(found, 300 if quality == "hires" else 120)]
        return [v for v in views if v["hires"]] if quality == "hires" else views

    def search(self, query, hq=False):
        query = str(query or "").strip()[:80]
        if len(query) < 2:
            return []
        extra = [x for x in self.extra + self.rf if fold(query) in fold(x["name"])]
        return [self.view(s) for s in self.ranked(extra + self.stations({"name": query}, 60, hq=hq, ttl=600), 80)]

    def tag(self, tag, hq=False):
        tag = str(tag or "").strip().lower()[:40]
        return [self.view(s) for s in self.stations({"tag": tag, "tagExact": "true"}, 80, hq=hq)] if tag else []

    def get(self, ident):
        ident = str(ident or "")
        st = self.known.get(ident) or next((s for s in self.favorites if s["id"] == ident), None)
        if st:
            return st
        if not re.match(r"^[0-9a-f-]{36}$", ident):
            return None
        got = self.api("stations/byuuid/" + ident)
        return self.station(got[0]) if got else None

    def clicked(self, st):
        """Radio Browser counts the plays of a station (and gives its address of the moment): asked when one starts."""
        if st.get("custom"):
            return st["url"]
        try:
            got = self.api("url/" + st["id"], ttl=0)
            return (got or {}).get("url") or st["url"]
        except RuntimeError:
            return st["url"]

    # ---------------------------------------------------------------- favourites, stations added by address
    def _load(self):
        try:
            with open(self.file, encoding="utf-8") as f:
                return [s for s in json.load(f).get("favorites", []) if isinstance(s, dict) and s.get("id") and s.get("url")]
        except (OSError, ValueError):
            return []

    def _save(self):
        tmp = self.file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"favorites": self.favorites}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.file)

    def set_favorite(self, ident, on):
        with self.lock:
            st = self.get(ident)
            if not st:
                raise ValueError("not_found")
            self.favorites = [s for s in self.favorites if s["id"] != st["id"]]
            if on:
                self.favorites.insert(0, dict(st))
            self._save()
        if not on and st.get("custom"):
            self._forget(st["id"], own=True)
        return [self.view(s) for s in self.favorites]

    def add_custom(self, name, url):
        name, url = str(name or "").strip()[:80], str(url or "").strip()
        if not re.match(r"^https?://[^\s]+$", url):
            raise ValueError("bad_url")
        st = {"id": "c" + short_id(url), "name": name or url, "url": url, "favicon": "", "codec": "", "bitrate": 0,
              "quality": "standard", "label": "", "country": "", "countrycode": "", "tags": [], "homepage": "", "votes": 0,
              "custom": True}
        with self.lock:
            self.favorites = [s for s in self.favorites if s["id"] != st["id"]]
            self.favorites.insert(0, st)
            self.known[st["id"]] = st
            self._save()
        return self.view(st)

    def is_favorite(self, ident):
        return bool(ident) and any(s["id"] == ident for s in self.favorites)

    def set_order(self, ids):
        """The favourites in the order the page gives (ids it does not give keep their order, after them)."""
        ids = [str(x) for x in (ids or []) if x]
        with self.lock:
            rank = {ident: i for i, ident in enumerate(ids)}
            self.favorites.sort(key=lambda s: rank.get(s["id"], len(rank)))
            self._save()
        return [self.view(s) for s in self.favorites]

    def edit_custom(self, ident, name, url):
        """A station added by its address: its name and its address changed (its id, its place and its picture kept)."""
        name, url = str(name or "").strip()[:80], str(url or "").strip()
        if not re.match(r"^https?://[^\s]+$", url):
            raise ValueError("bad_url")
        with self.lock:
            st = next((s for s in self.favorites if s["id"] == ident and s.get("custom")), None)
            if not st:
                raise ValueError("not_custom")
            if url != st["url"]:              # another stream: what was measured or found for the former one goes
                st["url"] = url
                self._forget(ident, own=False)
            st["name"] = name or url
            self.known[ident] = st
            self._save()
        return self.view(st)

    def delete_custom(self, ident):
        with self.lock:
            if not any(s["id"] == ident and s.get("custom") for s in self.favorites):
                raise ValueError("not_custom")
            self.favorites = [s for s in self.favorites if s["id"] != ident]
            self.known.pop(ident, None)
            self._save()
        self._forget(ident, own=True)
        return [self.view(s) for s in self.favorites]

    def _forget(self, ident, own):
        """The logo found for a station (and its own picture when own), its measured format."""
        files = [short_id("station:" + ident)] + (["own-" + short_id(ident)] if own else [])
        for name in files:
            for ext in (".png", ".jpg", ".gif", ".webp", ".svg", ".ico", ".none"):
                try:
                    os.remove(os.path.join(self.logo_dir, name + ext))
                except OSError:
                    pass
        if self.formats.pop(ident, None) is not None:
            try:
                tmp = self.formats_file + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.formats, f)
                os.replace(tmp, self.formats_file)
            except OSError:
                pass

    OWN_TYPES = ((".png", "image/png"), (".jpg", "image/jpeg"), (".webp", "image/webp"), (".gif", "image/gif"), (".svg", "image/svg+xml"))

    def own_logo(self, ident):
        """The picture chosen on the page for a station (DATA_DIR/radio-logos/own-<id>.*): (path, type) or (None, None)."""
        if not ident:
            return None, None
        base = os.path.join(self.logo_dir, "own-" + short_id(str(ident)))
        for ext, ctype in self.OWN_TYPES:
            if os.path.isfile(base + ext):
                return base + ext, ctype
        return None, None

    def logo_url(self, st):
        """The station's logo through this service; the chosen picture's with its date (a new one is not taken from a
        browser's cache); None when it has none to look for."""
        if not st or not st.get("id"):
            return None
        path = self.own_logo(st["id"])[0]
        if path:
            return "/api/radio/logo/%s?v=%d" % (st["id"], os.stat(path).st_mtime_ns // 1000000)
        return "/api/radio/logo/%s" % st["id"] if st.get("favicon") or self.website(st) else None

    def set_image(self, ident, data=None, address=None, remove=False):
        """A station's own picture: sent from the page (data: URL), found at an address (a picture, or a website: its
        largest icon), or removed (the one found automatically comes back)."""
        st = self.get(ident)
        if not st:
            raise ValueError("not_found")
        base = os.path.join(self.logo_dir, "own-" + short_id(st["id"]))
        if remove:
            data_bytes = ext = None
        elif address:
            address = str(address).strip()
            if not re.match(r"^https?://", address) and re.match(r"^[\w.-]+\.[a-z]{2,}(/\S*)?$", address, re.I):
                address = "https://" + address          # "radiomeuh.com"
            if not re.match(r"^https?://[^\s]+$", address):
                raise ValueError("bad_url")
            got = self._image(address, 32)
            if not got:
                host = urllib.parse.urlsplit(address).hostname
                for url in self._site_icons(address) + (["https://www.google.com/s2/favicons?" + urllib.parse.urlencode({"domain": host, "sz": "128"})] if host else []):
                    got = self._image(url, 64)
                    if got:
                        break
            if not got:
                raise ValueError("radio_no_image")
            data_bytes, ext, _ = got
        else:
            try:
                data_bytes = base64.b64decode(str(data or "").split(",")[-1], validate=False)
            except ValueError:
                raise ValueError("radio_bad_image")
            ext = ".png" if data_bytes[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg" if data_bytes[:3] == b"\xff\xd8\xff" \
                else ".webp" if data_bytes[8:12] == b"WEBP" else ".gif" if data_bytes[:4] == b"GIF8" else None
            if not ext or len(data_bytes) > 4 << 20:
                raise ValueError("radio_bad_image")
            if Thumbs.PIL is not None:            # at most 600 px, as a PNG (a logo keeps its transparency)
                try:
                    import io
                    with Thumbs.PIL.open(io.BytesIO(data_bytes)) as img:
                        img.thumbnail((600, 600))
                        out = io.BytesIO()
                        img.convert("RGBA" if img.mode in ("RGBA", "LA", "P") else "RGB").save(out, "PNG")
                    data_bytes, ext = out.getvalue(), ".png"
                except Exception:                 # noqa: BLE001 - not readable: refused
                    raise ValueError("radio_bad_image")
        with self.lock:
            os.makedirs(self.logo_dir, exist_ok=True)
            for e, _ in self.OWN_TYPES:
                try:
                    os.remove(base + e)
                except OSError:
                    pass
            if data_bytes:
                tmp = base + ext + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(data_bytes)
                os.replace(tmp, base + ext)
        return self.view(st)

    def station_info(self, ident):
        """A station for its page of changes: its view, and its address when it was added by its address."""
        st = self.get(ident)
        if not st:
            return None
        return dict(self.view(st), url=st["url"] if st.get("custom") else None)

    # ---------------------------------------------------------------- logos
    def logo(self, ident):
        """The station's logo, fetched once: its own image, else other ones known for it, else its website's icon (at least
        64 px: a generic icon is smaller). None when nothing usable (asked again a day later)."""
        own = self.own_logo(ident)
        if own[0]:
            return own
        st = self.get(ident)
        if not st:
            return None, None
        os.makedirs(self.logo_dir, exist_ok=True)
        base = os.path.join(self.logo_dir, short_id("station:" + st["id"]))
        for ext, ctype in ((".png", "image/png"), (".jpg", "image/jpeg"), (".gif", "image/gif"), (".webp", "image/webp"),
                           (".svg", "image/svg+xml"), (".ico", "image/x-icon")):
            if os.path.isfile(base + ext):
                return base + ext, ctype
        if os.path.isfile(base + ".none") and time.time() - os.path.getmtime(base + ".none") < 86400:
            return None, None
        cands = [(u, 32) for u in [st.get("favicon")] + list(st.get("favicons") or []) if u and re.match(r"^https?://", u)]
        homepage = self.website(st)
        site = urllib.parse.urlsplit(homepage).hostname
        if site:
            cands += [(u, 64) for u in self._site_icons(homepage)]
            cands.append(("https://www.google.com/s2/favicons?" + urllib.parse.urlencode({"domain": site, "sz": "128"}), 64))
        for url, min_px in cands:
            got = self._image(url, min_px)
            if got:
                data, ext, ctype = got
                with open(base + ext, "wb") as f:
                    f.write(data)
                return base + ext, ctype
        open(base + ".none", "w").close()
        return None, None

    @staticmethod
    def _site_icons(homepage):
        """The big images a website gives for itself, the largest first: apple-touch-icon, icons of 96 px and up, og:image.
        Over https too when its http address does not answer."""
        page = base = None
        tries = [homepage] + (["https://" + homepage[7:]] if homepage.startswith("http://") else [])
        for url in tries:
            try:
                req = urllib.request.Request(url.replace(" ", "%20"), headers={"User-Agent": "OPPOMusic/%s" % VERSION})
                with urllib.request.urlopen(req, timeout=6) as r:
                    if "html" not in (r.headers.get("Content-Type") or ""):
                        return []
                    page = r.read(400000).decode("utf-8", "replace")
                    base = r.geturl()
                break
            except Exception:                    # noqa: BLE001 - no website, no icons
                continue
        if page is None:
            return []
        found = []
        for tag in re.findall(r"<(?:link|meta)\b[^>]*>", page, re.I):
            attrs = dict((k.lower(), v) for k, _, v in re.findall(r'([a-zA-Z:-]+)\s*=\s*(["\'])(.*?)\2', tag))
            rel, prop = attrs.get("rel", "").lower(), (attrs.get("property") or attrs.get("name") or "").lower()
            href = attrs.get("href") if tag.lower().startswith("<link") else attrs.get("content")
            if not href:
                continue
            sizes = re.findall(r"(\d+)x\d+", attrs.get("sizes", ""))
            px = max(int(x) for x in sizes) if sizes else 0
            if "apple-touch-icon" in rel and (not px or px >= 64):
                found.append((0, -px, urllib.parse.urljoin(base, href)))
            elif "icon" in rel and px >= 96:
                found.append((1, -px, urllib.parse.urljoin(base, href)))
            elif prop in ("og:image", "twitter:image"):
                found.append((2, 0, urllib.parse.urljoin(base, href)))
        return list(dict.fromkeys(u for _, _, u in sorted(found)))[:5]

    @staticmethod
    def _image(url, min_px):
        try:
            req = urllib.request.Request(url.replace(" ", "%20"), headers={"User-Agent": "OPPOMusic/%s" % VERSION})
            with urllib.request.urlopen(req, timeout=6) as r:
                ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                data = r.read((1 << 20) + 1)
        except Exception:                        # noqa: BLE001 - any bad address or answer: the next candidate
            return None
        ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/gif": ".gif", "image/webp": ".webp",
               "image/svg+xml": ".svg", "image/x-icon": ".ico", "image/vnd.microsoft.icon": ".ico"}.get(ctype)
        if not ext or len(data) > 1 << 20 or len(data) < 200:
            return None
        px = RadioDirectory._pixels(data)
        if px is not None and px < min_px:
            return None
        if px is None and min_px > 32 and ext not in (".jpg", ".svg"):
            return None                       # a site icon whose size is unknown (a GIF): it may be a tiny one
        return data, ext, "image/jpeg" if ctype == "image/jpg" else ctype

    @staticmethod
    def _pixels(data):
        """The smaller side of a PNG, WebP or ICO (its largest picture), None for other formats."""
        try:
            if data[:8] == b"\x89PNG\r\n\x1a\n":
                return min(struct.unpack(">II", data[16:24]))
            if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                kind = data[12:16]
                if kind == b"VP8X":
                    return 1 + min(int.from_bytes(data[24:27], "little"), int.from_bytes(data[27:30], "little"))
                if kind == b"VP8L":
                    bits = int.from_bytes(data[21:25], "little")
                    return 1 + min(bits & 0x3FFF, (bits >> 14) & 0x3FFF)
                if kind == b"VP8 ":
                    return min(int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF)
            if data[:4] == b"\x00\x00\x01\x00":
                n = int.from_bytes(data[4:6], "little")
                return max(min(data[6 + 16 * i] or 256, data[7 + 16 * i] or 256) for i in range(min(n, 32)))
        except (struct.error, IndexError, ValueError):
            return None
        return None


def stream_kbps(url, seconds=5.0, timeout=8):
    """The average bitrate of a radio stream, measured on a few seconds of it: from the Ogg pages' sample counts when it is
    an Ogg stream (exact), else from the bytes received once the server's first burst is past (close enough)."""
    req = urllib.request.Request(url, headers={"User-Agent": "OPPOMusic/%s" % VERSION, "Icy-MetaData": "0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data, t0, mark = b"", time.time(), None
        while len(data) < 4 << 20 and time.time() - t0 < seconds + 6:
            chunk = r.read(65536)
            if not chunk:
                break
            data += chunk
            if data[:4] == b"OggS":
                if len(data) > 1 << 20:
                    break
                continue
            if mark is None and time.time() - t0 >= 2:
                mark = (time.time(), len(data))        # the server's first burst is past
            if mark and time.time() - mark[0] >= seconds:
                break
    if data[:4] == b"OggS":
        rate, pos, first, last = None, 0, None, None
        i = data.find(b"fLaC")
        if i >= 0 and len(data) > i + 8 + 18:
            rate = int.from_bytes(data[i + 8 + 10:i + 8 + 18], "big") >> 44
        while pos + 27 <= len(data) and data[pos:pos + 4] == b"OggS":
            nseg = data[pos + 26]
            size = 27 + nseg + sum(data[pos + 27:pos + 27 + nseg])
            gran = int.from_bytes(data[pos + 6:pos + 14], "little", signed=True)
            if pos + size > len(data):
                break
            if gran > 0:
                if first is None:
                    first = (pos + size, gran)
                last = (pos + size, gran)
            pos += size
        if rate and first and last and last[1] > first[1]:
            return round((last[0] - first[0]) * 8 / ((last[1] - first[1]) / rate) / 1000)
        return None
    if not mark or time.time() - mark[0] < 2:
        return None
    return round((len(data) - mark[1]) * 8 / (time.time() - mark[0]) / 1000)


class SongArt:
    """The cover of the song a station plays (its "Artist - Title"), from the iTunes search (no account), cached."""
    def __init__(self):
        self.cache, self.lock = {}, threading.Lock()

    def lookup(self, artist, title):
        """What is known now (None while it is being asked for: asked in the background, once)."""
        key = (fold(artist or ""), fold(title or ""))
        if not key[0] or not key[1]:
            return None
        with self.lock:
            if key in self.cache:
                return self.cache[key]
        threading.Thread(target=self.get, args=(artist, title), daemon=True).start()
        return None

    def get(self, artist, title):
        key = (fold(artist or ""), fold(title or ""))
        if not key[0] or not key[1]:
            return None
        with self.lock:
            if key in self.cache:
                return self.cache[key]
            self.cache[key] = None                # asked once
        try:
            q = urllib.parse.urlencode({"term": "%s %s" % (artist, title), "entity": "song", "limit": "5", "media": "music"})
            req = urllib.request.Request("https://itunes.apple.com/search?" + q, headers={"User-Agent": "OPPOMusic/%s" % VERSION})
            with urllib.request.urlopen(req, timeout=6) as r:
                results = json.loads(r.read().decode("utf-8", "replace")).get("results") or []
            want = fold(artist)
            best = next((x for x in results if want and want in fold(x.get("artistName") or "")), results[0] if results else None)
            art = best and best.get("artworkUrl100")
            url = art.replace("100x100bb", "600x600bb") if art else None
            album = best and best.get("collectionName")
        except (OSError, ValueError):
            url = album = None
        with self.lock:
            self.cache[key] = {"art": url, "album": album} if url else None
            if len(self.cache) > 2000:
                for k in list(self.cache)[:500]:
                    del self.cache[k]
        return self.cache[key]


RADIO = RadioDirectory(DATA_DIR)
SONG_ART = SongArt()


# ------------------------------------------------------------------------------------ OPPO restart (SSH)

class OppoSsh:
    """The jailbroken OPPO's SSH server (dropbear, user root): restarts the player when it is stuck (a playback
    accepted but never started, no sound on HDMI…), as the Emby plugin does. busybox "reboot" does nothing on
    this firmware; "reboot -f" restarts it in about 40 s and it comes back on. paramiko is installed once into
    DATA_DIR/pylib (pip), like Pillow."""
    RESTART = "(sleep 1; sync; sync; reboot -f) </dev/null >/dev/null 2>&1 &"
    lock, module, restarting = threading.Lock(), None, False

    @classmethod
    def load(cls):
        with cls.lock:
            if cls.module:
                return cls.module
            target = os.path.join(DATA_DIR, "pylib")
            if target not in sys.path:
                sys.path.insert(0, target)
            try:
                import paramiko
            except ImportError:
                log("installing paramiko into", target, "(once) to restart the OPPO over SSH…")
                try:
                    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                                    "--target", target, "--root-user-action", "ignore", "paramiko"], check=True, timeout=600)
                    importlib.invalidate_caches()
                    import paramiko
                except Exception as ex:
                    log("paramiko unavailable:", repr(ex))
                    raise RuntimeError("ssh_unavailable")
            logging_module = importlib.import_module("logging")
            logging_module.getLogger("paramiko").setLevel(logging_module.CRITICAL)
            cls.module = paramiko
            return paramiko

    @classmethod
    def run(cls, command, password=None, timeout=10, wait=True):
        """Runs a command as root; returns its output (wait=False: does not wait for it)."""
        paramiko = cls.load()
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(OPPO_HOST, port=22, username="root", password=password or SETTINGS["ssh_password"] or "oppo",
                           timeout=timeout, banner_timeout=timeout, auth_timeout=timeout, allow_agent=False, look_for_keys=False)
            _, out, _ = client.exec_command(command, timeout=timeout)
            if not wait:
                time.sleep(0.5)
                return ""
            return out.read().decode("utf-8", "replace").strip()
        except paramiko.AuthenticationException:
            raise RuntimeError("ssh_bad_password")
        except (OSError, paramiko.SSHException) as ex:
            log("SSH to the OPPO failed:", repr(ex))
            raise RuntimeError("ssh_unreachable")
        finally:
            client.close()

    @classmethod
    def restart(cls):
        if not SETTINGS["ssh_restart"]:
            raise RuntimeError("ssh_disabled")
        if cls.restarting:
            return {"ok": True, "already": True}
        try:
            power = OPPO.ip("#QPW", timeout=3) or ""
        except OSError:
            power = ""
        was_off = power.endswith("OFF")
        cls.run(cls.RESTART, wait=False)
        log("OPPO restarted over SSH (it was %s)" % ("in standby" if was_off else "on"))
        cls.restarting = True
        OPPO.now = None
        OPPO.status_at = 0

        def follow():
            started = time.time()
            try:
                time.sleep(18)
                while time.time() - started < 150:
                    try:
                        if (OPPO.ip("#QPW", timeout=3) or "").startswith("OK"):
                            log("OPPO back after %.0f s" % (time.time() - started))
                            # its HTTP port (436) stays closed until a control app announces itself (2026-11-24: the
                            # page showed the player as off until the notice was sent by hand)
                            for _ in range(10):
                                OPPO.notify_login()
                                time.sleep(2)
                                if OPPO.port_open():
                                    break
                            else:
                                log("OPPO: its HTTP port is still closed after the restart")
                            OPPO.status_at = 0
                            if was_off:
                                OPPO.ip("#POF", timeout=3)      # it comes back on: put it back in standby
                            return
                    except OSError:
                        pass
                    time.sleep(3)
                log("OPPO not back after the restart (150 s)")
            finally:
                cls.restarting = False
        threading.Thread(target=follow, daemon=True).start()
        return {"ok": True}


# ------------------------------------------------------------------------------------------- Tidal

TIDAL_ENABLED = bool(SETTINGS["tidal_enabled"])
TIDAL_DIR = os.path.join(DATA_DIR, "tidal")
TIDALAPI_VERSION = "0.8.11"          # the refresh below follows what this version sends: keep them together
TIDAL_ABUSE_RE = re.compile(r"abuse|suspen", re.I)
TIDAL_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")   # images, playlists
TIDAL_MIX_RE = re.compile(r"^[0-9A-Za-z]{8,64}$")
TIDAL_WIMP_RE = re.compile(r"\[wimpLink[^\]]*\](.*?)\[/wimpLink\]", re.S)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_private(path, data):
    """Writes a JSON file only its owner can read (0600), atomically and durably (Tidal tokens: the old refresh
    token is already invalid after a refresh, a power cut must not lose the new one), PKCE verifier."""
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    tmp = "%s.%d.tmp" % (path, threading.get_ident())        # one per thread: two writers never mix their content
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    try:                                # the rename itself on the disk
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def tidal_cache_path(path, libraries=()):
    """The Tidal cache folder, normalised, or None when unsafe: Stage 2 deletes folders inside it, so it must be an
    absolute path that is not /, not inside DATA_DIR, and neither MUSIC_ROOT, DATA_DIR, a library folder nor one of
    their parents (symbolic links followed)."""
    path = str(path or "").strip()
    if not path.startswith("/") or any(ord(c) < 32 for c in path) or ".." in path.split("/"):
        return None
    path = "/" + os.path.normpath(path).lstrip("/")
    data = os.path.abspath(DATA_DIR)
    roots = [MUSIC_ROOT, data] + [os.path.join(MUSIC_ROOT, x) for x in libraries]
    for p in {path, os.path.realpath(path)}:
        for root in roots:
            for r in {os.path.normpath(root), os.path.realpath(root)}:
                if os.path.commonpath([p, r]) == p:          # the root itself or one of its parents (/ included)
                    return None
        for r in {data, os.path.realpath(data)}:
            if os.path.commonpath([p, r]) == r:
                return None
    return path


# The cache folder from TIDAL_CACHE or the saved settings is checked like the page's value: /cache when unsafe
# ("" when even /cache is: Tidal then has no cache folder).
DEFAULTS["tidal_cache_dir"] = tidal_cache_path(DEFAULTS["tidal_cache_dir"]) or tidal_cache_path("/cache") or ""
_path = tidal_cache_path(SETTINGS["tidal_cache_dir"], LIBRARIES)
if _path is None:
    _path = tidal_cache_path(DEFAULTS["tidal_cache_dir"], LIBRARIES) or ""
    if TIDAL_ENABLED:
        log("Tidal cache folder %r refused (relative, /, inside the data folder, or the music folder, the data folder, "
            "a library or one of their parents): %s" % (SETTINGS["tidal_cache_dir"], _path or "no cache folder"))
SETTINGS["tidal_cache_dir"] = _path
del _path


class TidalAccount:
    """The owner's Tidal account (personal use). tidalapi 0.8.11 is installed once into DATA_DIR/pylib (pip), like
    paramiko. Login with PKCE (the only flow that gives FLAC since 2026-04): a Tidal link to open, then the address
    of the page Tidal ends on, pasted back within 5 minutes. The tokens are kept in DATA_DIR/tidal/session.json
    (0600). Tidal rotates the refresh token at each refresh and tidalapi 0.8.11 drops the new one: the refresh is
    done here (5 min before expiry) and both tokens are kept. Every request to Tidal, tidalapi's included, goes
    through one throttle: one at a time, 0.25 s apart; 429 -> every request waits 60 s; 403 for abuse or
    suspension -> Tidal stopped for 30 min (error "tidal_paused"). Token values are never logged."""
    SPACING, REFRESH_MARGIN, REFRESH_GRACE, WAIT_429, PAUSE_ABUSE, TIMEOUT = 0.25, 300, 30, 60, 1800, (5, 30)

    def __init__(self, folder):
        self.dir = folder
        self.session_file, self.pkce_file = os.path.join(folder, "session.json"), os.path.join(folder, "pkce.json")
        self.module = self.requests = self.http = self.session = self.tokens = None
        self.problem = None             # "tidal_login_required" once Tidal refused the refresh token
        self.load_failed = 0.0
        self.load_lock, self.session_lock = threading.Lock(), threading.Lock()
        self.refresh_lock, self.call_lock = threading.Lock(), threading.Lock()   # self.tokens changes under refresh_lock
        self.last_call = self.hold_until = self.paused_until = 0.0
        self.refresh_retry_at = 0.0     # an early refresh failed: the current token is used until then
        self.calls = 0                  # requests sent to Tidal
        self.on_change = []             # called after a login or a logout (caches)

    def load(self):
        """tidalapi (pinned version), installed into DATA_DIR/pylib when missing; one requests session for every
        Tidal request, its request() wrapped by send()."""
        with self.load_lock:
            if self.module:
                return self.module
            if time.time() - self.load_failed < 600:
                raise RuntimeError("tidal_unavailable")
            target = os.path.join(DATA_DIR, "pylib")
            if target not in sys.path:
                sys.path.insert(0, target)
            metadata = importlib.import_module("importlib.metadata")
            try:
                have = metadata.version("tidalapi")
            except metadata.PackageNotFoundError:
                have = None
            try:
                if have != TIDALAPI_VERSION:
                    log("installing tidalapi %s into %s (once) for Tidal…" % (TIDALAPI_VERSION, target))
                    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                                    "--target", target, "--root-user-action", "ignore", "--upgrade",
                                    "tidalapi==" + TIDALAPI_VERSION], check=True, timeout=600)
                    importlib.invalidate_caches()
                tidalapi = importlib.import_module("tidalapi")
                requests = importlib.import_module("requests")
            except Exception as ex:
                self.load_failed = time.time()
                log("tidalapi unavailable:", repr(ex))
                raise RuntimeError("tidal_unavailable")
            logging_module = importlib.import_module("logging")
            logging_module.getLogger("tidalapi").setLevel(logging_module.CRITICAL)   # its messages may quote answers
            http = requests.Session()
            send = http.request
            http.request = lambda method, url, *args, **kw: self.send(send, method, url, *args, **kw)
            self.module, self.requests, self.http = tidalapi, requests, http
            self.load_failed = 0.0
            return tidalapi

    def send(self, send, method, url, *args, **kw):
        """Every request to Tidal: a fresh access token (also put in the request when tidalapi built it with an old
        one), one request at a time, 0.25 s apart, 429 and abuse handling."""
        if time.time() < self.paused_until:
            raise RuntimeError("tidal_paused")
        if "/oauth2/" not in url and self.tokens:
            self.fresh()
            t = self.tokens
            if not t:
                raise RuntimeError("tidal_not_connected")        # logged out meanwhile
            headers = kw.get("headers")
            if headers and "authorization" in headers:
                headers["authorization"] = "%s %s" % (t.get("token_type") or "Bearer", t["access_token"])
        kw.setdefault("timeout", self.TIMEOUT)
        for attempt in (1, 2):
            with self.call_lock:
                wait = max(self.last_call + self.SPACING, self.hold_until) - time.time()
                if wait > 0:
                    time.sleep(wait)
                if time.time() < self.paused_until:          # stopped while this request waited
                    raise RuntimeError("tidal_paused")
                try:
                    r = send(method, url, *args, **kw)
                finally:
                    self.last_call = time.time()
                    self.calls += 1
            if r.status_code == 429:
                self.hold_until = time.time() + self.WAIT_429
                log("Tidal: too many requests (429): every Tidal request waits %d s" % self.WAIT_429)
                if attempt == 1:
                    continue
                raise RuntimeError("tidal_busy")
            if r.status_code == 403 and TIDAL_ABUSE_RE.search((r.text or "")[:4000]):
                self.paused_until = time.time() + self.PAUSE_ABUSE
                log("Tidal refused a request for abuse or suspension (403): Tidal stopped for %d min" % (self.PAUSE_ABUSE // 60))
                raise RuntimeError("tidal_paused")
            return r

    def fresh(self):
        """Refreshes the access token 5 min before it expires. Until 30 s before, a refresh that fails (auth server
        down, busy) is logged and the current token used; it is tried again 30 s later."""
        t = self.tokens
        if not t or float(t.get("expiry_time") or 0) - time.time() >= self.REFRESH_MARGIN:
            return
        try:
            self.refresh()
        except Exception as ex:
            left = float(t.get("expiry_time") or 0) - time.time()
            if left <= self.REFRESH_GRACE or self.tokens is not t or str(ex) in ("tidal_login_required", "tidal_not_connected", "tidal_paused"):
                raise
            self.refresh_retry_at = time.time() + 30
            log("Tidal token refresh failed (%s): the current token is used (valid %d s more)"
                % (ex if isinstance(ex, RuntimeError) else type(ex).__name__, left))

    def refresh(self, refresh_token=None):
        """New access token from the refresh token: the POST tidalapi 0.8.11's token_refresh sends for the PKCE
        client (client id and secret read from tidalapi's config). Tidal answers with a new refresh token too: both
        are kept. refresh_token: the one a refused request used (nothing to do if another thread replaced it)."""
        with self.refresh_lock:
            t = self.tokens
            if not t:
                raise RuntimeError("tidal_not_connected")
            if refresh_token is not None:
                if refresh_token != t["refresh_token"]:
                    return True
            else:
                left = float(t.get("expiry_time") or 0) - time.time()
                if left >= self.REFRESH_MARGIN or (left > self.REFRESH_GRACE and time.time() < self.refresh_retry_at):
                    return True         # refreshed by another thread meanwhile, or failed just now (token still good)
            config = self.session.config if self.session else self.module.Config()
            r = self.http.post(config.api_oauth2_token, data={
                "grant_type": "refresh_token", "refresh_token": t["refresh_token"],
                "client_id": config.client_id_pkce, "client_secret": config.client_secret_pkce})
            if self.tokens is not t:    # logged out or in meanwhile (they wait for this lock): never write them back
                raise RuntimeError("tidal_not_connected")
            try:
                answer = r.json()
            except ValueError:
                answer = {}
            if r.status_code != 200 or not answer.get("access_token"):
                if r.status_code in (400, 401):
                    self.problem = "tidal_login_required"
                    log("Tidal refused the refresh token (HTTP %d %s): log in again from the settings"
                        % (r.status_code, str(answer.get("error") or "")[:40]))
                    raise RuntimeError("tidal_login_required")
                log("Tidal token refresh failed: HTTP", r.status_code)
                raise RuntimeError("tidal_unreachable")
            new = dict(t, access_token=answer["access_token"], token_type=answer.get("token_type") or t.get("token_type") or "Bearer",
                       expiry_time=time.time() + float(answer.get("expires_in") or 3600))
            rotated = bool(answer.get("refresh_token")) and answer["refresh_token"] != t["refresh_token"]
            if rotated:
                new["refresh_token"] = answer["refresh_token"]
            self.tokens = new
            self.save_tokens()
            if self.session:
                self.session.access_token, self.session.refresh_token = new["access_token"], new["refresh_token"]
                self.session.token_type = new["token_type"]
            log("Tidal: access token refreshed" + (" (new refresh token kept)" if rotated else ""))
            return True

    def tidalapi_refresh(self, refresh_token):
        """Replaces tidalapi's token_refresh (called when Tidal says "The token has expired.")."""
        return self.refresh(refresh_token=refresh_token)

    def save_tokens(self):
        try:
            write_private(self.session_file, self.tokens)
        except OSError as ex:
            log("cannot keep the Tidal session:", repr(ex))

    def quality(self):
        q = self.module.Quality
        return (q.hi_res_lossless if SETTINGS["tidal_quality"] == "hires" else q.high_lossless).value

    def new_session(self):
        tidalapi = self.load()
        s = tidalapi.Session(tidalapi.Config(quality=self.quality()))     # own config: own PKCE values
        s.request_session = self.http
        s.token_refresh = self.tidalapi_refresh
        return s

    def get(self):
        """The logged-in tidalapi session, made once from session.json."""
        if self.session:
            return self.session
        with self.session_lock:
            if self.session:
                return self.session
            if self.problem:
                raise RuntimeError(self.problem)
            t = self.tokens or read_json(self.session_file)
            if not t or not t.get("access_token") or not t.get("refresh_token"):
                raise RuntimeError("tidal_not_connected")
            s = self.new_session()
            with self.refresh_lock:
                self.tokens = t
            self.fresh()
            for attempt in (1, 2):
                t = self.tokens
                try:
                    if s.load_oauth_session(t.get("token_type") or "Bearer", t["access_token"], t["refresh_token"], None, is_pkce=True):
                        break
                except self.requests.HTTPError as ex:
                    if getattr(ex.response, "status_code", 0) != 401:
                        raise
                if attempt == 2:          # refused again with a new token: the status says so too
                    self.problem = "tidal_login_required"
                    log("Tidal refused the access token after a refresh (HTTP 401): log in again from the settings")
                    raise RuntimeError("tidal_login_required")
                self.refresh(refresh_token=t["refresh_token"])     # access token refused: one refresh, one more try
            s.client_enable_hires()
            s.access_token, s.refresh_token = self.tokens["access_token"], self.tokens["refresh_token"]
            with self.refresh_lock:
                if self.tokens.get("user_id") != s.user.id or self.tokens.get("country") != s.country_code:
                    self.tokens = dict(self.tokens, user_id=s.user.id, country=s.country_code)
                    self.save_tokens()
            self.session = s
            log("Tidal: session ready (country %s)" % s.country_code)
            return s

    def login_start(self):
        """Tidal login link (PKCE); the verifier is kept in pkce.json (0600) until the login is finished."""
        s = self.new_session()
        c = s.config
        write_private(self.pkce_file, {"client_unique_key": c.client_unique_key, "code_verifier": c.code_verifier,
                                       "code_challenge": c.code_challenge, "at": time.time()})
        log("Tidal: login started")
        return {"url": s.pkce_login_url()}

    def login_finish(self, url):
        """Exchanges the code of the address Tidal ended on (its "Oops" page) for the tokens, and keeps them."""
        url = str(url or "").strip()
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or not urllib.parse.parse_qs(parts.query).get("code"):
            raise RuntimeError("tidal_bad_url")
        p = read_json(self.pkce_file)
        if not p or not p.get("code_verifier"):
            raise RuntimeError("tidal_login_not_started")
        s = self.new_session()
        s.config.client_unique_key, s.config.code_verifier, s.config.code_challenge = (
            p["client_unique_key"], p["code_verifier"], p["code_challenge"])
        try:
            token = s.pkce_get_auth_token(url)
        except RuntimeError:
            raise
        except self.requests.HTTPError as ex:
            text = getattr(ex.response, "text", "") or ""
            log("Tidal login refused: HTTP", getattr(ex.response, "status_code", "?"), "(code expired)" if "invalid_grant" in text else "")
            raise RuntimeError("tidal_code_expired" if "invalid_grant" in text else "tidal_login_failed")
        except Exception as ex:
            log("Tidal login failed:", type(ex).__name__)
            raise RuntimeError("tidal_login_failed")
        if not isinstance(token, dict) or not token.get("access_token") or not token.get("refresh_token"):
            log("Tidal login failed: no tokens in the answer")
            raise RuntimeError("tidal_login_failed")
        with self.session_lock:
            with self.refresh_lock:     # a refresh under way (previous login) ends first and cannot overwrite these
                self.session, self.problem = None, None
                self.tokens = {"token_type": token.get("token_type") or "Bearer", "access_token": token["access_token"],
                               "refresh_token": token["refresh_token"], "is_pkce": True, "at": time.time(),
                               "expiry_time": time.time() + float(token.get("expires_in") or 3600)}
                self.save_tokens()      # the code is spent: keep the tokens at once
            s.process_auth_token(token, is_pkce_token=True)      # requests (may refresh): not under refresh_lock
            s.client_enable_hires()
            with self.refresh_lock:
                self.tokens = dict(self.tokens, user_id=s.user.id, country=s.country_code)
                self.save_tokens()
            self.session = s
        try:
            os.remove(self.pkce_file)
        except OSError:
            pass
        for f in self.on_change:
            f()
        log("Tidal: logged in (country %s)" % s.country_code)
        return self.status()

    def logout(self):
        with self.session_lock, self.refresh_lock:      # after a refresh under way: it cannot write the tokens back
            for path in (self.session_file, self.pkce_file):
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
            self.session = self.tokens = self.problem = None
        for f in self.on_change:
            f()
        log("Tidal: logged out")
        return {"ok": True}

    def status(self):
        t = self.tokens or read_json(self.session_file) or {}
        paused = max(0, int(self.paused_until - time.time()))
        return {"enabled": TIDAL_ENABLED, "connected": bool(t.get("refresh_token")) and not self.problem,
                "country": t.get("country"), "quality": SETTINGS["tidal_quality"],
                "error": "tidal_paused" if paused else (self.problem or ("tidal_unavailable" if self.load_failed and not self.module else None)),
                "pausedFor": paused, "cache": TIDAL_CACHE.state()}

    def error(self, ex):
        """(error code, HTTP status) for the page, from what a Tidal request raised."""
        text = str(ex)
        if isinstance(ex, RuntimeError) and text.startswith("tidal_"):
            return text, {"tidal_not_connected": 401, "tidal_login_required": 401, "tidal_paused": 503, "tidal_busy": 503,
                          "tidal_bad_url": 400, "tidal_code_expired": 400, "tidal_login_not_started": 400,
                          "tidal_cache_not_writable": 503, "tidal_not_playable": 404, "tidal_empty": 404}.get(text, 502)
        if isinstance(ex, ValueError) and text in ("bad_request", "bad_kind", "bad_id", "bad_size"):
            return text, 400
        if type(ex).__name__ in ("ObjectNotFound", "MetadataNotAvailable", "StreamNotAvailable"):
            return "not_found", 404
        if self.requests and isinstance(ex, self.requests.HTTPError):
            status = getattr(ex.response, "status_code", 0)
            if status == 404:
                return "not_found", 404
            log("Tidal refused a request: HTTP", status, urllib.parse.urlsplit(getattr(ex.response, "url", "") or "").path)
            return "tidal_refused", 502
        if self.requests and isinstance(ex, self.requests.RequestException):
            log("Tidal unreachable:", type(ex).__name__)
            return "tidal_unreachable", 502
        log("Tidal request failed:", repr(ex)[:200])
        return "tidal_error", 502


TIDAL_QUEUE_RE = re.compile(r"^(?:t\d{1,20}|q[A-Za-z0-9]{1,64})$")      # queue folders of the cache: the only ones deleted


def tree_size(path):
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


class TidalCache:
    """The folder where Tidal tracks are written for the OPPO (on the music disk, shared over NFS as tidal_cache_nfs):
    created at start, with a size cap. One folder per queue (t<album id>, q<playlist, mix or tracks>); which track
    each file holds and when each folder was last played are kept in DATA_DIR/tidal/cache.json."""
    RETRY = 600

    def __init__(self, folder, nfs_path, cap_gb, index_file=None):
        self.dir, self.nfs, self.cap = folder, nfs_path, int(cap_gb) * 10 ** 9
        self.known, self.known_at = None, 0.0
        self.index_file = index_file or os.path.join(DATA_DIR, "tidal", "cache.json")
        self.lock, self.retry = threading.RLock(), None

    def index(self):
        data = read_json(self.index_file)
        return data if isinstance(data, dict) else {}

    def save(self, index):
        try:
            write_json(self.index_file, index)
        except OSError as ex:
            log("cannot keep the Tidal cache index:", repr(ex))

    def played(self, folder):
        with self.lock:
            index = self.index()
            index.setdefault(folder, {})["played"] = time.time()
            self.save(index)

    def remember(self, folder, name, track_id):
        with self.lock:
            index = self.index()
            index.setdefault(folder, {}).setdefault("files", {})[name] = str(track_id)
            self.save(index)

    def forget(self, folder, name):
        with self.lock:
            index = self.index()
            if ((index.get(folder) or {}).get("files") or {}).pop(name, None) is not None:
                self.save(index)

    def has(self, folder, name, track_id):
        """True when that file of the folder was written for that track (a placeholder or another track is not)."""
        with self.lock:
            return ((self.index().get(folder) or {}).get("files") or {}).get(name) == str(track_id)

    def evict(self, keep=()):
        """Keeps the folder under its cap: deletes whole queue folders (only ours: t<digits>, q<letters and digits>),
        the least recently played first, never one in keep, the one playing nor those of the play queue. A folder the OPPO still holds open
        cannot always be deleted: it is tried again RETRY s later."""
        if not self.dir:
            return
        now = OPPO.now
        keep = set(keep) | ({now.get("folder")} if now and now.get("kind") == "tidal" else set()) | QUEUE.folders()
        with self.lock:
            used, folders = 0, []
            try:
                entries = list(os.scandir(self.dir))
            except OSError:
                return
            for e in entries:
                try:
                    if e.is_dir(follow_symlinks=False):
                        size = tree_size(e.path)
                        if TIDAL_QUEUE_RE.match(e.name) and e.name not in keep:
                            folders.append((e.name, e.path, size, e.stat(follow_symlinks=False).st_mtime))
                    else:
                        size = e.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
                used += size
            if used <= self.cap:
                return
            index, failed = self.index(), False
            folders.sort(key=lambda f: (index.get(f[0]) or {}).get("played") or f[3])
            for name, path, size, _ in folders:
                if used <= self.cap:
                    break
                try:
                    shutil.rmtree(path)
                except OSError as ex:
                    failed = True
                    used -= size - tree_size(path)
                    log("Tidal cache: %s not deleted yet (%s): tried again later" % (name, type(ex).__name__))
                    continue
                used -= size
                index.pop(name, None)
                log("Tidal cache: %s deleted (%.0f MB) to stay under %d GB" % (name, size / 1e6, self.cap // 10 ** 9))
            self.save(index)
            self.known_at = 0
            if failed and not self.retry:
                self.retry = threading.Timer(self.RETRY, self.retry_evict)
                self.retry.daemon = True
                self.retry.start()

    def retry_evict(self):
        self.retry = None
        self.evict()

    def prepare(self):
        try:
            if self.dir:                # "": no safe folder (see tidal_cache_path)
                os.makedirs(self.dir, exist_ok=True)
        except OSError as ex:
            log("Tidal cache folder unavailable:", self.dir, repr(ex))
        self.known_at = 0
        if not self.state()["writable"]:
            log("Tidal cache folder not writable:", self.dir or "none")

    def state(self):
        if self.known and time.time() - self.known_at < 60:
            return self.known
        used, writable = 0, False
        if self.dir:
            for root, _, files in os.walk(self.dir):
                for name in files:
                    try:
                        used += os.path.getsize(os.path.join(root, name))
                    except OSError:
                        pass
            try:
                probe = os.path.join(self.dir, ".oppo-music-write-test")
                with open(probe, "w"):
                    pass
                os.remove(probe)
                writable = True
            except OSError:
                pass
        self.known = {"dir": self.dir, "nfs": self.nfs, "used_bytes": used, "cap_bytes": self.cap, "writable": writable,
                      "error": None if writable else "tidal_cache_not_writable"}
        self.known_at = time.time()
        return self.known


class TidalCovers:
    """Tidal images (album covers, artist pictures, playlist and mix images) through this service: kept in
    DATA_DIR/tidal/covers, 300 MB at most (the least recently used go first), so they are fetched once."""
    CAP = 300 * 2 ** 20
    SIZES = {"80", "160", "320", "480", "640", "750", "1080", "1280", "1500", "480x320", "750x500", "1080x720"}

    def __init__(self, folder):
        self.dir, self.lock, self.used, self.slots = folder, threading.Lock(), None, threading.Semaphore(4)

    @staticmethod
    def url(image, size):
        """resources.tidal.com address of an image id (uuid with dashes) at a size ("320" or "480x320")."""
        if not image or not TIDAL_UUID_RE.match(image):
            return None
        w, _, h = size.partition("x")
        return "https://resources.tidal.com/images/%s/%sx%s.jpg" % (image.replace("-", "/"), w, h or w)

    def path(self, key, size):
        return os.path.join(self.dir, "%s-%s.jpg" % (key, size))

    def cached(self, key, size):
        path = self.path(key, size)
        if not os.path.isfile(path):
            return None
        try:
            os.utime(path)                      # last use, for the eviction
        except OSError:
            pass
        return path

    def get(self, key, size, url=None):
        """Path of the image in the cache, fetched first when needed (None: unavailable)."""
        path = self.cached(key, size)
        if path:
            return path
        url = url or self.url(key, size)
        if not url:
            return None
        data = self.fetch(url)
        if data is None and size != "320" and "x" not in size and TIDAL_UUID_RE.match(key):
            data = self.fetch(self.url(key, "320"))      # sizes differ between albums, artists and playlists
        if not data:
            return None
        path = self.path(key, size)
        try:
            os.makedirs(self.dir, exist_ok=True)
            tmp = "%s.%d.tmp" % (path, threading.get_ident())
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except OSError as ex:
            log("cannot keep a Tidal image:", repr(ex))
            return None
        self.added(len(data))
        return path

    def files(self):
        """(last use, path, size) of the kept images."""
        out = []
        for e in os.scandir(self.dir):
            try:
                if e.is_file() and e.name.endswith(".jpg"):
                    st = e.stat()
                    out.append((st.st_mtime, e.path, st.st_size))
            except OSError:
                pass
        return out

    def fetch(self, url):
        with self.slots:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "OppoMusic/%s" % VERSION})
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = r.read(16 << 20)
            except urllib.error.HTTPError as ex:
                if ex.code != 404:
                    log("Tidal image unavailable: HTTP", ex.code)
                return None
            except OSError as ex:
                log("Tidal image failed:", type(ex).__name__)
                return None
        return data if image_type(data) else None

    def added(self, size):
        """Keeps the folder under CAP: removes the least recently used images down to 90 %."""
        with self.lock:
            if self.used is None:
                self.used = sum(n for _, _, n in self.files())
            else:
                self.used += size
            if self.used <= self.CAP:
                return
            files, removed = sorted(self.files()), 0
            for _, path, n in files:
                if self.used <= self.CAP * 0.9:
                    break
                try:
                    os.remove(path)
                    self.used -= n
                    removed += 1
                except OSError:
                    pass
        log("Tidal images: %d removed to stay under %d MB" % (removed, self.CAP >> 20))


def image_type(data):
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def tidal_quality(item):
    """"hires" | "lossless" | "high", from the album's or track's metadata tags."""
    tags = getattr(item, "media_metadata_tags", None) or []
    if "HIRES_LOSSLESS" in tags:
        return "hires"
    if "LOSSLESS" in tags or getattr(item, "audio_quality", None) in ("LOSSLESS", "HI_RES_LOSSLESS", "HI_RES"):
        return "lossless"
    return "high"


def tidal_atmos(item):
    return "DOLBY_ATMOS" in (getattr(item, "media_metadata_tags", None) or []) or \
        "DOLBY_ATMOS" in (getattr(item, "audio_modes", None) or [])


def tidal_bio(text):
    """Artist biography without Tidal's [wimpLink …]…[/wimpLink] markup and HTML line breaks."""
    text = TIDAL_WIMP_RE.sub(r"\1", text or "")
    text = re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", text, flags=re.I))
    return html.unescape(text).strip() or None


def tidal_not_found(ex):
    """Tidal has no such object (or no such part of it): an answer, not a failure."""
    return type(ex).__name__ in ("ObjectNotFound", "MetadataNotAvailable") or \
        getattr(getattr(ex, "response", None), "status_code", 0) == 404


def tidal_date(item):
    date = getattr(item, "release_date", None) or getattr(item, "tidal_release_date", None)
    return date.isoformat() if date else None


class TidalCatalog:
    """What the Tidal tab shows, as JSON shaped like the page expects: home, favourites, album, artist, playlist,
    mix, search; favourites changed from the page. Ids are Tidal's; images point to our proxy. Answers are kept in
    memory a few minutes. The new releases of the favourite artists are gathered in the background (one request per
    favourite artist, albums only, NEW_SPACING s apart) and kept 48 h in DATA_DIR/tidal/new_releases.json."""
    HOME_TTL, FAV_TTL, PAGE_TTL, NEW_TTL, FORMAT_TTL = 600, 300, 600, 2 * 86400, 30 * 86400
    NEW_DAYS, NEW_MAX, NEW_FAILED_MAX, NEW_SPACING, NEW_RETRY = 365, 60, 3, 1.0, 600
    new_artists_cap = None              # how many favourite artists the new releases look at (None: all)

    def __init__(self, account, covers, folder):
        self.account, self.covers = account, covers
        self.new_file, self.formats_file = os.path.join(folder, "new_releases.json"), os.path.join(folder, "formats.json")
        self.cache, self.locks, self.lock = {}, {}, threading.RLock()
        self.cleared = {}               # prefix -> clear() count: a build started before a clear is not kept
        self.new, self.new_state, self.generation = None, {"running": False, "done": 0, "total": 0}, 0
        self.new_tried = 0.0            # last start of the new releases
        self.new_retry = self.NEW_RETRY  # wait before a gathering is tried again after one that failed (doubled up to NEW_TTL)
        self.formats = None
        self.album_covers, self.mix_images = {}, {}      # album id -> cover image id; mix id -> its image URLs
        self.seen = {}                  # track id -> track_json of the tracks shown (a queue of track ids needs no request)
        account.on_change.append(self.clear)

    # -- caches

    def cached(self, key, ttl, build):
        with self.lock:
            hit = self.cache.get(key)
            if hit and hit[0] > time.time():
                return hit[1]
            lock = self.locks.setdefault(key, threading.Lock())
        with lock:                                       # one build at a time per key
            with self.lock:
                hit = self.cache.get(key)
                if hit and hit[0] > time.time():
                    return hit[1]
            epoch = self.epoch(key)
            value = build()
            with self.lock:
                if self.epoch(key) != epoch:             # cleared meanwhile (favourite changed, logout): stale
                    return value
                self.cache[key] = (time.time() + ttl, value)
                if len(self.cache) > 400:
                    now = time.time()
                    for k in [k for k, v in self.cache.items() if v[0] < now] or list(self.cache)[:100]:
                        self.cache.pop(k, None)
                        self.locks.pop(k, None)
            return value

    def epoch(self, key):
        """Changes whenever the cached answers of key are cleared: read before a build, compared before keeping it."""
        with self.lock:
            return sum(n for p, n in self.cleared.items() if key.startswith(p))

    def clear(self, prefix=""):
        """Forgets cached answers (all of them after a login or logout, with the new releases), also those of the
        builds under way."""
        with self.lock:
            self.cleared[prefix] = self.cleared.get(prefix, 0) + 1
            for k in [k for k in self.cache if k.startswith(prefix)]:
                del self.cache[k]
            if not prefix:
                self.generation += 1
                self.new, self.new_tried, self.new_retry = {}, 0.0, self.NEW_RETRY
                try:
                    os.remove(self.new_file)
                except OSError:
                    pass

    # -- JSON shapes (tidal-mock data.json)

    @staticmethod
    def cover(image, size):
        return "/api/tidal/cover/%s?s=%s" % (image, size) if image else None

    def remember_cover(self, album_id, cover):
        """Album id -> cover image id, for /api/cover/t<album id> without a request."""
        if cover:
            if len(self.album_covers) > 20000:
                self.album_covers.clear()
            self.album_covers[str(album_id)] = cover

    def album_json(self, a):
        self.remember_cover(a.id, a.cover)
        title, version, ar = a.name or "", getattr(a, "version", None), a.artist
        if version and version.casefold() not in title.casefold():
            title += " (%s)" % version
        return {"id": a.id, "title": title, "artist": ar.name if ar else "", "artistId": ar.id if ar else None,
                "year": a.year, "date": tidal_date(a), "tracks": a.num_tracks, "duration": a.duration,
                "quality": tidal_quality(a), "atmos": tidal_atmos(a), "cover": self.cover(a.cover, 320),
                "explicit": bool(a.explicit), "type": a.type}

    def track_json(self, t):
        al, ar = t.album, t.artist
        if al:
            self.remember_cover(al.id, al.cover)
        out = {"id": t.id, "title": getattr(t, "full_name", None) or t.name, "artist": ar.name if ar else "",
               "artistId": ar.id if ar else None, "album": al.name if al else "", "albumId": al.id if al else None,
               "duration": t.duration, "quality": tidal_quality(t), "explicit": bool(t.explicit),
               "available": bool(getattr(t, "available", True)), "cover": self.cover(al.cover if al else None, 160)}
        if len(self.seen) > 5000:
            self.seen.clear()
        self.seen[str(t.id)] = out
        return out

    def artist_json(self, ar):
        default = getattr(getattr(self.account.module, "artist", None), "DEFAULT_ARTIST_IMG", None)
        picture = ar.picture if ar.picture and ar.picture != default else None
        return {"id": ar.id, "name": ar.name, "picture": self.cover(picture, 320)}

    def playlist_json(self, p):
        cover = self.cover(p.square_picture, 320) if p.square_picture else self.cover(p.picture, "480x320")
        return {"id": p.id, "title": p.name, "tracks": p.num_tracks, "duration": p.duration, "cover": cover,
                "creator": (getattr(p.creator, "name", None) if p.creator else None) if getattr(p.creator, "name", None) != "user" else None}

    def mix_json(self, m):
        images = getattr(m, "images", None)
        cover = None
        if images:
            self.mix_images[m.id] = images
            cover = "/api/tidal/cover/m%s?s=320&v=%s" % (m.id, short_id(images.small or "")[:8])
        return {"id": m.id, "title": m.title, "sub": getattr(m, "sub_title", "") or "", "cover": cover}

    def item_json(self, kind, x):
        return {"albums": self.album_json, "artists": self.artist_json, "tracks": self.track_json,
                "playlists": self.playlist_json, "mixes": self.mix_json}[kind](x)

    # -- requests

    def source(self, s, kind):
        """(url, parser, parameters) of a favourites list."""
        base, v2 = "users/%s/favorites/" % s.user.id, s.config.api_v2_location
        newest = {"order": "DATE", "orderDirection": "DESC"}
        return {"albums": (base + "albums", s.parse_album, newest),
                "artists": (base + "artists", s.parse_artist, newest),
                "tracks": (base + "tracks", s.parse_track, newest),
                "playlists": (urllib.parse.urljoin(v2, "my-collection/playlists/folders"), s.parse_playlist,
                              dict(newest, folderId="root", includeOnly="PLAYLIST")),
                "mixes": (urllib.parse.urljoin(v2, "favorites/mixes"), s.parse_v2_mix, newest)}[kind]

    def page(self, s, kind, offset, limit):
        """(items, total) of a favourites list."""
        url, parse, params = self.source(s, kind)
        raw = s.request.map_request(url, dict(params, offset=offset, limit=limit))
        raw = raw if isinstance(raw, dict) else {}
        items = raw.get("items")
        if not isinstance(items, list) or not items:
            return [], int(raw.get("totalNumberOfItems") or 0)
        return s.request.map_json({"items": items}, parse=parse), int(raw.get("totalNumberOfItems") or len(items))

    def collect(self, s, kind, cap):
        """(items, total): a whole favourites list, up to cap items."""
        chunk = 50 if kind in ("playlists", "mixes") else 100
        items, total = [], 0
        while len(items) < cap:
            got, total = self.page(s, kind, len(items), min(chunk, cap - len(items)))
            items += got
            if not got or len(items) >= total:
                break
        return items, max(total, len(items))

    def fav_ids(self, kind):
        def build():
            return {str(x.id) for x in self.collect(self.account.get(), kind, 10000)[0]}
        return self.cached("fav-ids:" + kind, self.FAV_TTL, build)

    def is_favorite(self, kind, item_id):
        return item_id in self.optional(lambda: self.fav_ids(kind), set())

    def seed_ids(self, kind, items, epoch):
        """Favourite ids known from a whole list just fetched (no request for the page's favourite flag); epoch: of
        "fav-ids:<kind>" before the list was fetched (a favourite changed since: not kept)."""
        with self.lock:
            if self.epoch("fav-ids:" + kind) == epoch:
                self.cache["fav-ids:" + kind] = (time.time() + self.FAV_TTL, {str(x.id) for x in items})

    @staticmethod
    def optional(get, default):
        """A part of a page Tidal may not have (biography, similar artists…)."""
        try:
            return get()
        except RuntimeError:
            raise
        except Exception as ex:
            if not tidal_not_found(ex):
                log("Tidal: part of a page unavailable:", type(ex).__name__)
            return default

    # -- pages

    def home(self):
        out = dict(self.cached("home", self.HOME_TTL, self._home))
        out["newReleases"], out["newReleasesState"] = self.new_releases()
        return out

    def _home(self):
        s, epoch = self.account.get(), self.epoch("fav-ids:albums")
        albums, n_albums = self.collect(s, "albums", 300)
        artists, n_artists = self.page(s, "artists", 0, 100)
        tracks, n_tracks = self.page(s, "tracks", 0, 50)
        playlists, n_playlists = self.page(s, "playlists", 0, 50)
        if len(albums) >= n_albums:
            self.seed_ids("albums", albums, epoch)
        album_list = [self.album_json(a) for a in albums]
        return {"country": s.country_code, "at": int(time.time()), "mixes": self.user_mixes(s),
                "counts": {"albums": n_albums, "artists": n_artists, "tracks": n_tracks, "playlists": n_playlists},
                "hires": [a for a in album_list if a["quality"] == "hires"], "albums": album_list,
                "artists": [self.artist_json(a) for a in artists], "tracks": [self.track_json(t) for t in tracks],
                "playlists": [self.playlist_json(p) for p in playlists]}

    def user_mixes(self, s):
        """The account's mixes (My Mix, Daily Discovery…), video mixes left out."""
        page = self.optional(s.mixes, None)
        mixes = [m for c in (getattr(page, "categories", None) or []) for m in (getattr(c, "items", None) or [])
                 if getattr(m, "mix_type", None) is not None]
        return [self.mix_json(m) for m in mixes if not str(getattr(m.mix_type, "value", m.mix_type)).startswith("VIDEO")]

    def new_releases(self):
        """(albums, state): the latest albums of the favourite artists (EPs and singles left out), newest first;
        gathered again in the background when older than 48 h (the previous list stays meanwhile, else what is found so
        far). A gathering that went through all the artists is saved, even when a few of them failed; one stopped by
        NEW_FAILED_MAX failures in a row (network or Tidal down) is not, and is tried again 10 min later, then 20, 40…
        up to 48 h."""
        if self.new is None:
            self.new = read_json(self.new_file) or {}
        if not (self.new.get("complete") and time.time() - float(self.new.get("at") or 0) < self.NEW_TTL) \
                and time.time() - self.new_tried > self.new_retry:
            self.start_new_releases()
        return list(self.new.get("albums") or []), dict(self.new_state, at=self.new.get("at"), complete=bool(self.new.get("complete")))

    def start_new_releases(self):
        with self.lock:
            if self.new_state["running"]:
                return False
            self.new_state, self.new_tried = {"running": True, "done": 0, "total": 0}, time.time()
        threading.Thread(target=self._new_releases, daemon=True).start()
        return True

    def _new_releases(self):
        generation, found, done, failed, streak = self.generation, {}, 0, [], 0
        horizon, soon = time.time() - self.NEW_DAYS * 86400, time.time() + 86400
        complete = False
        try:
            s, epoch = self.account.get(), self.epoch("fav-ids:artists")
            artists, total = self.collect(s, "artists", self.new_artists_cap or 5000)
            if len(artists) >= total:
                self.seed_ids("artists", artists, epoch)
            self.new_state["total"] = len(artists)
            for i, ar in enumerate(artists):
                if i:
                    time.sleep(self.NEW_SPACING)             # one request per artist, spread: room for the page's
                try:
                    got, streak = ar.get_albums(limit=5), 0
                except RuntimeError:
                    raise                                    # paused, logged out…: stopped below
                except Exception as ex:
                    if not tidal_not_found(ex):
                        failed.append(type(ex).__name__)
                        streak += 1
                    got = []
                for a in got:
                    date = a.release_date or a.tidal_release_date
                    if not date or getattr(a, "available", True) is False:
                        continue
                    stamp = (date if date.tzinfo else date.replace(tzinfo=datetime.timezone.utc)).timestamp()
                    if horizon <= stamp <= soon:
                        found[a.id] = self.album_json(a)
                if self.generation != generation:
                    return                                   # logged out meanwhile
                if streak >= self.NEW_FAILED_MAX:           # network or Tidal down: no use going on
                    break
                done += 1
                self.new_state["done"] = done
                if not (self.new or {}).get("complete"):         # no previous list: what is found so far
                    self.new = {"at": None, "complete": False, "albums": self.pick(found)}
            if streak >= self.NEW_FAILED_MAX:   # not complete, not saved: the previous list stays
                log("Tidal new releases: %d requests failed in a row (%s) after %d of %d artists: tried again in %d min"
                    % (streak, ", ".join(sorted(set(failed))), done, len(artists), min(self.NEW_TTL, self.new_retry * 2) // 60))
                return
            if failed:
                log("Tidal new releases: %d artist(s) skipped (%s)" % (len(failed), ", ".join(sorted(set(failed)))))
            self.new = {"at": time.time(), "complete": True, "albums": self.pick(found)}
            write_json(self.new_file, self.new)
            complete = True
            log("Tidal: %d new releases from %d favourite artists" % (len(self.new["albums"]), done))
        except Exception as ex:
            log("Tidal new releases stopped after %d artists: %s" % (done, ex if isinstance(ex, RuntimeError) else type(ex).__name__))
        finally:
            self.new_retry = self.NEW_RETRY if complete else min(self.NEW_TTL, self.new_retry * 2)
            self.new_state["running"] = False

    def pick(self, found):
        """Newest first, one per title (Tidal often has an explicit and a clean edition)."""
        best = {}
        for a in found.values():
            key = (a["artistId"], a["title"].casefold(), a["type"])
            old = best.get(key)
            if not old or (a["explicit"], a["quality"] == "hires") > (old["explicit"], old["quality"] == "hires"):
                best[key] = a
        return sorted(best.values(), key=lambda a: (a["date"] or "", a["id"]), reverse=True)[:self.NEW_MAX]

    def favorites(self, kind, offset, limit):
        if kind not in ("albums", "artists", "tracks", "playlists", "mixes"):
            raise ValueError("bad_kind")
        offset, limit = max(0, offset), max(1, min(50 if kind in ("playlists", "mixes") else 100, limit))

        def build():
            items, total = self.page(self.account.get(), kind, offset, limit)
            return {"kind": kind, "offset": offset, "limit": limit, "total": total,
                    "items": [self.item_json(kind, x) for x in items]}
        return self.cached("fav:%s:%d:%d" % (kind, offset, limit), self.FAV_TTL, build)

    def album(self, album_id):
        if not album_id.isdigit():
            raise ValueError("bad_id")
        info = dict(self.cached("album:" + album_id, self.PAGE_TTL, lambda: self._album(album_id)))
        info["favorite"] = self.is_favorite("albums", album_id)
        return info

    def _album(self, album_id):
        s = self.account.get()
        a = s.album(album_id)
        tracks = []
        while len(tracks) < min(a.num_tracks or 0, 1000):
            got = a.tracks(limit=100, offset=len(tracks))
            tracks += got
            if len(got) < 100:
                break
        items = [{"n": i + 1, "id": t.id, "title": getattr(t, "full_name", None) or t.name, "duration": t.duration,
                  "quality": tidal_quality(t), "explicit": bool(t.explicit), "volume": getattr(t, "volume_num", 1),
                  "artist": t.artist.name if t.artist else "", "available": bool(getattr(t, "available", True))}
                 for i, t in enumerate(tracks)]
        return self.album_json(a) | {"cover600": self.cover(a.cover, 640), "copyright": getattr(a, "copyright", None),
                                     "items": items, "format": self.album_format(a, tracks)}

    def album_format(self, a, tracks):
        """{bits, rate} Tidal sends for the album's first track at the chosen quality (one playbackinfo request,
        kept 30 days in DATA_DIR/tidal/formats.json)."""
        key = "%s:%s" % (a.id, SETTINGS["tidal_quality"])
        with self.lock:
            if self.formats is None:
                self.formats = read_json(self.formats_file) or {}
            known = self.formats.get(key)
        if known and time.time() - known.get("at", 0) < self.FORMAT_TTL:
            return {"bits": known["bits"], "rate": known["rate"]}
        first = next((t for t in tracks if getattr(t, "available", True)), None)
        stream = self.optional(first.get_stream, None) if first else None
        if not stream or not getattr(stream, "sample_rate", None):
            return None
        fmt = {"bits": int(stream.bit_depth or 16), "rate": int(stream.sample_rate)}
        with self.lock:
            now = time.time()
            self.formats = {k: v for k, v in self.formats.items() if now - v.get("at", 0) < self.FORMAT_TTL}
            self.formats[key] = dict(fmt, at=int(now))
            try:
                write_json(self.formats_file, self.formats)
            except OSError as ex:
                log("cannot keep the Tidal formats:", repr(ex))
        return fmt

    def track(self, track_id):
        """A track's JSON (a queue of track ids): from the lists already shown, else one request."""
        track_id = str(track_id)
        if not track_id.isdigit():
            raise ValueError("bad_id")
        return self.seen.get(track_id) or self.cached("track:" + track_id, self.PAGE_TTL,
                                                      lambda: self.track_json(self.account.get().track(track_id)))

    def track_radio(self, track_id):
        """Tidal's track radio (like the app's "Radio from this track"): tracks like the given one, as a queue of ids."""
        track_id = str(track_id)
        if not track_id.isdigit():
            raise ValueError("bad_id")
        def build():
            tr = self.account.get().track(track_id)
            return {"items": [self.track_json(x) for x in self.optional(tr.get_track_radio, [])]}
        return self.cached("trackradio:" + track_id, self.FAV_TTL, build)

    def artist(self, artist_id):
        if not artist_id.isdigit():
            raise ValueError("bad_id")
        info = dict(self.cached("artist:" + artist_id, self.PAGE_TTL, lambda: self._artist(artist_id)))
        info["favorite"] = self.is_favorite("artists", artist_id)
        return info

    def _artist(self, artist_id):
        ar = self.account.get().artist(artist_id)
        out = self.artist_json(ar)
        out["photo"] = self.cover(ar.picture, 750) if out["picture"] else None
        out["bio"] = tidal_bio(self.optional(ar.get_bio, None))
        out["top"] = [self.track_json(t) for t in self.optional(lambda: ar.get_top_tracks(limit=10), [])]
        out["albums"] = [self.album_json(a) for a in self.optional(lambda: ar.get_albums(limit=50), [])]
        out["singles"] = [self.album_json(a) for a in self.optional(lambda: ar.get_ep_singles(limit=50), [])]
        out["similar"] = [self.artist_json(a) for a in self.optional(ar.get_similar, [])[:12]]
        return out

    def playlist(self, playlist_id):
        if not TIDAL_UUID_RE.match(playlist_id):
            raise ValueError("bad_id")
        info = dict(self.cached("playlist:" + playlist_id, self.PAGE_TTL, lambda: self._playlist(playlist_id)))
        info["favorite"] = self.is_favorite("playlists", playlist_id)
        return info

    def _playlist(self, playlist_id):
        s = self.account.get()
        p = self.account.module.playlist.Playlist(s, playlist_id)
        tracks = []
        while len(tracks) < min(p.num_tracks or 0, 500):
            got = p.tracks(limit=100, offset=len(tracks))
            tracks += got
            if len(got) < 100:
                break
        return self.playlist_json(p) | {"description": p.description or "", "items": [self.track_json(t) for t in tracks]}

    def mix(self, mix_id):
        if not TIDAL_MIX_RE.match(mix_id):
            raise ValueError("bad_id")

        def build():
            m = self.account.get().mix(mix_id)
            items = self.optional(m.items, [])
            return self.mix_json(m) | {"items": [self.track_json(t) for t in items if type(t).__name__ == "Track"]}
        return self.cached("mix:" + mix_id, self.PAGE_TTL, build)

    def search(self, q):
        q = " ".join(str(q or "").split())[:200]
        if not q:
            raise ValueError("bad_request")

        def build():
            s, m = self.account.get(), self.account.module
            r = s.search(q, models=[m.artist.Artist, m.album.Album, m.media.Track, m.playlist.Playlist], limit=20)
            top = r.get("top_hit")
            kind = {"Artist": "artist", "Album": "album", "Track": "track", "Playlist": "playlist",
                    "UserPlaylist": "playlist"}.get(type(top).__name__) if top is not None else None
            shape = {"artist": self.artist_json, "album": self.album_json, "track": self.track_json, "playlist": self.playlist_json}
            return {"q": q, "top": {"kind": kind, "item": shape[kind](top)} if kind else None,
                    "artists": [self.artist_json(a) for a in r.get("artists") or []],
                    "albums": [self.album_json(a) for a in r.get("albums") or []],
                    "tracks": [self.track_json(t) for t in r.get("tracks") or []],
                    "playlists": [self.playlist_json(p) for p in r.get("playlists") or []]}
        return self.cached("search:" + q.casefold(), self.FAV_TTL, build)

    def favorite(self, kind, item_id, on):
        """Adds or removes an album, artist, track, playlist or mix from the Tidal favourites."""
        if kind not in ("album", "artist", "track", "playlist", "mix"):
            raise ValueError("bad_kind")
        if not (TIDAL_UUID_RE.match(item_id) if kind == "playlist" else TIDAL_MIX_RE.match(item_id) if kind == "mix"
                else item_id.isdigit()):
            raise ValueError("bad_id")
        favorites = self.account.get().user.favorites
        method = ("add_" if on else "remove_") + ("mixes" if kind == "mix" else kind)
        done = getattr(favorites, method)(item_id)
        if done is False:
            raise RuntimeError("tidal_refused")
        self.clear("fav")
        self.clear("home")
        log("Tidal favourite %s: %s %s" % ("added" if on else "removed", kind, item_id))
        return {"ok": True, "kind": kind, "id": item_id, "favorite": bool(on)}

    # -- images

    def cover_file(self, image, size):
        """Cached file of /api/tidal/cover/<image id>?s=<size>, or of a mix image (m<mix id>)."""
        if size not in TidalCovers.SIZES:
            raise ValueError("bad_size")
        if image.startswith("m") and TIDAL_MIX_RE.match(image[1:]):
            images = self.mix_images.get(image[1:])
            if not images:                       # not seen since the start: the last one kept, if any
                kept = sorted(glob_files(self.covers.dir, image + "-", "-%s.jpg" % size), key=os.path.getmtime)
                return kept[-1] if kept else None
            n = int(size.partition("x")[0])
            url = images.small if n <= 320 else images.medium if n <= 640 else images.large
            return self.covers.get("%s-%s" % (image, short_id(images.small or "")[:8]), size, url)
        if not TIDAL_UUID_RE.match(image):
            raise ValueError("bad_id")
        return self.covers.get(image, size)

    def album_cover_file(self, album_id, size):
        """/api/cover/t<album id> (notification, Remote 3 driver): the album's cover, looked up once."""
        if not album_id.isdigit():
            raise ValueError("bad_id")
        path = self.covers.cached("t" + album_id, size)
        if path:
            return path
        cover = self.album_covers.get(album_id)
        if cover is None:                       # not looked up yet ("": no cover, or no such album)
            try:
                cover = self.account.get().album(album_id).cover or ""
            except Exception as ex:
                if not tidal_not_found(ex):
                    raise
                cover = ""
            self.album_covers[album_id] = cover
        return self.covers.get("t" + album_id, size, TidalCovers.url(cover, size)) if cover else None


# -------------------------------------------------------------------------------------- Tidal playback

MPD_NS = "{urn:mpeg:dash:schema:mpd:2011}"


def parse_mpd(manifest_b64):
    """Tidal's DASH manifest (base64 MPD) -> {codec, mime, rate, timescale, init_url, media_tpl, start, count, samples,
    seconds, protected}. count: media segments after the initialization one (sum of r + 1 over the <S> of the
    SegmentTimeline; an open-ended r < 0 is refused); samples: the exact length when the timescale is the sample rate,
    else None. ValueError("bad_manifest") when it is not such a manifest."""
    try:
        root = ET.fromstring(base64.b64decode(manifest_b64))
        protected = any(el.tag.endswith("ContentProtection") or any(k.endswith("default_KID") for k in el.attrib)
                        for el in root.iter())
        for aset in root.iter(MPD_NS + "AdaptationSet"):
            for rep in aset.findall(MPD_NS + "Representation"):
                tpl = rep.find(MPD_NS + "SegmentTemplate")
                if tpl is None:
                    tpl = aset.find(MPD_NS + "SegmentTemplate")
                timeline = tpl.find(MPD_NS + "SegmentTimeline") if tpl is not None else None
                if timeline is None:
                    continue
                count = ticks = 0
                for seg in timeline.findall(MPD_NS + "S"):
                    r, d = int(seg.get("r", "0")), int(seg.get("d"))
                    if r < 0 or d <= 0:
                        raise ValueError("open-ended timeline")
                    count, ticks = count + r + 1, ticks + d * (r + 1)
                timescale = int(tpl.get("timescale", "1"))
                rate = int(rep.get("audioSamplingRate") or aset.get("audioSamplingRate") or 0)
                init, media = tpl.get("initialization"), tpl.get("media")
                if not init or not media or "$Number" not in media or not 0 < count <= 100000 or timescale <= 0:
                    raise ValueError("incomplete template")
                return {"codec": (rep.get("codecs") or aset.get("codecs") or "").lower(),
                        "mime": rep.get("mimeType") or aset.get("mimeType"), "rate": rate, "timescale": timescale,
                        "init_url": init, "media_tpl": media, "start": int(tpl.get("startNumber", "1")), "count": count,
                        "samples": ticks if timescale == rate else None, "seconds": ticks / timescale,
                        "protected": protected}
    except (ValueError, TypeError, ET.ParseError):
        pass
    raise ValueError("bad_manifest")


def segment_urls(mpd):
    """Initialization and media segment addresses of a parsed MPD ($Number$ or $Number%0Nd$)."""
    def url(n):
        return re.sub(r"\$Number(?:%0(\d+)d)?\$", lambda m: str(n).zfill(int(m.group(1) or 0)), mpd["media_tpl"])
    return [mpd["init_url"]] + [url(n) for n in range(mpd["start"], mpd["start"] + mpd["count"])]


def check_stream(stream):
    """What to download from a playbackinfo answer: {kind: "dash" (+ parse_mpd) | "bts" (urls), rate, bits, samples,
    seconds, quality}. ValueError(reason) unless it is a plain stereo FLAC stream: audio mode STEREO, codec flac, no
    <ContentProtection>, no keyId, encryption NONE (Atmos, MQA/AAC and protected streams are never used)."""
    if not isinstance(stream, dict):
        raise ValueError("bad_answer")
    if stream.get("audioMode") != "STEREO":
        raise ValueError("audio_mode")
    mime, raw = stream.get("manifestMimeType"), stream.get("manifest") or ""
    bits, rate = int(stream.get("bitDepth") or 0) or None, int(stream.get("sampleRate") or 0) or None
    if mime == "application/dash+xml":
        mpd = parse_mpd(raw)
        if mpd["protected"]:
            raise ValueError("protected")
        if mpd["codec"] != "flac":
            raise ValueError("codec")
        return dict(mpd, kind="dash", rate=mpd["rate"] or rate or 44100, bits=bits or 16, quality=stream.get("audioQuality"))
    if mime == "application/vnd.tidal.bts":
        try:
            bts = json.loads(base64.b64decode(raw))
        except ValueError:
            raise ValueError("bad_manifest")
        if not isinstance(bts, dict) or bts.get("keyId") or (bts.get("encryptionType") or "NONE") != "NONE":
            raise ValueError("protected")
        if str(bts.get("codecs") or "").lower() != "flac":
            raise ValueError("codec")
        urls = [u for u in bts.get("urls") or [] if isinstance(u, str)]
        if not urls:
            raise ValueError("bad_manifest")
        return {"kind": "bts", "urls": urls[:1], "rate": rate or 44100, "bits": bits or 16, "samples": None, "seconds": None,
                "quality": stream.get("audioQuality")}
    raise ValueError("manifest_type")


class LinkExpired(Exception):
    """Tidal's audio links of an older stream answer were refused: ask for the stream again."""


class TidalTrackFile:
    """A Tidal track made into a FLAC file of the cache. Its stream is asked through the account (throttled): the chosen
    quality, else LOSSLESS once; only a plain stereo FLAC stream is taken (check_stream). The audio is fetched with its
    own HTTP sessions (not the API throttle), one track at a time (Tidal allows one stream per account) but its media
    segments PARALLEL at a time, into DATA_DIR/tidal/work, then remuxed by ffmpeg without re-encoding, tags added, into
    "<file>.part", renamed when complete. python-tidal's get_urls is not used (wrong segment count)."""
    TIMEOUT, TRIES, SCHEMES = (5, 30), 4, ("https",)       # 3 retries per segment
    # Media segments fetched at once: one at a time is latency-bound. Measured on the server (24/48, 20 segments of
    # ~3.9 s): 1 at once 4.5 MB/s (156 ms a segment, 145 ms to the first byte, 25x real time), 4: 13.8 MB/s (76x),
    # 8: 22.7 MB/s (129x), 12: 16.8 MB/s (103x); no 4xx/429 at 8 or 12.
    PARALLEL = 8

    def __init__(self, account, work):
        self.account, self.work = account, work
        self.lock = threading.Lock()
        self.http, self.pool = None, []

    def stream(self, track_id):
        """check_stream's answer for a track: the chosen quality, else LOSSLESS once. ValueError(reason): refused."""
        s = self.account.get()
        reason = "refused"
        for quality in dict.fromkeys((self.account.quality(), "LOSSLESS")):
            try:
                r = s.request.request("GET", "tracks/%s/playbackinfopostpaywall" % track_id,      # never Atmos/360
                                      {"playbackmode": "STREAM", "audioquality": quality, "assetpresentation": "FULL",
                                       "immersiveaudio": "false"})
                return check_stream(r.json())
            except RuntimeError:
                raise                                   # paused, logged out…
            except ValueError as ex:
                reason = str(ex) if str(ex) in ("audio_mode", "protected", "codec", "manifest_type", "bad_manifest") else "bad_answer"
            except Exception as ex:
                requests = self.account.requests
                if requests and isinstance(ex, requests.RequestException) and not isinstance(ex, requests.HTTPError):
                    raise                               # network: not a refusal
                reason = type(ex).__name__
            log("Tidal: track %s refused in %s (%s)" % (track_id, quality, reason))
        raise ValueError(reason)

    def session(self):
        if not self.http:
            self.account.load()
            self.http = self.account.requests.Session()
            self.http.headers["User-Agent"] = "OppoMusic/%s" % VERSION
        return self.http

    def sessions(self):
        """One HTTP session per media worker, made once and kept across tracks (keep-alive: no TLS handshake per
        segment). The first is session()'s, the initialization segment's: never used by two threads at once (the
        workers start after that segment)."""
        if not self.pool:
            self.pool = [self.session()]
            for _ in range(self.PARALLEL - 1):
                http = self.account.requests.Session()
                http.headers["User-Agent"] = "OppoMusic/%s" % VERSION
                self.pool.append(http)
        return self.pool

    def fetch(self, track, dest, abort, info=None, n=None):
        """track: {id, title, artist, album}; dest: the final .flac. Returns {path, rate, bits, channels, samples,
        seconds, quality}. ValueError(reason): refused by Tidal; RuntimeError("aborted"), RuntimeError("remux_failed")."""
        with self.lock:
            if abort.is_set():
                raise RuntimeError("aborted")
            if not DR.ensure_ffmpeg():
                raise RuntimeError("ffmpeg_missing")
            started = time.time()
            info = info or self.stream(track["id"])
            os.makedirs(self.work, exist_ok=True)
            tmp = os.path.join(self.work, "%s.mp4" % track["id"])
            try:
                try:
                    size = self.download(info, tmp, abort)
                except LinkExpired:                     # an older answer's links: ask again once
                    info = self.stream(track["id"])
                    size = self.download(info, tmp, abort)
                got = self.remux(tmp, dest, track, n)
            finally:
                for path in (tmp, dest + ".part"):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            took = max(0.001, time.time() - started)
            log("Tidal: track %s cached (%d/%s, %.1f MB in %.1f s, %.0fx real time)" % (
                n or track["id"], got["bits"], "%g" % (got["rate"] / 1000), size / 1e6, took, got["seconds"] / took))
            return dict(got, quality=info.get("quality"))

    def download(self, info, tmp, abort):
        """The stream into tmp; returns its size. The first url alone (a 401/403/410 there: LinkExpired, links of an
        older answer), then the media segments (DASH) PARALLEL at a time, written in order (media). BTS: one url."""
        urls = segment_urls(info) if info["kind"] == "dash" else info["urls"]
        if any(urllib.parse.urlsplit(u).scheme not in self.SCHEMES for u in urls):
            raise ValueError("bad_manifest")
        with open(tmp, "wb") as f:
            self.segment(self.session(), urls[0], 0, len(urls) - 1, f, abort.is_set)
            if len(urls) > 1:
                self.media(urls, f, abort)
            return f.tell()

    def segment(self, http, url, i, last, out, stopped, pause=None):
        """Segment i of urls[0..last] appended to out (the file, or a buffer), TRIES times on a requests error (an
        HTTP error included), out cut back each time; pause(s) between tries (time.sleep by default).
        RuntimeError("aborted") as soon as stopped()."""
        requests, at = self.account.requests, out.tell()
        for attempt in range(self.TRIES):
            if stopped():
                raise RuntimeError("aborted")
            try:
                with http.get(url, timeout=self.TIMEOUT, stream=True) as r:
                    if r.status_code in (401, 403, 410) and i == 0:
                        raise LinkExpired("HTTP %d" % r.status_code)
                    r.raise_for_status()
                    for chunk in r.iter_content(1 << 16):
                        if stopped():
                            raise RuntimeError("aborted")
                        out.write(chunk)
                return
            except requests.RequestException as ex:
                out.seek(at)
                out.truncate()
                if attempt == self.TRIES - 1:
                    log("Tidal: segment %d of %d failed %d times: %s" % (i, last, self.TRIES, type(ex).__name__))
                    raise
                (pause or time.sleep)(1 + attempt)

    def media(self, urls, f, abort):
        """Media segments urls[1..] appended to f in order. Workers (one kept session each) take the next segment while
        it is at most 2 * PARALLEL past the last one written (a slow segment does not stall the others, and memory stays
        bounded: a 24/192 segment is ~2.5 MB) and hand it in whole. The first error or the abort stops the handing out
        and every worker (between chunks, or in its wait between tries); the workers that started are always joined (a
        failed Thread.start() must not leave the earlier ones running on the shared sessions), then the first error is
        raised (else RuntimeError("aborted"))."""
        last, window = len(urls) - 1, 2 * self.PARALLEL
        cond, halt = threading.Condition(), threading.Event()
        state, done = {"next": 1, "written": 0, "error": None}, {}

        def stopped():
            return halt.is_set() or abort.is_set()

        def worker(http):
            while True:
                with cond:
                    while not stopped() and state["next"] <= last and state["next"] - state["written"] > window:
                        cond.wait(0.25)
                    i = state["next"]
                    if stopped() or i > last:
                        return
                    state["next"] = i + 1
                buf = io.BytesIO()
                try:
                    self.segment(http, urls[i], i, last, buf, stopped, halt.wait)
                except BaseException as ex:
                    with cond:
                        state["error"] = state["error"] or ex
                        halt.set()
                        cond.notify_all()
                    return
                with cond:
                    done[i] = buf.getvalue()
                    cond.notify_all()

        threads = [threading.Thread(target=worker, args=(http,), name="tidal-segment-%d" % k, daemon=True)
                   for k, http in enumerate(self.sessions()[:min(self.PARALLEL, last)])]
        started = []
        try:
            for t in threads:
                t.start()
                started.append(t)
            for i in range(1, last + 1):
                with cond:
                    while i not in done and not halt.is_set():
                        if abort.is_set():
                            halt.set()
                            break
                        cond.wait(0.2)
                    data = done.pop(i, None)
                if data is None:
                    break
                f.write(data)
                with cond:
                    state["written"] = i
                    cond.notify_all()
        finally:
            with cond:
                halt.set()
                cond.notify_all()
            for t in started:
                t.join()
        if state["written"] < last:
            raise state["error"] or RuntimeError("aborted")

    def remux(self, tmp, dest, track, n):
        part = dest + ".part"
        args = [DR.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", tmp, "-map", "0:a:0", "-c:a", "copy",
                "-map_metadata", "-1"]
        for key, value in (("title", track.get("title")), ("artist", track.get("artist")), ("album", track.get("album")),
                           ("track", n)):
            if value:
                args += ["-metadata", "%s=%s" % (key, value)]
        try:
            subprocess.run(args + ["-f", "flac", part], check=True, capture_output=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as ex:
            log("Tidal: remux failed:", (getattr(ex, "stderr", b"") or b"").decode("utf-8", "replace")[-300:] or repr(ex))
            raise RuntimeError("remux_failed")
        si = flac_streaminfo(part)
        if not si or not si["samples"]:
            raise RuntimeError("remux_failed")
        os.replace(part, dest)
        return dict(si, path=dest, seconds=si["samples"] / si["rate"])


def safe_name(text, limit=80):
    """ASCII file name part (the OPPO and every file system take it)."""
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", text)).strip(" .")
    return text[:limit].rstrip(" .") or "Track"


def queue_files(tracks):
    """File names of a queue's tracks in its cache folder: "NN - Title.flac"."""
    width = 3 if len(tracks) > 99 else 2
    return ["%0*d - %s.flac" % (width, i + 1, safe_name(t.get("title"))) for i, t in enumerate(tracks)]


class TidalQueue:
    """A queue of Tidal tracks being played: metadata, file names in its cache folder and, per track, the state of its
    file (None: not cached yet, "downloading", "cached", "refused", "failed", "trimmed": deleted to keep the cache cap),
    its format and Tidal's stream answer. cursor: the position the player is on (a jump, the status), from cursor_at:
    the caching goes on from there."""
    def __init__(self, key, folder, title, artist, album_id, tracks, base):
        self.key, self.folder, self.title, self.artist, self.album_id, self.tracks = key, folder, title, artist, album_id, tracks
        self.serial = uuid.uuid4().hex[:12]           # OPPO.now["qid"]: which queue a status or a stop is about
        self.dir = os.path.join(base, folder)
        self.files = queue_files(tracks)
        self.state = [None if t.get("available", True) else "refused" for t in tracks]
        self.fmt, self.info, self.reason = {}, {}, {}
        self.cond, self.abort = threading.Condition(), threading.Event()
        self.mode, self.start, self.order, self.priority, self.reached = None, 0, [], None, set()
        self.cursor, self.cursor_at, self.seen, self.worker, self.over_cap = None, time.time(), None, None, False

    def path(self, pos):
        return os.path.join(self.dir, self.files[pos])

    def set(self, pos, state, fmt=None, reason=None):
        with self.cond:
            self.state[pos] = state
            if fmt:
                self.fmt[pos] = {k: fmt[k] for k in ("rate", "bits", "channels", "samples")}
            if reason:
                self.reason[pos] = reason
            self.cond.notify_all()

    def ring(self):
        """The queue's positions from the cursor to the end, then the ones before it."""
        i = bisect.bisect_left(self.order, self.start if self.cursor is None else self.cursor)
        return self.order[i:] + self.order[:i]

    def next_wanted(self):
        """The next track to cache: a jump's or a waiting reader's, else the first missing one from the cursor on."""
        with self.cond:
            if self.priority is not None and self.state[self.priority] is None:
                return self.priority
            return next((p for p in self.ring() if self.state[p] is None), None)

    def seconds(self, pos):
        fmt = self.fmt.get(pos)
        return fmt["samples"] / fmt["rate"] if fmt else float(self.tracks[pos].get("duration") or 240)

    def ahead(self, pos):
        """How far ahead of the player track pos starts, in seconds of music (the player is taken as moving on in real
        time from where it was last seen)."""
        with self.cond:
            total = 0.0
            for p in self.ring():
                if p == pos:
                    break
                total += self.seconds(p)
            return total - (time.time() - self.cursor_at)

    def moved(self, pos):
        """The status shows the player on track pos: the caching goes on from there (only a change counts, so the status
        of the track still playing does not undo a jump)."""
        with self.cond:
            if pos != self.seen:
                self.seen, self.cursor, self.cursor_at = pos, pos, time.time()
                self.cond.notify_all()

    def wait(self, pos, timeout):
        """The track's file once cached; None when refused, failed, stopped or not there in time."""
        deadline = time.time() + timeout
        with self.cond:
            while self.state[pos] not in ("cached", "refused", "failed") and not self.abort.is_set():
                left = deadline - time.time()
                if left <= 0:
                    break
                self.cond.wait(min(left, 1.0))
            return self.path(pos) if self.state[pos] == "cached" else None


class TidalStreamSource:
    """A Tidal queue as the source of a continuous stream: formats and exact lengths from Tidal's manifests (asked as
    the streams are built) or from the cached files; the reader waits for files still being downloaded (and asks for
    them first)."""
    def __init__(self, player, q):
        self.player, self.q, self.count = player, q, len(q.tracks)
        self.title, self.artist, self.album = q.title, q.artist, q.title
        self.cover = DLNA_BASE + "/api/cover/t%s?s=600" % q.album_id if q.album_id else ""

    LATE_MARGIN = 2.0       # s added to a catalogue length (whole seconds) for a late entry: never shorter than the track

    def entry(self, pos, wait=False, like=None):
        """Format and length of track pos; "exact": False when the manifest does not give its exact length (it is then only
        known from its cached file: wait=True waits for it). like: the stream's first entry; a track whose exact length
        is not known without a request (or not from its manifest) then comes at once as a late entry (StreamSession):
        its format as far as known (else like's) and its catalogue length plus LATE_MARGIN."""
        q = self.q
        if q.state[pos] == "refused":
            return None
        fmt = q.fmt.get(pos)
        if not fmt and wait:
            if self.path(pos, StreamSession.WAIT):
                fmt = q.fmt.get(pos)
            if not fmt:
                return None
        if not fmt:
            info = q.info.get(pos)
            if not info and like is not None and q.tracks[pos].get("duration"):
                return self.late(pos, like["rate"], like["bits"], q.tracks[pos]["duration"])
            if not info:
                try:
                    info = q.info[pos] = self.player.fetcher.stream(q.tracks[pos]["id"])
                except ValueError as ex:
                    q.set(pos, "refused", reason=str(ex))
                    return None
            if not info.get("samples"):           # BTS, or a timescale that is not the rate: an estimate only
                seconds = info.get("seconds") or q.tracks[pos].get("duration") or 0
                if like is not None and seconds:
                    return self.late(pos, info["rate"], info["bits"], seconds)
                return {"rate": info["rate"], "bits": info["bits"], "channels": 2, "samples": int(round(seconds * info["rate"])),
                        "pos": pos, "exact": False}
            fmt = {"rate": info["rate"], "bits": info["bits"], "channels": 2, "samples": info["samples"]}
        return dict(fmt, pos=pos)

    def late(self, pos, rate, bits, seconds):
        return {"rate": rate, "bits": bits, "channels": 2, "samples": int((float(seconds) + self.LATE_MARGIN) * rate),
                "pos": pos, "late": True}

    def exact(self, pos):
        """Track pos's exact format and length for a stream that holds it already: from its manifest (one request), else
        from its cached file, asked for first (as a reader of the stream would). None: refused; an error: no file in time
        (the stream then ends before it)."""
        e = self.entry(pos)
        if e and e.get("exact") is False:
            fmt = self.q.fmt.get(pos) if self.path(pos, StreamSession.WAIT) else None
            if not fmt:
                if self.q.state[pos] == "refused":
                    return None
                raise RuntimeError("its file did not come")
            e = dict(fmt, pos=pos)
        return e

    def path(self, pos, timeout):
        self.player.want(self.q, pos)
        return self.q.wait(pos, timeout)

    def jumped(self, pos):
        self.player.want(self.q, pos, jump=True)

    def stopped(self):
        self.q.abort.set()

    def cancelled(self):
        """The queue was stopped while its stream started: the stream is not sent (its tracks would never come)."""
        return self.q.abort.is_set()


class TidalPlayer:
    """Plays Tidal on the OPPO (POST /api/tidal/play): the queue's tracks are cached as FLAC files in the cache folder
    (one download at a time, in order from the player's position, up to AHEAD s of music ahead of it). The start track's
    real format picked the mode until 0.13.0: up to 96 kHz "native", the OPPO's own playlist of the cached files after the
    silent lead-in, exactly like local files (gapless; the following files are announced before they exist and written
    ahead of the player); above, "stream", one continuous WAV over DLNA (StreamPlayer). Since 0.13.0 (STREAM_ALL) every
    queue is a stream; the native playlist stays for a renderer that cannot play it. A refused track is left out of a stream; in a native playlist a short silence takes its file name, so
    the OPPO goes on."""
    SHORT, WAIT, MAX_TRACKS, MAX_REFUSED, AHEAD = 60, 120, 500, 8, 1800

    def __init__(self, account, catalog, cache):
        self.account, self.catalog, self.cache = account, catalog, cache
        self.fetcher = TidalTrackFile(account, os.path.join(TIDAL_DIR, "work"))
        self.lock = threading.Lock()
        self.q = None

    @staticmethod
    def entry(t, album=None):
        return {"id": t["id"], "title": t.get("title") or "", "artist": t.get("artist") or (album or {}).get("artist") or "",
                "artistId": t.get("artistId") or (album or {}).get("artistId"),
                "album": (album or {}).get("title") or t.get("album") or "", "albumId": (album or {}).get("id") or t.get("albumId"),
                "duration": t.get("duration"), "available": t.get("available", True)}

    def build(self, kind, ident, ids):
        """(key, folder, title, artist, album id, tracks) of what the page asked to play."""
        if kind == "album":
            if not ident.isdigit():
                raise ValueError("bad_id")
            a = self.catalog.album(ident)
            return ("album:" + ident, "t" + ident, a["title"], a["artist"], a["id"],
                    [self.entry(t, a) for t in a["items"]][:self.MAX_TRACKS])
        if kind in ("playlist", "mix"):
            p = getattr(self.catalog, kind)(ident)            # checks the id
            return (kind + ":" + ident, "q" + re.sub(r"[^0-9A-Za-z]", "", ident)[:64], p["title"], p.get("creator") or "",
                    None, [self.entry(t) for t in p["items"]][:self.MAX_TRACKS])
        if kind == "track_radio":
            if not ident.isdigit():
                raise ValueError("bad_id")
            items = self.catalog.track_radio(ident)["items"]
            if not items:
                raise RuntimeError("tidal_empty")
            return ("trackradio:" + ident, "q" + short_id("trackradio:" + ident), "Radio · " + (items[0].get("title") or ""),
                    items[0].get("artist") or "", None, [self.entry(t) for t in items][:self.MAX_TRACKS])
        if kind in ("track", "tracks"):
            ids = [str(x) for x in ([ident] if kind == "track" else ids if isinstance(ids, list) else [])][:self.MAX_TRACKS]
            if not ids or not all(x.isdigit() for x in ids):
                raise ValueError("bad_id")
            tracks = [self.entry(self.catalog.track(x)) for x in ids]
            key = "tracks:" + ",".join(ids)
            single = tracks[0] if len(tracks) == 1 else None
            return (key, "q" + short_id(key), single["album"] if single else "Tidal", single["artist"] if single else "",
                    single["albumId"] if single else None, tracks)
        raise ValueError("bad_kind")

    def play(self, kind, ident="", ids=None, start=0, shuffle=False, start_id=None):
        try:
            start = int(start or 0)
        except (TypeError, ValueError):
            raise ValueError("bad_request")
        key, folder, title, artist, album_id, tracks = self.build(kind, str(ident or ""), ids)
        if not tracks:
            raise RuntimeError("tidal_empty")
        if start_id:                              # the track clicked, in case the list changed since the page got it
            found = [i for i, t in enumerate(tracks) if str(t["id"]) == str(start_id)]
            if found:
                start = found[0]
        if shuffle:                               # a new queue of its own (own folder name: never a jump in the album)
            tracks = random.sample(tracks, len(tracks))
            seed = short_id(key + ":" + ",".join(str(t["id"]) for t in tracks))
            key, folder, start = key + ":shuffle:" + seed, "q" + seed, 0
        start = max(0, min(start, len(tracks) - 1))
        OPPO.check_input()                        # on another input nothing of ours plays: a full start, never a jump
        with self.lock:
            q = self.jumpable(key, start)
        if q:
            self.wait_cached(q, start)          # not under the lock: a new start meanwhile aborts q, which ends the wait
            with self.lock:
                if q is not self.q or q.abort.is_set():
                    log("Tidal: jump to track %d dropped (stopped or replaced meanwhile)" % (start + 1))
                    return {"ok": True, "mode": None, "start": start, "superseded": True}
                if self.jump(q, start):
                    return {"ok": True, "mode": q.mode, "start": start, "jumped": True}
        with self.lock, Starting():               # not around the jump above: the album goes on playing during its wait
            return self.begin(key, folder, title, artist, album_id, tracks, start)

    def begin(self, key, folder, title, artist, album_id, tracks, start):
        """Starts a queue at position start (self.lock held). The queue playing goes on until the new one is known to be
        playable (stream answers only: no second download)."""
        if not self.cache.state()["writable"]:
            raise RuntimeError("tidal_cache_not_writable")
        q = TidalQueue(key, folder, title, artist, album_id, tracks, self.cache.dir)
        pos, info = self.first_playable(q, start)
        self.stop()
        QUEUE.cancel_start()                      # a play queue still starting from idle gives up: this request came later
        self.q = q
        os.makedirs(q.dir, exist_ok=True)
        self.cache.played(folder)
        rate = q.fmt[pos]["rate"] if pos in q.fmt else info["rate"]
        q.mode, q.start, q.cursor, q.cursor_at = ("stream" if rate > NATIVE_MAX_RATE or STREAM_ALL else "native"), pos, pos, time.time()
        q.order = [p for p in range(pos, len(tracks)) if q.state[p] != "refused"]
        log("Tidal: %s, %d tracks from %d, %s mode (%s)" % (key[:60], len(tracks), pos + 1, q.mode, "%g kHz" % (rate / 1000)))
        try:
            (self.play_stream if q.mode == "stream" else self.play_native)(q, pos, info)
        except BaseException:
            q.abort.set()
            raise
        return {"ok": True, "mode": q.mode, "start": pos}

    def first_playable(self, q, start):
        """(position, stream answer or None when its file is cached): the start track, else the next one Tidal gives."""
        refused = 0
        for pos in range(start, len(q.tracks)):
            if q.state[pos] == "refused":
                continue
            fmt = self.cache.has(q.folder, q.files[pos], q.tracks[pos]["id"]) and flac_streaminfo(q.path(pos))
            if fmt:
                q.set(pos, "cached", fmt)
                return pos, None
            try:
                return pos, self.fetcher.stream(q.tracks[pos]["id"])
            except ValueError as ex:
                q.set(pos, "refused", reason=str(ex))
                refused += 1
                if refused >= self.MAX_REFUSED:
                    break
        raise RuntimeError("tidal_not_playable")

    def now(self, q, pos, **extra):
        return dict({"kind": "tidal", "mode": q.mode, "key": q.key, "qid": q.serial, "folder": q.folder, "title": q.title,
                     "artist": q.artist, "album": "t%s" % q.album_id if q.album_id else None, "disc": None,
                     "queue": [{"n": i + 1, "id": t["id"], "title": t["title"], "artist": t["artist"], "artistId": t.get("artistId"),
                                "album": t["album"], "albumId": t["albumId"], "duration": t["duration"]} for i, t in enumerate(q.tracks)],
                     "index": pos, "startTrack": pos + 1, "at": time.time()}, **extra)

    def item(self, q, pos, folder):
        t = q.tracks[pos]
        return playlist_item(folder + "/" + q.files[pos], q.files[pos], t["album"], t["artist"],
                             DLNA_BASE + "/api/cover/t%s?s=600" % t["albumId"] if t.get("albumId") else "")

    def play_native(self, q, pos, info):
        """Native mode: the OPPO's playlist once the start track is cached (the player stops and mounts the share
        meanwhile). The second track is waited for only when the first one is short (under SHORT s of music): the OPPO
        opens the next file only 6-11 s before the end of the current one (gapless) and the caching runs at 20-100x real
        time, so it is there long before it is needed (waiting for it whenever the first track came quickly made a mix
        wait 17 s)."""
        failed = []

        def prepare():                            # the player stops and mounts the share while the tracks download
            try:
                OPPO.prepare()
            except BaseException as ex:
                failed.append(ex)
        OPPO.play_requested = time.time()
        mounting = threading.Thread(target=prepare, daemon=True)
        mounting.start()
        try:
            self.ensure(q, pos, info, strict=True)
            if len(q.order) > 1 and q.seconds(pos) < self.SHORT:
                self.ensure(q, q.order[1])        # a short first track: the second one there before the playlist
            self.ensure_worker(q)                 # the following tracks download while the share is mounted
        finally:
            mounting.join()
        if failed:
            raise failed[0]
        lead = Silence.item(q.fmt[pos], q.tracks[pos]["album"], q.tracks[pos]["artist"])
        folder = "/".join(x for x in (OPPO_MOUNT, self.cache.nfs, q.folder) if x)
        listed = {name for name, kind, sub in OPPO.list_folder(folder, entries=True) if kind == 2}
        if q.files[pos] not in listed:
            log("not visible on the OPPO:", folder, "/", q.files[pos], "(%d files listed): check the cache folder's path "
                "in the NFS share (tidal_cache_nfs)" % len(listed))
            raise RuntimeError("not_found_on_oppo")
        items = ([lead] if lead else []) + [self.item(q, p, folder) for p in q.order]
        self.ensure_worker(q)
        OPPO.launch_playlist(items, 0, self.now(q, pos, order=q.order, lead=1 if lead else 0), pause=0 if lead else 2)

    def play_stream(self, q, pos, info):
        """Stream mode: STREAMS.start caches the start track (its ready(): the renderer must get audio at once, so the
        stream is never sent before that file is there) while the OPPO stops what plays and the stream is built from the
        manifests of the following tracks; the caching thread starts once the start track is there. The renderer
        unusable: the OPPO's own playlist (native mode)."""
        if info:
            q.info[pos] = info                    # the stream being built does not ask Tidal again

        def ready():
            if not self.ensure(q, pos, info, strict=True):
                raise RuntimeError("tidal_not_playable")     # refused by a download of it already running
            self.ensure_worker(q)
        OPPO.play_requested = time.time()
        try:
            session = STREAMS.start(TidalStreamSource(self, q), pos, ready=ready)
        except RuntimeError as ex:
            if str(ex) not in STREAM_FALLBACK:
                raise
            log("Tidal: no stream over DLNA (%s): the OPPO's own playlist instead (with its pauses between 24/192 files)" % ex)
            q.mode = "native"
            return self.play_native(q, pos, None)
        OPPO.now = self.now(q, pos, token=session.token, order=q.order)
        OPPO.status_at = 0

    def ensure(self, q, pos, info=None, strict=False):
        """Caches track pos of q; True when its file is there (a download of it already running is waited for). Refused or
        failed: in a native playlist a short silence takes its file name (the OPPO goes on); strict (the start track):
        raises instead."""
        with q.cond:
            while q.state[pos] == "downloading" and not q.abort.is_set():
                q.cond.wait(1.0)
            if q.state[pos] in ("cached", "refused"):
                return q.state[pos] == "cached"
            if q.abort.is_set():
                raise RuntimeError("aborted")
            q.state[pos] = "downloading"
        t, path = q.tracks[pos], q.path(pos)
        fmt = self.cache.has(q.folder, q.files[pos], t["id"]) and flac_streaminfo(path)
        if fmt:
            q.set(pos, "cached", fmt)
            return True
        try:
            got = self.fetcher.fetch(t, path, q.abort, info or q.info.get(pos), n=pos + 1)
        except ValueError as ex:
            q.set(pos, "refused", reason=str(ex))
            if strict:
                raise RuntimeError("tidal_not_playable")
            self.placeholder(q, pos)
            return False
        except RuntimeError as ex:
            aborted = str(ex) == "aborted"
            q.set(pos, None if aborted else "failed", reason=None if aborted else str(ex))
            if not aborted and not strict and not str(ex).startswith("tidal_"):
                log("Tidal: track %d not cached: %s" % (pos + 1, ex))
                self.placeholder(q, pos)
                return False
            raise
        except Exception as ex:
            q.set(pos, "failed", reason=type(ex).__name__)
            if strict:
                raise
            log("Tidal: track %d not cached: %s" % (pos + 1, type(ex).__name__))
            self.placeholder(q, pos)
            return False
        self.cache.remember(q.folder, q.files[pos], t["id"])
        q.set(pos, "cached", got)
        self.cache.evict(keep={q.folder})
        return True

    def placeholder(self, q, pos):
        """Native playlist: a 0.5 s silence under the file name of a track that cannot be cached (not remembered as
        cached: tried again next time)."""
        if q.mode != "native":
            return
        fmt = next((q.fmt[p] for p in range(pos - 1, -1, -1) if p in q.fmt), None) or q.fmt.get(q.start) or {}
        src = Silence.path(Silence.name(fmt) or "44100-16-2.flac")
        try:
            if src:
                shutil.copyfile(src, q.path(pos))
        except OSError as ex:
            log("Tidal: no placeholder for track %d: %r" % (pos + 1, ex))

    def ensure_worker(self, q):
        """The queue's caching thread, started again when it had stopped (queue cached, failures) and a track is wanted."""
        with q.cond:
            if q.abort.is_set() or (q.worker and q.worker.is_alive()) or q.next_wanted() is None:
                return
            q.worker = threading.Thread(target=self.prefetch, args=(q,), daemon=True)
            q.worker.start()

    def want(self, q, pos, jump=False):
        """Track pos is needed now (a stream reader waits for it, a jump): it is cached next, the caching thread started
        again if needed. A jump also moves the cursor (the tracks after it come next) and tries a failed track again. In
        stream mode a track before the queue's start ("previous") joins the queue."""
        with q.cond:
            if q.mode == "stream" and pos not in q.order and q.state[pos] != "refused":
                q.order = sorted(set(q.order) | {p for p in range(pos, len(q.tracks)) if q.state[p] != "refused"})
            if q.state[pos] == "trimmed" or (jump and q.state[pos] == "failed"):
                q.state[pos] = None
            if jump:
                q.cursor, q.cursor_at = pos, time.time()
            if q.state[pos] is None:
                q.priority = pos
            q.cond.notify_all()
        self.ensure_worker(q)

    def prefetch(self, q):
        """Caches the queue's tracks one at a time: a wanted track first, then in order from the player's position, at
        most AHEAD s of music ahead of it (the cache cap: see keep_cap), until the end, an abort or 3 failed tracks."""
        failures, started = 0, time.time()
        try:
            while True:
                with q.cond:
                    pos = None if q.abort.is_set() else q.next_wanted()
                    if pos is None:
                        q.worker = None
                        if not q.abort.is_set():
                            log("Tidal: queue cached in %d s" % (time.time() - started))
                        return
                    early = 0 if pos == q.priority else q.ahead(pos) - self.AHEAD
                    if early > 0:                   # far enough ahead: wait for the player (a jump, a reader wakes it)
                        q.cond.wait(min(early, 30))
                        continue
                self.keep_cap(q, pos)
                if self.ensure(q, pos):
                    failures = 0
                elif q.state[pos] == "failed":
                    failures += 1
                    if failures >= 3:
                        log("Tidal: caching stopped after 3 failed tracks")
                        break
        except RuntimeError as ex:
            if str(ex) != "aborted":
                log("Tidal: caching stopped:", ex)
        except Exception as ex:
            log("Tidal: caching stopped:", repr(ex)[:200])
        finally:
            with q.cond:
                if q.worker is threading.current_thread():
                    q.worker = None

    def keep_cap(self, q, pos):
        """Before track pos is cached: the queue's own folder stays under the cache cap too (the other folders go first,
        after each track): tracks already played (before the one before the player's) are deleted, the oldest first, and
        cached again if asked. Logged once when even that is not enough."""
        used = tree_size(q.dir)
        with q.cond:
            done = [p for p in q.order if q.state[p] == "cached"]
            seconds = sum(q.seconds(p) for p in done)
            need = q.seconds(pos) * (used / seconds if done and seconds and used else 1e6)    # bytes per second so far
            if used + need <= self.cache.cap:
                return
            i = bisect.bisect_left(q.order, q.start if q.cursor is None else q.cursor)
            old = [p for p in q.order[:max(0, i - 1)] if q.state[p] == "cached"]
        freed = 0
        for p in old:
            if used + need <= self.cache.cap:
                break
            try:
                size = os.path.getsize(q.path(p))
                os.remove(q.path(p))
            except OSError:
                continue
            used, freed = used - size, freed + 1
            q.set(p, "trimmed")
            self.cache.forget(q.folder, q.files[p])
        if freed:
            log("Tidal cache: %d played track(s) of %s deleted to stay under %d GB" % (freed, q.folder, self.cache.cap // 10 ** 9))
        if used + need > self.cache.cap and not q.over_cap:
            q.over_cap = True
            log("Tidal cache: %s alone needs more than %d GB (what is ahead of the player): the cap is passed"
                % (q.folder, self.cache.cap // 10 ** 9))

    def wait_cached(self, q, pos):
        """A jump: its track is cached first; the caching goes on from there."""
        self.want(q, pos, jump=True)
        return q.wait(pos, self.WAIT)

    def jumpable(self, key, pos):
        """The queue playing, when the page asks for its track pos (self.lock held); None: start it again."""
        q, now = self.q, OPPO.now
        if not q or q.key != key or q.abort.is_set() or not now or now.get("key") != key or q.state[pos] == "refused":
            return None
        if q.mode == "native":
            if pos not in q.order:
                return None
            try:
                return q if OPPO.busy_state() in Oppo.BUSY else None
            except OSError:
                return None
        return q if STREAMS.transport() in ("PLAY", "PAUSE") else None

    def jump(self, q, pos):
        """Goes to track pos of the queue playing (self.lock held). False: start it again."""
        now = OPPO.now
        if not now or now.get("key") != q.key:
            return False
        if q.mode == "native":
            OPPO.play_index(now["playlistId"], (now.get("lead") or 0) + q.order.index(pos))
            OPPO.now = dict(now, index=pos, startTrack=pos + 1, at=time.time())
            return True
        if not STREAMS.jump(pos):
            return False
        OPPO.now = dict(OPPO.now or now, index=pos, startTrack=pos + 1, at=time.time())
        return True

    def previous(self, now):
        """"previous" on the first track of a native playlist: the playlist is built again from the track before."""
        q = self.q
        if not q or q.key != now.get("key") or q.mode != "native":
            return False
        pos = next((p for p in range(q.start - 1, -1, -1) if q.state[p] != "refused"), None)
        if pos is None:
            return False
        log("previous: Tidal playlist built again from track", pos + 1)
        with self.lock, Starting():
            self.begin(q.key, q.folder, q.title, q.artist, q.album_id, q.tracks, pos)
        return True

    def stop(self):
        q = self.q
        if q:
            q.abort.set()

    def release(self, now):
        """Something else starts on the OPPO (Oppo.stop_playback): the Tidal queue now playing stops caching."""
        q = self.q
        if q and now and (now.get("qid") == q.serial or (not now.get("qid") and now.get("key") == q.key)):
            q.abort.set()

    def resume(self, now):
        """At start (a restart after the settings were saved…) while a native Tidal queue plays: its caching goes on (the
        OPPO has the whole playlist and would stop at the first file never written). True when resumed."""
        folder, queue = str((now or {}).get("folder") or ""), (now or {}).get("queue") or []
        if not now or now.get("kind") != "tidal" or now.get("mode") != "native" or not TIDAL_QUEUE_RE.match(folder) or not queue:
            return False
        tracks = [{"id": t.get("id"), "title": t.get("title") or "", "artist": t.get("artist") or "", "album": t.get("album") or "",
                   "albumId": t.get("albumId"), "duration": t.get("duration")} for t in queue]
        order = sorted({p for p in now.get("order") or [] if isinstance(p, int) and 0 <= p < len(tracks)})
        if not order or not self.cache.dir:
            return False
        album = str(now.get("album") or "")
        q = TidalQueue(now.get("key"), folder, now.get("title"), now.get("artist"), album[1:] or None, tracks, self.cache.dir)
        q.serial, q.mode, q.start, q.order = now.get("qid") or q.serial, "native", order[0], order
        index = now.get("index")
        q.cursor = index if index in order else order[0]
        q.cursor_at = float(now.get("at") or time.time())     # the player went on from there since
        cached = 0
        for p in range(len(tracks)):
            if p > order[0] and p not in order:
                q.state[p] = "refused"                          # left out of the playlist when it started
                continue
            fmt = self.cache.has(folder, q.files[p], tracks[p]["id"]) and flac_streaminfo(q.path(p))
            if fmt:
                q.set(p, "cached", fmt)
                cached += 1
        with self.lock:
            if self.q:
                return False
            self.q = q
        log("Tidal: caching of %s resumed after the restart (%d of %d tracks cached)" % (folder, cached, len(order)))
        self.ensure_worker(q)
        return True

    def format_of(self, now, pos):
        q = self.q
        if q and q.key == now.get("key"):
            return q.fmt.get(pos)
        queue = now.get("queue") or []
        if not now.get("folder") or not 0 <= pos < len(queue):
            return None
        return flac_streaminfo(os.path.join(self.cache.dir, now["folder"], queue_files(queue)[pos]))

    def describe(self, st, now, pos):
        """Track x/y, title and signal ("FLAC 24/96 · Tidal") of queue position pos for the status; the caching follows
        the player."""
        queue = now.get("queue") or []
        if not 0 <= pos < len(queue):
            return
        st["track"], st["tracks"], st["title"] = pos + 1, len(queue), queue[pos].get("title")
        fmt = self.format_of(now, pos)
        st["signal"] = "FLAC %d/%s · Tidal" % (fmt["bits"], "%g" % (fmt["rate"] / 1000)) if fmt else "Tidal"
        q = self.q
        if q and q.key == now.get("key"):
            q.moved(pos)
            if q.mode == "native" and pos not in q.reached:
                q.reached.add(pos)
                if q.state[pos] != "cached":
                    log("Tidal: the OPPO reached track %d before its file was cached (%s)" % (pos + 1, q.state[pos] or "waiting"))

    @staticmethod
    def status_album(now, st):
        """status["album"] for a Tidal queue: its album, else the current track's (id "t<album id>", cover by
        /api/cover/t<album id>)."""
        queue = now.get("queue") or []
        pos = (st.get("track") or (now.get("index") or 0) + 1) - 1
        t = queue[pos] if 0 <= pos < len(queue) else {}
        if now.get("album"):
            return {"id": now["album"], "title": now.get("title"), "artist": now.get("artist"), "cover": True}
        if not t.get("albumId"):
            return None
        return {"id": "t%s" % t["albumId"], "title": t.get("album"), "artist": t.get("artist"), "cover": True}

    def view(self):
        """GET /api/tidal/queue: the queue with the state of each track's file: cached, downloading, missing, refused."""
        q, now = self.q, OPPO.now
        if not q:
            if not now or now.get("kind") != "tidal":
                return {"tracks": []}
            queue, files = now.get("queue") or [], queue_files(now.get("queue") or [])
            return {"key": now.get("key"), "mode": now.get("mode"), "title": now.get("title"), "start": now.get("index"),
                    "playing": True, "tracks": [dict(t, state="cached" if os.path.isfile(os.path.join(
                        self.cache.dir, now.get("folder") or "", files[i])) else "missing") for i, t in enumerate(queue)]}
        with q.cond:
            tracks = [{"n": i + 1, "id": t["id"], "title": t["title"], "artist": t["artist"], "artistId": t.get("artistId"),
                       "album": t["album"], "albumId": t["albumId"], "duration": t["duration"],
                       "state": {"cached": "cached", "downloading": "downloading", "refused": "refused"}.get(q.state[i], "missing"),
                       "failed": q.state[i] == "failed", "reason": q.reason.get(i),
                       "format": {"rate": q.fmt[i]["rate"], "bits": q.fmt[i]["bits"]} if i in q.fmt else None}
                      for i, t in enumerate(q.tracks)]
        return {"key": q.key, "mode": q.mode, "title": q.title, "artist": q.artist, "start": q.start,
                "playing": bool(now and now.get("key") == q.key) and not q.abort.is_set(), "tracks": tracks}


def glob_files(folder, prefix, suffix):
    try:
        return [e.path for e in os.scandir(folder) if e.name.startswith(prefix) and e.name.endswith(suffix)]
    except OSError:
        return []


def tidal_prepare():
    """At start, when Tidal is enabled: tidalapi ready (installed once), cache folder created, downloads and remuxes left
    by a stop removed (work/*.mp4, *.part in our queue folders), the caching of a native queue still playing resumed."""
    TIDAL_CACHE.prepare()
    left = glob_files(os.path.join(TIDAL_DIR, "work"), "", ".mp4")
    try:
        folders = [e.path for e in os.scandir(TIDAL_CACHE.dir) if TIDAL_QUEUE_RE.match(e.name) and e.is_dir(follow_symlinks=False)] \
            if TIDAL_CACHE.dir else []
    except OSError:
        folders = []
    for folder in folders:
        left += glob_files(folder, "", ".part")
    for path in left:
        try:
            os.remove(path)
        except OSError:
            pass
    try:
        TIDAL.load()
    except RuntimeError:
        pass
    TIDAL_PLAYER.resume(OPPO.now)


TIDAL = TidalAccount(TIDAL_DIR)
TIDAL_CACHE = TidalCache(SETTINGS["tidal_cache_dir"], SETTINGS["tidal_cache_nfs"], SETTINGS["tidal_cache_gb"],
                         os.path.join(TIDAL_DIR, "cache.json"))
TIDAL_COVERS = TidalCovers(os.path.join(TIDAL_DIR, "covers"))
TIDAL_CATALOG = TidalCatalog(TIDAL, TIDAL_COVERS, TIDAL_DIR)


# ------------------------------------------------------------------------------------ unified library (local + Tidal)

def album_match_key(title):
    """A title stripped of what tells editions apart, to tell a local album and a Tidal one are the same record:
    "Rumours (2013 Remaster)" and "Rumours [Deluxe]" -> "rumours"."""
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", fold(title or ""))
    s = re.sub(r"\b(remaster(ed)?|remastered version|deluxe|super deluxe|expanded|edition|version|anniversary|"
               r"mono|stereo|bonus( track)?s?|special|collector'?s?|reissue|the)\b", " ", s)
    s = re.sub(r"\b(19|20)\d\d\b", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


class ArtistTidal:
    """Each local artist linked to its Tidal artist (found by name, confirmed by the albums in common, or chosen by the
    user). Kept in DATA_DIR/artist-tidal.json: {local id -> {"id": tidal id or None, "manual": bool, "at": ts}}."""
    RETRY = 30 * 86400                      # a "not found" is tried again after a month

    def __init__(self, data_dir, catalog):
        self.file = os.path.join(data_dir, "artist-tidal.json")
        self.catalog, self.lock = catalog, threading.Lock()
        try:
            with open(self.file, encoding="utf-8") as f:
                self.map = json.load(f)
        except (OSError, ValueError):
            self.map = {}

    def _save(self):
        tmp = self.file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.map, f)
        os.replace(tmp, self.file)

    def set(self, local_id, tidal_id, manual=False):
        with self.lock:
            self.map[str(local_id)] = {"id": str(tidal_id) if tidal_id else None, "manual": manual, "at": int(time.time())}
            self._save()
        return tidal_id

    def match(self, name, local_keys):
        """The best Tidal artist for a local one: an exact name match, then the most albums in common. (id, candidates)."""
        try:
            cands = self.catalog.search(name)["artists"]
        except Exception:                  # noqa: BLE001 - Tidal down: try again next time
            return None, []
        want = fold(name)
        exact = [c for c in cands if fold(c["name"]) == want]
        pool = (exact or cands)[:4]
        best, best_score = None, -1
        for c in pool:
            try:
                keys = {album_match_key(a["title"]) for a in self.catalog.artist(str(c["id"]))["albums"]}
            except Exception:              # noqa: BLE001
                keys = set()
            score = len(keys & local_keys) + (5 if fold(c["name"]) == want else 0)
            if score > best_score:
                best, best_score = c, score
        if best is None and exact:
            best = exact[0]
        return (str(best["id"]) if best else None), cands[:8]

    def resolve(self, local_id, name, local_keys):
        """The Tidal artist id for a local artist: the stored one, else found now and kept."""
        rec = self.map.get(str(local_id))
        if rec and (rec.get("manual") or rec.get("id") or time.time() - rec.get("at", 0) < self.RETRY):
            return rec.get("id")
        tid, _ = self.match(name, local_keys)
        self.set(local_id, tid)
        return tid

    def unified(self, local_id, name, local_albums):
        """The Tidal side of a local artist's page: its Tidal albums and singles, each flagged owned (already in the
        library) or not. {} when Tidal is off or no artist matched."""
        if not TIDAL_ENABLED:
            return {"matched": False, "tidalOff": True}
        local_keys = {album_match_key(a.get("title")) for a in local_albums if a}
        tid = self.resolve(local_id, name, local_keys)
        if not tid:
            return {"matched": False}
        try:
            ta = self.catalog.artist(tid)
        except Exception as ex:            # noqa: BLE001
            return {"matched": False, "error": str(ex)[:60]}

        def mark(lst):
            seen, out = set(), []
            for al in lst or []:
                key = album_match_key(al.get("title"))
                if key in seen:
                    continue
                seen.add(key)
                out.append(dict(al, owned=key in local_keys))
            return out
        rec = self.map.get(str(local_id)) or {}
        return {"matched": True, "tidalArtistId": tid, "name": ta.get("name"), "manual": bool(rec.get("manual")),
                "albums": mark(ta.get("albums")), "singles": mark(ta.get("singles"))}


ARTIST_TIDAL = ArtistTidal(DATA_DIR, TIDAL_CATALOG)
TIDAL_PLAYER = TidalPlayer(TIDAL, TIDAL_CATALOG, TIDAL_CACHE)


# ------------------------------------------------------------------------------------------------ play queue

class Starting:
    """A plain play request under way (Oppo.play, TidalPlayer.begin, the rebuild of "previous"): `with Starting():`
    around it. Between its stop of what played and its own initAndPlay or stream, OPPO.now is empty and the player is
    stopped: an operation of the play queue would take that for "nothing plays" and answer with a second, competing
    start (or abort the Tidal download of the first one). PlayQueue.ground waits until count is back to 0."""
    count, lock = 0, threading.Lock()

    def __enter__(self):
        with Starting.lock:
            Starting.count += 1

    def __exit__(self, *exc):
        with Starting.lock:
            Starting.count -= 1


class QueueTidalView(TidalStreamSource):
    """TidalStreamSource over a Tidal source of the play queue (formats, manifests, late entries): its files are cached
    by the queue's own thread, so a file waited for is asked for there."""
    def __init__(self, queue, q):
        super().__init__(TIDAL_PLAYER, q)
        self.queue = queue

    def path(self, pos, timeout):
        item = self.queue.item_for(self.q, pos)
        if item:
            self.queue.want(item)
        return self.q.wait(pos, timeout)


class QueueSource:
    """The play queue's items as the source of continuous streams (stage B, since 0.13.1; StreamPlayer): a snapshot of
    the list taken when a stream is built, so that a stream keeps the items it was built with whatever the list becomes
    (PlayQueue.restream cuts it then, and the next stream comes from the list as it is: after). items[pos]: a queue
    item, or None at a position the queue does not hold (an album stream the queue adopted keeps its own positions:
    see PlayQueue.engage_stream). Local items are FLAC or DSF files; Tidal items files of their source's cache folder,
    cached by the queue's thread (a file the stream needs is asked for first)."""
    title, artist, album, cover = "OPPO USB Music", "", "", ""
    open_end = True         # its streams take the items added while they play (Session.extend)

    def __init__(self, queue, items, serial):
        self.queue, self.items, self.count, self.serial = queue, list(items), len(items), serial
        self.views = {}

    def item(self, pos):
        return self.items[pos] if 0 <= pos < self.count else None

    def view(self, item):
        v = self.views.get(id(item["src"]))
        if v is None:
            v = self.views[id(item["src"])] = QueueTidalView(self.queue, item["src"])
        return v

    def entry(self, pos, wait=False, like=None):
        item = self.item(pos)
        if not item:
            return None
        if item["source"] == "local":
            return dict(item["stream"], pos=pos)
        e = self.view(item).entry(item["pos"], wait=wait, like=like)
        return dict(e, pos=pos) if e else None

    def exact(self, pos):
        item = self.item(pos)
        if not item:
            return None
        if item["source"] == "local":
            return dict(item["stream"], pos=pos)
        e = self.view(item).exact(item["pos"])
        return dict(e, pos=pos) if e else None

    def path(self, pos, timeout):
        item = self.item(pos)
        if not item:
            return None
        if item["source"] == "local":
            return item["path"]
        self.queue.want(item)
        return item["src"].wait(item["pos"], timeout)

    def jumped(self, pos):
        item = self.item(pos)
        if item and item["source"] == "tidal":
            self.queue.want(item)

    def after(self, session):
        return self.queue.stream_after(self, session)

    def stopped(self):
        self.queue.stream_stopped(self.serial)

    def cancelled(self):
        return self.queue.serial != self.serial or self.queue.abort.is_set()


class QueueError(RuntimeError):
    """A request on the play queue that is refused: error code and HTTP status for the page."""
    def __init__(self, code, status):
        super().__init__(code)
        self.code, self.status = code, status


class PlayQueue:
    """The play queue (GET /api/queue, POST /api/queue/add|move|remove|clear|play): one ordered list of Tidal tracks
    and library tracks, kept in memory only (not across a restart). Stage A: items the OPPO plays from its own playlist,
    FLAC files up to 96 kHz from the Tidal cache or the library, mixed. Stage B (STREAM_ALL, since 0.13.1): the queue
    plays as continuous streams (StreamPlayer over a QueueSource): FLAC at any rate, DSF and Tidal mixed, the items of
    one format in a row gapless in one stream, a new stream where the format changes; an album that plays as a stream
    is adopted without a stop (engage_stream). See the "stream" methods below; the native ones stay for STREAM_ALL=0
    and for a native playlist that plays (the renderer unusable).
    Three states. "empty". "mirror": a read-only picture of a native playlist started by Oppo.play_audio or
    TidalPlayer.play_native, built from OPPO.now; looking at the queue never takes that playlist over. "engaged": the
    queue owns the OPPO's playlist (OPPO.now = {kind: "queue", qid: serial, playlistId, lead}); the first change or
    /api/queue/play engages a mirror without sending anything to the OPPO, so what plays is not interrupted. Whatever
    starts something else (Oppo.stop_playback, the stop key) releases the queue.
    While engaged, item i of the queue is item lead + i of the OPPO's playlist (cur_idx = lead + i + 1), always. The
    playlist is changed in the two ways measured on 2026-11-22, both without interruption: "addTracks" at a position
    (an insertion) and "newTracks" with the same playlist id (anything else), every item up to the current one sent
    again unchanged, since the OPPO keeps its cur_idx.
    The OPPO plays the file it has already prepared as next even when the list changed. prepared: the item that was
    right after the current one when the current one started; while it is not the one there now, a jump is pending:
    the watch thread sends play_index for the right item when the current track has EARLY s left (a short gap,
    accepted; see early), so that the prepared file is not heard. When that moment was missed, the jump is sent as
    soon as the OPPO has left the current track, unless the file playing is already the right item's. An album left
    alone is never pending: gapless untouched.
    Tidal items are files of their own album's or playlist's cache folder (TidalQueue objects used as "sources": same
    folders, names and cache index as a normal play, so nothing depends on the place in the queue), cached ahead of
    the player by one thread: the current and next items first. A track Tidal refuses, or above 96 kHz, keeps its
    place with the short silence TidalPlayer.placeholder writes under its file name (the OPPO's list is not changed).
    Locks: op (one operation at a time, held during the requests to the OPPO), cond (the fields below, never held
    during a request or disk work), gate (an early jump against a transport key sent through the server: held for that
    one play_index, see touched). Order: Oppo.status_lock -> cond, op -> gate -> cond; the status never waits for op."""
    MAX_ITEMS, CHUNK = 1000, 100
    # The one timing of the watch: period (s) while a jump is pending and the current track is in its last seconds,
    # how many last seconds, period otherwise.
    WATCH = (0.3, 15, 2.0)
    EARLY = 1               # a pending jump is sent when the current track has this many seconds left (cur_time and
                            # total_time of getmusicplayinfo are whole seconds: 1 is the last second or so)
    HOLD = 1.5              # after our own play_index: the OPPO's answers may still show the track before (and after
                            # a key or a seek of the user: the position before, see touched)
    SETTLE = 3              # an operation finding the queue's playlist not playing waits this long before giving it up
    START_WAIT = 30         # an operation waits this long for a plain play request that is still starting, then 409
    IDLE, LOST = 10, 120    # nothing plays for IDLE s: the queue ended; no usable answer for LOST s: given up
    UNKNOWN, END = "?", "end"   # prepared: cannot tell; due: nothing left to play (the list was cut): stop

    def __init__(self):
        self.op, self.cond, self.looking = threading.RLock(), threading.Condition(), threading.Lock()
        self.gate = threading.Lock()
        self.version, self.what, self.unadoptable = int(time.time()), None, None
        self.abort, self.sources = threading.Event(), {}
        self.wipe()

    def wipe(self):
        """Everything but the version and the sources back to nothing (cond held)."""
        self.state, self.items, self.cur, self.serial = "empty", [], -1, uuid.uuid4().hex[:12]
        self.playlist_id, self.lead, self.lead_item, self.adopted = None, 0, None, None
        self.prepared, self.due, self.due_at, self.priority, self.history = None, None, 0.0, None, None
        self.seen_at, self.cur_at, self.hold_until, self.touched_at, self.early_at = 0.0, time.time(), 0.0, 0.0, 0.0
        self.cur_time, self.total_time, self.paused, self.over_cap = None, None, False, False
        self.worker, self.watcher = None, None
        self.streaming, self.launching = False, False       # stage B: the engagement (or mirror) is streams; start()

    def reset(self):
        """Empties the queue: its downloads stop at once (a Tidal start that follows gets the download lock), its
        threads end. Nothing is sent to the OPPO."""
        with self.cond:
            if self.state == "empty" and not self.sources:
                return
            self.abort.set()
            self.abort = threading.Event()
            for src in self.sources.values():
                src.abort.set()
            self.sources = {}
            self.wipe()
            self.version += 1
            self.cond.notify_all()

    def owns(self, now):
        return bool(now and now.get("kind") == "queue" and now.get("qid") == self.serial and self.state == "engaged")

    def uses(self, album_id):
        """True while a library track of that album is in the engaged queue (its files must not be rewritten)."""
        with self.cond:
            return self.state == "engaged" and any(i.get("source") == "local" and (i.get("ids") or {}).get("album") == album_id
                                                   for i in self.items)

    def release(self, now):
        """Something else starts on the OPPO, or it was stopped (Oppo.stop_playback, stop_starting, get_status): the
        queue that now describes ends. cond only: never waits for an operation, which notices before its next step."""
        if now and now.get("kind") == "queue" and now.get("qid") == self.serial:
            self.reset()

    def cancel_start(self):
        """The stop key (Oppo.stop_starting) or a plain play request (Oppo.play, TidalPlayer.begin) while start() is
        under way: OPPO.now is only the queue's from its initAndPlay on, so release() does not know this start (engaged
        without a playlist id: only inside start). The queue is emptied: the download of its first item is aborted and
        start() gives up, as a plain Tidal start does; otherwise both starts would go through, the queue's last."""
        with self.cond:
            starting = self.state == "engaged" and (self.launching if self.streaming else self.playlist_id is None)
        if starting:
            self.reset()

    def finish(self, serial):
        """The queue with that serial is over (ended, stopped on the player, lost): forgotten, with its OPPO.now."""
        now = OPPO.now
        if now and now.get("kind") == "queue" and now.get("qid") == serial:
            OPPO.now = None
            OPPO.status_at = 0
        if self.serial == serial:
            self.reset()

    def touched(self):
        """A transport key (pause, next, previous, stop) or a seek is about to be sent to the player through the server
        (Oppo.key, remote_key, seek): no early jump on what the player said before it, nor for HOLD s after it (its
        answers may still show the position before); the jump after the change stays. An early jump being sent at this
        very moment is waited for (gate), so that the key acts on what that jump started (a stop stops it) and is
        never overtaken by it."""
        if self.state == "engaged":
            with self.gate:
                self.touched_at = time.time()

    def poke(self):
        """The OPPO pushed an event: the watch looks at once."""
        if self.state == "engaged":
            with self.cond:
                self.cond.notify_all()

    def folders(self):
        """Cache folders the queue's Tidal items are in: never evicted (TidalCache.evict)."""
        with self.cond:
            return {src.folder for src in self.sources.values()} | {it["src"].folder for it in self.items if it["source"] == "tidal"}

    # ---------------------------------------------------------------------------------------------- items

    @staticmethod
    def ready(item):
        """Its file is there: a library file, a cached Tidal track, or the silence that stands for a refused one."""
        return item["source"] == "local" or item["src"].state[item["pos"]] in ("cached", "refused", "failed")

    @staticmethod
    def seconds(item):
        return item["src"].seconds(item["pos"]) if item["source"] == "tidal" else float(item.get("duration") or 240)

    def uid(self, i):
        """uid of item i, None beyond the list (cond held)."""
        return self.items[i]["uid"] if 0 <= i < len(self.items) else None

    def pending(self):
        """The item after the current one is not the one the OPPO prepared: a jump is needed at the change (cond held)."""
        return self.uid(self.cur + 1) != self.prepared

    def local_item(self, album, n, added, stream=False):
        """Queue item of track n of a library album, None when the queue cannot play it: in the OPPO's playlist with the
        others (not a FLAC file up to 96 kHz), or in a stream (stream: not a FLAC or DSF file whose length is known).
        "oppo": its playlist item, built once (the very call play_audio makes) and sent again as it is in every
        newTracks; "stream": its stream entry (format and exact length)."""
        t = album["tracks"][n - 1]
        path = os.path.join(MUSIC_ROOT, album["dir"], t["file"])
        name = t["file"].lower()
        if stream:
            entry = flac_streaminfo(path) if name.endswith(".flac") else dsf_streaminfo(path) if name.endswith(".dsf") else None
            if not entry or not entry.get("samples"):
                return None
            fmt, oppo = {k: entry[k] for k in ("rate", "bits", "channels")}, None
        else:
            entry, fmt = None, flac_streaminfo(path) if name.endswith(".flac") else None
            if not fmt or fmt["rate"] > NATIVE_MAX_RATE:
                return None
        tag = audio_info(path)
        if not stream:
            oppo = OPPO.track_item(album, OPPO_MOUNT + "/" + album["dir"].replace(os.sep, "/"), t["file"])
        return {"uid": "u" + uuid.uuid4().hex[:10], "source": "local", "ids": {"album": album["id"], "track": n},
                "title": (Edits.get(album["id"]).get("tracks") or {}).get("f:%d" % n) or tag.get("title") or t["title"],
                "artist": tag.get("artist") or album["artist"], "artistId": album.get("artistId"), "album": album["title"],
                "albumId": album["id"], "cover": "/api/cover/%s" % album["id"] if album.get("cover") else None,
                "duration": tag.get("duration"), "added": added, "fmt": fmt, "path": path, "url": oppo and oppo["playUrl"],
                "oppo": oppo, "stream": entry}

    def tidal_item(self, src, pos, added):
        """Queue item of track pos of a Tidal source: its file is the source's (cache folder t<album> or q…, "NN - Title"
        with NN its place in the album or playlist), exactly what a normal play of it writes and reuses."""
        t = src.tracks[pos]
        oppo = TIDAL_PLAYER.item(src, pos, "/".join(x for x in (OPPO_MOUNT, TIDAL_CACHE.nfs, src.folder) if x))
        return {"uid": "u" + uuid.uuid4().hex[:10], "source": "tidal", "ids": {"track": t["id"]}, "title": t["title"],
                "artist": t["artist"], "artistId": t.get("artistId"), "album": t["album"], "albumId": t.get("albumId"),
                "cover": "/api/cover/t%s" % t["albumId"] if t.get("albumId") else None, "duration": t.get("duration"),
                "added": added, "src": src, "pos": pos, "path": src.path(pos), "url": oppo["playUrl"], "oppo": oppo}

    @staticmethod
    def json_item(item):
        out = {k: item[k] for k in ("uid", "source", "ids", "title", "artist", "artistId", "album", "albumId", "cover",
                                    "duration", "added")}
        if item["source"] == "local":
            return dict(out, state="cached", format={k: item["fmt"][k] for k in ("bits", "rate", "channels")})
        src, pos = item["src"], item["pos"]
        fmt, state = src.fmt.get(pos), src.state[pos]
        out["format"] = {"bits": fmt["bits"], "rate": fmt["rate"]} if fmt else None
        out["state"] = state if state in ("cached", "downloading", "refused", "failed") else "missing"
        if src.reason.get(pos):
            out["reason"] = src.reason[pos]
        return out

    @staticmethod
    def source_key(src):
        """Two adds of the same album or playlist share one source (its files, their states) as long as its tracks are
        the same (a playlist edited meanwhile gets a source of its own: the file names follow the positions)."""
        return src.key + "/" + short_id(",".join(str(t["id"]) for t in src.tracks))

    @staticmethod
    def known(src):
        """States of a new source from the cache index: the files a normal play or an earlier queue already wrote."""
        files = (TIDAL_CACHE.index().get(src.folder) or {}).get("files") or {}
        for pos, t in enumerate(src.tracks):
            if files.get(src.files[pos]) == str(t["id"]):
                fmt = flac_streaminfo(src.path(pos))
                if fmt:
                    src.set(pos, "cached", fmt)
        return src

    def source(self, key, folder, title, artist, album_id, tracks):
        """The source of a Tidal add (op held): a TidalQueue never handed to TidalPlayer, so that TidalPlayer.ensure,
        placeholder, item and now work on it unchanged."""
        src = TidalQueue(key, folder, title, artist, album_id, tracks, TIDAL_CACHE.dir)
        with self.cond:
            had = self.sources.get(self.source_key(src))
        if had:
            return had
        src.mode = "stream" if STREAM_ALL else "native"     # stream: no silence written for a refused track
        os.makedirs(src.dir, exist_ok=True)
        TIDAL_CACHE.played(folder)
        self.known(src)
        with self.cond:
            self.sources[self.source_key(src)] = src
        return src

    def from_local(self, local):
        """What a local add asks for: (make() -> items, how many, how many left out). Nothing of the queue is touched."""
        if not AUDIO_FILES:
            raise RuntimeError("audio_files_disabled")
        album = LIB.album(str(local.get("album") or ""))
        if not album:
            raise QueueError("not_found", 404)
        if album["discs"]:
            raise QueueError("queue_unsupported_item", 409)         # a disc image: stage B
        track, count = local.get("track"), len(album["tracks"])
        if track is not None and (isinstance(track, bool) or not isinstance(track, int) or not 1 <= track <= count):
            raise QueueError("bad_track", 400)
        wanted = [track] if track else list(range(1, count + 1))
        items = [it for it in (self.local_item(album, n, True, STREAM_ALL) for n in wanted) if it]
        if not items:
            raise QueueError("queue_unsupported_item", 409)         # stage A: DSD, another format, above 96 kHz
        return (lambda: items), len(items), len(wanted) - len(items)

    def from_tidal(self, tidal):
        """What a Tidal add asks for, as from_local. Checked without downloading: the album's format (catalog), then
        the first track that would be queued: its cached file, else Tidal's stream answer (one request, kept for the
        download). A track refused or above 96 kHz is left out and the next one tried, MAX_REFUSED times at most; the
        following tracks are checked when they are cached (see cache)."""
        if not TIDAL_ENABLED:
            raise QueueError("tidal_disabled", 403)
        kind, ident = str(tidal.get("kind") or ""), str(tidal.get("id") or "")
        built = TIDAL_PLAYER.build(kind, ident, tidal.get("ids"))
        key, folder, title, artist, album_id, tracks = built
        if not tracks:
            raise RuntimeError("tidal_empty")
        if not TIDAL_CACHE.state()["writable"]:
            raise RuntimeError("tidal_cache_not_writable")
        if not STREAM_ALL and kind == "album" and \
                ((TIDAL_PLAYER.catalog.album(ident).get("format") or {}).get("rate") or 0) > NATIVE_MAX_RATE:
            raise QueueError("queue_unsupported_item", 409)
        files, known = queue_files(tracks), (TIDAL_CACHE.index().get(folder) or {}).get("files") or {}
        positions, infos, refused, high = [], {}, 0, 0
        for pos, t in enumerate(tracks):
            if not t.get("available", True):
                continue
            if not positions:
                if refused + high >= TidalPlayer.MAX_REFUSED:
                    break
                fmt = known.get(files[pos]) == str(t["id"]) and flac_streaminfo(os.path.join(TIDAL_CACHE.dir, folder, files[pos]))
                if not fmt:
                    try:
                        fmt = infos[pos] = TIDAL_PLAYER.fetcher.stream(t["id"])
                    except ValueError:
                        refused += 1
                        continue
                if fmt["rate"] > NATIVE_MAX_RATE and not STREAM_ALL:
                    infos.pop(pos, None)
                    high += 1
                    continue
            positions.append(pos)
        if not positions:
            if high:
                raise QueueError("queue_unsupported_item", 409)     # above 96 kHz: stage B
            raise RuntimeError("tidal_not_playable")

        def make():
            src = self.source(*built)
            for pos, info in infos.items():
                src.info.setdefault(pos, info)
            return [self.tidal_item(src, pos, True) for pos in positions]
        return make, len(positions), len(tracks) - len(positions)

    # ---------------------------------------------------------------------------- mirror, engage, start

    @staticmethod
    def playinfo():
        try:
            return OPPO.http("getmusicplayinfo", timeout=3).get("playinfo") or {}
        except (OSError, ValueError, AttributeError):
            return None

    @staticmethod
    def rebuilt(now):
        """The source of a native Tidal playlist that TidalPlayer no longer holds, from OPPO.now alone (as
        TidalPlayer.resume builds it)."""
        folder, queue = str(now.get("folder") or ""), now.get("queue") or []
        if not TIDAL_QUEUE_RE.match(folder) or not queue or not TIDAL_CACHE.dir:
            return None
        tracks = [{"id": t.get("id"), "title": t.get("title") or "", "artist": t.get("artist") or "", "artistId": t.get("artistId"),
                   "album": t.get("album") or "", "albumId": t.get("albumId"), "duration": t.get("duration")} for t in queue]
        src = TidalQueue(now.get("key") or "", folder, now.get("title"), now.get("artist"), str(now.get("album") or "")[1:] or None,
                         tracks, TIDAL_CACHE.dir)
        src.serial, src.mode = now.get("qid") or src.serial, "native"
        return PlayQueue.known(src)

    def picture(self, now):
        """(items, lead-in item, the TidalPlayer queue they are read from) for exactly what the OPPO's playlist of a
        native album holds, rebuilt as play_audio / play_native built it; None when the queue cannot adopt it in stage A
        (a file that is not FLAC up to 96 kHz: DSD, the native fallback of a 24/192 album)."""
        lead, order, legacy = now.get("lead") or 0, now.get("order") or [], None
        if not order or len(order) > self.MAX_ITEMS:
            return None
        if now.get("kind") == "audio":
            album = LIB.album(now.get("album"))
            if not album or album["discs"] or any(not isinstance(n, int) or not 0 < n <= len(album["tracks"]) for n in order):
                return None
            items = [self.local_item(album, n, False) for n in order]
            if not all(items):
                return None
            lead_item = Silence.item(items[0]["fmt"], album["title"], album["artist"]) if lead else None
        else:
            q = TIDAL_PLAYER.q
            legacy = q if q and q.serial == now.get("qid") and not q.abort.is_set() else None
            src = legacy or self.rebuilt(now)
            if not src or any(not isinstance(p, int) or not 0 <= p < len(src.tracks) for p in order):
                return None
            fmt = src.fmt.get(order[0]) or flac_streaminfo(src.path(order[0]))
            if not fmt or fmt["rate"] > NATIVE_MAX_RATE:
                return None
            items = [self.tidal_item(src, p, False) for p in order]
            lead_item = Silence.item(fmt, src.tracks[order[0]]["album"], src.tracks[order[0]]["artist"]) if lead else None
        if lead and not lead_item:
            return None
        return items, lead_item, legacy

    def mirror(self, now):
        """The read-only picture of the native playlist now describes, built once per playlist (then followed by the
        status: follow). True when the queue has it; False: not adoptable. Nothing is sent to the OPPO but one
        getmusicplayinfo, and nothing of the playlist's own code is touched."""
        pid = now.get("playlistId")
        with self.looking:
            with self.cond:
                if self.state == "mirror" and self.playlist_id == pid:
                    return True
                if self.state == "engaged" or self.unadoptable == pid:
                    return False
            built = self.picture(now)
            p = self.playinfo() if built else None
            with self.cond:
                if self.state == "engaged" or (OPPO.now or {}).get("playlistId") != pid:
                    return False
                if not built:
                    self.unadoptable = pid
                    return False
                self.wipe()
                self.state, self.playlist_id, self.lead, self.cur = "mirror", pid, now.get("lead") or 0, 0
                self.items, self.lead_item, self.adopted = built
                self.version += 1
        self.observe(p)
        return True

    def follow(self, now, p):
        """Oppo.audio_status read the player's index for the playlist of now: the mirror of it, if any, follows."""
        if self.state == "mirror" and now.get("playlistId") == self.playlist_id:
            self.observe(p)

    def engage(self, p):
        """The mirror becomes the queue (op held; p: a fresh playinfo): from here the queue owns the OPPO's playlist.
        Nothing is sent to the OPPO. A Tidal album's queue is cloned (same files, same serial: the page keeps its
        list) and TidalPlayer's own is aborted: its caching thread stops, the queue's takes over and writes the same
        file names the OPPO already has. The mirror of a stream: engage_stream."""
        if self.streaming:
            return self.engage_stream()
        now = OPPO.now
        with self.cond:
            items, pid, lead, adopted = self.items, self.playlist_id, self.lead, self.adopted
            ok = self.state == "mirror" and bool(now) and now.get("playlistId") == pid and now.get("kind") in ("audio", "tidal")
        total = (p or {}).get("total_cnt")
        if ok and isinstance(total, int) and total != lead + len(items):
            log("play queue: the OPPO's playlist has %d items, %d expected: not taken over" % (total, lead + len(items)))
            ok = False
        if not ok:
            raise QueueError("queue_unsupported_now", 409)
        if adopted is not None:
            clone = TidalQueue(adopted.key, adopted.folder, adopted.title, adopted.artist, adopted.album_id, adopted.tracks,
                               os.path.dirname(adopted.dir))
            with adopted.cond:
                clone.serial, clone.mode, clone.start = adopted.serial, "native", adopted.start
                clone.state = [None if s == "downloading" else s for s in adopted.state]
                clone.fmt, clone.info, clone.reason = dict(adopted.fmt), dict(adopted.info), dict(adopted.reason)
                adopted.abort.set()
                adopted.cond.notify_all()
            items = [dict(it, src=clone) if it.get("src") is adopted else it for it in items]
        with self.cond:
            now = OPPO.now
            if self.state != "mirror" or self.playlist_id != pid or not now or now.get("playlistId") != pid \
                    or now.get("kind") not in ("audio", "tidal"):
                raise QueueError("queue_unsupported_now", 409)     # replaced meanwhile
            self.items, self.adopted, self.state = items, None, "engaged"
            self.sources = {self.source_key(it["src"]): it["src"] for it in items if it["source"] == "tidal"}
            self.prepared = self.uid(self.cur + 1)
            cur = items[self.cur] if 0 <= self.cur < len(items) else None
            self.history = cur["ids"]["album"] if cur and cur["source"] == "local" else None
            self.version += 1
            taken = {"kind": "queue", "mode": "native", "qid": self.serial, "playlistId": pid, "lead": lead, "album": None,
                     "disc": None, "startTrack": 1, "at": now.get("at") or time.time()}
        OPPO.now = taken                              # from here the album's own code no longer knows this playlist
        OPPO.status_at = 0
        log("play queue: took over the playlist playing (%d items, on item %d)" % (len(items), self.cur + 1))
        self.spawn()

    def spawn(self):
        with self.cond:
            self.watcher = threading.Thread(target=self.stream_watch if self.streaming else self.watch,
                                            args=(self.abort, self.serial), daemon=True)
            self.watcher.start()
        self.ensure_worker()

    def start(self, items):
        """Nothing plays: a new playlist of the queue's items, started like an album (op held): the player stops and
        mounts the share while a Tidal first item is cached, the first item's folder is listed (the OPPO only plays a
        file from a folder it has listed), then [lead-in of the first item's format] + items. Stage B: stream_start."""
        if STREAM_ALL:
            return self.stream_start(items)
        first = items[0]
        OPPO.play_requested = time.time()
        TIDAL_PLAYER.stop()                       # a Tidal queue that ended goes on caching: the download lock is ours
        with self.cond:
            self.abort.set()
            self.abort = threading.Event()
            self.wipe()
            self.state, self.items, self.cur, self.version = "engaged", items, 0, self.version + 1
            self.prepared, serial = self.uid(1), self.serial    # the whole list is there before the first change
        try:
            if first["source"] == "tidal":
                failed = []

                def prepare():
                    try:
                        OPPO.prepare()
                    except BaseException as ex:
                        failed.append(ex)
                mounting = threading.Thread(target=prepare, daemon=True)
                mounting.start()
                try:
                    if not TIDAL_PLAYER.ensure(first["src"], first["pos"], first["src"].info.get(first["pos"]), strict=True):
                        raise RuntimeError("tidal_not_playable")
                    if len(items) > 1 and items[1]["source"] == "tidal" and self.seconds(first) < TidalPlayer.SHORT:
                        self.cache_one(items[1])          # a short first track: the second one too (see play_native)
                    self.ensure_worker()
                finally:
                    mounting.join()
                if failed:
                    raise failed[0]
            else:
                self.ensure_worker()
                OPPO.prepare()
            folder, name = first["url"].rsplit("/", 1)
            listed = {n for n, kind, sub in OPPO.list_folder(folder, entries=True) if kind == 2}
            if name not in listed:
                log("not visible on the OPPO:", folder, "/", name, "(%d files listed)" % len(listed))
                raise RuntimeError("not_found_on_oppo")
            lead = Silence.item(first["src"].fmt[first["pos"]] if first["source"] == "tidal" else first["fmt"],
                                first["album"], first["artist"])
            with self.cond:
                if self.serial != serial:
                    raise RuntimeError("not_started")       # stopped meanwhile
                self.lead, self.lead_item = (1 if lead else 0), lead

            def sent(playlist_id):
                """The playlist went out under that id (None: it was not taken and goes out once more, so the queue
                is "starting" again for cancel_start). False: the stop key, or a play request, came during the
                initAndPlay (see cancel_start)."""
                with self.cond:
                    if self.serial != serial:
                        return False
                    self.playlist_id, self.cur_at = playlist_id, time.time()
                return True
            if not OPPO.launch_playlist(([lead] if lead else []) + [it["oppo"] for it in items], 0,
                                        {"kind": "queue", "mode": "native", "qid": serial, "lead": 1 if lead else 0,
                                         "album": None, "disc": None, "startTrack": 1}, pause=0 if lead else 2, sent=sent):
                now = OPPO.now
                if not now or (now.get("kind") == "queue" and now.get("qid") == serial):
                    OPPO.ip("#STP")                   # what we just started; never what a play request started meanwhile
                raise RuntimeError("not_started")
        except BaseException:
            self.finish(serial)
            raise
        log("play queue: started, %d items" % len(items))
        self.spawn()

    def busy(self, wait=0):
        """The player plays (or is paused), looked at for up to wait s. False only when the player says so: an idle
        answer of IP control (busy_state had the HTTP API confirm it), the player on another input than its own (the
        start that follows switches back), the HTTP API alone when IP control gave no usable
        answer, or the player in standby (#QPW: the start that follows wakes it). Otherwise RuntimeError
        oppo_unreachable: one unanswered #QPL (a slow multiplexer, another controller on port 23) must never be taken
        for "nothing plays", since the operation would then stop and replace the album that plays, or forget the queue."""
        deadline = time.time() + wait
        while True:
            state = ""
            try:
                state = OPPO.busy_state()
            except OSError:
                pass
            if state in Oppo.BUSY:
                return True
            known = state in Oppo.IDLE or state == Oppo.INPUT     # another input: nothing of ours plays there
            if not known:                             # #QPL not answered, or an answer of neither list
                real = OPPO.http_activity()[0]
                if real in ("PLAY", "PAUSE"):
                    return True
                try:
                    known = real is None or (OPPO.ip("#QPW", timeout=3) or "").endswith("OFF")
                except OSError:
                    pass
            if time.time() >= deadline:
                if not known:
                    raise RuntimeError("oppo_unreachable")
                return False
            time.sleep(0.5)

    def ground(self):
        """What an operation works on (op held): "engaged"; "mirror": a native album plays that the queue can adopt
        (see engage); "idle": nothing plays. Raises queue_unsupported_now when something plays that the queue cannot
        adopt in stage A: a continuous stream, a disc image, a playback not started here, a playlist with a file that
        is not FLAC up to 96 kHz, or a plain play request that is still starting after START_WAIT s (see Starting: the
        operation waits for it, then works on what it started). oppo_unreachable when the player does not say whether
        it plays (see busy)."""
        deadline = time.time() + self.START_WAIT
        while Starting.count:
            if time.time() >= deadline:
                raise QueueError("queue_unsupported_now", 409)
            time.sleep(0.3)
        now = OPPO.now
        young = bool(now) and time.time() - (now.get("at") or 0) < 15      # a start under way: give it time to play
        if self.owns(now):
            if self.busy(self.SETTLE):
                return "engaged"
            self.finish(self.serial)                   # ended or stopped on the player
            return "idle"
        if now and now.get("kind") in ("audio", "tidal") and now.get("mode") == "native" and now.get("playlistId"):
            if not self.busy(5 if young else 0):
                return "idle"
            if not self.mirror(now):
                raise QueueError("queue_unsupported_now", 409)
            return "mirror"
        if now and now.get("kind") in ("audio", "tidal") and now.get("mode") == "stream" and STREAM_ALL:
            if not self.busy(5 if young else 0):
                return "idle"
            if not self.mirror_stream(now):
                raise QueueError("queue_unsupported_now", 409)
            return "mirror"
        if self.busy(5 if young else 0):
            raise QueueError("queue_unsupported_now", 409)
        return "idle"

    # ------------------------------------------------------------------------------------------ operations

    def answer(self, **extra):
        with self.cond:
            return dict({"ok": True, "version": self.version, "index": self.cur, "count": len(self.items)}, **extra)

    def refresh(self):
        """A fresh look at the player before a change: the current item must be the OPPO's, not a 2 s old one, since
        everything up to it is kept as it is."""
        for attempt in range(4):
            p = self.playinfo()
            if p and isinstance(p.get("cur_idx"), int):
                self.observe(p)
                return p
            time.sleep(0.3)                           # no index during a track change
        raise RuntimeError("queue_sync_failed")

    def enter(self, uid=None):
        """Start of an operation (op held): (ground, fresh playinfo, index of the item uid). A jump that is due is sent
        first. Nothing is changed yet: a mirror is only engaged once the request is known to be valid."""
        mode = self.ground()
        p = None
        if mode != "idle" and self.streaming:
            if not self.track():
                time.sleep(1)                         # a stream being sent: its position a moment later
                if not self.track():
                    raise RuntimeError("queue_sync_failed")
        elif mode != "idle":
            p = self.refresh()
            if mode == "engaged":
                self.settle()
                if self.state != "engaged":           # nothing was left to play: stopped
                    mode = "idle"
        if uid is None:
            return mode, p, None
        with self.cond:
            i = next((k for k, it in enumerate(self.items) if it["uid"] == uid), None)
        if mode == "idle" or i is None:
            raise QueueError("not_found", 404)
        return mode, p, i

    def add(self, body):
        """POST /api/queue/add: the track or all the tracks, right after the current item ("next": the newest first)
        or at the very end ("end"). Nothing plays: the queue starts from the first added item."""
        where, tidal, local = body.get("where"), body.get("tidal"), body.get("local")
        if where not in ("next", "end") or (tidal is None) == (local is None) or not isinstance(tidal if local is None else local, dict):
            raise QueueError("bad_request", 400)
        make, count, skipped = self.from_tidal(tidal) if local is None else self.from_local(local)   # catalog, files: not under op
        with self.op:
            mode, p, _ = self.enter()
            if count + (0 if mode == "idle" else len(self.items)) > self.MAX_ITEMS:
                raise QueueError("queue_full", 400)
            if mode == "idle":
                self.reset()
                self.start(make())
                return self.answer(added=count, skipped=skipped, started=True)
            if mode == "mirror":
                self.engage(p)
            block = make()
            with self.cond:
                items, i = self.items, (self.cur + 1 if where == "next" else len(self.items))
            try:
                self.apply(items[:i] + block + items[i:])
            finally:
                self.ensure_worker()                  # also what the OPPO kept of an insertion that failed half-way
            return self.answer(added=count, skipped=skipped)

    def move(self, body):
        """POST /api/queue/move {uid, to}: to = its new index, kept after the current item."""
        uid, to = body.get("uid"), body.get("to")
        if not isinstance(uid, str) or isinstance(to, bool) or not isinstance(to, int):
            raise QueueError("bad_request", 400)
        with self.op:
            mode, p, i = self.enter(uid)
            with self.cond:
                cur, count = self.cur, len(self.items)
            if i <= cur:
                raise QueueError("queue_item_playing", 409)      # the items up to the current one cannot change
            to = max(cur + 1, min(to, count - 1))
            if to == i:
                return self.answer()
            if mode == "mirror":
                self.engage(p)
            new = list(self.items)
            new.insert(to, new.pop(i))
            self.apply(new)
            return self.answer()

    def remove(self, body):
        """POST /api/queue/remove {uid}."""
        uid = body.get("uid")
        if not isinstance(uid, str):
            raise QueueError("bad_request", 400)
        with self.op:
            mode, p, i = self.enter(uid)
            if i <= self.cur:
                raise QueueError("queue_item_playing", 409)
            if mode == "mirror":
                self.engage(p)
            items = self.items
            self.apply(items[:i] + items[i + 1:])
            return self.answer()

    def clear(self, body):
        """POST /api/queue/clear: everything after the current item."""
        with self.op:
            mode, p, _ = self.enter()
            with self.cond:
                cur, count = self.cur, len(self.items)
            if mode == "idle" or count <= cur + 1:
                return self.answer()
            if mode == "mirror":
                self.engage(p)
            self.apply(self.items[:cur + 1])
            return self.answer()

    def play(self, body):
        """POST /api/queue/play {uid}: that item now (any item of the list, the played ones too). A Tidal item not
        cached yet is cached first (not under op: the other operations go on)."""
        uid = body.get("uid")
        if not isinstance(uid, str):
            raise QueueError("bad_request", 400)
        with self.op:
            mode, p, i = self.enter(uid)
            if mode == "mirror":
                self.engage(p)
            item = self.items[i]
        self.fetched(item, retry=True)
        if item["source"] == "tidal" and item["src"].state[item["pos"]] != "cached":
            raise RuntimeError("tidal_not_playable")
        with self.op:
            with self.cond:
                i = next((k for k, it in enumerate(self.items) if it["uid"] == uid), None)
            if i is None or not self.owns(OPPO.now):
                raise QueueError("not_found", 404)                # removed or stopped meanwhile
            if self.streaming:
                self.stream_jump(i)
            else:
                self.jump(i)
            return self.answer()

    def fetched(self, item, retry=False):
        """Waits until the item's file is there (a Tidal item is cached first), TidalPlayer.WAIT s at most. retry (the
        item was tapped): a download that failed is tried again, as TidalPlayer does on a jump; without it the silence
        written in its place is "there", so the player moving onto it by itself never waits."""
        if not self.ready(item) or (retry and item["source"] == "tidal" and item["src"].state[item["pos"]] == "failed"):
            self.want(item)
            item["src"].wait(item["pos"], TidalPlayer.WAIT)

    def want(self, item):
        """This Tidal item is needed now: cached next (a failed or trimmed one is tried again)."""
        src, pos = item["src"], item["pos"]
        with self.cond:
            if src.state[pos] in ("trimmed", "failed"):
                src.state[pos] = None
            self.priority = item["uid"]
            self.cond.notify_all()
        self.ensure_worker()

    def jump(self, i):
        """play_index for item i, which becomes the current one (op held)."""
        if not self.owns(OPPO.now):
            raise QueueError("queue_sync_failed", 502)             # stopped or replaced meanwhile
        OPPO.play_index(self.playlist_id, self.lead + i)
        with self.cond:
            self.cur, self.due, self.prepared = i, None, self.uid(i + 1)
            self.cur_at, self.hold_until, self.cur_time, self.total_time = time.time(), time.time() + self.HOLD, 0, None
            self.version += 1
            self.cond.notify_all()
        self.ensure_worker()                          # going back: the items after the new current one may not be cached

    def apply(self, new):
        """The queue becomes new and the OPPO's playlist follows (op held, engaged; new keeps every item up to the
        current one). The state first, so that a change of the next item is pending before the OPPO can act on it; then
        the requests; then total_cnt is checked once (a mismatch is logged, nothing is tried again). A request that
        fails: the queue goes back to what the OPPO has and the page gets 502 queue_sync_failed."""
        with self.cond:
            if self.state != "engaged":
                raise QueueError("queue_sync_failed", 502)         # stopped or replaced meanwhile
            old, cur = self.items, self.cur
            self.items, self.version = new, self.version + 1
            self.cond.notify_all()
        if self.streaming:                            # stage B: nothing to send, the stream follows the list
            self.restream()
            self.ensure_worker()
            return
        k = next((j for j, (a, b) in enumerate(zip(old, new)) if a is not b), min(len(old), len(new)))
        grown = len(new) - len(old)
        inserted = grown > 0 and all(a is b for a, b in zip(old[k:], new[k + grown:]))
        if inserted:                                  # addTracks at its place, by CHUNK
            posts = [("addTracks", self.lead + k + s, [it["oppo"] for it in new[k + s:min(k + s + self.CHUNK, k + grown)]])
                     for s in range(0, grown, self.CHUNK)]
        else:                                         # the whole list again under the same playlist id
            full = ([self.lead_item] if self.lead else []) + [it["oppo"] for it in new]
            posts = [("newTracks" if s == 0 else "addTracks", -1 if s == 0 else s, full[s:s + self.CHUNK])
                     for s in range(0, len(full), self.CHUNK)]
        sent = 0
        for command, position, tracks in posts:
            # 0.5 s between two requests as start_playlist does, but not while the part of the list holding the current
            # item is still to come again after a newTracks: cur_idx must not stay beyond the list
            if sent and (inserted or position > self.lead + cur):
                time.sleep(0.5)
            try:
                if not self.owns(OPPO.now) or not OPPO.send_tracks(self.playlist_id, command, position, tracks):
                    break
            except OSError as ex:
                log("play queue:", command, "failed:", repr(ex))
                break
            sent += 1
        if not self.owns(OPPO.now):
            raise QueueError("queue_sync_failed", 502)             # stopped or replaced meanwhile: nothing to put back
        p = self.playinfo()
        if sent < len(posts):
            kept = old[:k] + new[k:k + sent * self.CHUNK] + old[k:] if inserted else new if sent else old
            log("play queue: the OPPO did not take the change (%d of %d requests)" % (sent, len(posts)))
            with self.cond:
                self.items, self.version = kept, self.version + 1
                self.cond.notify_all()
            new = kept
        total = (p or {}).get("total_cnt")
        if isinstance(total, int) and total != self.lead + len(new):
            log("play queue: the OPPO's playlist has %d items, %d expected" % (total, self.lead + len(new)))
        self.observe(p)
        with self.cond:
            if self.cur != cur and self.due is None:
                self.prepared = self.UNKNOWN          # it prepared its next file from a list we cannot date
        self.settle()
        if sent < len(posts):
            raise QueueError("queue_sync_failed", 502)

    # ------------------------------------------------------------------------ the player: watch and jumps

    def observe(self, p, at=None):
        """What the player says (playinfo of getmusicplayinfo, asked at `at`): the one place where the current item
        follows the player. A change to the next index while a jump is pending: the jump is due, unless the file
        playing is exactly the right item's (the OPPO had not prepared the old one after all). While a jump is due or
        was just sent, the player's index is not followed. cond only: called by the status, the watch, the operations."""
        at = at or time.time()
        idx = (p or {}).get("cur_idx")
        with self.cond:
            if self.state == "empty" or at < self.seen_at or not isinstance(idx, int) or idx <= 0:
                return
            i, was = max(0, idx - 1 - self.lead), self.cur
            self.seen_at, self.paused = at, p.get("e_play_status") == Oppo.MC_PAUSED
            if self.state == "mirror":
                if i >= len(self.items):
                    return
                self.cur = i
            elif self.due is not None or at < self.hold_until:
                pass
            elif i != was:
                target = self.items[i] if i < len(self.items) else None
                if i == was + 1 and self.pending() and (not target or p.get("file_path") != target["url"]):
                    self.due, self.due_at = (target["uid"] if target else self.END), at
                    self.cur = i if target else was
                    log("play queue: the OPPO went on with the file it had prepared: %s" % (
                        "jump to item %d" % (i + 1) if target else "nothing left to play, stop"))
                elif not target:
                    return                            # an index beyond the list: not ours to follow
                else:
                    self.cur, self.prepared = i, self.uid(i + 1)
            stale = self.due is not None or i != self.cur or idx <= self.lead
            self.cur_time = 0 if stale else p.get("cur_time") if isinstance(p.get("cur_time"), int) else None
            self.total_time = p.get("total_time") if not stale and isinstance(p.get("total_time"), int) and p.get("total_time") else None
            moved = self.cur != was
            if moved or self.due is not None:
                if moved:
                    self.cur_at, self.version = at, self.version + 1
                self.cond.notify_all()
        if moved:
            self.ensure_worker()                      # the caching thread may have ended (all cached from the old item on)

    def settle(self):
        """Sends the jump that is due (op held): play_index for the current item, or STOP when nothing is left. A Tidal
        item not cached yet is cached first and waited for (the file the OPPO went on with plays meanwhile),
        TidalPlayer.WAIT s at most."""
        with self.cond:
            due, cur, serial = self.due, self.cur, self.serial
            item = self.items[cur] if 0 <= cur < len(self.items) else None
        if due is None or self.state != "engaged":
            return
        if due is self.END or not item:
            try:
                OPPO.ip("#STP")
            finally:
                self.finish(serial)
            return
        if not self.ready(item) and time.time() - self.due_at < TidalPlayer.WAIT:
            self.want(item)
            return
        self.jump(cur)

    def key(self, name):
        """next / prev while the queue plays (Oppo.key). True: handled here; False: the plain key goes to the player.
        next while the next item is not the one the OPPO prepared: play_index for the right one (never #NXT, which
        plays the prepared file). prev on the first item: that item again (what is before it is not in the playlist).
        prev onto a Tidal item whose file is not there (jumped over by /api/queue/play, or deleted by trim): cached
        first, then play_index (#PRE would send the OPPO to a missing file); any other prev stays the plain key."""
        before = None
        if name == "next":
            with self.cond:
                nxt = self.items[self.cur + 1] if self.cur + 1 < len(self.items) and (self.due is not None or self.pending()) else None
            if nxt:
                self.fetched(nxt)                     # not under op
        else:
            with self.cond:
                before = self.items[self.cur - 1] if 0 < self.cur <= len(self.items) else None
            if before and self.ready(before):
                before = None
            elif before:
                self.fetched(before)                  # not under op
        with self.op:
            if not self.owns(OPPO.now):
                return False
            self.observe(self.playinfo())
            with self.cond:
                cur, due, pending, count = self.cur, self.due, self.pending(), len(self.items)
            if due is self.END:
                self.settle()
                return True
            if name == "next" and time.time() - self.early_at < self.HOLD:
                return True                           # pressed in the last second: the early jump just sent is that next
            if name == "prev":
                with self.cond:
                    back = cur > 0 and bool(before) and self.uid(cur - 1) == before["uid"] and self.ready(before)
                if cur > 0 and not back:
                    with self.cond:
                        self.due = None               # a jump that was due is dropped: the player goes back from there
                    return False
                self.jump(cur - 1 if back else 0)
                return True
            if due is None and not pending:
                return False
            if cur + 1 < count:
                self.jump(cur + 1)
            return True                               # nothing after it: the prepared file must not play

    def early_now(self, idx, at):
        """The look at the player made at `at`, on index idx, may still set off the early jump (cond held): it is the
        last one made (so paused is its own), of the current item itself (never the lead-in: its index is below),
        playing; a jump is pending and none is due; no jump of ours and no key or seek of the user in the HOLD s
        before it. Not when what the OPPO prepared is unknown (a track change during an operation): it may well be
        the right item, which then plays gapless; that case is decided after the change, as before 0.11.1."""
        return (self.state == "engaged" and self.due is None and not self.paused and self.seen_at == at
                and at >= self.hold_until and at - self.touched_at >= self.HOLD and idx - 1 - self.lead == self.cur
                and self.cur + 1 < len(self.items) and self.pending() and self.prepared != self.UNKNOWN)

    def early(self, p, at):
        """The watch's look p (asked at `at`) shows the current track playing with EARLY s left or less while a jump is
        pending: play_index for the right item now, before the OPPO goes on with the file it prepared. Sent only after
        the change, the jump let about 1.2 s of that wrong track be heard (2026-11-23). The same goes for an item added
        after the last one of the OPPO's list: the jump instead of the stop at the end and carry_on.
        Not without a usable total_time (unknown, 0, a track of EARLY s), not while paused, not on the lead-in, not
        towards a Tidal file still being cached, not on a look older than EARLY s (an operation held op), not right
        after a key or a seek (touched): the jump after the change (observe, settle) and carry_on stay for all of
        these. Nothing left to play after the current item (the list was cut) also waits for the change. True when
        the jump was sent: the item is then the current one and nothing is pending, so it is never sent twice."""
        idx, cur, total = ((p or {}).get(k) for k in ("cur_idx", "cur_time", "total_time"))
        if not all(isinstance(v, int) for v in (idx, cur, total)) or total <= self.EARLY or cur < total - self.EARLY:
            return False
        with self.cond:
            if not self.early_now(idx, at):
                return False
        with self.op:                                 # after an operation under way: it may change the next item
            with self.gate:                           # and never across a key or a seek (see touched)
                with self.cond:
                    i = self.cur + 1
                    item = self.items[i] if self.early_now(idx, at) and time.time() - at <= self.EARLY else None
                if not item or not self.ready(item):
                    return False
                log("play queue: the next item changed: jump to item %d before the end of the track" % (i + 1))
                self.jump(i)
                self.early_at = time.time()
        return True

    def fast(self):
        """The watch polls fast: a jump is pending and the current track is in its last seconds (cond held)."""
        if self.paused or not (self.due is not None or self.pending()):
            return False
        cur = self.items[self.cur] if 0 <= self.cur < len(self.items) else None
        total = self.total_time or (cur and cur.get("duration"))
        if not total or self.cur_time is None:
            return True
        return total - self.cur_time - (time.time() - self.seen_at) <= self.WATCH[1]

    def watch(self, abort, serial):
        """The watch thread of an engagement: looks at the player every WATCH[2] s (not when a status poll just did),
        every WATCH[0] s near the end of a track while a jump is pending (getmusicplayinfo alone then), and sends the
        jump: early, in the last EARLY s of the track (see early), else the one that is due after the change. It also
        ends the queue: nothing plays for IDLE s, no usable answer for LOST s (a status poll that saw the playlist play
        since counts as well as the watch's own look), a due jump that cannot be sent for LOST s."""
        idle = lost = failing = None
        natural, checked = False, 0.0
        while True:
            with self.cond:
                if abort.is_set() or self.serial != serial:
                    return
                if self.due is None:
                    self.cond.wait(self.WATCH[0] if self.fast() else self.WATCH[2])
                if abort.is_set() or self.serial != serial:
                    return
                due, fast, seen = self.due, self.fast(), self.seen_at
            if not self.owns(OPPO.now):
                self.finish(serial)                   # the OPPO was given something else without a release
                return
            if due is not None:
                try:
                    with self.op:
                        self.settle()
                    failing = None
                except (OSError, RuntimeError) as ex:
                    if failing is None:               # the OPPO does not answer (switched off?): logged once, tried
                        failing = time.time()         # again every WATCH[2] s, LOST s at most
                        log("play queue: jump not sent:", repr(ex))
                    elif time.time() - failing >= self.LOST:
                        log("play queue: the jump could not be sent for %d s, given up" % self.LOST)
                        self.finish(serial)
                        return
                with self.cond:
                    if self.due is not None and not abort.is_set():
                        # its file is still being cached (settle said nothing), or the OPPO did not answer
                        self.cond.wait(self.WATCH[0] if failing is None else self.WATCH[2])
                continue
            failing = None
            if seen > (idle or seen):                 # a status poll saw the playlist play after that sample: neither
                idle = None                           # idle nor lost (the watch skips its own look after such a poll)
            if seen > (lost or seen):
                lost = None
            at = time.time()
            if not fast and at - seen < self.WATCH[2]:
                continue
            p, state, disc = None, "PLAY", False
            if fast and at - checked < self.WATCH[2]:
                p = self.playinfo()
            if not p or not isinstance(p.get("cur_idx"), int):
                checked = at
                state, kind, p = OPPO.http_activity()
                if state in ("PLAY", "PAUSE") and kind != "audio":
                    state, disc = None, True          # a disc plays: not the queue's playlist any more
            self.observe(p, at)
            try:
                if state == "PLAY" and self.early(p, at):
                    idle = lost = None
                    continue
            except (OSError, RuntimeError) as ex:     # not sent: the jump after the change is still there
                log("play queue: early jump not sent:", repr(ex))
            if state in ("PLAY", "PAUSE"):
                idle = lost = None
            elif state is None:
                lost = None
                if idle is None:                      # judged once, when the stop is first seen (see ended)
                    natural = not disc and self.ended()
                if natural and self.carry_on():
                    idle = None
                    continue
                idle = idle or at
                if at - idle >= self.IDLE:
                    log("play queue: ended")
                    self.finish(serial)
                    return
            else:
                lost = lost or at
                if at - lost >= self.LOST:
                    log("play queue: no answer from the OPPO for %d s, given up" % self.LOST)
                    self.finish(serial)
                    return

    def ended(self):
        """The player was last seen playing within 3 s of the end of the current track: that it plays nothing now is
        the natural end, not the user's stop. Asked once, by the watch, at the first look that finds nothing playing:
        the time since the last look goes on running while the player is stopped, so asking again later would take a
        STOP on its remote 10 s before the end for the end of the track."""
        with self.cond:
            if self.total_time is None or self.cur_time is None:
                return False
            return self.total_time - self.cur_time - (time.time() - self.seen_at) <= 3

    def carry_on(self):
        """Nothing plays although items were added after the item the OPPO ended on (it was the last one when it started,
        so the OPPO had nothing prepared and stopped): play_index for the next item; if the ended playlist does not
        start again within 3 s, a new playlist from that item. Only at the natural end of the track (the watch asks
        ended() first: stopped earlier is the user's stop). True when the queue goes on."""
        with self.cond:
            i = self.cur + 1
            if self.state != "engaged" or i >= len(self.items) or not self.pending() or self.paused:
                return False
            item = self.items[i]
        self.fetched(item)
        with self.op:
            with self.cond:
                if not self.owns(OPPO.now) or self.cur + 1 != i or self.uid(i) != item["uid"]:
                    return False
            log("play queue: the OPPO stopped before the items added after its last one: going on")
            try:
                self.jump(i)
                if not self.busy(3):
                    self.start(self.items[i:])
            except (OSError, RuntimeError) as ex:
                log("play queue: could not go on:", repr(ex))
                return False
        return True

    # ------------------------------------------------------------------------------- stage B: streams

    def item_for(self, src, pos):
        """The item of track pos of the Tidal source src, from the current item on (else any)."""
        with self.cond:
            items, cur = self.items, max(0, self.cur)
        found = [it for it in items if it["source"] == "tidal" and it["src"] is src and it["pos"] == pos]
        return next((it for it in found if items.index(it) >= cur), found[0] if found else None)

    def playing(self):
        """(item, seconds into it, its length) of what the stream plays, for the engaged queue (a QueueSource of this
        queue) or for the mirror of an album stream (its source); None when unknown."""
        where = STREAMS.where(source=True)
        if not where:
            return None
        src, pos = where[0], where[1]
        where = where[1:]
        with self.cond:
            if isinstance(src, QueueSource) and src.serial == self.serial:
                item = src.item(pos)
            elif self.state == "mirror" and self.streaming and self.adopted and src is self.adopted[0]:
                by_pos = self.adopted[1]
                item = by_pos[pos] if 0 <= pos < len(by_pos) else None
            else:
                item = None
        return (item, where[1], where[2]) if item else None

    def track(self, got=None):
        """The current item follows the stream (stage B): the caching order, the page. True when it is known. got: a
        fresh playing() already asked."""
        got = got or self.playing()
        if not got:
            return False
        item, elapsed, length = got
        with self.cond:
            i = next((k for k, it in enumerate(self.items) if it is item), None)
            if i is None:
                return False
            moved = i != self.cur
            self.cur, self.cur_time, self.total_time = i, int(elapsed), int(round(length))
            self.seen_at = time.time()
            if moved:
                self.cur_at, self.version = time.time(), self.version + 1
                self.cond.notify_all()
        if moved and self.state == "engaged":
            self.ensure_worker()
        return True

    def stream_picture(self, now):
        """(items by stream position, the stream's source) of the album or Tidal queue that plays as one of our streams
        (now), for the queue to adopt; None when it cannot (another kind of source, a track it cannot hold)."""
        with STREAMS.lock:
            session, source = STREAMS.current, STREAMS.source
        if not session or session.source is not source or session.token != now.get("token"):
            return None
        if now.get("kind") == "audio" and isinstance(source, LocalStream):
            album = LIB.album(now.get("album"))
            if not album or album["discs"]:
                return None
            by_pos = [self.local_item(album, e["n"], False, True) for e in source.entries]
            if not all(by_pos):
                return None
        elif now.get("kind") == "tidal" and isinstance(source, TidalStreamSource) and not isinstance(source, QueueTidalView):
            q = source.q
            if q.abort.is_set() or len(q.tracks) > self.MAX_ITEMS:
                return None
            by_pos = [self.tidal_item(q, p, False) if q.state[p] != "refused" else None for p in range(len(q.tracks))]
        else:
            return None
        return (by_pos, source) if any(by_pos) and len(by_pos) <= self.MAX_ITEMS else None

    def mirror_stream(self, now):
        """The read-only picture of the album stream now describes (stage B), built once per stream source and followed
        by track(). True when the queue has it; False: not adoptable."""
        token = now.get("token")
        with self.looking:
            with self.cond:
                if self.state == "mirror" and self.streaming and self.adopted and STREAMS.source is self.adopted[0]:
                    return True
                if self.state == "engaged" or self.unadoptable == token:
                    return False
            built = self.stream_picture(now)
            with self.cond:
                if self.state == "engaged" or (OPPO.now or {}).get("token") != token:
                    return False
                if not built:
                    self.unadoptable = token
                    return False
                self.wipe()
                by_pos, source = built
                self.state, self.streaming, self.cur = "mirror", True, 0
                self.items, self.adopted = [it for it in by_pos if it], (source, by_pos)
                self.version += 1
        self.track()
        return True

    def engage_stream(self):
        """The mirror of an album stream becomes the queue (op held). Nothing is sent to the OPPO: the album's streams go
        on, now read through a snapshot of the queue with the album's own positions (its Tidal source, caching and
        files are the queue's from here), so that what comes after them follows the queue's list."""
        now = OPPO.now
        with self.cond:
            ok = self.state == "mirror" and self.streaming and bool(self.adopted) and bool(now) and now.get("mode") == "stream"
            items, adopted, serial = self.items, self.adopted, self.serial
        if not ok:
            raise QueueError("queue_unsupported_now", 409)
        source, by_pos = adopted
        snapshot = QueueSource(self, by_pos, serial)
        with STREAMS.lock:
            session = STREAMS.current
            if STREAMS.source is not source or not session or OPPO.now is not now:
                raise QueueError("queue_unsupported_now", 409)     # replaced meanwhile
            for other in list(STREAMS.sessions.values()):
                with other.cond:
                    if other.source is source:
                        other.source = snapshot
                        other.epoch += 1
            STREAMS.source, token = snapshot, session.token
        with self.cond:
            self.adopted, self.state = None, "engaged"
            self.sources = {self.source_key(it["src"]): it["src"] for it in items if it["source"] == "tidal"}
            cur = items[self.cur] if 0 <= self.cur < len(items) else None
            self.history = cur["ids"]["album"] if cur and cur["source"] == "local" else None
            self.version += 1
        OPPO.now = {"kind": "queue", "mode": "stream", "qid": serial, "token": token, "album": None, "disc": None,
                    "startTrack": 1, "at": now.get("at") or time.time()}
        OPPO.status_at = 0
        log("play queue: took over the stream playing (%d items, on item %d)" % (len(items), self.cur + 1))
        self.spawn()

    def stream_start(self, items):
        """Nothing plays: the queue's items as streams from the first one (op held), started like an album stream (the
        first Tidal item cached while the OPPO stops what plays)."""
        OPPO.play_requested = time.time()
        if TIDAL_PLAYER:
            TIDAL_PLAYER.stop()                   # a Tidal queue that ended goes on caching: the download lock is ours
        with self.cond:
            self.abort.set()
            self.abort = threading.Event()
            self.wipe()
            self.state, self.streaming, self.launching = "engaged", True, True
            self.items, self.cur, self.version = items, 0, self.version + 1
            serial = self.serial
        first = items[0]

        def ready():                              # a Tidal first item: its file there before the stream is sent
            if not TIDAL_PLAYER.ensure(first["src"], first["pos"], first["src"].info.get(first["pos"])):
                log("play queue: the first item cannot be played: the stream starts after it")
        try:
            session = STREAMS.start(QueueSource(self, items, serial), 0,
                                    ready=ready if first["source"] == "tidal" else None)
            with self.cond:
                if self.serial != serial:
                    raise RuntimeError("not_started")       # stopped meanwhile
                self.launching = False
        except BaseException:
            self.finish(serial)
            raise
        OPPO.now = {"kind": "queue", "mode": "stream", "qid": serial, "token": session.token, "album": None, "disc": None,
                    "startTrack": 1, "at": time.time()}
        OPPO.status_at = 0
        log("play queue: started as streams, %d items" % len(items))
        self.spawn()
        self.track()

    def stream_watch(self, abort, serial):
        """The watch thread of a stream engagement: follows the current item every WATCH[2] s (StreamPlayer sends the
        streams and tells the end: QueueSource.stopped)."""
        while True:
            with self.cond:
                self.cond.wait(self.WATCH[2])
                if abort.is_set() or self.serial != serial:
                    return
            if not self.owns(OPPO.now):
                self.finish(serial)                   # the OPPO was given something else without a release
                return
            try:
                self.track()
            except Exception as ex:
                log("play queue: cannot follow the stream:", repr(ex)[:200])

    def stream_stopped(self, serial):
        """A stream of this queue ended for good (the end of the list, a stop): the queue is over."""
        with self.cond:
            mine = self.serial == serial and self.state == "engaged" and not self.launching
        if mine:
            log("play queue: ended")
            self.finish(serial)

    def stream_after(self, src, session):
        """Where the stream after session starts (QueueSource.after): the item after its last one in the list as it is
        now (a change since it was built goes in), or the rest of a track cut in parts. None at the end of the list."""
        with session.cond:
            src, (pos, offset), final = session.source, session.follow, session.positions[-1]
        with self.cond:
            if self.state != "engaged" or not isinstance(src, QueueSource) or self.serial != src.serial:
                return None
            items = self.items
            if offset:
                item = src.item(pos)
                k = next((j for j, it in enumerate(items) if it is item), None)
                return (QueueSource(self, items, self.serial), k, offset) if k is not None else None
            last = src.item(final)
            k = next((j for j, it in enumerate(items) if it is last), self.cur)
            return (QueueSource(self, items, self.serial), k + 1, 0) if k + 1 < len(items) else None

    def restream(self):
        """After a change of the list (stage B), the stream playing follows it without a stop where it can (Session):
        - the items after the current one that it holds are still next in the list: it goes on, and the items added
          after them join it when they are of its format and no reader has gone where they would go (extend);
        - otherwise it ends with the current item (cut) and the next items of its format join it the same way; when a
          reader had already gone past the current item (the renderer holds the old next track), the next stream is
          sent EARLY_CUT s before the end of the current item instead (StreamPlayer.watch), so that none of it is heard.
        What does not join it comes in the next stream, from the list as it is then (stream_after)."""
        got = STREAMS.where(source=True)
        with STREAMS.lock:
            session = STREAMS.current
        if not got or not session:
            return
        src, pos = got[0], got[1]
        if not isinstance(src, QueueSource) or src.serial != self.serial:
            return
        item = src.item(pos)
        with self.cond:
            items = list(self.items)
        k = next((j for j, it in enumerate(items) if it is item), None)
        if k is None:
            return
        snapshot = QueueSource(self, items, self.serial)
        with session.cond:
            if session.source is not src or pos not in session.positions:
                return                                # changed meanwhile: the next change looks again
            i = session.positions.index(pos)
            held = [src.item(p) for p in session.positions[i + 1:]]
            kept = [src.item(p) for p in session.positions[:i + 1]]
            dsd, rate, channels, bits = session.GRAIN == 8, session.rate, session.channels, session.bits
        same = all(a is b for a, b in zip(held, items[k + 1:])) and len(items) - k - 1 >= len(held)
        # entries of the stream's format that could follow (no request: a Tidal track not known yet comes as a late
        # entry, checked once its manifest is there)
        like, extra = {"rate": rate, "bits": bits, "channels": channels}, []
        for j in range(k + 1 + (len(held) if same else 0), len(items)):
            e = snapshot.entry(j, like=like)
            if not e:
                continue                              # refused: left out, as build does
            if e.get("exact") is False or bool(e.get("dsd")) != dsd or int(e["rate"]) != rate \
                    or int(e.get("channels") or 2) != channels or (e.get("bits") or 16) > bits:
                break
            extra.append(dict(e, pos=j, offset=0, total=int(e["samples"])))
        with session.cond:
            if session.source is not src or session.positions[i:i + 1] != [pos]:
                return
            if not same:
                gone = session.reach > i              # a reader started an entry after the current one
                session.cut(i + 1)
                if gone:
                    session.edited = time.time()
                    log("play queue: the list changed after the current item: the stream ends with it")
                    return
            # the entries kept, at their places in the new list, then what joins them
            positions = []
            for it in kept + (held if same else []):
                j = next((x for x, y in enumerate(items) if y is it), None)
                if j is None:
                    return                            # never: the items up to the current one stay
                positions.append(j)
            content, join = session.starts[-1], []
            for e in extra:
                n = int(e["samples"]) // session.GRAIN * session.GRAIN
                if content + n > session.declared:
                    break
                content, join = content + n, join + [e]
            if session.reach > len(session.positions) - 1 or \
                    (session.silence_from is not None and session.silence_from < content):
                join = []                             # a reader went past the real end already: the next stream
            session.remap(snapshot, positions)
            if join:
                session.extend(join)
        if join:
            log("play queue: %d item(s) join the stream playing" % len(join))
        elif not same:
            log("play queue: the list changed after the current item: the stream ends with it")

    def stream_jump(self, i):
        """Item i now (op held): a seek when it is in the stream playing (its start known: exact lengths), else a new
        stream from it, from the list as it is now."""
        with self.cond:
            item, serial = self.items[i], self.serial
        if item["source"] == "tidal":
            self.want(item)
        with STREAMS.lock:
            session, generation = STREAMS.current, STREAMS.generation

        def place():
            """Its entry in the stream playing (under the session's cond), None when it is not there."""
            src = session.source
            if not isinstance(src, QueueSource) or src.serial != serial:
                return None
            return next((k for k, p in enumerate(session.positions) if src.item(p) is item and not session.offsets[k]), None)
        if session:
            with session.cond:
                k = place()
            if k is not None and session.exact_upto(k, 20):
                with session.cond:
                    k = place()
                    start = session.start_of(k) if k is not None and k < session.resolved else None
                if start is not None:
                    STREAMS.seek(start)
                    with STREAMS.lock:
                        STREAMS.sought = (session, k)
                    self.moved_to(i)
                    return
        with self.cond:
            items = self.items
        if not STREAMS.switch(QueueSource(self, items, serial), i, generation):
            raise QueueError("queue_sync_failed", 502)
        self.moved_to(i)

    def moved_to(self, i):
        with self.cond:
            self.cur, self.cur_at, self.cur_time, self.total_time = i, time.time(), 0, None
            self.version += 1
            self.cond.notify_all()
        self.ensure_worker()

    def stream_key(self, name):
        """next / prev while the queue plays as streams (Oppo.key): the item after or before the current one of the
        list (prev on the first item: that item again). False: nothing after it (next on the last item)."""
        with self.op:
            if not self.owns(OPPO.now):
                return False
            self.track()
            with self.cond:
                cur, count = self.cur, len(self.items)
            target = cur + 1 if name == "next" else max(0, cur - 1)
            if not 0 <= target < count:
                return False
            self.stream_jump(target)
            return True

    def stream_status(self, st):
        """Oppo.get_status while the queue plays as streams: track x/y, title, signal and times of the current item,
        in the terms of the album or Tidal queue it comes from."""
        got = self.playing()
        if got:
            item, elapsed, length = got
            self.track(got)
        else:                                     # no position for a moment (a stream sent, a seek): the current item
            with self.cond:
                item = self.items[self.cur] if 0 <= self.cur < len(self.items) else None
                elapsed, length = self.cur_time, self.total_time
        st["track"] = st["tracks"] = st["elapsed"] = st["remaining"] = None     # never the renderer's own numbers
        if not item:
            return
        if elapsed is not None:
            st["elapsed"] = int(elapsed)
            st["remaining"] = max(0, int(round(length - elapsed))) if length else None
        if item["source"] == "local":
            album = LIB.album(item["ids"]["album"])
            with self.cond:
                first = self.history != item["ids"]["album"]
                if first:
                    self.history = item["ids"]["album"]
            if first:
                remember_played(item["ids"]["album"])
            if album:
                st["track"], st["tracks"] = item["ids"]["track"], len(album["tracks"])
            st["signal"], st["title"] = file_signal(item["path"]), item["title"]
            return
        src, pos = item["src"], item["pos"]
        fmt = src.fmt.get(pos)
        st["track"], st["tracks"], st["title"] = pos + 1, len(src.tracks), src.tracks[pos]["title"]
        st["signal"] = "FLAC %d/%s · Tidal" % (fmt["bits"], "%g" % (fmt["rate"] / 1000)) if fmt else "Tidal"

    # ------------------------------------------------------------------------------------ Tidal caching

    def ensure_worker(self):
        """The queue's caching thread, started again when it had ended (everything cached, failures) and a Tidal item
        is wanted."""
        with self.cond:
            if self.state != "engaged" or (self.worker and self.worker.is_alive()) or self.wanted() is None:
                return
            self.worker = threading.Thread(target=self.cache, args=(self.abort,), daemon=True)
            self.worker.start()

    def wanted(self):
        """The next Tidal item to cache (cond held): (item, seconds until it is time), None when there is none. An item
        asked for (a jump that is due, /api/queue/play) first, then the first one not cached from the current item on
        (never cached, or deleted by trim and ahead again since the player went back); the current and next items at
        once, the others once they are less than TidalPlayer.AHEAD s of music (of all the items in between, local ones
        too) ahead of the player."""
        if self.priority:
            it = next((x for x in self.items if x["uid"] == self.priority), None)
            if it and it["source"] == "tidal" and it["src"].state[it["pos"]] is None:
                return it, 0
            self.priority = None
        ahead = self.cur_at - time.time()
        for j in range(max(0, self.cur), len(self.items)):
            it = self.items[j]
            if it["source"] == "tidal" and it["src"].state[it["pos"]] in (None, "trimmed"):
                return it, (0 if j <= self.cur + 1 else ahead - TidalPlayer.AHEAD)
            ahead += self.seconds(it)
        return None

    def cache(self, abort):
        """The queue's caching thread: the Tidal items one at a time, until nothing is wanted, a stop or 3 failed tracks."""
        failures = 0
        try:
            while not abort.is_set():
                with self.cond:
                    pick = None if abort.is_set() else self.wanted()
                    if pick is None:
                        if self.worker is threading.current_thread():
                            self.worker = None
                        return
                    item, early = pick
                    if early > 0:                     # far enough ahead: wait for the player (any change wakes it)
                        self.cond.wait(min(early, 30))
                        continue
                if self.cache_one(item):
                    failures = 0
                elif item["src"].state[item["pos"]] == "failed":
                    failures += 1
                    if failures >= 3:
                        log("play queue: caching stopped after 3 failed tracks")
                        break
        except RuntimeError as ex:
            if str(ex) != "aborted":
                log("play queue: caching stopped:", ex)
        except Exception as ex:
            log("play queue: caching stopped:", repr(ex)[:200])
        finally:
            with self.cond:
                if self.worker is threading.current_thread():
                    self.worker = None

    def cache_one(self, item):
        """Caches a Tidal item (TidalPlayer.ensure: download, cache index, the silence of a refused or failed track,
        eviction of other folders); True when its file is there. A track the user added that Tidal only gives above
        96 kHz is not downloaded: it gets the silence too (stage B will play it). RuntimeError: stopped, Tidal paused."""
        src, pos, info = item["src"], item["pos"], None
        t = src.tracks[pos]
        if not (TIDAL_CACHE.has(src.folder, src.files[pos], t["id"]) and flac_streaminfo(src.path(pos))):
            info = src.info.get(pos)
            try:
                info = src.info[pos] = info or TIDAL_PLAYER.fetcher.stream(t["id"])
            except ValueError as ex:
                src.set(pos, "refused", reason=str(ex))
                TIDAL_PLAYER.placeholder(src, pos)
                return False
            except RuntimeError:
                raise                                 # paused, logged out: the caching stops
            except Exception as ex:                   # the network: as a failed download
                src.set(pos, "failed", reason=type(ex).__name__)
                TIDAL_PLAYER.placeholder(src, pos)
                return False
            if item["added"] and info["rate"] > NATIVE_MAX_RATE and src.mode == "native":
                log("play queue: %s is above 96 kHz on Tidal: left out (a short silence)" % src.files[pos])
                src.set(pos, "refused", reason="unsupported_rate")
                TIDAL_PLAYER.placeholder(src, pos)
                return False
            self.trim(item)
        return TIDAL_PLAYER.ensure(src, pos, info)

    def trim(self, item):
        """Before a track is cached: the queue's own folders stay under the cache cap (TidalCache.evict never deletes
        them): files of items played before the one before the current one are deleted, the oldest first, never a file
        an item still to come uses. Logged once when even that is not enough."""
        with self.cond:
            items, cur = self.items, self.cur
        tidal = [it for it in items if it["source"] == "tidal"]
        used = sum(tree_size(d) for d in {it["src"].dir for it in tidal})
        done = [it for it in tidal if it["src"].state[it["pos"]] == "cached"]
        seconds = sum(self.seconds(it) for it in done)
        need = self.seconds(item) * (used / seconds if done and seconds and used else 1e6)       # bytes per second so far
        if used + need <= TIDAL_CACHE.cap:
            return
        later = {it["path"] for it in items[max(0, cur - 1):] if it["source"] == "tidal"}
        freed = 0
        for it in items[:max(0, cur - 1)]:
            if used + need <= TIDAL_CACHE.cap:
                break
            if it["source"] != "tidal" or it["src"].state[it["pos"]] != "cached" or it["path"] in later:
                continue
            try:
                size = os.path.getsize(it["path"])
                os.remove(it["path"])
            except OSError:
                continue
            used, freed = used - size, freed + 1
            it["src"].set(it["pos"], "trimmed")
            TIDAL_CACHE.forget(it["src"].folder, it["src"].files[it["pos"]])
        if freed:
            log("Tidal cache: %d played track(s) of the play queue deleted to stay under %d GB" % (freed, TIDAL_CACHE.cap // 10 ** 9))
        if used + need > TIDAL_CACHE.cap and not self.over_cap:
            self.over_cap = True
            log("Tidal cache: the play queue alone needs more than %d GB: the cap is passed" % (TIDAL_CACHE.cap // 10 ** 9))

    # --------------------------------------------------------------------------------- status and view

    def notice(self, now):
        """What plays changed (another playlist, a stream, a disc, nothing): the version moves, since the answer of
        GET /api/queue does, and the mirror of a playlist that is gone is dropped."""
        what = (now.get("playlistId") or now.get("token") or now.get("at")) if now else None
        with self.cond:
            if what == self.what:
                return
            self.what, self.version = what, self.version + 1
            if self.state == "mirror" and self.streaming:
                if not now or now.get("mode") != "stream" or not self.adopted or STREAMS.source is not self.adopted[0]:
                    self.wipe()
            elif self.state == "mirror" and (not now or now.get("playlistId") != self.playlist_id):
                self.wipe()

    def status(self, st, now, p=None):
        """Oppo.get_status while the queue plays: track x/y, title, signal and times of the current item, in the terms
        of the album or Tidal queue it comes from (see present), so the page shows it as it shows that album. While the
        file playing is not the current item's (the lead-in, a jump on its way): 0 s."""
        if not self.owns(now):
            return
        if self.streaming:
            return self.stream_status(st)
        at = time.time()
        p = p or self.playinfo() or {}
        self.observe(p, at)
        idx = p.get("cur_idx")
        with self.cond:
            item = self.items[self.cur] if 0 <= self.cur < len(self.items) else None
            stale = self.due is not None or not isinstance(idx, int) or idx <= self.lead or idx - 1 - self.lead != self.cur
            first = bool(item) and item["source"] == "local" and self.history != item["ids"]["album"]
            if first:
                self.history = item["ids"]["album"]
        st["track"] = st["tracks"] = None             # #QTK counts in the OPPO's playlist: not the album's numbering
        if not item:
            return
        if first:
            remember_played(item["ids"]["album"])     # as /api/play does when an album starts
        if item["source"] == "local":                 # the existing code, as for an album whose playlist holds this track
            OPPO.audio_status(st, {"kind": "audio", "album": item["ids"]["album"], "order": [item["ids"]["track"]], "lead": 1},
                              dict(p, cur_idx=1 if stale else 2))
            return
        cur, total = (0, None) if stale else (p.get("cur_time"), p.get("total_time"))
        if isinstance(cur, int):
            st["elapsed"] = cur
            st["remaining"] = max(0, total - cur) if isinstance(total, int) and total else None
        src, pos = item["src"], item["pos"]
        fmt = src.fmt.get(pos)
        st["track"], st["tracks"], st["title"] = pos + 1, len(src.tracks), src.tracks[pos]["title"]
        st["signal"] = "FLAC %d/%s · Tidal" % (fmt["bits"], "%g" % (fmt["rate"] / 1000)) if fmt else "Tidal"

    def present(self, now):
        """status["now"]: while the queue plays, the current item in a shape the page already shows, the one a plain
        play of its album or Tidal queue has ({kind: "audio", album…} or TidalPlayer.now: kind "tidal", queue, qid of
        the source), plus queueVersion, queueId and uid. Any other now: a copy with queueVersion. OPPO.now itself is
        not changed."""
        self.notice(now)
        if not now:
            return None
        with self.cond:
            version = self.version
            item = self.items[self.cur] if self.owns(now) and 0 <= self.cur < len(self.items) else None
        if not item:
            return dict(now, queueVersion=version)
        extra = {"playlistId": now.get("playlistId"), "lead": now.get("lead"), "at": now.get("at"), "queueVersion": version,
                 "queueId": now.get("qid"), "uid": item["uid"], "token": now.get("token")}
        if item["source"] == "local":
            return dict({"album": item["ids"]["album"], "disc": None, "kind": "audio",
                         "mode": "stream" if self.streaming else "native", "startTrack": item["ids"]["track"]}, **extra)
        src, pos = item["src"], item["pos"]
        shown = getattr(src, "shown", None)
        if shown is None:
            shown = src.shown = TIDAL_PLAYER.now(src, pos)       # built once per source: the page compares its queue
        return dict(shown, index=pos, startTrack=pos + 1, **extra)

    def glance(self, now):
        """mode of GET /api/queue; builds the mirror of a native playlist that plays (never engages)."""
        if self.state == "engaged":
            return "queue"
        if now and now.get("kind") in ("audio", "tidal") and now.get("mode") == "native" and now.get("playlistId"):
            if not self.mirror(now):
                return "unsupported"
            if time.time() - self.seen_at > 2:
                self.observe(self.playinfo())
            return "mirror"
        if now and now.get("kind") in ("audio", "tidal") and now.get("mode") == "stream" and STREAM_ALL:
            if not self.mirror_stream(now):
                return "unsupported"
            if time.time() - self.seen_at > 2:
                self.track()
            return "mirror"
        if now:
            return "unsupported"                      # a stream, a disc image
        st = OPPO.status or {}
        return "unsupported" if time.time() - OPPO.status_at < 5 and st.get("state") in Oppo.BUSY else "idle"

    def view(self, start=None, limit=None):
        """GET /api/queue?from=&limit=: {version, index, count, remaining (s), from, mode, items}. Without from, the
        page starts at the current item (the items already played stay in the list: from=0)."""
        if any(v is not None and not v.isdigit() for v in (start, limit)):
            raise ValueError("bad_request")
        now = OPPO.now
        self.notice(now)
        mode = self.glance(now)
        with self.cond:
            items, cur, version = self.items, self.cur, self.version
            item = items[cur] if 0 <= cur < len(items) else None
            left = 0
            if item:
                left = self.total_time - (self.cur_time or 0) if self.total_time else (item.get("duration") or 0) - (self.cur_time or 0)
            remaining = int(max(0, left) + sum(it.get("duration") or 0 for it in items[cur + 1:])) if item else 0
        first = max(0, cur) if start is None else int(start)
        return {"version": version, "index": cur, "count": len(items), "remaining": remaining, "from": first, "mode": mode,
                "items": [self.json_item(it) for it in items[first:first + (min(200, int(limit)) if limit is not None else 100)]]}


def queue_prepare():
    """At start: the play queue is not kept across a restart. What the OPPO still plays of it goes on, shown like a
    playback started on the player; its Tidal tracks not cached yet are never written (the OPPO stops there)."""
    now = OPPO.now
    if now and now.get("kind") == "queue":
        log("play queue: not kept across the restart (what the OPPO plays of it goes on)")
        OPPO.now = None


QUEUE = PlayQueue()


STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
          "/icon.png": ("icon.png", "image/png")}


class Handler(BaseHTTPRequestHandler):
    server_version = "OppoMusic/" + VERSION

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        try:
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the page was closed or reloaded meanwhile

    def send_file(self, path, ctype, cache, sandbox=False):
        """sandbox: a picture from elsewhere (a station's logo), which may be an SVG drawing: nothing in it runs."""
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return self.send_json({"error": "not_found"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        if sandbox:
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; sandbox")
            self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_disc(self, url_path, body=True):
        """Disc image of an album, byte for byte with Range requests, for the OPPO's DLNA renderer:
        /dlna/<album id>/<disc>/<name>.iso. HTTP/1.0, one request per connection, like the server the mod was tested with."""
        parts = url_path.split("/")
        album = LIB.album(parts[2]) if len(parts) >= 5 else None
        try:
            disc = int(parts[3]) if album else -1
        except ValueError:
            disc = -1
        if not album or not (0 <= disc < len(album["discs"])):
            return self.send_json({"error": "not_found"}, 404)
        path = os.path.join(MUSIC_ROOT, album["dir"], album["discs"][disc]["file"])
        try:
            size = os.path.getsize(path)
        except OSError:
            return self.send_json({"error": "not_found"}, 404)
        DLNA_HITS[url_path] = DLNA_HITS.get(url_path, 0) + 1
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):
            a, b = m.groups()
            start, end = (max(0, size - int(b)), size - 1) if a == "" else (int(a), min(int(b), size - 1) if b else size - 1)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        else:
            start, end = 0, size - 1
            self.send_response(200)
        self.send_header("Content-Type", "video/iso")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        if not body:
            return
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass   # the player closed the connection (seeking)

    def send_range(self, size, ctype, write, body=True, headers=()):
        """An answer of size bytes with Range support (HTTP/1.0, one request per connection); write(start, end) sends
        bytes start..end."""
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):
            a, b = m.groups()
            start, end = (max(0, size - int(b)), size - 1) if a == "" else (int(a), min(int(b), size - 1) if b else size - 1)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        else:
            start, end = 0, size - 1
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if body and end >= start:
            try:
                write(start, end)
            except (BrokenPipeError, ConnectionResetError):
                pass   # the player closed the connection (seeking, stopped)

    def send_stream(self, url_path, body=True):
        """/stream/<token>.wav (PCM, StreamSession) or .dsf (DSD, DsdSession): a continuous stream for the OPPO's DLNA
        renderer."""
        m = re.match(r"^/stream/([0-9a-f]{32})\.(wav|dsf)$", url_path)
        session = STREAMS.session(m.group(1)) if m else None
        if not session or session.EXT != m.group(2):
            return self.send_json({"error": "not_found"}, 404)
        # The first requests of each stream are logged (what the renderer asks while it starts, how fast it gets it).
        session.requests += 1
        trace, t0, sent, first = session.requests <= 4, time.time(), [0], [None]

        def write(data):
            if first[0] is None:
                first[0] = time.time()
            sent[0] += len(data)
            self.wfile.write(data)
            session.served += len(data)
            session.served_at = time.time()
        if trace:
            log("stream %s: %s %s, %.1f s after it was sent" % (session.token[:6], self.command, self.headers.get("Range") or "-",
                                                               t0 - (session.loaded or t0)))
        self.send_range(session.size, session.MIME, lambda a, b: session.read(a, b, write), body, (
            ("contentFeatures.dlna.org", "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000"),
            ("transferMode.dlna.org", "Streaming")))
        if trace:
            log("stream %s: %s done: %.1f MB in %.1f s (first data after %.2f s)" % (
                session.token[:6], self.headers.get("Range") or "-", sent[0] / 1e6, time.time() - t0,
                (first[0] or time.time()) - t0))

    def send_silence(self, url_path, body=True):
        """/silence/<rate>-<bits>-<channels>.flac: the lead-in of the OPPO playlists (Silence)."""
        path = Silence.path(url_path[len("/silence/"):])
        try:
            with open(path or "", "rb") as f:
                data = f.read()
        except OSError:
            return self.send_json({"error": "not_found"}, 404)
        self.send_range(len(data), "audio/flac", lambda a, b: self.wfile.write(data[a:b + 1]), body)

    def send_image(self, path, cache):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except (OSError, TypeError):
            return self.send_json({"error": "not_found"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", image_type(data) or "image/jpeg")
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(data)))
        try:
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def tidal_get(self, url, q):
        """GET /api/tidal/… (account status, catalog, image proxy) and /api/cover/t<album id> (a Tidal album's
        cover, for the Android notification and the Remote 3 driver). Nothing of Tidal runs when it is off."""
        if not TIDAL_ENABLED:
            if url.path == "/api/tidal/status":
                return self.send_json({"enabled": False, "connected": False, "error": "tidal_disabled"})
            return self.send_json({"error": "tidal_disabled"}, 403)
        parts = url.path.split("/")             # "", "api", "tidal", what, id

        def arg(name, default=""):
            return (q.get(name) or [default])[0]

        def number(name, default):
            value = arg(name, str(default))
            if not value.isdigit():
                raise ValueError("bad_request")
            return int(value)
        try:
            if parts[2] == "cover":             # /api/cover/t<album id>?s=300|600
                path = TIDAL_CATALOG.album_cover_file(parts[3][1:], "640" if arg("s") == "600" else "320")
                return self.send_image(path, "public, max-age=604800")
            what, ident = parts[3], (parts[4] if len(parts) > 4 else "")
            if what == "cover" and ident:
                path = TIDAL_CATALOG.cover_file(ident, arg("s", "320"))
                return self.send_image(path, "public, max-age=86400" if ident.startswith("m") else "public, max-age=2592000")
            if what == "status":
                return self.send_json(TIDAL.status())
            if what == "queue":
                return self.send_json(TIDAL_PLAYER.view())
            if what == "home":
                return self.send_json(TIDAL_CATALOG.home())
            if what == "favorites":
                return self.send_json(TIDAL_CATALOG.favorites(arg("kind", "albums"), number("offset", 0), number("limit", 50)))
            if what in ("album", "artist", "playlist", "mix", "track") and ident:
                return self.send_json(getattr(TIDAL_CATALOG, what)(ident))
            if what == "search":
                return self.send_json(TIDAL_CATALOG.search(arg("q")))
        except Exception as ex:
            code, status = TIDAL.error(ex)
            return self.send_json({"error": code}, status)
        return self.send_json({"error": "not_found"}, 404)

    def tidal_post(self, url, body):
        """POST /api/tidal/login/start, /login/finish {url}, /logout, /favorite {kind, id, on}, /play {kind, id | ids,
        start}."""
        if not TIDAL_ENABLED:
            return self.send_json({"error": "tidal_disabled"}, 403)
        if url.path == "/api/tidal/play":
            return self.tidal_play(body)
        try:
            if url.path == "/api/tidal/login/start":
                return self.send_json(TIDAL.login_start())
            if url.path == "/api/tidal/login/finish":
                return self.send_json(TIDAL.login_finish(body.get("url")))
            if url.path == "/api/tidal/logout":
                return self.send_json(TIDAL.logout())
            if url.path == "/api/tidal/favorite":
                return self.send_json(TIDAL_CATALOG.favorite(str(body.get("kind") or ""), str(body.get("id") or ""),
                                                             bool(body.get("on"))))
        except Exception as ex:
            code, status = TIDAL.error(ex)
            return self.send_json({"error": code}, status)
        return self.send_json({"error": "not_found"}, 404)

    def tidal_play(self, body):
        """POST /api/tidal/play {kind: album|playlist|mix|track|tracks|track_radio, id | ids, start}."""
        kind, ident, ids = str(body.get("kind") or ""), str(body.get("id") or ""), body.get("ids")
        log("play: Tidal", kind, ident or "%d tracks" % len(ids if isinstance(ids, list) else []), "| start", body.get("start"))
        OPPO.play_requested = time.time()
        started = time.time()
        try:
            if pi_active():
                result = PI.play_tidal(kind, ident, ids, body.get("start") or 0, shuffle=bool(body.get("shuffle")),
                                       start_id=str(body.get("startId") or "") or None)
                log("play: started on the Pi in %.1f s" % (time.time() - started))
                return self.send_json(result)
            result = TIDAL_PLAYER.play(kind, ident, ids, body.get("start") or 0, shuffle=bool(body.get("shuffle")),
                                       start_id=str(body.get("startId") or "") or None)
        except MpdError as ex:
            log("Pi error:", ex)
            return self.send_json({"error": "pi_unreachable"}, 502)
        except OSError as ex:
            log("OPPO error:", repr(ex))
            return self.send_json({"error": "oppo_unreachable"}, 502)
        except Exception as ex:
            if isinstance(ex, RuntimeError) and not str(ex).startswith("tidal_"):
                log("request failed: /api/tidal/play ->", repr(ex))
                return self.send_json({"error": str(ex)}, 502)
            code, status = TIDAL.error(ex)
            log("request failed: /api/tidal/play ->", code)
            return self.send_json({"error": code}, status)
        log("play: started in %.1f s" % (time.time() - started))
        return self.send_json(result)

    def radio_get(self, url, q):
        """GET /api/radio/home?country=, /search?q=&hq=1, /tag/<tag>?hq=1, /favorites, /logo/<id>."""
        name = url.path[len("/api/radio/"):]
        hq = (q.get("hq") or ["0"])[0] == "1"
        try:
            cc = (q.get("country") or [""])[0].upper()
            cc = cc if re.match(r"^[A-Z]{2}$", cc) else ""
            lang = "fr" if (q.get("lang") or ["fr"])[0] == "fr" else "en"
            if name == "home":
                return self.send_json(RADIO.home(cc, lang))
            if name.startswith("genre/"):
                g = RADIO.genre(name[6:], cc, lang)
                return self.send_json(g) if g else self.send_json({"error": "not_found"}, 404)
            if name == "countries":
                return self.send_json({"countries": RADIO.countries()})
            if name == "explore":
                return self.send_json({"stations": RADIO.explore(cc, (q.get("genre") or [""])[0], (q.get("quality") or [""])[0],
                                                                 (q.get("q") or [""])[0])})
            if name == "search":
                return self.send_json({"stations": RADIO.search((q.get("q") or [""])[0], hq)})
            if name.startswith("tag/"):
                return self.send_json({"tag": urllib.parse.unquote(name[4:]), "stations": RADIO.tag(urllib.parse.unquote(name[4:]), hq)})
            if name == "favorites":
                return self.send_json({"stations": [RADIO.view(s) for s in RADIO.favorites]})
            if name.startswith("station/"):
                st = RADIO.station_info(urllib.parse.unquote(name[8:]))
                return self.send_json(st) if st else self.send_json({"error": "not_found"}, 404)
            if name.startswith("logo/"):
                path, ctype = RADIO.logo(name[5:])
                if not path:
                    return self.send_json({"error": "not_found"}, 404)
                return self.send_file(path, ctype, "public, max-age=604800", sandbox=True)
        except RuntimeError as ex:
            log("radio:", ex)
            return self.send_json({"error": "radio_unavailable"}, 502)
        return self.send_json({"error": "not_found"}, 404)

    def radio_post(self, url, body):
        """POST /api/radio/play {id}, /favorite {id, on}, /custom {name, url} (a station added by its address), /edit {id,
        name, url} and /delete {id} (one added by its address), /image {id, data | address | remove} (its own picture), /order {ids}
        (the favourites' order)."""
        name = url.path[len("/api/radio/"):]
        try:
            if name == "play":
                if not pi_active():
                    return self.send_json({"error": "radio_needs_pi"}, 409)
                st = RADIO.get(body.get("id"))
                if not st:
                    return self.send_json({"error": "not_found"}, 404)
                log("play: radio", st["name"])
                return self.send_json(PI.play_radio(st))
            if name == "favorite":
                return self.send_json({"ok": True, "stations": RADIO.set_favorite(body.get("id"), bool(body.get("on", True)))})
            if name == "custom":
                return self.send_json({"ok": True, "station": RADIO.add_custom(body.get("name"), body.get("url"))})
            if name == "edit":
                return self.send_json({"ok": True, "station": RADIO.edit_custom(str(body.get("id") or ""), body.get("name"), body.get("url"))})
            if name == "delete":
                return self.send_json({"ok": True, "stations": RADIO.delete_custom(str(body.get("id") or ""))})
            if name == "order":
                if not isinstance(body.get("ids"), list):
                    raise ValueError("bad_request")
                return self.send_json({"ok": True, "stations": RADIO.set_order(body["ids"])})
            if name == "image":
                return self.send_json({"ok": True, "station": RADIO.set_image(str(body.get("id") or ""), body.get("data"), body.get("address"),
                                                                              bool(body.get("remove")))})
        except MpdError as ex:
            log("Pi error:", ex)
            return self.send_json({"error": "pi_unreachable"}, 502)
        except ValueError as ex:
            return self.send_json({"error": str(ex)}, 400)
        except RuntimeError as ex:
            log("radio:", ex)
            return self.send_json({"error": "radio_unavailable" if str(ex).startswith("radio_") else str(ex)}, 502)
        return self.send_json({"error": "not_found"}, 404)

    def queue_post(self, url, body):
        """POST /api/queue/add {where: next|end, tidal: {kind, id | ids} | local: {album, track?}}, /move {uid, to},
        /remove {uid}, /clear, /play {uid}: {ok, version, index, count}. 409 queue_unsupported_item (stage A: FLAC files
        up to 96 kHz only), queue_unsupported_now (a stream or a disc plays), queue_item_playing."""
        name = url.path[len("/api/queue/"):]
        if name not in ("add", "move", "remove", "clear", "play"):
            return self.send_json({"error": "not_found"}, 404)
        if not isinstance(body, dict):
            return self.send_json({"error": "bad_request"}, 400)
        log("queue:", name, json.dumps(body, ensure_ascii=False)[:200])
        try:
            if pi_active():
                return self.send_json(getattr(PI, "play_uid" if name == "play" else name)(body))
            return self.send_json(getattr(QUEUE, name)(body))
        except QueueError as ex:
            return self.send_json({"error": ex.code}, ex.status)
        except MpdError as ex:
            log("Pi error:", ex)
            return self.send_json({"error": "pi_unreachable"}, 502)
        except OSError as ex:
            log("OPPO error:", repr(ex))
            return self.send_json({"error": "oppo_unreachable"}, 502)
        except Exception as ex:
            if isinstance(ex, RuntimeError) and not str(ex).startswith("tidal_"):
                log("request failed:", url.path, "->", repr(ex))
                return self.send_json({"error": str(ex)}, 502)
            code, status = TIDAL.error(ex)
            log("request failed:", url.path, "->", code)
            return self.send_json({"error": code}, status)

    def zidoo_get(self, url, q):
        """GET /api/zidoo/…: its library (albums, artists, an album, search), a cover, its device sheet, a scene."""
        if not ZIDOO:
            return self.send_json({"error": "zidoo_not_configured"}, 404)
        parts = url.path.split("/")             # "", "api", "zidoo", what, id

        def arg(name, default=""):
            return (q.get(name) or [default])[0]

        def number(name, default, top=None):
            value = arg(name, str(default))
            if not value.isdigit():
                raise ValueError("bad_request")
            return min(int(value), top) if top else int(value)
        what = parts[3] if len(parts) > 3 else ""
        try:
            if what == "image" and len(parts) == 6 and parts[4] in ("album", "track", "artist") and parts[5].isdigit():
                size = 600 if arg("s") == "600" else 300
                path = ZIDOO.image(parts[4], int(parts[5]), size)
                if not path:
                    return self.send_json({"error": "not_found"}, 404)
                return self.send_file(path, "image/jpeg", "public, max-age=604800")
            if what == "albums":
                return self.send_json(ZIDOO.albums(number("start", 0), number("count", 60, 200), arg("sort", "new")))
            if what == "artists":
                return self.send_json(ZIDOO.artists(number("start", 0), number("count", 100, 500)))
            if what == "artist" and len(parts) == 5 and parts[4].isdigit():
                return self.send_json(ZIDOO.artist(int(parts[4])))
            if what == "album" and len(parts) == 5 and parts[4].isdigit():
                return self.send_json(ZIDOO.album(int(parts[4])))
            if what == "search":
                text = arg("q").strip()
                return self.send_json(ZIDOO.search(text[:100]) if text else {"albums": [], "artists": [], "tracks": []})
            if what == "device":
                return self.send_json(ZIDOO.device())
            if what == "queue":
                return self.send_json(ZIDOO.queue(number("start", 0), number("count", 100, 300)))
            if what == "status":
                return self.send_json(ZIDOO.brief())
        except ValueError as ex:
            return self.send_json({"error": str(ex)}, 400)
        except RuntimeError as ex:
            return self.send_json({"error": str(ex)}, 404 if str(ex) == "not_found" else 502)
        except OSError as ex:
            log("Zidoo unreachable:", url.path, repr(ex))
            return self.send_json({"error": "zidoo_unreachable"}, 502)
        return self.send_json({"error": "not_found"}, 404)

    def zidoo_post(self, url, body):
        """POST /api/zidoo/…: play, keys, seek, output, power, the scenes (on, off, back to the OPPO)."""
        if not ZIDOO:
            return self.send_json({"error": "zidoo_not_configured"}, 404)
        what = url.path[len("/api/zidoo/"):]
        try:
            if what == "scene":
                return self.send_json(ZIDOO.run_scene(str(body.get("kind") or "")))
            if what == "play":
                zone = body.get("zone")
                if zone not in (None, "stereo", "mch"):
                    raise ValueError("bad_zone")
                album, music, index = int(body.get("album")), body.get("track"), int(body.get("index") or 0)
                if zone == "mch":
                    return self.send_json({"ok": True, "oppoAlbum": ZIDOO.play_on_oppo(album, body.get("n"))})
                ZIDOO.play(album, int(music) if music is not None else None, index, zone)
                return self.send_json({"ok": True})
            if what == "key":
                ZIDOO.key(str(body.get("key") or ""))
                return self.send_json({"ok": True})
            if what == "seek":
                ZIDOO.seek(float(body.get("position") or 0))
                return self.send_json({"ok": True})
            if what == "loop":
                ZIDOO.set_loop(str(body.get("mode") or ""))
                return self.send_json({"ok": True})
            if what == "queue":
                ZIDOO.play_queue(int(body.get("index")), body.get("track"))
                return self.send_json({"ok": True})
            if what == "output":
                tag = str(body.get("tag") or "")
                if tag not in ("HDMI", "HDMI2", "SPDIF", "AV", "USB"):
                    raise ValueError("bad_output")
                return self.send_json(ZIDOO.set_output(tag, wait=3))
            if what == "power":
                ZIDOO.power(str(body.get("action") or ""), body.get("minutes") or 0)
                return self.send_json({"ok": True})
        except (TypeError, ValueError) as ex:
            return self.send_json({"error": str(ex) if isinstance(ex, ValueError) and str(ex).isidentifier() else "bad_request"}, 400)
        except RuntimeError as ex:
            log("Zidoo:", what, "failed:", ex)
            return self.send_json({"error": str(ex)}, 502)
        except OSError as ex:
            log("Zidoo unreachable:", what, repr(ex))
            return self.send_json({"error": "zidoo_unreachable"}, 502)
        return self.send_json({"error": "not_found"}, 404)

    def send_pi_tidal(self, url_path, body=True):
        """/pi/tidal/<token>.flac: a Tidal track for MPD on the Pi, cached on the first request (Range for seeking)."""
        got = PI.tidal_of(url_path) if PI else None
        if not got:
            return self.send_json({"error": "not_found"}, 404)
        q, pos = got
        try:
            ok = TIDAL_PLAYER.ensure(q, pos)
        except Exception as ex:                  # noqa: BLE001 - MPD skips a track it cannot open
            log("Pi: Tidal track %d unavailable: %r" % (pos + 1, ex))
            ok = False
        path = q.path(pos)
        if not ok or not os.path.isfile(path):
            return self.send_json({"error": "not_found"}, 404)
        if body:
            PI.prefetch(q, pos)

        def write(a, b):
            with open(path, "rb") as f:
                f.seek(a)
                left = b - a + 1
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        self.send_range(os.path.getsize(path), "audio/flac", write, body)

    def do_HEAD(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path.startswith("/pi/tidal/"):
            return self.send_pi_tidal(url.path, body=False)
        if url.path.startswith("/dlna/"):
            return self.send_disc(url.path, body=False)
        if url.path.startswith("/stream/"):
            return self.send_stream(url.path, body=False)
        if url.path.startswith("/silence/"):
            return self.send_silence(url.path, body=False)
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(url.query)
        if url.path.startswith("/pi/tidal/"):
            return self.send_pi_tidal(url.path)
        if url.path.startswith("/dlna/"):
            return self.send_disc(url.path)
        if url.path.startswith("/stream/"):
            return self.send_stream(url.path)
        if url.path.startswith("/silence/"):
            return self.send_silence(url.path)
        if url.path.startswith("/fonts/"):
            name = url.path[len("/fonts/"):]
            path = os.path.join(HERE, "fonts", name)
            if re.match(r"^[A-Za-z0-9_.-]+\.woff2$", name) and os.path.isfile(path):
                return self.send_file(path, "font/woff2", "public, max-age=31536000, immutable")
            return self.send_json({"error": "not_found"}, 404)
        if url.path in STATIC:
            name, ctype = STATIC[url.path]
            return self.send_file(os.path.join(HERE, name), ctype, "no-cache")
        if url.path == "/api/library":
            Watch.maybe_check()
            return self.send_json(LIB.summary() | {"checking": Watch.checking})
        if url.path.startswith("/api/artist/"):
            parts = url.path.split("/")
            artist = LIB.artist(parts[3]) if len(parts) > 3 else None
            if not artist:
                return self.send_json({"error": "not_found"}, 404)
            if len(parts) > 4 and parts[4] == "image":
                kind = (q.get("kind") or ["photo"])[0]
                name = "fanart.jpg" if kind == "fanart" else ("custom.jpg" if os.path.isfile(Artists.path(artist["id"], "custom.jpg")) else "photo.jpg")
                path = Artists.path(artist["id"], name)
                if not os.path.isfile(path):
                    return self.send_json({"error": "not_found"}, 404)
                return self.send_file(path, "image/jpeg", "max-age=86400")
            if len(parts) > 4 and parts[4] == "candidates":
                return self.send_json(Artists.candidates((q.get("q") or [artist["name"]])[0]))
            if len(parts) > 4 and parts[4] == "appears-on":
                return self.send_json({"ids": LIB.appears_on(artist["id"])})
            if len(parts) > 4 and parts[4] == "tidal" and len(parts) <= 5:
                local = [LIB.album(x) for x in artist["albums"]]
                return self.send_json(ARTIST_TIDAL.unified(artist["id"], artist["name"], [a for a in local if a]))
            if len(parts) > 5 and parts[4] == "tidal" and parts[5] == "candidates":
                if not TIDAL_ENABLED:
                    return self.send_json({"artists": []})
                keys = {album_match_key(LIB.album(x)["title"]) for x in artist["albums"] if LIB.album(x)}
                _, cands = ARTIST_TIDAL.match(artist["name"], keys)
                return self.send_json({"artists": cands})
            info = Artists.get(artist) or {}
            return self.send_json(info | {"id": artist["id"], "name": artist["name"], "albums": artist["albums"],
                                          "composed": artist.get("composed") or [], "composer": bool(artist.get("composer")),
                                          "custom": os.path.isfile(Artists.path(artist["id"], "custom.jpg"))})
        if url.path.startswith("/api/album/") and url.path.endswith("/info"):
            album = LIB.album(url.path.split("/")[3])
            if not album:
                return self.send_json({"error": "not_found"}, 404)
            info = AlbumInfo.get(album) or {}
            return self.send_json(info | {"tagLabel": album.get("label") or "", "tagged": bool(album.get("mbRelease"))})
        if url.path == "/api/lyrics":
            album = LIB.album((q.get("album") or [""])[0])
            try:
                disc = (q.get("disc") or [""])[0]
                disc, n = (int(disc) if disc != "" else None), int((q.get("track") or ["0"])[0])
            except ValueError:
                return self.send_json({"error": "bad_request"}, 400)
            if not album or (disc is not None and not 0 <= disc < len(album["discs"])):
                return self.send_json({"error": "not_found"}, 404)
            return self.send_json(Lyrics.get(album, disc, n))
        if url.path.startswith("/api/album/") and url.path.endswith("/identify"):
            album = LIB.album(url.path.split("/")[3])
            if not album:
                return self.send_json({"error": "not_found"}, 404)
            return self.send_json(identify_candidates(album, (q.get("q") or [""])[0]))
        if url.path.startswith("/api/album/") and url.path.endswith("/tagcover"):
            album = LIB.album(url.path.split("/")[3])
            image = AlbumFiles.embedded(album) if album else None
            if not image:
                return self.send_json({"error": "not_found"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", image_type(image) or "image/jpeg")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(image)))
            self.end_headers()
            self.wfile.write(image)
            return
        if url.path.startswith("/api/album/") and url.path.endswith("/covers"):
            album = LIB.album(url.path.split("/")[3])
            if not album:
                return self.send_json({"error": "not_found"}, 404)
            return self.send_json(cover_candidates(album, (q.get("q") or [""])[0]))
        if url.path.startswith("/api/album/"):
            album = LIB.album(url.path.rsplit("/", 1)[1])
            if not album:
                return self.send_json({"error": "not_found"}, 404)
            names = Edits.get(album["id"]).get("tracks") or {}
            info = {k: v for k, v in album.items() if k not in ("dir", "discs", "folder_cover")} | {"cover": bool(album["cover"])}
            info["customCover"] = bool(Edits.get(album["id"]).get("cover"))
            info["inFolder"] = in_folder(album)       # no cover in the folder: the page offers the one of the tags
            info["tagCover"] = bool(not info["inFolder"] and AlbumFiles.embedded(album))
            info["discs"] = []
            # Composers of the tracks: tags or SACD texts, else MusicBrainz (when its tracks match the album's)
            mb = AlbumInfo.cached(album["id"]) or {}
            mb_tracks = mb.get("trackComposers") or []
            mb_flat = [names_ for medium in mb_tracks for names_ in medium]

            def mb_composers(disc, n):
                if album["discs"]:
                    if [len(m) for m in mb_tracks] == AlbumInfo.our_counts(album) and 0 < n <= len(mb_tracks[disc]):
                        return ", ".join(mb_tracks[disc][n - 1])
                elif len(mb_flat) == len(album["tracks"]) and 0 < n <= len(mb_flat):
                    return ", ".join(mb_flat[n - 1])
                return ""
            for i, d in enumerate(album["discs"]):
                toc = sacd_toc(os.path.join(MUSIC_ROOT, album["dir"], d["file"])) or {}
                drs = DR.disc(os.path.join(MUSIC_ROOT, album["dir"], d["file"])) or []
                tracks = [tr | {"origTitle": tr.get("title"), "title": names.get("d%d:%d" % (i, tr["n"])) or tr.get("title"),
                                "dr": drs[tr["n"] - 1] if tr["n"] - 1 < len(drs) else None,
                                "composer": ", ".join(composer_names([tr.get("composer")])) or mb_composers(i, tr["n"])}
                          for tr in toc.get("tracks") or []]
                info["discs"].append(d | {"tracks": tracks, "areas": toc.get("areas") or []})
            tracks = []
            for t in album["tracks"]:
                tag = audio_info(os.path.join(MUSIC_ROOT, album["dir"], t["file"]))
                title = tag.get("title") or t["title"]
                tracks.append(t | {"title": names.get("f:%d" % t["n"]) or title, "origTitle": title, "duration": tag.get("duration"),
                                   "dr": DR.track(os.path.join(MUSIC_ROOT, album["dir"], t["file"])),
                                   "channels": channel_label(tag.get("channels")), "rate": tag.get("rate"),
                                   "bits": tag.get("bits"),
                                   "composer": ", ".join(composer_names(tag.get("composer"))) or mb_composers(None, t["n"])})
            info["tracks"] = tracks
            return self.send_json(info)
        if url.path.startswith(("/api/tidal/", "/api/cover/t")):
            return self.tidal_get(url, q)
        if url.path.startswith("/api/cover/z") and ZIDOO and url.path[len("/api/cover/z"):].isdigit():
            path = ZIDOO.image("album", int(url.path[len("/api/cover/z"):]), 600 if q.get("s", ["300"])[0] == "600" else 300)
            if not path:
                return self.send_json({"error": "not_found"}, 404)
            return self.send_file(path, "image/jpeg", "public, max-age=604800")
        if url.path.startswith("/api/cover/"):
            album = LIB.album(url.path.rsplit("/", 1)[1])
            if not album or not album["cover"]:
                return self.send_json({"error": "not_found"}, 404)
            size = 600 if q.get("s", ["300"])[0] == "600" else 300
            path, _ = Thumbs.path(album, size)
            if not path:
                return self.send_json({"error": "not_found"}, 404)
            ext = os.path.splitext(path)[1].lower()
            return self.send_file(path, "image/png" if ext == ".png" else "image/jpeg", "public, max-age=604800")
        if url.path.startswith("/api/radio/"):
            return self.radio_get(url, q)
        if url.path.startswith("/api/pi/cover/") and PI:
            src = url.path.rsplit("/", 1)[-1]
            if src not in PiPlayer.RENDERERS:
                return self.send_json({"error": "not_found"}, 404)
            try:
                with urllib.request.urlopen(PI.agent + "/cover/" + src, timeout=5) as r:
                    data, ctype = r.read(4 << 20), (r.headers.get("Content-Type") or "image/jpeg").split(";")[0]
            except OSError:
                return self.send_json({"error": "not_found"}, 404)
            if ctype not in ("image/jpeg", "image/png"):
                return self.send_json({"error": "not_found"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if url.path == "/api/volume":
            if (q.get("probe") or [""])[0] == "oppo":
                return self.send_json(volume_probe())
            return self.send_json(volume_view())
        if url.path == "/api/pi/dsp":
            if not PI:
                return self.send_json({"error": "pi_not_set"}, 409)
            return self.send_json(PI.dsp_state())
        if url.path == "/api/pi/radio-mix":
            if not PI:
                return self.send_json({"error": "pi_not_set"}, 409)
            return self.send_json({"mix": PI.radio_mix, "tidal": bool(TIDAL_ENABLED and TIDAL.status().get("connected"))})
        if url.path == "/api/pi/similar":         # the learned similarity graph: its size, and the artists like ?artist=
            name = (q.get("artist") or [""])[0]
            out = SimGraph.stats()
            if name and PI:
                by_key = PI._library_by_key()
                out["similar"] = [{"key": k, "weight": w, "library": (by_key.get(k) or {}).get("name")} for k, w in SimGraph.similar(name, 40)]
            return self.send_json(out)
        if url.path == "/api/status" and pi_active():
            st = PI.status()
            if ZIDOO:
                st["zidoo"] = ZIDOO.brief()
            return self.send_json(st)
        if url.path == "/api/status":
            if not CONFIGURED:
                return self.send_json({"reachable": False, "configured": False}
                                      | ({"zidoo": ZIDOO.brief()} if ZIDOO else {}))
            st = OPPO.get_status()
            if not ZIDOO:
                return self.send_json(st)
            st = dict(st, zidoo=ZIDOO.brief())
            if zidoo_active(st):
                st.update(player="zidoo", media=zidoo_media(st["zidoo"]))
                if (self.headers.get("User-Agent") or "").startswith("Dalvik"):
                    st.update(st["media"])          # the Android app's controls, in the background: they follow the Zidoo
            else:
                st["player"] = "oppo"
            return self.send_json(st)
        if url.path == "/api/queue":
            try:
                if pi_active():
                    return self.send_json(PI.view((q.get("from") or [None])[0], (q.get("limit") or [None])[0]))
                return self.send_json(QUEUE.view((q.get("from") or [None])[0], (q.get("limit") or [None])[0]))
            except ValueError as ex:
                return self.send_json({"error": str(ex)}, 400)
        if url.path == "/api/settings":
            return self.send_json(settings_view())
        if url.path == "/api/favorites":
            return self.send_json(FAVORITES.get())
        if url.path == "/api/history":
            return self.send_json(HISTORY.get())
        if url.path == "/api/tracks":
            return self.send_json({"tracks": LIB.tracks_index()})
        if url.path == "/api/covers/batch":
            return self.send_json(CoverBatch.view())
        if url.path == "/api/jobs":         # what runs in the background, for the page's two progress lines
            p, dr = LIB.progress, DR.state()
            return self.send_json({"scan": {"running": LIB.scanning, "done": p[0] if p else 0, "total": p[1] if p else 0,
                                            "folder": p[2] if p else None},
                                   "dr": {"running": bool(dr.get("running")), "paused": bool(dr.get("paused")),
                                          "done": dr.get("done") or 0, "total": dr.get("total") or 0,
                                          "current": os.path.basename(str(dr.get("current") or ""))},
                                   "info": dict(Enrich.state, running=Enrich.running),
                                   "learn": dict(getattr(PI, "learn", None) or {}) if PI else {}})
        if url.path == "/api/stats":
            return self.send_json(LIB.stats())
        if url.path == "/api/sacd":
            try:
                if pi_active():
                    return self.send_json({"priority": PI.sacd_priority()})
                return self.send_json({"priority": OPPO.sacd_priority()})
            except (OSError, RuntimeError, sqlite3.Error) as ex:
                log("SACD priority unavailable:", repr(ex))
                return self.send_json({"priority": None})
        if url.path == "/api/events":
            return self.send_json(list(PUSH_EVENTS))
        if url.path.startswith("/api/zidoo/"):
            return self.zidoo_get(url, q)
        return self.send_json({"error": "not_found"}, 404)

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except ValueError:
            return self.send_json({"error": "bad_request"}, 400)
        if url.path.startswith("/api/tidal/"):
            return self.tidal_post(url, body)
        if url.path.startswith("/api/zidoo/"):
            return self.zidoo_post(url, body)
        if url.path.startswith("/api/queue/"):
            return self.queue_post(url, body)
        if url.path.startswith("/api/radio/"):
            return self.radio_post(url, body)
        try:
            if url.path == "/api/play":
                album = LIB.album(str(body.get("album", "")))
                if not album:
                    return self.send_json({"error": "not_found"}, 404)
                track = body.get("track")
                disc = body.get("disc")
                if disc is not None and not (0 <= int(disc) < len(album["discs"])):
                    return self.send_json({"error": "bad_disc"}, 400)
                # track: a track of the disc image for a SACD album, otherwise one of the audio files
                count = (len(disc_tracks(album, int(disc or 0))) or 255) if album["discs"] else len(album["tracks"])
                if track is not None and not (1 <= int(track) <= count):
                    return self.send_json({"error": "bad_track"}, 400)
                log("play:", album["artist"], "-", album["title"], "| disc", disc, "| track", track)
                if pi_active():
                    started = time.time()
                    PI.play(album, None if disc is None else int(disc), None if track is None else int(track))
                    log("play: started on the Pi in %.1f s" % (time.time() - started))
                    remember_played(album["id"])
                    return self.send_json({"ok": True, "player": "pi"})
                OPPO.play_requested = time.time()
                started = time.time()
                OPPO.play(album, None if disc is None else int(disc), None if track is None else int(track))
                log("play: started in %.1f s" % (time.time() - started))
                remember_played(album["id"])
                return self.send_json({"ok": True})
            if url.path == "/api/sacd" and pi_active():
                return self.send_json({"ok": True, "restarted": PI.set_sacd_priority(str(body.get("priority", "")))})
            if url.path == "/api/sacd":
                return self.send_json({"ok": True, "restarted": OPPO.set_sacd_priority(str(body.get("priority", "")))})
            if url.path == "/api/seek" and pi_active():
                PI.seek(float(body.get("position", 0)))
                return self.send_json({"ok": True})
            if url.path == "/api/key" and pi_active() and str(body.get("key", "")) in (
                    "toggle", "play", "pause", "next", "prev", "stop", "repeat_all", "repeat_one", "repeat_off", "shuffle"):
                log("key for the Pi:", body.get("key"))
                return self.send_json({"ok": True, "reply": PI.key(str(body.get("key"))), "player": "pi"})
            if url.path == "/api/seek":
                OPPO.seek(float(body.get("position", 0)))
                return self.send_json({"ok": True})
            if url.path == "/api/key" and str(body.get("key", "")) in ("toggle", "play", "pause", "next", "prev", "stop") and zidoo_active():
                log("key for the Zidoo (it is what plays):", body.get("key"))
                ZIDOO.key(str(body.get("key")))
                return self.send_json({"ok": True, "reply": "OK", "player": "zidoo"})
            if url.path == "/api/key":
                agent = self.headers.get("User-Agent") or ""
                origin = ("android app" if "OppoMusicAndroid" in agent else "android notification" if "Dalvik" in agent
                          else "page" if "Mozilla" in agent else "other client (%s)" % agent[:40])
                log("key from the %s:" % origin, str(body.get("key", ""))[:20])
                return self.send_json({"ok": True, "reply": OPPO.key(str(body.get("key", "")))})
            if url.path == "/api/settings":
                settings, error = clean_settings(body)
                if error:
                    return self.send_json({"error": error}, 400)
                save_settings_and_restart(settings)
                return self.send_json({"ok": True, "restarting": True})
            if url.path.startswith("/api/album/") and url.path.endswith(("/edit", "/cover", "/identify", "/info")):
                album = LIB.album(url.path.split("/")[3])
                if not album:
                    return self.send_json({"error": "not_found"}, 404)
                if url.path.endswith("/info"):          # look the album up again
                    info = AlbumInfo.get(album, refresh=True) or {}
                    return self.send_json(info | {"tagLabel": album.get("label") or "", "tagged": bool(album.get("mbRelease"))})
                if url.path.endswith("/identify"):
                    error, done = identify_apply(album, str(body.get("release") or ""), bool(body.get("cover", False)),
                                                 bool(body.get("replace", False)))
                    if error:
                        return self.send_json({"error": error}, 400)
                    LIB.refresh_edits()
                    AlbumFiles.write_tags(album)
                    threading.Thread(target=Thumbs.colors, args=(album,), daemon=True).start()
                    return self.send_json({"ok": True} | done)
                if url.path.endswith("/edit"):
                    error = save_album_edit(album, body)
                else:
                    error = set_album_cover(album, body)
                if error:
                    return self.send_json({"error": error}, 400)
                LIB.refresh_edits()
                if url.path.endswith("/edit"):
                    AlbumFiles.write_tags(album)
                if url.path.endswith("/cover"):
                    threading.Thread(target=Thumbs.colors, args=(album,), daemon=True).start()
                return self.send_json({"ok": True})
            if url.path.startswith("/api/artist/") and url.path.endswith("/tidal"):
                artist = LIB.artist(url.path.split("/")[3])
                if not artist:
                    return self.send_json({"error": "not_found"}, 404)
                ARTIST_TIDAL.set(artist["id"], str(body.get("tidalId") or "") or None, manual=True)
                local = [LIB.album(x) for x in artist["albums"]]
                return self.send_json(ARTIST_TIDAL.unified(artist["id"], artist["name"], [a for a in local if a]))
            if url.path.startswith("/api/artist/") and url.path.endswith(("/choose", "/refresh", "/photo")):
                artist = LIB.artist(url.path.split("/")[3])
                if not artist:
                    return self.send_json({"error": "not_found"}, 404)
                if url.path.endswith("/photo"):
                    error = set_artist_photo(artist, body)
                    if error:
                        return self.send_json({"error": error}, 400)
                    return self.send_json({"ok": True})
                mbid = str(body.get("mbid") or "") if url.path.endswith("/choose") else None
                if mbid is not None and not re.match(r"^[0-9a-f-]{36}$", mbid):
                    return self.send_json({"error": "bad_id"}, 400)
                if mbid:
                    info = Artists.cached(artist["id"]) or {}
                    info["chosen"] = mbid
                    os.makedirs(Artists.DIR, exist_ok=True)
                    with open(Artists.path(artist["id"]), "w", encoding="utf-8") as f:
                        json.dump(info, f, ensure_ascii=False)
                return self.send_json({"ok": True} | (Artists.get(artist, refresh=True, mbid=mbid or None) or {}))
            if url.path == "/api/favorite":
                album_id, on = str(body.get("album", "")), bool(body.get("on"))
                if not LIB.album(album_id):
                    return self.send_json({"error": "not_found"}, 404)
                ids = [i for i in FAVORITES.get() if i != album_id]
                FAVORITES.put(([album_id] + ids) if on else ids)
                return self.send_json({"ok": True, "favorites": FAVORITES.get()})
            if url.path == "/api/dr":
                return self.send_json({"ok": True, "started": DR.start(), "dr": DR.state()})
            if url.path == "/api/covers":
                return self.send_json({"ok": True, "started": Covers.start(), "covers": Covers.state()})
            if url.path == "/api/test/oppo":
                host = str(body.get("oppo_host") or "").strip()
                if not host:
                    return self.send_json({"error": "oppo_host:required"}, 400)
                return self.send_json(probe_ip_control(host, str(body.get("oppo_ip_control") or "").strip()))
            if url.path == "/api/denon":
                if not DENON:
                    return self.send_json({"error": "denon_not_configured"}, 400)
                log("denon command from the page:", body)
                if "volume" in body:
                    return self.send_json({"ok": True, "volume": DENON.set_volume(float(body["volume"]))})
                if "mute" in body:
                    DENON.send("MUON" if body.get("mute") else "MUOFF")
                elif "output" in body:
                    DENON.set_output(str(body.get("output")))
                elif "power" in body:
                    DENON.send("PWON" if body.get("power") else "PWSTANDBY")
                else:
                    return self.send_json({"error": "bad_request"}, 400)
                return self.send_json({"ok": True})
            if url.path == "/api/oppo/pure":
                try:
                    return self.send_json({"ok": True, "pure": OPPO.set_pure(bool((body or {}).get("on")))})
                except (OSError, RuntimeError) as ex:
                    return self.send_json({"error": str(ex) or "pure_failed"}, 409)
            if url.path == "/api/oppo/source":
                return self.send_json({"ok": True, "source": OPPO.set_source(body.get("id") if isinstance(body, dict) else None)})
            if url.path == "/api/oppo/restart":
                return self.send_json(OppoSsh.restart())
            if url.path == "/api/test/ssh":
                uptime = OppoSsh.run("uptime", password=str(body.get("ssh_password") or "") or None)
                use_telnet = OppoSsh.run("grep -s '^USE_TELNET' /mnt/ubi_boot/jb_overlay/config.ini || true", password=str(body.get("ssh_password") or "") or None)
                return self.send_json({"code": "ok", "uptime": uptime, "telnet": use_telnet.strip().endswith("1")})
            if url.path == "/api/test/pi":
                address = str(body.get("pi_host") or "").strip()
                if not address:
                    return self.send_json({"error": "pi_host:required"}, 400)
                return self.send_json(probe_pi(address, body.get("libraries")))
            if url.path == "/api/pi/source":
                if PI and isinstance(body, dict):
                    PI.renderer_update(body)
                return self.send_json({"ok": True})
            if url.path == "/api/pi/endless":
                if not PI:
                    return self.send_json({"error": "pi_not_set"}, 409)
                return self.send_json({"ok": True, "endless": PI.set_endless(bool(body.get("on")))})
            if url.path == "/api/power":
                try:
                    b = body if isinstance(body, dict) else {}
                    return self.send_json(power_chain(str(b.get("action", "")), str(b.get("target", "all"))))
                except ValueError as ex:
                    return self.send_json({"error": str(ex)}, 400)
            if url.path == "/api/volume":
                try:
                    return self.send_json(volume_change(body if isinstance(body, dict) else {}))
                except ValueError as ex:
                    return self.send_json({"error": str(ex) or "bad_request"}, 400)
                except (RuntimeError, OSError) as ex:
                    return self.send_json({"error": str(ex) or "volume_unavailable"}, 409)
            if url.path == "/api/pi/dsp":
                if not PI:
                    return self.send_json({"error": "pi_not_set"}, 409)
                return self.send_json(PI.dsp_apply(body if isinstance(body, dict) else {}))
            if url.path == "/api/covers/batch":
                CoverBatch.start()
                return self.send_json(CoverBatch.view())
            if url.path == "/api/pi/radio-mix":
                if not PI:
                    return self.send_json({"error": "pi_not_set"}, 409)
                return self.send_json({"mix": PI.set_radio_mix(str(body.get("mix") or ""))})
            if url.path == "/api/pi/radio":
                if not PI:
                    return self.send_json({"error": "pi_not_set"}, 409)
                if body.get("artist"):
                    artist = next((a for a in LIB.artists if a["id"] == str(body["artist"])), None)
                    if not artist:
                        return self.send_json({"error": "not_found"}, 404)
                    PI.radio_artist(artist)
                    return self.send_json({"ok": True})
                album = LIB.album(str(body.get("album", "")))
                if not album:
                    return self.send_json({"error": "not_found"}, 404)
                if body.get("random"):               # radio from the album: one of its tracks, disc images included
                    PI._radio_start(random.choice(PI.album_uris(album)[0]), album["artist"])
                    return self.send_json({"ok": True})
                disc, track = body.get("disc"), int(body.get("track") or 1)
                if disc is not None and not (0 <= int(disc) < len(album["discs"])):
                    return self.send_json({"error": "bad_disc"}, 400)
                PI.radio_from(album, int(disc) if disc is not None else None, track)
                return self.send_json({"ok": True})
            if url.path == "/api/pi/update":
                if not PI:
                    return self.send_json({"error": "pi_not_set"}, 409)
                st = dict(PI.mpd.command("status"))
                if st.get("state") == "play":
                    return self.send_json({"error": "pi_playing"}, 409)
                PI.update_db()
                return self.send_json({"ok": True})
            if url.path == "/api/test/denon":
                address = str(body.get("denon_address") or "").strip()
                if not address:
                    return self.send_json({"error": "denon_address:required"}, 400)
                return self.send_json(probe_denon(address))
            if url.path == "/api/test/share":
                host, server = str(body.get("oppo_host") or "").strip(), str(body.get("nfs_server") or "").strip()
                export = str(body.get("nfs_export") or "").strip()
                if not host or not server or not export.strip("/"):
                    return self.send_json({"error": "required"}, 400)
                return self.send_json(test_share(host, server, export))
            if url.path == "/api/rescan":
                threading.Thread(target=lambda: (LIB.scan(), Watch.after_scan(), PI and PI.library_changed()), daemon=True).start()
                return self.send_json({"ok": True})
        except MpdError as ex:
            log("Pi error:", url.path, "->", ex)
            return self.send_json({"error": "pi_unreachable"}, 502)
        except (RuntimeError, ValueError) as ex:
            log("request failed:", url.path, "->", repr(ex))
            return self.send_json({"error": str(ex)}, 502 if isinstance(ex, RuntimeError) else 400)
        except OSError as ex:
            log("OPPO error:", repr(ex))
            return self.send_json({"error": "oppo_unreachable"}, 502)
        return self.send_json({"error": "not_found"}, 404)


PUSH_EVENTS = collections.deque(maxlen=50)


class PushHandler(BaseHTTPRequestHandler):
    """The OPPO notifies the control app of its events (GET /sendPushMsg?{json}, /sendHeartbeatMsg), as it
    does for the official app on port 4360. Answer 200; keep the recent events and refresh the status."""
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/sendPushMsg":
            try:
                msg = json.loads(urllib.parse.unquote(url.query) or "{}")
            except ValueError:
                msg = {"raw": url.query[:300]}
            PUSH_EVENTS.append({"at": time.time(), "msg": msg})
            OPPO.status_at = 0
            QUEUE.poke()
            # a setting changed on the player: read it again (not for the echoes of our own requests)
            if str(msg.get("msg_type", "")).startswith("SETUP_") and time.time() - OPPO.sacd_at > 15:
                OPPO.sacd_at = 0
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_GET


def main():
    if not CONFIGURED:
        log("not set up yet: open the page's settings (the OPPO's address and the NFS share are needed)")
    log("OPPO USB Music", VERSION, "| music:", MUSIC_ROOT, "| libraries:", LIBRARIES or ["(all)"],
        "| OPPO:", OPPO_HOST, "| NFS:", NFS_SERVER + ":/" + NFS_EXPORT,
        "| audio files:", "on" if AUDIO_FILES else "off", "| app address:", "%s:%d" % (APP_ADDRESS, PUSH_PORT))
    threading.Thread(target=Thumbs.setup, daemon=True).start()
    threading.Thread(target=volume_mode_sync, daemon=True).start()
    LIB.load_index()
    threading.Thread(target=lambda: (LIB.scan(), Watch.after_scan()), daemon=True).start()
    queue_prepare()
    if DENON:
        DENON.start()
    if ZIDOO:
        ZIDOO.start()
    if PI:
        log("Pi: MPD at %s:%d plays everything (the OPPO is its DAC)" % (PI.host, PI.port))
        PI.start()
        threading.Thread(target=RADIO.warm, daemon=True).start()
    if TIDAL_ENABLED:
        log("Tidal: on | quality:", SETTINGS["tidal_quality"], "| cache:", SETTINGS["tidal_cache_dir"],
            "(share: %s, %d GB)" % (SETTINGS["tidal_cache_nfs"], SETTINGS["tidal_cache_gb"]))
        threading.Thread(target=tidal_prepare, daemon=True).start()
    if SETTINGS["ssh_restart"]:
        def ssh_ready():               # paramiko installed before it is needed
            try:
                OppoSsh.load()
            except RuntimeError:
                pass
        threading.Thread(target=ssh_ready, daemon=True).start()
    if PUSH_PORT:
        try:
            push = ThreadingHTTPServer(("0.0.0.0", PUSH_PORT), PushHandler)
            push.daemon_threads = True
            threading.Thread(target=push.serve_forever, daemon=True).start()
        except OSError as ex:
            log("cannot listen for the OPPO's notifications on port", PUSH_PORT, repr(ex))
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    log("listening on port", PORT)
    # As PID 1 in a container, SIGTERM is ignored unless handled: docker stop would wait 10 s.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    server.serve_forever()


if __name__ == "__main__":
    main()
