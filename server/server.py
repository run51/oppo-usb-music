#!/usr/bin/env python3
"""
OPPO USB Music: a music app for the OPPO UDP-203 / UDP-205 used as a USB DAC. Browse a music folder by artist, album
and composer with the album covers, and play it through the OPPO: SACD disc images (ISO) and audio files (FLAC, DSF /
DFF, WAV, ALAC, AIFF…), mixed in one play queue, internet radio, and optionally Tidal (personal account).

A small service meant to run in a container on the file server (e.g. Unraid), next to the music: it indexes the
folders itself, so browsing is instant. The USB player (a Raspberry Pi running MPD, wired by USB to the OPPO's USB DAC
input) plays everything; this service drives it and the OPPO (power, input, Pure Audio, volume), and an optional Denon
amplifier.

Standard library only. Pillow (cover thumbnails) and ffmpeg (dynamic range, some decoding) are installed once on
first use when missing; tidalapi only with the Tidal tab on.

Settings: from the page (gear icon, saved in DATA_DIR/settings.json; saving restarts the service). The
environment variables below are the defaults, used until settings are saved from the page; MUSIC_ROOT, PORT,
DATA_DIR and PUSH_PORT are only read from the environment. Without the OPPO's and the USB player's addresses the
service starts anyway and the page opens its settings.
  OPPO_HOST      address of the OPPO (IP control on, network standby)
  OPPO_IP_CONTROL  optional "host[:port]" for the IP control protocol (port 23), e.g. an oppo-multiplexer shared
                 with other controllers: the player accepts a single IP control connection. Empty: OPPO_HOST, port 23.
                 HTTP (port 436) always uses OPPO_HOST.
  PI_HOST        the USB player's MPD (host[:port])
  APP_ADDRESS    this server's address as the OPPO and the USB player reach it (the USB player fetches the Tidal
                 tracks from it; default: NFS_SERVER, else the address this server reaches the USB player from)
  MUSIC_ROOT     where the music folder is mounted inside the container (default /music)
  LIBRARIES      folders to index, relative to MUSIC_ROOT, separated by "|" (default: all of it)
  PORT           HTTP port of the page and of the Tidal tracks (default 8098: keep the same port outside the container)
  PUSH_PORT      port the OPPO sends its event notifications to (default 4360)
  DATA_DIR       settings, caches, thumbnails (default /data)
  AUDIO_FILES    0 to list SACD disc images only (default 1: audio files too)
  DENON_ADDRESS  optional Denon amplifier (host[:port]): the page shows its input, decoding and volume
  VIDINFO_PORT   port of oppo-dv-mkv's vidinfo on the player (8436; 0: off): what the OPPO's DAC is given
  TIDAL_ENABLED  1 to add the Tidal tab (your own account; uses the unofficial tidalapi library, installed once)
  TIDAL_QUALITY  hires (up to 24/192, default) or lossless (16/44.1)
  TIDAL_CACHE    folder (in the container) for the Tidal tracks the USB player plays (default /cache)
  TIDAL_CACHE_GB   size cap of that folder in GB (default 10, 2 to 200)
"""
import atexit
import base64
import collections
import concurrent.futures
import datetime
import difflib
import gzip
import hashlib
import hmac
import html
import http.client
import importlib
import io
import ipaddress
import json
import os
import math
import random
import re
import shutil
import secrets
import select
import selectors
import signal
import socket
import ssl
import sqlite3
import shlex
import struct
import tarfile
import uuid
import subprocess
import sys
import tempfile
import threading
import time
import types
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.29-beta"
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
    # The NFS server of older setups (usually this server): this server's address when app_address is empty.
    "nfs_server": ENV("NFS_SERVER", "").strip(),
    "libraries": env_libraries(ENV("LIBRARIES", "")),
    "audio_files": ENV("AUDIO_FILES", "1") == "1",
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
    # The USB player: a Raspberry Pi (or any Linux box) running MPD, wired by USB to the OPPO's USB DAC input
    # (multichannel XMOS firmware): address[:port] of its MPD. MPD plays everything (library files, SACD disc images,
    # the queue, Tidal, radio), the OPPO being the DAC; the Denon's multichannel analog input takes what has more than
    # two channels.
    "pi_host": ENV("PI_HOST", "").strip(),
    "denon_multich_input": ENV("DENON_MULTICH_INPUT", "V.AUX").strip().upper(),
    # Internet radio: the country put forward (its lossless and big stations first; "" for none)
    "radio_country": ENV("RADIO_COUNTRY", "FR").strip().upper(),
    # Tidal (the owner's account, personal use): off by default. Quality "hires" (up to 24/192) or "lossless"
    # (16/44.1). The cache folder where tracks are written for the USB player, as this container sees it (and as a
    # path inside the NFS export, shown by the settings), and its size cap in GB.
    "tidal_enabled": ENV("TIDAL_ENABLED", "0") == "1",
    "tidal_quality": "lossless" if ENV("TIDAL_QUALITY", "").strip().lower() == "lossless" else "hires",
    "tidal_cache_dir": ENV("TIDAL_CACHE", "").strip() or "/cache",
    "tidal_cache_nfs": ENV("TIDAL_CACHE_NFS", "").strip().strip("/") or "OPPO USB Music cache",
    "tidal_cache_gb": ENV("TIDAL_CACHE_GB", "10"),
    # Remote access from the Android app (off by default): the listener's port (mutual TLS, always) and the pairing
    # listener's (opened for 5 minutes when a phone is being paired).
    "remote_enabled": ENV("REMOTE_ENABLED", "0") == "1",
    "remote_port": int(ENV("REMOTE_PORT", "8099")),
    "remote_pair_port": int(ENV("REMOTE_PAIR_PORT", "8100")),
    # From the Internet (milestone 3): open the port on the router by UPnP, PCP or NAT-PMP; the router's address when the
    # container cannot find it (bridged Docker); a public name or address of this home (a DDNS name) the phone tries; the
    # IPv6 firewall pinhole (off by default).
    "remote_autoopen": ENV("REMOTE_AUTOOPEN", "1") != "0",
    "remote_gateway": ENV("REMOTE_GATEWAY", "").strip(),
    "remote_public_host": ENV("REMOTE_PUBLIC_HOST", "").strip(),
    # DuckDNS (https://www.duckdns.org): the sub-domain this server keeps pointed at its Internet address; the token is
    # kept in a private file (REMOTE_DUCKDNS_TOKEN only seeds it)
    "remote_duckdns_domain": ENV("REMOTE_DUCKDNS_DOMAIN", "").strip(),
    "remote_ipv6": ENV("REMOTE_IPV6", "0") == "1",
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
LIBRARIES = [x.strip().strip("/") for x in SETTINGS["libraries"] if x and x.strip().strip("/")]
AUDIO_FILES = bool(SETTINGS["audio_files"])
# Set up: the OPPO (the DAC) and the USB player
CONFIGURED = bool(OPPO_HOST and SETTINGS["pi_host"])
# Address of this service as the OPPO (its notifications) and the USB player (the Tidal tracks) reach it (the official
# app announces its phone's address). In a bridged container the local address is not reachable from the LAN: by
# default, the NFS server's of older setups; neither: see after local_ip().
APP_ADDRESS = SETTINGS["app_address"] or SETTINGS["nfs_server"]
# Base URL of this service as the USB player reaches it (host port of the container): MPD fetches the Tidal tracks there.
DLNA_BASE = (ENV("DLNA_BASE", "") or "http://%s:%d" % (APP_ADDRESS, PORT)).rstrip("/")
# Keys of the OPPO remote that the page may send (IP control codes).
REMOTE_KEYS = set("POW PON POF EJT HOM SET TTL MNU OSD OPT NUP NDN NLT NRT SEL RET PRE REV PLA PAU FWD NXT STP "
                  "RED GRN BLU YLW AUD SUB ANG RPT ZOM DIM PUP PDN CLR GOT VUP VDN MUT SRC HDR M3D ATB SAP PUR".split()
                  + ["NU%d" % i for i in range(10)])
PUSH_PORT = int(ENV("PUSH_PORT", "4360"))   # the OPPO sends its event notifications to the app on this port
RESCAN_MINUTES = float(SETTINGS["rescan_minutes"])   # when the page opens, look for changes at most this often (0: never)
HERE = os.path.dirname(os.path.abspath(__file__))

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
    def peek(cls, path):
        """What is kept for a path, without a stat (a file changed since may be described by its old entry: for estimates only)."""
        with cls.lock:
            hit = cls._load().get(path)
        return hit[2] if hit else None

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
        self.gen = 0             # bumped whenever the albums, artists or tracks change (the remote port's caches)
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
                    self.gen += 1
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
                self.gen += 1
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
            # not readable (on a Synology: the package's user not given the shared folder yet), or not there: the
            # page says so, and Watch tries again soon
            self.error = ("music_unreadable" if isinstance(ex, PermissionError) else
                          "music_missing" if isinstance(ex, FileNotFoundError) else str(ex))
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
            self.gen += 1

    def refresh_people(self):
        """After an album was looked up online: its composers (when the tags give none), regrouped."""
        with self.lock:
            for album in self.albums.values():
                album["composers"] = album["tagComposers"] or AlbumInfo.composers_of(album["id"])
            self.composers = group_composers(self.albums, self.artists)
            self._tracks = None
            self.gen += 1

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
                    "queueStreams": True,             # the page's errors and limits of a queue that plays every format
                    "denon": bool(DENON), "pi": bool(PI), "radioCountry": SETTINGS["radio_country"]}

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
        # after a failed scan (the folder not readable yet): again every 15 s while the page asks
        every = 15 if LIB.error else RESCAN_MINUTES * 60
        if (RESCAN_MINUTES <= 0 and not LIB.error) or LIB.scanning or time.time() - cls.checked_at < every:
            return
        with cls.lock:
            if cls.checking:
                return
            cls.checking, cls.checked_at = True, time.time()
        threading.Thread(target=cls._check, daemon=True).start()

    @classmethod
    def _check(cls):
        try:
            if LIB.error or library_signature() != cls.signature:
                log("the music folder changed: rescanning" if not LIB.error else "the last scan failed: scanning again")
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
                areas, formats, names = {}, [], []
                for name, start_at, size_at in (("mch", 72, 86), ("2ch", 64, 84)):
                    start = int.from_bytes(master[start_at:start_at + 4], "big")
                    size = int.from_bytes(master[size_at:size_at + 2], "big")
                    if start and 0 < size <= 64:
                        data = sectors(start, size)
                        tracks = sacd_area_tracks(data)
                        if tracks:
                            areas[name] = tracks
                            formats.append(sacd_area_format(data))
                            names.append(name)
                area = "mch" if "mch" in areas else ("2ch" if "2ch" in areas else None)
                if area:
                    genre = SACD_GENRES[master[43]] if master[40] == 1 and master[43] < len(SACD_GENRES) else ""
                    text = sectors(511)
                    catalog = master[24:40].split(b"\0")[0].decode("latin-1", "replace").strip()
                    result = {"area": area, "areas": formats, "names": names, "tracks": areas[area], "areaTracks": areas, "genre": genre,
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

class Oppo:
    """The OPPO as the USB player's DAC: IP control (power, input, remote keys, Pure Audio, volume), its HTTP API on port
    436 (the setup menu) and its status (reachable, input, what its own transport does)."""
    ip_lock = threading.Lock()

    def __init__(self, host):
        self.host = host
        self.status = {}
        self.status_at = 0
        self.status_lock = threading.Lock()
        self._source, self.source_until = None, 0.0    # the input the player is on (see source), and until when it holds
        self.source_misses = 0                         # answers to #QIS in a row that said nothing (see keep_source)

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

    def connect_id(self):
        return "%s:%d" % (APP_ADDRESS, PUSH_PORT)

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
    SOURCE_STOP_WAIT = 4              # switching to an input: what we play is stopped first, waited for this long at most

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

    def set_source(self, n):
        """POST /api/oppo/source, and the USB player's start (its USB input): switches the player to input n ("#SIS n").
        Switching away from its own input stops what the player plays first (a disc, a film started by another
        controller: IP control STOP) and waits until it has stopped. From another input there is nothing to stop on the
        player. Nothing is stopped before the player has said which input it is on: a player (or a controller in
        between) that does not answer #QIS would not take "#SIS n" either, and the music would have stopped for nothing.
        ValueError bad_source; RuntimeError oppo_unreachable (standby included), source_failed."""
        if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n < len(self.SOURCES):
            raise ValueError("bad_source")
        if not self.powered():
            raise RuntimeError("oppo_unreachable")
        current = self.source(fresh=True, on=True) if n else None
        if n and not current:
            log("input %s: not switched, the OPPO does not say which input it is on" % self.SOURCES[n])
            raise RuntimeError("source_failed")
        if n and not current["id"] and self.plays():
            log("input %s: stopping what plays first (not started here)" % self.SOURCES[n])
            self.key("stop")
            deadline = time.time() + self.SOURCE_STOP_WAIT
            while time.time() < deadline:
                try:
                    if self.busy_state() not in self.BUSY:
                        break
                except OSError:
                    pass
                time.sleep(0.3)
        reply = self.ip("#SIS %d" % n, timeout=6)
        source = self.parse_source(reply)
        if not source or source["id"] != n:
            self.source_until = 0.0
            log("input %s: not taken (%r)" % (self.SOURCES[n], reply))
            raise RuntimeError("source_failed")
        self.keep_source(reply)
        self.status_at = 0
        log("input: %s" % source["name"])
        return source

    def plays(self):
        """True when the player plays something, ours or not (a disc, a film started by another controller)."""
        try:
            return self.busy_state() in self.BUSY
        except OSError:
            return False

    MC_PLAYING, MC_PAUSED = 0, 56     # getmusicplayinfo e_play_status (measured on the UDP-205, 2026-11-22)

    # #QPL answers that report nothing playing; IP control is wrong in some of these cases (see http_activity)
    IDLE = ("STOP", "FULL STOP", "HOME MENU", "MEDIA CENTER", "NO DISC", "SCREEN SAVER", "CLOSE")
    _disc_clock = None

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
        """#QPL, corrected by the HTTP API when IP control wrongly reports that nothing plays. "INPUT" on another input
        than the player's own (see state): neither busy nor one of IDLE."""
        state = self.state()
        if state not in self.IDLE:
            return state
        real = self.http_activity()[0]
        if real == "UNKNOWN":
            return "PLAY"                 # cannot tell: act as if it plays (stop it before a new start)
        return real or state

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

    def key(self, name):
        """A transport or repeat key by name ("play", "stop", "repeat_all"…; "toggle": play or pause as the player is),
        else a key of the remote by its IP control code (remote_key)."""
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
        reply = self.ip(commands[name])
        self.status_at = 0
        return reply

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
        Power on (POW, PON) also wakes the HTTP interface."""
        if code in ("POW", "PON"):
            self.notify_login()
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
        self.status_at = 0
        return reply

    def get_status(self):
        """Shared, at most every 1.5 s: reachable, the transport state (IP control, corrected by the HTTP API) and source,
        the input the player is on ({"id", "name"}; None in standby, when it is not reachable or does not say). On
        another input than its own, state is "INPUT": what #QPL answers there (PLAY on the digital inputs) is not a
        playback. The USB player's status takes reachable and source; the DR measure waits while state is busy (a disc,
        a film played by the OPPO itself)."""
        with self.status_lock:
            if time.time() - self.status_at < 1.5:
                return self.status
            st = {"reachable": False, "state": None, "source": None}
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
                # Standby is reported as not reachable.
                power = self.ip("#QPW", timeout=3)
                if not (power or "").endswith("ON"):
                    if power is not None:
                        self.forget_source()                  # standby: asked again as soon as the player is back
                    raise OSError("player off or not answering (#QPW: %s)" % power)
                # The input (#QIS) comes right after #QPL on the same connection, and nothing more is asked on
                # another input than the player's own (on_input): the track and its time are not used then, and
                # whether the player answers these queries there is not known (it ignored #QHS during music, which
                # held an oppo-multiplexer 10 s per query). A player that does not answer #QIS is asked the rest on a
                # second connection, and is then left alone for a while (keep_source). #QTK and #QCE tell a disc
                # that plays or is paused when #QPL is wrong about it (http_activity, disc_state).
                asked = bool(self._source) or time.time() >= self.source_until
                rest = ("#QTK", "#QCE")
                replies = self.ip("#QPL", *((("#QIS",) if asked else ()) + rest), timeout=3, until=self.on_input)
                state, qis, (tk, ce) = replies[0], replies[1] if asked else None, replies[-2:]
                st["reachable"] = state is not None
                source = None
                if asked and state is not None:
                    source = self.keep_source(qis)
                    if qis is None:
                        tk, ce = self.ip(*rest, timeout=3)
                    elif source and source["id"]:
                        tk = ce = None
                st["source"] = source
                state = (state or "").replace("OK ", "", 1)
                if state and source and source["id"]:
                    # Another input than the player's own: the player plays nothing, whatever #QPL answers (PLAY on
                    # the digital inputs, HOME MENU on the HDMI ones).
                    state = self.INPUT
                if state in self.IDLE:
                    # IP control may be wrong (screen saver, a disc starting)
                    real, kind, _ = self.http_activity(tk)
                    if real == "UNKNOWN":         # keep what was shown before this unanswered check
                        previous = (self.status or {}).get("state")
                        real = previous if previous in ("PLAY", "PAUSE") else None
                    elif kind == "disc":
                        real = self.disc_state(ce)
                    if real:
                        state = real
                st["state"] = state or None
            except OSError:
                pass
            self.status, self.status_at = st, time.time()
            return st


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


def bridged(address):
    """A container's address on Docker's bridge (172.16.0.0/12, inside a container): the USB player cannot reach it."""
    try:
        return os.path.exists("/.dockerenv") and ipaddress.ip_address(address) in ipaddress.ip_network("172.16.0.0/12")
    except ValueError:
        return False


def page_address(host_header):
    """This server's address as the page reached it (its Host), when the address found by itself is a container's
    own (Docker's bridge): saved with the settings, it is the one the USB player and the OPPO reach (2026-12-01: the
    settings saved without it, the server told the player 172.17.0.3). None when not needed or not usable."""
    if not bridged(APP_ADDRESS):
        return None
    host = str(host_header or "").strip()
    host = host[1:host.index("]")] if host.startswith("[") and "]" in host else host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    if not host or host.startswith(("127.", "localhost")):
        return None
    try:
        ip = socket.gethostbyname(host)
    except OSError:
        return None
    return host if not bridged(ip) and not ip.startswith("127.") else None


if not APP_ADDRESS and SETTINGS["pi_host"]:
    # no address set: the one this service reaches the Pi from (right with the host's network; a bridged container
    # needs the address set)
    APP_ADDRESS = local_ip(SETTINGS["pi_host"].rpartition(":")[0] or SETTINGS["pi_host"])
    if not ENV("DLNA_BASE", ""):
        DLNA_BASE = "http://%s:%d" % (APP_ADDRESS, PORT)


OPPO = Oppo(OPPO_HOST)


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
LATER = Store("later.json", limit=500)       # "Listen later": [{"album": id, "at": time}], newest first (one list for the household)


HISTORY_LOCK = threading.Lock()


def later_ids():
    """The albums in the Listen later list, newest first (only ids; the time each was added stays on the server)."""
    return [x["album"] for x in LATER.get() if isinstance(x, dict) and isinstance(x.get("album"), str)]


def later_set(album_id, on):
    """Adds the album to Listen later (first) or takes it off. Idempotent; returns whether the list changed."""
    with HISTORY_LOCK:
        items = [x for x in LATER.get() if isinstance(x, dict)]
        present = any(x.get("album") == album_id for x in items)
        if bool(on) == present:
            return False
        rest = [x for x in items if x.get("album") != album_id]
        LATER.put(([{"album": album_id, "at": int(time.time())}] + rest) if on else rest)
        return True


def later_played(album_id, at=None):
    """An album that has been played leaves Listen later: playback started (at home), or a track finished (a phone's report).
    A report of a play from before the album was added (a phone catching up offline) leaves it in."""
    with HISTORY_LOCK:
        items = [x for x in LATER.get() if isinstance(x, dict)]
        keep = [x for x in items if x.get("album") != album_id or (at is not None and at < x.get("at", 0))]
        if len(keep) != len(items):
            LATER.put(keep)


def remember_played(album_id, at=None):
    """The album goes first in the listening history. `at` (a phone telling later what it played): put at its time, and
    an album already there at that time or later is left alone (the same report twice changes nothing); returns
    whether the history changed."""
    later_played(album_id, at)
    with HISTORY_LOCK:
        if at is None:
            HISTORY.put([{"album": album_id, "at": int(time.time())}] + [h for h in HISTORY.get() if h.get("album") != album_id])
            return True
        items = HISTORY.get()
        if any(h.get("album") == album_id and h.get("at", 0) >= at for h in items):
            return False
        items = [h for h in items if h.get("album") != album_id] + [{"album": album_id, "at": int(at)}]
        HISTORY.put(sorted(items, key=lambda h: -h.get("at", 0)))
        return True


# ------------------------------------------------------------------------------------ covers found online

COVERS_DIR = os.path.join(DATA_DIR, "covers")


class TvImages:
    """Images for the player's own TV page (the player patch's scene renderer draws them; it cannot blur, blend or
    round a corner): covers at the size a slot shows (the format badge drawn in, round for artists, logos on a light
    tile), and the page's background: the cover blurred and darkened with everything that does not move drawn in
    (glass panels, tabs, filters, buttons, format pills, the signal chain's chips and captions, the key hints), so
    that the renderer's few boxes and texts are left for what changes. Cached in DATA_DIR/tv.
    Keys: a<library album id>, p<library artist id>, t<Tidal image id> (cover, mix image, artist picture),
    r<radio station id> (its logo)."""
    DIR = os.path.join(DATA_DIR, "tv")
    W, H = 1920, 1080
    KEEP = 800                                  # files kept in DIR, the oldest removed
    lock = threading.Lock()
    layouts = {}                                # layout id -> shapes of a background (TvCanvas)
    fonts = {}

    @classmethod
    def source(cls, key, size=600):
        """Path of the full-size picture of a key, or None."""
        kind, ident = key[:1], key[1:]
        try:
            if kind == "a":
                album = LIB.album(ident)
                return Thumbs.path(album, 600)[0] if album and album.get("cover") else None
            if kind == "p":
                for name in ("custom.jpg", "photo.jpg"):
                    if os.path.isfile(Artists.path(ident, name)):
                        return Artists.path(ident, name)
                artist = LIB.artist(ident) or {}
                album = LIB.album(artist.get("cover") or "")
                return Thumbs.path(album, 600)[0] if album and album.get("cover") else None
            if kind == "t" and TIDAL_ENABLED:
                return TIDAL_CATALOG.cover_file(ident, "640" if size > 320 else "320")
            if kind == "T" and TIDAL_ENABLED and ident.isdigit():
                return TIDAL_CATALOG.album_cover_file(ident, "640" if size > 320 else "320")
            if kind == "r" and RADIO:
                return RADIO.logo(ident)[0]
            if kind == "o" and re.fullmatch(r"[0-9a-f]{16}", ident):          # Roon's cover (cached by RoonLink)
                path = ROON.cover_file(ident)
                return path if os.path.isfile(path) else None
        except Exception as ex:                   # noqa: BLE001 - no picture: the slot shows a plain box
            log("tv: no picture for", key, type(ex).__name__)
        return None

    @classmethod
    def _out(cls, name):
        os.makedirs(cls.DIR, exist_ok=True)
        return os.path.join(cls.DIR, name)

    @classmethod
    def _prune(cls):
        try:
            files = [os.path.join(cls.DIR, f) for f in os.listdir(cls.DIR)]
            if len(files) > cls.KEEP:
                for f in sorted(files, key=os.path.getmtime)[:len(files) - cls.KEEP]:
                    os.remove(f)
        except OSError:
            pass

    @classmethod
    def font(cls, size, weight=700, mono=False):
        """Inter Tight (or IBM Plex Mono) of the page, Pillow's own font without them."""
        key = (size, weight, mono)
        if key not in cls.fonts:
            image_font = importlib.import_module("PIL.ImageFont")
            try:
                f = image_font.truetype(os.path.join(HERE, "fonts", "plex-mono-500-latin.woff2" if mono else "inter-tight-latin.woff2"), size)
                if not mono:
                    try:
                        f.set_variation_by_axes([weight])
                    except Exception:             # noqa: BLE001 - a FreeType without variable fonts: its default weight
                        pass
            except Exception:                     # noqa: BLE001 - a Pillow that cannot read WOFF2
                try:
                    f = image_font.load_default(size=size)
                except TypeError:                 # an old Pillow: its small bitmap font
                    f = image_font.load_default()
            cls.fonts[key] = f
        return cls.fonts[key]

    @classmethod
    def measure(cls, text, size, weight=700, mono=False):
        """Width in pixels of a text drawn into a background."""
        Thumbs.ready.wait(5)
        if not Thumbs.PIL:
            return int(len(text) * size * (0.6 if mono else 0.55))
        with cls.lock:
            return int(cls.font(size, weight, mono).getlength(text))

    @classmethod
    def _badge(cls, im, text, size):
        """The format badge in the cover's bottom left corner (dark label, mono letters)."""
        image_draw = importlib.import_module("PIL.ImageDraw")
        k = size / 172.0
        f = cls.font(max(10, int(13 * k)), mono=True)
        w = int(f.getlength(text)) + int(14 * k)
        h = int(22 * k)
        x, y = int(8 * k), size - int(8 * k) - h
        colour = (185, 220, 255, 255) if re.search(r"[4-7]\.\d|ATMOS", text) else (255, 233, 168, 255) if "HI-RES" in text else (255, 255, 255, 255)
        layer = Thumbs.PIL.new("RGBA", im.size, (0, 0, 0, 0))
        d = image_draw.Draw(layer)
        d.rounded_rectangle((x, y, x + w, y + h), radius=int(6 * k), fill=(10, 10, 12, 200))
        d.text((x + w / 2, y + h / 2), text, font=f, fill=colour, anchor="mm")
        return Thumbs.PIL.alpha_composite(im.convert("RGBA"), layer)

    @classmethod
    def cover(cls, key, size, shape="", badge=""):
        """Path of a size x size picture for a slot: baseline JPEG, PNG with alpha when round (an artist)."""
        Thumbs.ready.wait(5)
        if not Thumbs.PIL:
            return None
        size = max(48, min(600, int(size)))
        src = cls.source(key, size)
        if not src or not os.path.isfile(src):
            return None
        sig = hashlib.md5(("%s|%d|%s|%s|%d" % (key, size, shape, badge, int(os.stat(src).st_mtime))).encode()).hexdigest()[:16]
        out = cls._out("c-%s.jpg" % sig)
        if os.path.exists(out):
            return out
        Image = Thumbs.PIL
        image_ops = importlib.import_module("PIL.ImageOps")
        image_draw = importlib.import_module("PIL.ImageDraw")
        try:
            with cls.lock, Image.open(src) as im:
                if shape == "logo":           # the whole logo on a light tile: logos are drawn for a light page
                    im = im.convert("RGBA")
                    inner = int(size * 0.84)
                    im.thumbnail((inner, inner), Image.LANCZOS)
                    tile = Image.new("RGBA", (size, size), (242, 242, 242, 255))
                    tile.alpha_composite(im, ((size - im.width) // 2, (size - im.height) // 2))
                    im = tile
                else:
                    im = image_ops.fit(im.convert("RGB"), (size, size), method=Image.LANCZOS)
                if badge:
                    im = cls._badge(im, badge, size)
                if shape == "round":              # a disc on the page's dark (the player's large PNG are not reliable)
                    mask = Image.new("L", (size * 4, size * 4), 0)
                    image_draw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
                    im = Image.composite(im.convert("RGB"), Image.new("RGB", (size, size), (14, 15, 19)), mask.resize((size, size), Image.LANCZOS))
                tmp = out + ".tmp"
                im.convert("RGB").save(tmp, "JPEG", quality=88, progressive=False, optimize=False)
                os.replace(tmp, out)
        except Exception as ex:                   # noqa: BLE001 - a logo Pillow cannot read (SVG…): no picture
            log("tv: picture failed for", key, type(ex).__name__)
            return None
        cls._prune()
        return out

    @classmethod
    def keyboard(cls, keys, cols, kw, kh, step_x, step_y):
        """The search page's on-screen keyboard (keys and their letters) as one PNG with alpha: the page has fewer
        boxes and texts than keys."""
        Thumbs.ready.wait(5)
        if not Thumbs.PIL:
            return None
        sig = hashlib.md5(("|".join(keys) + "%d%d%d%d%d" % (cols, kw, kh, step_x, step_y)).encode()).hexdigest()[:10]
        out = cls._out("kbd-%s.png" % sig)
        if os.path.exists(out):
            return out
        Image = Thumbs.PIL
        image_draw = importlib.import_module("PIL.ImageDraw")
        rows = (len(keys) + cols - 1) // cols
        im = Image.new("RGBA", ((cols - 1) * step_x + kw, (rows - 1) * step_y + kh), (0, 0, 0, 0))
        d = image_draw.Draw(im)
        with cls.lock:
            font = cls.font(32, 700)
        for k, c in enumerate(keys):
            x, y = (k % cols) * step_x, (k // cols) * step_y
            d.rounded_rectangle((x, y, x + kw, y + kh), radius=12, fill=(255, 255, 255, 30), outline=(255, 255, 255, 40), width=2)
            if c == "␣":
                d.line((x + kw // 2 - 16, y + kh // 2 + 8, x + kw // 2 + 16, y + kh // 2 + 8), fill=(255, 255, 255, 255), width=3)
                continue
            if c == "⌫":
                d.polygon(((x + kw // 2 - 18, y + kh // 2), (x + kw // 2 - 6, y + kh // 2 - 12), (x + kw // 2 + 18, y + kh // 2 - 12),
                           (x + kw // 2 + 18, y + kh // 2 + 12), (x + kw // 2 - 6, y + kh // 2 + 12)), outline=(255, 255, 255, 255), width=3)
                continue
            d.text((x + kw / 2, y + kh / 2), c, font=font, fill=(255, 255, 255, 255), anchor="mm")
        tmp = out + ".tmp"
        im.save(tmp, "PNG")
        os.replace(tmp, out)
        return out

    @classmethod
    def background(cls, key, layout):
        """Path of the 1920x1080 page background: this cover (none: plain) and a layout's shapes drawn in."""
        Thumbs.ready.wait(5)
        if not Thumbs.PIL:
            return None
        shapes = cls.layouts.get(layout)
        if shapes is None:
            return None
        src = cls.source(key) if key else None
        stamp = int(os.stat(src).st_mtime) if src and os.path.isfile(src) else 0
        out = cls._out("bg-%s.jpg" % hashlib.md5(("%s|%s|%d" % (key, layout, stamp)).encode()).hexdigest()[:16])
        if os.path.exists(out):
            return out
        Image = Thumbs.PIL
        image_filter = importlib.import_module("PIL.ImageFilter")
        image_draw = importlib.import_module("PIL.ImageDraw")
        image_ops = importlib.import_module("PIL.ImageOps")
        with cls.lock:
            base = None
            if src and stamp:
                try:
                    with Image.open(src) as im:
                        small = image_ops.fit(im.convert("RGB"), (240, 135), method=Image.BILINEAR)
                    small = small.filter(image_filter.GaussianBlur(9))
                    small = importlib.import_module("PIL.ImageEnhance").Color(small).enhance(1.45)
                    mean = importlib.import_module("PIL.ImageStat").Stat(small.convert("L")).mean[0]
                    if mean > 80:                     # a light picture (a white logo): darker, so the page reads
                        small = importlib.import_module("PIL.ImageEnhance").Brightness(small).enhance(80 / mean)
                    base = small.resize((cls.W, cls.H), Image.BICUBIC).convert("RGBA")
                except Exception:                 # noqa: BLE001 - a picture Pillow cannot read: the plain page
                    base = None
            if base is None:
                base = Image.new("RGBA", (cls.W, cls.H), (24, 26, 32, 255))
            # dark overall, evenly: the player's menu layer shows few shades, and a wide left-to-right darkening came out
            # as vertical bands on the TV
            base = Image.blend(base, Image.new("RGBA", (cls.W, cls.H), (8, 9, 12, 255)), 0.66)
            fills = Image.new("RGBA", (cls.W, cls.H), (0, 0, 0, 0))
            texts = Image.new("RGBA", (cls.W, cls.H), (0, 0, 0, 0))
            df, dt = image_draw.Draw(fills), image_draw.Draw(texts)
            for sh in shapes:
                kind = sh[0]
                if kind == "rr":
                    _, x, y, w, h, r, fill, outline, width = sh
                    df.rounded_rectangle((x, y, x + w, y + h), radius=r, fill=tuple(fill), outline=tuple(outline) if outline else None, width=width)
                elif kind == "line":
                    _, x1, y1, x2, y2, colour, width = sh
                    df.line((x1, y1, x2, y2), fill=tuple(colour), width=width)
                elif kind == "dot":
                    _, cx, cy, r, colour = sh
                    for g in range(3, 0, -1):         # a soft glow, then the dot
                        df.ellipse((cx - r - 3 * g, cy - r - 3 * g, cx + r + 3 * g, cy + r + 3 * g), fill=tuple(colour[:3]) + (18 * (4 - g),))
                    df.ellipse((cx - r, cy - r, cx + r, cy + r), fill=tuple(colour))
                elif kind == "tri":                   # ▶ of a play button
                    _, x, y, s, colour = sh
                    dt.polygon(((x, y - s), (x + s * 1.7, y), (x, y + s)), fill=tuple(colour))
                elif kind == "heart":
                    _, cx, cy, s, colour, full = sh
                    pts = [(cx + s * 16 * math.sin(a) ** 3 / 17, cy - s * (13 * math.cos(a) - 5 * math.cos(2 * a) - 2 * math.cos(3 * a) - math.cos(4 * a)) / 17)
                           for a in [i * math.pi / 30 for i in range(61)]]
                    dt.polygon(pts, fill=tuple(colour) if full else None, outline=tuple(colour), width=0 if full else 3)
                elif kind == "poly":
                    _, pts, colour, width = sh
                    dt.line([tuple(p) for p in pts] + [tuple(pts[0])], fill=tuple(colour), width=width)
                elif kind == "txt":
                    _, x, y, text, size, colour, weight, mono, anchor = sh
                    dt.text((x, y), text, font=cls.font(size, weight, mono), fill=tuple(colour), anchor=anchor)
            base = Image.alpha_composite(Image.alpha_composite(base, fills), texts).convert("RGB")
            tmp = out + ".tmp"
            base.save(tmp, "JPEG", quality=86, progressive=False, optimize=False)
            os.replace(tmp, out)
        cls._prune()
        return out


class TvCanvas:
    """One scene being laid out: the renderer's slots (24 images, 16 boxes and bars, 64 texts, 64 items) and the
    shapes drawn into its background image."""
    def __init__(self):
        self.lines, self.gets, self.items, self.shapes = [], {}, [], []
        self.n = {"img": 1, "box": 0, "txt": 0}        # image slot 0: the background, drawn first

    def img(self, x, y, w, h, name):
        if not name or self.n["img"] >= 24:
            return False
        self.lines.append("img %d %d %d %d %d %s" % (self.n["img"], x, y, w, h, name))
        self.n["img"] += 1
        return True

    def get(self, key, size, shape="", badge=""):
        """The scene's file name of a picture (by content: key, size, shape, badge)."""
        if not key:
            return None
        q = "s=%d" % size + ("&f=" + shape if shape else "") + ("&b=" + urllib.parse.quote(badge) if badge else "")
        name = "c-%s-%d.jpg" % (hashlib.md5(("%s?%s" % (key, q)).encode()).hexdigest()[:12], size)
        self.gets[name] = "/api/tv/img/cover/%s.jpg?%s" % (key, q)
        return name

    def cover(self, x, y, size, card, badge=True):
        """A card's picture, or a plain box without one."""
        name = self.get(card.get("img"), size, card.get("shape") or "", (card.get("badge") or "") if badge else "")
        if not self.img(x, y, size, size, name):
            self.box(x, y, size, size, "26ffffff")

    def box(self, x, y, w, h, colour, kind="box", r=0):
        """A box, or a bar (its width follows the clock); r: rounded corners (player patch 1.5, ignored before)."""
        if self.n["box"] < 16:
            self.lines.append("%s %d %d %d %d %d %s%s" % (kind, self.n["box"], x, y, w, h, colour, (" %d" % r) if r else ""))
            self.n["box"] += 1

    # The layout names fonts by the pixel size it wants (s0 20, s1 24, s2 30, d0 24, d1 30, d2 36, b0 40, b1 48, b2 60);
    # the player's own fonts are larger than their names suggest (measured on the TV, as Inter Tight sizes: s0 19, s1 26,
    # s2 33, d0 36, d1 41, d2 50, b0 28, b1 50, b2 66): each name goes to the player's font closest to the size wanted.
    FONTS = {"s0": "s0", "s1": "s1", "s2": "s2", "d0": "s1", "d1": "s2", "d2": "d0", "b0": "d1", "b1": "b1", "b2": "b2"}

    def txt(self, x, y, w, h, font, colour, text, align="l"):
        font = self.FONTS.get(font, font)
        text = TvScene.esc(text)
        if self.n["txt"] < 64 and text:
            self.lines.append("txt %d %d %d %d %d %s %s %s %s" % (self.n["txt"], x, y, w, h, font, colour, align, text))
            self.n["txt"] += 1

    def item(self, x, y, w, h, name, style=""):
        """A place the focus goes. style: "" the white frame (covers), "f" a light fill under the item's texts (rows,
        buttons, keys: player patch 1.5), "n" nothing (the tabs: the scene draws their focus)."""
        if len(self.items) < 64:
            self.items.append("item %d %d %d %d %s%s" % (x, y, w, h, name, (" " + style) if style else ""))

    # -- the background's shapes (colours as (r, g, b, a))
    def rr(self, x, y, w, h, r, fill, outline=None, width=2):
        self.shapes.append(("rr", x, y, w, h, r, fill, outline, width))

    def text(self, x, y, text, size, colour=(255, 255, 255, 255), weight=700, mono=False, anchor="lm"):
        self.shapes.append(("txt", x, y, text, size, colour, weight, mono, anchor))

    def button(self, x, y, w, label, name, play=False):
        """A rounded button drawn in, its label (▶ drawn), and its item."""
        self.rr(x, y, w, 62, 31, (255, 255, 255, 30))
        if play:
            tw = TvImages.measure(label, 27)
            self.shapes.append(("tri", x + (w - tw - 26) // 2, y + 31, 9, (255, 255, 255, 255)))
            self.text(x + (w - tw - 26) // 2 + 26, y + 31, label, 27)
        else:
            self.text(x + w // 2, y + 31, label, 27, anchor="mm")
        self.item(x, y, w, 62, name, "f")                         # a capsule over the drawn button

    def chips(self, x, y, chips, current, prefix, min_centre=0):
        """Filter chips drawn in (the current one in a light pill), each an item. The row starts where the first chip's
        centre is at least min_centre: the player's nearest-item rule would otherwise take that chip for "left" from
        the first column of the list below (the chips' centres must all lie right of the first column's centres)."""
        for i, (label, count) in enumerate(chips):
            w = 40 + TvImages.measure(label, 23) + (9 + TvImages.measure(str(count), 19, 500) if count is not None else 0)
            if i == 0:
                x = max(x, min_centre - w // 2)
            if i == current:
                self.rr(x, y, w, 46, 23, (255, 255, 255, 40))
            self.text(x + 20, y + 23, label, 23, (255, 255, 255, 255 if i == current else 180))
            if count is not None:
                self.text(x + w - 20, y + 24, str(count), 19, (255, 255, 255, 115), 500, anchor="rm")
            self.item(x, y, w, 46, "%s-%d" % (prefix, i), "f")
            x += w + 12

    def pills(self, x, y, pills):
        """Format pills drawn in: (text, style) with style "" | "hr" (yellow) | "ok" (green)."""
        colours = {"": ((169, 208, 232, 115), (207, 230, 245, 255)), "hr": ((255, 214, 102, 140), (255, 227, 154, 255)),
                   "ok": ((127, 227, 160, 140), (159, 240, 184, 255))}
        for text, style in pills:
            w = 28 + TvImages.measure(text, 18, mono=True)
            line, colour = colours.get(style, colours[""])
            self.rr(x, y, w, 38, 8, (18, 22, 30, 150), line, 2)
            self.text(x + w // 2, y + 19, text, 18, colour, mono=True, anchor="mm")
            x += w + 12
        return x

    def background(self, key):
        """The background's image slot (slot 0): this cover and the shapes laid out so far."""
        layout = hashlib.md5(json.dumps(self.shapes, ensure_ascii=False).encode()).hexdigest()[:12]
        TvImages.layouts[layout] = self.shapes
        if len(TvImages.layouts) > 300:
            for k in list(TvImages.layouts)[:100]:
                TvImages.layouts.pop(k, None)
        name = "bg-%s.jpg" % hashlib.md5(("%s|%s" % (key, layout)).encode()).hexdigest()[:12]
        self.gets[name] = "/api/tv/img/bg/%s.jpg?l=%s" % (key or "none", layout)
        return name


class TvScene:
    """The player's own TV page (player patch 1.4+, a generic scene renderer): this server lays the whole page out
    and the page draws it (scene format: player/omenu/scene.md of OPPO DAC 7.1). Left: browsing (home rows, library
    grid with filters and an A–Z column, artists, Tidal rows, radios, search with an on-screen keyboard, album,
    playlist and artist pages); right: what plays; bottom: the signal chain. The page moves the focus frame between
    items itself and tells it here (key "focus"); every other key comes here too (POST /api/tv/key)."""
    lock = threading.Lock()
    TABS = ("home", "library", "tidal", "radios", "search")
    T = {"fr": {"home": "Accueil", "library": "Bibliothèque", "tidal": "Tidal", "radios": "Radios", "search": "Recherche",
                "recent": "Écoutés récemment", "added": "Ajoutés récemment", "mch": "Multicanal 5.1 / 7.1", "sacd": "SACD",
                "hires": "Hi-res", "again": "Redécouvrir", "mixes": "Tidal · mes mixes", "now": "EN COURS", "track": "PISTE",
                "next": "À suivre", "nothing": "Rien en cours", "start": "Choisis un album à gauche", "play": "Lecture",
                "pause": "Pause", "source": "SOURCE", "usb": "LECTEUR USB", "dac_usb": "USB DAC", "dac": "DAC", "amp": "AMPLI",
                "native": "● NATIF", "converted": "● CONVERTI", "btn_play": "Lire", "btn_shuffle": "Aléatoire", "area_mch": "Multicanal %s", "area_st": "Stéréo 2.0",
                "btn_queue": "+ À la file", "btn_all": "Tout lire", "btn_radio": "Radio de l'artiste", "btn_top": "Titres populaires",
                "tracks": "pistes", "titles": "titres", "albums": "albums", "album": "album", "all": "Tout", "multi": "Multicanal",
                "added_f": "Ajoutés", "artists": "Artistes", "sort_artist": "Tri : artiste A–Z", "sort_name": "Tri : nom A–Z",
                "sort_added": "Tri : date d'ajout", "t_mixes": "Mes mixes", "t_new": "Nouveautés", "t_albums": "Albums favoris",
                "t_hires": "Hi-res", "t_playlists": "Playlists", "t_artists": "Artistes favoris", "mix": "Mix Tidal",
                "playlist": "Playlist Tidal", "tidal_artist": "Artiste Tidal", "tidal_state": "TIDAL · CONNECTÉ · %s",
                "tidal_off": "Tidal n'est pas connecté : connecte-le dans OPPO Music (Réglages)", "loading": "Chargement…",
                "unavailable": "Indisponible pour le moment", "r_fav": "Favoris", "r_rf": "Radio France", "r_lossless": "Sans perte",
                "r_jazz": "Jazz", "no_radio": "Aucune radio favorite (ajoute-les dans OPPO Music)", "fav_on": "Dans tes favoris",
                "type": "Tape quelques lettres", "results": "Résultats · bibliothèque, Tidal, radios", "none": "Aucun résultat",
                "k_artist": "Artiste", "k_album": "Album", "k_tidal": "Tidal", "k_radio": "Radio", "group": "Groupe",
                "person": "Artiste", "since": "depuis %s", "here": "%d albums ici", "no_bio": "", "albums_h": "Albums",
                "albums_t": "Albums sur Tidal", "keys": "Lecture/pause, morceau suivant/précédent : partout",
                "quit_playing": "Accueil : quitter (arrête la musique)", "oppo_setup": "Réglages de l'OPPO",
                "h_rows": "OK : ouvrir", "h_library": "OK : ouvrir · en fin de rangée, flèche droite : lettres A–Z",
                "h_album": "OK : lire · Retour : revenir", "h_artist": "OK : lire, ouvrir · Retour : revenir",
                "h_radios": "OK : écouter", "h_search": "OK : taper · flèche droite : résultats"},
         "en": {"home": "Home", "library": "Library", "tidal": "Tidal", "radios": "Radios", "search": "Search",
                "recent": "Recently played", "added": "Recently added", "mch": "Multichannel 5.1 / 7.1", "sacd": "SACD",
                "hires": "Hi-res", "again": "Rediscover", "mixes": "Tidal · my mixes", "now": "NOW PLAYING", "track": "TRACK",
                "next": "Up next", "nothing": "Nothing playing", "start": "Pick an album on the left", "play": "Playing",
                "pause": "Paused", "source": "SOURCE", "usb": "USB PLAYER", "dac_usb": "USB DAC", "dac": "DAC", "amp": "AMP",
                "native": "● NATIVE", "converted": "● CONVERTED", "btn_play": "Play", "btn_shuffle": "Shuffle", "area_mch": "Multichannel %s", "area_st": "Stereo 2.0",
                "btn_queue": "+ Queue", "btn_all": "Play all", "btn_radio": "Artist radio", "btn_top": "Top tracks",
                "tracks": "tracks", "titles": "tracks", "albums": "albums", "album": "album", "all": "All", "multi": "Multichannel",
                "added_f": "Added", "artists": "Artists", "sort_artist": "Sorted by artist A–Z", "sort_name": "Sorted by name A–Z",
                "sort_added": "Sorted by date added", "t_mixes": "My mixes", "t_new": "New releases", "t_albums": "Favourite albums",
                "t_hires": "Hi-res", "t_playlists": "Playlists", "t_artists": "Favourite artists", "mix": "Tidal mix",
                "playlist": "Tidal playlist", "tidal_artist": "Tidal artist", "tidal_state": "TIDAL · CONNECTED · %s",
                "tidal_off": "Tidal is not connected: connect it in OPPO Music (Settings)", "loading": "Loading…",
                "unavailable": "Unavailable for now", "r_fav": "Favourites", "r_rf": "Radio France", "r_lossless": "Lossless",
                "r_jazz": "Jazz", "no_radio": "No favourite radio yet (add them in OPPO Music)", "fav_on": "In your favourites",
                "type": "Type a few letters", "results": "Results · library, Tidal, radios", "none": "No result",
                "k_artist": "Artist", "k_album": "Album", "k_tidal": "Tidal", "k_radio": "Radio", "group": "Group",
                "person": "Artist", "since": "since %s", "here": "%d albums here", "no_bio": "", "albums_h": "Albums",
                "albums_t": "Albums on Tidal", "keys": "Play/pause, next/previous track: anywhere",
                "quit_playing": "Home: leave (stops the music)", "oppo_setup": "OPPO settings",
                "h_rows": "OK: open", "h_library": "OK: open · at the end of a row, right: letters A–Z",
                "h_album": "OK: play · Return: back", "h_artist": "OK: play, open · Return: back",
                "h_radios": "OK: listen", "h_search": "OK: type · right: results"}}
    KEYS = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") + ["␣", "⌫"]
    AZ = list("#ABCDEFGHIJKLMNOPQRSTUVWXYZ")
    WHITE, GREY = (255, 255, 255, 255), (255, 255, 255, 150)
    state = {"section": "home", "focus": None, "stack": [], "rows": {}, "lib": {"f": 0, "sel": 0}, "rad": {"f": 0, "sel": 0}, "q": ""}
    slow, pending = {}, set()
    lists = {}
    lang = "fr"

    # ---- data ------------------------------------------------------------------------------------------------
    @staticmethod
    def esc(text, n=120):
        text = re.sub(r"[\U00010000-\U0010FFFF️]", "", str(text or ""))      # no emoji in the player's fonts
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) > n:
            text = text[:n - 1].rstrip() + "…"
        while len(text.encode("utf-8")) > 190:                 # the page takes 199 bytes at most
            text = text[:-2].rstrip() + "…"
        return text

    @staticmethod
    def badge(a):
        lay = (a.get("layouts") or [""])[0] or ""
        return ("%s %s" % (a.get("format") or "", lay)).strip()

    @classmethod
    def later(cls, key, fn, ttl=900):
        """A slow lookup (Tidal, the radio directory) kept off the scene: its last value (None before the first,
        {"error": …} when it failed), looked up again in the background once ttl seconds old."""
        hit = cls.slow.get(key)
        if (not hit or time.time() - hit[0] > ttl) and key not in cls.pending:
            cls.pending.add(key)

            def run():
                try:
                    value, at = fn(), time.time()
                except Exception as ex:          # noqa: BLE001 - shown as unavailable, tried again in a minute
                    log("tv:", key, "unavailable:", type(ex).__name__, str(ex)[:80])
                    value, at = {"error": str(ex)[:40] or type(ex).__name__}, time.time() - ttl + 60
                cls.slow[key] = (at, value)
                cls.pending.discard(key)
                if len(cls.slow) > 200:
                    for k in sorted(cls.slow, key=lambda k: cls.slow[k][0])[:50]:
                        cls.slow.pop(k, None)
            threading.Thread(target=run, daemon=True).start()
        return hit[1] if hit else None

    @staticmethod
    def multi(a):
        return any((x or "").startswith(("4", "5", "6", "7")) for x in a.get("layouts") or [])

    @classmethod
    def albums(cls):
        with LIB.lock:
            return list(LIB.albums.values())

    @classmethod
    def lib_card(cls, a):
        return {"kind": "lib", "id": a["id"], "img": ("a" + a["id"]) if a.get("cover") else None, "title": a.get("title"),
                "sub": a.get("artist"), "badge": cls.badge(a), "year": a.get("year"), "letter": a.get("artist")}

    @staticmethod
    def tidal_img(url):
        m = re.search(r"/api/tidal/cover/([A-Za-z0-9-]{1,40})", url or "")
        return ("t" + m.group(1)) if m else None

    @classmethod
    def tidal_card(cls, a):
        q = a.get("quality")
        return {"kind": "tidal", "id": str(a["id"]), "img": cls.tidal_img(a.get("cover")), "title": a.get("title"), "sub": a.get("artist"),
                "badge": "ATMOS" if a.get("atmos") else "HI-RES" if q == "hires" else "16/44" if q == "lossless" else "", "year": a.get("year")}

    @classmethod
    def card(cls, kind, x, t):
        if kind == "mix":
            return {"kind": "mix", "id": str(x["id"]), "img": cls.tidal_img(x.get("cover")), "title": x.get("title"), "sub": t["mix"]}
        if kind == "pl":
            return {"kind": "pl", "id": str(x["id"]), "img": cls.tidal_img(x.get("cover")), "title": x.get("title"),
                    "sub": "%s %s" % (x.get("tracks") or 0, t["titles"])}
        if kind == "artist":
            n = len(x.get("albums") or [])
            return {"kind": "artist", "id": x["id"], "img": "p" + x["id"], "shape": "round", "title": x.get("name"),
                    "sub": "%d %s" % (n, t["albums"] if n > 1 else t["album"]), "letter": x.get("name")}
        if kind == "tartist":
            return {"kind": "tartist", "id": str(x["id"]), "img": cls.tidal_img(x.get("picture")), "shape": "round", "title": x.get("name"),
                    "sub": t["tidal_artist"]}
        if kind == "radio":
            return {"kind": "radio", "id": x.get("id"), "img": ("r" + x["id"]) if x.get("id") and x.get("logo") else None, "shape": "logo",
                    "title": x.get("name"), "sub": " · ".join(v for v in (x.get("label"), x.get("country"), (x.get("tags") or [""])[0]) if v),
                    "station": x}
        return cls.lib_card(x)

    @classmethod
    def home_rows(cls, t):
        albums = [a for a in cls.albums() if a.get("cover")]
        by_id = {a["id"]: a for a in albums}
        recent = [by_id[h["album"]] for h in HISTORY.get() if h.get("album") in by_id]
        added = sorted(albums, key=lambda a: -(a.get("added") or 0))
        seen = {a["id"] for a in recent[:30]}
        again = sorted((a for a in albums if a["id"] not in seen), key=lambda a: hashlib.md5((a["id"] + time.strftime("%Y%m%d")).encode()).hexdigest())
        rows = [(t["recent"], recent), (t["added"], added), (t["mch"], [a for a in albums if cls.multi(a)]),
                (t["sacd"], [a for a in albums if a.get("format") == "SACD"]), (t["hires"], [a for a in albums if a.get("hires")]),
                (t["again"], again)]
        out = [(title, len(items), [cls.lib_card(a) for a in items[:60]]) for title, items in rows if items]
        home = cls.tidal_home()
        if isinstance(home, dict) and home.get("mixes"):
            out.insert(min(5, len(out)), (t["mixes"], len(home["mixes"]), [cls.card("mix", m, t) for m in home["mixes"]]))
        return out

    @classmethod
    def tidal_home(cls):
        if not TIDAL_ENABLED or not TIDAL.status().get("connected"):
            return None
        return cls.later("tidal:home", TIDAL_CATALOG.home, 900)

    @classmethod
    def tidal_rows(cls, t, home):
        c = home.get("counts") or {}
        rows = [(t["t_mixes"], None, [cls.card("mix", x, t) for x in home.get("mixes") or []]),
                (t["t_new"], None, [cls.tidal_card(a) for a in (home.get("newReleases") or [])[:60]]),
                (t["t_albums"], c.get("albums"), [cls.tidal_card(a) for a in (home.get("albums") or [])[:60]]),
                (t["t_hires"], None, [cls.tidal_card(a) for a in (home.get("hires") or [])[:60]]),
                (t["t_playlists"], c.get("playlists"), [cls.card("pl", x, t) for x in home.get("playlists") or []]),
                (t["t_artists"], c.get("artists"), [cls.card("tartist", x, t) for x in (home.get("artists") or [])[:60]])]
        return [(title, n or len(items), items) for title, n, items in rows if items]

    @classmethod
    def library_items(cls, flt, t):
        """Cards of a library filter: all, SACD, multichannel, hi-res, added (newest first), artists."""
        stamp = (len(LIB.albums), getattr(LIB, "scanned_at", None), cls.lang)
        hit = cls.lists.get(flt)
        if hit and hit[0] == stamp:
            return hit[1]
        if flt == 5:
            with LIB.lock:
                artists = [dict(a) for a in LIB.artists]
            items = [cls.card("artist", a, t) for a in sorted(artists, key=lambda a: cls.sort_key(a.get("name")))]
        else:
            albums = cls.albums()
            if flt == 1:
                albums = [a for a in albums if a.get("format") == "SACD"]
            elif flt == 2:
                albums = [a for a in albums if cls.multi(a)]
            elif flt == 3:
                albums = [a for a in albums if a.get("hires")]
            if flt == 4:
                albums.sort(key=lambda a: -(a.get("added") or 0))
            else:
                albums.sort(key=lambda a: (cls.sort_key(a.get("artist")), a.get("year") or 0, fold(a.get("title") or "")))
            items = [cls.lib_card(a) for a in albums]
        cls.lists[flt] = (stamp, items)
        return items

    @classmethod
    def _stripped(cls, text):
        return fold(re.sub(r"^(the|les?|la) ", "", (text or "").lower())).lstrip("[(\"' .").upper()

    @classmethod
    def letter(cls, card):
        s = cls._stripped(card.get("letter"))
        return s[:1] if s[:1].isalpha() and s[:1] in cls.AZ else "#"

    @classmethod
    def sort_key(cls, name):
        """Order of the library: the A-Z bar's own (names without a letter first, then by the name minus its article and
        leading punctuation), so that every letter's cards are together and the bar can jump to the first of them."""
        s = cls._stripped(name)
        return (0 if cls.letter({"letter": name}) == "#" else 1, s)

    @classmethod
    def radio_list(cls, f):
        """Stations (as the page shows them) of a radio filter: favourites, Radio France, lossless, jazz."""
        if not RADIO:
            return []
        if f == 0:
            return [RADIO.view(s) for s in RADIO.favorites]
        got = cls.later("radio:%d" % f, {1: lambda: [RADIO.view(s) for s in RADIO.radio_france()],
                                         2: lambda: [RADIO.view(s) for s in RADIO.ranked(RADIO.lossless(), 60)],
                                         3: lambda: RADIO.tag("jazz", True)[:60]}[f], 3600 * 6)
        return got

    @classmethod
    def search(cls, q, t):
        """Cards found for q: library artists and albums at once, Tidal albums and radios when looked up."""
        fq = fold(q.strip())
        if not fq:
            return []
        out = []
        with LIB.lock:
            artists = [dict(a) for a in LIB.artists if fq in fold(a.get("name") or "")]
        for a in sorted(artists, key=lambda a: not fold(a.get("name") or "").startswith(fq))[:2]:
            c = cls.card("artist", a, t)
            c["kind_label"] = "%s · %s" % (t["k_artist"], c["sub"])
            out.append(c)
        hits = [a for a in cls.albums() if fq in fold((a.get("title") or "") + " " + (a.get("artist") or ""))]
        for a in sorted(hits, key=lambda a: (not fold(a.get("artist") or "").startswith(fq), fold(a.get("artist") or ""), a.get("year") or 0))[:4]:
            c = cls.lib_card(a)
            c["kind_label"] = " · ".join(x for x in (t["k_album"], a.get("artist"), cls.badge(a)) if x)
            out.append(c)
        if len(fq) >= 3:
            def look():
                found = {"tidal": [], "radios": []}
                if TIDAL_ENABLED and TIDAL.status().get("connected"):
                    try:
                        found["tidal"] = (TIDAL_CATALOG.search(q) or {}).get("albums") or []
                    except Exception as ex:      # noqa: BLE001 - Tidal unavailable: the library's results
                        log("tv: Tidal search failed:", type(ex).__name__)
                if RADIO:
                    found["radios"] = RADIO.search(q)
                return found
            more = cls.later("search:" + fq, look, 600)
            if isinstance(more, dict) and "error" not in more:
                for a in more["tidal"][:2]:
                    c = cls.tidal_card(a)
                    c["kind_label"] = " · ".join(x for x in (t["k_tidal"], a.get("artist"), "Hi-Res" if a.get("quality") == "hires" else "") if x)
                    out.append(c)
                for st in more["radios"][:2]:
                    c = cls.card("radio", st, t)
                    c["kind_label"] = "%s · %s" % (t["k_radio"], st.get("label") or "")
                    out.append(c)
        return out[:8]

    @classmethod
    def page_data(cls, page, t):
        """What an album, mix or playlist page shows: {title, artist, meta, pills, tracks: [(title, sub, seconds)],
        img, info, fav} — None while Tidal answers, {"error"} when it cannot."""
        kind, ident = page["kind"], page["id"]
        if kind == "lib":
            a = LIB.album(ident)
            if not a:
                return {"error": "not_found"}
            tracks = disc_tracks(a, 0) if a.get("discs") else a.get("tracks") or []
            lay = (a.get("layouts") or ["2.0"])[0] or "2.0"
            pills = [(a.get("format") or "", ""), (lay, "ok" if cls.multi(a) else "")]
            if a.get("format") in ("SACD", "DSD"):
                pills.append(("DSD64", ""))
            if a.get("hires"):
                pills.append(("HI-RES", "hr"))
            if a.get("dr"):
                pills.append(("DR %s" % a["dr"], ""))
            total = sum(int(x.get("duration") or 0) for x in tracks)
            return {"title": a.get("title"), "artist": a.get("artist"), "meta": " · ".join(str(x) for x in (a.get("year"), a.get("genre")) if x),
                    "pills": [p for p in pills if p[0]], "img": "a" + a["id"] if a.get("cover") else None,
                    "tracks": [(x.get("title") or "", "", x.get("duration")) for x in tracks],
                    "info": ["%d %s · %s" % (len(tracks), t["tracks"], cls.hm(total)), " · ".join(x for x in (a.get("genre"), ("DR %s" % a["dr"]) if a.get("dr") else "") if x)],
                    "fav": a["id"] in FAVORITES.get()}
        if not TIDAL_ENABLED:
            return {"error": "tidal_off"}
        what = {"tidal": "album", "mix": "mix", "pl": "playlist"}[kind]
        d = cls.later("tidal:%s:%s" % (what, ident), lambda: getattr(TIDAL_CATALOG, what)(ident), 1800)
        if not isinstance(d, dict) or "error" in d:
            return d
        items = d.get("items") or []
        total = sum(int(x.get("duration") or 0) for x in items)
        if kind == "tidal":
            pills = [("TIDAL", ""), ("HI-RES", "hr") if d.get("quality") == "hires" else ("16/44", "")] + ([("ATMOS", "")] if d.get("atmos") else [])
            artist, meta = d.get("artist"), " · ".join(str(x) for x in (d.get("year"), "Tidal") if x)
        else:
            pills = [("TIDAL", ""), ("MIX" if kind == "mix" else "PLAYLIST", "")]
            artist = t["mix"] if kind == "mix" else (d.get("creator") or t["playlist"])
            meta = d.get("sub") or d.get("description") or ""
        return {"title": d.get("title"), "artist": artist, "meta": meta, "pills": pills,
                "img": cls.tidal_img(d.get("cover600") or d.get("cover")),
                "tracks": [(x.get("title") or "", "" if kind == "tidal" else x.get("artist") or "", x.get("duration")) for x in items],
                "info": ["%d %s · %s" % (len(items), t["tracks"], cls.hm(total)), "Tidal"], "fav": bool(d.get("favorite")) if kind != "mix" else None}

    @staticmethod
    def sacd_areas(page):
        """{"mch": channels, "now": "mch"|"stereo"} for a library disc image with both areas, else None."""
        a = LIB.album(page["id"]) if page["kind"] == "lib" else None
        toc = sacd_toc(os.path.join(MUSIC_ROOT, a["dir"], a["discs"][0]["file"])) if a and a.get("discs") else None
        if not toc or "mch" not in toc.get("names", []) or "2ch" not in toc["names"]:
            return None
        fmt = toc["areas"][toc["names"].index("mch")]
        return {"mch": fmt.get("channels") or "5.1", "now": PI.area if PI and PI.area == "stereo" else "mch"}

    @staticmethod
    def hm(seconds):
        m = int(round((seconds or 0) / 60))
        return "%d h %02d" % (m // 60, m % 60) if m >= 60 else "%d min" % m

    # ---- the scene ---------------------------------------------------------------------------------------------
    @classmethod
    def build(cls, lang):
        cls.lang = lang
        t = cls.T.get(lang) or cls.T["en"]
        s = cls.state
        cls.settle()
        cv = TvCanvas()
        st = PI.status() if PI else {}
        playing = st.get("state") in ("PLAY", "PAUSE")
        now_album = LIB.album((st.get("album") or {}).get("id") or "") if playing else None
        page = s["stack"][-1] if s["stack"] else None
        sec = s["section"]

        # glass panels and the top bar
        cv.rr(40, 30, 1840, 100, 50, (255, 255, 255, 20), (255, 255, 255, 34))
        cv.rr(1340, 160, 540, 770, 28, (255, 255, 255, 20), (255, 255, 255, 34))
        cv.text(80, 80, "OPPO Music", 40, cls.WHITE, 800)
        # The tabs' pill and labels are native boxes / texts (the background must not change while the focus moves along
        # the tabs: the player would download and decode a full-screen JPEG for each step). The button's drawn shape never
        # changes (its focus is the item's own capsule).
        foc = s.get("focus") or ""
        on_tabs = foc.startswith("tab-")
        x = 360
        spans = []
        for i, k in enumerate(cls.TABS):
            w = 48 + TvImages.measure(t[k], 32)
            spans.append((x, w))
            cv.item(x, 52, w, 56, "tab-%d" % i, "o")   # the patch's own capsule ring (style o, patch 1.5), at once
            x += w + 20
        cur = cls.TABS.index(sec)
        cv.box(spans[cur][0], 52, spans[cur][1], 56, "24ffffff", "box", 28)          # the current tab, faint
        fi = int(foc[4:]) if on_tabs and foc[4:].isdigit() and int(foc[4:]) < len(cls.TABS) else None
        # the focused tab: the patch's own ring (no style) moves with the arrow, before any new scene; its label
        # colour does not depend on the focus either, so a move along the tabs changes nothing in the scene (204, no
        # redraw) until the section follows (a pill drawn here would follow only once the server answered)
        for i, k in enumerate(cls.TABS):
            colour = "ffffffff" if i == cur else "b4ffffff"
            cv.txt(spans[i][0], 52, spans[i][1], 56, "s2", colour, t[k], "c")
        w = 44 + TvImages.measure(t["oppo_setup"], 24, 600)        # OPPO's own settings (over the USB input too)
        cv.rr(1850 - w, 56, w, 48, 24, (255, 255, 255, 26))
        cv.text(1850 - w // 2, 80, t["oppo_setup"], 24, (255, 255, 255, 190), 600, anchor="mm")
        cv.item(1850 - w, 56, w, 48, "btn-osetup", "f")

        # browsing area
        if page and page["t"] == "album":
            bg_key, hint = cls.album_page(cv, page, t, st, now_album), "h_album"
        elif page:
            bg_key, hint = cls.artist_page(cv, page, t), "h_artist"
        else:
            bg_key = cls.now_key(st, now_album)[0]
            hint = {"home": "h_rows", "tidal": "h_rows", "library": "h_library", "radios": "h_radios", "search": "h_search"}[sec]
            if sec == "home":
                cls.rows(cv, "h", cls.home_rows(t), t)
            elif sec == "tidal":
                home = cls.tidal_home()
                if home is None and not (TIDAL_ENABLED and TIDAL.status().get("connected")):
                    cv.txt(80, 160, 1200, 44, "d1", "b0ffffff", t["tidal_off"])
                elif not isinstance(home, dict) or "error" in home:
                    cv.txt(80, 160, 1200, 44, "d1", "b0ffffff", t["loading"] if home is None else t["unavailable"])
                else:
                    cv.txt(640, 148, 480, 36, "s0", "ccffe9a8", t["tidal_state"] % (TIDAL.status().get("country") or ""), "r")
                    cls.rows(cv, "t", cls.tidal_rows(t, home), t)
            elif sec == "library":
                cls.library(cv, t)
            elif sec == "radios":
                bg_key = cls.radios(cv, t) or bg_key
            else:
                cls.search_page(cv, t)
        cls.now_panel(cv, st, now_album, t)
        cls.chain(cv, st, t)
        cls.hints(cv, t, t[hint] + (("   ·   " + t["quit_playing"]) if playing else ""))
        cv.lines.insert(0, "img 0 0 0 1920 1080 %s" % cv.background(bg_key))

        names = [i.split()[5] for i in cv.items]          # "item x y w h name [style]"
        focus = s.get("focus")
        if focus not in names:              # an arrow went past the end, or the list changed: the cursor's item
            m = re.fullmatch(r"([ht])\d+-\d+|(g|rad|trk|al)-\d+", focus or "")
            if m and m.group(1) and m.group(1) in s["rows"]:
                cur = s["rows"][m.group(1)]
                focus = "%s%d-%d" % (m.group(1), cur["r"], cur["c"].get(cur["r"], 0))
            elif m and m.group(2):
                n = {"g": s["lib"]["sel"], "rad": s["rad"]["sel"], "trk": (page or {}).get("sel", 0), "al": (page or {}).get("ac", 0)}[m.group(2)]
                focus = "%s-%d" % (m.group(2), n)
        if focus not in names:              # the section's first card (a page still loading keeps the one asked)
            first = [n for n in names if re.match(r"(g|rad|trk|res)-|[ht]\d|btn-", n)] or [n for n in names if not n.startswith("tab-")] or names
            focus = first[0] if first else None
            if s.get("focus") is None:
                s["focus"] = focus
                cls.kick += 1
        back = "server"                     # RETURN: the server decides (patch 1.5: "exit" back to Home when nothing plays)
        # focus (player patch 1.5): covers a rounded white ring, rows / buttons / chips a light capsule under their texts
        body = ["section " + sec, "return " + back, "hl ffffffff 5", "hlfill 40ffffff", "hlround 40", "hlring 14"]
        body += ["get %s %s" % (n, u) for n, u in cv.gets.items()] + cv.lines + cv.items
        if playing and st.get("elapsed") is not None and st.get("duration"):
            body.append("time %d %d %d" % (st["elapsed"], int(st["duration"]), 1 if st.get("state") == "PLAY" else 0))
        if focus:
            body.append("focus " + focus)
        if time.time() - cls.exit_at < 10:            # player patch 1.5: once per token
            body.append("exit %d" % int(cls.exit_at))
        if time.time() - cls.setup_at < 10:
            body.append("setup %d" % int(cls.setup_at))
        if time.time() - cls.reopen_at < 30:          # the helper reads it even with the page closed
            body.append("reopen %d" % int(cls.reopen_at))
        # The version ignores "focus" when it is only where the page already put it (every arrow would otherwise be a new
        # scene: the page redraws everything and the helper rewrites scene.txt, for a frame that is already there).
        mine = focus == s.get("focus")
        version = hashlib.md5(("\n".join(b for b in body if not b.startswith("time ") and not (mine and b.startswith("focus ")))
                               + "\n%d" % cls.kick).encode()).hexdigest()[:12]
        return "scene %s\n%s\n" % (version, "\n".join(body)), version

    @classmethod
    def rows(cls, cv, prefix, rows, t):
        """Rows of covers (home, Tidal): 3 rows shown, 6 covers each, the focused one kept inside."""
        if not rows:
            return
        cur = cls.state["rows"].setdefault(prefix, {"r": 0, "c": {}})
        r = cur["r"] = max(0, min(cur["r"], len(rows) - 1))
        first = max(0, min(r - 1, len(rows) - 3))
        for j, (title, count, cards) in enumerate(rows[first:first + 3]):
            ri, y = first + j, 152 + j * 252
            c0 = cur["c"][ri] = max(0, min(cur["c"].get(ri, 0), len(cards) - 1))
            start = max(0, min(c0 - 3, len(cards) - 6))
            cv.txt(80, y - 4, 560, 40, "d1", "ffffffff", "%s  %d" % (title, count))
            for k, c in enumerate(cards[start:start + 6]):
                cx = 80 + k * 205
                cv.cover(cx, y + 42, 172, c)
                cv.txt(cx, y + 218, 172, 28, "s0", "e6ffffff", c.get("title"), "c" if c.get("shape") == "round" else "l")
                cv.item(cx, y + 42, 172, 172, "%s%d-%d" % (prefix, ri, start + k))
        if len(rows) > 3:
            cv.txt(1130, 148, 160, 36, "s1", "70ffffff", "%d–%d / %d" % (first + 1, min(len(rows), first + 3), len(rows)), "r")

    @classmethod
    def library(cls, cv, t):
        lb = cls.state["lib"]
        counts = [len(cls.library_items(i, t)) for i in range(6)]
        cv.chips(76, 156, [(t["all"], counts[0]), ("SACD", counts[1]), (t["multi"], counts[2]), ("Hi-res", counts[3]),
                           (t["added_f"], None), (t["artists"], counts[5])], lb["f"], "flt", 187)
        items = cls.library_items(lb["f"], t)
        art = lb["f"] == 5
        cols, size, step_x, step_y = (6, 172, 196, 300) if art else (5, 210, 236, 318)
        sel = lb["sel"] = max(0, min(lb["sel"], len(items) - 1))
        last_row = max(0, (len(items) - 1) // cols)
        top = max(0, min(sel // cols - 1, last_row - 1)) * cols
        for k, c in enumerate(items[top:top + 2 * cols]):
            cx, cy = 80 + (k % cols) * step_x, 236 + (k // cols) * step_y
            cv.cover(cx, cy, size, c, badge=not art)
            al = "c" if art else "l"
            cv.txt(cx - (12 if art else 0), cy + size + 4, size + (24 if art else 0), 30, "s1", "ffffffff", c.get("title"), al)
            cv.txt(cx, cy + size + 34, size, 26, "s0", "99ffffff", c.get("sub"), al)
            cv.item(cx, cy, size, size, "g-%d" % (top + k))
        if lb["f"] != 4 and items:
            current = cls.letter(items[sel])
            # Two columns of 14: the lowest letter's centre lies above the grid's bottom row, so the player's nearest-item
            # rule never takes a letter for "down" from that row (it is then an edge: the server scrolls the grid).
            for i, L in enumerate(cls.AZ):
                lx, ly = 1248 + (i // 14) * 44, 196 + (i % 14) * 28
                cv.text(lx + 21, ly + 14, L, 19, cls.WHITE if L == current else (255, 255, 255, 128), anchor="mm")
                cv.item(lx, ly, 42, 28, "az-%d" % i, "f")
            ci = cls.AZ.index(current)
            cv.box(1248 + (ci // 14) * 44, 196 + (ci % 14) * 28, 42, 28, "2effffff")
        sort = t["sort_added"] if lb["f"] == 4 else t["sort_name"] if art else t["sort_artist"]
        if items:
            cv.txt(80, 876, 760, 36, "s1", "80ffffff", "%s · %d–%d / %d" % (sort, top + 1, min(len(items), top + 2 * cols), len(items)))

    @classmethod
    def radios(cls, cv, t):
        """The radios page; returns the background key (the focused station's logo)."""
        rd = cls.state["rad"]
        names = [t["r_fav"], t["r_rf"], t["r_lossless"], t["r_jazz"]]
        lists = [cls.radio_list(f) if f in (0, rd["f"]) else cls.slow.get("radio:%d" % f, (0, None))[1] for f in range(4)]
        cv.chips(76, 156, [(n, len(l) if isinstance(l, list) else None) for n, l in zip(names, lists)], rd["f"], "rf", 437)
        cv.rr(850, 228, 450, 690, 24, (255, 255, 255, 20), (255, 255, 255, 34))
        stations = lists[rd["f"]]
        if not isinstance(stations, list):
            cv.txt(80, 240, 740, 44, "d1", "b0ffffff", t["loading"] if stations is None else t["unavailable"])
            return None
        if not stations:
            cv.txt(80, 240, 740, 44, "d1", "b0ffffff", t["no_radio"] if rd["f"] == 0 else t["none"])
            return None
        sel = rd["sel"] = max(0, min(rd["sel"], len(stations) - 1))
        top = max(0, min(sel - 3, len(stations) - 7))
        for k, stn in enumerate(stations[top:top + 7]):
            c, y = cls.card("radio", stn, t), 228 + k * 92
            cv.cover(84, y + 10, 64, c, badge=False)
            cv.txt(166, y + 6, 640, 40, "d1", "ffffffff", c["title"])
            cv.txt(166, y + 44, 640, 32, "s0", "99ffffff", c["sub"])
            cv.item(72, y, 728, 84, "rad-%d" % (top + k), "f")   # centre 436: left of tab-0 (438)
        if len(stations) > 7:
            cv.txt(600, 876, 210, 36, "s1", "70ffffff", "%d–%d / %d" % (top + 1, min(len(stations), top + 7), len(stations)), "r")
        stn = stations[sel]
        c = cls.card("radio", stn, t)
        cv.cover(955, 262, 240, c, badge=False)
        cv.txt(870, 516, 410, 50, "d2", "ffffffff", stn.get("name"), "c")
        cv.txt(870, 570, 410, 40, "d1", "ff9ff0b8" if stn.get("quality") == "lossless" else "ffcfe6f5", stn.get("label"), "c")
        cv.txt(870, 620, 410, 36, "s1", "c0ffffff", " · ".join(x for x in (stn.get("country"), ", ".join((stn.get("tags") or [])[:2])) if x), "c")
        cv.txt(870, 660, 410, 32, "s0", "c0a9d0e8", re.sub(r"^https?://(www\.)?|/$", "", stn.get("homepage") or ""), "c")
        if stn.get("favorite"):
            cv.txt(870, 840, 410, 36, "s1", "a0ffffff", t["fav_on"], "c")
        # The background is the station's logo, but a new background is a full-screen JPEG for the player to fetch and
        # decode: it follows the selection once that rests (the previous one stays while the focus runs down the list).
        if rd.get("seen") != (rd["f"], sel):
            rd["seen"], rd["since"] = (rd["f"], sel), time.time()
        if time.time() - rd.get("since", 0) >= cls.TAB_REST or "bg" not in rd:
            rd["bg"] = c.get("img")
        return rd["bg"]

    @classmethod
    def search_page(cls, cv, t):
        s = cls.state
        cv.rr(70, 160, 560, 76, 18, (255, 255, 255, 26), (255, 255, 255, 40))
        cv.txt(96, 162, 520, 72, "d2", "ffffffff", s["q"] + "|")
        for k, c in enumerate(cls.KEYS):                 # drawn into the background: one image less, no PNG
            x, y = 70 + (k % 6) * 94, 258 + (k // 6) * 84
            cv.rr(x, y, 84, 72, 12, (255, 255, 255, 30), (255, 255, 255, 40), 2)
            if c == "␣":
                cv.shapes.append(("line", x + 26, y + 44, x + 58, y + 44, (255, 255, 255, 255), 3))
            elif c == "⌫":
                cv.shapes.append(("poly", [(x + 24, y + 36), (x + 36, y + 24), (x + 60, y + 24), (x + 60, y + 48), (x + 36, y + 48)], (255, 255, 255, 255), 3))
            else:
                cv.text(x + 42, y + 36, c, 32, cls.WHITE, anchor="mm")
            cv.item(x, y, 84, 72, "key-%d" % k)                   # keys: the rounded ring
        hits = cls.search(s["q"], t)
        cv.txt(690, 164, 610, 40, "d1", "b0ffffff", t["results"] if hits else (t["none"] if s["q"] else t["type"]))
        for k, c in enumerate(hits):
            y = 222 + k * 86
            cv.cover(698, y + 8, 62, c, badge=False)
            cv.txt(778, y + 4, 510, 40, "d1", "ffffffff", c.get("title"))
            cv.txt(778, y + 42, 510, 30, "s0", "99ffffff", c.get("kind_label"))
            cv.item(686, y, 614, 78, "res-%d" % k, "f")

    @classmethod
    def album_page(cls, cv, page, t, st, now_album):
        """An album, mix or playlist; returns the background key (its cover)."""
        d = cls.page_data(page, t)
        if not isinstance(d, dict) or "error" in d:
            cv.txt(80, 180, 1200, 50, "d2", "ffffffff", t["loading"] if d is None else t["unavailable"])
            return ""
        cv.cover(80, 172, 380, {"img": d["img"]}, badge=False)
        cv.txt(500, 168, 790, 64, "b1", "ffffffff", d["title"])
        cv.txt(500, 234, 790, 44, "d1", "e6ffffff", d["artist"])
        cv.txt(500, 278, 790, 36, "s1", "b0ffffff", d["meta"])
        end = cv.pills(500, 322, d["pills"])
        areas = cls.sacd_areas(page)
        if areas:                                     # a hybrid SACD: which area plays (the web page's "SACD priority", one setting)
            chips = [(t["area_mch"] % areas["mch"], None), (t["area_st"], None)]
            total = sum(40 + TvImages.measure(c[0], 23) for c in chips) + 12
            cv.chips(max(end + 24, 1290 - total), 318, chips, 0 if areas["now"] == "mch" else 1, "area")
        x = 500
        for name, label, w in (("btn-play", t["btn_play"], 190), ("btn-shuffle", t["btn_shuffle"], 190), ("btn-queue", t["btn_queue"], 200)):
            cv.button(x, 386, w, label, name, play=name == "btn-play")
            x += w + 16
        if d["fav"] is not None:
            cv.rr(x, 386, 80, 62, 31, (255, 255, 255, 30))
            cv.shapes.append(("heart", x + 40, 418, 15, (255, 255, 255, 255), bool(d["fav"])))
            cv.item(x, 386, 80, 62, "btn-fav", "f")
        for k, line in enumerate(d["info"]):
            if line:
                cv.text(80, 584 + k * 32, line, 22 - 2 * k, (255, 255, 255, 190 - 50 * k), 600)
        tracks = d["tracks"]
        sel = page["sel"] = max(0, min(page.get("sel", 0), len(tracks) - 1))
        top = max(0, min(sel - 3, len(tracks) - 7))
        here = page["kind"] == "lib" and now_album and now_album["id"] == page["id"] and st.get("track")
        for k, (title, sub, dur) in enumerate(tracks[top:top + 7]):
            i, y = top + k, 478 + k * 64
            mark = "→" if here and i == int(st["track"]) - 1 else "%d." % (i + 1)    # the player's fonts have no ▶
            cv.txt(512, y, 640, 60, "d1", "ff9fd3ff" if mark == "→" else "ffffffff", "%s  %s%s" % (mark, title, ("  · " + sub) if sub else ""))
            if dur:
                cv.txt(1160, y, 110, 60, "s1", "a0ffffff", "%d:%02d" % (int(dur) // 60, int(dur) % 60), "r")
            cv.item(490, y, 800, 60, "trk-%d" % i, "f")
        if len(tracks) > 7:
            cv.txt(1130, 452, 160, 24, "s0", "70ffffff", "%d–%d / %d" % (top + 1, min(len(tracks), top + 7), len(tracks)), "r")
        return d["img"] or ""

    @classmethod
    def artist_page(cls, cv, page, t):
        """A library artist (photo, facts, biography, buttons, albums) or a Tidal one; returns the background key."""
        if page["kind"] == "artist":
            ar = LIB.artist(page["id"])
            if not ar:
                return ""
            info = Artists.cached(ar["id"]) or {}
            albums = sorted((LIB.album(i) for i in ar.get("albums") or []), key=lambda a: (a or {}).get("year") or 0)
            cards = [cls.lib_card(a) for a in albums if a]
            photo, name = "p" + ar["id"], ar.get("name")
            bio = ((info.get("bio") or {}).get(cls.lang) or (info.get("bio") or {}).get("en") or {}).get("text") or ""
            facts = [t["group"] if info.get("type") == "Group" else t["person"], info.get("area"),
                     (t["since"] % info["begin"][:4]) if info.get("begin") else "", t["here"] % len(cards)]
            genres = " · ".join((info.get("genres") or [])[:3])
            buttons = (("btn-all", t["btn_all"], 220, True), ("btn-ashuffle", t["btn_shuffle"], 190, False), ("btn-radio", t["btn_radio"], 290, False))
        else:
            d = cls.later("tidal:artist:" + page["id"], lambda: TIDAL_CATALOG.artist(page["id"]), 1800) if TIDAL_ENABLED else {"error": "off"}
            if not isinstance(d, dict) or "error" in d:
                cv.txt(80, 180, 1200, 50, "d2", "ffffffff", t["loading"] if d is None else t["unavailable"])
                return ""
            cards = [cls.tidal_card(a) for a in d.get("albums") or []]
            photo, name, bio = cls.tidal_img(d.get("picture") or d.get("photo")), d.get("name"), d.get("bio") or ""
            if isinstance(bio, dict):
                bio = bio.get("text") or ""
            facts, genres = [t["tidal_artist"]], ""
            buttons = (("btn-top", t["btn_top"], 280, True), ("btn-tshuffle", t["btn_shuffle"], 190, False))
        cv.cover(80, 172, 300, {"img": photo, "shape": "round"}, badge=False)
        cv.txt(420, 168, 870, 70, "b1", "ffffffff", name)
        cv.txt(420, 240, 870, 40, "d0", "c0ffffff", " · ".join(x for x in facts if x))
        cv.txt(420, 280, 870, 36, "s1", "ffcfe6f5", genres)
        words, lines = re.sub(r"\s+", " ", re.sub(r"<[^>]+>|\[[^\]]*\]", "", bio)).split(" "), [""]
        for w in words:
            if len(lines[-1]) + len(w) + 1 > 82:
                if len(lines) == 3:
                    lines[-1] = lines[-1].rstrip(" ,.;:") + " …"
                    break
                lines.append(w)
            else:
                lines[-1] = (lines[-1] + " " + w).strip()
        for k, line in enumerate(lines):
            cv.txt(420, 322 + k * 34, 880, 34, "s1", "d0ffffff", line)
        x = 420
        for name_, label, w, play in buttons:
            cv.button(x, 450, w, label, name_, play=play)
            x += w + 16
        cv.text(80, 578, (t["albums_h"] if page["kind"] == "artist" else t["albums_t"]), 28, cls.WHITE, 800)
        cv.text(80 + 16 + TvImages.measure(t["albums_h"] if page["kind"] == "artist" else t["albums_t"], 28, 800), 582, str(len(cards)), 18, (255, 255, 255, 115), 500)
        ac = page["ac"] = max(0, min(page.get("ac", 0), len(cards) - 1))
        start = max(0, min(ac - 3, len(cards) - 6))
        for k, c in enumerate(cards[start:start + 6]):
            cx = 80 + k * 205
            cv.cover(cx, 604, 172, c)
            cv.txt(cx, 780, 172, 28, "s0", "e6ffffff", c.get("title"))
            cv.txt(cx, 806, 172, 24, "s0", "80ffffff", str(c.get("year") or ""))
            cv.item(cx, 604, 172, 172, "al-%d" % (start + k))
        return photo or ""

    @classmethod
    def now_key(cls, st, album):
        """(picture key, shape) of what plays: the library album's cover, the Tidal album's, or the radio's logo."""
        if st.get("state") not in ("PLAY", "PAUSE"):
            return "", ""
        if album and album.get("cover"):
            return "a" + album["id"], ""
        now = st.get("now") or {}
        if now.get("kind") == "renderer" and now.get("roonArt"):
            return "o" + now["roonArt"], ""
        if now.get("kind") == "tidal":
            q = now.get("queue") or []
            i = now.get("index") or 0
            album_id = str((q[i] if 0 <= i < len(q) else {}).get("albumId") or "")
            return ("T" + album_id, "") if album_id.isdigit() else ("", "")
        if now.get("kind") == "radio":
            station = now.get("station") or {}
            return ("r" + station["id"], "logo") if station.get("id") and station.get("logo") else ("", "")
        return "", ""

    @classmethod
    def now_panel(cls, cv, st, album, t):
        if st.get("state") not in ("PLAY", "PAUSE"):
            cv.txt(1370, 178, 480, 36, "s1", "a0ffffff", t["now"])
            cv.txt(1370, 240, 480, 60, "b1", "ffffffff", t["nothing"])
            cv.txt(1370, 310, 480, 40, "d1", "b0ffffff", t["start"])
            return
        info = st.get("info") or {}
        kicker = t["now"] + (" · %s %s / %s" % (t["track"], st["track"], st["tracks"]) if st.get("track") and st.get("tracks") else "")
        cv.txt(1370, 178, 480, 36, "s1", "b0ffffff", kicker)
        key, shape = cls.now_key(st, album)
        if key:
            cv.img(1370, 222, 220, 220, cv.get(key, 220, shape))
        else:
            cv.box(1370, 222, 220, 220, "30ffffff")
        cv.txt(1610, 226, 250, 50, "d2", "ffffffff", st.get("title") or info.get("title") or "")
        cv.txt(1610, 280, 250, 40, "d1", "e6ffffff", (album or {}).get("artist") or info.get("artist") or "")
        cv.txt(1610, 322, 250, 36, "s1", "a0ffffff", (album or {}).get("title") or info.get("album") or "")
        cv.txt(1610, 366, 250, 36, "s1", "ffcfe6f5", st.get("signal") or "")
        cv.txt(1610, 404, 250, 40, "d1", "ffffffff", t["play"] if st.get("state") == "PLAY" else t["pause"])
        if st.get("duration"):
            cv.rr(1370, 469, 480, 10, 5, (255, 255, 255, 56))        # the track, its moving part with round ends
            cv.box(1370, 469, 480, 10, "ffffffff", "bar", 5)
            cv.txt(1370, 484, 200, 36, "s1", "ffffffff", "{e}")
            cv.txt(1650, 484, 200, 36, "s1", "ffffffff", "{r}", "r")
        if (st.get("now") or {}).get("kind") == "renderer":
            return                                 # a renderer (Roon…): no MPD queue to list
        cv.text(1370, 562, t["next"], 26, cls.WHITE, 800)
        try:
            q = PI.view(None, 6) if PI else {"items": []}
        except Exception:                      # noqa: BLE001 - MPD busy: no "up next" this time
            q = {"items": []}
        for k, it in enumerate((q.get("items") or [])[1:6]):
            d = it.get("duration")
            cv.txt(1370, 590 + k * 50, 480, 44, "s1", "d0ffffff", (it.get("title") or "") + ("   %d:%02d" % (int(d) // 60, int(d) % 60) if d else ""))

    @classmethod
    def chain(cls, cv, st, t):
        ch = st.get("chain") or {}
        pi, dac = ch.get("pi") or {}, ch.get("dac") or {}

        def rate(hz, dsd=False):
            if not hz:
                return ""
            if dsd or hz >= 2822400:
                return "DSD%d" % round(hz / 44100)
            return ("%g kHz" % (hz / 1000)).replace(".", ",") if cls.lang == "fr" else "%g kHz" % (hz / 1000)
        dsd = (pi.get("codec") or "").upper() == "DSD"
        src = " ".join(x for x in (pi.get("file") or "", ("%s bits" % pi["bits"]) if pi.get("bits") else "", rate(pi.get("rate"), dsd), pi.get("channels") or "") if x)
        chs = pi.get("channels") or ""                  # the stream the USB player sends carries these channels
        usb = " ".join(x for x in ((pi.get("via") or "MPD") + " · " + (pi.get("codec") or ""), chs) if x) if pi else ""   # via: a renderer (AirPlay, Roon…)
        # what the DAC's USB receiver takes: its own DSD name (DSD64, DSD128…), as the web page shows it, else PCM and the rate
        # (seen on the TV: a rate computed from the USB frames read "DSD2")
        if dac.get("usbDsd"):
            dmode = str(dac["usbDsd"])
        elif (dac.get("mode") or "").upper() == "DSD":
            dmode = "DSD"
        elif dac.get("usbRate"):
            dmode = "PCM " + rate(dac["usbRate"])
        else:
            dmode = (dac.get("mode") or "").upper()
        if dmode and chs:                               # the receiver reports no channel count: the stream's own
            dmode += " " + chs
        vol = st.get("volume") or {}
        amp = ("Denon %s dB" % ("%g" % vol["volume"]).replace("-", "−")) if vol.get("control") == "denon" and vol.get("volume") is not None else ""
        chips = [(t["source"], src), (t["usb"], usb), (t["dac_usb"], dmode or "3.40"), (t["dac"], "ES9038PRO 7.1"), (t["amp"], amp)]
        cv.shapes.append(("line", 80, 996, 1840, 996, (169, 208, 232, 110), 2))
        for k, (cap, val) in enumerate(chips):
            x = 80 + k * 332
            cv.rr(x, 962, 306, 68, 34, (18, 22, 30, 236), (169, 208, 232, 95), 2)
            cv.shapes.append(("dot", x + 33, 996, 13, (169, 208, 232, 255)))
            cv.text(x + 62, 976, cap, 15, (169, 208, 232, 220), mono=True)
            cv.txt(x + 60, 990, 236, 34, "d0", "ffffffff", val or "–")
        verdict = ch.get("verdict")
        if verdict in ("native", "converted"):          # a pill drawn in: green native, orange converted
            line, colour = ((127, 227, 160), (159, 240, 184)) if verdict == "native" else ((255, 176, 96), (255, 200, 140))
            label = t[verdict].lstrip("● ")
            w = 52 + TvImages.measure(label, 16, mono=True)
            cv.rr(1860 - w, 977, w, 38, 19, line + (40,), line + (155,), 2)
            cv.shapes.append(("dot", 1860 - w + 20, 996, 5, line + (255,)))
            cv.text(1860 - w + 34, 997, label, 16, colour + (255,), mono=True)

    @classmethod
    def hints(cls, cv, t, hint):
        """The key hints line, drawn in: the colour keys' dots and sections, then the page's own hint."""
        x = 80
        for colour, k in (((229, 72, 77, 255), "home"), ((48, 164, 108, 255), "library"), ((245, 217, 10, 255), "tidal"), ((62, 99, 221, 255), "radios")):
            cv.shapes.append(("dot", x + 6, 1058, 6, colour))
            cv.text(x + 18, 1058, t[k], 18, cls.GREY, 600)
            x += 18 + TvImages.measure(t[k], 18, 600) + 22
        cv.text(x + 12, 1058, t["keys"] + "   ·   " + hint, 18, cls.GREY, 600)

    # ---- keys -------------------------------------------------------------------------------------------------
    @classmethod
    def key(cls, key, item):
        with cls.lock:
            cls._key(key, item or "")
            if cls.state.get("focus") != (item or ""):
                cls.kick += 1                        # the server put the focus elsewhere than where the page reported it

    kick = 0                         # counts the focus moves the server decided (the version follows them, not the page's own moves)

    @classmethod
    def act(cls, what, fn, *args):
        """Playback actions in the background: the next scene does not wait for the player."""
        def run():
            try:
                fn(*args)
            except Exception as ex:              # noqa: BLE001 - the page shows nothing; the log says why
                log("tv: %s failed:" % what, repr(ex))
        threading.Thread(target=run, daemon=True).start()

    reopen_at = exit_at = setup_at = 0

    @classmethod
    def act_play(cls, what, fn, *args):
        """A playback started from the page, in the background. If it switched the player to its USB input, that input's
        own screen closed the page: the SETUP key (HOME there would leave the USB input and stop the sound) and the
        scene's "reopen" line for 30 s (player patch 1.5: Setup then opens the page instead of its menu)."""
        def run():
            try:
                src = OPPO.source(fresh=True) if CONFIGURED else None
                before = src.get("id") if isinstance(src, dict) else None
                fn(*args)
                if PI and before is not None and before != PI.USB_INPUT:
                    cls.reopen_at = time.time()      # first the scene's "reopen" (the helper polls every second)...
                    time.sleep(2.5)
                    OPPO.remote_key("SET")           # ...then SETUP: its resume finds the page's flag set (seen on the TV:
                                                     # SETUP first, the flag came too late and Setup's menu showed)
                    log("tv: playback switched the player to its USB input: SETUP, and the page opens again")
            except Exception as ex:              # noqa: BLE001 - the page shows nothing; the log says why
                log("tv: %s failed:" % what, repr(ex))
        threading.Thread(target=run, daemon=True).start()

    TAB_REST = 0.45                  # s the focus rests on a tab before that tab's section replaces the page's content

    @classmethod
    def settle(cls, force=False):
        """The section of the tab the focus rests on (moving along the tabs only moves the focus and the pill)."""
        s = cls.state
        p = s.get("pending")
        if p and (force or time.time() - p[1] >= cls.TAB_REST):
            s["pending"] = None
            if (s.get("focus") or "").startswith("tab-") and p[0] != s["section"]:
                s.update(section=p[0], stack=[])

    @classmethod
    def follow(cls, item):
        """The page moved its focus frame there: the cursors follow (the next scene scrolls to keep it inside)."""
        s = cls.state
        page = s["stack"][-1] if s["stack"] else None
        m = re.fullmatch(r"([ht])(\d+)-(\d+)", item)
        if m:
            cur = s["rows"].setdefault(m.group(1), {"r": 0, "c": {}})
            cur["r"] = int(m.group(2))
            cur["c"][int(m.group(2))] = int(m.group(3))
            return
        m = re.fullmatch(r"(g|rad|trk|al)-(\d+)", item)
        if m:
            n = int(m.group(2))
            if m.group(1) == "g":
                s["lib"]["sel"] = n
            elif m.group(1) == "rad":
                s["rad"]["sel"] = n
            elif page:
                page["sel" if m.group(1) == "trk" else "ac"] = n

    @classmethod
    def _key(cls, key, item):
        s = cls.state
        t = cls.T.get(cls.lang) or cls.T["en"]
        if key in ("toggle", "next", "prev", "stop"):
            if PI:
                cls.act("key", PI.key, key)
            return
        colours = {"red": "home", "green": "library", "yellow": "tidal", "blue": "radios"}
        if key in colours:
            s.update(section=colours[key], stack=[], focus=None, pending=None)
            return
        prev = s.get("focus") or ""
        if key != "focus":
            cls.settle(True)                         # any other key: the tab the focus rests on is the section
        if item:
            s["focus"] = item
            cls.follow(item)
        if key == "focus":
            if item.startswith("tab-"):              # on a tab (along the tabs, or up from the page onto any tab):
                n = cls.TABS[int(item[4:])]          # the content follows once the focus rests there, no OK needed
                s["pending"] = (n, time.time()) if n != s["section"] else None
            else:
                s["pending"] = None
            return
        page = s["stack"][-1] if s["stack"] else None
        if key == "back":
            if page:
                s["stack"].pop()
                s["focus"] = page.get("from")
                cls.follow(s["focus"] or "")
            elif not (s.get("focus") or "").startswith("tab-") and s.get("focus") != "btn-osetup":
                s["focus"] = "tab-%d" % cls.TABS.index(s["section"])
            elif not (PI and PI.status().get("state") in ("PLAY", "PAUSE")):
                cls.exit_at = time.time()            # nothing plays: back to OPPO's Home (and the input it was on)
            return                                   # something plays: the page stays (HOME leaves, and stops the music)
        if key == "ok" and item == "btn-osetup":
            cls.setup_at = time.time()               # OPPO's own Setup menu instead of the page
            return
        if key == "ok" and item.startswith("tab-"):
            s.update(section=cls.TABS[int(item[4:])], stack=[], focus=None)
            return
        if key in ("up", "down", "left", "right"):
            return cls.edge(key, item, page)
        if key != "ok":
            return
        if page:
            return cls.ok_page(page, item, t)
        sec = s["section"]
        m = re.fullmatch(r"([ht])(\d+)-(\d+)", item)
        if m:
            rows = cls.home_rows(t) if m.group(1) == "h" else cls.tidal_rows(t, cls.tidal_home() or {})
            r, i = int(m.group(2)), int(m.group(3))
            if r < len(rows) and i < len(rows[r][2]):
                cls.open(rows[r][2][i], item)
        elif item.startswith("flt-"):
            s["lib"].update(f=int(item[4:]), sel=0)
            s["focus"] = "g-0"
        elif item.startswith("az-"):
            items = cls.library_items(s["lib"]["f"], t)
            L = cls.AZ[int(item[3:])]
            if L == "#":
                sel = 0
            else:                                    # the first card of that letter, else of the next letter that has some
                sel = next((i for i, c in enumerate(items) if cls.letter(c) != "#" and cls.letter(c) >= L), len(items) - 1)
            s["lib"]["sel"] = max(0, sel)
            s["focus"] = "g-%d" % max(0, sel)
        elif item.startswith("g-"):
            items = cls.library_items(s["lib"]["f"], t)
            k = int(item[2:])
            if k < len(items):
                cls.open(items[k], item)
        elif item.startswith("rf-"):
            s["rad"].update(f=int(item[3:]), sel=0)
            s["focus"] = "rad-0"
        elif item.startswith("rad-"):
            stations = cls.radio_list(s["rad"]["f"]) or []
            k = int(item[4:])
            if PI and k < len(stations):
                cls.act_play("radio", PI.play_radio, RADIO.get(stations[k].get("id")) or stations[k])
        elif item.startswith("key-"):
            c = cls.KEYS[int(item[4:])]
            s["q"] = s["q"][:-1] if c == "⌫" else (s["q"] + (" " if c == "␣" else c))[:30]
        elif item.startswith("res-") and sec == "search":
            hits = cls.search(s["q"], t)
            k = int(item[4:])
            if k < len(hits):
                if hits[k]["kind"] == "radio":
                    if PI:
                        cls.act_play("radio", PI.play_radio, RADIO.get(hits[k]["id"]) or hits[k]["station"])
                else:
                    cls.open(hits[k], item)

    @classmethod
    def edge(cls, key, item, page):
        """An arrow with no item that way: the next card, row, track or station comes into view."""
        s = cls.state
        step = {"up": -1, "down": 1, "left": -1, "right": 1}[key]
        m = re.fullmatch(r"([ht])(\d+)-(\d+)", item)
        if m:
            p, r, i = m.group(1), int(m.group(2)), int(m.group(3))
            cur = s["rows"].setdefault(p, {"r": 0, "c": {}})
            if key in ("left", "right"):
                cur["c"][r] = max(0, i + step)
                s["focus"] = "%s%d-%d" % (p, r, cur["c"][r])
            else:
                cur["r"] = max(0, r + step)
                s["focus"] = "%s%d-%d" % (p, cur["r"], cur["c"].get(cur["r"], 0))
            return
        m = re.fullmatch(r"(g|rad|trk|al)-(\d+)", item)
        if not m:
            return
        kind, n = m.group(1), int(m.group(2))
        if kind == "g":
            cols = 6 if s["lib"]["f"] == 5 else 5
            n = n + step * (cols if key in ("up", "down") else 1)
            s["lib"]["sel"] = max(0, n)
        elif kind == "rad" and key in ("up", "down"):
            n = s["rad"]["sel"] = max(0, n + step)
        elif kind == "trk" and page and key in ("up", "down"):
            n = page["sel"] = max(0, n + step)
        elif kind == "al" and page and key in ("left", "right"):
            n = page["ac"] = max(0, n + step)
        else:
            return
        s["focus"] = "%s-%d" % (kind, max(0, n))          # the next scene clamps it and scrolls to it

    @classmethod
    def open(cls, card, frm):
        s = cls.state
        if card["kind"] in ("artist", "tartist"):
            s["stack"].append({"t": "artist", "kind": card["kind"], "id": card["id"], "ac": 0, "from": frm})
            s["focus"] = "btn-all" if card["kind"] == "artist" else "btn-top"
        elif card["kind"] in ("lib", "tidal", "mix", "pl"):
            s["stack"].append({"t": "album", "kind": card["kind"], "id": card["id"], "sel": 0, "from": frm})
            s["focus"] = "btn-play"
        del s["stack"][:-6]

    @classmethod
    def ok_page(cls, page, item, t):
        s = cls.state
        if not PI and item not in ("btn-fav",) and not item.startswith("al-"):
            return
        kind, ident = page["kind"], page["id"]
        if page["t"] == "artist":
            if item.startswith("al-"):
                cards = cls.artist_cards(page, t)
                k = int(item[3:])
                if k < len(cards):
                    cls.open(cards[k], item)
                return
            if kind == "artist":
                ar = LIB.artist(ident)
                if not ar:
                    return
                if item == "btn-radio":
                    cls.act_play("artist radio", PI.radio_artist, ar)
                elif item in ("btn-all", "btn-ashuffle"):
                    cls.act_play("artist", cls.play_artist, ar, item == "btn-ashuffle")
            else:
                d = cls.slow.get("tidal:artist:" + ident, (0, {}))[1] or {}
                ids = [x["id"] for x in d.get("top") or [] if x.get("id")]
                if ids and item in ("btn-top", "btn-tshuffle"):
                    cls.act_play("tidal top", PI.play_tidal, "tracks", None, ids, 0, item == "btn-tshuffle")
            return
        what = {"tidal": "album", "mix": "mix", "pl": "playlist"}.get(kind)
        if item == "btn-fav":
            if kind == "lib":
                ids = [i for i in FAVORITES.get() if i != ident]
                FAVORITES.put(ids if ident in FAVORITES.get() else [ident] + ids)
            elif what and what != "mix":
                d = cls.slow.get("tidal:%s:%s" % (what, ident), (0, {}))[1] or {}
                cls.act("tidal favourite", cls.tidal_fav, what, ident, not d.get("favorite"))
            return
        start = int(item[4:]) if item.startswith("trk-") else None
        if item in ("area-0", "area-1"):
            if kind == "lib" and cls.sacd_areas(page):
                cls.act("sacd area", PI.set_sacd_priority, "mch" if item == "area-0" else "stereo")
            return
        if kind == "lib":
            a = LIB.album(ident)
            if not a:
                return
            disc = 0 if a.get("discs") else None
            if item == "btn-queue":
                cls.act_play("queue", PI.add, {"local": {"album": a["id"]}})
            elif item in ("btn-play", "btn-shuffle") or start is not None:
                cls.act_play("play", cls.play_album, a, disc, None if start is None else start + 1, item == "btn-shuffle")
        elif what:
            if item == "btn-queue":
                cls.act_play("queue", PI.add_tidal, {"tidal": {"kind": what, "id": ident}})
            elif item in ("btn-play", "btn-shuffle") or start is not None:
                cls.act_play("tidal", PI.play_tidal, what, ident, None, start or 0, item == "btn-shuffle")

    @classmethod
    def artist_cards(cls, page, t):
        if page["kind"] == "artist":
            ar = LIB.artist(page["id"]) or {}
            return [cls.lib_card(a) for a in sorted((LIB.album(i) for i in ar.get("albums") or []), key=lambda a: (a or {}).get("year") or 0) if a]
        d = cls.slow.get("tidal:artist:" + page["id"], (0, {}))[1] or {}
        return [cls.tidal_card(a) for a in d.get("albums") or []]

    @staticmethod
    def play_album(a, disc, track, shuffle):
        PI.play(a, disc, track)
        if shuffle:
            PI.key("shuffle")
        remember_played(a["id"])

    @staticmethod
    def play_artist(ar, shuffle):
        albums = sorted((LIB.album(i) for i in ar.get("albums") or []), key=lambda a: (a or {}).get("year") or 0)
        albums = [a for a in albums if a]
        if not albums:
            return
        PI.play(albums[0], 0 if albums[0].get("discs") else None, None)
        for a in albums[1:]:
            PI.add({"local": {"album": a["id"]}})
        if shuffle:
            PI.key("shuffle")

    @classmethod
    def tidal_fav(cls, what, ident, on):
        TIDAL_CATALOG.favorite(what, ident, on)
        cls.slow.pop("tidal:%s:%s" % (what, ident), None)

    @classmethod
    def scene(cls, lang, have):
        with cls.lock:
            text, version = cls.build(lang)
        return None if have and have == version else text


class Covers:
    """Covers of the albums that have none, from MusicBrainz (release group search) and the Cover Art Archive,
    kept in DATA_DIR/covers/<album id>.jpg: the music folders are not modified. One request per second, as
    MusicBrainz asks."""
    running, done, found, total, lock = False, 0, 0, 0, threading.Lock()
    AGENT = "OPPO-USB-Music/%s ( https://github.com/run51/oppo-usb-music )" % VERSION   # MusicBrainz asks for a contact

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

    def packets(self, start, length, payload=True):
        """The audio packets of a track's sectors, in order: (sector, frame_start, bytes) (bytes is b"" without
        `payload`). Sector header byte: packet count (bits 7-5), frame info count (4-2), DST (0)."""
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
                        yield first + off // 2048, frame_start, s[p:p + size] if payload else b""
                    p += size

    def frames(self, start, length):
        """Audio frames of a track (1/75 s each): a frame starts at each packet flagged frame_start."""
        current, started = bytearray(), False
        for _sector, frame_start, data in self.packets(start, length):
            if frame_start:
                if started and current:
                    yield bytes(current)
                current, started = bytearray(), True
            if started:
                current += data
        if current:
            yield bytes(current)

    def frame_index(self, start, length):
        """The sector where each frame of a track starts: frame n begins in sector index[n] (several small DST frames
        can share one). One read of the track, no copy of the sound. Duration = len(index) / 75, and a seek to frame n
        reads from index[n] and drops the frames that start earlier in that same sector."""
        return [sector for sector, frame_start, _d in self.packets(start, length, False) if frame_start]

    def frames_from(self, start, length, index, n):
        """Frames n, n+1... of a track, using its frame index."""
        if n <= 0:
            yield from self.frames(start, length)
            return
        sector = index[n]
        skip = n - index.index(sector)                  # frames that start earlier in the same sector
        for frame in self.frames(sector, start + length - sector):
            if skip:
                skip -= 1
                continue
            yield frame


def dff_chunk(cid, body):
    return cid + struct.pack(">Q", len(body)) + body + (b"\0" if len(body) % 2 else b"")


def dff_prop(channels, dst):
    """The PROP chunk of a DSDIFF file (2.8224 MHz, the channel ids, DSD or DST)."""
    ids = {2: [b"SLFT", b"SRGT"], 5: [b"MLFT", b"MRGT", b"C   ", b"LS  ", b"RS  "],
           6: [b"MLFT", b"MRGT", b"C   ", b"LFE ", b"LS  ", b"RS  "]}.get(channels) or [b"C%03d" % i for i in range(channels)]
    name = b"DST Encoded" if dst else b"not compressed"
    cmpr = (b"DST " if dst else b"DSD ") + bytes([len(name)]) + name + (b"\0" if (len(name) + 1) % 2 else b"")
    prop = b"SND " + dff_chunk(b"FS  ", struct.pack(">I", 2822400)) + dff_chunk(b"CHNL", struct.pack(">H", channels) + b"".join(ids)) \
        + dff_chunk(b"CMPR", cmpr)
    return dff_chunk(b"PROP", prop)


def dff(channels, dst, frames):
    """A DSDIFF file (DSD or DST) holding these frames, for ffmpeg."""
    if dst:
        audio = dff_chunk(b"DST ", dff_chunk(b"FRTE", struct.pack(">IH", len(frames), 75)) + b"".join(dff_chunk(b"DSTF", x) for x in frames))
    else:
        audio = dff_chunk(b"DSD ", b"".join(frames))
    body = b"DSD " + dff_chunk(b"FVER", struct.pack(">I", 0x01050000)) + dff_prop(channels, dst) + audio
    return b"FRM8" + struct.pack(">Q", len(body)) + body


REV_BITS = bytes(int("{:08b}".format(i)[::-1], 2) for i in range(256))


def dsf_stream_header(channels, nframes):
    """The start of a DSF file piped into ffmpeg (`-f dsf -i pipe:0`: the DSDIFF reader cannot read an unseekable input).
    Its sizes claim `nframes` frames, exactly (ffmpeg trims the padding of the last block by them; a stream that ends
    sooner just ends)."""
    block = 4096
    per_channel = ((nframes * 4704 + block - 1) // block) * block
    fmt = b"fmt " + struct.pack("<Q", 52) + struct.pack("<IIIIIIQII", 1, 0, {1: 1, 2: 2, 3: 3, 4: 4, 5: 6, 6: 7}.get(channels, 2),
                                                       channels, 2822400, 1, nframes * 4704 * 8, block, 0)
    data = 12 + per_channel * channels
    return b"DSD " + struct.pack("<QQQ", 28, 28 + 52 + data, 0) + fmt + b"data" + struct.pack("<Q", data)


def dsf_stream_blocks(channels, frames):
    """DSF audio blocks from DSDIFF frames (4704 bytes per channel, channels interleaved byte by byte, first bit in the
    MSB): each channel in turn, 4096 bytes at a time, bits reversed (DSF is LSB first). The last block is padded with
    the DSD silence pattern."""
    block = 4096
    bufs = [bytearray() for _ in range(channels)]
    for frame in frames:
        for c in range(channels):
            bufs[c] += frame[c::channels]
        while len(bufs[0]) >= block:
            yield b"".join(bytes(b[:block]) for b in bufs).translate(REV_BITS)
            for b in bufs:
                del b[:block]
    if bufs[0]:
        pad = block - len(bufs[0])
        yield b"".join(bytes(b) + b"\x69" * pad for b in bufs).translate(REV_BITS)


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
        """Should the measure wait? The OPPO busy (a disc, a film it plays itself): polled at most every 30 s, reusing
        the status the page or the app keep fresh (no polling of an idle player for nothing)."""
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
        past the 40 s limit (76 requests instead of 34): wait while the OPPO plays. A player in standby does not hold
        it up."""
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
        # a disc's own folder: "· CD 04 - Hymn Of The Big Wheel", "· Disc 2" (2026-12-01: such long searches got 503s)
        t = re.sub(r"\s*[\u00b7|]\s*(disc|cd|disque)\s*\d+\b.*$", "", t, flags=re.I)
        t = re.sub(r"\s+\d\s*(cd|discs?)s?\b", "", t, flags=re.I)                    # "Two For The Show 2CD"
        t = re.sub(r"\s+(19|20)\d\d\s*[-\u2013]\s*(19|20)\d\d\s*$", "", t)            # "... 1981-1996"
        t = re.sub(r"[\s.,]+((19|20)\d\d)?\s*(sacd|hybrid|remaster(ed)?|mch|multichannel)?\s*$", "", t, flags=re.I) if re.search(r"[\s.,]((19|20)\d\d|sacd)\s*$", t, re.I) else t
        t = re.sub(r"\s+\d\s*$", "", t)                                                # "... Broadway 2"
        t = re.sub(r"\s*([+=&])\s*", r" \1 ", t).strip()
        clean = re.sub(r"\s+", " ", t).strip()
        short = re.sub(r"\s*[\(\[\{].*?[\)\]\}]", "", clean).strip()
        short = re.split(r"\s+[-\u2013:]\s+", short)[0].strip()
        slash = clean.replace("_", "/") if re.search(r"\w_\w", clean) else ""        # "Singles 90_98": "/" in a folder name
        out = []
        for x in (title, clean, short, slash):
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
        busy = None
        for which in tries:
            for query_title in cls.search_titles(which["title"], which["artist"]):
                try:
                    found = cls._find(which, query_title)
                except urllib.error.HTTPError as ex:      # 503 on a long search: the shorter ones may go through
                    if ex.code != 503:
                        raise
                    busy = ex
                    continue
                if found:
                    return found
        if busy:
            raise busy                            # not "not found": MusicBrainz did not answer some of them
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
    def cached(cls, album, disc, n):
        """What is already kept for a track (the remote port never asks LRCLIB): the lyrics or {"found": False}."""
        track = cls.describe(album, disc, n)
        if not track or not track["title"]:
            return {"found": False}
        path = os.path.join(cls.DIR, "%s-%s-%d.json" % (album["id"], "f" if disc is None else "d%d" % disc, n))
        try:
            with open(path, encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("title") == track["title"]:
                return cached if cached.get("found") else {"found": False}            # looked up at home: nothing found
        except (OSError, ValueError):
            pass
        return {"found": False, "notCached": True}                                    # never looked up (the remote port does not look anything up)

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


class RemoteLookup:
    """The online lookups a phone asks for through the remote port (lyrics, album information, artist biography). The phone
    only ever talks to this server: the lookup is the one the home page runs (LRCLIB, MusicBrainz...), done here by one
    worker thread, one at a time, from a short queue. Each device has a token bucket and the whole port has one: a request
    that finds none gets the cached-only answer. A lookup that failed is not tried again for a few minutes."""
    lock = threading.Lock()
    queue = collections.deque()                 # (key, function)
    known = set()                               # keys queued or running
    failed = {}                                 # key -> time of the failure
    buckets = {}                                # device id (or None: the whole port) -> [tokens, time]
    worker = None
    now = staticmethod(time.time)
    MAX_QUEUE = 24
    FAIL_TTL = 300
    DEVICE = (8, 1 / 15.0)                      # burst, tokens per second (a burst of 8, then one every 15 s)
    GLOBAL = (24, 1 / 4.0)

    @classmethod
    def _take(cls, bucket_id, burst, rate, now):
        b = cls.buckets.setdefault(bucket_id, [float(burst), now])
        b[0] = min(float(burst), b[0] + (now - b[1]) * rate)
        b[1] = now
        if b[0] < 1:
            return False
        b[0] -= 1
        return True

    @classmethod
    def submit(cls, key, device, fn):
        """"pending" (queued or running: the page asks again in a few seconds), "failed" (tried a moment ago) or "limited"
        (no token, or the queue is full: the page gets the cached-only answer)."""
        now = cls.now()
        with cls.lock:
            if key in cls.known:
                return "pending"
            if now - cls.failed.get(key, -1e9) < cls.FAIL_TTL:
                return "failed"
            for k in [k for k, t in cls.failed.items() if now - t >= cls.FAIL_TTL]:
                del cls.failed[k]
            if len(cls.queue) >= cls.MAX_QUEUE:
                return "limited"
            # both buckets must have a token: look at them before taking from either
            dev_b, all_b = cls.buckets.get(device), cls.buckets.get(None)
            for bid, (burst, rate) in ((device, cls.DEVICE), (None, cls.GLOBAL)):
                b = cls.buckets.get(bid)
                if b and min(float(burst), b[0] + (now - b[1]) * rate) < 1:
                    return "limited"
            cls._take(device, *cls.DEVICE, now)
            cls._take(None, *cls.GLOBAL, now)
            cls.known.add(key)
            cls.queue.append((key, fn))
            if cls.worker is None or not cls.worker.is_alive():
                cls.worker = threading.Thread(target=cls._run, name="remote-lookup", daemon=True)
                cls.worker.start()
        return "pending"

    @classmethod
    def _run(cls):
        while True:
            with cls.lock:
                if not cls.queue:
                    cls.worker = None
                    return
                key, fn = cls.queue.popleft()
            ok = False
            try:
                res = fn()
                ok = not (isinstance(res, dict) and res.get("error"))
            except Exception as ex:
                log("remote lookup failed:", key[0], repr(ex))
            with cls.lock:
                cls.known.discard(key)
                if not ok:
                    cls.failed[key] = cls.now()

    @classmethod
    def idle(cls, timeout=5.0):
        """For the tests: wait until nothing is queued or running."""
        end = time.time() + timeout
        while time.time() < end:
            with cls.lock:
                if not cls.known:
                    return True
            time.sleep(0.01)
        return False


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


class LookupBackoff:
    """Lookups that keep failing (MusicBrainz answering 503 to some searches, every time): each failure is kept in
    DATA_DIR/lookup-failures.json and the next try waits 1 hour, then 1, 2, 4, 7 days. It holds across restarts (on
    2026-11-30 the same 13 albums were asked about 48 times each, the background lookups starting again at every
    restart). A success forgets it; a lookup asked from the page is not held back."""
    PATH = os.path.join(DATA_DIR, "lookup-failures.json")
    DELAYS = (3600, 86400, 2 * 86400, 4 * 86400, 7 * 86400)
    lock = threading.Lock()
    data = None

    @classmethod
    def _load(cls):
        if cls.data is None:
            cls.data = read_json_file(cls.PATH, {}) or {}
        return cls.data

    @classmethod
    def waiting(cls, key):
        with cls.lock:
            f = cls._load().get(key)
        return bool(f) and time.time() < f["at"] + cls.DELAYS[min(f["n"], len(cls.DELAYS)) - 1]

    @classmethod
    def mark(cls, key, ok):
        with cls.lock:
            d = cls._load()
            if ok and key not in d:
                return
            if ok:
                d.pop(key, None)
            else:
                d[key] = {"n": d.get(key, {}).get("n", 0) + 1, "at": int(time.time())}
            write_json_file(cls.PATH, d)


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
                    kind = "album:" if phase == "albums" else "artist:"
                    todo = [x for x in items if look(x, cached(x["id"])) and not LookupBackoff.waiting(kind + x["id"])]
                    st.update(phase=phase, done=0, total=len(todo))
                    for x in todo:
                        bad = cls._one(lambda: get(x), name(x))
                        LookupBackoff.mark(kind + x["id"], not bad)
                        failed += bad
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


def library_folders():
    """GET /api/folders (the page, and the remote port with the same answer): the library as folders, from the albums'
    own folder: {"folders": [{"dir": "Jazz/Kind of Blue (1959)", "album": "<id>"}, ...]}, slash-separated paths relative to
    the music folder, sorted; the page builds the tree. An album at the root has an empty dir. Cheap: no disk access."""
    with LIB.lock:
        rows = [{"dir": (a.get("dir") or "").replace(os.sep, "/").strip("/"), "album": a["id"]} for a in LIB.albums.values()]
    rows.sort(key=lambda r: (r["dir"].casefold(), r["album"]))
    return {"folders": rows}


def library_playlists():
    """GET /api/playlists: the library's playlists. None exist yet; Listen Later and the smart lists come later ("soon")."""
    return {"playlists": [], "soon": ["listen_later"]}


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
    out["pi_host"], err = host(body.get("pi_host", SETTINGS["pi_host"]), False)   # the assistant can install it later
    if err:
        return None, "pi_host:" + err
    for key, required in (("oppo_host", True), ("oppo_ip_control", False), ("nfs_server", False), ("app_address", False)):
        # a field the page does not send (nfs_server, gone with the USB player) keeps its value: it was saved empty
        out[key], err = host(body.get(key, SETTINGS.get(key, "")), required)
        if err:
            return None, key + ":" + err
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


def save_settings_quiet(settings):
    """Saves some settings without restarting (the ones that apply live); the in-memory copy follows."""
    os.makedirs(DATA_DIR, exist_ok=True)
    merged = dict(read_json_file(SETTINGS_FILE, None) or {}, **settings)
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(merged, f, indent=1, ensure_ascii=False)
    os.replace(tmp, SETTINGS_FILE)
    SETTINGS.update({k: v for k, v in settings.items() if k in DEFAULTS})


def save_settings_and_restart(settings):
    os.makedirs(DATA_DIR, exist_ok=True)
    # what the file holds besides what was checked (keys this page does not show) stays
    settings = dict(read_json_file(SETTINGS_FILE, None) or {}, **settings)
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=1, ensure_ascii=False)
    os.replace(tmp, SETTINGS_FILE)
    log("settings saved: restarting")

    def restart():
        time.sleep(1.0)   # let the answer reach the page
        if not settings.get("remote_enabled") or not settings.get("remote_autoopen", True):
            REMOTE.shutdown()                  # execv runs no exit hooks: the router's mapping is taken away first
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
        updating = "updating_db" in dict(mpd.command("status"))     # MPD indexing now: a library may come later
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
            "dirs": dirs, "updating": updating, "libraries": [{"name": x, "seen": x in dirs} for x in libs]}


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
    "Maximum Volume" to the ceiling of the settings, through the setup menu (Oppo.setup_item). Switching to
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
                    if PI:
                        PI.key("stop")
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


# --------------------------------------------------------------------------- the OPPO's DAC on its USB input

class OppoDac:
    """What the OPPO's DAC (ES9038PRO) is given while the player is on its USB input, from its kernel log as vidinfo keeps
    it (GET /log): the USB receiver (XMOS) as its source, DSD or PCM (the DAC microcontroller's DSD line, about 2.6 s
    after the start of a track), muted or not, its volume (100: nothing taken off). The sample rate is not in it: the
    USB receiver and the DAC agree on it by themselves, so it comes from what the USB player says it sends. The log
    scrolls (the input is polled every 0.6 s, 3 lines each time): the first read takes the whole buffer, the next ones
    the last lines, and the state is kept from one read to the next. Learned 2026-11-25/26 on a UDP-205."""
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


def library_by_key():
    """sim_key(artist) -> the library's artist."""
    with LIB.lock:
        return {k: ar for ar in LIB.artists for k in sim_keys(ar["name"])}


def radio_picks(artist, queued, want, tracks_of):
    """The endless radio's selection, library only (shared by the Pi player and the remote listener): albums of the
    artists the graph says are like `artist` (best first, with some chance), then of the same genre family. One track
    per artist, none already in `queued`. `tracks_of(album)` lists the playable items of an album (MPD URIs for the Pi,
    (album id, key) pairs remotely) or raises. Returns (items, number of similar artists the graph knew)."""
    by_key = library_by_key()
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
                all_uris = tracks_of(album)
            except Exception:                 # noqa: BLE001 - a track list that cannot be made: another album
                continue
            free = [u for u in all_uris if u not in queued]
            if free:
                uris.append(random.choice(free))
                break
        if len(uris) >= want:
            break
    return uris, learnt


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
    UPnP to upmpdcli, which drives MPD), and Roon (Roon Bridge on the Pi: the agent sees RAATServer open the DAC and
    reports source "roon", with the stream's format). oppo-pi-agent on the Pi (port 8095) hands the DAC over between them and MPD and
    tells this service (POST /api/pi/source); a renderer taking it wakes the OPPO (USB input) and the Denon (stereo
    input); MPD about to play has the agent free the DAC first."""
    USB_INPUT = 5
    RENDERERS = ("airplay", "spotify", "tidal", "roon")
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
        threading.Thread(target=self._libraries_start, daemon=True).start()
        threading.Thread(target=self._dsp_sync, daemon=True).start()
        threading.Thread(target=self._sim_learn, daemon=True).start()

    def index_progress(self):
        """MPD indexing on the player (the first time, an hour or more): how far, for the page's progress lines.
        MPD walks the libraries in order, folder after folder; this server knows how many folders each one has.
        Measured in the background at most every 10 s, on a connection of its own: the page never waits for it (a
        player switched off would hold it for seconds)."""
        cached = getattr(self, "_index", None) or (0.0, {"running": False})
        if time.time() - cached[0] >= 10 and not getattr(self, "_indexing_probe", False):
            self._indexing_probe = True
            self._index = (time.time(), cached[1])
            threading.Thread(target=self._index_measure, daemon=True).start()
        return cached[1]

    def _index_measure(self):
        out = {"running": False}
        client = MpdClient(self.host, self.port, timeout=5)
        try:
            if "updating_db" in dict(client.command("status")):
                done = total = 0
                where = None
                for lib in sorted(LIBRARIES or []):
                    try:
                        mine = sum(1 for e in os.scandir(os.path.join(MUSIC_ROOT, lib)) if e.is_dir() and not e.name.startswith((".", "@")))
                    except OSError:
                        mine = 0
                    try:                  # a library MPD has not reached yet: "No such directory"
                        seen = [v for k, v in client.command("lsinfo", lib)
                                if k == "directory" and not v.rsplit("/", 1)[-1].startswith((".", "@"))] if mine else []
                    except MpdError:
                        seen = []
                    total += mine
                    done += min(len(seen), mine)
                    if seen:
                        where = "%s › %s" % (lib, seen[-1].rsplit("/", 1)[-1])
                out = {"running": True, "done": done, "total": total, "where": where}
        except (MpdError, OSError):
            pass
        finally:
            client._drop()
            self._indexing_probe = False
        self._index = (time.time(), out)

    def _libraries_start(self):
        self.ensure_libraries()
        self.resume_indexing()

    def resume_indexing(self, wait=120):
        """MPD stopped in the middle of its indexing (an update of the player restarts it, a power cut…) keeps only
        what it had saved, and does not go on by itself: a library with clearly fewer folders in MPD than here is
        indexed again (MPD reads only what it does not have yet). Nothing while MPD indexes. Returns the libraries."""
        deadline = time.time() + wait
        while True:
            client = MpdClient(self.host, self.port, timeout=5)
            try:
                if "updating_db" in dict(client.command("status")):
                    return []
                todo = []
                for lib in LIBRARIES or []:
                    try:
                        mine = sum(1 for e in os.scandir(os.path.join(MUSIC_ROOT, lib)) if e.is_dir() and not e.name.startswith((".", "@")))
                    except OSError:
                        continue
                    try:
                        seen = sum(1 for k, v in client.command("lsinfo", lib) if k == "directory")
                    except MpdError:
                        seen = 0                  # not in MPD at all
                    if mine and seen < mine * 0.9:   # some folders hold no music: MPD leaves them out
                        todo.append(lib)
                for lib in todo:
                    client.command("update", lib)
                if todo:
                    log("Pi: MPD's index is short of %s: indexing again" % ", ".join(todo))
                return todo
            except (MpdError, OSError):
                if time.time() > deadline:
                    return None
                time.sleep(10)                    # MPD starting again (an update of the player)
            finally:
                client._drop()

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
        elif now and self.renderer_channels(now) != self.renderer_channels(before):
            threading.Thread(target=self.denon_follow_renderer, daemon=True).start()   # the stream's channels changed
        elif before and not now:
            log("Pi: %s left the DAC" % (before[1].get("name") or before[0]))

    @staticmethod
    def roon_chain(meta, dac, name):
        """The signal chain of a Roon zone playing on the Pi: the stream as ALSA opened it (the agent reads hw_params:
        {format, rate, channels}), the OPPO's USB receiver as usual. A raw DSD format (DSD_U32_BE...) is native DSD; PCM
        while the receiver reports DSD is DoP. Roon's own processing (DSP, upsampling) is not visible from here: the
        verdict says the USB link carries what the receiver got, not that Roon did not change the file."""
        fmt, hz = str(meta.get("format") or ""), meta.get("rate")
        ch = meta.get("channels")
        mode = ((dac or {}).get("mode") or "").upper()
        raw = re.match(r"^DSD_U(8|16|32)", fmt)
        word = int(raw.group(1)) if raw else None
        bits = None
        if word and hz:                       # raw DSD: one sample word carries 8, 16 or 32 DSD bits per channel
            codec, rate, file = "DSD", hz * word, None
        elif mode == "DSD" and hz:            # PCM frames while the receiver reads DSD: DoP (16 DSD bits per PCM frame)
            codec, rate, file = "DSD", hz * 16, "DoP"
        else:
            codec, rate, file = "PCM", hz or (dac or {}).get("usbRate"), "PCM"
            m = re.match(r"^S(\d+)", fmt)
            bits = int(m.group(1)) if m else None
        return {"pi": {"codec": codec, "rate": rate, "bits": bits, "channels": channel_label(ch) or "2.0", "file": file, "via": name,
                       "dop": file == "DoP"},
                "dac": dac, "verdict": "native" if mode else "pending"}

    @staticmethod
    def roon_overlay(out, rn):
        """What Roon says it plays on the OPPO's zone (title, artist, album, cover, position, transport) over the
        renderer's bare status. None (Roon not linked, zone not found): the bare status stays."""
        if not rn:
            return
        playing, paused = rn["state"] in ("playing", "loading"), rn["state"] == "paused"
        out["state"] = "PLAY" if playing else "PAUSE"
        now = out["now"]
        art = "/api/roon/cover/%s.jpg" % rn["art"] if rn.get("art") else None
        if rn.get("title"):
            out["title"] = rn["title"]
            out["info"] = {"title": rn["title"], "artist": rn.get("artist") or now.get("name"), "album": rn.get("album")}
        now.update(title=rn.get("title"), artist=rn.get("artist"), songAlbum=rn.get("album"), art=art, roonArt=rn.get("art"),
                   device=rn.get("zone"), control=True, seekable=bool(rn.get("seek")))
        pos, length = rn.get("position"), rn.get("length")
        if pos is not None and length:
            out["elapsed"], out["remaining"] = int(pos), max(0, int(length - pos))
            out["position"], out["duration"] = round(pos, 2), round(float(length), 2)
        out["paused"] = paused

    @staticmethod
    def renderer_channels(ren):
        """Channels of the stream a renderer sends (the agent reads them from ALSA's hw_params; 2 when it does not say).
        Roon pads a 5.1 file to the output's 8 channels: still multichannel, which is all the Denon's choice needs."""
        try:
            return int(((ren[1].get("meta") or {}).get("channels")) or 2)
        except (TypeError, ValueError):
            return 2

    def denon_follow_renderer(self):
        """The Denon on the input of what a renderer plays, as for MPD: the multichannel analog input for more than two
        channels, the stereo one for two. Asked at the start of a session and when its channel count changes, not on every
        status (an input chosen by hand stays while the stream does not change)."""
        ren = self.renderer()
        if not ren or not DENON or not DENON.state.get("connected") or DENON.state.get("power") != "ON":
            return
        channels = self.renderer_channels(ren)
        output = "multich" if channels > 2 and DENON.multich_input else "analog"
        sent = getattr(self, "denon_sent", None)
        if sent and sent[0] == output and time.time() - sent[1] < 5:
            return
        if DENON.view().get("output") != output:
            self.denon_sent = (output, time.time())
            log("Pi: Denon on its %s input (%s, %d channels)" % ("multichannel" if output == "multich" else "stereo", ren[0], channels))
            try:
                DENON.set_output(output)
            except ValueError:
                pass

    def renderer_chain(self):
        """A phone plays through a renderer: the OPPO on, on its USB input; the Denon on, on its stereo input."""
        try:
            with self.chain_lock:
                self.oppo_on_usb()
                self.denon_on()
            self.denon_follow_renderer()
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
            if (self.st.get("state") != "play" and not self.renderer()) or not VIDINFO_PORT:   # MPD plays, or a renderer holds the DAC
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
        ren = self.renderer()
        if ren and ren[0] == "roon" and ROON.control(name):
            return "OK"                       # Roon drives its own transport (the key goes to its zone)
        if ren and name in ("stop", "pause", "toggle"):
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
        ren = self.renderer()
        if ren and ren[0] == "roon" and ROON.seek(position):
            return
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
        """A TidalQueue of what the page asked for: its tracks, its folder of the cache and the files' names."""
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
        os.makedirs(q.dir, exist_ok=True)         # the album's folder of the cache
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
        try:
            chosen = radio_home_url(st, url)          # a mirror when the main address refuses (a 3 s probe), else the same address
        except Exception as ex:                       # whatever the probe did, the station starts on its main address
            log("Pi: radio probe failed (%s), main address kept" % repr(ex)[:100])
            chosen = url
        self.ensure_chain()
        self.radio[url] = st
        self.radio[chosen] = st
        self.last_radio = dict(st, url=url)
        try:
            with open(os.path.join(DATA_DIR, "pi-radio.json"), "w", encoding="utf-8") as f:
                json.dump(self.last_radio, f, ensure_ascii=False)
        except OSError:
            pass
        self.started_radio_at = time.time()           # the bitrate MPD gives settles after a few seconds
        self.dsp_follow(chosen)
        self.mpd.commands([("clear",), ("add", chosen), ("play", 0)])
        log("Pi: radio %s (%s): %s" % (st["name"], st.get("label") or "?", chosen))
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
        return library_by_key()

    def _local_picks(self, artist, queued, want):
        """Library tracks (MPD URIs) for the endless play: see radio_picks()."""
        def uris_of(album):
            return self.album_uris(album)[0]
        return radio_picks(artist, queued, want, uris_of)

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
            if src == "roon":
                out["chain"] = self.roon_chain(meta, dac, name)
                self.roon_overlay(out, ROON.now())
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


# ------------------------------------------------------------------------------------ Roon (extension of the Core)

ROONAPI_VERSION = "0.1.6"            # roonapi (pyroon), Apache-2.0; its dependencies (requests, websocket-client, six, ifaddr) come with it


class RoonLink:
    """Roon's Extension API (the Core's websocket, MOO protocol) through the community `roonapi` package, installed once
    into DATA_DIR/pylib-roon (like paramiko). The Roon Bridge on the USB player is the zone's output; this extension
    gives the page what Roon plays there (title, artist, album, cover, position) and drives its transport. Nothing here
    is needed for the sound. The user enables the extension once in Roon > Settings > Extensions; the token is kept in
    DATA_DIR/roon.json. One background thread owns the connection (discovery or the Core address set by hand,
    reconnection with a growing pause); the web handlers only read a snapshot kept up to date by the Core's events."""
    OUTPUT = "OPPO UDP-205 USB DAC 7.1"      # the Pi's Roon Bridge output (auto zone choice)
    PORTS = (9330, 9332, 9100, 9101, 9102, 9103, 9104, 9105)   # 9330: Roon 2.x; 91xx: older Cores
    lib_lock = threading.Lock()
    lib_failed = 0.0
    module = None

    def __init__(self, path=None):
        self.path = path or os.path.join(DATA_DIR, "roon.json")
        self.dir = os.path.join(DATA_DIR, "roon")
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.cfg = {"enabled": False, "core": "", "zone": "", "token": ""}
        try:
            with open(self.path, encoding="utf-8") as f:
                got = json.load(f)
            for k in self.cfg:
                if k in got and isinstance(got[k], type(self.cfg[k])):
                    self.cfg[k] = got[k]
        except (OSError, ValueError, AttributeError):
            pass
        self.status = "off"                  # off, installing, unavailable, searching, waiting, connected
        self.core = {}                       # name, version, host, port
        self.zones = {}                      # zone id -> summary (see _summary)
        self.api = None
        self.thread = None
        self.fetching = set()

    # ------------------------------------------------------------------ settings
    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f)
        os.replace(tmp, self.path)

    def configure(self, body):
        """enabled, core ("host" or "host:port", "" = discovery), zone (an output's name, "" = automatic)."""
        with self.lock:
            if "enabled" in body:
                self.cfg["enabled"] = bool(body["enabled"])
            if "core" in body:
                core = str(body["core"] or "").strip()
                if core and not re.fullmatch(r"[A-Za-z0-9._-]+(:\d{1,5})?", core):
                    raise ValueError("bad_address")
                self.cfg["core"] = core
            if "zone" in body:
                self.cfg["zone"] = str(body["zone"] or "").strip()[:120]
            self.save()
        self.wake.set()
        if self.cfg["enabled"]:
            self.start()

    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.thread = threading.Thread(target=self._run, daemon=True, name="roon")
            self.thread.start()

    # ------------------------------------------------------------------ library
    @classmethod
    def lib(cls):
        with cls.lib_lock:
            if cls.module:
                return cls.module
            if time.time() - cls.lib_failed < 300:
                raise RuntimeError("roon_unavailable")
            target = os.path.join(DATA_DIR, "pylib-roon")
            if target not in sys.path:
                sys.path.insert(0, target)
            metadata = importlib.import_module("importlib.metadata")
            try:
                try:
                    have = metadata.version("roonapi")
                except metadata.PackageNotFoundError:
                    have = None
                if have != ROONAPI_VERSION:
                    log("installing roonapi %s into %s (once) for Roon…" % (ROONAPI_VERSION, target))
                    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                                    "--target", target, "--root-user-action", "ignore", "--upgrade", "--only-binary=:all:",
                                    "roonapi==" + ROONAPI_VERSION], check=True, timeout=600)
                    importlib.invalidate_caches()
                cls.module = importlib.import_module("roonapi")
                logging_module = importlib.import_module("logging")
                cls.module.LOGGER.handlers.clear()
                cls.module.LOGGER.setLevel(logging_module.CRITICAL)
            except Exception as ex:          # noqa: BLE001
                cls.lib_failed = time.time()
                log("roonapi unavailable:", repr(ex))
                raise RuntimeError("roon_unavailable")
            return cls.module

    def _make_api(self, module, host, port):
        """roonapi's client, its state kept per instance (the package keeps it on the class) and the registration's
        answer (token, Core name and version) caught."""
        link = self

        class Client(module.RoonApi):
            def __init__(self, *a, **kw):
                self._zones, self._outputs, self._state_callbacks = {}, {}, []
                super().__init__(*a, **kw)

            def _server_registered(self, reginfo):
                try:
                    link._registered(reginfo)
                finally:
                    super()._server_registered(reginfo)

        appinfo = {"extension_id": "oppo-usb-music", "display_name": "OPPO USB Music", "display_version": VERSION,
                   "publisher": "OPPO USB Music", "email": "noreply@users.noreply.github.com",
                   "website": "https://github.com/run51/oppo-usb-music"}
        api = Client(appinfo, self.cfg.get("token") or None, host, port, blocking_init=False)
        api.register_state_callback(self._event)
        return api

    def _registered(self, reginfo):
        with self.lock:
            self.core = dict(self.core, name=reginfo.get("display_name"), version=reginfo.get("display_version"))
            if reginfo.get("token") and reginfo["token"] != self.cfg.get("token"):
                self.cfg["token"] = reginfo["token"]
                try:
                    self.save()
                except OSError as ex:
                    log("Roon: token not saved:", ex)
        log("Roon: connected to %s %s" % (self.core.get("name"), self.core.get("version") or ""))

    # ------------------------------------------------------------------ connection loop
    def _find(self):
        """(host, port) of the Core: the address set by hand (the first open port when none is given), else SOOD
        discovery (multicast: it may not reach a container on a bridge network)."""
        core = self.cfg.get("core")
        if core:
            host, sep, port = core.rpartition(":")
            if sep and port.isdigit():
                return host, int(port)
            for p in self.PORTS:
                try:
                    socket.create_connection((core, p), timeout=1.5).close()
                    return core, p
                except OSError:
                    continue
            return None
        module = self.lib()
        found = module.RoonDiscovery().first()
        return found if found and found[0] else None

    def _run(self):
        pause = 5
        while True:
            self.wake.clear()
            if not self.cfg["enabled"]:
                self._drop("off")
                self.wake.wait(3600)
                continue
            try:
                self._set("installing" if not self.module else "searching")
                module = self.lib()
                self._set("searching")
                where = self._find()
                if not where:
                    self.wake.wait(pause)
                    pause = min(60, pause * 2)
                    continue
                with self.lock:
                    self.core = {"host": where[0], "port": where[1]}
                self.api = self._make_api(module, *where)
                self._set("waiting")
                since = time.time()
                while self.cfg["enabled"] and not self.wake.is_set():
                    sock = getattr(self.api, "_roonsocket", None)
                    if getattr(self.api, "ready", False):
                        pause = 5
                        self._set("connected")
                    elif sock is not None and getattr(sock, "failed_state", False):
                        break
                    elif time.time() - since > 20 and not getattr(sock, "connected", False):
                        break
                    self.wake.wait(1)
                if not self.wake.is_set():
                    self.wake.wait(pause)         # the Core went away: a new try after a growing pause
                    pause = min(60, pause * 2)
            except RuntimeError:
                self._set("unavailable")
                self.wake.wait(300)
            except Exception as ex:               # noqa: BLE001 - the link is a convenience: tried again
                log("Roon:", repr(ex))
                self.wake.wait(pause)
                pause = min(60, pause * 2)
            finally:
                if self.api:
                    self._drop(None)

    def _set(self, status):
        with self.lock:
            self.status = status

    def _drop(self, status):
        api, self.api = self.api, None
        if api:
            try:
                api.stop()
            except Exception:                    # noqa: BLE001
                pass
        with self.lock:
            self.zones = {}
            if status:
                self.status = status
                self.core = {}

    # ------------------------------------------------------------------ the Core's events
    @staticmethod
    def _summary(z):
        np_ = z.get("now_playing") or {}
        lines = np_.get("three_line") or {}
        return {"id": z.get("zone_id"), "name": z.get("display_name"), "state": z.get("state"),
                "outputs": [{"id": o.get("output_id"), "name": o.get("display_name"), "volume": bool(o.get("volume"))}
                            for o in z.get("outputs") or []],
                "title": lines.get("line1") or (np_.get("one_line") or {}).get("line1"), "artist": lines.get("line2"),
                "album": lines.get("line3"), "image": np_.get("image_key"), "length": np_.get("length"),
                "seek": z.get("seek_position") if z.get("seek_position") is not None else np_.get("seek_position"),   # seek events update the zone's own
                "at": time.time(),
                "allow": {k: bool(z.get("is_%s_allowed" % k)) for k in ("play", "pause", "next_track", "previous_track", "seek")}}

    def _event(self, event, ids):
        api = self.api
        if not api:
            return
        for _ in range(3):
            try:
                zones = {k: self._summary(dict(v)) for k, v in list(api.zones.items())}
                break
            except (RuntimeError, AttributeError):
                time.sleep(0.05)
        else:
            return
        with self.lock:
            self.zones = zones
        z = self.zone()
        if z and z.get("image"):
            self._fetch_cover(z["image"])

    # ------------------------------------------------------------------ the zone of the OPPO
    def zone(self):
        """Summary of the zone that is the OPPO: the output chosen in the settings, else the one named like the Pi's
        output, else any output with OPPO in its name. None when there is none."""
        with self.lock:
            zones, want = list(self.zones.values()), (self.cfg.get("zone") or "").strip().lower()
        for pick in ([want] if want else []) + [self.OUTPUT.lower()]:
            for z in zones:
                if any((o["name"] or "").lower() == pick for o in z["outputs"]) or (z["name"] or "").lower() == pick:
                    return z
        if not want:
            for z in zones:
                if any("oppo" in (o["name"] or "").lower() for o in z["outputs"]):
                    return z
        return None

    def usable(self):
        return self.status == "connected" and self.zone() is not None

    def view(self):
        with self.lock:
            zones = list(self.zones.values())
            out = {"enabled": self.cfg["enabled"], "core": self.cfg["core"], "zone": self.cfg["zone"], "status": self.status,
                   "coreName": self.core.get("name"), "coreVersion": self.core.get("version"), "paired": bool(self.cfg["token"])}
        z = self.zone()
        out["active"] = z and z["name"]
        out["outputs"] = [o["name"] for x in zones for o in x["outputs"] if o["name"]]
        return out

    def now(self):
        """What the OPPO's zone plays, for the status, or None (the zone is unknown)."""
        z = self.zone()
        if not z:
            return None
        pos, length = z.get("seek"), z.get("length")
        if pos is not None and z.get("state") == "playing":
            pos = pos + max(0.0, min(2.0, time.time() - z["at"]))
            pos = min(pos, length) if length else pos
        art = None
        if z.get("image"):
            h = self.cover_hash(z["image"])
            if os.path.isfile(self.cover_file(h)):
                art = h
        return {"zone": z["name"], "state": z.get("state"), "title": z.get("title"), "artist": z.get("artist"),
                "album": z.get("album"), "art": art, "position": pos, "length": length,
                "seek": z["allow"].get("seek"), "volume": any(o["volume"] for o in z["outputs"])}

    # ------------------------------------------------------------------ covers
    @staticmethod
    def cover_hash(image_key):
        return hashlib.md5(str(image_key).encode()).hexdigest()[:16]

    def cover_file(self, h):
        return os.path.join(self.dir, "c-%s.jpg" % h)

    def _fetch_cover(self, image_key):
        """The cover from the Core, once, in the background (the status never waits for it)."""
        h = self.cover_hash(image_key)
        with self.lock:
            if h in self.fetching or os.path.isfile(self.cover_file(h)) or not self.api:
                return
            self.fetching.add(h)
            url = self.api.get_image(image_key, "fit", 600, 600)
        threading.Thread(target=self._fetch, args=(h, url), daemon=True).start()

    def _fetch(self, h, url):
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                data = r.read(8 << 20)
            if data[:2] == b"\xff\xd8" or data[:4] == b"\x89PNG":
                os.makedirs(self.dir, exist_ok=True)
                tmp = self.cover_file(h) + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, self.cover_file(h))
                files = sorted((os.path.join(self.dir, x) for x in os.listdir(self.dir) if x.startswith("c-")), key=os.path.getmtime)
                for old in files[:-60]:
                    os.remove(old)
        except (OSError, ValueError) as ex:
            log("Roon: cover not fetched:", type(ex).__name__)
        finally:
            with self.lock:
                self.fetching.discard(h)

    # ------------------------------------------------------------------ transport (always in the background)
    CONTROLS = {"toggle": "playpause", "play": "play", "pause": "pause", "stop": "stop", "next": "next", "prev": "previous"}

    def control(self, key):
        """True when Roon takes the key (its zone is known), done in the background."""
        z, api = self.zone(), self.api
        what = self.CONTROLS.get(key)
        if not z or not api or self.status != "connected":
            return False
        if what:
            threading.Thread(target=self._call, args=(api.playback_control, z["id"], what), daemon=True).start()
        return True

    def seek(self, seconds):
        z, api = self.zone(), self.api
        if not z or not api or self.status != "connected":
            return False
        threading.Thread(target=self._call, args=(api.seek, z["id"], max(0, int(seconds)), "absolute"), daemon=True).start()
        return True

    @staticmethod
    def _call(fn, *args):
        try:
            fn(*args)
        except Exception as ex:                  # noqa: BLE001
            log("Roon: command failed:", repr(ex))


ROON = RoonLink()


# ------------------------------------------------------------------------------------ Internet radio (Radio Browser)

def public_url(url):
    """Is this an http(s) address whose host resolves only to public addresses? A station's logo or website is somebody else's
    word: it must never make the server fetch from the home network (loopback, private, link-local, multicast, reserved...).
    Every address the name resolves to is checked."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
        host = parts.hostname
        if parts.scheme not in ("http", "https") or not host:
            return False
        infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
        if not infos:
            return False
        for info in infos:
            ip = ipaddress.ip_address(info[4][0].split("%")[0])
            if getattr(ip, "ipv4_mapped", None):
                ip = ip.ipv4_mapped
            if not ip.is_global or ip.is_multicast or ip.is_loopback or ip.is_link_local or ip.is_private or ip.is_reserved or ip.is_unspecified:
                return False
        return True
    except (ValueError, OSError, UnicodeError):
        return False


class PublicRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect is followed only to a public address (checked again at each hop)."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not public_url(urllib.parse.urljoin(req.full_url, newurl)):
            raise urllib.error.URLError("not_public")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_public(url, headers=None, timeout=6):
    """urlopen for an address that came from outside: refused unless public, redirects checked too."""
    url = url.replace(" ", "%20")
    if not public_url(url):
        raise urllib.error.URLError("not_public")
    opener = urllib.request.build_opener(PublicRedirects)
    return opener.open(urllib.request.Request(url, headers=headers or {}), timeout=timeout)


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
    CACHE_MAX = 300                       # answers kept
    KNOWN_MAX = 5000                      # stations seen in answers kept besides the favourites, the extra and Radio France ones (which never go)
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
        self.cache_lock = threading.Lock()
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
        with self.cache_lock:
            hit = self.cache.get(key)
            if hit:
                self.cache[key] = self.cache.pop(key)           # most recently used last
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
                with self.cache_lock:
                    self.cache.pop(key, None)
                    self.cache[key] = (time.time(), data)
                    while len(self.cache) > self.CACHE_MAX:
                        self.cache.pop(next(iter(self.cache)), None)       # the least recently used goes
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
            self._remember(st)
        return st

    def _remember(self, st):
        """A station seen in an answer is kept by its id, the most recently seen last; the oldest go beyond KNOWN_MAX."""
        with self.cache_lock:
            self.known.pop(st["id"], None)
            self.known[st["id"]] = st
            keep = {x["id"] for x in self.favorites} | {x["id"] for x in self.extra} | {x["id"] for x in self.rf}
            if len(self.known) > self.KNOWN_MAX + len(keep):
                loose = [k for k in self.known if k not in keep]
                for k in loose[:max(0, len(loose) - self.KNOWN_MAX)]:
                    self.known.pop(k, None)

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
                with open_public(url, {"User-Agent": "OPPOMusic/%s" % VERSION}) as r:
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
            with open_public(url, {"User-Agent": "OPPOMusic/%s" % VERSION}) as r:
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
    """The folder where Tidal tracks are written for the USB player (it reads them through this service, /pi/tidal/):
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

    def has(self, folder, name, track_id):
        """True when that file of the folder was written for that track (a placeholder or another track is not)."""
        with self.lock:
            return ((self.index().get(folder) or {}).get("files") or {}).get(name) == str(track_id)

    def evict(self, keep=()):
        """Keeps the folder under its cap: deletes whole queue folders (only ours: t<digits>, q<letters and digits>),
        the least recently played first, never one in keep (the one being cached). A folder still held open cannot
        always be deleted: it is tried again RETRY s later."""
        if not self.dir:
            return
        keep = set(keep)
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
    """A queue of Tidal tracks being played (PiPlayer.tidal_queue): metadata, file names in its cache folder and, per
    track, the state of its file (None: not cached yet, "downloading", "cached", "refused", "failed"), its format and
    Tidal's stream answer."""
    def __init__(self, key, folder, title, artist, album_id, tracks, base):
        self.key, self.folder, self.title, self.artist, self.album_id, self.tracks = key, folder, title, artist, album_id, tracks
        self.serial = uuid.uuid4().hex[:12]           # the status's now["qid"]: which queue it is about
        self.dir = os.path.join(base, folder)
        self.files = queue_files(tracks)
        self.state = [None if t.get("available", True) else "refused" for t in tracks]
        self.fmt, self.info, self.reason = {}, {}, {}
        self.cond, self.abort = threading.Condition(), threading.Event()
        self.mode, self.order = None, []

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


class TidalPlayer:
    """Tidal for the USB player (PiPlayer: POST /api/tidal/play, the play queue): the tracks of what the page asked to
    play (build), the start track Tidal gives (first_playable), a track cached as a FLAC file of the cache folder
    (ensure: one download at a time, see TidalTrackFile), and what the status says of a Tidal queue (now,
    status_album)."""
    MAX_TRACKS, MAX_REFUSED = 500, 8

    def __init__(self, account, catalog, cache):
        self.account, self.catalog, self.cache = account, catalog, cache
        self.fetcher = TidalTrackFile(account, os.path.join(TIDAL_DIR, "work"))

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

    def ensure(self, q, pos, info=None, strict=False):
        """Caches track pos of q; True when its file is there (a download of it already running is waited for). Refused or
        failed: False (the USB player skips that track); strict (the start track): raises instead."""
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
            return False
        except RuntimeError as ex:
            aborted = str(ex) == "aborted"
            q.set(pos, None if aborted else "failed", reason=None if aborted else str(ex))
            if not aborted and not strict and not str(ex).startswith("tidal_"):
                log("Tidal: track %d not cached: %s" % (pos + 1, ex))
                return False
            raise
        except Exception as ex:
            q.set(pos, "failed", reason=type(ex).__name__)
            if strict:
                raise
            log("Tidal: track %d not cached: %s" % (pos + 1, type(ex).__name__))
            return False
        self.cache.remember(q.folder, q.files[pos], t["id"])
        q.set(pos, "cached", got)
        self.cache.evict(keep={q.folder})
        return True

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


def glob_files(folder, prefix, suffix):
    try:
        return [e.path for e in os.scandir(folder) if e.name.startswith(prefix) and e.name.endswith(suffix)]
    except OSError:
        return []


def tidal_prepare():
    """At start, when Tidal is enabled: tidalapi ready (installed once), cache folder created, downloads and remuxes left
    by a stop removed (work/*.mp4, *.part in our queue folders)."""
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

class QueueError(RuntimeError):
    """A request on the play queue that is refused: error code and HTTP status for the page."""
    def __init__(self, code, status):
        super().__init__(code)
        self.code, self.status = code, status


STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
          "/icon.png": ("icon.png", "image/png")}


# ------------------------------------------------------------------------------------------ USB player: install, updates

# The USB player's files (install.sh, the agent…): next to server.py once installed (the Unraid app folder holds both),
# or next to the server folder in the repository.
PLAYER_DIR = next((d for d in (os.path.join(HERE, "player"), os.path.join(os.path.dirname(HERE), "player"))
                   if os.path.isfile(os.path.join(d, "install.sh"))), None)
SSH_DIR = os.path.join(DATA_DIR, "ssh")
PLAYER_FILE = os.path.join(DATA_DIR, "player.json")     # the USB player this app installed: host, access, options
SETUP_FILE = os.path.join(DATA_DIR, "player-setup.json")  # the last install's outcome, kept across the restart
PARAMIKO_VERSION = "5.1.0"
UPDATE_REPO = ENV("UPDATE_REPO", "run51/oppo-usb-music").strip()
UPDATE_URL = ENV("UPDATE_URL", "").strip() or "https://api.github.com/repos/%s/releases/latest" % UPDATE_REPO
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def version_key(v):
    """'1.0.0-beta' -> sortable tuple; a pre-release sorts before its release. None: not a version."""
    m = re.match(r"^v?(\d+)\.(\d+)(?:\.(\d+))?(?:-([0-9A-Za-z.]+))?$", str(v or "").strip())
    if not m:
        return None
    pre = m.group(4)
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), 0 if pre else 1, pre or ""


def read_json_file(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json_file(path, data, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def player_bundle(player_dir=None, version=None):
    """The USB player's files as a .tar.gz (player/…, with player/VERSION), for install.sh on the player."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        def keep(ti):
            if "__pycache__" in ti.name or ti.name.endswith(".pyc"):
                return None
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = "root"
            return ti
        tar.add(player_dir or PLAYER_DIR, arcname="player", filter=keep)
        data = ((version or VERSION) + "\n").encode()
        ti = tarfile.TarInfo("player/VERSION")
        ti.size, ti.mode, ti.mtime = len(data), 0o644, int(time.time())
        tar.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def save_setting(key, value):
    """Changes one saved setting (the page's other settings untouched) and restarts."""
    settings = read_json_file(SETTINGS_FILE, None) or {k: SETTINGS[k] for k in DEFAULTS}
    settings[key] = value
    save_settings_and_restart(settings)


def playing_now():
    """Is something playing (the restart guard of updates)?"""
    try:
        if PI and (PI.status() or {}).get("state") == "PLAY":
            return True
    except Exception:                       # noqa: BLE001
        pass
    return False


class Ssh:
    """SSH to the USB player: paramiko, installed once into DATA_DIR/pylib-ssh (pip; ready-built wheels only)."""
    lock = threading.Lock()
    module = None
    failed = 0

    @classmethod
    def lib(cls):
        with cls.lock:
            if cls.module:
                return cls.module
            if time.time() - cls.failed < 300:
                raise RuntimeError("ssh_unavailable")
            target = os.path.join(DATA_DIR, "pylib-ssh")
            if target not in sys.path:
                sys.path.insert(0, target)
            metadata = importlib.import_module("importlib.metadata")
            try:
                try:
                    have = metadata.version("paramiko")
                except metadata.PackageNotFoundError:
                    have = None
                if have != PARAMIKO_VERSION:
                    log("installing paramiko %s into %s (once) for the USB player's install…" % (PARAMIKO_VERSION, target))
                    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                                    "--target", target, "--root-user-action", "ignore", "--upgrade", "--only-binary=:all:",
                                    "paramiko==" + PARAMIKO_VERSION], check=True, timeout=600)
                    importlib.invalidate_caches()
                cls.module = importlib.import_module("paramiko")
                logging_module = importlib.import_module("logging")
                logging_module.getLogger("paramiko").setLevel(logging_module.CRITICAL)
            except Exception as ex:          # noqa: BLE001
                cls.failed = time.time()
                log("paramiko unavailable:", repr(ex))
                raise RuntimeError("ssh_unavailable")
            return cls.module

    @classmethod
    def connect(cls, host, user, password=None, key=False):
        """key: the app's own key (updates), the player's host key then checked against the one kept at install."""
        pk = cls.lib()
        client = pk.SSHClient()
        known = os.path.join(SSH_DIR, "known_hosts")
        if key and os.path.isfile(known):
            client.load_host_keys(known)
            client.set_missing_host_key_policy(pk.RejectPolicy())
        else:
            client.set_missing_host_key_policy(pk.AutoAddPolicy())
        kw = dict(hostname=host, port=22, username=user, timeout=10, banner_timeout=15, auth_timeout=15,
                  allow_agent=False, look_for_keys=False)
        if key:
            kw["key_filename"] = os.path.join(SSH_DIR, "id_ed25519")
        else:
            kw["password"] = password
        try:
            client.connect(**kw)
        except pk.AuthenticationException:
            raise RuntimeError("auth_failed")
        except pk.BadHostKeyException:
            raise RuntimeError("host_key_changed")
        except (socket.timeout, OSError, pk.SSHException) as ex:
            log("USB player: SSH to %s: %r" % (host, ex))
            raise RuntimeError("unreachable")
        return client

    @staticmethod
    def run(client, script, sudo_password=None, as_root=True, on_line=None, timeout=3600):
        """Runs a shell script on the player (as root through sudo unless logged in as root). The sudo password, when
        one is needed, goes to sudo's stdin; the script's own stdin is /dev/null. Returns (exit code, last lines)."""
        cmd = "bash -c " + shlex.quote("exec </dev/null; " + script)
        user = client.get_transport().get_username()
        if as_root and user != "root":
            cmd = "sudo -S -p '' " + cmd
        chan = client.get_transport().open_session()
        chan.set_combine_stderr(True)
        chan.settimeout(timeout)
        chan.exec_command(cmd)
        if as_root and user != "root":
            chan.sendall(((sudo_password or "") + "\n").encode())
        chan.shutdown_write()
        tail, buf = collections.deque(maxlen=200), b""

        def emit(raw):
            line = ANSI_RE.sub("", raw.decode("utf-8", "replace")).rstrip()
            tail.append(line)
            if on_line:
                on_line(line)
        while True:
            data = chan.recv(4096)
            if not data:
                break
            buf += data
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                emit(raw)
        if buf:
            emit(buf)
        return chan.recv_exit_status(), list(tail)

    @staticmethod
    def app_key():
        """The app's own SSH key (made once), for updates without the password. Returns its public line."""
        path = os.path.join(SSH_DIR, "id_ed25519")
        if not os.path.isfile(path):
            Ssh.lib()
            ser = importlib.import_module("cryptography.hazmat.primitives.serialization")
            ed = importlib.import_module("cryptography.hazmat.primitives.asymmetric.ed25519")
            k = ed.Ed25519PrivateKey.generate()
            os.makedirs(SSH_DIR, mode=0o700, exist_ok=True)
            with open(path + ".tmp", "wb") as f:
                f.write(k.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.OpenSSH, ser.NoEncryption()))
            os.chmod(path + ".tmp", 0o600)
            os.replace(path + ".tmp", path)
            with open(path + ".pub", "wb") as f:
                f.write(k.public_key().public_bytes(ser.Encoding.OpenSSH, ser.PublicFormat.OpenSSH) + b" oppo-usb-music\n")
        with open(path + ".pub", encoding="utf-8") as f:
            return f.read().strip()

    @staticmethod
    def keep_host_key(client, host):
        pk = Ssh.lib()
        known = os.path.join(SSH_DIR, "known_hosts")
        os.makedirs(SSH_DIR, mode=0o700, exist_ok=True)
        keys = pk.HostKeys()
        if os.path.isfile(known):
            keys.load(known)
        k = client.get_transport().get_remote_server_key()
        keys.add(host, k.get_name(), k)
        keys.save(known)


def lan_prefixes():
    """The /24 networks to look into: those of the addresses in the settings (the OPPO's, the amplifier's…), or
    SCAN_PREFIXES (e.g. "192.168.1,192.168.2")."""
    forced = [x.strip().rstrip(".") for x in ENV("SCAN_PREFIXES", "").split(",") if re.match(r"^\s*\d+\.\d+\.\d+\.?\s*$", x)]
    if forced:
        return forced[:4]
    own = set()
    try:
        own.add(socket.gethostbyname(socket.gethostname()).rsplit(".", 1)[0])
    except OSError:
        pass
    out = []
    for value in (SETTINGS["oppo_host"], SETTINGS["pi_host"], SETTINGS["app_address"], SETTINGS["nfs_server"],
                  SETTINGS["denon_address"], SETTINGS["oppo_ip_control"]):
        host = str(value or "").strip()
        if host.count(":") == 1:
            host = host.split(":")[0]
        if not host:
            continue
        try:
            ip = socket.gethostbyname(host)
        except OSError:
            continue
        a = [int(x) for x in ip.split(".")]
        private = a[0] == 10 or (a[0] == 192 and a[1] == 168) or (a[0] == 172 and 16 <= a[1] <= 31)
        prefix = ip.rsplit(".", 1)[0]
        if private and prefix not in own and not (a[0] == 172 and a[1] == 17) and prefix not in out:
            out.append(prefix)
    return out[:4]


def scan_host(ip):
    """What answers at ip: SSH (with its banner), NFS, SMB; its name. None: nothing."""
    found = {}
    for port in (22, 2049, 445):
        try:
            with socket.create_connection((ip, port), timeout=0.6) as s:
                if port == 22:
                    s.settimeout(1.5)
                    try:
                        found["banner"] = s.recv(255).decode("ascii", "replace").strip()
                    except OSError:
                        found["banner"] = ""
                found[port] = True
        except OSError:
            pass
    if not found:
        return None
    try:
        name = socket.gethostbyaddr(ip)[0].split(".")[0]
    except OSError:
        name = ""
    banner = found.get("banner", "")
    system = ("Raspberry Pi OS" if "Raspbian" in banner else "Debian" if "Debian" in banner
              else "Ubuntu" if "Ubuntu" in banner else "")
    return {"ip": ip, "name": name, "ssh": 22 in found, "nfs": 2049 in found, "smb": 445 in found,
            "system": system, "banner": banner[:80]}


PLAYER_RENDERERS = ("airplay", "spotify", "upnp", "roon")   # the USB player's optional services (install.sh --<name>)


class PlayerSetup:
    """The settings page's assistant that installs a USB player: finds the computers that answer SSH, logs in with the
    user and password chosen in Raspberry Pi Imager, checks the computer, finds the music share (the player itself
    lists the NAS's exports and opens them), then runs install.sh there, step by step. The password stays in memory
    during the install only. Optionally the app's own key is added for root, for updates without the password."""
    lock = threading.RLock()
    state = {"phase": "idle"}
    client = None
    password = None
    log_lines = collections.deque(maxlen=400)

    STEP_IDS = ["check", "packages", "share", "mpd", "agent", "dsp", "airplay", "spotify", "upnp", "roon", "start", "done"]

    @classmethod
    def view(cls):
        with cls.lock:
            out = dict(cls.state)
            out["log"] = list(cls.log_lines)[-120:]
        saved = read_json_file(PLAYER_FILE, {}) or {}
        out["installed"] = {k: saved.get(k) for k in ("host", "name", "version", "updates", "at")} if saved else None
        out["ssh"] = Ssh.module is not None
        return out

    @classmethod
    def set(cls, **kw):
        with cls.lock:
            cls.state.update(kw)

    @classmethod
    def reset(cls):
        with cls.lock:
            if cls.client:
                try:
                    cls.client.close()
                except Exception:            # noqa: BLE001
                    pass
            cls.client, cls.password = None, None
            cls.state = {"phase": "idle"}
            cls.log_lines.clear()

    @classmethod
    def busy(cls):
        return cls.state.get("phase") in ("scanning", "connecting", "probing", "installing", "updating")

    # -- 1. look for it
    @classmethod
    def scan(cls):
        if cls.busy():
            return cls.view()
        cls.set(phase="scanning", error=None, devices=[], nas=[])

        def work():
            prefixes = lan_prefixes()
            ips = ["%s.%d" % (p, i) for p in prefixes for i in range(1, 255)]
            skip = set()
            for h in (SETTINGS["oppo_host"],):
                try:
                    skip.add(socket.gethostbyname(h))
                except OSError:
                    pass
            found = []
            with concurrent.futures.ThreadPoolExecutor(64) as pool:
                for r in pool.map(scan_host, ips):
                    if r and r["ip"] not in skip:
                        found.append(r)

            def score(d):
                n = (d["name"] or "").lower()
                return (("raspberry" in n or n.startswith("pi") or "oppo" in n) * 4 + (d["system"] in ("Debian", "Raspberry Pi OS")) * 2
                        - (d["nfs"] or d["smb"]) * 3)
            devices = sorted((d for d in found if d["ssh"]), key=lambda d: (-score(d), d["ip"]))
            for d in devices:
                d["likely"] = score(d) >= 4      # named like a Raspberry Pi (raspberrypi, oppo-pi…)
            nas = [d for d in found if d["nfs"] or d["smb"]]
            cls.set(phase="scanned", devices=devices, nas=nas, prefixes=prefixes)
            log("USB player assistant: %d computer(s) with SSH, %d NAS on %s" % (len(devices), len(nas), ", ".join(prefixes) or "-"))
        threading.Thread(target=work, daemon=True).start()
        return cls.view()

    # -- 2. log in and check
    @classmethod
    def connect(cls, host, user, password):
        if cls.busy():
            return cls.view()
        with cls.lock:
            if cls.client:
                try:
                    cls.client.close()
                except Exception:            # noqa: BLE001
                    pass
            cls.client, cls.password = None, None
        cls.set(phase="connecting", error=None, host=host, user=user, checks=[], shares=[])

        def work():
            try:
                client = Ssh.connect(host, user, password)
            except RuntimeError as ex:
                return cls.set(phase="failed", error=str(ex), at="connect")
            with cls.lock:
                cls.client, cls.password = client, password
            script = r"""
. /etc/os-release 2>/dev/null; echo "os=$PRETTY_NAME"; echo "codename=$VERSION_CODENAME"
echo "arch=$(dpkg --print-architecture 2>/dev/null)"; echo "model=$(tr -d '\0' </proc/device-tree/model 2>/dev/null)"
echo "hostname=$(hostname)"; echo "ip=$(hostname -I 2>/dev/null | awk '{print $1}')"
echo "dac=$(sed -n 's/^ *[0-9]* \[O71 *\]: *//p' /proc/asound/cards | head -1)"
echo "installed=$(cat /etc/oppo-usb-music/version 2>/dev/null)"
"""
            code, lines = Ssh.run(client, script, as_root=False)
            info = dict(line.split("=", 1) for line in lines if "=" in line)
            scode, _ = Ssh.run(client, "true", sudo_password=password)
            checks = []
            ok64 = info.get("arch") in ("arm64", "amd64")
            new = info.get("codename") not in ("buster", "bullseye", "bookworm", "")
            checks.append({"id": "system", "ok": ok64 and new, "model": info.get("model") or info.get("hostname") or host,
                           "os": info.get("os", ""), "arch": info.get("arch", ""),
                           "why": None if ok64 and new else ("not_64bit" if not ok64 else "too_old")})
            checks.append({"id": "dac", "ok": bool(info.get("dac")), "name": info.get("dac", ""), "warn": not info.get("dac")})
            checks.append({"id": "admin", "ok": scode == 0, "why": None if scode == 0 else "no_sudo"})
            blocking = not (ok64 and new) or scode != 0
            cls.set(phase="failed" if blocking else "connected", checks=checks, error="checks" if blocking else None,
                    at="checks" if blocking else None, player_ip=info.get("ip") or host, hostname=info.get("hostname", ""),
                    model=info.get("model", ""), previous=info.get("installed") or None)
            if not blocking:
                cls.probe()
        threading.Thread(target=work, daemon=True).start()
        return cls.view()

    # -- 3. the music share: the player lists the NAS's exports and opens them
    @classmethod
    def expected_libraries(cls):
        return LIBRARIES or music_folders()

    @staticmethod
    def music_fs():
        """The filesystem under MUSIC_ROOT, as this server sees it (/proc/self/mountinfo): e.g. "fuseblk" (NTFS through
        ntfs-3g), "fuse.shfs" (Unraid's user shares), "ext4"; None if unknown."""
        best, fs = "", None
        try:
            with open("/proc/self/mountinfo", encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if "-" not in parts:
                        continue
                    mnt = parts[4].replace("\\040", " ")
                    if (MUSIC_ROOT == mnt or MUSIC_ROOT.startswith(mnt.rstrip("/") + "/")) and len(mnt) >= len(best):
                        best, fs = mnt, parts[parts.index("-") + 1]
        except OSError:
            pass
        return fs

    @classmethod
    def probe(cls, manual=None, smb_user="", smb_password=""):
        """manual: a share given by hand (nfs://… or smb://…); else every export of the NAS seen by the scan."""
        with cls.lock:
            client, password = cls.client, cls.password
            nas = [d["ip"] for d in cls.state.get("nas") or [] if d.get("nfs")]
            smb_hosts = [d["ip"] for d in cls.state.get("nas") or [] if d.get("smb")]
        # this server's own host often shares the music: it comes first (a NAS with many shares must not crowd it out)
        own = [h for h in (str(x or "").split(":")[0] for x in (SETTINGS["nfs_server"], APP_ADDRESS)) if h]
        nas = own + [h for h in nas if h not in own]
        smb_hosts = own + [h for h in smb_hosts if h not in own]
        # music on a FUSE filesystem (NTFS through ntfs-3g, Unraid's user shares): NFS loses its files now and then
        # ("fileid changed", stale handles); SMB goes by names and holds: it comes first then
        fs = cls.music_fs()
        prefer = "smb" if fs and fs.startswith("fuse") else "nfs"
        if not client:
            return cls.set(phase="failed", error="not_connected", at="probe")
        cls.set(phase="probing", error=None)
        expected = cls.expected_libraries()

        def work():
            if manual:
                targets = [manual]
            else:
                targets = []
                code, lines = Ssh.run(client, r"""
command -v showmount >/dev/null && command -v mount.nfs >/dev/null && command -v smbclient >/dev/null || {
  export DEBIAN_FRONTEND=noninteractive; apt-get update -qq >/dev/null 2>&1
  apt-get install -y -qq --no-install-recommends nfs-common cifs-utils smbclient >/dev/null 2>&1; }
for h in %s; do showmount -e --no-headers "$h" 2>/dev/null | awk -v h="$h" '{print "@@export " h " " $1}'; done
for h in %s; do smbclient -L "//$h" -N -g 2>/dev/null | awk -F'|' -v h="$h" '$1=="Disk" && $2 !~ /[$]$/ {print "@@smb " h " " $2}'; done
""" % (" ".join(shlex.quote(h) for h in nas), " ".join(shlex.quote(h) for h in smb_hosts)), sudo_password=password, timeout=600)
                targets = ["nfs://%s%s" % tuple(line.split(" ", 2)[1:3]) for line in lines if line.startswith("@@export ")]
                targets += ["smb://%s/%s" % tuple(line.split(" ", 2)[1:3]) for line in lines if line.startswith("@@smb ")]

                def rank(u):              # this server's host, then the preferred protocol, then a name that says music
                    host = u.split("://", 1)[1].split("/", 1)[0]
                    return (host not in own, not u.startswith(prefer + "://"),
                            not re.search(r"mus|audio|\bson\b|flac|sacd|hifi", u.split("://", 1)[1].split("/", 1)[-1], re.I))
                targets.sort(key=rank)
            shares = []
            for url in targets[:24]:
                if expected and any(not x["missing"] and x["opened"] for x in shares):
                    break                 # a share with all the libraries: enough
                kind, rest = url.split("://", 1)
                host, _, path = rest.partition("/")
                opts = "ro,soft,timeo=50,retrans=1" if kind == "nfs" else "ro,iocharset=utf8,noserverino," + (
                    "guest" if not smb_user else "username=%s,password=%s" % (smb_user, smb_password))
                src = "%s:/%s" % (host, path) if kind == "nfs" else "//%s/%s" % (host, path)
                code, lines = Ssh.run(client, """
d=$(mktemp -d /tmp/oum-probe.XXXX)
if mount -t %s -o %s %s "$d" 2>/dev/null; then ls -1 "$d" | head -300 | sed 's/^/@@entry /'; umount "$d"; else echo "@@nomount"; fi
rmdir "$d"
""" % ("nfs" if kind == "nfs" else "cifs", shlex.quote(opts), shlex.quote(src)), sudo_password=password, timeout=120)
                entries = [line[8:] for line in lines if line.startswith("@@entry ")]
                found = [x for x in expected if x in entries]
                shares.append({"url": url, "opened": "@@nomount" not in lines, "found": found,
                               "missing": [x for x in expected if x not in entries], "entries": entries[:12]})
            shares.sort(key=lambda s: (-len(s["found"]), not s["opened"], not s["url"].startswith(prefer + "://"), s["url"]))
            cls.set(phase="ready", shares=shares, expected=expected, manual=bool(manual), music_fs=fs, prefer=prefer)
        threading.Thread(target=work, daemon=True).start()

    # -- 4. install
    @classmethod
    def install(cls, opts):
        with cls.lock:
            client, password, host = cls.client, cls.password, cls.state.get("player_ip") or cls.state.get("host")
        if not client:
            return cls.set(phase="failed", error="not_connected", at="install")
        if not PLAYER_DIR:
            return cls.set(phase="failed", error="no_player_files", at="install")
        steps = ["check", "packages", "share", "mpd", "agent"] + (["dsp"] if opts.get("dsp", True) else []) + \
                [x for x in PLAYER_RENDERERS if opts.get(x)] + ["start", "done"]
        cls.log_lines.clear()
        cls.set(phase="installing", error=None, steps=steps, step=None, done_steps=[], started=time.time(), step_times={})
        threading.Thread(target=cls._install, args=(client, password, host, opts, False), daemon=True).start()

    @classmethod
    def _on_line(cls, line):
        if line.startswith("@@step "):
            sid = line[7:].strip()
            with cls.lock:
                st = cls.state
                if st.get("step"):
                    st.setdefault("done_steps", []).append(st["step"])
                    st.setdefault("step_times", {})[st["step"]] = round(time.time() - st.get("step_start", time.time()))
                st["step"], st["step_start"] = sid, time.time()
        elif line.startswith("@@failed "):
            cls.set(fail_message=line[9:])
        elif line.startswith("@@done "):
            parts = line.split()
            cls.set(result_ok=len(parts) > 1 and parts[1] == "1", result_ip=parts[2] if len(parts) > 2 else None)
        elif line.strip():
            cls.log_lines.append(line)

    @classmethod
    def _install(cls, client, password, host, opts, update):
        """Sends the bundle, runs install.sh (as root), keeps the app's key if asked, then saves the player's address."""
        try:
            bundle = opts.get("bundle") or player_bundle()
            sftp = client.open_sftp()
            remote = "/tmp/oppo-usb-music-player.tgz"
            with sftp.file(remote, "wb") as f:
                f.write(bundle)
            secret = ""
            if opts.get("smb_password"):
                with sftp.file("/tmp/oppo-usb-music-smb.pass", "wb") as f:
                    f.write(opts["smb_password"].encode())
                sftp.chmod("/tmp/oppo-usb-music-smb.pass", 0o600)
                secret = 'SMB_PASS="$(cat /tmp/oppo-usb-music-smb.pass)"; rm -f /tmp/oppo-usb-music-smb.pass; export SMB_PASS; '
            sftp.close()
            changes = opts.get("changes") or {}
            args = ["--reuse"] + (["--name", str(changes["name"])] if changes.get("name") else []) + \
                ["--%s%s" % ("" if changes[x] else "no-", x) for x in PLAYER_RENDERERS if x in changes] if update else [
                "--server", opts["server"], "--music", opts["music"], "--name", opts.get("name") or "OPPO UDP-205"]
            if not update:
                if opts.get("smb_user"):
                    args += ["--smb-user", opts["smb_user"]]
                args += ["--" + x for x in PLAYER_RENDERERS if opts.get(x)]
                if not opts.get("dsp", True):
                    args.append("--no-dsp")
            script = (secret + "set -e; D=/usr/local/src/oppo-usb-music; rm -rf \"$D\"; mkdir -p \"$D\"; "
                      "tar -xzf %s -C \"$D\"; rm -f %s; cd \"$D/player\"; %sOUM_STEPS=1 bash install.sh %s --yes"
                      % (remote, remote, ("MPD_PKG_URL=%s " % shlex.quote(ENV("MPD_PKG_URL"))) if ENV("MPD_PKG_URL") else "",
                         " ".join(shlex.quote(a) for a in args)))
            code, tail = Ssh.run(client, script, sudo_password=password, on_line=cls._on_line, timeout=7200)
            if code != 0:
                return cls.set(phase="failed", error="install_failed", at="install",
                               message=cls.state.get("fail_message") or (tail[-1] if tail else ""))
            saved = read_json_file(PLAYER_FILE, {}) or {}
            ip = cls.state.get("result_ip") or host
            saved.update({"host": ip, "name": opts.get("name") or saved.get("name") or "OPPO UDP-205",
                          "version": (opts.get("version") or VERSION), "at": int(time.time())})
            if update and changes:
                saved["options"] = dict(saved.get("options") or {}, **changes)
                if changes.get("name"):
                    saved["name"] = changes["name"]
            if not update:
                saved.update({"user": cls.state.get("user"), "updates": False,
                              "options": {k: opts.get(k) for k in ("music", "name") + PLAYER_RENDERERS + ("dsp",)}})
                if opts.get("updates"):
                    try:
                        pub = Ssh.app_key()
                        code, _ = Ssh.run(client, "install -d -m 700 /root/.ssh; touch /root/.ssh/authorized_keys; "
                                                  "chmod 600 /root/.ssh/authorized_keys; grep -qxF %s /root/.ssh/authorized_keys "
                                                  "|| echo %s >>/root/.ssh/authorized_keys" % (shlex.quote(pub), shlex.quote(pub)),
                                          sudo_password=password)
                        Ssh.keep_host_key(client, ip)
                        test = Ssh.connect(ip, "root", key=True)
                        test.close()
                        saved["updates"] = code == 0
                    except Exception as ex:  # noqa: BLE001 - updates will ask for the password
                        log("USB player: the app's key could not be used:", repr(ex))
            write_json_file(PLAYER_FILE, saved, 0o600)
            with cls.lock:
                st = cls.state
                if st.get("step"):
                    st.setdefault("done_steps", []).append(st["step"])
                    st.setdefault("step_times", {})[st["step"]] = round(time.time() - st.get("step_start", time.time()))
                st.update(phase="done", step=None, host=ip, ok=bool(st.get("result_ok", True)), finished=time.time())
                write_json_file(SETUP_FILE, {k: v for k, v in st.items() if k not in ("devices", "nas", "shares")})
            log("USB player %s at %s (%s)" % ("updated" if update else "installed", ip, saved.get("version")))
            if update and PI:                     # MPD restarted: an indexing it was in goes on
                threading.Thread(target=PI.resume_indexing, kwargs={"wait": 180}, daemon=True).start()
            if not update and SETTINGS["pi_host"] != ip:
                save_setting("pi_host", ip)       # restarts with the new player
        except Exception as ex:              # noqa: BLE001
            log("USB player install:", repr(ex))
            cls.set(phase="failed", error="install_failed", at="install", message=str(ex)[:200])
        finally:
            try:
                client.close()
            except Exception:                # noqa: BLE001
                pass
            with cls.lock:
                cls.password = None
                if cls.client:
                    try:
                        cls.client.close()
                    except Exception:        # noqa: BLE001
                        pass
                cls.client = None

    # -- updates of an installed player
    @classmethod
    def update_player(cls, bundle=None, version=None, password=None, wait=False, changes=None):
        """changes: {airplay, spotify, upnp, roon: bool, name: str} (Settings › USB player): the same install again with
        them (a renderer switched off is stopped, its package left)."""
        saved = read_json_file(PLAYER_FILE, {}) or {}
        if not saved.get("host"):
            raise RuntimeError("no_player")
        if cls.busy():
            raise RuntimeError("busy")
        if saved.get("updates"):
            client = Ssh.connect(saved["host"], "root", key=True)
        elif password and saved.get("user"):
            client = Ssh.connect(saved["host"], saved["user"], password)
        else:
            raise RuntimeError("password_needed")
        o = dict(saved.get("options") or {}, **(changes or {}))
        steps = ["check", "packages", "share", "mpd", "agent"] + (["dsp"] if o.get("dsp", True) is not False else []) + \
                [x for x in PLAYER_RENDERERS if o.get(x)] + ["start", "done"]
        cls.log_lines.clear()
        cls.set(phase="updating", error=None, steps=steps, step=None, done_steps=[], started=time.time(), step_times={},
                host=saved["host"])
        opts = {"bundle": bundle, "version": version, "changes": changes or {}}
        if wait:
            cls._install(client, password, saved["host"], opts, True)
            if cls.state.get("phase") != "done":
                raise RuntimeError(cls.state.get("error") or "install_failed")
        else:
            threading.Thread(target=cls._install, args=(client, password, saved["host"], opts, True), daemon=True).start()

    @classmethod
    def load(cls):
        """After the restart that follows an install: its outcome, for the page."""
        st = read_json_file(SETUP_FILE, None)
        if st and time.time() - (st.get("finished") or 0) < 3600:
            cls.state = st


def pi_hello(body, client_ip):
    """POST /api/pi/hello from the player's agent at start: a player installed by hand shows up by itself."""
    ip = str(body.get("ip") or client_ip or "")
    version = str(body.get("version") or "")[:40] or None
    saved = read_json_file(PLAYER_FILE, {}) or {}
    if version and saved.get("host") == ip and saved.get("version") != version:
        saved["version"] = version
        write_json_file(PLAYER_FILE, saved, 0o600)
    Updates.player_seen = {"ip": ip, "version": version, "at": int(time.time())}
    try:
        write_json_file(os.path.join(DATA_DIR, "player-seen.json"), Updates.player_seen)
    except OSError:
        pass
    if not SETTINGS["pi_host"] and re.match(r"^\d+\.\d+\.\d+\.\d+$", ip) and not ip.startswith("172.17."):
        log("USB player found by itself at", ip)
        save_setting("pi_host", ip)
        return {"ok": True, "registered": True}
    return {"ok": True}


class Updates:
    """New versions on GitHub (the latest release of UPDATE_REPO): checked once a day, shown in the settings and on the
    home page. Updating the app replaces its files from the release's source archive (the previous ones are kept in
    DATA_DIR/app-previous) and restarts it; the USB player is updated over SSH with the release's player files."""
    lock = threading.Lock()
    state = {}
    job = {"phase": "idle"}
    player_seen = None
    STATE_FILE = os.path.join(DATA_DIR, "updates.json")

    @classmethod
    def managed_by_git(cls):
        return os.path.isdir(os.path.join(os.path.dirname(HERE), ".git")) or os.path.isdir(os.path.join(HERE, ".git"))

    @classmethod
    def check(cls):
        try:
            req = urllib.request.Request(UPDATE_URL, headers={"Accept": "application/vnd.github+json",
                                                              "User-Agent": "OPPO-USB-Music/" + VERSION})
            with urllib.request.urlopen(req, timeout=20) as r:
                rel = json.load(r)
            tag = str(rel.get("tag_name") or "")
            asset = next((a for a in rel.get("assets") or [] if str(a.get("name", "")).lower().endswith(".apk")), {})
            apk = asset.get("browser_download_url")
            # the Android app's own version, from its file (oppo-usb-music-1.0.0-beta.apk): a release of the server
            # alone carries the latest app, which a phone that has it does not need again
            m = re.search(r"-(\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z.]+)?)\.apk$", str(asset.get("name") or ""))
            state = {"latest": tag.lstrip("v"), "notes": str(rel.get("body") or "")[:6000], "url": rel.get("html_url"),
                     "published": rel.get("published_at"), "tarball": rel.get("tarball_url"), "apk": apk,
                     "apk_version": m.group(1) if m else None,
                     "checked": int(time.time()), "error": None}
        except urllib.error.HTTPError as ex:
            state = dict(cls.state, checked=int(time.time()), error="not_found" if ex.code == 404 else "http_%d" % ex.code)
        except Exception as ex:              # noqa: BLE001
            state = dict(cls.state, checked=int(time.time()), error="unreachable")
            log("updates: GitHub not reached:", repr(ex))
        with cls.lock:
            cls.state = state
        try:
            write_json_file(cls.STATE_FILE, state)
        except OSError:
            pass
        return state

    @classmethod
    def loop(cls):
        cls.state = read_json_file(cls.STATE_FILE, {}) or {}
        cls.player_seen = cls.player_seen or read_json_file(os.path.join(DATA_DIR, "player-seen.json"), None)
        time.sleep(90)
        while True:
            last = cls.state.get("checked") or 0
            if time.time() - last > 24 * 3600:
                cls.check()
            OppoPatch.ensure()                         # the player patch of the latest firmware release
            time.sleep(3600)

    @classmethod
    def available(cls):
        latest = version_key(cls.state.get("latest"))
        return bool(latest and version_key(VERSION) and latest > version_key(VERSION))

    @classmethod
    def player_version(cls):
        saved = read_json_file(PLAYER_FILE, {}) or {}
        version = saved.get("version")
        seen = cls.player_seen
        if seen and seen.get("version") and (not saved.get("host") or seen.get("ip") == saved.get("host")):
            version = seen["version"]
        return version

    @classmethod
    def view(cls):
        saved = read_json_file(PLAYER_FILE, {}) or {}
        pv = cls.player_version()
        latest = cls.state.get("latest")
        player_behind = bool(pv and latest and version_key(pv) and version_key(latest) and version_key(latest) > version_key(pv))
        return {"current": VERSION, "latest": latest, "available": cls.available(), "notes": cls.state.get("notes", ""),
                "url": cls.state.get("url"), "published": cls.state.get("published"), "checked": cls.state.get("checked"),
                "error": cls.state.get("error"), "apk": cls.state.get("apk"),
                "apk_version": cls.state.get("apk_version"), "git": cls.managed_by_git(),
                "player": {"version": pv, "host": saved.get("host") or SETTINGS["pi_host"] or None,
                           "installed_by_app": bool(saved.get("host")), "key": bool(saved.get("updates")),
                           "behind": player_behind,
                           "options": {k: (saved.get("options") or {}).get(k) for k in PLAYER_RENDERERS} | {
                               "name": saved.get("name") or (saved.get("options") or {}).get("name") or "OPPO UDP-205"}},
                "job": dict(cls.job), "setup": {k: PlayerSetup.state.get(k) for k in ("phase", "step", "steps", "done_steps", "error")},
                "oppo_patch": dict(OppoPatch.view(), oppo=bool(OPPO_HOST))}

    @classmethod
    def apply(cls, what, password=None):
        """what: 'app', 'player' or 'all' (the player first, with the new release's files, then the app)."""
        if cls.job.get("phase") == "running":
            raise RuntimeError("busy")
        if playing_now():
            raise RuntimeError("playing")
        if what in ("app", "all") and cls.managed_by_git():
            raise RuntimeError("git")
        if not cls.available() and what != "player":
            raise RuntimeError("up_to_date")
        cls.job = {"phase": "running", "what": what, "stage": "download", "started": int(time.time())}

        def work():
            try:
                new_server = new_player = None
                version = cls.state.get("latest") or VERSION
                if cls.state.get("tarball") and (what != "player" or cls.available()):
                    root = os.path.join(DATA_DIR, "update", re.sub(r"[^0-9A-Za-z.-]", "_", version))
                    shutil.rmtree(root, ignore_errors=True)
                    os.makedirs(root)
                    req = urllib.request.Request(cls.state["tarball"], headers={"User-Agent": "OPPO-USB-Music/" + VERSION})
                    with urllib.request.urlopen(req, timeout=120) as r:
                        data = r.read()
                    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
                        tar.extractall(root, filter="data")
                    top = next(os.path.join(root, d) for d in os.listdir(root) if os.path.isdir(os.path.join(root, d)))
                    new_server, new_player = os.path.join(top, "server"), os.path.join(top, "player")
                    if not os.path.isfile(os.path.join(new_server, "server.py")):
                        raise RuntimeError("bad_archive")
                if what in ("player", "all") and (read_json_file(PLAYER_FILE, {}) or {}).get("host"):
                    cls.job["stage"] = "player"
                    bundle = player_bundle(new_player, version) if new_player and os.path.isdir(new_player) else None
                    PlayerSetup.update_player(bundle=bundle, version=version if bundle else VERSION, password=password, wait=True)
                if what in ("app", "all") and new_server:
                    # into DATA_DIR/app (the app folder of the container is often read only): at start the newest of
                    # the two copies runs (run_newest_copy); removing DATA_DIR/app goes back to the container's
                    cls.job["stage"] = "app"
                    target, previous = os.path.join(DATA_DIR, "app"), os.path.join(DATA_DIR, "app-previous")
                    staging = target + ".new"
                    shutil.rmtree(staging, ignore_errors=True)
                    shutil.copytree(new_server, staging, ignore=shutil.ignore_patterns("__pycache__"))
                    if os.path.isdir(new_player):
                        shutil.copytree(new_player, os.path.join(staging, "player"), ignore=shutil.ignore_patterns("__pycache__"))
                    shutil.rmtree(previous, ignore_errors=True)
                    if os.path.isdir(target):
                        os.replace(target, previous)
                    os.replace(staging, target)
                    cls.job = {"phase": "restarting", "what": what, "version": version}
                    log("updated to %s: restarting" % version)
                    time.sleep(1.0)
                    os.execv(sys.executable, [sys.executable, os.path.join(target, "server.py")])
                cls.job = {"phase": "done", "what": what, "version": version}
            except Exception as ex:          # noqa: BLE001
                log("update failed:", repr(ex))
                cls.job = {"phase": "failed", "what": what, "error": str(ex)[:200]}
        threading.Thread(target=work, daemon=True).start()
        return cls.view()



# ------------------------------------------------------------------------------------------ the OPPO's player patch

DAC_REPO = ENV("DAC_REPO", "run51/oppo-udp205-usb-dac-7.1").strip()


class OppoPatch:
    """The OPPO's player patch (channels 3-8 on the USB DAC input, vidinfo), taken from the latest release of the USB
    DAC firmware (its zip's "2-Player-patch (USB stick)/AutoScript"), or from OPPO_PATCH_DIR (an AutoScript folder, to
    try a version before its release). Served to the patch's own update at the player's start (GET
    /api/oppo-patch/manifest, /api/oppo-patch/bundle.tar.gz) and as a ready USB stick (/api/oppo-patch/stick.zip) that
    holds this server's address, so that the patch installed with it updates itself from here."""
    DIR = os.path.join(DATA_DIR, "oppo-patch")
    lock = threading.Lock()
    EXEC = ("install.sh", "mchfix.sh", "dac71.sh", "update.sh", "bdpprog", "vidinfo")

    @classmethod
    def meta(cls):
        return read_json_file(os.path.join(cls.DIR, "meta.json"), None)

    @classmethod
    def files(cls):
        """{path under AutoScript/: bytes} of the patch served now."""
        local = ENV("OPPO_PATCH_DIR", "").strip()
        root = local if local and os.path.isfile(os.path.join(local, "install.sh")) else os.path.join(cls.DIR, "AutoScript")
        out = {}
        for base, _, names in os.walk(root):
            for n in names:
                p = os.path.join(base, n)
                with open(p, "rb") as f:
                    out[os.path.relpath(p, root).replace(os.sep, "/")] = f.read()
        return out

    @classmethod
    def build(cls, files, source):
        """bundle.tar.gz (AutoScript/…) and meta.json from the patch's files."""
        m = re.search(rb"^VERSION=([0-9][0-9.]*)\s*$", files.get("install.sh", b""), re.M)
        if not m:
            raise RuntimeError("not_a_player_patch")
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for name in sorted(files):
                data = files[name]
                ti = tarfile.TarInfo("AutoScript/" + name)
                ti.size, ti.mtime = len(data), int(time.time())
                ti.mode = 0o755 if os.path.basename(name) in cls.EXEC else 0o644
                tar.addfile(ti, io.BytesIO(data))
        bundle = buf.getvalue()
        os.makedirs(cls.DIR, exist_ok=True)
        with open(os.path.join(cls.DIR, "bundle.tar.gz.tmp"), "wb") as f:
            f.write(bundle)
        os.replace(os.path.join(cls.DIR, "bundle.tar.gz.tmp"), os.path.join(cls.DIR, "bundle.tar.gz"))
        meta = {"version": m.group(1).decode(), "md5": hashlib.md5(bundle).hexdigest(), "source": source,
                "checked": int(time.time())}
        write_json_file(os.path.join(cls.DIR, "meta.json"), meta)
        return meta

    @classmethod
    def refresh(cls):
        """From OPPO_PATCH_DIR, else from the latest firmware release (its zip, once a day at most)."""
        with cls.lock:
            local = ENV("OPPO_PATCH_DIR", "").strip()
            try:
                if local and os.path.isfile(os.path.join(local, "install.sh")):
                    return cls.build(cls.files(), "local:" + local)
                req = urllib.request.Request("https://api.github.com/repos/%s/releases/latest" % DAC_REPO,
                                             headers={"Accept": "application/vnd.github+json", "User-Agent": "OPPO-USB-Music/" + VERSION})
                with urllib.request.urlopen(req, timeout=20) as r:
                    rel = json.load(r)
                asset = next(a for a in rel.get("assets") or [] if str(a.get("name", "")).endswith(".zip"))
                url = asset["browser_download_url"]
                stamp = "%s %s" % (asset.get("updated_at"), asset.get("size"))   # a release's zip is rebuilt in place
                old = cls.meta() or {}
                if old.get("source") == url and old.get("stamp") == stamp and os.path.isfile(os.path.join(cls.DIR, "bundle.tar.gz")):
                    old["checked"] = int(time.time())
                    write_json_file(os.path.join(cls.DIR, "meta.json"), old)
                    return old
                req = urllib.request.Request(url, headers={"User-Agent": "OPPO-USB-Music/" + VERSION})
                with urllib.request.urlopen(req, timeout=120) as r:
                    data = r.read()
                files = {}
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    for n in z.namelist():
                        k = n.split("/AutoScript/", 1)
                        if len(k) == 2 and k[1] and not n.endswith("/") and ".." not in k[1].split("/"):
                            files[k[1]] = z.read(n)
                staging = os.path.join(cls.DIR, "AutoScript.new")
                shutil.rmtree(staging, ignore_errors=True)
                for name, content in files.items():
                    p = os.path.join(staging, *name.split("/"))
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    with open(p, "wb") as f:
                        f.write(content)
                meta = cls.build(files, url)
                meta["stamp"] = stamp
                write_json_file(os.path.join(cls.DIR, "meta.json"), meta)
                shutil.rmtree(os.path.join(cls.DIR, "AutoScript"), ignore_errors=True)
                os.replace(staging, os.path.join(cls.DIR, "AutoScript"))
                log("player patch %s from %s" % (meta["version"], url))
                return meta
            except Exception as ex:          # noqa: BLE001 - kept as it was
                log("player patch: not refreshed:", repr(ex))
                return cls.meta()

    @classmethod
    def record(cls, query, client_ip, event):
        """What the patch says of itself (its update.sh, at the player's start): version, channels 3-8, and how an
        update went. Shown in Settings > Updates and Installation."""
        q = urllib.parse.parse_qs(query)
        val = lambda k: re.sub(r"[^\w .:()+\-/,]", "", (q.get(k) or [""])[0])[:200]
        rep = {"ip": client_ip, "version": val("have") or None, "mchfix": val("mchfix") or None, "event": event,
               "to": val("to") or None, "result": val("result") or None, "at": int(time.time())}
        if event == "updated" and rep["to"]:
            rep["version"] = rep["to"]
        old = read_json_file(os.path.join(cls.DIR, "report.json"), {}) or {}
        history = ([dict((k, old.get(k)) for k in ("version", "event", "to", "result", "at"))] if old.get("at") else []) + (old.get("history") or [])
        rep["history"] = history[:10]
        if event == "check" and old.get("event") in ("updated", "failed") and time.time() - (old.get("at") or 0) < 600:
            rep["event"], rep["to"], rep["result"] = old["event"], old.get("to"), old.get("result")   # keep the outcome a while
        write_json_file(os.path.join(cls.DIR, "report.json"), rep)
        if event != "check":
            log("player patch on the OPPO: %s %s → %s: %s" % (event, val("have"), rep["to"], rep["result"]))
        return rep

    @classmethod
    def report(cls):
        return read_json_file(os.path.join(cls.DIR, "report.json"), None)

    @classmethod
    def view(cls):
        """For the page: the patch on the OPPO (its last report) and the latest one served here."""
        meta, rep = cls.meta() or {}, cls.report()
        latest, have = meta.get("version"), (rep or {}).get("version")
        return {"latest": latest, "reported": bool(rep), "version": have, "mchfix": (rep or {}).get("mchfix"),
                "at": (rep or {}).get("at"), "event": (rep or {}).get("event"), "result": (rep or {}).get("result"),
                "behind": bool(have and latest and version_key(latest) and version_key(have) and version_key(latest) > version_key(have))}

    @classmethod
    def ensure(cls):
        m = cls.meta()
        if not m or time.time() - (m.get("checked") or 0) > 24 * 3600 or ENV("OPPO_PATCH_DIR", "").strip():
            return cls.refresh()
        return m

    MENU_CONF = b"app=music\n"     # the player patch's Setup menu: installed by OPPO USB Music (its name and rows)

    @classmethod
    def stick_zip(cls, server_url):
        """The USB stick's files (AutoScript/… at its root), with server.conf: this server, for the patch's updates."""
        cls.ensure()
        files = cls.files()
        if not files:
            raise RuntimeError("no_player_patch")
        files["oppo-dac71/server.conf"] = ("# OPPO USB Music: the player patch asks it for its updates at every start\n"
                                           "SERVER=%s\n" % server_url).encode()
        files["oppo-dac71/menu.conf"] = cls.MENU_CONF
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name in sorted(files):
                z.writestr("AutoScript/" + name, files[name])
            z.writestr("README.txt", "OPPO UDP-205 USB DAC 7.1 player patch, prepared by OPPO USB Music.\r\n\r\n"
                       "1. Copy the folder AutoScript to the root of a FAT32 USB stick.\r\n"
                       "2. Player off, plug the stick into the rear USB port.\r\n"
                       "3. Unplug the player from the mains, plug it back in, switch it on, wait a minute.\r\n"
                       "4. oppo-dac71-result.txt on the stick says INSTALLED. Remove the stick.\r\n\r\n"
                       "The patch then updates itself from %s at every start.\r\n" % server_url)
        return buf.getvalue()


class OppoSession:
    """SSH to a jailbroken OPPO as root (dropbear of jb_overlay or SuperSub): the password given, else none (ROOT_PWD
    empty, SuperSub) and then jb_overlay's default one. Its dropbear has no SFTP: files go through `cat`.
    get_transport() lets Ssh.run use it. default_password: the default one let it in (worth changing)."""
    DEFAULT_PASSWORD = "oppo"

    def __init__(self, ip, password=None):
        self.default_password = False
        pk = Ssh.lib()
        try:
            sock = socket.create_connection((ip, 22), timeout=10)
        except OSError:
            raise RuntimeError("no_ssh")
        t = pk.Transport(sock)
        try:
            t.start_client(timeout=15)
            if password:
                t.auth_password("root", password)
            else:
                for attempt in ("none", "", self.DEFAULT_PASSWORD):
                    try:
                        if attempt == "none":
                            t.auth_none("root")
                        else:
                            t.auth_password("root", attempt)
                    except (pk.BadAuthenticationType, pk.AuthenticationException):
                        continue
                    if t.is_authenticated():
                        self.default_password = attempt == self.DEFAULT_PASSWORD
                        break
        except pk.AuthenticationException:
            t.close()
            raise RuntimeError("oppo_auth")
        except (pk.SSHException, OSError, EOFError) as ex:
            t.close()
            log("OPPO: SSH to %s: %r" % (ip, ex))
            raise RuntimeError("no_ssh")
        if not t.is_authenticated():
            t.close()
            raise RuntimeError("oppo_auth")
        self.t = t

    def get_transport(self):
        return self.t

    def put(self, path, data):
        chan = self.t.open_session()
        chan.settimeout(120)
        chan.exec_command("cat > %s" % shlex.quote(path))
        chan.sendall(data)
        chan.shutdown_write()
        if chan.recv_exit_status() != 0:
            raise RuntimeError("upload_failed")

    def close(self):
        self.t.close()


class PatchInstall:
    """Settings / assistant: installs (or installs again) the OPPO's player patch over SSH, with this server's address
    for its automatic updates: the same installer as the USB stick, run from /tmp."""
    lock = threading.Lock()
    state = {"phase": "idle"}

    @classmethod
    def view(cls):
        with cls.lock:
            return dict(cls.state)

    @classmethod
    def start(cls, ip, password, server_url):
        with cls.lock:
            if cls.state.get("phase") == "running":
                return dict(cls.state)
            cls.state = {"phase": "running", "ip": ip, "log": [], "started": int(time.time())}

        def add(line):
            with cls.lock:
                cls.state.setdefault("log", []).append(ANSI_RE.sub("", line)[:300])

        def work():
            s = None
            try:
                meta = OppoPatch.ensure()
                bundle_path = os.path.join(OppoPatch.DIR, "bundle.tar.gz")
                if not meta or not os.path.isfile(bundle_path):
                    raise RuntimeError("no_player_patch")
                add("player patch %s, to %s" % (meta["version"], ip))
                s = OppoSession(ip, password)
                add("SSH root@%s: connected%s" % (ip, " (jb_overlay's default password)" if s.default_password else ""))
                with cls.lock:
                    cls.state["default_password"] = s.default_password
                with open(bundle_path, "rb") as f:
                    s.put("/tmp/oum-patch.tar.gz", f.read())
                add("sent: /tmp/oum-patch.tar.gz")
                conf = "# OPPO USB Music: the player patch asks it for its updates at every start\nSERVER=%s\n" % server_url
                script = ("set -e; rm -rf /tmp/oum-patch; mkdir /tmp/oum-patch; cd /tmp/oum-patch; "
                          "gunzip -c /tmp/oum-patch.tar.gz | tar -xf -; printf %s > AutoScript/oppo-dac71/server.conf; "
                          "printf 'app=music\\n' > AutoScript/oppo-dac71/menu.conf; "
                          "DAC71_SRC=/tmp/oum-patch/AutoScript DAC71_LOG=/tmp/oum-patch/install.log "
                          "DAC71_RESULT=/tmp/oum-patch/result.txt DAC71_LOCK=/tmp/oum-patch/lock sh AutoScript/install.sh || true; "
                          "cat /tmp/oum-patch/install.log; echo \"@@result $(cat /tmp/oum-patch/result.txt)\"; "
                          "cd /; rm -rf /tmp/oum-patch /tmp/oum-patch.tar.gz" % shlex.quote(conf))
                code, lines = Ssh.run(s, script, as_root=False, on_line=add, timeout=300)
                result = next((ln[9:] for ln in lines if ln.startswith("@@result ")), "")
                ok = "INSTALLED" in result
                mch = next((ln.split(":", 1)[1].strip() for ln in lines if ln.startswith("patch now:")), "")
                if ok:
                    OppoPatch.record("have=%s&mchfix=%s" % (meta["version"], "on" if mch.startswith(("on", "already on")) else mch.replace(" ", "_")),
                                     ip, "check")
                    log("player patch %s installed on the OPPO over SSH" % meta["version"])
                with cls.lock:
                    cls.state.update(phase="done" if ok else "failed", result=result, error=None if ok else "install_failed",
                                     version=meta["version"], finished=int(time.time()))
            except RuntimeError as ex:
                with cls.lock:
                    cls.state.update(phase="failed", error=str(ex), finished=int(time.time()))
                add("error: %s" % ex)
            except Exception as ex:          # noqa: BLE001
                with cls.lock:
                    cls.state.update(phase="failed", error="install_failed", finished=int(time.time()))
                add("error: %r" % ex)
            finally:
                if s:
                    s.close()
        threading.Thread(target=work, daemon=True).start()
        return cls.view()


# ------------------------------------------------------------------------------------------ the OPPO's USB DAC firmware

class DacFirmware:
    """The USB DAC firmwares the USB player can write: this project's (the latest release's .bin) and OPPO's 1.18 (in
    that release's zip, Revert-to-OPPO-0118), kept in DATA_DIR/dac-fw and served to the player's agent
    (GET /api/dac/fw/mch.bin, /api/dac/fw/oppo.bin)."""
    DIR = os.path.join(DATA_DIR, "dac-fw")
    lock = threading.Lock()

    @classmethod
    def meta(cls):
        return read_json_file(os.path.join(cls.DIR, "meta.json"), None)

    @classmethod
    def refresh(cls):
        with cls.lock:
            old = cls.meta()
            try:
                req = urllib.request.Request("https://api.github.com/repos/%s/releases/latest" % DAC_REPO,
                                             headers={"Accept": "application/vnd.github+json", "User-Agent": "OPPO-USB-Music/" + VERSION})
                with urllib.request.urlopen(req, timeout=20) as r:
                    rel = json.load(r)
                assets = rel.get("assets") or []
                binary = next(a for a in assets if str(a.get("name", "")).endswith(".bin"))
                archive = next(a for a in assets if str(a.get("name", "")).endswith(".zip"))
                stamp = "%s %s %s %s" % (binary.get("updated_at"), binary.get("size"), archive.get("updated_at"), archive.get("size"))
                if old and old.get("stamp") == stamp and all(os.path.isfile(os.path.join(cls.DIR, n)) for n in ("mch.bin", "oppo.bin")):
                    old["checked"] = int(time.time())
                    write_json_file(os.path.join(cls.DIR, "meta.json"), old)
                    return old

                def get(url):
                    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "OPPO-USB-Music/" + VERSION}), timeout=120) as r:
                        return r.read()
                mch = get(binary["browser_download_url"])
                with zipfile.ZipFile(io.BytesIO(get(archive["browser_download_url"]))) as z:
                    name = next(n for n in z.namelist() if n.endswith("Revert-to-OPPO-0118/fw_udp205_dac_build0118.bin"))
                    oppo = z.read(name)
                m = re.search(r"_(\d)(\d\d)\.bin$", binary["name"])
                os.makedirs(cls.DIR, exist_ok=True)
                for fname, data in (("mch.bin", mch), ("oppo.bin", oppo)):
                    with open(os.path.join(cls.DIR, fname + ".tmp"), "wb") as f:
                        f.write(data)
                    os.replace(os.path.join(cls.DIR, fname + ".tmp"), os.path.join(cls.DIR, fname))
                meta = {"mch": {"version": "%s.%s" % m.groups() if m else rel.get("tag_name", "").lstrip("v"),
                                "sha256": hashlib.sha256(mch).hexdigest(), "size": len(mch), "name": binary["name"]},
                        "oppo": {"version": "1.18", "sha256": hashlib.sha256(oppo).hexdigest(), "size": len(oppo),
                                 "name": "fw_udp205_dac_build0118.bin"},
                        "release": rel.get("tag_name"), "stamp": stamp, "checked": int(time.time())}
                write_json_file(os.path.join(cls.DIR, "meta.json"), meta)
                log("USB DAC firmwares: %s %s, OPPO 1.18" % (rel.get("tag_name"), meta["mch"]["version"]))
                return meta
            except Exception as ex:          # noqa: BLE001
                log("USB DAC firmwares: not refreshed:", repr(ex))
                return old

    @classmethod
    def ensure(cls):
        m = cls.meta()
        if not m or time.time() - (m.get("checked") or 0) > 24 * 3600:
            return cls.refresh()
        return m


def agent_request(path, body=None, timeout=10):
    """The USB player's agent, directly: (HTTP status, JSON); (0, None) when it does not answer. Unlike
    PiPlayer.agent_call, a 404 (an older agent) is told apart and does not mark the agent down."""
    if not PI:
        return 0, None
    try:
        req = urllib.request.Request(PI.agent + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as ex:
        return ex.code, None
    except (OSError, ValueError):
        return 0, None


class DacFlash:
    """Settings / assistant: writes the OPPO's USB DAC firmware through the USB player (its agent and oppo-dac-fw):
    the OPPO on and on its USB input, then the agent's job followed. Should the chip not come back on the bus, the OPPO
    is put in standby and switched on again over the network (what brought it back by hand)."""
    lock = threading.Lock()
    state = {"phase": "idle"}

    @classmethod
    def view(cls):
        with cls.lock:
            return dict(cls.state)

    @classmethod
    def set(cls, **kw):
        with cls.lock:
            cls.state.update(kw)

    @classmethod
    def add(cls, line):
        with cls.lock:
            cls.state.setdefault("log", []).append(str(line)[:300])

    @classmethod
    def start(cls, target):
        if not PI:
            raise RuntimeError("no_player")
        if target not in ("mch", "oppo"):
            raise RuntimeError("bad_request")
        if playing_now():
            raise RuntimeError("playing")
        with cls.lock:
            if cls.state.get("phase") == "running":
                return dict(cls.state)
            cls.state = {"phase": "running", "target": target, "step": "chain", "log": [], "started": int(time.time())}

        def chip():
            code, r = agent_request("/dac", timeout=8)
            return (r or {}).get("usb_dac") if code == 200 else None

        def present(d):                   # the agent's usb_dac: the chip's description, None when it is not seen
            return bool(d) and d.get("present", True) is not False

        def work():
            try:
                meta = DacFirmware.ensure()
                if not meta or target not in meta:
                    raise RuntimeError("no_firmware")
                fw = meta[target]
                cls.add("firmware: %s %s (%s)" % ("USB DAC 7.1" if target == "mch" else "OPPO", fw["version"], fw["name"]))
                cls.add("the OPPO on, on its USB input")
                PI.oppo_on_usb()
                code, r = agent_request("/dac/flash", {"firmware": target, "sha256": fw["sha256"]}, timeout=20)
                if code == 404:
                    raise RuntimeError("agent_too_old")
                if code != 200 or not r or r.get("error"):
                    raise RuntimeError((r or {}).get("error") or "agent_unreachable")
                seen, deadline = 0, time.time() + 420
                job = r
                while time.time() < deadline:
                    time.sleep(1.5)
                    code, got = agent_request("/dac", timeout=8)
                    if code != 200 or not got:
                        continue
                    job = got.get("job") or {}
                    lines = job.get("log") or []
                    for line in lines[seen:]:
                        cls.add(line)
                    seen = len(lines)
                    cls.set(step=job.get("step"))
                    if job.get("phase") in ("done", "failed"):
                        break
                now = job.get("usb_dac") or chip()
                if job.get("step") in ("write", "restart", "verify") and not present(now):
                    cls.add("the USB chip did not come back: the OPPO goes to standby, then on again")
                    cls.set(step="recover")
                    OPPO.remote_key("POF")
                    time.sleep(20)
                    OPPO.remote_key("PON")
                    PI.oppo_on_usb()
                    for _ in range(40):
                        now = chip()
                        if present(now):
                            break
                        time.sleep(1.5)
                    cls.add("after the restart: %s" % json.dumps(now))
                ok = present(now) and bool(now.get("multichannel") if target == "mch" else str(now.get("version", "")).startswith("1."))
                cls.set(phase="done" if ok else "failed", usb_dac=now, error=None if ok else (job.get("error") or "not_written"),
                        finished=int(time.time()), step=None)
                log("USB DAC firmware %s: %s (%s)" % (target, "written" if ok else "NOT written", json.dumps(now)))
            except RuntimeError as ex:
                cls.set(phase="failed", error=str(ex), finished=int(time.time()))
                cls.add("error: %s" % ex)
            except Exception as ex:          # noqa: BLE001
                cls.set(phase="failed", error="not_written", finished=int(time.time()))
                cls.add("error: %r" % ex)
        threading.Thread(target=work, daemon=True).start()
        return cls.view()


def dac_channel_test(channel):
    """The channel test: the chain as for playing (OPPO on its USB input, the amplifier on and on its multichannel
    input), then the agent plays a short tone on that channel."""
    if not PI:
        raise RuntimeError("no_player")
    if playing_now():
        raise RuntimeError("playing")
    PI.ensure_chain()
    if DENON and DENON.state.get("connected"):
        try:
            DENON.set_output("multich")
        except ValueError:
            pass
    code, r = agent_request("/dac/test", {"channel": channel}, timeout=20)
    if code == 404:
        raise RuntimeError("agent_too_old")
    if code != 200 or not r:
        raise RuntimeError("agent_unreachable")
    if r.get("error"):
        raise RuntimeError(r["error"] if r["error"] in ("busy", "bad_request") else "test_failed")
    return r


# ------------------------------------------------------------------------------------------ first-setup assistant

def setup_prefixes(client_host=""):
    """The /24 networks to look into: the page's own (the address it opened the server with), then the settings'."""
    out = []
    if re.match(r"^\d+\.\d+\.\d+\.\d+$", client_host or "") and not client_host.startswith(("127.", "172.17.")):
        out.append(client_host.rsplit(".", 1)[0])
    for p in lan_prefixes():
        if p not in out:
            out.append(p)
    return out[:3]


def setup_probe23(ip):
    """What answers on port 23 at ip: the OPPO's IP control (#QPW), a Denon's (PW?), a Telnet server, or nothing."""
    try:
        s = socket.create_connection((ip, 23), timeout=0.6)
    except OSError:
        return None
    with s:
        try:
            s.settimeout(1.2)
            s.sendall(b"#QPW\r")
            data = b""
            end = time.time() + 1.2
            while time.time() < end:
                try:
                    chunk = s.recv(512)
                except socket.timeout:
                    break
                if not chunk:
                    break
                data += chunk
                if data[:1] == b"\xff":
                    return {"ip": ip, "kind": "telnet"}
                if b"@QPW" in data or b"@OK" in data:
                    text = data.decode("latin-1")
                    return {"ip": ip, "kind": "oppo", "power": "on" if " ON" in text.upper() else "off"}
            s.sendall(b"PW?\r")
            end = time.time() + 1.2
            while time.time() < end:
                try:
                    chunk = s.recv(512)
                except socket.timeout:
                    break
                if not chunk:
                    break
                data += chunk
                text = data.decode("latin-1")
                if "PW" in text and ("ON" in text or "STANDBY" in text):
                    return {"ip": ip, "kind": "denon", "power": "on" if "PWON" in text else "standby"}
        except OSError:
            pass
    return {"ip": ip, "kind": "other"}


def port_open(ip, port, timeout=0.8):
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False



JB_FILES = ENV("JB_FILES", "https://github.com/run51/oppo-udp20x-files/releases/download/files-v1/").strip()
JB_REGIONS = ("USA", "EU", "RU", "AU", "EUBO", "USBO")
JB_TSS = b"CLI(CLI_exec /mnt/sda1/AutoScript/all.sh)\n"


def jb_region_of(firmware):
    """The jailbreak package for a player's firmware as #QVR gives it ("UDP20XEU-65-0131"…), or None."""
    fw = (firmware or "").upper()
    for key, test in (("EUBO", "EUBO"), ("USBO", "20XBO"), ("RU", "20XRU"), ("EU", "20XEU"), ("AU", "20XAU"), ("USA", "20X-")):
        if test in fw:
            return key
    return None


def oppo_power_on(ip):
    """#PON to a player found by the assistant (not yet the one in the settings): {ok}."""
    try:
        with socket.create_connection((ip, 23), timeout=4) as s:
            s.sendall(b"#PON\r")
            s.settimeout(4)
            return {"ok": "OK" in s.recv(128).decode("latin-1", "replace")}
    except OSError as ex:
        return {"ok": False, "error": str(ex)[:80]}


def oppo_firmware(ip):
    """The player's firmware (#QVR, answered when it is on), or None."""
    try:
        with socket.create_connection((ip, 23), timeout=4) as s:
            s.sendall(b"#QVR\r")
            s.settimeout(4)
            data = s.recv(256).decode("latin-1", "replace")
        m = re.search(r"@(?:QVR )?OK\s+(\S+)", data)
        return m.group(1) if m else None
    except OSError:
        return None


class Jailbreak:
    """A player not jailbroken yet: the community's free automatic jailbreak (AVForums, "FREE Oppo and Clones
    Jailbreak": Liwil's Auto_jb), its way back (Auto_ujb), and the player patch, on a USB stick plugged into the USB
    player and written by its agent (/stick). The files: from the release of run51/oppo-udp20x-files (its
    manifest.json says which files make each stick, with their SHA-256), kept in DATA_DIR/jailbreak/files and served
    to the agent (GET /api/jb/file/<name>); all.sh, which chains the player's backup, the jailbreak and the patch,
    comes with the player patch (the DAC release's zip). Back on the Pi, the stick is read (its logs) and the player's
    backup is sent here (POST /api/jb/backup). Without a USB player: the same stick as a zip (GET /api/jb/zip)."""
    DIR = os.path.join(DATA_DIR, "jailbreak")
    lock = threading.Lock()
    job = {"phase": "idle"}

    @classmethod
    def saved(cls):
        return read_json_file(os.path.join(cls.DIR, "state.json"), None) or {}

    @classmethod
    def save(cls, **kw):
        st = cls.saved()
        st.update(kw)
        os.makedirs(cls.DIR, exist_ok=True)
        write_json_file(os.path.join(cls.DIR, "state.json"), st)
        return st

    @classmethod
    def manifest(cls):
        path = os.path.join(cls.DIR, "manifest.json")
        if not os.path.isfile(path) or time.time() - os.path.getmtime(path) > 24 * 3600:
            try:
                req = urllib.request.Request(JB_FILES + "manifest.json", headers={"User-Agent": "OPPO-USB-Music/" + VERSION})
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = r.read()
                json.loads(data)
                os.makedirs(cls.DIR, exist_ok=True)
                with open(path + ".tmp", "wb") as f:
                    f.write(data)
                os.replace(path + ".tmp", path)
            except (OSError, ValueError) as ex:
                log("jailbreak files: manifest not refreshed:", repr(ex))
        m = read_json_file(path, None)
        if not m:
            raise RuntimeError("jb_manifest")
        return m

    @classmethod
    def table(cls, kind, region):
        """[(path on the stick, file name, size, sha256)] of a package ("jailbreak-EU", "undo-USA"…)."""
        m = cls.manifest()
        pkg = m.get("packages", {}).get("%s-%s" % (kind, region))
        if region not in JB_REGIONS or not pkg:
            raise RuntimeError("unknown_region")
        return [(path, name, m["files"][name]["size"], m["files"][name]["sha256"]) for path, name in sorted(pkg.items())]

    @classmethod
    def file_path(cls, name, size=None, digest=None):
        """A file of the release here, downloaded once and checked; None when unknown."""
        m = cls.manifest()
        f = m.get("files", {}).get(name)
        if not f or not re.match(r"^[A-Za-z0-9_.-]+$", name):
            return None
        local = os.path.join(cls.DIR, "files", name)
        if os.path.isfile(local) and os.path.getsize(local) == f["size"]:
            return local
        os.makedirs(os.path.dirname(local), exist_ok=True)
        h, done = hashlib.sha256(), 0
        req = urllib.request.Request(JB_FILES + name, headers={"User-Agent": "OPPO-USB-Music/" + VERSION})
        with urllib.request.urlopen(req, timeout=60) as r, open(local + ".part", "wb") as out:
            for chunk in iter(lambda: r.read(1 << 20), b""):
                h.update(chunk)
                out.write(chunk)
                done += len(chunk)
                if cls.job.get("phase") == "running":
                    cls.set_job(step="download " + name, progress=round(0.5 * done / max(f["size"], 1), 3))
        if done != f["size"] or h.hexdigest() != f["sha256"]:
            os.remove(local + ".part")
            raise RuntimeError("jb_file_changed:" + name)
        os.replace(local + ".part", local)
        log("jailbreak files: %s downloaded, sha256 checked" % name)
        return local

    @classmethod
    def set_job(cls, **kw):
        with cls.lock:
            cls.job.update(kw)

    @classmethod
    def add(cls, line):
        with cls.lock:
            cls.job.setdefault("log", []).append(line[:300])

    @classmethod
    def sticks(cls):
        code, r = agent_request("/stick", timeout=8)
        if code == 404:
            return {"error": "old_agent"}
        if not r:
            return {"error": "no_agent"}
        return r

    @classmethod
    def view(cls):
        with cls.lock:
            job = dict(cls.job)
        st = cls.saved()
        return {"job": job, "answer": st.get("answer"), "region": st.get("region"), "last": st.get("last"),
                "backup": st.get("backup"), "regions": list(JB_REGIONS)}

    @classmethod
    def contents(cls, kind, region, server_url):
        """(files to download onto the stick [{path, asset, sha256, size}], scripts {path: bytes}) of a stick."""
        OppoPatch.ensure()
        patch = OppoPatch.files()
        if kind == "jailbreak" and patch and "all.sh" not in patch:     # (a zip from before all.sh: read it again now)
            OppoPatch.refresh()
            patch = OppoPatch.files()
        if kind in ("jailbreak", "patch") and not patch:
            raise RuntimeError("no_player_patch")
        conf = ("# OPPO USB Music: the player patch asks it for its updates at every start\nSERVER=%s\n" % server_url).encode()
        scripts, files = {}, []
        if kind == "patch":
            scripts = {"AutoScript/" + k: v for k, v in patch.items()}
            scripts["AutoScript/oppo-dac71/server.conf"] = conf
            scripts["AutoScript/oppo-dac71/menu.conf"] = OppoPatch.MENU_CONF
            return files, scripts
        rows = cls.table(kind, region)
        for path, name, size, digest in rows:
            if kind == "jailbreak" and path == "AutoScript/AutoScript.TSS":
                continue                                   # (ours starts all.sh)
            files.append({"path": path, "asset": name, "sha256": digest, "size": size})
        if kind == "jailbreak":
            if "all.sh" not in patch:
                raise RuntimeError("jb_no_allsh")
            scripts = {"AutoScript/" + k: v for k, v in patch.items() if k != "AutoScript.TSS"}
            scripts["AutoScript/oppo-dac71/server.conf"] = conf
            scripts["AutoScript/oppo-dac71/menu.conf"] = OppoPatch.MENU_CONF
            scripts["AutoScript/AutoScript.TSS"] = JB_TSS
        return files, scripts

    @classmethod
    def start(cls, kind, dev, region, server_url):
        """The stick written on the USB player: kind "jailbreak" (backup, Auto_jb, patch), "undo" (Auto_ujb), "patch"."""
        if kind not in ("jailbreak", "undo", "patch"):
            raise RuntimeError("bad_request")
        if not PI:
            raise RuntimeError("no_player")
        with cls.lock:
            if cls.job.get("phase") == "running":
                return dict(cls.job)
            cls.job = {"phase": "running", "kind": kind, "dev": dev, "region": region, "log": [], "progress": 0,
                       "step": "prepare", "started": int(time.time())}

        def work():
            try:
                files, scripts = cls.contents(kind, region, server_url)
                for f in files:
                    cls.file_path(f["asset"])
                    cls.add("%s: here, sha256 checked" % f["asset"])
                if kind == "jailbreak":
                    cls.save(region=region)
                body = {"dev": dev, "files": files, "clear_backup": kind == "jailbreak",
                        "content": {k: base64.b64encode(v).decode() for k, v in scripts.items()}}
                code, r = agent_request("/stick/write", body, timeout=20)
                if code == 404:
                    raise RuntimeError("old_agent")
                if not r or r.get("error"):
                    raise RuntimeError((r or {}).get("error") or "no_agent")
                cls.add("the USB player writes the stick %s" % dev)
                seen = 0
                while True:
                    time.sleep(1.5)
                    code, r = agent_request("/stick", timeout=8)
                    j = (r or {}).get("job") or {}
                    for line in (j.get("log") or [])[seen:]:
                        cls.add("  " + line)
                    seen = len(j.get("log") or [])
                    cls.set_job(step=j.get("step") or "write", progress=round(0.5 + 0.5 * float(j.get("progress") or 0), 3))
                    if j.get("phase") == "done":
                        break
                    if j.get("phase") == "failed":
                        raise RuntimeError(j.get("error") or "stick_failed")
                cls.set_job(phase="done", progress=1, step="ready", finished=int(time.time()))
                log("jailbreak stick (%s %s) written on the USB player" % (kind, region or ""))
            except Exception as ex:          # noqa: BLE001
                cls.set_job(phase="failed", error=str(ex)[:160], finished=int(time.time()))
                log("jailbreak stick:", repr(ex))
        threading.Thread(target=work, daemon=True).start()
        with cls.lock:
            return dict(cls.job)

    @classmethod
    def read(cls, dev):
        """The stick back on the USB player: its logs read, the player's backup sent here. Synchronous (a few seconds,
        the backup about half a minute)."""
        if not PI:
            raise RuntimeError("no_player")
        code, r = agent_request("/stick/read", {"dev": dev, "send_backup": True}, timeout=20)
        if code == 404:
            raise RuntimeError("old_agent")
        if not r or r.get("error"):
            raise RuntimeError((r or {}).get("error") or "no_agent")
        deadline = time.time() + 600
        while time.time() < deadline:
            time.sleep(1.5)
            code, r = agent_request("/stick", timeout=8)
            j = (r or {}).get("job") or {}
            if j.get("phase") == "failed":
                raise RuntimeError(j.get("error") or "stick_failed")
            if j.get("phase") == "done" and j.get("kind") == "read":
                res = j.get("result") or {}
                setup, jb, patch, undo = (res.get("oppo-dac71-setup.log"), res.get("install_jb.log"),
                                          res.get("oppo-dac71-result.txt"), res.get("revert_stock_ujb.log"))
                out = {"setup": setup, "jailbreak": jb, "patch": patch, "undo": undo,
                       "done": bool(setup and "ALL DONE" in setup), "jailbroken": bool(jb and "JB successfuly done" in jb),
                       "patched": bool(patch and "INSTALLED" in patch), "undone": bool(undo and "Undo JB successfuly done" in undo),
                       "backup": res.get("backup"), "read": int(time.time())}
                kw = {"last": out}
                if out["backup"]:
                    kw["backup"] = dict(out["backup"], folder=os.path.join(cls.DIR, "backup", out["backup"]["ident"]))
                if out["patched"]:                     # (the patch only runs on a jailbroken player)
                    kw["answer"] = True
                if out["undone"]:
                    kw["answer"] = False
                cls.save(**kw)
                return out
        raise RuntimeError("stick_timeout")

    @classmethod
    def receive_backup(cls, handler, query):
        """POST /api/jb/backup?ident=&name=&size= from the USB player only: one file of the player's backup."""
        q = urllib.parse.parse_qs(query or "")
        ident, name = (q.get("ident") or [""])[0], (q.get("name") or [""])[0]
        length = int(handler.headers.get("Content-Length") or 0)
        pi_ip = (SETTINGS["pi_host"] or "").rpartition(":")[0] or SETTINGS["pi_host"] or ""
        try:
            pi_ip = socket.gethostbyname(pi_ip) if pi_ip else ""
        except OSError:
            pass
        if handler.client_address[0] != pi_ip or not re.match(r"^(?:[0-9a-f]{6,16}|player)$", ident) \
                or not re.match(r"^[A-Za-z0-9_.-]+$", name) or not 0 < length < 600 * 1000000:
            return {"error": "refused"}
        folder = os.path.join(cls.DIR, "backup", ident)
        os.makedirs(folder, exist_ok=True)
        left = length
        with open(os.path.join(folder, name + ".part"), "wb") as out:
            while left:
                chunk = handler.rfile.read(min(left, 1 << 20))
                if not chunk:
                    break
                out.write(chunk)
                left -= len(chunk)
        if left:
            return {"error": "short"}
        os.replace(os.path.join(folder, name + ".part"), os.path.join(folder, name))
        return {"ok": True}

    @classmethod
    def zip_to(cls, handler, kind, region, server_url):
        """Without a USB player: the stick as a zip (stored, not compressed), streamed."""
        files, scripts = cls.contents(kind, region, server_url)
        paths = [(f["path"], cls.file_path(f["asset"])) for f in files]
        os.makedirs(cls.DIR, exist_ok=True)
        tmp = os.path.join(cls.DIR, "stick-%s-%s.zip" % (kind, region or "x"))
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
            for path, local in paths:
                z.write(local, path)
            for path, data in sorted(scripts.items()):
                z.writestr(path, data)
        size = os.path.getsize(tmp)
        handler.send_response(200)
        handler.send_header("Content-Type", "application/zip")
        handler.send_header("Content-Disposition", 'attachment; filename="oppo-%s-usb-stick.zip"' % kind)
        handler.send_header("Content-Length", str(size))
        handler.end_headers()
        with open(tmp, "rb") as f:
            shutil.copyfileobj(f, handler.wfile, 1 << 20)



PATCH_LOST = {"at": 0, "lost": False}


def patch_lost():
    """The player patch was installed (it reported here, or a stick said so) but does not run now: the OPPO on and
    vidinfo, which the patch starts at every start-up, absent. Another mod most likely took its start-up slot.
    Checked once a minute at most."""
    if time.time() - PATCH_LOST["at"] < 60:
        return PATCH_LOST["lost"]
    lost = False
    try:
        if OPPO_HOST and ((OppoPatch.report() or {}).get("version") or (Jailbreak.saved().get("last") or {}).get("patched")):
            if probe_ip_control(OPPO_HOST, "").get("power") == "on" and not port_open(OPPO_HOST, VIDINFO_PORT or 8436):
                lost = True
    except Exception:                    # noqa: BLE001
        lost = False
    PATCH_LOST.update(at=time.time(), lost=lost)
    return lost


def oppo_checks(ip):
    """What the assistant says about an OPPO: IP control, the player patch (vidinfo / its /dac71 route), SSH."""
    log_lines, out = [], {"ip": ip}
    r = probe_ip_control(ip, "")
    out["ip_control"] = r.get("code")
    out["power"] = r.get("power")
    log_lines.append("%s:23  #QPW → %s" % (ip, r.get("detail") or r.get("code")))
    out["vidinfo"] = port_open(ip, VIDINFO_PORT or 8436)
    out["patch"] = None
    if out["vidinfo"]:
        try:
            with urllib.request.urlopen("http://%s:%d/dac71" % (ip, VIDINFO_PORT or 8436), timeout=3) as resp:
                out["patch"] = json.load(resp)
            log_lines.append("GET :%d/dac71 → %s" % (VIDINFO_PORT or 8436, json.dumps(out["patch"])))
        except Exception as ex:          # noqa: BLE001 - an older vidinfo, or oppo-dv-mkv's: no /dac71 route
            log_lines.append("GET :%d/dac71 → %s (vidinfo answers)" % (VIDINFO_PORT or 8436, getattr(ex, "code", "no route")))
    else:
        log_lines.append("port %d (vidinfo) → closed" % (VIDINFO_PORT or 8436))
    out["ssh"] = port_open(ip, 22)
    log_lines.append("port 22 (SSH of the jailbreak) → %s" % ("open" if out["ssh"] else "closed"))
    out["firmware"] = oppo_firmware(ip) if out.get("power") == "on" else None
    log_lines.append("%s:23  #QVR → %s" % (ip, out["firmware"] or ("(in standby)" if out.get("power") != "on" else "no answer")))
    out["region"] = jb_region_of(out["firmware"])
    # jailbroken for sure: its SSH (a mod of the jailbreak) or the player patch (it only runs on a jailbroken player)
    answer = Jailbreak.saved().get("answer")
    out["jailbreak"] = "ssh" if out["ssh"] else "patch" if (out["patch"] or out["vidinfo"]) else "said" if answer else \
        "no" if answer is False else None
    out["log"] = log_lines
    return out


class FirstSetup:
    """The first-setup assistant (#/setup): finds the OPPO and a Denon on port 23, checks them, and saves the
    settings it gathered in one go (the USB player has its own assistant, PlayerSetup)."""
    lock = threading.Lock()
    state = {"phase": "idle"}

    @classmethod
    def scan(cls, client_host):
        with cls.lock:
            if cls.state.get("phase") == "scanning":
                return dict(cls.state)
            cls.state = {"phase": "scanning", "started": time.time()}

        def work():
            prefixes = setup_prefixes(client_host)
            ips = ["%s.%d" % (p, i) for p in prefixes for i in range(1, 255)]
            found = []
            with concurrent.futures.ThreadPoolExecutor(64) as pool:
                for r in pool.map(setup_probe23, ips):
                    if r and r["kind"] != "other":
                        found.append(r)
            log_lines = ["look on %s, port 23 (IP control)" % ", ".join(p + ".0/24" for p in prefixes) if prefixes
                         else "no network to look into: give the OPPO's address"]
            log_lines += ["%s:23 → %s%s" % (r["ip"], r["kind"], (" (" + r["power"] + ")") if r.get("power") else "") for r in found]
            oppos = [r for r in found if r["kind"] == "oppo"]
            checks = oppo_checks(oppos[0]["ip"]) if oppos else None
            if checks:
                log_lines += checks.pop("log")
            with cls.lock:
                cls.state = {"phase": "scanned", "prefixes": prefixes, "oppos": oppos,
                             "denons": [r for r in found if r["kind"] == "denon"],
                             "telnet": [r["ip"] for r in found if r["kind"] == "telnet"], "oppo": checks,
                             "log": log_lines, "finished": time.time()}
        threading.Thread(target=work, daemon=True).start()
        return dict(cls.state)

    @classmethod
    def check_oppo(cls, ip):
        checks = oppo_checks(ip)
        with cls.lock:
            cls.state = dict(cls.state, oppo=dict(checks), log=(cls.state.get("log") or []) + checks["log"])
        return dict(cls.state)

    @classmethod
    def view(cls):
        with cls.lock:
            return dict(cls.state)


def setup_state():
    """Settings > Installation state, and the assistant's starting point: what is set up and how it is."""
    st = {k: SETTINGS[k] for k in DEFAULTS}
    out = {"configured": CONFIGURED, "settings": st, "folders": music_folders(), "version": VERSION,
           "denon_sources": list(DENON_SOURCES)}
    if OPPO_HOST:
        out["oppo"] = oppo_checks(OPPO_HOST)
        rep = OppoPatch.report()
        if not out["oppo"].get("patch") and rep and rep.get("version"):
            out["oppo"]["patch"] = {"patch": rep["version"], "mchfix": rep.get("mchfix"), "auto": True, "at": rep.get("at")}
    out["oppo_patch"] = OppoPatch.view()
    player = {"host": SETTINGS["pi_host"] or None, "version": Updates.player_version(), "agent": None}
    if PI:
        try:
            player["agent"] = PI.agent_call("/status")
        except Exception:                # noqa: BLE001
            player["agent"] = None
    a = player["agent"] or {}
    player["usb_dac"] = a.get("usb_dac")
    player["usb_dac_known"] = "usb_dac" in a          # an older agent does not say
    if a.get("version"):
        player["version"] = a["version"]
    out["player"] = player
    if DENON:
        out["denon"] = probe_denon(SETTINGS["denon_address"])
    return out


def setup_save(body):
    """The assistant's settings, over the current ones, checked like the settings page's, then saved (restart)."""
    current = read_json_file(SETTINGS_FILE, None) or {k: SETTINGS[k] for k in DEFAULTS}
    merged = dict(current)
    for key in ("oppo_host", "libraries", "denon_address", "denon_analog_input", "denon_multich_input",
                "volume_control", "tidal_enabled", "radio_country"):
        if key in body:
            merged[key] = body[key]
    settings, error = clean_settings(merged)
    if error:
        return None, error
    save_settings_and_restart(settings)
    return settings, None


def _build_x509lite():
    """X509Lite: a minimal stdlib-only X.509 for P-256 / ECDSA-SHA256 (RFC 6979 nonces): the server's identity, the device CA and
    the devices' certificates (no openssl binary, no pip package: Docker, Synology and the rest all run it the same way).
    Built inside a function so that its short names (P, N, seq, sign...) stay out of the server's namespace."""
    import hashlib, hmac, os, base64, time, datetime

    P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
    N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
    A = P - 3
    B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
    G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
         0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)

    def _dbl(p):
        x, y, z = p
        if not y: return (0, 1, 0)
        ys = y * y % P
        s = 4 * x * ys % P
        m = (3 * x * x + A * pow(z, 4, P)) % P
        x2 = (m * m - 2 * s) % P
        return (x2, (m * (s - x2) - 8 * ys * ys) % P, 2 * y * z % P)

    def _add(p, q):
        if not p[2]: return q
        if not q[2]: return p
        x1, y1, z1 = p; x2, y2, z2 = q
        z1s = z1 * z1 % P; z2s = z2 * z2 % P
        u1 = x1 * z2s % P; u2 = x2 * z1s % P
        s1 = y1 * z2 * z2s % P; s2 = y2 * z1 * z1s % P
        if u1 == u2:
            return _dbl(p) if s1 == s2 else (0, 1, 0)
        h = u2 - u1; r = s2 - s1
        h2 = h * h % P; h3 = h * h2 % P; v = u1 * h2 % P
        x3 = (r * r - h3 - 2 * v) % P
        return (x3, (r * (v - x3) - s1 * h3) % P, h * z1 * z2 % P)

    def _mul(k, pt):
        r = (0, 1, 0); q = (pt[0], pt[1], 1)
        while k:
            if k & 1: r = _add(r, q)
            q = _dbl(q); k >>= 1
        return _aff(r)

    def _aff(p):
        if not p[2]: return None
        zi = pow(p[2], -1, P)
        return (p[0] * zi * zi % P, p[1] * zi ** 3 % P)

    def on_curve(pt):
        x, y = pt
        return 0 < x < P and 0 < y < P and (y * y - (x ** 3 + A * x + B)) % P == 0

    def gen_key():
        while True:
            d = int.from_bytes(os.urandom(32), "big")
            if 1 <= d < N: return d

    def pub_of(d):
        return _mul(d, G)

    def _bits2int(b):
        return int.from_bytes(b, "big")

    def _rfc6979_k(d, h):
        x = d.to_bytes(32, "big")
        h1 = (_bits2int(h) % N).to_bytes(32, "big")
        V = b"\x01" * 32; K = b"\x00" * 32
        K = hmac.new(K, V + b"\x00" + x + h1, hashlib.sha256).digest()
        V = hmac.new(K, V, hashlib.sha256).digest()
        K = hmac.new(K, V + b"\x01" + x + h1, hashlib.sha256).digest()
        V = hmac.new(K, V, hashlib.sha256).digest()
        while True:
            V = hmac.new(K, V, hashlib.sha256).digest()
            k = _bits2int(V)
            if 1 <= k < N: return k
            K = hmac.new(K, V + b"\x00", hashlib.sha256).digest()
            V = hmac.new(K, V, hashlib.sha256).digest()

    def sign(d, msg):
        h = hashlib.sha256(msg).digest()
        z = _bits2int(h)
        k = _rfc6979_k(d, h)
        r = _mul(k, G)[0] % N
        s = pow(k, -1, N) * (z + r * d) % N
        assert r and s
        return r, s

    def verify(pub, msg, r, s):
        if not (0 < r < N and 0 < s < N and on_curve(pub)): return False
        z = _bits2int(hashlib.sha256(msg).digest())
        w = pow(s, -1, N)
        pt = _aff(_add(_to_j(_mul(z * w % N, G)), _to_j(_mul(r * w % N, pub))))
        return pt is not None and pt[0] % N == r

    def _to_j(p):
        return (0, 1, 0) if p is None else (p[0], p[1], 1)

    # ---- DER ----
    def _len(n):
        if n < 0x80: return bytes([n])
        b = n.to_bytes((n.bit_length() + 7) // 8, "big")
        return bytes([0x80 | len(b)]) + b
    def tlv(t, c): return bytes([t]) + _len(len(c)) + c
    def seq(*c): return tlv(0x30, b"".join(c))
    def sset(*c): return tlv(0x31, b"".join(c))
    def integer(n):
        b = n.to_bytes(max(1, (n.bit_length() + 8) // 8), "big")
        return tlv(0x02, b)
    def oid(s):
        a = [int(x) for x in s.split(".")]
        out = bytes([a[0] * 40 + a[1]])
        for v in a[2:]:
            e = [v & 0x7F]; v >>= 7
            while v: e.append(0x80 | (v & 0x7F)); v >>= 7
            out += bytes(reversed(e))
        return tlv(0x06, out)
    def octets(b): return tlv(0x04, b)
    def bitstr(b): return tlv(0x03, b"\x00" + b)
    def utf8(s): return tlv(0x0C, s.encode())
    def boolean(v): return tlv(0x01, b"\xff" if v else b"\x00")
    def gtime(t): return tlv(0x18, t.strftime("%Y%m%d%H%M%SZ").encode())
    def ctx(n, c, constructed=True): return tlv((0xA0 if constructed else 0x80) | n, c)

    OID_EC = "1.2.840.10045.2.1"; OID_P256 = "1.2.840.10045.3.1.7"
    OID_ECDSA_SHA256 = "1.2.840.10045.4.3.2"; OID_CN = "2.5.4.3"

    def spki(pub):
        return seq(seq(oid(OID_EC), oid(OID_P256)),
                   bitstr(b"\x04" + pub[0].to_bytes(32, "big") + pub[1].to_bytes(32, "big")))

    def parse_spki(der):
        """Sanity check of a P-256 SubjectPublicKeyInfo; returns the point."""
        hdr = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")
        if len(der) != 91 or der[:26] != hdr or der[26] != 4:
            raise ValueError("not a P-256 SPKI")
        pt = (int.from_bytes(der[27:59], "big"), int.from_bytes(der[59:91], "big"))
        if not on_curve(pt): raise ValueError("point not on curve")
        return pt

    def _name(cn): return seq(sset(seq(oid(OID_CN), utf8(cn))))
    def _sig(r, s): return seq(integer(r), integer(s))

    def make_cert(subject_cn, subject_spki_der, issuer_cn, issuer_d, *, ca=False,
                  days=365, san=None, serial=None, server=False, client=False, now=None):
        parse_spki(subject_spki_der)
        now = now or datetime.datetime.now(datetime.timezone.utc)
        nb = now - datetime.timedelta(hours=1); na = now + datetime.timedelta(days=days)
        serial = serial or int.from_bytes(os.urandom(16), "big") >> 2 | 1 << 120
        ski = hashlib.sha1(subject_spki_der[26 + 1:]).digest()  # hash of the point
        ext = [seq(oid("2.5.29.19"), boolean(True), octets(seq(boolean(True)) if ca else seq())),
               seq(oid("2.5.29.15"), boolean(True),
                   octets(bitstr_ku(0x06 if ca else 0x80))),
               seq(oid("2.5.29.14"), octets(octets(ski)))]
        if server or client:
            ext.append(seq(oid("2.5.29.37"), octets(seq(oid("1.3.6.1.5.5.7.3.1" if server else "1.3.6.1.5.5.7.3.2")))))
        if san:
            ext.append(seq(oid("2.5.29.17"), octets(seq(tlv(0x82, san.encode())))))
        sigalg = seq(oid(OID_ECDSA_SHA256))
        tbs = seq(ctx(0, integer(2)), integer(serial), sigalg, _name(issuer_cn),
                  seq(gtime(nb), gtime(na)), _name(subject_cn), subject_spki_der,
                  ctx(3, seq(*ext)))
        r, s = sign(issuer_d, tbs)
        return seq(tbs, sigalg, bitstr(_sig(r, s)))

    def bitstr_ku(byte):
        # keyUsage: 0x80 digitalSignature; 0x06 keyCertSign|cRLSign; unused bits: trailing zeros
        unused = (byte & -byte).bit_length() - 1
        return bytes([3, 2, unused, byte])

    def pem(label, der):
        b = base64.b64encode(der).decode()
        return f"-----BEGIN {label}-----\n" + "\n".join(b[i:i+64] for i in range(0, len(b), 64)) + f"\n-----END {label}-----\n"

    def key_pem(d):
        """SEC1 ECPrivateKey PEM."""
        pub = pub_of(d)
        der = seq(integer(1), octets(d.to_bytes(32, "big")),
                  ctx(0, oid(OID_P256)), ctx(1, bitstr(b"\x04" + pub[0].to_bytes(32, "big") + pub[1].to_bytes(32, "big"))))
        return pem("EC PRIVATE KEY", der)

    def new_ca(cn=None, days=3650):
        d = gen_key(); cn = cn or os.urandom(8).hex()
        return d, make_cert(cn, spki(pub_of(d)), cn, d, ca=True, days=days), cn

    def new_server(cn=None, days=365, d=None):
        d = d or gen_key(); cn = cn or os.urandom(8).hex()
        return d, make_cert(cn, spki(pub_of(d)), cn, d, server=True, san="oppomusic.invalid", days=days)

    def issue_device(ca_d, ca_cn, dev_spki_der, cn=None, days=365):
        return make_cert(cn or os.urandom(8).hex(), dev_spki_der, ca_cn, ca_d, client=True, days=days)

    def spki_sha256(cert_der):
        """SHA-256 over the SPKI of a cert produced by this module (found by header)."""
        hdr = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")
        i = cert_der.find(hdr)
        return hashlib.sha256(cert_der[i:i+91]).hexdigest()

    return types.SimpleNamespace(**{k: v for k, v in locals().items() if not k.startswith("__")})


X509Lite = _build_x509lite()


# ---------------------------------------------------------------- views shared by the page (8098) and the remote port
# The page's Handler and the remote listener's handler both call these: same JSON, one place. `remote=True` is the
# phone's flavour: no edit flags, no file or folder names, the stream key and source of every track.

def album_detail(album, remote=False):
    """GET /api/album/<id>: the album, its disc images' tracks and its files' tracks, with edits applied."""
    names = Edits.get(album["id"]).get("tracks") or {}
    info = {k: v for k, v in album.items() if k not in ("dir", "discs", "folder_cover")} | {"cover": bool(album["cover"])}
    if not remote:
        info["customCover"] = bool(Edits.get(album["id"]).get("cover"))
        info["inFolder"] = in_folder(album)       # no cover in the folder: the page offers the one of the tags
        info["tagCover"] = bool(not info["inFolder"] and AlbumFiles.embedded(album))
    info["discs"] = []
    # Composers of the tracks: tags or SACD texts, else MusicBrainz (when its tracks match the album's)
    mb = AlbumInfo.cached(album["id"]) or {}
    mb_tracks = mb.get("trackComposers") or []
    mb_flat = [names_ for medium in mb_tracks for names_ in medium]

    def mb_composers(disc, n):
        if album["discs"] and disc is not None:      # a track of a disc image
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
                  for tr in (((toc.get("areaTracks") or {}).get(remote_sacd_area(toc)) if remote else None) or toc.get("tracks") or [])]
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
    if remote:
        remote_album_view(album, info)
    return info


def artist_detail(artist, cached=False):
    """GET /api/artist/<id>. cached: only what is already known (the remote port never looks anything up online)."""
    info = (Artists.cached(artist["id"]) if cached else Artists.get(artist)) or {}
    out = info | {"id": artist["id"], "name": artist["name"], "albums": artist["albums"],
                  "composed": artist.get("composed") or [], "composer": bool(artist.get("composer")),
                  "custom": os.path.isfile(Artists.path(artist["id"], "custom.jpg"))}
    if cached and not info:
        out["notCached"] = True
    return out


def artist_image_file(artist, kind):
    """The picture file of an artist ("fanart" or the photo), or None."""
    name = "fanart.jpg" if kind == "fanart" else ("custom.jpg" if os.path.isfile(Artists.path(artist["id"], "custom.jpg")) else "photo.jpg")
    path = Artists.path(artist["id"], name)
    return path if os.path.isfile(path) else None


def album_info_view(album, cached=False):
    """GET /api/album/<id>/info. cached: no MusicBrainz lookup."""
    info = (AlbumInfo.cached(album["id"]) if cached else AlbumInfo.get(album)) or {}
    out = info | {"tagLabel": album.get("label") or "", "tagged": bool(album.get("mbRelease"))}
    if cached and not info:
        out["notCached"] = True                    # never looked up at home: the page says so instead of "not found"
    return out


def album_cover_file(album, size_arg):
    """(path, content type) of an album's thumbnail ("600" or the default 300), or (None, None)."""
    path, _ = Thumbs.path(album, 600 if size_arg == "600" else 300)
    if not path:
        return None, None
    return path, "image/png" if os.path.splitext(path)[1].lower() == ".png" else "image/jpeg"


# What a phone can play as it is (Android's own decoders) and the type it is sent as. Anything else is converted.
REMOTE_NATIVE = {".flac": "audio/flac", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac",
                 ".ogg": "audio/ogg", ".wav": "audio/wav"}
REMOTE_KEY_PATH_RE = re.compile(r"^(f|d\d{1,2}):(\d{1,3})$")


def wav_info(path):
    """Channels, rate, bits and duration from a WAV header (RIFF chunks), or {}."""
    try:
        with open(path, "rb") as f:
            head = f.read(12)
            if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                return {}
            fmt = None
            for _ in range(64):
                h = f.read(8)
                if len(h) < 8:
                    break
                cid, size = h[:4], struct.unpack("<I", h[4:])[0]
                if cid == b"fmt ":
                    fmt = struct.unpack("<HHIIHH", f.read(16)[:16])
                    f.seek(size - 16 + (size & 1), 1)
                elif cid == b"data" and fmt:
                    ch, rate, bits = fmt[1], fmt[2], fmt[5]
                    dur = round(size / (rate * ch * bits / 8), 2) if rate and ch and bits else None
                    return {"channels": ch, "rate": rate, "bits": bits, "duration": dur}
                else:
                    f.seek(size + (size & 1), 1)
    except (OSError, struct.error):
        pass
    return {}


class RemoteProbe:
    """What `ffmpeg -i` says of a file (codec, rate, channels, duration): for the formats whose header the server does
    not read itself (MP3, M4A, Ogg…). Run only when a stream is asked for; the page's views use what is already known."""
    memo, lock = {}, threading.Lock()
    LAYOUTS = {"mono": 1, "stereo": 2, "2.1": 3, "3.0": 3, "3.0(back)": 3, "4.0": 4, "quad": 4, "quad(side)": 4, "5.0": 5,
               "5.0(side)": 5, "5.1": 6, "5.1(side)": 6, "6.0": 6, "6.1": 7, "7.0": 7, "7.1": 8, "7.1(wide)": 8}

    @classmethod
    def key(cls, path):
        st = os.stat(path)
        return (path, st.st_size, int(st.st_mtime))

    @classmethod
    def cached(cls, path):
        try:
            return cls.memo.get(cls.key(path)) or {}
        except OSError:
            return {}

    @classmethod
    def get(cls, path):
        try:
            k = cls.key(path)
        except OSError:
            return {}
        with cls.lock:
            if k in cls.memo:
                return cls.memo[k]
        info = {}
        if DR.ffmpeg:
            try:
                r = subprocess.run([DR.ffmpeg, "-nostdin", "-hide_banner", "-i", path], capture_output=True, text=True,
                                   timeout=20, errors="replace")
                m = re.search(r"Audio: (\w+)[^,\n]*, (\d+) Hz, ([^,\n]+)", r.stderr)
                if m:
                    lay = m.group(3).strip()
                    n = cls.LAYOUTS.get(lay) or cls.LAYOUTS.get(re.sub(r"\(.*\)$", "", lay))
                    if n is None:
                        c = re.match(r"(\d+) channels", lay)
                        n = int(c.group(1)) if c else None
                    info = {"codec": m.group(1), "rate": int(m.group(2)), "channels": n}
                d = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
                if d:
                    info["duration"] = round(int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3)), 2)
            except (OSError, subprocess.SubprocessError) as ex:
                log("remote: probe failed for", path, repr(ex))
        with cls.lock:
            if len(cls.memo) > 5000:
                cls.memo.clear()
            cls.memo[k] = info
        return info


def remote_plan(album, key, probe=False):
    """How a track goes to a phone, from the library index only: {"path", "format", "rate", "bits", "channels",
    "duration", "mode": "orig" | "convert" | "sacd", "ctype"} or None when the key names no track. `probe`: run
    ffmpeg on formats whose channel count is not in the index (MP3, M4A, Ogg); without it only what is cached counts."""
    m = REMOTE_KEY_PATH_RE.match(key or "")
    if not m or not album:
        return None
    n = int(m.group(2))
    if m.group(1) != "f":                                  # a disc image: converted from the SACD (stereo area when it has one)
        i = int(m.group(1)[1:])
        if i >= len(album["discs"]) or n < 1:
            return None
        d = album["discs"][i]
        path = os.path.join(MUSIC_ROOT, album["dir"], d["file"])
        real = remote_safe_path(path)
        if not real:
            return None
        toc = sacd_toc(path) or {}
        area = remote_sacd_area(toc)
        tracks = (toc.get("areaTracks") or {}).get(area) or toc.get("tracks") or []
        tr = next((t for t in tracks if t.get("n") == n), None)
        if not tr:
            return None
        names = toc.get("names") or [toc.get("area")]
        fmt = (toc.get("areas") or [{}] * len(names))[names.index(area)] if area in names else {}
        channels = REMOTE_CHANNELS.get(fmt.get("channels")) or (2 if area == "2ch" else 6)
        return {"path": real, "format": "SACD", "rate": SACD_RATE, "bits": 1, "channels": channels, "duration": tr.get("duration"),
                "mode": "sacd", "ctype": None, "area": area, "track": n, "dst": bool(fmt.get("dst")), "lossy": False}
    tr = next((t for t in album["tracks"] if t["n"] == n), None)
    if not tr:
        return None
    path = os.path.join(MUSIC_ROOT, album["dir"], tr["file"])
    real = remote_safe_path(path)                          # resolved and checked before anything reads or probes the file
    if not real:
        return None
    ext = os.path.splitext(tr["file"])[1].lower()
    tag = audio_info(path) if ext in (".flac", ".dsf", ".dff") else wav_info(path) if ext == ".wav" else {}
    probed = {}
    if not tag.get("channels") or not tag.get("duration"):
        probed = RemoteProbe.get(real) if probe else RemoteProbe.cached(real)
    info = {"path": real, "format": ext[1:].upper(), "rate": tag.get("rate") or probed.get("rate"), "bits": tag.get("bits"),
            "channels": tag.get("channels") or probed.get("channels"), "duration": tag.get("duration") or probed.get("duration")}
    if ext in (".dsf", ".dff"):
        info["bits"] = 1
    channels = info["channels"] or 2
    native = ext in REMOTE_NATIVE and channels <= 2
    info.update(mode="orig" if native else "convert", ctype=REMOTE_NATIVE.get(ext) if native else "audio/flac",
                lossy=ext in REMOTE_LOSSY or (ext == ".m4a" and (probed.get("codec") or "") != "alac"), track=n)
    return info


REMOTE_CHANNELS = {"mono": 1, "2.0": 2, "3.0": 3, "4.0": 4, "5.0": 5, "5.1": 6, "6.1": 7, "7.1": 8}


def remote_sacd_area(toc):
    """The area of a disc image a phone is sent: the stereo one when there is one (the producer's own stereo mix), else
    the multichannel one, folded to stereo."""
    names = toc.get("names") or [toc.get("area")]
    return "2ch" if "2ch" in names else toc.get("area")


def remote_source_view(plan):
    return {"format": plan["format"], "rate": plan["rate"], "bits": plan["bits"], "channels": plan["channels"]}


def remote_track_playable(album, key, can_convert, caps):
    """Can this server stream the track to a phone (the rule of remote_album_view, for one track)?"""
    plan = remote_plan(album, key)
    if not plan:
        return False
    if plan["mode"] == "sacd":
        return bool(can_convert and caps.get("dsd") and (caps.get("dst") or not plan["dst"]))
    return plan["mode"] == "orig" or bool(can_convert)


def remote_album_view(album, info):
    """The phone's flavour of an album page (in place): the edit flags, the folders and the file names are gone, each
    track gets its stream key and what it is made of, and says whether this server can stream it and how."""
    for k in ("orig", "lib", "edited"):
        info.pop(k, None)
    can_convert = bool(DR.ffmpeg)
    caps = RemoteCaps.get(DR.ffmpeg) if can_convert else {}
    for i, d in enumerate(info["discs"]):
        d.pop("file", None)
        d["name"] = "Disc %d" % (i + 1)                    # the image's file name is not for the phone
        for t in d["tracks"]:
            t["key"] = "d%d:%d" % (i, t["n"])
            plan = remote_plan(album, t["key"])
            if not plan:
                t["source"] = {"format": "SACD", "rate": None, "bits": None, "channels": None}
                t["remotePlayable"], t["remoteMode"] = False, "convert"
                continue
            t["source"] = {"format": "SACD", "rate": plan["rate"], "bits": 1, "channels": plan["channels"], "dst": plan["dst"],
                           "area": plan["area"]}
            t["remoteMode"] = "convert"
            t["remotePlayable"] = bool(can_convert and caps.get("dsd") and (caps.get("dst") or not plan["dst"]))
    for t in info["tracks"]:
        t.pop("file", None)
        t["key"] = "f:%d" % t["n"]
        plan = remote_plan(album, t["key"])                # None too when the file is not inside the music folder
        if not plan:
            t["remotePlayable"], t["remoteMode"] = False, "convert"
            continue
        t["source"] = remote_source_view(plan)
        t["remoteMode"] = plan["mode"]
        t["remotePlayable"] = plan["mode"] == "orig" or can_convert
        t["lossy"] = bool(plan.get("lossy"))


def remote_downmix(channels):
    """An ffmpeg `pan` that folds N channels into stereo with ITU-R BS.775 coefficients (centre and surrounds at
    -3 dB, LFE dropped) and 6 dB of headroom, by channel index (FLAC/WAVE order: FL FR FC LFE BL BR SL SR)."""
    g, h = 0.5, 0.354                          # -6 dB, and -6 dB - 3 dB
    layouts = {3: ("FL=%s*c0+%s*c2", "FR=%s*c1+%s*c2"),
               4: ("FL=%s*c0+%s*c2", "FR=%s*c1+%s*c3"),
               5: ("FL=%s*c0+%s*c2+%s*c3", "FR=%s*c1+%s*c2+%s*c4"),
               6: ("FL=%s*c0+%s*c2+%s*c4", "FR=%s*c1+%s*c2+%s*c5"),
               7: ("FL=%s*c0+%s*c2+%s*c4+%s*c5", "FR=%s*c1+%s*c2+%s*c4+%s*c6"),
               8: ("FL=%s*c0+%s*c2+%s*c4+%s*c6", "FR=%s*c1+%s*c2+%s*c5+%s*c7")}
    if channels == 1:
        return "pan=stereo|FL=c0|FR=c0"
    if channels not in layouts:
        return "pan=stereo|FL=0.35*c0|FR=0.35*c1" if channels > 2 else None
    left, right = layouts[channels]
    return "pan=stereo|" + left % ((g,) + (h,) * (left.count("%s") - 1)) + "|" + right % ((g,) + (h,) * (right.count("%s") - 1))


# Playback levels (identical to Roon ARC's): what a phone is sent for each, and the ffmpeg chain that makes it.
REMOTE_LEVELS = ("orig", "cd", "balanced", "bandwidth", "hires96")
REMOTE_LEVEL_ALIASES = {"original": "orig", "opus256": "balanced", "opus320": "balanced", "opus96": "bandwidth", "hires": "hires96"}
REMOTE_OPUS_BITRATE = {"balanced": 320000, "bandwidth": 96000}
REMOTE_PIPELINE = 2          # part of every cache key: raise it when a chain changes what it produces
REMOTE_LOSSY = {".mp3", ".ogg", ".aac"}          # (.m4a: AAC unless ffmpeg says ALAC)
SACD_RATE = 2822400


def remote_level(q):
    """The level id for a requested name (an id, or an older alias), None when unknown."""
    q = REMOTE_LEVEL_ALIASES.get(q, q)
    return q if q in REMOTE_LEVELS else None


class RemoteCaps:
    """What the installed ffmpeg can do, asked once per binary: {"libopus", "libmp3lame", "aac", "soxr", "dst", "dsd", "flac"}. A missing or
    unrunnable ffmpeg gives all False."""
    memo, lock = {}, threading.Lock()

    @classmethod
    def get(cls, ffmpeg):
        if not ffmpeg:
            return {}
        with cls.lock:
            if ffmpeg in cls.memo:
                return cls.memo[ffmpeg]
        caps = {"libopus": False, "libmp3lame": False, "aac": False, "soxr": False, "dst": False, "dsd": False, "flac": False}
        try:
            def run(*a):
                return subprocess.run([ffmpeg, "-hide_banner", *a], capture_output=True, text=True, timeout=15, errors="replace").stdout
            enc, dec, conf = run("-encoders"), run("-decoders"), run("-buildconf")
            caps = {"libopus": bool(re.search(r"^\s*A\S*\s+libopus\b", enc, re.M)),
                    "libmp3lame": bool(re.search(r"^\s*A\S*\s+libmp3lame\b", enc, re.M)),
                    "aac": bool(re.search(r"^\s*A\S*\s+aac\b", enc, re.M)),
                    "flac": bool(re.search(r"^\s*A\S*\s+flac\b", enc, re.M)),
                    "dst": bool(re.search(r"^\s*A\S*\s+dst\b", dec, re.M)),
                    "dsd": bool(re.search(r"^\s*A\S*\s+dsd_lsbf_planar\b", dec, re.M)),
                    "soxr": "enable-libsoxr" in conf}
        except (OSError, subprocess.SubprocessError):
            pass
        with cls.lock:
            cls.memo[ffmpeg] = caps
        return caps


def remote_levels_available(caps, ffmpeg=True):
    """Level ids this server offers: without ffmpeg only passthrough ("orig"); the Opus ones need libopus."""
    if not ffmpeg:
        return ["orig"]
    return [lv for lv in REMOTE_LEVELS if lv not in REMOTE_OPUS_BITRATE or (caps or {}).get("libopus")]


def remote_halve(rate, ceiling):
    while rate > ceiling:
        rate //= 2
    return rate


def remote_delivery(plan, level):
    """What the phone receives for this track at this level, from the plan alone:
    {"level", "kind": "orig" | "flac" | "opus", "rate", "bits", "channels", "bitrate", "downmix", "dsd", "dst",
     "steps": [...], "ctype"}. Rules (Roon ARC):
    - orig: a natively playable stereo file as it is. Else FLAC: same rate and depth (rates above 192 kHz halved, bits
      16 or 24), DSD -> 24-bit PCM at 88.2 kHz (176.4 kHz from DSD128), more than two channels folded to stereo.
    - cd: FLAC 16-bit, 44.1 kHz for the 44.1 family and 48 kHz for the 48 family (TPDF dither), DSD -> 44.1 kHz; a lossless
      stereo file that is already that or less is sent as it is; lossy files are sent as they are.
    - balanced / bandwidth: lossy files as they are, anything else Opus 320 / 96 kbit/s, 48 kHz stereo.
    - hires96: like orig with at most 24 bit / 96 kHz (rates above halved), DSD -> 24/88.2."""
    fmt = plan["format"]
    dsd = fmt in ("DSF", "DFF", "SACD")
    dst = bool(plan.get("dst"))
    channels = plan["channels"] or 2
    rate = plan.get("rate")
    bits = plan.get("bits")
    lossy = bool(plan.get("lossy"))
    native = plan["mode"] == "orig"                      # a format and a channel count Android plays
    base = {"level": level, "rate": rate, "bits": bits, "channels": channels, "bitrate": None, "downmix": False,
            "dsd": dsd, "dst": dst, "steps": [], "ctype": plan.get("ctype")}
    same = dict(base, kind="orig")
    deep = bits is None or bits > 16                     # unknown depth counts as deep
    if native:
        if level == "orig" or lossy:
            return same
        if level == "cd" and not deep and rate and rate <= 48000:
            return same
        if level == "hires96" and rate and rate <= 96000 and (bits or 24) <= 24:
            return same
    opus = level in REMOTE_OPUS_BITRATE
    steps = []
    if dst:
        steps.append("dst")
    if dsd:
        steps.append("dsd2pcm")
    downmix = channels > 2
    if downmix:
        steps.append("downmix")
    if opus:
        target, out_bits = 48000, None
        if rate != target or dsd:
            steps.append("resample")
        steps.append("opus")
        return dict(base, kind="opus", rate=target, bits=None, channels=2, bitrate=REMOTE_OPUS_BITRATE[level], downmix=downmix,
                    steps=steps, ctype="audio/ogg")
    src_rate = rate or 44100
    if level == "cd":
        if dsd:
            target = 44100
        elif src_rate % 44100 == 0:
            target = 44100
        else:
            target = 48000
        if not dsd and src_rate < target and src_rate in (8000, 11025, 16000, 22050, 24000, 32000):
            target = src_rate
        out_bits = 16
    elif level == "hires96":
        target = 88200 if dsd else remote_halve(src_rate, 96000)
        out_bits = 16 if (bits and bits <= 16 and not dsd) else 24
    else:
        target = (176400 if src_rate >= 5644800 else 88200) if dsd else remote_halve(src_rate, 192000)
        out_bits = 16 if (bits and bits <= 16 and not dsd) else 24
    if not dsd and target != src_rate:
        steps.append("resample")
    if dsd and level == "cd":
        steps.append("resample")
    if out_bits == 16 and (deep or dsd):
        steps.append("dither")
    steps.append("flac")
    return dict(base, kind="flac", rate=target, bits=out_bits, channels=2, downmix=downmix, steps=steps, ctype="audio/flac")


def remote_oum_source(plan):
    """The source half of the signal path as the compact JSON of X-OUM-Source (and of prepare's `source`):
    {"fmt": "dst"|"dsd"|"flac"|..., "ch", "rate", "bits", "area"?}."""
    fmt = ("dst" if plan.get("dst") else "dsd") if plan["format"] == "SACD" else str(plan["format"]).lower()
    out = {"fmt": fmt, "ch": plan["channels"], "rate": plan["rate"], "bits": plan["bits"]}
    if plan.get("area"):
        out["area"] = plan["area"]
    return {k: v for k, v in out.items() if v is not None}


def remote_oum_delivered(spec, plan=None, cached=None):
    """What the server hands over, compact (X-OUM-Delivered): {"codec": "opus"|"flac"|<source format>, "br"?, "rate",
    "bits"?, "ch", "steps": [...], "cached"?}."""
    codec = spec["kind"] if spec["kind"] != "orig" else str((plan or {}).get("format") or "orig").lower()
    out = {"codec": codec, "br": spec.get("bitrate"), "rate": spec["rate"], "bits": spec["bits"], "ch": spec["channels"],
           "steps": list(spec["steps"])}
    if cached is not None:
        out["cached"] = bool(cached)
    return {k: v for k, v in out.items() if v is not None}


def remote_size_estimate(plan, spec, cached_size=None):
    """Bytes a track will take at a level: the real size when it is known (an original, or a finished conversion in the
    cache), else about duration x bytes per second of the delivered sound (REMOTE_PIPELINE's FLAC runs ~60 % of PCM)."""
    if cached_size:
        return int(cached_size)
    if spec["kind"] == "orig":
        try:
            return os.path.getsize(plan["path"])
        except OSError:
            return 0
    duration = float(plan.get("duration") or 0)
    if duration <= 0:
        try:
            return int(os.path.getsize(plan["path"]) * 0.6)          # nothing better is known (a format the index does not describe)
        except OSError:
            return 0
    return int(duration * remote_bytes_per_second(spec))


REMOTE_SHA_MEMO = {}
REMOTE_SHA_LOCK = threading.Lock()
REMOTE_SHA_BUSY = {}                     # (path, size, mtime) -> {"err": bool, "at": time}: one background hash per file
REMOTE_SHA_INLINE = 16 << 20             # a file this small is hashed in the request itself


def remote_sha256(path, wait=True, written_once=False):
    """Hex SHA-256 of a file, remembered for its size and date (a resumed download asks again for the same file).
    `written_once`: a transcode cache file, written once and renamed into place, whose date the cache moves at every use
    (its LRU): it is remembered by its inode instead of its date, or every poll would start a new hash.
    `wait` False: a file bigger than REMOTE_SHA_INLINE is hashed once, in the background, however many requests ask
    (single flight per path, size and date) and None is returned while it runs. Raises OSError when the file cannot be read."""
    st = os.stat(path)
    k = (path, st.st_size, ("ino", st.st_ino) if written_once else st.st_mtime_ns)
    with REMOTE_SHA_LOCK:
        hit = REMOTE_SHA_MEMO.get(k)
        if hit:
            return hit
        if not wait and st.st_size > REMOTE_SHA_INLINE:
            state = REMOTE_SHA_BUSY.get(k)
            if state and state["err"] and time.time() - state["at"] < 60:
                raise OSError("unreadable")
            if state and not state["err"]:
                return None
            state = REMOTE_SHA_BUSY[k] = {"err": False, "at": time.time()}
            threading.Thread(target=remote_sha256_job, args=(k, state), daemon=True, name="remote-sha").start()
            return None
    return remote_sha256_compute(k)


def remote_sha256_compute(k):
    h = hashlib.sha256()
    with open(k[0], "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    with REMOTE_SHA_LOCK:
        if len(REMOTE_SHA_MEMO) >= 2000:
            REMOTE_SHA_MEMO.pop(next(iter(REMOTE_SHA_MEMO)), None)
        REMOTE_SHA_MEMO[k] = h.hexdigest()
    return REMOTE_SHA_MEMO[k]


def remote_sha256_job(k, state):
    try:
        remote_sha256_compute(k)
    except OSError:
        state["err"], state["at"] = True, time.time()
        return
    with REMOTE_SHA_LOCK:
        REMOTE_SHA_BUSY.pop(k, None)


def remote_album_keys(album):
    """[(key, plan)] of every track of an album a phone can be sent: the files, then the tracks of each disc image (the
    stereo area when there is one). A track the library cannot place (outside the music folder) is left out."""
    out = []
    for i, d in enumerate(album["discs"]):
        toc = sacd_toc(os.path.join(MUSIC_ROOT, album["dir"], d["file"])) or {}
        for tr in ((toc.get("areaTracks") or {}).get(remote_sacd_area(toc)) or toc.get("tracks") or []):
            key = "d%d:%d" % (i, tr["n"])
            plan = remote_plan(album, key)
            if plan:
                out.append((key, plan))
    for t in album["tracks"]:
        key = "f:%d" % t["n"]
        plan = remote_plan(album, key)
        if plan:
            out.append((key, plan))
    return out


def remote_deliverable(plan, spec, caps, ffmpeg):
    """Can this server hand the track over at this level (the checks of the stream endpoint)? ("" = yes, else the error id)."""
    if spec["kind"] == "orig":
        return ""
    if not ffmpeg:
        return "no_ffmpeg"
    if spec["kind"] == "opus" and not caps.get("libopus"):
        return "level_unavailable"
    if plan["mode"] == "sacd" and not (caps.get("dsd") and (caps.get("dst") or not plan["dst"])):
        return "sacd_unsupported"
    return ""


def remote_album_sizes(album, level, cache=None, ffmpeg=None):
    """{"bytes", "tracks": [{"key", "bytes", "title"?}]} of the tracks of an album a phone can download at a level
    (sizes real when cached or original, else estimated). Tracks the server cannot deliver are left out."""
    caps = RemoteCaps.get(ffmpeg) if ffmpeg else {}
    tracks, total = [], 0
    for key, plan in remote_album_keys(album):
        spec = remote_delivery(plan, level)
        if remote_deliverable(plan, spec, caps, ffmpeg):
            continue
        cached = None
        if cache is not None and spec["kind"] != "orig":
            try:
                cached = os.path.getsize(cache.final_path(cache.key(plan, spec), spec))
            except OSError:
                cached = None
        n = remote_size_estimate(plan, spec, cached)
        tracks.append({"key": key, "bytes": n})
        total += n
    return {"bytes": total, "tracks": tracks}


def remote_album_sizes_fast(album, level, ffmpeg=None):
    """remote_album_sizes from what is already in memory: tags kept by the scan (no stat, no tag or disc read, no probe), sizes
    estimated from the durations. None when a track's duration is not known (a disc image, an MP3...): the album is left out."""
    caps = RemoteCaps.get(ffmpeg) if ffmpeg else {}
    tracks, total = [], 0
    if album["discs"]:
        return None
    for t in album["tracks"]:
        path = os.path.join(MUSIC_ROOT, album["dir"], t["file"])
        ext = os.path.splitext(t["file"])[1].lower()
        tag = TagCache.peek(path) if ext in (".flac", ".dsf", ".dff") else None
        if not tag or not tag.get("duration"):
            return None
        channels = tag.get("channels") or 2
        native = ext in REMOTE_NATIVE and channels <= 2
        plan = {"path": path, "format": ext[1:].upper(), "rate": tag.get("rate"), "bits": 1 if ext in (".dsf", ".dff") else tag.get("bits"),
                "channels": channels, "duration": tag["duration"], "mode": "orig" if native else "convert",
                "ctype": REMOTE_NATIVE.get(ext) if native else "audio/flac", "lossy": False, "track": t["n"]}
        spec = remote_delivery(plan, level)
        if remote_deliverable(plan, spec, caps, ffmpeg):
            continue
        if spec["kind"] == "orig":
            n = int(plan["duration"] * (plan["rate"] or 44100) * channels * (plan["bits"] or 16) / 8 * 0.6)    # a FLAC runs ~60 % of PCM
        else:
            n = remote_size_estimate(dict(plan, path=""), spec)
        tracks.append({"key": "f:%d" % t["n"], "bytes": n})
        total += n
    return {"bytes": total, "tracks": tracks}


REMOTE_SMART_WINDOW = 30 * 86400         # "recently played"
REMOTE_SMART_NEW = 60 * 86400            # "recently added"
REMOTE_SMART_DISCOVERY = 0.2             # at most this share of the budget goes to discoveries
REMOTE_SMART_SOURCES = ("favorite", "recent", "later", "discovery")
REMOTE_SMART_MAX_ALBUMS = 400
REMOTE_SMART_FLOOR = 64 << 10           # below this much room left nothing is worth sizing (sizing an album can cost a TOC read per disc)
REMOTE_SMART_CANDIDATES = 200            # discovery candidates looked at, per kind
REMOTE_SMART_SECONDS = 4.0               # time given to exact sizing (tag, disc and file reads); then estimates from memory only
REMOTE_SIZE_MEMO = {}                    # (album id, level) -> (time, sizes): exact sizes kept ten minutes
REMOTE_SIZE_MEMO_TTL = 600


def remote_smart(budget, level, sources=None, skip=(), now=None, cache=None, ffmpeg=None, seconds=None):
    """The albums a phone should keep, in order, that fit in `budget` bytes at `level`:
    1. favourites (most recent first), 2. played in the last 30 days (most recent first), 3. listen later (newest first),
    4. discoveries, at most 20 % of the budget: albums added in the last 60 days and never played, then library albums of
    artists like the favourites' and the recent plays' (SimGraph, library only), never played.
    Each: {"album", "title", "artist", "reason", "bytes", "tracks": [{"key", "bytes"}]}. An album that does not fit is
    skipped (a smaller one further down may). `skip`: album ids the phone already holds (left out)."""
    now = now or time.time()
    sources = set(sources) if sources else set(REMOTE_SMART_SOURCES)
    skip = set(skip)
    with LIB.lock:
        albums = dict(LIB.albums)
        artists = list(LIB.artists)
    history = HISTORY.get()
    played = {h.get("album") for h in history}
    recent = [h["album"] for h in sorted(history, key=lambda h: -h.get("at", 0)) if h.get("album") and h.get("at", 0) >= now - REMOTE_SMART_WINDOW]
    favourites = [a for a in FAVORITES.get() if isinstance(a, str)]
    chosen, order, used = set(skip), [], 0
    sizes = {}
    deadline = time.time() + (REMOTE_SMART_SECONDS if seconds is None else seconds)
    estimated = []

    def sized(album_id):
        if album_id not in sizes:
            album = albums.get(album_id)
            hit = REMOTE_SIZE_MEMO.get((album_id, level))
            if not album:
                sizes[album_id] = None
            elif hit and time.time() - hit[0] < REMOTE_SIZE_MEMO_TTL:
                sizes[album_id] = hit[1]
            elif LIB.scanning or time.time() >= deadline:       # a scan runs or the time is spent: estimates from memory, nothing read
                sizes[album_id] = remote_album_sizes_fast(album, level, ffmpeg)
                estimated.append(album_id)
            else:
                sizes[album_id] = remote_album_sizes(album, level, cache, ffmpeg)
                if len(REMOTE_SIZE_MEMO) >= 2000:
                    REMOTE_SIZE_MEMO.pop(next(iter(REMOTE_SIZE_MEMO)), None)
                REMOTE_SIZE_MEMO[(album_id, level)] = (time.time(), sizes[album_id])
        return sizes[album_id]

    def add(album_id, reason, room):
        nonlocal used
        if album_id in chosen or album_id not in albums or len(order) >= REMOTE_SMART_MAX_ALBUMS:
            return
        if room - used < REMOTE_SMART_FLOOR:
            return
        info = sized(album_id)
        if not info or not info["tracks"] or info["bytes"] > room - used:
            return
        chosen.add(album_id)
        used += info["bytes"]
        album = albums[album_id]
        order.append({"album": album_id, "title": album.get("title") or "", "artist": album.get("artist") or "", "reason": reason,
                      "bytes": info["bytes"], "tracks": info["tracks"]})

    if "favorite" in sources:
        for a in favourites:
            add(a, "favorite", budget)
    if "recent" in sources:
        for a in recent:
            add(a, "recent", budget)
    if "later" in sources:
        for a in later_ids():
            add(a, "later", budget)
    if "discovery" in sources:
        room = min(budget, used + int(budget * REMOTE_SMART_DISCOVERY))
        fresh = sorted((a for a in albums.values() if a.get("added", 0) >= now - REMOTE_SMART_NEW and a["id"] not in played),
                       key=lambda a: -(a.get("added") or 0))
        similar = []
        by_key = {k: ar for ar in artists for k in sim_keys(ar["name"])}
        seen_artists = set()
        for seed in favourites[:20] + recent[:20]:
            album = albums.get(seed)
            if not album:
                continue
            for k, _w in SimGraph.similar(album.get("artist") or "", 30):
                ar = by_key.get(k)
                if ar and ar["id"] not in seen_artists:
                    seen_artists.add(ar["id"])
                    similar += [i for i in ar["albums"] if i in albums and i not in played]
                    if len(similar) >= REMOTE_SMART_CANDIDATES:
                        break
            if len(similar) >= REMOTE_SMART_CANDIDATES:
                break
        fresh = fresh[:REMOTE_SMART_CANDIDATES]
        similar = similar[:REMOTE_SMART_CANDIDATES]
        # new ones and similar ones take turns
        for i in range(max(len(fresh), len(similar))):
            if i < len(fresh):
                add(fresh[i]["id"], "discovery-new", room)
            if i < len(similar):
                add(similar[i], "discovery-similar", room)
    return {"budget": budget, "level": level, "bytes": used, "albums": order, "estimated": len(estimated)}


def remote_filter_chain(plan, spec, caps=None):
    """The ffmpeg -af chain for a conversion: downmix (index-based pan, ITU-R BS.775, -6 dB), DSD low-pass 30 kHz twice
    (the shaped noise rises above 20 kHz), resample (soxr when ffmpeg has it), +6 dB for DSD (its nominal level sits
    about 6 dB under a PCM full scale), a look-ahead limiter, and TPDF dither last when the depth is reduced."""
    caps = caps or {}
    channels = plan["channels"] or 2
    dsd = spec["dsd"]
    target = spec["rate"]
    chain = []
    if channels != 2:
        chain.append(remote_downmix(channels))
    soxr = ":resampler=soxr:precision=28" if caps.get("soxr") else ""
    if dsd:
        chain += ["lowpass=f=30000", "lowpass=f=30000", "aresample=%d%s" % (target, soxr), "volume=6dB"]
    elif plan.get("rate") and plan["rate"] != target:
        chain.append("aresample=%d%s" % (target, soxr))
    if dsd or channels > 2:
        chain.append("alimiter=limit=0.97:level=0")
    if spec["kind"] in ("flac", "wav") and "dither" in spec["steps"]:
        chain += ["aresample=dither_method=triangular", "aformat=sample_fmts=s16"]
    return chain


def remote_convert_args(plan, start=0.0, ffmpeg=None, spec=None, out="pipe:1", inp=None, caps=None):
    """The ffmpeg command line of a conversion into `out` (a file, or pipe:1). `inp`: input arguments instead of the file
    (the SACD feeds), `start`: seconds in (-ss), for a file input."""
    spec = spec or remote_delivery(dict(plan, mode=plan.get("mode") or "convert"), "orig")
    args = ["nice", "-n", "10"] if shutil.which("nice") else []
    args += [ffmpeg or DR.ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-threads", "1"]
    if inp is not None:
        args += inp
    else:
        if start:
            args += ["-ss", "%.3f" % start]
        args += ["-i", plan["path"]]
    args += ["-map", "0:a:0", "-vn", "-map_metadata", "-1"]
    chain = remote_filter_chain(plan, spec, caps)
    if chain:
        args += ["-af", ",".join(chain)]
    if spec["kind"] == "opus":
        args += ["-c:a", "libopus", "-b:a", "%dk" % (spec["bitrate"] // 1000), "-vbr", "on", "-application", "audio",
                 "-ar", "48000", "-ac", "2", "-flush_packets", "1", "-page_duration", "100000", "-f", "ogg"]
    elif spec["kind"] == "mp3":                          # live relay: constant bit rate, no Xing/ID3 header (a live stream has no length)
        args += ["-c:a", "libmp3lame", "-b:a", "%dk" % (spec["bitrate"] // 1000), "-ar", str(spec["rate"]), "-ac", "2",
                 "-write_xing", "0", "-id3v2_version", "0", "-flush_packets", "1", "-f", "mp3"]
    elif spec["kind"] == "aac":                          # live relay without libmp3lame: AAC-LC in ADTS
        args += ["-c:a", "aac", "-b:a", "%dk" % (spec["bitrate"] // 1000), "-ar", str(spec["rate"]), "-ac", "2",
                 "-flush_packets", "1", "-f", "adts"]
    elif spec["kind"] == "wav":                          # live relay: PCM in a WAV whose length is unknown (a pipe is not seekable)
        args += ["-c:a", "pcm_s16le" if spec["bits"] == 16 else "pcm_s24le", "-ar", str(spec["rate"]), "-ac", "2", "-flush_packets", "1", "-f", "wav"]
    else:
        args += ["-c:a", "flac", "-compression_level", "5", "-ac", "2", "-sample_fmt", "s16" if spec["bits"] == 16 else "s32"]
        if spec["bits"] != 16:
            args += ["-bits_per_raw_sample", "24"]
        args += ["-flush_packets", "1", "-f", "flac"]
    args.append(out)
    return args


def remote_copy_args(path, kind, start, ffmpeg=None, out="pipe:1"):
    """A stream copy of a cached complete file from `start` seconds (no new encoding): how a seek is served from the cache."""
    args = ["nice", "-n", "10"] if shutil.which("nice") else []
    return args + [ffmpeg or DR.ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", "-ss", "%.3f" % start, "-i", path,
                   "-map", "0:a:0", "-c:a", "copy", "-flush_packets", "1", "-f", "ogg" if kind == "opus" else "flac", out]


def remote_safe_path(path, roots=None, exts=None):
    """The real path of a file when it lies inside one of the allowed folders (the music folder by default), symbolic
    links resolved, and is a regular file (with one of `exts` when given); else None."""
    real = os.path.realpath(path)
    for root in (roots or [MUSIC_ROOT]):
        root = os.path.realpath(root)
        if real.startswith(root + os.sep) and os.path.isfile(real):
            return real if exts is None or os.path.splitext(real)[1].lower() in exts else None
    return None


def remote_track_path(album, plan):
    """The file of a plan, checked to be inside the music folder (symbolic links resolved), or None."""
    return remote_safe_path(plan["path"])


REMOTE_IMAGES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def remote_image(path):
    """(real path, content type) of a picture the phone may be given: a thumbnail, a cover, an artist's picture, inside
    the folders the server keeps them in and a real image type; else (None, None). A raw file of another type is never sent."""
    if not path:
        return None, None
    real = remote_safe_path(path, [MUSIC_ROOT, COVERS_DIR, Artists.DIR, os.path.join(DATA_DIR, "thumbs")], REMOTE_IMAGES)
    return (real, REMOTE_IMAGES[os.path.splitext(real)[1].lower()]) if real else (None, None)


# ---------------------------------------------------------------- remote access (milestone 1)
# Reaching the library from outside the home network, from the Android app only. Nothing here touches the page's own
# server (port 8098): the remote listener is a separate server with its own tiny handler and a whitelist of exact
# paths. A device is a phone that paired at home: its key lives in the Android Keystore, the server signs a certificate
# for it, and every connection is mutual TLS (no certificate: a TLS alert and nothing else, no HTTP is ever read).
REMOTE_MAX_DEVICES = 10
REMOTE_IDLE_DAYS = 180
REMOTE_PAIR_WINDOW = 300          # seconds the pairing listener stays open
REMOTE_PAIR_TRIES = 5
REMOTE_PIN_TRIES = 5              # per source address
REMOTE_PIN_GLOBAL_TRIES = 20      # from all addresses together
REMOTE_LOOPBACK = ("127.0.0.1", "::1")
REMOTE_PIN_LOCK = 15 * 60
REMOTE_PIN_ITER = 200000
REMOTE_ADMIN_TOKEN_TTL = 15 * 60


_PAIR_NETS = {}


def remote_pair_networks(spec=None):
    """REMOTE_PAIR_NETWORKS: extra networks (CIDRs, comma-separated) the pairing listener accepts besides the home
    network, for the owner's own VPN (Tailscale: 100.64.0.0/10). Invalid entries are ignored with a log line; so are
    0.0.0.0/0, ::/0 and anything shorter than /8."""
    spec = ENV("REMOTE_PAIR_NETWORKS", "") if spec is None else spec
    if spec in _PAIR_NETS:
        return _PAIR_NETS[spec]
    nets = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            log("remote: REMOTE_PAIR_NETWORKS: ignoring invalid network", repr(part))
            continue
        if net.prefixlen < 8:
            log("remote: REMOTE_PAIR_NETWORKS: ignoring %s (shorter than /8)" % part)
            continue
        nets.append(net)
    _PAIR_NETS[spec] = nets
    return nets


def remote_pair_source_ok(ip):
    """May this source address pair? The home network (private, link-local, loopback) or a network listed in
    REMOTE_PAIR_NETWORKS."""
    if remote_private_address(ip):
        return True
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return any(a.version == n.version and a in n for n in remote_pair_networks())


def remote_private_address(ip):
    """True for a LAN source: private, link-local or loopback (not the public internet, not the 100.64/10 range)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_private or a.is_link_local or a.is_loopback


def remote_host_ok(host):
    """Host header of the admin API: an IP address, localhost, a name without dots (a LAN name), the usual local
    suffixes, this machine's own names, or one listed in REMOTE_ALLOWED_HOSTS. A public name pointing at the server
    (DNS rebinding) is refused."""
    host = str(host or "").strip().lower()
    if host.startswith("["):
        host = host[1:].split("]")[0]
    elif host.count(":") == 1:
        host = host.rsplit(":", 1)[0]
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    own = {socket.gethostname().lower(), urllib.parse.urlsplit(DLNA_BASE).hostname or "", str(APP_ADDRESS or "").lower()}
    own |= {x.strip().lower() for x in ENV("REMOTE_ALLOWED_HOSTS", "").split(",") if x.strip()}
    return (host == "localhost" or "." not in host or host in own
            or host.endswith((".local", ".lan", ".home.arpa", ".localdomain", ".internal")))


def remote_request_problem(method, headers):
    """Why an /api/remote request is refused before it is looked at (CSRF and DNS rebinding), or None."""
    if not remote_host_ok(headers.get("Host")):
        return "bad_host"
    origin = headers.get("Origin")
    if origin is not None and (origin.lower() == "null" or urllib.parse.urlsplit(origin).netloc.lower() != str(headers.get("Host") or "").lower()):
        return "bad_origin"
    if method == "POST" and not str(headers.get("Content-Type") or "").lower().startswith("application/json"):
        return "bad_content_type"
    return None


def remote_write_private(path, text):
    """A file only the service can read (0600), written atomically."""
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    tmp = "%s.%d.tmp" % (path, threading.get_ident())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class RemoteDevices:
    """The registry: the server's key and certificate, the device CA, the paired devices (public hashes only), the
    optional admin PIN. Everything is under DATA_DIR/remote (0700), files 0600. `now` can be replaced by the tests."""
    def __init__(self, folder, now=time.time):
        self.dir = folder
        self.now = now
        self.lock = threading.RLock()
        self.devices = []
        self.state = {}
        self.admin = {}
        self.tokens = {}
        self.ip_fails = {}
        self.ip_locks = {}
        self.inflight = {}
        self._flushed = 0
        self.load()

    def path(self, name):
        return os.path.join(self.dir, name)

    def load(self):
        with self.lock:
            self.devices = read_json_file(self.path("devices.json"), []) or []
            self.state = read_json_file(self.path("state.json"), {}) or {}
            self.admin = read_json_file(self.path("admin.json"), {}) or {}

    def save_devices(self):
        write_private(self.path("devices.json"), self.devices)
        self._flushed = self.now()

    def save_state(self):
        write_private(self.path("state.json"), self.state)

    # ---- identity
    @staticmethod
    def _key_from_pem(text):
        der = base64.b64decode("".join(l for l in text.splitlines() if not l.startswith("-----")))
        if der[:7] != b"\x30\x77\x02\x01\x01\x04\x20":
            raise ValueError("unexpected key layout")
        d = int.from_bytes(der[7:39], "big")
        if X509Lite.pub_of(d) is None:
            raise ValueError("bad key")
        return d

    @staticmethod
    def _der_from_pem(text):
        return base64.b64decode("".join(l for l in text.splitlines() if not l.startswith("-----")))

    def _read(self, name):
        with open(self.path(name), encoding="ascii") as f:
            return f.read()

    def ensure_identity(self):
        """Creates the device CA and the server key and certificate on the first use; renews the certificate (same
        key, so the phones' pin stays valid) when it has less than 60 days left."""
        with self.lock:
            os.makedirs(self.dir, mode=0o700, exist_ok=True)
            os.chmod(self.dir, 0o700)
            if not (os.path.isfile(self.path("device-ca.key")) and os.path.isfile(self.path("device-ca.crt")) and self.state.get("caCn")):
                d, cert, cn = X509Lite.new_ca(days=7300)
                remote_write_private(self.path("device-ca.key"), X509Lite.key_pem(d))
                remote_write_private(self.path("device-ca.crt"), X509Lite.pem("CERTIFICATE", cert))
                self.state["caCn"] = cn
                self.save_state()
            have_key = os.path.isfile(self.path("server.key"))
            if not (have_key and os.path.isfile(self.path("server.crt"))) or self.state.get("serverNotAfter", 0) < self.now() + 60 * 86400:
                d = self._key_from_pem(self._read("server.key")) if have_key else None
                d, cert = X509Lite.new_server(d=d, days=3650)
                if not have_key:
                    remote_write_private(self.path("server.key"), X509Lite.key_pem(d))
                remote_write_private(self.path("server.crt"), X509Lite.pem("CERTIFICATE", cert))
                self.state["serverNotAfter"] = int(self.now() + 3650 * 86400)
                self.save_state()

    def server_spki(self):
        """SHA-256 (hex) of the server certificate's public key: what the phones pin."""
        self.ensure_identity()
        return X509Lite.spki_sha256(self._der_from_pem(self._read("server.crt")))

    def ca_cert_b64(self):
        self.ensure_identity()
        return base64.b64encode(self._der_from_pem(self._read("device-ca.crt"))).decode()

    def server_context(self):
        """Port 8099: TLS 1.2 or later, forward-secret AEAD suites, a client certificate signed by the device CA."""
        self.ensure_identity()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")
        ctx.load_cert_chain(self.path("server.crt"), self.path("server.key"))
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(cadata=self._read("device-ca.crt"))
        return ctx

    def pairing_context(self):
        """The pairing listener: the same server certificate (the phone pins it), no client certificate."""
        self.ensure_identity()
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")
        ctx.load_cert_chain(self.path("server.crt"), self.path("server.key"))
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    # ---- devices
    def active(self):
        return [d for d in self.devices if not d.get("revoked")]

    def add_device(self, name, spki_der, ip, replace=""):
        """Signs a certificate for the phone's public key. ValueError("bad_spki"), RuntimeError("max_devices").
        `replace`: the id of the device entry this phone had (a re-pairing): it is revoked and does not use a new slot."""
        try:
            X509Lite.parse_spki(spki_der)
        except ValueError:
            raise ValueError("bad_spki")
        with self.lock:
            old = next((d for d in self.active() if replace and d["id"] == replace), None)
            if len(self.active()) - (1 if old else 0) >= REMOTE_MAX_DEVICES:
                raise RuntimeError("max_devices")
            self.ensure_identity()
            ca_d = self._key_from_pem(self._read("device-ca.key"))
            cert = X509Lite.issue_device(ca_d, self.state["caCn"], spki_der, days=3650)
            now = int(self.now())
            dev = {"id": os.urandom(8).hex(), "name": name, "certSha256": hashlib.sha256(cert).hexdigest(),
                   "spkiSha256": hashlib.sha256(spki_der).hexdigest(), "created": now, "lastSeen": now, "lastIp": ip,
                   "revoked": False}
            if old:
                old["revoked"] = True
                old["revokedAt"] = now
            self.devices.append(dev)
            self.save_devices()
            return dict(dev, replaced=old["id"] if old else None), cert

    def _expired(self, dev):
        return self.now() - (dev.get("lastSeen") or dev.get("created") or 0) > REMOTE_IDLE_DAYS * 86400

    def authorize(self, cert_der, ip):
        """The device that owns this certificate, or None (unknown, revoked, or idle for more than 180 days)."""
        h = hashlib.sha256(cert_der).hexdigest()
        with self.lock:
            for dev in self.devices:
                if dev["certSha256"] == h:
                    if dev.get("revoked") or self._expired(dev):
                        return None
                    return self._touch(dev, ip)
        return None

    def check(self, device_id, ip=None):
        """Re-checks a device between two requests of a kept-alive connection."""
        with self.lock:
            for dev in self.devices:
                if dev["id"] == device_id:
                    if dev.get("revoked") or self._expired(dev):
                        return None
                    return self._touch(dev, ip)
        return None

    def _touch(self, dev, ip):
        now = int(self.now())
        dev["lastSeen"] = now
        if ip:
            dev["lastIp"] = ip
        if now - self._flushed > 600:        # the disk is written at most every 10 minutes for this
            self.save_devices()
        return dict(dev)

    def rename(self, device_id, name):
        with self.lock:
            for dev in self.active():
                if dev["id"] == device_id:
                    dev["name"] = name
                    self.save_devices()
                    return True
        return False

    def revoke(self, device_id):
        with self.lock:
            for dev in self.active():
                if dev["id"] == device_id:
                    dev["revoked"] = True
                    dev["revokedAt"] = int(self.now())
                    self.save_devices()
                    return True
        return False

    def reset(self):
        """Forgets everything (keys, certificates, devices): every phone has to pair again. The PIN stays."""
        with self.lock:
            for name in ("server.key", "server.crt", "device-ca.key", "device-ca.crt", "devices.json"):
                try:
                    os.unlink(self.path(name))
                except OSError:
                    pass
            self.devices = []
            self.state = {k: v for k, v in self.state.items() if k.startswith("pin")}
            if self.state:
                self.save_state()
            else:
                try:
                    os.unlink(self.path("state.json"))
                except OSError:
                    pass

    # ---- the optional admin PIN (protects the Remote access panel)
    def _sync_admin(self):
        """admin.json deleted (or added) behind our back is taken into account: deleting it is the recovery from a
        forgotten PIN (it needs access to the server's data folder)."""
        exists = os.path.exists(self.path("admin.json"))
        if self.admin.get("hash") and not exists:
            self.admin = {}
            self.tokens.clear()
            self.ip_fails.clear()
            self.ip_locks.clear()
            self.state.pop("pinFails", None)
            self.state.pop("pinLockedUntil", None)
        elif not self.admin.get("hash") and exists:
            self.admin = read_json_file(self.path("admin.json"), {}) or {}

    def pin_set(self):
        self._sync_admin()
        return bool(self.admin.get("hash"))

    def pin_store(self, pin):
        pin = str(pin or "")
        if not 4 <= len(pin) <= 64:
            raise ValueError("bad_pin")
        salt = os.urandom(16)
        digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, REMOTE_PIN_ITER).hex()
        with self.lock:
            self.admin = {"salt": salt.hex(), "iter": REMOTE_PIN_ITER, "hash": digest}
            write_private(self.path("admin.json"), self.admin)
            self.tokens.clear()

    def pin_clear(self):
        with self.lock:
            self.admin = {}
            try:
                os.unlink(self.path("admin.json"))
            except OSError:
                pass
            self.state.pop("pinFails", None)
            self.state.pop("pinLockedUntil", None)
            self.ip_fails.clear()
            self.ip_locks.clear()
            self.tokens.clear()

    def pin_locked_for(self, ip=None):
        """Seconds left of the lock that applies to this source: its own (5 wrong tries) or the global one (20 wrong
        tries from anywhere), which loopback (someone at the server itself) is exempt from."""
        now = self.now()
        left = int(self.ip_locks.get(ip or "", 0) - now)
        if ip not in REMOTE_LOOPBACK:
            left = max(left, int(self.state.get("pinLockedUntil", 0) - now))
        return max(0, left)

    def pin_verify(self, pin, ip=None):
        """(token, None) when right; (None, "pin_locked"/"bad_pin") otherwise. 5 wrong tries from one source lock it
        for 15 minutes; 20 from all sources lock everyone (but loopback). The slow hash runs outside the lock; a try in
        progress counts as a failure for the limits, so parallel guesses cannot get past them."""
        ip = ip or ""
        with self.lock:
            if not self.pin_set():
                return self.new_token(), None
            if self.pin_locked_for(ip):
                return None, "pin_locked"
            now = self.now()
            q = self.ip_fails.setdefault(ip, collections.deque())
            while q and q[0] < now - REMOTE_PIN_LOCK:
                q.popleft()
            if len(q) + self.inflight.get(ip, 0) >= REMOTE_PIN_TRIES:
                return None, "pin_locked"
            if ip not in REMOTE_LOOPBACK and self.state.get("pinFails", 0) + sum(self.inflight.values()) >= REMOTE_PIN_GLOBAL_TRIES:
                return None, "pin_locked"
            self.inflight[ip] = self.inflight.get(ip, 0) + 1
            salt, iters, want = bytes.fromhex(self.admin["salt"]), int(self.admin.get("iter", REMOTE_PIN_ITER)), self.admin["hash"]
            if len(self.ip_fails) > 512:
                self._prune_pin(now)
        got = hashlib.pbkdf2_hmac("sha256", str(pin or "").encode(), salt, iters).hex()
        with self.lock:
            self.inflight[ip] -= 1
            if not self.inflight[ip]:
                del self.inflight[ip]
            now = self.now()
            if hmac.compare_digest(got, want):
                self.ip_fails.pop(ip, None)
                self.ip_locks.pop(ip, None)
                if self.state.get("pinFails"):
                    self.state["pinFails"] = 0
                    self.save_state()
                return self.new_token(), None
            q = self.ip_fails.setdefault(ip, collections.deque())
            q.append(now)
            if len(q) >= REMOTE_PIN_TRIES:
                self.ip_locks[ip] = now + REMOTE_PIN_LOCK
                q.clear()
            self.state["pinFails"] = self.state.get("pinFails", 0) + 1
            if self.state["pinFails"] >= REMOTE_PIN_GLOBAL_TRIES:
                self.state["pinFails"] = 0
                self.state["pinLockedUntil"] = now + REMOTE_PIN_LOCK
            self.save_state()
            return None, "pin_locked" if self.pin_locked_for(ip) else "bad_pin"

    def _prune_pin(self, now):
        for ip in [k for k, q in self.ip_fails.items() if not q or q[-1] < now - REMOTE_PIN_LOCK]:
            del self.ip_fails[ip]
        for ip in [k for k, t in self.ip_locks.items() if t < now]:
            del self.ip_locks[ip]

    def new_token(self):
        now = self.now()
        for t in [t for t, exp in self.tokens.items() if exp < now]:
            del self.tokens[t]
        if len(self.tokens) >= 16:
            del self.tokens[min(self.tokens, key=self.tokens.get)]
        tok = secrets.token_hex(24)
        self.tokens[tok] = now + REMOTE_ADMIN_TOKEN_TTL
        return tok

    def unlocked(self, token):
        """No PIN set, or a valid (and still fresh) token; a valid token is kept alive by its use."""
        with self.lock:
            if not self.pin_set():
                return True
            exp = self.tokens.get(str(token or ""))
            if not exp or exp < self.now():
                return False
            self.tokens[token] = self.now() + REMOTE_ADMIN_TOKEN_TTL
            return True


class RemoteTlsServer(ThreadingHTTPServer):
    """A TLS listener whose handshake runs in the connection's own thread (a slow or silent client never blocks accept),
    with connection limits and a ban for addresses that keep failing it. Subclasses say who may connect (`allow`) and
    what the connection is once the handshake is done (`identify`)."""
    daemon_threads = True
    request_queue_size = 32
    max_total = 32
    max_per_ip = 3
    handshake_timeout = 10
    idle_timeout = 60
    max_lifetime = None      # seconds a whole connection may last (the pairing listener: a slow client is cut off)
    fail_limit = 10          # handshake failures in 10 minutes ...
    ban_seconds = 3600       # ... ban the address for an hour
    table_cap = 4096         # entries of the failure, ban and log tables

    def __init__(self, address, handler, ctx, now=time.time):
        self.ctx = ctx
        self.now = now
        self.lock = threading.Lock()
        self.count = collections.Counter()
        self.total = 0
        self.fails = {}
        self.banned = {}
        self.logged = {}
        self.conns = {}          # socket -> device id
        self.pruned = self.now()
        self._stopped = threading.Event()
        self._thread = threading.Thread()
        super().__init__(address, handler)

    def allow(self, ip):
        return True

    def identify(self, ssock, ip):
        return True

    quiet_until = 0          # the server's own check of its published port: its handshake failure is not held against anyone

    def note_failure(self, ip, why):
        now = self.now()
        if time.time() < self.quiet_until:
            return
        with self.lock:
            q = self.fails.setdefault(ip, collections.deque())
            q.append(now)
            while q and q[0] < now - 600:
                q.popleft()
            if len(q) >= self.fail_limit:
                self.banned[ip] = now + self.ban_seconds
                q.clear()
            if self.logged.get(ip, 0) < now - 3600:       # one line per address per hour
                self.logged[ip] = now
                log("remote: TLS refused from %s (%s)" % (ip, why))

    def prune(self, now=None):
        """Forgets what no longer matters (expired bans, empty or old failure lists, log marks older than an hour) and
        keeps each table under table_cap entries (the oldest go first)."""
        now = now or self.now()
        with self.lock:
            self.pruned = now
            for ip in [k for k, t in self.banned.items() if t <= now]:
                del self.banned[ip]
            for ip in [k for k, q in self.fails.items() if not q or q[-1] < now - 600]:
                del self.fails[ip]
            for ip in [k for k, t in self.logged.items() if t < now - 3600]:
                del self.logged[ip]
            for table, key in ((self.fails, lambda k: self.fails[k][-1]), (self.banned, lambda k: self.banned[k]), (self.logged, lambda k: self.logged[k])):
                if len(table) > self.table_cap:
                    for k in sorted(table, key=key)[:len(table) - self.table_cap]:
                        del table[k]

    def verify_request(self, request, client_address):
        ip = client_address[0]
        now = self.now()
        if now - self.pruned > 60:
            self.prune(now)
        with self.lock:
            if self.banned.get(ip, 0) > now:
                return False
            if self.total >= self.max_total or self.count[ip] >= self.max_per_ip:
                return False
            if not self.allow(ip):
                return False
            self.total += 1
            self.count[ip] += 1
        return True

    def serve(self):
        self.timeout = 0.5
        while not self._stopped.is_set():
            self.handle_request()

    def start(self):
        self._thread = threading.Thread(target=self.serve, daemon=True)
        self._thread.start()

    def stop(self):
        self._stopped.set()
        self._thread.join(3)
        self.server_close()

    def process_request_thread(self, request, client_address):
        ip = client_address[0]
        sock = request
        shaken = False
        cut = None
        if self.max_lifetime:
            def cut_off():
                for s_ in (sock, request):
                    try:
                        s_.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
            cut = threading.Timer(self.max_lifetime, cut_off)
            cut.daemon = True
            cut.start()
        try:
            sock = self.ctx.wrap_socket(request, server_side=True, do_handshake_on_connect=False)
            sock.settimeout(self.handshake_timeout)
            sock.do_handshake()
            shaken = True
            sock.settimeout(self.idle_timeout)
            who = self.identify(sock, ip)
            if who is None:
                self.note_failure(ip, "unknown device")
                return
            sock._oum = who
            self.finish_request(sock, client_address)
        except (ssl.SSLError, OSError, ValueError) as ex:
            if not shaken:
                self.note_failure(ip, type(ex).__name__)
        except Exception:                                 # noqa: BLE001 - one connection never takes the listener down
            self.handle_error(sock, client_address)
        finally:
            if cut:
                cut.cancel()
            with self.lock:
                self.conns.pop(sock, None)
                self.total -= 1
                self.count[ip] -= 1
                if self.count[ip] <= 0:
                    del self.count[ip]
            try:
                sock.close()
            except OSError:
                pass
            if sock is not request:
                try:
                    request.close()
                except OSError:
                    pass

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError, ssl.SSLError)):
            return
        log("remote: handler failed:", repr(sys.exc_info()[1]))

    def close_device(self, device_id):
        """Closes the live connections of a device (revoked)."""
        with self.lock:
            socks = [s for s, d in self.conns.items() if d == device_id]
        for s in socks:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class RemoteLimiter:
    """A token bucket per key (the device): `rate` tokens a second, up to `burst`."""
    def __init__(self, now, rate, burst):
        self.now, self.rate, self.burst = now, rate, burst
        self.lock = threading.Lock()
        self.buckets = {}

    def take(self, key, cost=1.0):
        t = self.now()
        with self.lock:
            tokens, last = self.buckets.get(key, (self.burst, t))
            tokens = min(self.burst, tokens + max(0.0, t - last) * self.rate)
            ok = tokens >= cost
            self.buckets[key] = (tokens - cost if ok else tokens, t)
            if len(self.buckets) > 256:
                for k in [k for k, (_v, last_) in self.buckets.items() if t - last_ > 3600]:
                    del self.buckets[k]
            return ok


PHONE_DIAG_LIMITER = RemoteLimiter(time.time, 5 / 3600.0, 5.0)         # /api/phone/diag on the plain port: 5 an hour per client address

REMOTE_INPUT_FAST = ["-probesize", "32", "-analyzeduration", "0"]   # the format is known: no probing (-fflags +nobuffer drops the first samples)
DST_PCM_RATE = 352800                      # what ffmpeg's DST decoder makes: float PCM at 2822400 / 8 Hz, 4704 samples a frame


class SacdFeed:
    """Feeds ffmpeg with one SACD track, from the disc image, without writing the disc's sound anywhere but where ffmpeg
    reads it. Plain DSD: a DSF stream synthesised on ffmpeg's stdin (the spike's finding: a DSDIFF cannot be read from a
    pipe). DST: ffmpeg's DST decoder cannot use several threads, but DST frames are independent, so the track is cut into
    segments (small ones first, so that the sound starts at once), each decoded by its own ffmpeg from a small complete
    DSDIFF file (no growing file, no wait for it to grow) into float PCM, and the segments are handed in order to the
    main ffmpeg's stdin. A segment also holds the frame before it, whose sound is dropped: the DSD-to-PCM filter starts
    from the previous frame's bits, so the joins are exact. Frame n of the track is the seek point (`first`), from the
    frame index."""
    index_memo, index_lock = {}, threading.Lock()
    SEGMENTS = (19, 38, 75)                   # frames in the first segments (0.25 s, 0.5 s, 1 s), then SEGMENT_FRAMES each
    SEGMENT_FRAMES = 150                      # 2 s
    FRAME_BYTES = 4704                        # of one channel (DSD), and PCM samples of one channel, a frame

    @staticmethod
    def threads():
        """Segment decoders at once: REMOTE_DST_THREADS, else 3 (fewer on a machine with few cores)."""
        try:
            n = int(ENV("REMOTE_DST_THREADS", "") or 0)
        except ValueError:
            n = 0
        return max(1, min(8, n if n > 0 else min(3, (os.cpu_count() or 2) - 1)))

    def __init__(self, path, area, n, first, tmp_dir, ffmpeg=None):
        self.path, self.area, self.n, self.first, self.tmp_dir = path, area, n, first, tmp_dir
        self.ffmpeg = ffmpeg
        self.frames_fed = 0
        self.done = False                    # every frame of the track was handed to ffmpeg
        self.error = None
        self.procs = set()
        self.lock = threading.Lock()
        self.thread = None
        img = SacdImage(path)
        try:
            a = img.area(area)
            if not a or not 0 < n <= len(a["tracks"]):
                raise ValueError("no such track")
            self.channels, self.dst = a["channels"], a["dst"]
            self.start, self.length = a["tracks"][n - 1]
        finally:
            img.close()

    @classmethod
    def index(cls, path, area, n):
        """The frame index of a track (memory only; a scan reads the track once: about a second per 100 MB)."""
        st = os.stat(path)
        key = (path, st.st_size, int(st.st_mtime), area, n)
        with cls.index_lock:
            if key in cls.index_memo:
                return cls.index_memo[key]
        img = SacdImage(path)
        try:
            a = img.area(area)
            start, length = a["tracks"][n - 1]
            idx = img.frame_index(start, length)
        finally:
            img.close()
        with cls.index_lock:
            if len(cls.index_memo) > 64:
                cls.index_memo.clear()
            cls.index_memo[key] = idx
        return idx

    def prepare(self, estimate_frames):
        """Returns ffmpeg's input arguments (the sound comes on its stdin); the feed itself starts with `run`."""
        self.estimate = estimate_frames
        if self.dst:
            return REMOTE_INPUT_FAST + ["-f", "f32le", "-ar", str(DST_PCM_RATE), "-ac", str(self.channels), "-i", "pipe:0"]
        return REMOTE_INPUT_FAST + ["-f", "dsf", "-i", "pipe:0"]

    def frames(self, img):
        if self.first > 0:
            idx = self.index(self.path, self.area, self.n)
            if self.first < len(idx):
                return img.frames_from(self.start, self.length, idx, self.first)
        return img.frames(self.start, self.length)

    def segments(self, frames):
        """(frames, preroll) for each segment, in order: the frames of the segment, preceded by the last frame of the one
        before (`preroll` 1) except for the first segment. A track that is one segment long is one segment."""
        sizes = list(self.SEGMENTS)
        prev, batch, preroll = None, [], 0
        for frame in frames:
            batch.append(frame)
            if len(batch) >= (sizes[0] if sizes else self.SEGMENT_FRAMES):
                if sizes:
                    sizes.pop(0)
                yield ([prev] if prev is not None else []) + batch, 1 if prev is not None else 0
                prev, batch = batch[-1], []
        if batch:
            yield ([prev] if prev is not None else []) + batch, 1 if prev is not None else 0

    def write_segment(self, data):
        """The segment's small DSDIFF file: in RAM (/dev/shm) when it fits, else (no such folder, or ENOSPC while writing:
        a container with a small /dev/shm) in the conversion's tmp folder. Returns the path."""
        for folder in ("/dev/shm", self.tmp_dir):
            try:
                fd, tmp = tempfile.mkstemp(prefix="oum-seg-", suffix=".dff", dir=folder)
            except OSError:
                continue
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                return tmp
            except OSError:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                if folder == self.tmp_dir:
                    raise
        raise OSError("no room for a DST segment")

    def decode_segment(self, frames, preroll):
        """The float PCM of a segment's frames (the preroll frame's sound removed), made by one ffmpeg from a small
        complete DSDIFF file. Raises OSError when ffmpeg fails or gives the wrong amount of sound."""
        data = dff(self.channels, True, frames)
        tmp = self.write_segment(data)
        try:
            args = ["nice", "-n", "10"] if shutil.which("nice") else []
            args += [self.ffmpeg or DR.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "1"] + REMOTE_INPUT_FAST
            args += ["-f", "iff", "-i", tmp, "-map", "0:a:0", "-c:a", "pcm_f32le", "-f", "f32le", "pipe:1"]
            if self.stop_requested:
                raise OSError("stopped")
            proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            with self.lock:
                self.procs.add(proc)
            try:
                out = proc.stdout.read()
                rc = proc.wait()
            finally:
                with self.lock:
                    self.procs.discard(proc)
                proc.stdout.close()
            per_frame = self.FRAME_BYTES * self.channels * 4
            if rc != 0 or len(out) != per_frame * len(frames):
                raise OSError("DST decoder gave %d bytes for %d frames (rc %s)" % (len(out), len(frames), rc))
            return out[per_frame * preroll:]
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def run_dst(self, img, stdin):
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=self.threads(), thread_name_prefix="dst")
        pending = collections.deque()
        try:
            def drain():
                frames_n, fut = pending.popleft()
                stdin.write(fut.result())
                self.frames_fed += frames_n
            for frames, preroll in self.segments(self.frames(img)):
                if self.stop_requested:
                    return False
                pending.append((len(frames) - preroll, pool.submit(self.decode_segment, frames, preroll)))
                while len(pending) > self.threads() + 1:
                    drain()
            while pending:
                drain()
            return True
        finally:
            self.kill_procs()
            pool.shutdown(wait=False, cancel_futures=True)

    def kill_procs(self):
        with self.lock:
            procs = list(self.procs)
        for proc in procs:
            try:
                proc.kill()
            except OSError:
                pass

    def run(self, stdin):
        """Thread body: hands the sound over until the end of the track or until ffmpeg goes away."""
        img = None
        try:
            img = SacdImage(self.path)
            if self.dst:
                if not self.run_dst(img, stdin):
                    return
            else:
                stdin.write(dsf_stream_header(self.channels, self.estimate))
                counted = 0

                def counting():
                    nonlocal counted
                    for frame in self.frames(img):
                        counted += 1
                        self.frames_fed = counted
                        yield frame
                for block in dsf_stream_blocks(self.channels, counting()):
                    stdin.write(block)
            self.done = True
        except (BrokenPipeError, ValueError, OSError) as ex:
            if not self.stop_requested:
                self.error = repr(ex)
        finally:
            if img:
                img.close()
            try:
                stdin.close()
            except OSError:
                pass

    stop_requested = False

    def cleanup(self):
        self.stop_requested = True
        self.kill_procs()


class RemoteJob:
    """One ffmpeg run that writes a `.part` file while readers follow it. Cached jobs end as `<key>.flac|.ogg`; the
    others (a seek) vanish when done."""
    def __init__(self, job_id, part, final, plan, spec, device_id, keep, start):
        self.id, self.part, self.final = job_id, part, final
        self.plan, self.spec, self.device_id, self.keep, self.start = plan, spec, device_id, keep, start
        self.state = "running"                # running | done | failed
        self.proc = None
        self.feed = None
        self.readers = 0
        self.began = time.time()
        self.ended = None
        self.slot = None
        self.pinned = None                    # a cached file this run copies from
        self.dl = False                       # made for a phone's download (not a prefetch)

    @property
    def duration(self):
        return max(0.0, float(self.plan.get("duration") or 0) - self.start)

    out_seconds = None                         # seconds of sound ffmpeg has written (its -progress report)

    def progress_seconds(self):
        """Seconds of sound written so far, or None when ffmpeg has not said."""
        return self.out_seconds

    def progress(self):
        """0..1: the fraction of the track made."""
        if self.state == "done":
            return 1.0
        d = self.duration
        if not d:
            return 0.0
        p = self.progress_seconds()
        if p is not None:
            return min(0.99, p / d)
        try:
            size = os.path.getsize(self.part)
        except OSError:
            return 0.0
        return min(0.99, size / max(1.0, d * remote_bytes_per_second(self.spec)))

    def realtime(self):
        """Seconds of sound written per second of work (None before there is anything to say)."""
        p = self.progress_seconds()
        t = (self.ended or time.time()) - self.began
        if p is None or p <= 0 or (t < 0.5 and not self.ended):
            return None
        return p / max(t, 0.01)


REMOTE_PREFETCH_RT = 2.0           # a prefetch waits while a DST conversion of the device runs slower than this ...
REMOTE_PREFETCH_AHEAD = 60.0       # ... unless that conversion is this many seconds ahead of the playing position
REMOTE_GATE_RT = 1.1               # a conversion at least this fast (sound seconds per second) starts playing once REMOTE_GATE_BUFFER is made
REMOTE_GATE_BUFFER = 3.0           # seconds of sound made before a fast enough conversion is sent


def remote_prebuffer_ready(rt, made, total):
    """May a live SACD conversion start being sent? `rt`: measured speed (None: not known yet), `made`: seconds of sound
    made, `total`: the length. From REMOTE_GATE_RT on, a few seconds are enough; slower ones wait for a head start that
    keeps the rest of the track from catching up with the decoder (the shortfall over the whole track, plus a margin)."""
    if rt is None:
        return False
    if rt >= REMOTE_GATE_RT:
        return made >= min(REMOTE_GATE_BUFFER, total)
    need = total * max(0.0, 1.05 - rt) + REMOTE_GATE_BUFFER
    return made >= min(need, total)


def remote_bytes_per_second(spec):
    """About how many bytes a second of the delivered sound takes (for an estimate while the file grows)."""
    if spec["kind"] == "opus":
        return spec["bitrate"] / 8.0
    return (spec["rate"] or 44100) * (spec["bits"] or 16) / 8.0 * (spec["channels"] or 2) * 0.6


class RemoteCache:
    """DATA_DIR/remote/cache: the transcodes, `<sha1>.flac|.ogg` once complete, `.part` while an ffmpeg run writes them.
    Key = sha1(relpath|size|mtime|area|track|level|pipeline). Least recently used files go first when the folder
    passes `cap` bytes, never one that a reader holds or that is still being written."""
    EXT = {"flac": ".flac", "opus": ".ogg"}

    def __init__(self, folder, cap=None, now=time.time):
        self.dir = folder
        self.tmp = os.path.join(os.path.dirname(folder), "tmp")
        self.cap = int(cap if cap is not None else float(ENV("REMOTE_CACHE_MB", "5120") or 5120) * 1048576)
        self.now = now
        self.lock = threading.RLock()
        self.jobs = {}                         # job id -> RemoteJob (running)
        self.pins = {}                         # path -> readers
        for d in (self.dir, self.tmp):
            try:
                os.makedirs(d, mode=0o700, exist_ok=True)
            except OSError as ex:
                log("remote: cache folder", d, repr(ex))
        for d in (self.dir, self.tmp):         # leftovers of an earlier run
            try:
                for name in os.listdir(d):
                    if name.endswith((".part", ".dff")):
                        os.remove(os.path.join(d, name))
            except OSError:
                pass

    @staticmethod
    def key(plan, spec):
        try:
            st = os.stat(plan["path"])
            sig = "%d|%d" % (st.st_size, int(st.st_mtime))
        except OSError:
            sig = "?"
        rel = os.path.relpath(plan["path"], MUSIC_ROOT)
        raw = "|".join(str(x) for x in (rel, sig, plan.get("area") or "", plan.get("track") or 0, spec["level"], REMOTE_PIPELINE,
                                        spec["kind"], spec["rate"], spec["bits"]))
        return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()

    def final_path(self, key, spec):
        return os.path.join(self.dir, key + self.EXT[spec["kind"]])

    def complete(self, key, spec):
        """The path of the finished file (and its use is noted for the LRU), or None."""
        path = self.final_path(key, spec)
        try:
            if os.path.getsize(path) > 0:
                os.utime(path, None)
                return path
        except OSError:
            pass
        return None

    def pin(self, path):
        with self.lock:
            self.pins[path] = self.pins.get(path, 0) + 1

    def unpin(self, path):
        with self.lock:
            n = self.pins.get(path, 0) - 1
            if n > 0:
                self.pins[path] = n
            else:
                self.pins.pop(path, None)

    def size(self):
        total = 0
        try:
            for name in os.listdir(self.dir):
                try:
                    total += os.path.getsize(os.path.join(self.dir, name))
                except OSError:
                    pass
        except OSError:
            pass
        return total

    def evict(self):
        """Removes the least recently used complete files until the folder fits in the cap. Returns how many went."""
        with self.lock:
            files = []
            try:
                names = os.listdir(self.dir)
            except OSError:
                return 0
            for name in names:
                if not name.endswith((".flac", ".ogg")):
                    continue
                path = os.path.join(self.dir, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                files.append((st.st_mtime, st.st_size, path))
            live_parts = sum(os.path.getsize(j.part) for j in self.jobs.values() if os.path.exists(j.part))
            total = sum(f[1] for f in files) + live_parts
            gone = 0
            for _m, size, path in sorted(files):
                if total <= self.cap:
                    break
                if self.pins.get(path):
                    continue
                try:
                    os.remove(path)
                except OSError:
                    continue
                total -= size
                gone += 1
            return gone

    def attach_or_start(self, streams, device_id, plan, spec, start, keep, caps, reader=False, defer=False, download=False):
        """`reader`: the caller will read the job (it is counted as a reader from here; `reader_out` ends that).
        ("file", path) when the complete transcode exists and the start is 0, else ("job", RemoteJob) running or just
        started, else ("busy", None) or ("error", None), or ("wait", None) when `defer` and a DST conversion of this device
        is too slow to share the processor (a prefetch must not starve the track being played). A seek (start > 0) gets its own uncached run, from a copy of the
        cached file when there is one. `download`: a phone's download of the file, not a prefetch: it does not count as the device's
        one prefetch (the player's prefetch must never answer "busy" because of it), one download at a time per device, and it
        gives its place to a track being played or prefetched."""
        key = self.key(plan, spec)
        with self.lock:
            done = self.complete(key, spec)
            cached = start == 0
            if done and cached:
                return "file", done
            job_id = key if cached else "%s.t%d" % (key, int(start * 1000))
            job = self.jobs.get(job_id)
            if job and job.state == "running":
                if keep:
                    job.keep = True
                if reader:
                    job.readers += 1
                return "job", job
            if defer and plan["mode"] == "sacd" and self.dst_starving(device_id, job_id):
                return "wait", None
            if keep and not reader and self.idle_keeps(device_id, download):
                return "busy", None                  # one prefetch at a time per device: skips must always find a free slot
            if plan["mode"] == "sacd" and plan.get("dst") and self.dst_runs() >= self.dst_max():
                if not (reader and self.drop_idle_keep(streams, device_id, dst=True)) or self.dst_runs() >= self.dst_max():
                    return "busy", None                  # a DST conversion keeps tens of MB of decoded sound in flight: a few at a time
            slot = streams.reserve(device_id)
            if slot is None and reader:
                while slot is None and self.drop_idle_keep(streams, device_id):
                    slot = streams.reserve(device_id)       # a phone that wants to play beats a prefetch nobody reads yet
            elif slot is None and keep and not download:
                while slot is None and self.drop_idle_keep(streams, device_id, only_download=True):
                    slot = streams.reserve(device_id)       # the player's prefetch beats a download
            if slot is None:
                return "busy", None
            part = os.path.join(self.dir, job_id + ".part")
            final = self.final_path(key, spec) if cached else None
            job = RemoteJob(job_id, part, final, plan, spec, device_id, keep, start)
            job.slot = slot
            job.dl = bool(download)
            try:
                self.launch(job, streams, done, caps)
            except (OSError, ValueError, KeyError, RuntimeError) as ex:
                log("remote: cannot start the conversion of %s: %s" % (os.path.basename(plan["path"]), repr(ex)))
                streams.release(slot)
                try:
                    os.remove(part)
                except OSError:
                    pass
                return "error", None
            self.jobs[job_id] = job
            if reader:
                job.readers += 1                 # counted before the lock goes: the run cannot end unseen between the two calls
            return "job", job

    def idle_keeps(self, device_id, download=False):
        """The running prepare jobs of this device that nobody reads (`download`: the downloads, else the prefetches)."""
        return [j for j in self.jobs.values() if j.device_id == device_id and j.keep and j.readers <= 0 and j.state == "running"
                and bool(j.dl) == bool(download)]

    def running(self, plan, spec):
        """Is the conversion of this track at this level running now (a poll for it costs nothing)?"""
        with self.lock:
            job = self.jobs.get(self.key(plan, spec))
            return bool(job and job.state == "running")

    def dst_runs(self):
        """DST conversions running now (the processor and the memory they take are what is limited)."""
        return sum(1 for j in self.jobs.values() if j.state == "running" and j.feed is not None and j.feed.dst and j.proc is not None
                   and j.proc.poll() is None)

    @staticmethod
    def dst_max():
        """REMOTE_DST_MAX DST conversions at once for all phones (default 2): each holds up to (REMOTE_DST_THREADS + 2) decoded
        2-second segments (about 17 MB each for six channels) and as many small DSDIFF files in /dev/shm."""
        try:
            n = int(ENV("REMOTE_DST_MAX", "") or 0)
        except ValueError:
            n = 0
        return max(1, min(8, n if n > 0 else 2))

    def drop_idle_keep(self, streams, device_id, dst=False, only_download=False):
        """Stops one prepare job nobody reads (this device's first, downloads before prefetches, else any) and frees its
        slot; False when there is none. `dst`: only a DST conversion will do. `only_download`: this device's downloads only."""
        mine = self.idle_keeps(device_id, True) + ([] if only_download else self.idle_keeps(device_id))
        others = [] if only_download else [j for j in self.jobs.values() if j.device_id != device_id and j.keep and j.readers <= 0 and j.state == "running"]
        for j in mine + others:
            if j.slot is None or (dst and not (j.feed is not None and j.feed.dst)):
                continue
            j.keep = False
            log("remote: a prefetch gives its place to a track being played (%s)" % os.path.basename(j.plan["path"]))
            streams.release(j.slot)
            return True
        return False

    def dst_starving(self, device_id, exclude=None, now=None):
        """True when a DST conversion of this device runs below REMOTE_PREFETCH_RT times real time and is not yet
        REMOTE_PREFETCH_AHEAD seconds ahead of the playing position (taken as the time since it began): another
        conversion started now would slow it down."""
        now = now or time.time()
        for j in list(self.jobs.values()):
            if j.id == exclude or j.device_id != device_id or j.state != "running" or not j.feed or not j.feed.dst:
                continue
            rt = j.realtime()
            if rt is not None and rt >= REMOTE_PREFETCH_RT:
                continue
            if (j.progress_seconds() or 0) - (now - j.began) >= REMOTE_PREFETCH_AHEAD:
                continue
            return True
        return False

    def launch(self, job, streams, copy_from, caps):
        plan, spec = job.plan, job.spec
        try:
            os.remove(job.part)
        except OSError:
            pass
        open(job.part, "wb").close()
        stdin = subprocess.DEVNULL
        if copy_from:                                   # a seek in a finished file: no new encoding
            self.pin(copy_from)
            job.pinned = copy_from
            args = remote_copy_args(copy_from, spec["kind"], job.start, out=job.part)
        elif plan["mode"] == "sacd":
            first = int(round(job.start * 75))
            job.feed = SacdFeed(plan["path"], plan["area"], plan["track"], first, self.tmp, DR.ffmpeg)
            nframes = max(1, int(round(float(plan.get("duration") or 0) * 75)) - first)      # the table of contents says exactly
            inp = job.feed.prepare(nframes)
            args = remote_convert_args(plan, 0.0, spec=spec, out=job.part, inp=inp, caps=caps)
            stdin = subprocess.PIPE
        else:
            args = remote_convert_args(plan, job.start, spec=spec, out=job.part, caps=caps)
        try:
            proc = subprocess.Popen(args, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            if job.feed:
                job.feed.cleanup()
            if job.pinned:
                self.unpin(job.pinned)
            raise
        job.proc = proc
        streams.attach(job.slot, proc)
        threading.Thread(target=self.read_progress, args=(job, proc), daemon=True).start()
        if job.feed:
            job.feed.thread = threading.Thread(target=job.feed.run, args=(proc.stdin,), daemon=True)
            job.feed.thread.start()
        threading.Thread(target=self.watch, args=(job, streams), daemon=True).start()

    @staticmethod
    def read_progress(job, proc):
        """ffmpeg's `-progress` lines on its stdout (out_time_us=...): how much sound is written. Ends with the process."""
        try:
            for line in proc.stdout:
                if line.startswith(b"out_time_us="):
                    try:
                        job.out_seconds = int(line[12:]) / 1e6
                    except ValueError:
                        pass
        except (OSError, ValueError):
            pass

    def watch(self, job, streams):
        """Waits for ffmpeg, then files the result: complete -> final name, else gone."""
        proc = job.proc
        rc = proc.wait()
        try:
            proc.stdout.close()
        except OSError:
            pass
        feed = job.feed
        if feed:
            feed.stop_requested = True
            if feed.thread:
                feed.thread.join(10)
        ok = rc == 0 and os.path.exists(job.part) and os.path.getsize(job.part) > 0
        if ok and feed and not feed.done:
            ok = False                                   # ffmpeg ended before the disc was read to its end
            log("remote: SACD conversion of %s stopped early (%s)" % (os.path.basename(job.plan["path"]), feed.error or "ffmpeg gave up waiting"))
        job.ended = time.time()
        with self.lock:
            if ok and job.final:
                try:
                    os.replace(job.part, job.final)
                except OSError:
                    ok = False
            job.state = "done" if ok else "failed"
            self.jobs.pop(job.id, None)
            if not (ok and job.final) and not (ok and job.readers > 0):
                self.drop_part(job)                       # failed, or an uncached run nobody reads: gone (readers hold it open)
            if job.pinned:
                self.unpin(job.pinned)
        if feed:
            feed.cleanup()
            rt = job.realtime()
            if ok and rt:
                log("remote: SACD %s track %s (%s, %s ch) -> %s: %.1f s of sound in %.1f s = %.1fx real time" % (
                    job.plan.get("area"), job.plan.get("track"), "DST" if feed.dst else "DSD", feed.channels, job.spec["kind"],
                    job.out_seconds or 0, job.ended - job.began, rt))
        elif ok and job.plan.get("duration") and job.final:
            log("remote: %s -> %s in %.1f s (%.0fx real time)" % (os.path.basename(job.plan["path"]), job.spec["kind"],
                                                                 job.ended - job.began, job.plan["duration"] / max(0.01, job.ended - job.began)))
        streams.release(job.slot)
        if job.final and ok:
            self.evict()

    @staticmethod
    def drop_part(job):
        try:
            os.remove(job.part)
        except OSError:
            pass

    def reader_in(self, job):
        with self.lock:
            job.readers += 1

    def reader_out(self, job):
        """A reader left; a run nobody asked to keep and nobody reads any more is stopped (a skipped track)."""
        with self.lock:
            job.readers -= 1
            stop = job.readers <= 0 and not job.keep and job.state == "running" and job.proc is not None
            if job.readers <= 0 and job.state == "done" and not job.final:
                self.drop_part(job)                   # an uncached run, finished, the last reader gone
        if stop and job.proc.poll() is None:
            job.proc.kill()


REMOTE_RELAY_PLAYLISTS = ("mpegurl", "x-scpls", "mpeg-url", "vnd.apple.mpegurl", "text/", "application/json", "application/xml")


def remote_relay_plan(codec, hint_rate, hint_bits):
    """The source of a relayed station, from what the directory says (a guess: the real format is read by ffmpeg). Stereo."""
    fmt = {"flac": "FLAC", "mp3": "MP3", "aac": "AAC", "ogg": "OGG"}.get(codec or "", "FLAC")
    lossy = fmt != "FLAC"
    return {"path": "", "format": fmt, "rate": hint_rate or None, "bits": hint_bits or None, "channels": 2, "duration": None,
            "mode": "convert", "ctype": "audio/flac", "lossy": lossy, "track": 0}


REMOTE_RELAY_LOSSY = {"balanced": 320000, "bandwidth": 128000}      # live relay bit rates (MP3 CBR; AAC 256k / 128k)
REMOTE_RELAY_AAC = {320000: 256000, 128000: 128000}


def remote_relay_live(value):
    """The `live=` query value of the relay: "" (the level's own first choice), "wav", "lossy" ("opus" is the older name of "lossy")."""
    value = str(value or "")
    return "lossy" if value == "opus" else value if value in ("wav", "lossy") else ""


def remote_relay_formats(caps):
    """The live formats this server can relay, best-liked first by the phone: mp3 (else aac) for the lossy levels, flac and wav."""
    caps = caps or {}
    out = ["mp3"] if caps.get("libmp3lame") else ["aac"] if caps.get("aac") else []
    return out + (["flac"] if caps.get("flac") else []) + ["wav"]


def remote_relay_spec(plan, level, live="", caps=None):
    """What a relayed station is delivered as. Balanced / bandwidth (and live=lossy at any level, 320 kbit/s): MP3 CBR 320 / 128 kbit/s
    (AAC-LC 256k / 128k in ADTS when ffmpeg has no libmp3lame), 48 kHz stereo - the platform player plays MP3 live, it does not play a
    live Ogg. Other levels: FLAC (16 bit at 44.1 or 48 kHz for cd; up to 24/96 for hires96, up to 24/192 for orig), or live=wav the same
    sound as 16 / 24-bit PCM WAV. None when the encoder needed is missing. A live stream is never passed through as it is."""
    live = remote_relay_live(live)
    caps = caps if caps is not None else {"libmp3lame": True, "aac": True, "flac": True}
    if level in REMOTE_RELAY_LOSSY or live == "lossy":
        br = REMOTE_RELAY_LOSSY.get(level, 320000)
        spec = remote_delivery(dict(plan, mode="convert"), "balanced")
        steps = [x for x in spec["steps"] if x != "opus"]
        if caps.get("libmp3lame"):
            return dict(spec, level=level, kind="mp3", bitrate=br, steps=steps + ["mp3"], ctype="audio/mpeg")
        if caps.get("aac"):
            return dict(spec, level=level, kind="aac", bitrate=REMOTE_RELAY_AAC[br], steps=steps + ["aac"], ctype="audio/aac")
        return None
    spec = remote_delivery(dict(plan, mode="convert"), level)
    if live == "wav":
        return dict(spec, kind="wav", ctype="audio/wav", steps=["wav" if x == "flac" else x for x in spec["steps"]])
    return spec if caps.get("flac", True) else None


REMOTE_RELAY_DEMUXERS = "flac,ogg,mp3,aac,wav,matroska,webm"         # what a station can be; no manifest, playlist or concat format (they would make ffmpeg fetch addresses itself)


def remote_relay_args(plan, spec, ffmpeg=None, caps=None):
    """ffmpeg reading the station from its standard input (the server fetched it itself: one checked connection) and writing the
    live stream to its standard output. The conversion's own command line, minus the progress report (which also uses stdout)."""
    args = remote_convert_args(plan, 0.0, ffmpeg, spec, "pipe:1", ["-fflags", "+nobuffer+discardcorrupt",
                                                                         "-protocol_whitelist", "pipe", "-format_whitelist", REMOTE_RELAY_DEMUXERS, "-i", "pipe:0"], caps)
    for i in range(len(args) - 1):
        if args[i] == "-progress":
            del args[i:i + 2]
            break
    return args


class RemoteStreams:
    """The conversions (ffmpeg) running for phones: at most `per_device` for one device and `total` together. Each one
    is a slot; the process is attached once started so a revoked device's streams can be killed."""
    per_device, total = 2, 4

    def __init__(self):
        self.lock = threading.Lock()
        self.slots = []                    # [device id, Popen or None]

    def reserve(self, device_id):
        with self.lock:
            if len(self.slots) >= self.total or sum(1 for s in self.slots if s[0] == device_id) >= self.per_device:
                return None
            slot = [device_id, None]
            self.slots.append(slot)
            return slot

    def attach(self, slot, proc):
        with self.lock:
            slot[1] = proc

    def release(self, slot):
        proc = slot[1]
        if proc is not None and proc.poll() is None:
            proc.kill()
        if proc is not None:
            try:
                proc.wait(5)
            except subprocess.SubprocessError:
                pass
            try:
                if proc.stdout:
                    proc.stdout.close()                  # the pipe's descriptor goes with the slot
            except OSError:
                pass
        with self.lock:
            if slot in self.slots:
                self.slots.remove(slot)

    def kill_device(self, device_id):
        with self.lock:
            procs = [s[1] for s in self.slots if s[0] == device_id and s[1] is not None]
        for p in procs:
            if p.poll() is None:
                p.kill()

    def live(self):
        with self.lock:
            return [s[1] for s in self.slots if s[1] is not None]


def remote_readable(obj, timeout):
    """True when obj (a socket or a descriptor) can be read within `timeout` seconds (poll, not select: no 1024 limit)."""
    with getattr(selectors, "PollSelector", selectors.DefaultSelector)() as sel:
        sel.register(obj, selectors.EVENT_READ)
        return bool(sel.select(timeout))


REMOTE_RELAY_AGENT = "VLC/3.0.20 LibVLC/3.0.20"          # what a player says; some stations turn a library name away


RADIO_MIRROR_RULES = {"stream.radioparadise.com": ["stream-uk1.radioparadise.com", "stream-dc1.radioparadise.com",
                                                   "stream-tx1.radioparadise.com", "stream-tx3.radioparadise.com"]}
RADIO_MIRROR_STATUS = (403, 429, 503)          # a capacity refusal: the next mirror may answer


def radio_mirrors(st):
    """Alternate addresses of a station, in order: its own `mirrors` list (radio-extra.json), then the rule for the host (Radio Paradise's
    servers each refuse "too many clients" at their own moments). The main address is not in it."""
    url = str((st or {}).get("url") or "")
    out = []
    for m in list((st or {}).get("mirrors") or []):
        if isinstance(m, str) and re.match(r"^https?://\S+$", m.strip()):
            out.append(m.strip())
    try:
        parts = urllib.parse.urlsplit(url)
        for host in RADIO_MIRROR_RULES.get((parts.hostname or "").lower(), []):
            out.append(urllib.parse.urlunsplit((parts.scheme, host + (":%d" % parts.port if parts.port else ""), parts.path, parts.query, "")))
    except ValueError:
        pass
    seen = {url}
    return [m for m in out if not (m in seen or seen.add(m))]


def radio_open_upstream(st, headers, timeout=10):
    """Opens a station for the relay: its address, then each mirror while the answer is a capacity refusal (403/429/503) or no connection.
    Every address goes through open_public (the public-address guard). Returns (response, address used, tried); raises the first
    error (the main address's) with `.tried` = the addresses asked when none answered. Another HTTP error (404...) is final."""
    url = str(st.get("url") or "")
    tried, first = [], None
    for k, u in enumerate([url] + radio_mirrors(st)):
        tried.append(u)
        try:
            return open_public(u, headers, timeout=timeout), u, tried
        except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException) as ex:      # HTTPException: a bad status line, a line too long, a cut answer
            if isinstance(ex, urllib.error.HTTPError):
                try:
                    ex.close()
                except OSError:
                    pass
            not_public = isinstance(ex, urllib.error.URLError) and not isinstance(ex, urllib.error.HTTPError) and str(ex.reason) == "not_public"
            if k == 0:
                first = ex
                if not_public:
                    break
            elif first is None:
                first = ex
            if isinstance(ex, urllib.error.HTTPError) and ex.code not in RADIO_MIRROR_STATUS:
                break
    first.tried = tried
    raise first


def radio_home_url(st, url, opener=None, budget=3.0, clock=time.time):
    """The address handed to the home player (MPD): the main one, or the first mirror that answers 200 when the main one does not (a quick
    probe, `budget` seconds of wall clock in all: the probe runs in a worker that is not waited for longer, so a slow name lookup cannot hold
    the start). Stations with no mirror are not probed. The main address is kept when none answers, on a timeout or on any probe error.
    A SHOUTcast "ICY 200 OK" answer (which http.client calls a bad status line) is a working stream."""
    try:
        mirrors = radio_mirrors(dict(st or {}, url=url))
    except Exception:
        return url
    if not mirrors:
        return url
    opener = opener or open_public
    result = []

    def probe():
        end = clock() + budget
        for u in [url] + mirrors:
            left = end - clock()
            if left <= 0.05:
                break
            try:
                r = opener(u, {"Icy-MetaData": "0", "User-Agent": REMOTE_RELAY_AGENT}, timeout=left)
            except http.client.BadStatusLine as ex:
                if str(getattr(ex, "line", "") or "").upper().startswith("ICY 200"):
                    result.append(u)
                    return
                continue
            except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
                continue
            try:
                ok = getattr(r, "status", 200) == 200
            finally:
                try:
                    r.close()
                except (OSError, AttributeError):
                    pass
            if ok:
                result.append(u)
                return

    def run():
        try:
            probe()
        except Exception as ex:
            log("radio: probe of %s failed: %s" % (url, repr(ex)[:100]))
    worker = threading.Thread(target=run, daemon=True, name="radio-home-probe")
    worker.start()
    worker.join(budget + 0.5)
    if worker.is_alive() or not result:
        return url
    u = result[0]
    if u != url:
        log("radio: %s refused, mirror %s answers" % (url, u))
    return u


class RelayRefusals:
    """A station that refused our connection (403 "too many clients", 5xx, no connect) is not asked again for REMEMBER seconds (only once every mirror refused), by
    any phone: the same answer comes back at once. Each retry opening a new upstream connection is what makes such a refusal last."""
    REMEMBER = 10

    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.Lock()
        self.items = {}

    def note(self, ident, status, reason):
        with self.lock:
            if len(self.items) > 200:
                self.items.clear()
            self.items[ident] = (self.clock() + self.REMEMBER, int(status), str(reason)[:80])

    def get(self, ident):
        """(status, reason) while the refusal is remembered, else None."""
        with self.lock:
            got = self.items.get(ident)
            if got is None:
                return None
            if self.clock() >= got[0]:
                del self.items[ident]
                return None
            return got[1], got[2]

    def clear(self, ident):
        with self.lock:
            self.items.pop(ident, None)


def remote_lossy_twin(ident, st):
    """A listed station of the same homepage and name that is not lossless, as a label ("AAC 320"), else "" - only said, never switched to."""
    home = str(st.get("homepage") or "").strip().rstrip("/").lower()
    if not home:
        return ""
    pool = list(RADIO.known.values()) + list(RADIO.favorites)
    for o in pool:
        if o.get("id") != ident and str(o.get("homepage") or "").strip().rstrip("/").lower() == home and o.get("quality") != "lossless":
            return str(o.get("label") or "")[:40]
    return ""


def remote_refused_answer(status, reason, alt=""):
    """The phone's answer to a station that refuses: (HTTP status, body). 503 when the station answered with an error, 502 when nothing connected."""
    body = {"error": "station_refused", "status": status, "reason": reason}
    if alt:
        body["alt"] = alt
    return (503 if status else 502), body


def icy_title(block):
    """The StreamTitle of an ICY metadata block (bytes, padding included), "" when it has none. UTF-8, else Latin-1."""
    try:
        text = bytes(block).rstrip(b"\0").decode("utf-8")
    except UnicodeDecodeError:
        text = bytes(block).rstrip(b"\0").decode("latin-1", "replace")
    m = re.search(r"StreamTitle='(.*?)';(?:\s*\w+=|\s*$)", text, re.S)
    if m:
        title = m.group(1)
    else:                                                   # no closing quote and semicolon: what follows the opening quote
        m = re.search(r"StreamTitle='(.*)", text, re.S)
        title = m.group(1).rstrip("';") if m else ""
    title = re.sub(r"\s+", " ", title).strip()
    return title[:200]


class IcyReader:
    """A station's stream with ICY metadata taken out: read() gives audio bytes only (what the station sends every `metaint`
    bytes - a length byte and 16 bytes per unit - is read and dropped), and `on_title(title)` is called when the on-air title changes.
    A title that cannot be read never reaches the audio. Reads it from `up`, which stays the caller's to close."""
    MAX_BLOCK = 255 * 16

    def __init__(self, up, metaint, on_title=None):
        self.up, self.metaint, self.on_title = up, int(metaint), on_title
        self.left = self.metaint
        self.title = None
        self.headers = getattr(up, "headers", None)

    def read(self, n=8192):
        if self.left <= 0:
            size = self.up.read(1)
            if not size:
                return b""
            self.left = self.metaint
            want = size[0] * 16
            block = b""
            while len(block) < want:
                more = self.up.read(want - len(block))
                if not more:
                    return b""
                block += more
            if block:
                try:
                    title = icy_title(block)
                    if title and title != self.title:
                        self.title = title
                        if self.on_title:
                            self.on_title(title)
                except Exception:
                    pass
        data = self.up.read(min(n, self.left))
        self.left -= len(data or b"")
        return data

    def close(self):
        self.up.close()


def icy_metaint(up):
    """The metadata interval a station announced (bytes), 0 when it sends none or something unlikely."""
    try:
        n = int(str(up.headers.get("icy-metaint") or "0").strip())
    except (AttributeError, ValueError):
        return 0
    return n if 256 <= n <= 1 << 20 else 0


def remote_relay_feed(up, proc):
    """Copies a station's stream into ffmpeg's standard input until either side ends (the station drops, or ffmpeg is killed)."""
    try:
        while proc.poll() is None:
            data = up.read(8192)
            if not data:
                break
            proc.stdin.write(data)
            proc.stdin.flush()
    except (OSError, ValueError, AttributeError):       # closed on either side (a closed relay's stream reads as None)
        pass
    finally:
        try:
            proc.stdin.close()
        except (OSError, ValueError):
            pass


class RemoteStreamCut(Exception):
    """The client left, or the device was revoked, while a conversion was running."""


class RemoteReader:
    """The request side of a remote connection with each header line capped (a longer one drops the connection)."""
    CAP = 8192

    def __init__(self, raw):
        self.raw = raw

    def readline(self, size=-1):
        line = self.raw.readline(self.CAP + 1 if size is None or size < 0 else min(size, self.CAP + 1))
        if len(line) > self.CAP:
            raise ConnectionError("header line too long")
        return line

    def __getattr__(self, name):
        return getattr(self.raw, name)


# ---- the endless radio and the internet radio, away from home (library and public stations only; no Tidal, no control)
REMOTE_RADIO_MAX = 20                  # tracks in one answer
REMOTE_RADIO_EXCLUDE_MAX = 200         # tracks the phone may say it has already
REMOTE_ITEM_RE = re.compile(r"^([0-9a-f]{12}):((?:f|d\d{1,2}):\d{1,3})$")
REMOTE_RADIO_RAW = (".png", ".jpg", ".jpeg", ".gif", ".webp")      # station logos a phone can decode


def remote_radio_seed(seed):
    """A radio seed from the phone: "<album>", "<album>:<key>" or "artist:<artist id>" -> (artist name, (album, key) or None),
    or None when it names nothing in the library."""
    seed = str(seed or "")
    if seed.startswith("artist:"):
        artist = LIB.artist(seed[7:]) if re.match(r"^[0-9a-f]{12}$", seed[7:]) else None
        return (artist["name"], None) if artist else None
    m = re.match(r"^([0-9a-f]{12})(?::((?:f|d\d{1,2}):\d{1,3}))?$", seed)
    album = LIB.album(m.group(1)) if m else None
    if not album:
        return None
    return album["artist"], ((album["id"], m.group(2)) if m.group(2) else None)


def remote_radio_tracks(album):
    """The tracks of an album the radio may slip in for a phone: audio files this server can stream, as (album id, key)."""
    can_convert = bool(DR.ffmpeg)
    out = []
    for t in album["tracks"]:
        key = "f:%d" % t["n"]
        plan = remote_plan(album, key)
        if plan and (plan["mode"] == "orig" or can_convert):
            out.append((album["id"], key))
    return out


def remote_track_ref(album, key, detail=None):
    """A track as the phone's player takes it (the page's remoteItems shape): {album, key, title, artist, albumTitle, cover,
    duration, mode, source}; None when the key names no streamable track."""
    info = detail or album_detail(album, remote=True)
    t = next((x for x in info["tracks"] + [x for d in info["discs"] for x in d["tracks"]] if x.get("key") == key), None)
    if not t or not t.get("remotePlayable"):
        return None
    return {"album": album["id"], "key": key, "title": t.get("title") or "Track %s" % t.get("n"), "artist": t.get("artist") or album["artist"],
            "albumTitle": album["title"], "cover": "/api/cover/%s?s=600" % album["id"] if album["cover"] else "",
            "duration": t.get("duration") or 0, "mode": t.get("remoteMode") or "", "source": t.get("source")}


def remote_station_codec(st, measured=None):
    """What a station's stream is, for the phone's choice between playing it itself and asking this server to relay it:
    {"codec": "flac" | "mp3" | "aac" | "ogg" | "hls" | "", "bitrate": kbit/s or 0, "relay": bool}. "flac" is native FLAC or FLAC in Ogg
    (Radio Browser says OGG for it, with a high or wrong bitrate; the address or the name often says FLAC; a measured format wins).
    relay: a format the phone's platform player cannot play live (FLAC, FLAC in Ogg, an unknown lossless stream)."""
    st = st or {}
    codec = str(st.get("codec") or "").upper()
    kbps = int(st.get("bitrate") or 0)
    url = str(st.get("url") or "")
    low = (str(st.get("name") or "") + " " + url).lower()
    if measured and measured.get("codec"):
        codec, kbps = str(measured["codec"]).upper(), int(measured.get("kbps") or kbps)
    if re.search(r"\.m3u8(\?|$)", url, re.I) or codec in ("HLS", "M3U8"):
        return {"codec": "hls", "bitrate": kbps, "relay": False}
    if codec == "FLAC" or "flac" in low or (codec == "OGG" and kbps >= 700) or st.get("quality") == "lossless":
        return {"codec": "flac", "bitrate": kbps, "relay": True}
    if codec in ("MP3",):
        return {"codec": "mp3", "bitrate": kbps, "relay": False}
    if codec in ("AAC", "AAC+", "AACP"):
        return {"codec": "aac", "bitrate": kbps, "relay": False}
    if codec in ("OGG", "VORBIS", "OPUS"):
        return {"codec": "ogg", "bitrate": kbps, "relay": False}
    return {"codec": "", "bitrate": kbps, "relay": False}


def remote_station(view):
    """A station for the phone: what the page shows, its stream address (public) and its logo through the remote port."""
    st = RADIO.get(view.get("id"))
    url = str((st or {}).get("url") or "")
    if not re.match(r"^https?://\S+$", url):
        return None
    out = {k: view.get(k) for k in ("id", "name", "quality", "label", "country", "countrycode", "tags", "hires", "favorite", "custom", "radiofrance")}
    out["url"] = url
    out["logo"] = "/r/v1/radio/logo/%s" % view["id"] if view.get("logo") else None
    out.update(remote_station_codec(st, RADIO.formats.get(view.get("id") or "")))
    return out


def remote_stations(stations):
    return [x for x in (remote_station(v) for v in stations or []) if x]


class RemoteNow:
    """GET /r/v1/now: a short, read-only summary of what the home system plays (the page's status, trimmed: no control,
    no devices, no Tidal details). Computed at most once every 2 seconds for all phones."""
    lock, at, view = threading.Lock(), 0.0, None

    @classmethod
    def get(cls):
        with cls.lock:
            if cls.view is not None and time.time() - cls.at < 2:
                return dict(cls.view)
            try:
                cls.view = cls.build()
            except Exception as ex:                      # noqa: BLE001 - the player being down is an answer, not an error
                log("remote: now playing unavailable:", repr(ex))
                cls.view = {"state": None, "kind": None, "playing": False, "error": "unavailable"}
            cls.at = time.time()
            return dict(cls.view)

    @staticmethod
    def build():
        if not PI:
            return {"state": None, "kind": None, "playing": False}
        st = PI.status()
        state = st.get("state") if st.get("state") in ("PLAY", "PAUSE", "STOP") else None
        now, album, info = st.get("now") or {}, st.get("album") or {}, st.get("info") or {}
        out = {"state": state, "playing": state == "PLAY", "kind": None}
        if state not in ("PLAY", "PAUSE"):
            return out
        if now.get("album") and album.get("id") and LIB.album(album["id"]):
            out.update(kind="library", album=album["id"], title=st.get("title"), artist=album.get("artist"),
                       albumTitle=album.get("title"), track=st.get("track"), tracks=st.get("tracks"))
        elif now.get("kind") == "radio":
            out.update(kind="radio", title=st.get("title"), artist=now.get("artist"), station=(now.get("station") or {}).get("name"))
        else:
            out.update(kind="other", title=st.get("title") or info.get("title"), artist=info.get("artist") or now.get("artist"))
        out["elapsed"], out["duration"] = st.get("position"), st.get("duration")
        return out


def remote_display_name(registry):
    """What a phone calls this server: REMOTE_NAME, else "OPPO Music" and a short id of the server's key (never the
    machine's host name)."""
    name = re.sub(r"[\x00-\x1f\"`$\\<>&]", "", ENV("REMOTE_NAME", "")).strip()[:40]
    return name or "OPPO Music " + hashlib.sha1(str(registry.server_spki()).encode()).hexdigest()[:4]


class RemoteHandler(BaseHTTPRequestHandler):
    """Port 8099 requests: HTTP/1.1 keep-alive, exact paths only, an empty answer for anything else. It shares nothing
    with the page's Handler (port 8098): none of its paths exist here, the views are the shared functions above."""
    protocol_version = "HTTP/1.1"
    timeout = 60
    MAX_BODY = 64 * 1024
    MAX_HEADERS = 50
    CHUNK = 64 * 1024
    STREAM_TIMEOUT = 120                  # a paused player stops reading: its connection is kept this long
    PAGES = {"/": ("index.html", "text/html; charset=utf-8"), "/index.html": ("index.html", "text/html; charset=utf-8"),
             "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
             "/icon.png": ("icon.png", "image/png")}

    def version_string(self):
        return "r"

    def log_message(self, fmt, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def reply(self, code, body, ctype, cache="no-store", etag=None, extra=(), compress=True):
        """One whole answer: gzip when the client takes it, a 304 when its ETag is current."""
        if etag and self.etag_current(etag):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        encoded = None
        if compress and len(body) >= 256 and "gzip" in self.accepted_encodings():
            memo = self.server.gzip_memo
            with self.server.gzip_lock:
                encoded = memo.get(etag) if etag else None
            if encoded is None:
                encoded = gzip.compress(body, 5, mtime=0)
                if etag:
                    with self.server.gzip_lock:
                        if len(memo) >= 8:
                            memo.pop(next(iter(memo)), None)
                        memo[etag] = encoded
        out = encoded if encoded is not None else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        if etag:
            self.send_header("ETag", etag)
        if compress:
            self.send_header("Vary", "Accept-Encoding")
        if encoded is not None:
            self.send_header("Content-Encoding", "gzip")
        for k, v in extra:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def accepted_encodings(self):
        out = set()
        for part in str(self.headers.get("Accept-Encoding") or "").split(","):
            name, _, params = part.strip().partition(";")
            if name.strip().lower() and not re.search(r"q\s*=\s*0(\.0*)?\s*$", params):
                out.add(name.strip().lower())
        return out

    def etag_current(self, etag):
        have = str(self.headers.get("If-None-Match") or "")
        return have.strip() == "*" or any(x.strip().removeprefix("W/") == etag for x in have.split(","))

    def send_json(self, obj, code=200, etag=False, extra=()):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.reply(code, body, "application/json; charset=utf-8", etag=('"%s"' % hashlib.sha1(body).hexdigest()[:24]) if etag else None,
                   extra=extra)

    def send_path(self, path, ctype, cache, compress=False):
        """A file as it is, with an ETag from its size and date (304 on a match)."""
        try:
            st = os.stat(path)
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return self.send_json({"error": "not_found"}, 404)
        self.reply(200, data, ctype, cache=cache, etag='"%x-%x"' % (st.st_mtime_ns, st.st_size), compress=compress)

    def setup(self):
        super().setup()
        self.rfile = RemoteReader(self.rfile)
        self.server.conns[self.request] = self.request._oum["id"]

    # method + exact path -> method of this class; and the paths that carry an id (the id is matched strictly)
    ID = "([0-9a-f]{12})"
    ROUTES = {("GET", "/r/v1/hello"): "hello", ("GET", "/r/v1/now"): "now", ("POST", "/r/v1/played"): "played", ("POST", "/r/v1/favorite"): "favorite",
              ("POST", "/r/v1/later"): "later", ("GET", "/api/later"): "api_later",
              ("POST", "/r/v1/diag"): "diag", ("POST", "/r/v1/prepare"): "prepare", ("GET", "/r/v1/smart"): "smart",
              ("GET", "/r/v1/radio/next"): "radio_next", ("GET", "/r/v1/radio/stations"): "radio_stations", ("GET", "/r/v1/radio/title"): "radio_title",
              ("GET", "/api/library"): "api_library", ("GET", "/api/tracks"): "api_tracks",
              ("GET", "/api/favorites"): "api_favorites", ("GET", "/api/history"): "api_history",
              ("GET", "/api/folders"): "api_folders", ("GET", "/api/playlists"): "api_playlists",
              ("GET", "/api/lyrics"): "api_lyrics",
              ("GET", "/"): "page", ("GET", "/index.html"): "page", ("GET", "/manifest.webmanifest"): "page",
              ("GET", "/icon.png"): "page"}
    PATTERNS = [("GET", re.compile(r"^/api/album/" + ID + "$"), "api_album"),
                ("GET", re.compile(r"^/api/album/" + ID + "/info$"), "api_album_info"),
                ("GET", re.compile(r"^/api/artist/" + ID + "$"), "api_artist"),
                ("GET", re.compile(r"^/api/artist/" + ID + "/image$"), "api_artist_image"),
                ("GET", re.compile(r"^/api/artist/" + ID + "/appears-on$"), "api_artist_appears"),
                ("GET", re.compile(r"^/api/cover/" + ID + "$"), "api_cover"),
                ("GET", re.compile(r"^/r/v1/radio/logo/([A-Za-z0-9_-]{1,64})$"), "radio_logo"),
                ("GET", re.compile(r"^/r/v1/radio/stream/([A-Za-z0-9_-]{1,64})$"), "radio_stream"),
                ("GET", re.compile(r"^/fonts/([A-Za-z0-9_.-]+\.woff2)$"), "font"),
                ("GET", re.compile(r"^/r/v1/stream/" + ID + r"/((?:f|d\d{1,2})(?::|%3[aA])\d{1,3})$"), "stream"),
                ("GET", re.compile(r"^/r/v1/download/" + ID + r"/((?:f|d\d{1,2})(?::|%3[aA])\d{1,3})$"), "download"),
                ("GET", re.compile(r"^/r/v1/size/" + ID + "$"), "size")]

    def route(self, method, path):
        """(handler name, groups) for a method and path, ("", ()) when the path exists for another method, else None."""
        name = self.ROUTES.get((method, path))
        if name:
            return name, ()
        for m, rx, name in self.PATTERNS:
            found = rx.match(path)
            if found and m == method:
                return name, found.groups()
        if any(p == path for (_m, p) in self.ROUTES) or any(rx.match(path) for _m, rx, _n in self.PATTERNS):
            return "", ()
        return None

    def dispatch(self, method):
        url = urllib.parse.urlsplit(self.path)
        self.url = url
        self.query = urllib.parse.parse_qs(url.query)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or self.headers.get("Transfer-Encoding"):
            return self.send_error(400)
        if length > self.MAX_BODY:
            return self.send_error(413)
        if len(self.headers) > self.MAX_HEADERS:
            return self.send_error(431)
        route = self.route(method, url.path)
        body = self.rfile.read(length) if length > 0 else b""      # read even when unused: the connection stays in step
        dev = self.server.registry.check(self.request._oum["id"], self.client_address[0])
        if dev is None:                           # revoked or expired between two requests
            self.close_connection = True
            return self.send_error(403)
        self.device = dev
        if not self.server.limiter.take(dev["id"]):           # every request is charged, a 404 or a 405 too
            return self.send_json({"error": "rate_limited"}, 429, extra=[("Retry-After", "1")])
        if route is None or route[0] == "":
            self.send_response(404 if route is None else 405)      # empty, the connection stays
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.body = body
        try:
            return getattr(self, route[0])(*route[1])
        finally:
            try:
                self.connection.settimeout(self.timeout)       # a stream may have lengthened it
            except OSError:
                pass

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    # Any other method gets its own name, so no route (a POST one above all) can ever run for it: 405 on a known
    # path, 404 elsewhere, an empty body (HEAD included).
    def do_PUT(self):
        self.dispatch("PUT")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def do_PATCH(self):
        self.dispatch("PATCH")

    def do_HEAD(self):
        self.dispatch("HEAD")

    def do_OPTIONS(self):
        self.dispatch("OPTIONS")

    # ---- native endpoints

    def hello(self):
        convert = bool(DR.ffmpeg)
        caps = RemoteCaps.get(DR.ffmpeg) if convert else {}
        self.send_json({"api": 1, "server": {"name": remote_display_name(self.server.registry), "version": VERSION},
                        "device": {"id": self.device["id"], "name": self.device["name"]},
                        "endpoints": self.server.endpoints(self.connection.getsockname()[0]),
                        "levels": remote_levels_available(caps, convert), "ffmpeg": convert,
                        "capabilities": {k: bool(caps.get(k)) for k in ("libopus", "libmp3lame", "aac", "soxr", "dst", "dsd", "flac")},
                        "limits": {"convertPerDevice": RemoteStreams.per_device, "convertTotal": RemoteStreams.total,
                                   "prepareItems": 4},
                        "features": {"browse": True, "stream": True, "convert": convert,
                                     "sacd": bool(convert and caps.get("dsd")), "prepare": True, "now": True,
                                     "played": True, "favorite": True, "later": True, "download": True, "smart": True, "radio": True, "radioRelay": True,
                                     "radioRelayFormats": remote_relay_formats(caps) if convert else [],
                                     "folders": True, "playlists": True, "diag": True}})

    def now(self):
        self.send_json(RemoteNow.get())

    def radio_next(self):
        """GET /r/v1/radio/next?seed=<album | album:key | artist:id>&n=10&exclude=<album:key,...>: tracks like the seed's artist, from
        the library only (never Tidal), as the player's track refs. The phone asks again as its queue runs low. {items, learnt}."""
        q = self.query
        seed = remote_radio_seed((q.get("seed") or [""])[0])
        if not seed:
            return self.send_json({"error": "not_found"}, 404)
        try:
            n = int((q.get("n") or ["10"])[0])
        except ValueError:
            return self.send_json({"error": "bad_request"}, 400)
        raw = [x for x in ((q.get("exclude") or [""])[0]).split(",") if x]
        if not 1 <= n <= REMOTE_RADIO_MAX or len(raw) > REMOTE_RADIO_EXCLUDE_MAX:
            return self.send_json({"error": "bad_request"}, 400)
        skip = set()
        for x in raw:
            m = REMOTE_ITEM_RE.match(x)
            if not m:
                return self.send_json({"error": "bad_request"}, 400)
            skip.add((m.group(1), m.group(2)))
        if seed[1]:
            skip.add(seed[1])
        picks, learnt = radio_picks(seed[0], skip, n, lambda album: remote_radio_tracks(album)) if seed[0] else ([], 0)
        items, details = [], {}
        for album_id, key in picks:
            album = LIB.album(album_id)
            if not album:
                continue
            if album_id not in details:
                details[album_id] = album_detail(album, remote=True)
            ref = remote_track_ref(album, key, details[album_id])
            if ref:
                items.append(ref)
        self.send_json({"items": items, "learnt": learnt})

    RADIO_LISTS = ("favorites", "home", "search", "tag")

    def radio_stations(self):
        """GET /r/v1/radio/stations?list=favorites|home|search|tag[&q=][&tag=][&hq=1][&country=FR][&lang=fr]: internet radio stations
        (Radio Browser and the favourites), read-only, each with its public stream address for the phone to play. Nothing here
        plays on the OPPO or the Pi, edits or adds a station."""
        q = self.query
        which = (q.get("list") or ["favorites"])[0]
        if which not in self.RADIO_LISTS:
            return self.send_json({"error": "bad_request"}, 400)
        if which != "favorites" and not self.server.radio_limiter.take(self.device["id"]):
            return self.send_json({"error": "rate_limited"}, 429, extra=[("Retry-After", "5")])
        hq = (q.get("hq") or ["0"])[0] == "1"
        cc = (q.get("country") or [""])[0].upper()
        cc = cc if re.match(r"^[A-Z]{2}$", cc) else ""
        try:
            if which == "favorites":
                return self.send_json({"stations": remote_stations([RADIO.view(s) for s in RADIO.favorites])}, etag=True)
            if which == "home":
                home = RADIO.home(cc, "fr" if (q.get("lang") or ["fr"])[0] == "fr" else "en")
                out = {k: remote_stations(v) for k, v in home.items() if isinstance(v, list) and all(isinstance(x, dict) and "quality" in x for x in v)}
                return self.send_json({"sections": out, "country": cc}, etag=True)
            if which == "search":
                return self.send_json({"stations": remote_stations(RADIO.search((q.get("q") or [""])[0], hq))}, etag=True)
            tag = (q.get("tag") or [""])[0][:40]
            return self.send_json({"tag": tag, "stations": remote_stations(RADIO.tag(tag, hq))}, etag=True)
        except RuntimeError as ex:
            log("remote radio:", ex)
            return self.send_json({"error": "radio_unavailable"}, 502)

    def radio_logo(self, ident):
        """GET /r/v1/radio/logo/<station id>: the logo of a station already listed, as a picture type a phone decodes."""
        known = RADIO.known.get(ident) or next((s for s in RADIO.favorites if s.get("id") == ident), None)
        path, ctype = RADIO.logo(ident) if known else (None, None)
        if not path or os.path.splitext(path)[1].lower() not in REMOTE_RADIO_RAW:
            return self.send_json({"error": "not_found"}, 404)
        self.send_path(path, ctype, "private, max-age=604800")

    def radio_title(self):
        """GET /r/v1/radio/title: {"station": id | null, "title": on-air title | ""} for the station this device is relaying now, read from
        the station's ICY metadata while the relay runs (nothing is fetched for this call, and nothing runs when no relay does)."""
        got = self.server.relay_title.get(self.device["id"])
        live = self.device["id"] in self.server.relays
        self.send_json({"station": got[0] if got and live else None, "title": got[1] if got and live else ""})

    RELAY_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

    def radio_stream(self, ident):
        """GET /r/v1/radio/stream/<station id>?q=<level>: a live relay of a station this server has listed (or a favourite). The
        server fetches the station itself (public addresses only, redirects checked, the phone never names an address) and ffmpeg
        turns it into what the phone can play live: MP3 320 / 128 kbit/s for balanced and bandwidth, FLAC otherwise (live=wav: PCM WAV, live=lossy: MP3 320). One relay per device
        (a new one stops the previous), counted in the stream slots, never cached, ended when the phone leaves."""
        level = remote_level((self.query.get("q") or ["balanced"])[0])
        if level is None:
            return self.send_json({"error": "bad_request"}, 400)
        st = RADIO.known.get(ident) or next((s for s in RADIO.favorites if s.get("id") == ident), None)
        url = str((st or {}).get("url") or "")
        if not st or not re.match(r"^https?://\S+$", url):
            return self.send_json({"error": "not_found"}, 404)
        if not DR.ffmpeg:
            return self.send_json({"error": "no_ffmpeg"}, 503)
        caps = RemoteCaps.get(DR.ffmpeg)
        live = remote_relay_live((self.query.get("live") or [""])[0])        # wav / lossy: what the phone asks for when its player could not start the FLAC
        if remote_relay_spec({"format": "FLAC", "rate": 44100, "bits": 16, "channels": 2}, level, live, caps) is None:
            return self.send_json({"error": "level_unavailable"}, 400)
        if not self.server.radio_limiter.take(self.device["id"]):
            return self.send_json({"error": "rate_limited"}, 429, extra=[("Retry-After", "5")])
        srv, dev = self.server, self.device["id"]
        lock = srv.relay_lock(dev)
        lock.acquire()                                              # stop + start is one step per device, until the new relay is registered
        held = [True]

        def unlock():
            if held[0]:
                held[0] = False
                lock.release()
        try:
            srv.stop_relay(dev)                                     # one relay per device: the new one replaces the previous (and lets go of its station)
            refused = srv.relay_refused.get(ident)
            slot = None if refused else srv.streams.reserve(dev)
        except BaseException:
            unlock()
            raise
        if refused:                                                 # no new upstream attempt while the station is known to refuse
            unlock()
            code, body = remote_refused_answer(refused[0], refused[1], remote_lossy_twin(ident, st) if st.get("quality") == "lossless" else "")
            return self.send_json(body, code, extra=[("Retry-After", "10")])
        if slot is None:
            unlock()
            return self.send_json({"error": "busy"}, 429, extra=[("Retry-After", "2")])
        up = proc = None
        try:
            try:
                up, used, tried = radio_open_upstream(st, {"Icy-MetaData": "1", "User-Agent": REMOTE_RELAY_AGENT}, timeout=10)
            except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException) as ex:
                tried = getattr(ex, "tried", [url])
                log("remote radio: %s refused (%s), tried %s" % (ident, repr(ex)[:100], ", ".join(tried)))
                if isinstance(ex, urllib.error.HTTPError):
                    status, reason = ex.code, str(ex.reason or "")
                elif isinstance(ex, urllib.error.URLError) and str(ex.reason) == "not_public":
                    return self.send_json({"error": "station_unreachable"}, 502)
                else:
                    status, reason = 0, type(ex).__name__
                srv.relay_refused.note(ident, status, reason)
                code, body = remote_refused_answer(status, reason, remote_lossy_twin(ident, st) if st.get("quality") == "lossless" else "")
                return self.send_json(body, code, extra=[("Retry-After", "10")])
            srv.relay_up[dev] = up                                  # the one upstream connection of this device
            ctype = str(up.headers.get("Content-Type") or "").lower()
            if any(x in ctype for x in REMOTE_RELAY_PLAYLISTS) and not ctype.startswith("audio/ogg"):
                return self.send_json({"error": "unsupported_stream"}, 415)         # a playlist or a page, not a sound
            meas = RADIO.formats.get(ident) or {}
            info = remote_station_codec(st, meas)
            plan = remote_relay_plan(info["codec"], meas.get("rate"), meas.get("bits"))
            spec = remote_relay_spec(plan, level, live, caps)
            args = remote_relay_args(plan, spec, DR.ffmpeg, caps)
            fmt = ("%s %d" % (spec["kind"], spec["bitrate"] // 1000)) if spec.get("bitrate") else str(spec.get("kind") or spec.get("format") or "flac").lower()
            log("remote radio: %s -> %s for %s%s" % (st.get("name") or ident, fmt, dev, (", mirror " + used) if used != url else ""))
            proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            srv.streams.attach(slot, proc)
            srv.relays[dev] = (slot, proc)
            source = up
            metaint = icy_metaint(up)
            srv.relay_title.pop(dev, None)
            if metaint:                                             # the station sends the on-air title: taken out of the audio, kept for /r/v1/radio/title
                source = IcyReader(up, metaint, lambda title, d=dev, i=ident: srv.relay_title.__setitem__(d, (i, title)))
            threading.Thread(target=remote_relay_feed, args=(source, proc), daemon=True, name="remote-relay-feed").start()
            unlock()                                                # registered: a newer request may now replace this relay
            return self.serve_relay(proc, plan, spec, info)
        except (OSError, subprocess.SubprocessError) as ex:
            log("remote radio: relay of %s failed: %s" % (ident, repr(ex)[:120]))
            if not self.wfile.closed:
                self.close_connection = True
        finally:
            unlock()
            if srv.relays.get(dev, (None,))[0] is slot:
                srv.relays.pop(dev, None)
                srv.relay_title.pop(dev, None)
            srv.streams.release(slot)
            if up is not None:
                if srv.relay_up.get(dev) is up:
                    srv.relay_up.pop(dev, None)
                try:
                    up.close()
                except (OSError, AttributeError):
                    pass

    def serve_relay(self, proc, plan, spec, info):
        chunked = self.request_version == "HTTP/1.1"
        self.connection.settimeout(self.STREAM_TIMEOUT)
        out = proc.stdout
        end = time.time() + 20
        while not remote_readable(out, 0.1):                 # the first sound
            if proc.poll() is not None or time.time() > end:
                return self.send_json({"error": "station_unreachable"}, 502)
            if self.client_gone():
                return
        self.send_response(200)
        self.send_header("Content-Type", spec["ctype"])
        self.send_header("Cache-Control", "no-store")
        self.send_header("Accept-Ranges", "none")
        self.send_header("X-Cache", "live")
        self.send_header("X-Live", "1")
        for k, v in self.signal_headers(plan, spec):
            self.send_header(k, v)
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        else:
            self.close_connection = True
        self.end_headers()
        checked = time.time()
        try:
            while True:
                if not remote_readable(out, 1.0):
                    if proc.poll() is not None:
                        break
                    if self.client_gone():
                        break
                    if time.time() - checked >= 5:
                        checked = time.time()
                        if self.server.registry.check(self.device["id"], self.client_address[0]) is None:
                            break
                    continue
                data = os.read(out.fileno(), self.CHUNK)
                if not data:
                    break
                self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data) if chunked else data)
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
        except OSError:
            pass
        self.close_connection = True

    PLAYED_KEYS = {"album", "key", "at", "seconds"}

    def played(self):
        """POST /r/v1/played {album, key, at, seconds}: a track the phone played, into the listening history the page
        shows. Idempotent (an older or equal time for the album changes nothing); at most 60 a minute per device."""
        if not str(self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            return self.send_json({"error": "bad_content_type"}, 400)
        try:
            body = json.loads(self.body)
        except ValueError:
            body = None
        if not isinstance(body, dict) or set(body) != self.PLAYED_KEYS:
            return self.send_json({"error": "bad_request"}, 400)
        album_id, key, at, seconds = body["album"], body["key"], body["at"], body["seconds"]
        if (not isinstance(album_id, str) or not re.match(r"^[0-9a-f]{12}$", album_id) or not isinstance(key, str)
                or isinstance(at, bool) or not isinstance(at, int) or isinstance(seconds, bool)
                or not isinstance(seconds, (int, float)) or not 0 <= seconds <= 86400):
            return self.send_json({"error": "bad_request"}, 400)
        now = int(time.time())
        if not now - 14 * 86400 <= at <= now + 600:
            return self.send_json({"error": "bad_time"}, 400)
        if not self.server.write_limiter.take(self.device["id"]):
            return self.send_json({"error": "rate_limited"}, 429, extra=[("Retry-After", "10")])
        album = LIB.album(album_id)
        if not album or not remote_plan(album, key):
            return self.send_json({"error": "not_found"}, 404)
        done = remember_played(album_id, at)
        log("remote: played by device %s: %s %s" % (self.device["id"], album_id, key))
        self.send_json({"ok": True, "recorded": done})

    FAVORITE_KEYS = {"album", "on"}

    def favorite(self):
        """POST /r/v1/favorite {album, on}: the page's heart, from the phone. Same effect as the page's /api/favorite
        (an added album goes first). Idempotent: asking for the state an album is already in changes nothing and says
        so ({"changed": false}); the same write rate limit as /r/v1/played."""
        if not str(self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            return self.send_json({"error": "bad_content_type"}, 400)
        try:
            body = json.loads(self.body)
        except ValueError:
            body = None
        if (not isinstance(body, dict) or set(body) != self.FAVORITE_KEYS or not isinstance(body["album"], str)
                or not re.match(r"^[0-9a-f]{12}$", body["album"]) or not isinstance(body["on"], bool)):
            return self.send_json({"error": "bad_request"}, 400)
        if not self.server.write_limiter.take(self.device["id"]):
            return self.send_json({"error": "rate_limited"}, 429, extra=[("Retry-After", "10")])
        album_id, on = body["album"], body["on"]
        if not LIB.album(album_id):
            return self.send_json({"error": "not_found"}, 404)
        ids = FAVORITES.get()
        changed = (album_id in ids) != on
        if changed:
            rest = [i for i in ids if i != album_id]
            FAVORITES.put(([album_id] + rest) if on else rest)
            log("remote: favourite %s by device %s: %s" % ("added" if on else "removed", self.device["id"], album_id))
        self.send_json({"ok": True, "favorite": on, "changed": changed})

    def later(self):
        """POST /r/v1/later {album, on}: Listen later, from the phone (same body, checks and rate limit as /r/v1/favorite).
        An added album goes first; idempotent ({"changed": false} when it was already so)."""
        if not str(self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            return self.send_json({"error": "bad_content_type"}, 400)
        try:
            body = json.loads(self.body)
        except ValueError:
            body = None
        if (not isinstance(body, dict) or set(body) != self.FAVORITE_KEYS or not isinstance(body["album"], str)
                or not re.match(r"^[0-9a-f]{12}$", body["album"]) or not isinstance(body["on"], bool)):
            return self.send_json({"error": "bad_request"}, 400)
        if not self.server.write_limiter.take(self.device["id"]):
            return self.send_json({"error": "rate_limited"}, 429, extra=[("Retry-After", "10")])
        album_id, on = body["album"], body["on"]
        if not LIB.album(album_id):
            return self.send_json({"error": "not_found"}, 404)
        changed = later_set(album_id, on)
        if changed:
            log("remote: listen later %s by device %s: %s" % ("added" if on else "removed", self.device["id"], album_id))
        self.send_json({"ok": True, "later": on, "changed": changed})

    def api_later(self):
        self.send_json(later_ids(), etag=True)

    DIAG_KEYS = {"kind", "text"}
    DIAG_MAX = 16 * 1024
    DIAG_KEEP = 100

    def diag(self):
        """POST /r/v1/diag {kind: "crash"|"log", text <= 16 KB}: a crash report or the player's error log from the phone.
        Only written (the server log as one block, a file under DATA_DIR/remote/diag); never executed, parsed or served.
        At most 5 an hour per device."""
        if not str(self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            return self.send_json({"error": "bad_content_type"}, 400)
        try:
            body = json.loads(self.body)
        except ValueError:
            body = None
        try:
            ok = (isinstance(body, dict) and set(body) == self.DIAG_KEYS and body["kind"] in ("crash", "log")
                  and isinstance(body["text"], str) and body["text"].strip() and len(body["text"].encode("utf-8")) <= self.DIAG_MAX)
        except UnicodeEncodeError:                   # a lone surrogate (\ud800) that JSON allows and UTF-8 does not
            ok = False
        if not ok:
            return self.send_json({"error": "bad_request"}, 400)
        if not self.server.diag_limiter.take(self.device["id"]):
            return self.send_json({"error": "rate_limited"}, 429)
        # control characters out (a log line cannot be forged by the text), tabs and line ends kept
        text = "".join(ch for ch in body["text"] if ch in "\n\t" or (ch >= " " and ch != "\x7f" and not "\x80" <= ch < "\xa0" and ch not in "\u2028\u2029"))
        name = "".join(ch for ch in str(self.device.get("name") or "") if ch.isalnum() or ch in " ._-")[:40] or "device"
        dev_id = re.sub(r"[^0-9A-Za-z]", "", str(self.device["id"]))[:32] or "x"
        folder = os.path.join(self.server.registry.dir, "diag")
        now = time.time()
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(int(now))) + "-%03d" % int(now % 1 * 1000)     # first in the name: the oldest sort first
        try:
            remote_write_private(os.path.join(folder, "%s-%s-%s.txt" % (stamp, dev_id, body["kind"])), text)
            aged = []
            for f in os.listdir(folder):
                try:
                    aged.append((os.stat(os.path.join(folder, f)).st_mtime, f))     # by age, whatever the name (files of earlier versions too)
                except OSError:
                    pass
            for _m, f in sorted(aged)[:-self.DIAG_KEEP]:
                try:
                    os.unlink(os.path.join(folder, f))
                except OSError:
                    pass
        except OSError as e:
            log("remote diag: not saved:", e)
        # every line of the phone's text is marked, so none can pass for a line of this log
        log("remote diag from %s (%s) %s:\n%s" % (name, dev_id, body["kind"], "\n".join("  | " + ln for ln in text.rstrip().split("\n"))))
        self.send_json({"ok": True})

    # ---- the page's read-only API (same paths and JSON as port 8098)

    LIBRARY_KEYS = ("artists", "composers", "albums", "scannedAt", "scanning", "queueStreams")

    def cached_json(self, name, build, ttl=30):
        """The serialized answer and its ETag, kept for one library generation (and `ttl` seconds: the cover colours and
        photos change without one)."""
        srv, now = self.server, time.time()
        with srv.json_lock:
            hit = srv.json_cache.get(name)
        if hit and hit[0] == LIB.gen and now - hit[1] < ttl:
            return hit[2], hit[3]
        gen = LIB.gen
        body = json.dumps(build(), ensure_ascii=False).encode("utf-8")
        etag = '"%s"' % hashlib.sha1(body).hexdigest()[:24]
        with srv.json_lock:
            srv.json_cache[name] = (gen, now, body, etag)
        return body, etag

    def send_cached(self, body, etag):
        self.reply(200, body, "application/json; charset=utf-8", etag=etag)

    def api_library(self):
        def build():
            summary = LIB.summary()
            out = {k: summary[k] for k in self.LIBRARY_KEYS if k in summary}
            out.update(configured=False, pi=False, denon=False, remote=True, radio=True)
            return out
        self.send_cached(*self.cached_json("library", build))

    def api_tracks(self):
        def build():
            can_convert = bool(DR.ffmpeg)
            caps = RemoteCaps.get(DR.ffmpeg) if can_convert else {}
            out = []
            for row in LIB.tracks_index():                 # each row gets a last bit: 1 when this server can stream it
                album = LIB.album(row[0])
                key = ("d%d:%d" % (row[1], row[2])) if row[1] >= 0 else "f:%d" % row[2]
                out.append(list(row) + [1 if album and remote_track_playable(album, key, can_convert, caps) else 0])
            return {"tracks": out}
        self.send_cached(*self.cached_json("tracks", build, ttl=600))

    def api_favorites(self):
        self.send_json(FAVORITES.get(), etag=True)

    def api_history(self):
        self.send_json(HISTORY.get(), etag=True)

    def api_folders(self):
        self.send_json(library_folders(), etag=True)

    def api_playlists(self):
        self.send_json(library_playlists(), etag=True)

    def api_album(self, album_id):
        album = LIB.album(album_id)
        if not album:
            return self.send_json({"error": "not_found"}, 404)
        self.send_json(album_detail(album, remote=True), etag=True)

    def api_album_info(self, album_id):
        album = LIB.album(album_id)
        if not album:
            return self.send_json({"error": "not_found"}, 404)
        out = album_info_view(album, cached=True)
        if out.get("notCached") or AlbumInfo.to_look_up(album, AlbumInfo.cached(album["id"])):
            st = RemoteLookup.submit(("album", album["id"]), self.device["id"], lambda: AlbumInfo.get(album))
            if st == "pending" and out.get("notCached"):
                return self.send_json({"pending": True, "tagLabel": out["tagLabel"], "tagged": out["tagged"]})
            if st == "failed" and out.get("notCached"):
                out.pop("notCached", None)
                out["notFound"] = True
        self.send_json(out, etag=True)

    def api_artist(self, artist_id):
        artist = LIB.artist(artist_id)
        if not artist:
            return self.send_json({"error": "not_found"}, 404)
        out = artist_detail(artist, cached=True)
        if out.get("notCached") or Artists.to_look_up(artist, Artists.cached(artist["id"])):
            st = RemoteLookup.submit(("artist", artist["id"]), self.device["id"], lambda: Artists.get(artist))
            if st == "pending" and out.get("notCached"):
                return self.send_json(dict(out, pending=True, notCached=False))
            if st == "failed" and out.get("notCached"):
                out["notCached"] = False
        self.send_json(out, etag=True)

    def api_artist_image(self, artist_id):
        artist = LIB.artist(artist_id)
        path, ctype = remote_image(artist_image_file(artist, (self.query.get("kind") or ["photo"])[0]) if artist else None)
        if not path:
            return self.send_json({"error": "not_found"}, 404)
        self.send_path(path, ctype, "private, max-age=86400")

    def api_artist_appears(self, artist_id):
        artist = LIB.artist(artist_id)
        if not artist:
            return self.send_json({"error": "not_found"}, 404)
        self.send_json({"ids": LIB.appears_on(artist["id"])}, etag=True)

    def api_cover(self, album_id):
        album = LIB.album(album_id)
        path, _ = album_cover_file(album, (self.query.get("s") or ["300"])[0]) if album and album["cover"] else (None, None)
        path, ctype = remote_image(path)                  # a thumbnail or an image inside the known folders, nothing else
        if not path:
            return self.send_json({"error": "not_found"}, 404)
        self.send_path(path, ctype, "private, max-age=604800")

    def api_lyrics(self):
        q = self.query
        album = LIB.album((q.get("album") or [""])[0])
        try:
            disc = (q.get("disc") or [""])[0]
            disc, n = (int(disc) if disc != "" else None), int((q.get("track") or ["0"])[0])
        except ValueError:
            return self.send_json({"error": "bad_request"}, 400)
        if not album or (disc is not None and not 0 <= disc < len(album["discs"])):
            return self.send_json({"error": "not_found"}, 404)
        out = Lyrics.cached(album, disc, n)
        if out.get("notCached"):
            key = ("lyrics", album["id"], disc, n)
            st = RemoteLookup.submit(key, self.device["id"], lambda: Lyrics.get(album, disc, n))
            if st == "pending":
                return self.send_json({"found": False, "pending": True})
            if st == "failed":
                return self.send_json({"found": False})
        self.send_json(out)

    def page(self):
        name, ctype = self.PAGES[self.url.path]
        self.send_path(os.path.join(HERE, name), ctype, "no-cache", compress=True)

    FONTS = None

    def font(self, name):
        cls = type(self)
        if cls.FONTS is None:
            try:
                cls.FONTS = frozenset(f for f in os.listdir(os.path.join(HERE, "fonts")) if f.endswith(".woff2"))
            except OSError:
                cls.FONTS = frozenset()
        if name not in cls.FONTS:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            return self.end_headers()
        self.send_path(os.path.join(HERE, "fonts", name), "font/woff2", "public, max-age=31536000, immutable")

    # ---- audio

    def stream(self, album_id, key):
        """GET /r/v1/stream/<album>/<key>?q=<level>[&t=seconds]: the album and the key are looked up in the library
        index, the file is never named by the client. Levels: orig, cd, balanced, bandwidth, hires96 (aliases original,
        opus256, opus96). Every answer says what it is (X-Source-*, X-Delivered*, X-Steps, X-Area, X-Downmix)."""
        key = urllib.parse.unquote(key)
        q, start = (self.query.get("q") or ["orig"])[0], (self.query.get("t") or ["0"])[0]
        level = remote_level(q)
        if level is None or not re.match(r"^\d{1,6}(\.\d{1,3})?$", start):
            return self.send_json({"error": "bad_request"}, 400)
        album = LIB.album(album_id)
        plan = remote_plan(album, key, probe=True) if album else None
        if not plan:
            return self.send_json({"error": "not_found"}, 404)
        path = remote_track_path(album, plan)
        if not path:
            return self.send_json({"error": "not_found"}, 404)
        plan = self.probe_plan(dict(plan, path=path))
        if float(start) > 0 and plan.get("duration") and float(start) >= float(plan["duration"]):
            return self.send_json({"error": "start_past_end"}, 416)          # no run for a start at or after the end
        spec = remote_delivery(plan, level)
        extra = self.signal_headers(plan, spec)
        if spec["kind"] == "orig":
            return self.send_file(plan["path"], plan["ctype"], extra)
        if not DR.ffmpeg:
            return self.send_json({"error": "no_ffmpeg"}, 503)
        caps = RemoteCaps.get(DR.ffmpeg)
        if spec["kind"] == "opus" and not caps.get("libopus"):
            return self.send_json({"error": "level_unavailable"}, 400)
        if plan["mode"] == "sacd" and not (caps.get("dsd") and (caps.get("dst") or not plan["dst"])):
            return self.send_json({"error": "sacd_unsupported"}, 503)
        return self.send_transcoded(plan, spec, float(start), extra, caps)

    def probe_plan(self, plan):
        """A format the index does not describe (APE, WV, AIFF...): rate and channels from ffmpeg, and the delivery follows."""
        if plan["mode"] == "convert" and plan["format"] not in ("DSF", "DFF"):
            probed = RemoteProbe.get(plan["path"])
            plan = dict(plan, **{k: probed[k] for k in ("rate", "channels", "duration") if probed.get(k) and not plan.get(k)})
        return plan

    @staticmethod
    def signal_headers(plan, spec):
        """The signal path in headers: the source, then what the server delivers and the steps between."""
        h = [("X-Source-Format", plan["format"]), ("X-Source-Rate", plan["rate"]), ("X-Source-Bits", plan["bits"]),
             ("X-Source-Channels", plan["channels"]), ("X-Source-Dst", "1" if plan.get("dst") else None),
             ("X-Area", plan.get("area")), ("X-Level", spec["level"]), ("X-Delivered", spec["kind"]),
             ("X-Delivered-Rate", spec["rate"]), ("X-Delivered-Bits", spec["bits"]), ("X-Delivered-Channels", spec["channels"]),
             ("X-Delivered-Bitrate", spec["bitrate"]), ("X-Downmix", "itu775" if spec["downmix"] else "none"),
             ("X-Steps", ",".join(spec["steps"]) or None),
             ("X-OUM-Source", json.dumps(remote_oum_source(plan), separators=(",", ":"))),
             ("X-OUM-Delivered", json.dumps(remote_oum_delivered(spec, plan), separators=(",", ":")))]
        return [(k, str(v)) for k, v in h if v]

    def send_file(self, path, ctype, extra, etag=None):
        """A whole file with Range support (an original, or a finished transcode). `etag`: sent, and a Range with an
        If-Range that names another one is answered with the whole file (a resume must not splice two versions)."""
        try:
            f = open(path, "rb")
        except OSError:
            return self.send_json({"error": "not_found"}, 404)
        self.connection.settimeout(self.STREAM_TIMEOUT)
        with f:
            size = os.fstat(f.fileno()).st_size
            m = re.match(r"^bytes=(\d*)-(\d*)$", str(self.headers.get("Range") or "").strip())
            if etag and self.headers.get("If-Range") and self.headers.get("If-Range").strip() != etag:
                m = None
            if m and (m.group(1) or m.group(2)):
                a, b = m.groups()
                start, end = (max(0, size - int(b)), size - 1) if a == "" else (int(a), min(int(b), size - 1) if b else size - 1)
                if start > end or start >= size:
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
            self.send_header("Cache-Control", "no-store")
            if etag:
                self.send_header("ETag", etag)
            self.send_header("Content-Length", str(end - start + 1))
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            try:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    data = f.read(min(self.CHUNK, left))
                    if not data:
                        break
                    self.wfile.write(data)
                    left -= len(data)
            except OSError:                           # the player closed the connection (seeking, stopped), or was revoked
                self.close_connection = True

    def client_gone(self):
        """True when the client closed its side (read without waiting: a close shows as an empty read)."""
        sock = self.connection
        try:
            if not remote_readable(sock, 0):
                return False
            old = sock.gettimeout()
            sock.settimeout(0)
            try:
                data = sock.recv(1)
            finally:
                sock.settimeout(old)
            self.close_connection = True             # data nobody asked for, or a close: the stream is not kept
            return data == b""
        except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
            return False
        except (OSError, ValueError):
            return True

    def send_transcoded(self, plan, spec, start, extra, caps):
        """A conversion: the finished file in the cache (Range, known size), or an ffmpeg run writing a `.part` file that
        is sent as it grows (chunked, X-Duration). A run already going (a prefetch, another request) is joined."""
        srv = self.server
        what, obj = srv.cache.attach_or_start(srv.streams, self.device["id"], plan, spec, start, False, caps, reader=True)
        if what == "busy":
            return self.send_json({"error": "busy"}, 429, extra=[("Retry-After", "2")])
        if what == "error":
            return self.send_json({"error": "convert_failed"}, 500)
        if what == "file":
            if plan.get("duration"):
                extra = extra + [("X-Duration", "%.2f" % plan["duration"])]
            srv.cache.pin(obj)
            try:
                return self.send_file(obj, spec["ctype"], extra + [("X-Cache", "hit")])
            finally:
                srv.cache.unpin(obj)
        return self.serve_job(obj, plan, spec, start, extra)

    def job_file(self, job):
        """The growing file of a job (or the finished one when it just completed), opened; None when it is gone."""
        for path in (job.part, job.final):
            if path:
                try:
                    return open(path, "rb")
                except OSError:
                    continue
        return None

    def wait_for_first_bytes(self, job, f, limit):
        """Waits until the job has written something. False when it failed; RemoteStreamCut when the client left."""
        end = time.time() + limit
        while True:
            try:
                if os.fstat(f.fileno()).st_size > 0:
                    return True
            except OSError:
                return False
            if job.state == "failed":
                return False
            if self.client_gone():
                raise RemoteStreamCut()
            if time.time() > end:
                raise RemoteStreamCut()
            time.sleep(0.05)

    def prebuffer(self, job, limit=60.0):
        """A SACD decode that runs slower than real time (6-channel DST on a weak CPU): wait until enough is made that
        playing from now on never catches up with the decoder. Returns the measured speed (sound seconds per second)."""
        end, rt = time.time() + limit, None
        total = job.duration
        while job.state == "running" and time.time() < end:
            rt = job.realtime()
            if remote_prebuffer_ready(rt, job.progress_seconds() or 0, total):
                break
            if self.client_gone():
                raise RemoteStreamCut()
            time.sleep(0.25)
        rt = job.realtime() or rt
        if rt is not None and rt < REMOTE_GATE_RT:
            log("remote: SACD %s track %s decodes at %.2fx real time: waited %.1f s before playing" % (
                job.plan.get("area"), job.plan.get("track"), rt, time.time() - job.began))
        return rt

    def serve_job(self, job, plan, spec, start, extra):
        srv = self.server
        cache = srv.cache
        chunked = self.request_version == "HTTP/1.1"
        self.connection.settimeout(self.STREAM_TIMEOUT)
        f = None
        try:
            f = self.job_file(job)
            if f is None or not self.wait_for_first_bytes(job, f, 60 if plan["mode"] == "sacd" else 30):
                log("remote: conversion of %s failed" % os.path.basename(plan["path"]))
                return self.send_json({"error": "convert_failed"}, 500)
            rt = self.prebuffer(job) if plan["mode"] == "sacd" else None
            if job.state == "failed":
                return self.send_json({"error": "convert_failed"}, 500)
            self.send_response(200)
            self.send_header("Content-Type", spec["ctype"])
            self.send_header("Cache-Control", "no-store")
            self.send_header("Accept-Ranges", "none")
            if plan.get("duration"):
                self.send_header("X-Duration", "%.2f" % plan["duration"])
            self.send_header("X-Start", "%.3f" % start)
            self.send_header("X-Cache", "live")
            if rt is not None:
                self.send_header("X-Realtime", "%.2f" % rt)
            for k, v in extra:
                self.send_header(k, v)
            if chunked:
                self.send_header("Transfer-Encoding", "chunked")
            else:
                self.close_connection = True
            self.end_headers()
            grew, checked = time.time(), time.time()
            while True:
                data = f.read(self.CHUNK)
                if data:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data) if chunked else data)
                    grew = time.time()
                    continue
                if job.state == "done":
                    data = f.read(self.CHUNK)            # what the last write left
                    if data:
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data) if chunked else data)
                        continue
                    break
                if job.state == "failed":                 # no terminating chunk: the phone sees an error, not a short track
                    self.close_connection = True
                    return
                if self.client_gone():
                    raise RemoteStreamCut()
                if time.time() - grew > 90:
                    raise RemoteStreamCut()
                if time.time() - checked >= 5:
                    checked = time.time()
                    if srv.registry.check(self.device["id"], self.client_address[0]) is None:
                        raise RemoteStreamCut()
                time.sleep(0.05)
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
        except (RemoteStreamCut, OSError, subprocess.SubprocessError):
            self.close_connection = True
        finally:
            if f:
                f.close()
            cache.reader_out(job)

    # ---- downloads (milestone 7)

    def download(self, album_id, key):
        """GET /r/v1/download/<album>/<key>?q=<level> (default cd): the complete file, for a phone that keeps it. Originals
        go as they are; a conversion is made in the cache like a prefetch and the file is sent when it is complete
        (202 {state, progress} + Retry-After until then). Range resumes (If-Range with the ETag); X-OUM-SHA256 is the
        hash of the whole file, the ETag is the same value quoted; X-OUM-Source / X-OUM-Delivered say what it is."""
        srv = self.server
        key = urllib.parse.unquote(key)
        level = remote_level((self.query.get("q") or ["cd"])[0])
        if level is None:
            return self.send_json({"error": "bad_request"}, 400)
        album = LIB.album(album_id)
        plan = remote_plan(album, key, probe=True) if album else None
        path = remote_track_path(album, plan) if plan else None
        if not plan or not path:
            return self.send_json({"error": "not_found"}, 404)
        plan = self.probe_plan(dict(plan, path=path))
        spec = remote_delivery(plan, level)
        caps = RemoteCaps.get(DR.ffmpeg) if DR.ffmpeg else {}
        problem = remote_deliverable(plan, spec, caps, DR.ffmpeg)
        if problem:
            return self.send_json({"error": problem}, 503 if problem in ("no_ffmpeg", "sacd_unsupported") else 400)
        extra = self.signal_headers(plan, spec)
        if spec["kind"] == "orig":
            try:
                sha = remote_sha256(path, wait=False)
            except OSError:
                return self.send_json({"error": "not_found"}, 404)
            if sha is None:
                return self.send_json({"state": "hashing"}, 202, extra=[("Retry-After", "2")])
            return self.send_file(path, plan["ctype"], extra + [("X-OUM-SHA256", sha)], etag='"%s"' % sha)
        cache_key = srv.cache.key(plan, spec)
        done = srv.cache.complete(cache_key, spec)
        if not done:
            if not srv.cache.running(plan, spec) and not srv.prepare_limiter.take(self.device["id"]):     # a poll of a running job is free
                return self.send_json({"error": "rate_limited"}, 429, extra=[("Retry-After", "5")])
            what, obj = srv.cache.attach_or_start(srv.streams, self.device["id"], plan, spec, 0.0, True, caps, defer=True, download=True)
            if what == "file":
                done = obj
            elif what == "error":
                return self.send_json({"error": "convert_failed"}, 500)
            else:
                body = {"state": {"job": "running", "wait": "waiting", "busy": "busy"}[what]}
                if what == "job":
                    body["progress"] = round(obj.progress(), 3)
                return self.send_json(body, 202, extra=[("Retry-After", "3" if what == "busy" else "2")] + [
                    h for h in extra if h[0] in ("X-OUM-Source", "X-OUM-Delivered")])
        srv.cache.pin(done)
        try:
            try:
                sha = remote_sha256(done, wait=False, written_once=True)
            except OSError:
                return self.send_json({"error": "not_found"}, 404)
            if sha is None:
                return self.send_json({"state": "hashing"}, 202, extra=[("Retry-After", "2")])
            extra = [h for h in extra if h[0] != "X-OUM-Delivered"] + [
                ("X-OUM-Delivered", json.dumps(remote_oum_delivered(spec, plan, True), separators=(",", ":"))), ("X-OUM-SHA256", sha)]
            if plan.get("duration"):
                extra.append(("X-Duration", "%.2f" % plan["duration"]))
            return self.send_file(done, spec["ctype"], extra, etag='"%s"' % sha)
        finally:
            srv.cache.unpin(done)

    def size(self, album_id):
        """GET /r/v1/size/<album>?q=<level> (default cd): what a download of the album takes: {"album", "level", "bytes",
        "tracks": [{"key", "bytes"}]}, sizes real for originals and finished conversions, else estimated."""
        level = remote_level((self.query.get("q") or ["cd"])[0])
        album = LIB.album(album_id)
        if level is None:
            return self.send_json({"error": "bad_request"}, 400)
        if not album:
            return self.send_json({"error": "not_found"}, 404)
        if not self.server.prepare_limiter.take(self.device["id"]):
            return self.send_json({"error": "rate_limited"}, 429, extra=[("Retry-After", "5")])
        out = remote_album_sizes(album, level, self.server.cache, DR.ffmpeg)
        self.send_json(dict(out, album=album_id, level=level))

    def smart(self):
        """GET /r/v1/smart?budget=<bytes>&q=<level>[&sources=favorite,recent,later,discovery][&skip=<album ids>]: the albums
        the phone should keep within the budget (remote_smart)."""
        try:
            budget = int((self.query.get("budget") or [""])[0])
        except ValueError:
            budget = -1
        level = remote_level((self.query.get("q") or ["cd"])[0])
        sources = [x for x in (self.query.get("sources") or [""])[0].split(",") if x]
        skip = [x for x in (self.query.get("skip") or [""])[0].split(",") if x]
        if (level is None or not 0 <= budget <= 10 ** 13 or any(x not in REMOTE_SMART_SOURCES for x in sources)
                or len(skip) > 1000 or any(not re.match(r"^[0-9a-f]{12}$", x) for x in skip)):
            return self.send_json({"error": "bad_request"}, 400)
        if not self.server.prepare_limiter.take(self.device["id"]):
            return self.send_json({"error": "rate_limited"}, 429, extra=[("Retry-After", "5")])
        caps = RemoteCaps.get(DR.ffmpeg) if DR.ffmpeg else {}
        if level in REMOTE_OPUS_BITRATE and DR.ffmpeg and not caps.get("libopus"):
            return self.send_json({"error": "level_unavailable"}, 400)
        self.send_json(remote_smart(budget, level, sources, skip, cache=self.server.cache, ffmpeg=DR.ffmpeg))

    PREPARE_KEYS = {"album", "key", "q"}

    def prepare(self):
        """POST /r/v1/prepare {items:[{album, key, q}]} (at most 4): start the conversions the player will want next
        (the next two queue items) and say how each stands: {state: ready|running|waiting|busy|error|unavailable, delivered,
        progress 0..1, size when ready, realtime for a SACD}. A conversion started here is kept until it is done."""
        if not str(self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            return self.send_json({"error": "bad_content_type"}, 400)
        try:
            body = json.loads(self.body)
        except ValueError:
            body = None
        items = body.get("items") if isinstance(body, dict) and set(body) == {"items"} else None
        if not isinstance(items, list) or not 0 < len(items) <= 4 or not all(
                isinstance(i, dict) and set(i) <= self.PREPARE_KEYS and {"album", "key"} <= set(i) and isinstance(i["album"], str)
                and re.match(r"^[0-9a-f]{12}$", i["album"]) and isinstance(i["key"], str) and isinstance(i.get("q", "orig"), str)
                for i in items):
            return self.send_json({"error": "bad_request"}, 400)
        if not self.server.prepare_limiter.take(self.device["id"]):
            return self.send_json({"error": "rate_limited"}, 429, extra=[("Retry-After", "5")])
        self.send_json({"items": [self.prepare_item(i) for i in items]})

    def prepare_item(self, item):
        srv = self.server
        res = {"album": item["album"], "key": item["key"], "q": item.get("q", "orig")}
        level = remote_level(res["q"])
        album = LIB.album(item["album"])
        plan = remote_plan(album, urllib.parse.unquote(item["key"]), probe=True) if album and level else None
        path = remote_track_path(album, plan) if plan else None
        if not plan or not path:
            return dict(res, state="unavailable", error="not_found" if level else "bad_request")
        plan = self.probe_plan(dict(plan, path=path))
        spec = remote_delivery(plan, level)
        res["delivered"] = {k: spec[k] for k in ("level", "kind", "rate", "bits", "channels", "bitrate", "steps", "downmix")}
        res["duration"] = plan.get("duration")
        res["source"] = remote_oum_source(plan)
        cached_size = None
        if spec["kind"] != "orig":
            try:
                cached_size = os.path.getsize(srv.cache.final_path(srv.cache.key(plan, spec), spec))
            except OSError:
                pass
        res["estimate"] = remote_size_estimate(plan, spec, cached_size)
        if spec["kind"] == "orig":
            try:
                return dict(res, state="ready", progress=1.0, size=os.path.getsize(path))
            except OSError:
                return dict(res, state="unavailable", error="not_found")
        caps = RemoteCaps.get(DR.ffmpeg) if DR.ffmpeg else {}
        if not DR.ffmpeg or (spec["kind"] == "opus" and not caps.get("libopus")) or (
                plan["mode"] == "sacd" and not (caps.get("dsd") and (caps.get("dst") or not plan["dst"]))):
            return dict(res, state="unavailable", error="no_ffmpeg" if not DR.ffmpeg else "level_unavailable")
        what, obj = srv.cache.attach_or_start(srv.streams, self.device["id"], plan, spec, 0.0, True, caps, defer=True)
        if what == "wait":
            return dict(res, state="waiting")
        if what == "file":
            return dict(res, state="ready", progress=1.0, size=os.path.getsize(obj), cached=True)
        if what in ("busy", "error"):
            return dict(res, state=what)
        out = dict(res, state="running", progress=round(obj.progress(), 3))
        rt = obj.realtime()
        if rt is not None:
            out["realtime"] = round(rt, 2)
        return out


class RemotePairHandler(BaseHTTPRequestHandler):
    """The pairing listener's only request: POST /r/v1/pair. One request per connection."""
    protocol_version = "HTTP/1.0"
    timeout = 15

    def version_string(self):
        return "r"

    def log_message(self, fmt, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.request._oum.get("refused"):
            return self.reply(403, {"error": self.request._oum["refused"]})
        if urllib.parse.urlsplit(self.path).path != "/r/v1/pair":
            return self.send_error(404)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= 4096:
                return self.send_error(413)
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("not an object")
        except ValueError:
            return self.send_error(400)
        code, obj = self.server.pairing.complete(body, self.client_address[0])
        self.reply(code, obj)

    def do_GET(self):
        if self.request._oum.get("refused"):
            return self.reply(403, {"error": self.request._oum["refused"]})
        self.send_error(404 if urllib.parse.urlsplit(self.path).path != "/r/v1/pair" else 405)

    do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = do_GET


class RemoteServer(RemoteTlsServer):
    """Port 8099 (REMOTE_PORT): mutual TLS, always. The device is the registry's entry for the certificate's hash."""
    max_per_ip = 8          # a phone keeps a few connections alive (browsing, the player, the downloads)
    def __init__(self, address, registry, now=time.time):
        self.registry = registry
        self.limiter = RemoteLimiter(now, 40.0, 400.0)         # requests: a grid of covers is a burst
        self.write_limiter = RemoteLimiter(now, 1.0, 60.0)     # what a phone writes: 60 a minute
        self.diag_limiter = RemoteLimiter(now, 5 / 3600.0, 5.0)     # diagnostics: 5 an hour per device
        self.streams = RemoteStreams()
        self.cache = RemoteCache(os.path.join(registry.dir, "cache"))
        self.prepare_limiter = RemoteLimiter(now, 0.5, 10.0)         # prefetch calls: one every 2 s after a burst of 10
        self.radio_limiter = RemoteLimiter(now, 0.5, 10.0)           # radio lists that may reach Radio Browser: the same
        self.relays = {}                                        # device id -> (slot, ffmpeg process): one live station relay per device
        self.relay_up = {}                                      # device id -> the station connection of its relay (at most one)
        self.relay_title = {}                                   # device id -> (station id, on-air title) read from the ICY metadata of its relay
        self.relay_locks, self.relay_locks_lock = {}, threading.Lock()
        self.relay_refused = RelayRefusals()                    # stations that refused us lately
        self.gzip_memo = {}
        self.gzip_lock = threading.Lock()
        self.endpoints = lambda local: {"lan": None, "wan": None, "wan6": None}      # set by Remote.start
        self.json_cache = {}                                   # name -> (library generation, time, body, etag)
        self.json_lock = threading.Lock()
        super().__init__(address, RemoteHandler, registry.server_context(), now)

    def close_device(self, device_id):
        super().close_device(device_id)
        self.streams.kill_device(device_id)

    def relay_lock(self, device_id):
        """The lock that makes "stop the device's relay, then start the new one" one step: two requests of a device never both run."""
        with self.relay_locks_lock:
            return self.relay_locks.setdefault(device_id, threading.Lock())

    def stop_relay(self, device_id):
        """Ends the device's station relay, if any (its handler sees the process end and lets go of the slot)."""
        got = self.relays.pop(device_id, None)
        if got and got[1].poll() is None:
            got[1].kill()
        self.relay_title.pop(device_id, None)
        up = self.relay_up.pop(device_id, None)
        if up is not None:                                          # the station's connection goes at once, not when the old handler wakes
            try:
                up.close()
            except (OSError, AttributeError):
                pass

    def identify(self, ssock, ip):
        der = ssock.getpeercert(binary_form=True)
        dev = self.registry.authorize(der, ip) if der else None
        return dev


class RemotePairServer(RemoteTlsServer):
    """Port 8100 (REMOTE_PAIR_PORT): server authentication only, open during a pairing window, LAN addresses only. It
    exists apart from port 8099 because Android sends no SNI when it connects by address: one port could not tell a
    pairing from a normal connection before the client certificate is asked for."""
    max_total = 4
    max_per_ip = 2
    max_lifetime = 15          # the whole exchange, not each read: a client sending a byte at a time is cut off

    def __init__(self, address, registry, pairing, now=time.time):
        self.pairing = pairing
        super().__init__(address, RemotePairHandler, registry.pairing_context(), now)

    def identify(self, ssock, ip):
        """A source outside the home network is not dropped silently (the phone would only see "connection closed"): the
        handshake completes and the one answer is 403 not_home_network. It still cannot pair (see also complete())."""
        if remote_pair_source_ok(ip):
            return {"refused": None}
        now = self.now()
        with self.lock:
            fresh = self.logged.get("pair:" + ip, 0) < now - 3600
            if fresh:
                self.logged["pair:" + ip] = now
        if fresh:
            log("remote: pairing refused from %s (not on the home network)" % ip)
        return {"refused": "not_home_network"}


class RemotePairing:
    """The pairing window: a 128-bit single-use code, 5 minutes, 5 tries, then the listener is closed."""
    def __init__(self, registry, pair_port, main_port, bind="0.0.0.0", now=time.time):
        self.registry = registry
        self.pair_port = pair_port
        self.main_port = main_port
        self.bind = bind
        self.now = now
        self.lock = threading.RLock()
        self.server = None
        self.session = None
        self.last = None
        self.on_revoked = None      # called with the id of a device a re-pairing replaced
        self.endpoints_fn = None    # callable(lan host) -> {"lan", "wan", "wan6"}: every address the phone may try

    def is_open(self):
        with self.lock:
            return bool(self.session and self.session["exp"] > self.now())

    def start(self, lan_host):
        """Opens the window; returns the payload the app's bridge takes (OppoMusic.pair)."""
        with self.lock:
            self.cancel()
            server = RemotePairServer((self.bind, self.pair_port), self.registry, self, self.now)
            sid = os.urandom(8).hex()
            self.session = {"sid": sid, "code": secrets.token_hex(16), "tries": 0, "exp": self.now() + REMOTE_PAIR_WINDOW,
                            "lan": "%s:%d" % (lan_host, self.main_port), "host": lan_host}
            self.server = server
            self.last = None
            server.start()
            timer = threading.Timer(REMOTE_PAIR_WINDOW + 0.5, lambda: self.expire(sid))
            timer.daemon = True
            timer.start()
            s = self.session
            port = server.server_address[1]
            return {"v": 1, "sid": sid, "spki": self.registry.server_spki(), "lan": s["lan"], "pairPort": port,
                    "code": s["code"], "exp": int(s["exp"]), "endpoints": self.endpoints_for(s)}

    def endpoints_for(self, s):
        """What the phone is told: the LAN address first, then the ones from the Internet (they can change: asked when needed)."""
        out = {"lan": s["lan"], "wan": None, "wan6": None}
        if self.endpoints_fn:
            try:
                out.update({k: v for k, v in self.endpoints_fn(s["host"]).items() if k in out and (k != "lan" or v)})
            except Exception as ex:           # noqa: BLE001 - the address list is a help, never a reason to refuse a pairing
                log("remote: endpoints:", repr(ex))
        return out

    def expire(self, sid):
        with self.lock:
            if self.session and self.session["sid"] == sid:
                self.cancel()

    def cancel(self):
        with self.lock:
            server, self.server, self.session = self.server, None, None
        if server:
            server.stop()

    def _retire(self):
        """The window is over (code used, tries spent): called with the lock held; the session is gone before anything
        else can look at it, the listener is stopped on its own thread."""
        server, self.server, self.session = self.server, None, None
        if server:
            threading.Thread(target=server.stop, daemon=True).start()

    def complete(self, body, ip):
        """(HTTP status, body) for a POST /r/v1/pair. The whole check-and-use runs under the lock and the session is
        dropped inside it, so one code pairs one phone and 5 tries are 5 tries, however many requests arrive at once."""
        with self.lock:
            s = self.session
            if not s or s["exp"] <= self.now() or not remote_pair_source_ok(ip):
                return 403, {"error": "closed"}
            s["tries"] += 1
            if not hmac.compare_digest(str(body.get("code") or "").encode(), s["code"].encode()):
                if s["tries"] >= REMOTE_PAIR_TRIES:
                    self._retire()
                return 403, {"error": "bad_code"}
            self._retire()                                                     # right code: single use, whatever follows
            name = re.sub(r"[\x00-\x1f\"`$\\<>&]", "", str(body.get("name") or "")).strip()[:40] or "Phone"
            try:
                spki = base64.b64decode(str(body.get("spki") or ""), validate=True)
                dev, cert = self.registry.add_device(name, spki, ip, replace=str(body.get("replace") or ""))
            except ValueError:
                return 400, {"error": "bad_spki"}
            except RuntimeError:
                return 409, {"error": "max_devices"}
            if dev.get("replaced") and self.on_revoked:
                self.on_revoked(dev["replaced"])
            self.last = {"id": dev["id"], "name": dev["name"], "ip": ip, "at": int(self.now())}
            log("remote: paired \"%s\" from %s" % (dev["name"], ip))
            return 200, {"deviceId": dev["id"], "cert": base64.b64encode(cert).decode(), "deviceCa": self.registry.ca_cert_b64(),
                         "serverSpki": self.registry.server_spki(), "endpoints": self.endpoints_for(s)}

    def status(self):
        with self.lock:
            s = self.session
            open_ = bool(s and s["exp"] > self.now())
            return {"open": open_, "expiresIn": int(s["exp"] - self.now()) if open_ else 0, "last": self.last}


# ---------------------------------------------------------------- remote access (milestone 3): from the Internet, no VPN
# The router's side: open the one TCP port of the remote listener (never the pairing port) with UPnP IGD, PCP or NAT-PMP,
# keep the lease alive, take it away when remote access is off. Nothing but the standard library, no third-party service.
ROUTER_DESCRIPTION = "OPPO USB Music remote"


class RouterError(Exception):
    """What a router said, or did not. code: no_answer, denied, conflict, permanent_only, port_match, bad_answer, refused,
    no_address, forbidden, upnp (any other UPnP error: `upnp` is its number)."""
    def __init__(self, code, upnp=None, detail=""):
        super().__init__(code + (" %s" % upnp if upnp else "") + (" (%s)" % detail if detail else ""))
        self.code, self.upnp, self.detail = code, upnp, detail


def router_classify(address):
    """"public", "cgnat" (100.64.0.0/10), "private" (RFC 1918: a second router) or "other" for an IPv4 address."""
    try:
        a = ipaddress.ip_address(address)
    except ValueError:
        return "other"
    if a.version != 4:
        return "other"
    if a in ipaddress.ip_network("100.64.0.0/10"):
        return "cgnat"
    if a.is_private:
        return "private"
    return "public" if a.is_global else "other"


def router_default_gateway(route_file="/proc/net/route"):
    """The default route's gateway (the LAN router with host or native networking; Docker's bridge in a bridged container)."""
    try:
        with open(route_file) as f:
            for line in f.read().splitlines()[1:]:
                p = line.split()
                if p[1] == "00000000" and int(p[3], 16) & 2:
                    return socket.inet_ntoa(struct.pack("<I", int(p[2], 16)))
    except (OSError, ValueError, IndexError):
        pass
    return None


def router_candidates(configured="", app_address="", route_file="/proc/net/route"):
    """The addresses the router may have, in the order they are asked: REMOTE_GATEWAY; the default route unless it is
    Docker's bridge; the .1 and .254 of the host's /24 (APP_ADDRESS: from inside a bridged container the default route
    is the Docker bridge, which says nothing of the LAN). Logged by the caller."""
    out = []

    def add(ip):
        try:
            if ip and ipaddress.ip_address(ip).version == 4 and ip not in out:
                out.append(ip)
        except ValueError:
            pass
    for part in re.split(r"[,\s]+", str(configured or "")):
        if part:
            try:
                add(socket.gethostbyname(part))
            except OSError:
                pass
    default = router_default_gateway(route_file)
    if default and not (os.path.exists("/.dockerenv") and ipaddress.ip_address(default) in ipaddress.ip_network("172.16.0.0/12")):
        add(default)
    try:
        host = socket.gethostbyname(str(app_address or "").split(":")[0]) if app_address else ""
    except OSError:
        host = ""
    if host and not host.startswith("127.") and not bridged(host):
        prefix = host.rsplit(".", 1)[0]
        add(prefix + ".1")
        add(prefix + ".254")
    return out


class Router:
    """One mapping, TCP `port` of this host to an external port, by UPnP IGD, else PCP, else NAT-PMP. Only ever touches the
    mapping it made itself: a port that is taken by another entry is left alone and another one is used; a delete is
    sent only for an entry that is ours (the IGD entry must still be ours, description and target; PCP and NAT-PMP
    entries are keyed by this host and our internal port, so they can be nobody else's)."""
    IGD_ST = ("urn:schemas-upnp-org:device:InternetGatewayDevice:2", "urn:schemas-upnp-org:device:InternetGatewayDevice:1")
    WAN = ("WANIPConnection:2", "WANIPConnection:1", "WANPPPConnection:1")
    V6 = "WANIPv6FirewallControl:1"
    MAX_XML = 65536

    def __init__(self, internal_ip, port, gateways=(), want_port=None, forbidden=(), lease=3600, ssdp_port=1900, pmp_port=5351,
                 multicast="239.255.255.250", timeout=3.0, udp_wait=0.25, order=("igd", "pcp", "natpmp"), logf=None):
        self.internal_ip = internal_ip
        self.port = int(port)
        self.want = int(want_port or port)
        self.forbidden = {int(x) for x in forbidden}
        self.lease = lease
        self.gateways = list(gateways)
        self.ssdp_port, self.pmp_port, self.multicast = ssdp_port, pmp_port, multicast
        self.timeout, self.udp_wait, self.order = timeout, udp_wait, tuple(order)
        self.log = logf or (lambda *a: None)
        self.igd = None                  # {"gateway", "ctl", "type", "v6ctl", "v6type"}
        self.gateway = None              # the address of the router that answered
        self.method = None               # "igd" | "pcp" | "natpmp"
        self.mapping = None              # {"method", "gateway", "port", "external_ip", "lease", "since", "renewed", "permanent"}
        self.nonce = os.urandom(12)
        self.epoch = None
        self.pinhole = None              # {"id", "addr", "port"}
        self.rand = random.Random()
        self._end = None
        if self.port in self.forbidden or self.want in self.forbidden:
            raise RouterError("forbidden", detail="the pairing port is never mapped")

    # ---- plumbing

    def _t(self, default):
        if self._end is None:
            return default
        return max(0.2, min(default, self._end - time.time()))

    def _soap(self, ctl, svc, action, args=()):
        u = urllib.parse.urlsplit(ctl)
        body = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:%s xmlns:u="%s">%s</u:%s></s:Body></s:Envelope>'
                % (action, svc, "".join("<%s>%s</%s>" % (k, html.escape(str(v), quote=False), k) for k, v in args), action)).encode()
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=self._t(self.timeout + 1))
        try:
            conn.request("POST", u.path + ("?" + u.query if u.query else ""), body,
                         {"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": '"%s#%s"' % (svc, action)})
            r = conn.getresponse()
            data = r.read(self.MAX_XML + 1)
        except (OSError, http.client.HTTPException) as ex:
            raise RouterError("no_answer", detail=str(ex)[:80])
        finally:
            conn.close()
        if len(data) > self.MAX_XML:
            raise RouterError("bad_answer", detail="too long")
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            raise RouterError("bad_answer", detail="not XML (HTTP %s)" % r.status)
        out = {}
        for e in root.iter():
            if e.text and e.text.strip() and not len(e):
                out[e.tag.rsplit("}", 1)[-1]] = e.text.strip()
        if r.status != 200 or "errorCode" in out:
            try:
                n = int(out.get("errorCode") or 0)
            except ValueError:
                n = 0
            raise RouterError(self.UPNP_ERRORS.get(n, "upnp"), n, out.get("errorDescription", ""))
        return out

    UPNP_ERRORS = {718: "conflict", 725: "permanent_only", 724: "port_match", 727: "port_match", 606: "denied", 401: "denied",
                   501: "denied", 714: "no_entry"}

    # ---- discovery

    @staticmethod
    def _private(ip):
        try:
            return ipaddress.ip_address(ip).is_private
        except ValueError:
            return False

    def _describe(self, source, location):
        """The services of the device described at `location`, which must be on the address that answered (A7: the
        description is not a way to make this server fetch from elsewhere). None when it is not an IGD with a WAN service."""
        u = urllib.parse.urlsplit(location)
        if u.scheme != "http" or u.hostname != source or not self._private(source):
            return None
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=self._t(3))
        try:
            conn.request("GET", (u.path or "/") + ("?" + u.query if u.query else ""))
            r = conn.getresponse()
            data = r.read(self.MAX_XML + 1)
        except (OSError, http.client.HTTPException):
            return None
        finally:
            conn.close()
        if r.status != 200 or len(data) > self.MAX_XML:
            return None
        try:
            root = ET.fromstring(data)
        except ET.ParseError:
            return None
        ns = "{urn:schemas-upnp-org:device-1-0}"
        base = (root.findtext(ns + "URLBase") or location).strip()
        found = {}

        def walk(dev):
            for s in dev.findall(ns + "serviceList/" + ns + "service"):
                st, cu = (s.findtext(ns + "serviceType") or "").strip(), (s.findtext(ns + "controlURL") or "").strip()
                ctl = urllib.parse.urljoin(base, cu)
                if cu and urllib.parse.urlsplit(ctl).hostname == source:
                    found.setdefault(st.rsplit(":", 2)[-2] + ":" + st.rsplit(":", 1)[-1], (st, ctl))
            for c in dev.findall(ns + "deviceList/" + ns + "device"):
                walk(c)
        dev = root.find(ns + "device")
        if dev is not None:
            walk(dev)
        for name in self.WAN:
            if name in found:
                v6 = found.get(self.V6)
                return {"gateway": source, "type": found[name][0], "ctl": found[name][1],
                        "v6type": v6[0] if v6 else None, "v6ctl": v6[1] if v6 else None}
        return None

    def find_igd(self):
        """SSDP M-SEARCH, multicast and unicast to every candidate at once (multicast rarely leaves a Docker bridge; a
        unicast datagram is NATed by Docker and its answer comes back); the first answer with a usable description wins."""
        targets = [(g, self.ssdp_port) for g in self.gateways]
        if self.multicast:
            targets.append((self.multicast, self.ssdp_port))
        if not targets:
            return None
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.settimeout(0.2)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            for ip, port in targets:
                for st in self.IGD_ST:
                    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 1\r\nST: %s\r\n\r\n" % st).encode()
                    try:
                        s.sendto(msg, (ip, port))
                    except OSError:
                        pass
            end, seen = time.time() + self._t(self.timeout), set()
            while time.time() < end:
                try:
                    data, addr = s.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                head = data.decode("latin-1").split("\r\n")
                hdr = {k.strip().upper(): v.strip() for k, _, v in (line.partition(":") for line in head[1:])}
                loc = hdr.get("LOCATION")
                if not loc or (addr[0], loc) in seen:
                    continue
                seen.add((addr[0], loc))
                found = self._describe(addr[0], loc)
                if found:
                    return found
        finally:
            s.close()
        return None

    # ---- UPnP IGD

    def _igd_entry(self, port):
        """The IGD's entry for external TCP `port`, or None when there is none."""
        try:
            return self._soap(self.igd["ctl"], self.igd["type"], "GetSpecificPortMappingEntry",
                              [("NewRemoteHost", ""), ("NewExternalPort", port), ("NewProtocol", "TCP")])
        except RouterError as ex:
            if ex.code == "no_entry" or ex.upnp == 501:          # 714 NoSuchEntryInArray; some routers say 501 Action Failed
                return None
            raise

    def _ours(self, entry):
        return (entry.get("NewInternalClient") == self.internal_ip and str(entry.get("NewInternalPort")) == str(self.port)
                and entry.get("NewPortMappingDescription") == ROUTER_DESCRIPTION)

    def _igd_add(self, ext, lease):
        args = [("NewRemoteHost", ""), ("NewExternalPort", ext), ("NewProtocol", "TCP"), ("NewInternalPort", self.port),
                ("NewInternalClient", self.internal_ip), ("NewEnabled", 1), ("NewPortMappingDescription", ROUTER_DESCRIPTION),
                ("NewLeaseDuration", lease)]
        self._soap(self.igd["ctl"], self.igd["type"], "AddPortMapping", args)

    def _ports(self):
        yield self.want
        pool = [p for p in range(20000, 60000) if p != self.want and p not in self.forbidden and p != self.port]
        for p in self.rand.sample(pool, 6):
            yield p

    def _igd_try(self, ext, forced=False):
        """Maps external `ext` unless another entry holds it (then conflict, and nothing is touched)."""
        entry = self._igd_entry(ext)
        if entry is not None and not self._ours(entry):
            self.log("remote: router port %d is used by another mapping (left alone)" % ext)
            raise RouterError("conflict", 718)
        lease, permanent = self.lease, False
        for _ in range(3):
            try:
                self._igd_add(ext, lease)
                break
            except RouterError as ex:
                if ex.code == "permanent_only" and lease:         # 725: this router keeps no leases; ours is removed on disable
                    lease, permanent = 0, True
                    continue
                if ex.code == "port_match" and ext != self.port and not forced:    # 724/727: external must equal internal
                    return self._igd_try(self.port, True)
                raise
        else:
            raise RouterError("conflict")
        if self._igd_entry(ext) is None:
            raise RouterError("bad_answer", detail="the mapping is not listed")
        return self._mapped("igd", self.igd["gateway"], ext, self._igd_ip(), lease, permanent)

    def _igd_map(self):
        last = None
        for ext in self._ports():
            try:
                return self._igd_try(ext)
            except RouterError as ex:
                if ex.code != "conflict":
                    raise
                last = ex
        if "WANIPConnection:2" in self.igd["type"]:               # IGD v2: let the router choose
            try:
                r = self._soap(self.igd["ctl"], self.igd["type"], "AddAnyPortMapping",
                               [("NewRemoteHost", ""), ("NewExternalPort", self.want), ("NewProtocol", "TCP"), ("NewInternalPort", self.port),
                                ("NewInternalClient", self.internal_ip), ("NewEnabled", 1),
                                ("NewPortMappingDescription", ROUTER_DESCRIPTION), ("NewLeaseDuration", self.lease)])
                ext = int(r.get("NewReservedPort") or 0)
                if ext and ext not in self.forbidden:
                    return self._mapped("igd", self.igd["gateway"], ext, self._igd_ip(), self.lease, False)
            except (RouterError, ValueError) as ex:
                last = ex if isinstance(ex, RouterError) else last
        raise last or RouterError("conflict")

    def _igd_ip(self):
        r = self._soap(self.igd["ctl"], self.igd["type"], "GetExternalIPAddress")
        return r.get("NewExternalIPAddress")

    def _igd_delete(self, port):
        entry = self._igd_entry(port)
        if entry is None:
            return
        if not self._ours(entry):
            self.log("remote: router port %d is no longer ours, not deleted" % port)
            return
        self._soap(self.igd["ctl"], self.igd["type"], "DeletePortMapping",
                   [("NewRemoteHost", ""), ("NewExternalPort", port), ("NewProtocol", "TCP")])

    # ---- NAT-PMP and PCP (UDP 5351)

    def _udp(self, gw, packet, ok):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((gw, self.pmp_port))
            wait = self._t(self.udp_wait)
            for _ in range(3):
                s.settimeout(wait)
                try:
                    s.send(packet)
                    while True:
                        data = s.recv(1100)
                        r = ok(data)
                        if r is not None:
                            return r
                except socket.timeout:
                    wait = min(wait * 2, self._t(2.0))
                except OSError:
                    break                                       # refused (ICMP) or unreachable: no one there
        finally:
            s.close()
        raise RouterError("no_answer")

    @staticmethod
    def _ip16(ip):
        return b"\0" * 10 + b"\xff\xff" + socket.inet_aton(ip)

    def _pcp(self, gw, lease, ext):
        """A PCP MAP (RFC 6887): (external port, external ip, lifetime, epoch). lease 0 deletes."""
        pkt = (struct.pack(">BBHI", 2, 1, 0, lease) + self._ip16(self.internal_ip) + self.nonce
               + struct.pack(">B3xHH", 6, self.port, ext) + b"\0" * 16)

        def ok(d):
            if len(d) < 24 or d[0] == 0:
                return ("unsupported",)
            if d[0] != 2 or not d[1] & 0x80 or (d[1] & 0x7f) != 1:
                return None
            rc = d[3]
            if len(d) < 60 or d[24:36] != self.nonce:
                return None if rc == 0 else ("rc", rc)
            if rc:
                return ("rc", rc)
            life, epoch = struct.unpack(">II", d[4:12])
            eport = struct.unpack(">H", d[42:44])[0]
            eip = d[44:60]
            ip = socket.inet_ntoa(eip[12:]) if eip[:12] == b"\0" * 10 + b"\xff\xff" else None
            return ("ok", eport, ip, life, epoch)
        r = self._udp(gw, pkt, ok)
        if r[0] == "unsupported":
            raise RouterError("no_answer", detail="PCP unsupported")
        if r[0] == "rc":
            if r[1] == 1:
                raise RouterError("no_answer", detail="PCP unsupported")
            raise RouterError("denied" if r[1] in (2, 3) else "refused", r[1], "PCP result %d" % r[1])
        return r[1:]

    def _pmp(self, gw, op, lease=0, ext=0):
        """NAT-PMP (RFC 6886). op 0: (external ip, epoch). op 2: (external port, lifetime, epoch). lease 0 deletes."""
        pkt = b"\0\0" if op == 0 else struct.pack(">BBHHHI", 0, 2, 0, self.port, ext, lease)

        def ok(d):
            if len(d) < 8 or d[0] != 0 or d[1] != 128 + op:
                return None
            rc = struct.unpack(">H", d[2:4])[0]
            if rc:
                return ("rc", rc)
            epoch = struct.unpack(">I", d[4:8])[0]
            if op == 0:
                return ("ok", socket.inet_ntoa(d[8:12]), epoch) if len(d) >= 12 else None
            if len(d) < 16 or struct.unpack(">H", d[8:10])[0] != self.port:
                return None
            return ("ok", struct.unpack(">H", d[10:12])[0], struct.unpack(">I", d[12:16])[0], epoch)
        r = self._udp(gw, pkt, ok)
        if r[0] == "rc":
            raise RouterError("denied" if r[1] in (2,) else "refused", r[1], "NAT-PMP result %d" % r[1])
        return r[1:]

    def _pmp_like(self, method, gw):
        """Map with PCP or NAT-PMP: the router answers with the port it gave (the one asked for when free)."""
        ext = next(iter(self._ports()))
        if method == "pcp":
            eport, ip, life, epoch = self._pcp(gw, self.lease, ext)
        else:
            ip, _ = self._pmp(gw, 0)
            eport, life, epoch = self._pmp(gw, 2, self.lease, ext)
        if eport in self.forbidden:
            raise RouterError("forbidden")
        self.epoch = epoch
        if not ip or ip == "0.0.0.0":
            try:
                ip = self._pmp(gw, 0)[0]
            except RouterError:
                ip = None
        return self._mapped(method, gw, eport, ip, life or self.lease, False)

    # ---- the mapping

    def _mapped(self, method, gw, port, ip, lease, permanent):
        now = time.time()
        old = self.mapping
        self.mapping = {"method": method, "gateway": gw, "port": port, "external_ip": ip, "lease": lease, "since": old["since"] if old and old["port"] == port and old["method"] == method else now,
                        "renewed": now, "permanent": permanent}
        self.method, self.gateway = method, gw
        self.log("remote: router mapping by %s: external TCP %d -> %s:%d (lease %ss)" % (method, port, self.internal_ip, self.port, lease or "none"))
        return dict(self.mapping)

    def open(self):
        """Finds the router and opens the port. The result is the mapping (method, gateway, port, external_ip, lease...).
        Raises RouterError: no_answer (no router speaks UPnP, PCP or NAT-PMP), denied, conflict..."""
        if not self.internal_ip:
            raise RouterError("no_address")
        errors = []
        for method in self.order:
            try:
                if method == "igd":
                    self.igd = self.igd or self.find_igd()
                    if not self.igd:
                        raise RouterError("no_answer", detail="no IGD")
                    self.gateway = self.igd["gateway"]
                    return self._igd_map()
                for gw in ([self.gateway] if self.gateway else []) + [g for g in self.gateways if g != self.gateway]:
                    try:
                        return self._pmp_like(method, gw)
                    except RouterError as ex:
                        if ex.code not in ("no_answer",):
                            raise
                raise RouterError("no_answer", detail="no " + method)
            except RouterError as ex:
                errors.append(ex)
                if method == "igd" and ex.code == "no_answer":
                    self.igd = None
                self.log("remote: router: %s failed: %s" % (method, ex))
        hard = [e for e in errors if e.code != "no_answer"]
        raise (hard or errors)[0]

    def renew(self):
        """Keeps the mapping: verifies it is still there (IGD) and extends the lease. A mapping the router lost (it
        restarted) or that points elsewhere is made again; returns (mapping, remapped)."""
        m = self.mapping
        if not m:
            return self.open(), True
        try:
            if m["method"] == "igd":
                entry = self._igd_entry(m["port"])
                if entry is not None and not self._ours(entry):
                    raise RouterError("conflict", 718)       # someone took the port: another one is chosen below
                if entry is None:
                    self.log("remote: router lost the mapping: made again")
                self._igd_add(m["port"], 0 if m["permanent"] else self.lease)
                ip = self._igd_ip()
                port = m["port"]
                fresh = entry is None
            else:
                port, ip, fresh = None, None, False
                if m["method"] == "pcp":
                    port, ip, life, epoch = self._pcp(m["gateway"], self.lease, m["port"])
                else:
                    ip, _ = self._pmp(m["gateway"], 0)
                    port, life, epoch = self._pmp(m["gateway"], 2, self.lease, m["port"])
                fresh = port != m["port"] or (self.epoch is not None and epoch + 60 < self.epoch)
                self.epoch = epoch
                ip = ip if ip and ip != "0.0.0.0" else m["external_ip"]
            res = self._mapped(m["method"], m["gateway"], port, ip, m["lease"], m["permanent"])
            return res, fresh or port != m["port"]
        except RouterError as ex:
            if ex.code in ("no_answer", "bad_answer"):
                raise
            self.mapping = None
            return self.open(), True

    def check(self):
        """Without changing anything: (still mapped, external ip). Only the IGD can be asked; the others answer by renewing."""
        m = self.mapping
        if not m:
            return False, None
        if m["method"] != "igd":
            ip = self._pmp(m["gateway"], 0)[0] if m["method"] == "natpmp" else m["external_ip"]
            return True, ip
        entry = self._igd_entry(m["port"])
        return entry is not None and self._ours(entry), self._igd_ip()

    def close(self, budget=2.0):
        """Takes our mapping away (and the pinhole), within `budget` seconds. Never anything else's."""
        m, self.mapping = self.mapping, None
        self._end = time.time() + budget
        try:
            self.close_pinhole()
            if not m:
                return
            if m["method"] == "igd":
                self._igd_delete(m["port"])
            elif m["method"] == "pcp":
                self._pcp(m["gateway"], 0, m["port"])
            else:
                self._pmp(m["gateway"], 2, 0, 0)
            self.log("remote: router mapping removed (external TCP %d)" % m["port"])
        except RouterError as ex:
            self.log("remote: router mapping not removed:", ex)
        finally:
            self._end = None

    # ---- IPv6 pinhole (WANIPv6FirewallControl), only when asked for

    def open_pinhole(self, addr6, port):
        """Opens (or renews) an inbound pinhole to [addr6]:port; returns "open", "no_firewall_control" or "refused"."""
        if not self.igd or not self.igd.get("v6ctl"):
            return "no_firewall_control"
        ctl, svc = self.igd["v6ctl"], self.igd["v6type"]
        try:
            st = self._soap(ctl, svc, "GetFirewallStatus")
            if st.get("FirewallEnabled") == "0":
                return "open"                                    # no firewall: nothing to open
            if st.get("InboundPinholeAllowed") == "0":
                return "refused"
            if self.pinhole and self.pinhole["addr"] == addr6 and self.pinhole["port"] == port:
                try:
                    self._soap(ctl, svc, "UpdatePinhole", [("UniqueID", self.pinhole["id"]), ("NewLeaseTime", self.lease)])
                    return "open"
                except RouterError:
                    self.pinhole = None
            r = self._soap(ctl, svc, "AddPinhole", [("RemoteHost", ""), ("RemotePort", 0), ("InternalClient", addr6), ("InternalPort", port),
                                                    ("Protocol", 6), ("LeaseTime", self.lease)])
            self.pinhole = {"id": r.get("UniqueID"), "addr": addr6, "port": port}
            return "open"
        except RouterError as ex:
            self.log("remote: IPv6 pinhole:", ex)
            return "refused"

    def close_pinhole(self):
        p, self.pinhole = self.pinhole, None
        if p and self.igd and self.igd.get("v6ctl"):
            try:
                self._soap(self.igd["v6ctl"], self.igd["v6type"], "DeletePinhole", [("UniqueID", p["id"])])
            except RouterError as ex:
                self.log("remote: IPv6 pinhole not removed:", ex)


def remote_global_ipv6(path="/proc/net/if_inet6"):
    """The host's stable global IPv6 addresses (temporary and deprecated ones skipped). Bridged Docker has none."""
    out = []
    try:
        with open(path) as f:
            for line in f:
                a, _idx, _plen, scope, flags, _dev = line.split()
                if int(scope, 16) == 0 and not int(flags, 16) & 0x21:
                    ad = ipaddress.ip_address(int(a, 16))
                    if ad.is_global and not ad.is_private:
                        out.append(str(ad))
    except (OSError, ValueError):
        pass
    return out


def router_none(router):
    """True while no router has been made, or it holds no mapping."""
    return router is None or router.mapping is None


def remote_publish_check(host, port, spki, timeout=3.0):
    """Is the port really published to this very server? A TLS handshake to host:port (no client certificate, nothing is
    asked of the server) must show this server's own key: "ok", "not_published" (nobody answers) or "other_server"."""
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection((host, port), timeout) as raw, ctx.wrap_socket(raw) as s:
            return "ok" if X509Lite.spki_sha256(s.getpeercert(binary_form=True)) == spki else "other_server"
    except (OSError, ssl.SSLError, ValueError):
        return "not_published"


class RemoteReach:
    """Keeps the router's mapping and says how the phone can reach this server from the Internet. One background thread:
    opens the port, looks at it every 5 minutes (the IGD entry still there? the external address the same?), extends the
    lease at half its length, makes the mapping again when the router lost it, and removes it on stop. The status is
    `{mode: lan|internet|cgnat|manual|error, method, external, port, since, lastRenew, error, ...}`."""
    CHECK = 300
    RETRY = (30, 60, 120, 300)
    PROBLEMS = {"cgnat": "cgnat", "private": "double_nat"}

    def __init__(self, port, pair_port, config, state_file=None, make_router=None, now=time.time, publish_check=None,
                 ipv6=remote_global_ipv6, on_change=None):
        self.port, self.pair_port = port, pair_port
        self.config = config                      # callable -> {"autoopen", "gateway", "public_host", "ipv6", "internal"}
        self.state_file = state_file
        self.make_router = make_router
        self.now = now
        self.publish_check = publish_check
        self.ipv6 = ipv6
        self.on_change = on_change
        self.lock = threading.RLock()
        self.router = None
        self.thread = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.version = 0                          # bumped whenever an address or the way in changes
        self.state = {"mode": "lan", "method": None, "external": None, "port": None, "since": None, "lastRenew": None,
                      "error": None, "problem": None, "checking": False, "publishCheck": None, "ipv6": None}
        self.failures = 0
        self._renewed = 0
        self._swept = False

    # ---- thread

    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self._stop.clear()
            self.state["checking"] = True
            self.thread = threading.Thread(target=self._run, name="remote-reach", daemon=True)
            self.thread.start()

    def poke(self):
        """Look again now (the settings changed, or the person asked for another test)."""
        self._wake.set()

    def stop(self, release=True):
        """Stops the thread and, by default, removes the mapping (2 s at most)."""
        self._stop.set()
        self._wake.set()
        t = self.thread
        if t and t is not threading.current_thread():
            t.join(3)
        self.thread = None
        if release:
            self.release()

    def release(self):
        with self.lock:
            router, self.router = self.router, None
            if router:
                router.close(2.0)
            self._forget()
            self.state.update(mode="lan", method=None, external=None, port=None, since=None, lastRenew=None, error=None,
                              problem=None, checking=False, publishCheck=None, ipv6=None)

    def _run(self):
        while not self._stop.is_set():
            wait = self.cycle()
            self._wake.wait(wait)
            self._wake.clear()

    # ---- one look at the router

    def _router(self, cfg):
        r = self.router
        if r and r.internal_ip == cfg["internal"] and r.gateways == list(cfg["gateways"]):
            return r
        if r:
            r.close(2.0)
        self.router = r = (self.make_router or Router)(cfg["internal"], self.port, cfg["gateways"], forbidden=[self.pair_port],
                                                        logf=log)
        return r

    def cycle(self):
        """One look; returns the seconds to wait before the next."""
        cfg = self.config()
        with self.lock:
            if not cfg["autoopen"]:
                self.release()
                self._publish_mode(cfg, None)
                return self.CHECK
            if not cfg["internal"]:
                self._fail(cfg, RouterError("no_address"))
                return self.CHECK
            if not self._swept and self.state_file and router_none(self.router):
                self._swept = True                  # once per run: a mapping of ours left by a crash (a permanent one never expires) goes first
                if os.path.exists(self.state_file):
                    self.cleanup_leftover()
            router = self._router(cfg)
            try:
                if router.mapping is None:
                    m, fresh = router.open(), True
                    self._renewed = self.now()
                else:
                    half = (router.mapping["lease"] or 0) / 2
                    if half and self.now() - self._renewed >= half:
                        m, fresh = router.renew()
                        self._renewed = self.now()
                    else:
                        ok, ip = router.check()
                        if ok:
                            m, fresh = dict(router.mapping, external_ip=ip or router.mapping["external_ip"]), False
                        else:
                            m, fresh = router.renew()
                            self._renewed = self.now()
            except RouterError as ex:
                self._fail(cfg, ex)
                return self.RETRY[min(self.failures - 1, len(self.RETRY) - 1)] if self.failures else self.CHECK
            self.failures = 0
            self._ok(cfg, router, m, fresh)
            half = (m["lease"] or 0) / 2
            return max(30, min(self.CHECK, half or self.CHECK))

    def _changed(self, **new):
        old = {k: self.state.get(k) for k in new}
        self.state.update(new)
        if old != {k: self.state.get(k) for k in new}:
            self.version += 1
            if self.on_change:
                try:
                    self.on_change(dict(self.state))
                except Exception as ex:           # noqa: BLE001 - a listener must not stop the loop
                    log("remote: reach listener:", repr(ex))

    def _ok(self, cfg, router, m, fresh):
        kind = router_classify(m["external_ip"])
        mode = "internet" if kind == "public" else "cgnat" if kind in self.PROBLEMS else "error"
        problem = self.PROBLEMS.get(kind)
        key = (m["external_ip"], m["port"], m["method"])
        new = key != (self.state["external"], self.state["port"], self.state["method"]) or fresh
        self._changed(mode=mode, method=m["method"], external=m["external_ip"], port=m["port"], error=None if mode != "error" else "bad_address",
                      problem=problem, checking=False)
        self.state["lastRenew"] = int(self.now())
        if self.state["since"] is None or new:
            self.state["since"] = int(self.now())
        if new:
            log("remote: reachable from the Internet at %s:%s (%s)" % (m["external_ip"], m["port"], m["method"]) if mode == "internet"
                else "remote: the router's external address %s is %s" % (m["external_ip"], problem or "not usable"))
            if self.publish_check:
                self.state["publishCheck"] = self.publish_check()
        self._remember(router)
        self._ipv6(cfg, router)

    def _ipv6(self, cfg, router):
        addrs = self.ipv6()
        if not addrs:
            self.state["ipv6"] = None
            return
        status = "off"
        if cfg.get("ipv6"):
            status = router.open_pinhole(addrs[0], self.port)
        elif router.pinhole:
            router.close_pinhole()                  # switched off: the hole goes now, not at the next stop
        self._changed(ipv6={"address": addrs[0], "pinhole": status})

    def _fail(self, cfg, ex):
        self.failures += 1
        mode = "manual" if ex.code in ("no_answer", "denied", "port_match", "no_address") else "error"
        log("remote: router: cannot open the port (%s)" % ex)
        self._changed(mode=mode, method=None, external=None, port=None, error=ex.code, problem=None, checking=False)
        self.state["since"] = self.state["since"] or int(self.now())

    def _publish_mode(self, cfg, _):
        """Automatic opening is off: the person forwards the port, with a public name or without."""
        self._changed(mode="manual", method=None, external=None, port=None, error=None, problem=None, checking=False)

    # ---- the record of our mapping (so that a crash or a restart can still take it away)

    def _remember(self, router):
        m = router.mapping
        if self.state_file and m:
            remote_write_private(self.state_file, json.dumps({"method": m["method"], "gateway": m["gateway"], "port": m["port"],
                                                             "internal": router.internal_ip, "local": self.port,
                                                             "nonce": router.nonce.hex(), "igd": router.igd if m["method"] == "igd" else None}))

    def _forget(self):
        if self.state_file:
            try:
                os.remove(self.state_file)
            except OSError:
                pass

    def cleanup_leftover(self):
        """Remote access is off but a mapping of ours was left (a crash): take it away, only if the router says it is ours."""
        try:
            with open(self.state_file) as f:
                rec = json.load(f)
        except (OSError, ValueError, TypeError):
            return False
        try:
            r = (self.make_router or Router)(rec["internal"], rec["local"], [rec["gateway"]], forbidden=[self.pair_port], logf=log)
            r.nonce = bytes.fromhex(rec["nonce"])
            r.igd = rec.get("igd")
            if rec["method"] == "igd" and not r.igd:
                r.igd = r.find_igd()
            r.method, r.gateway = rec["method"], rec["gateway"]
            r.mapping = {"method": rec["method"], "gateway": rec["gateway"], "port": rec["port"], "external_ip": None, "lease": 0,
                         "since": 0, "renewed": 0, "permanent": False}
            if rec["method"] != "igd" or r.igd:
                r.close(2.0)
        except (KeyError, ValueError, TypeError, RouterError) as ex:
            log("remote: leftover mapping not removed:", repr(ex))
        self._forget()
        return True

    # ---- what the rest of the server asks

    def endpoints(self, public_host=""):
        """{"wan": "host:port" or None, "wan6": "[addr]:port" or None}: the Internet addresses the phone may try."""
        s = self.state
        wan = None
        if public_host:
            wan = "%s:%d" % ("[%s]" % public_host if ":" in public_host else public_host, s["port"] or self.port)
        elif s["mode"] == "internet" and s["external"]:
            wan = "%s:%d" % (s["external"], s["port"])
        v6 = s.get("ipv6")
        wan6 = "[%s]:%d" % (v6["address"], self.port) if v6 and v6.get("pinhole") not in ("refused", "off") else None
        return {"wan": wan, "wan6": wan6}

    def status(self):
        with self.lock:
            return dict(self.state, version=self.version)


class DuckDns:
    """Keeps a DuckDNS name pointed at this home's Internet address: one GET to https://www.duckdns.org/update when the
    address changes (and once every 6 hours, so that a lost update heals), nothing else leaves the server, and the token never
    appears in a log. `addresses()` -> (ipv4 or None, ipv6 or None) as the router thread knows them; when there is none the
    request leaves `ip` out and DuckDNS takes the address the request came from. The token lives in a 0600 file."""
    URL = "https://www.duckdns.org/update"
    DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9\-]{0,61}[a-z0-9])?$")
    TOKEN_RE = re.compile(r"^[A-Za-z0-9\-]{8,64}$")
    REFRESH = 6 * 3600
    RETRY = (60, 300, 900, 3600)
    TICK = 120

    def __init__(self, token_file, domain, addresses, url=None, now=time.time, timeout=10):
        self.token_file, self.domain, self.addresses = token_file, self.clean_domain(domain), addresses
        self.url = url or self.URL
        self.now, self.timeout = now, timeout
        self.lock = threading.Lock()
        self.last = None                  # (ip4, ip6) of the last update DuckDNS accepted
        self.last_ok = 0
        self.failures = 0
        self.next_try = 0
        self.result = None                # "ok" | "ko" | "error" | None
        self.thread = None
        self._stop = threading.Event()
        self._wake = threading.Event()

    @classmethod
    def clean_domain(cls, value):
        """The sub-domain ("home" for home.duckdns.org), lower case; "" when empty; None when it is not a valid name."""
        v = str(value or "").strip().lower()
        if v.endswith(".duckdns.org"):
            v = v[:-len(".duckdns.org")]
        if not v:
            return ""
        return v if cls.DOMAIN_RE.match(v) else None

    def token(self):
        try:
            with open(self.token_file, encoding="utf-8") as f:
                t = f.read().strip()
        except OSError:
            return ""
        return t if self.TOKEN_RE.match(t) else ""

    def set_token(self, value):
        """Stores (or, with "", removes) the token. False when it does not look like one."""
        value = str(value or "").strip()
        if not value:
            try:
                os.remove(self.token_file)
            except OSError:
                pass
            return True
        if not self.TOKEN_RE.match(value):
            return False
        remote_write_private(self.token_file, value)
        return True

    def hostname(self):
        return self.domain + ".duckdns.org" if self.domain else ""

    def configured(self):
        return bool(self.domain and self.token())

    def scrub(self, text, token):
        return str(text).replace(token, "***") if token else str(text)

    def update(self):
        """One update now. Returns "ok", "ko" (DuckDNS refused: wrong name or token) or "error" (no answer)."""
        token = self.token()
        if not self.domain or not token:
            return None
        ip4, ip6 = self.addresses()
        q = {"domains": self.domain, "token": token}
        if ip4:
            q["ip"] = ip4
        if ip6:
            q["ipv6"] = ip6
        url = self.url + ("&" if "?" in self.url else "?") + urllib.parse.urlencode(q)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "oppo-usb-music"}), timeout=self.timeout) as r:
                answer = r.read(64).decode("ascii", "replace").strip()
        except (OSError, ValueError) as ex:                        # urllib.error.* are OSErrors
            log("remote: DuckDNS: no answer for %s (%s)" % (self.hostname(), self.scrub(ex, token)))
            return self.done("error", None)
        if answer.startswith("OK"):
            log("remote: DuckDNS: %s -> %s" % (self.hostname(), ", ".join(x for x in (ip4, ip6) if x) or "the address it saw"))
            return self.done("ok", (ip4, ip6))
        log("remote: DuckDNS: refused the update of %s (%s)" % (self.hostname(), self.scrub(answer[:20], token)))
        return self.done("ko", None)

    def done(self, result, sent):
        with self.lock:
            self.result = result
            if result == "ok":
                self.last, self.last_ok, self.failures, self.next_try = sent, self.now(), 0, 0
            else:
                self.next_try = self.now() + self.RETRY[min(self.failures, len(self.RETRY) - 1)]
                self.failures += 1
        return result

    def due(self):
        """Is an update needed now: the address differs from the last accepted one, or the last one is old."""
        if not self.configured():
            return False
        t = self.now()
        if t < self.next_try:
            return False
        return self.last is None or tuple(self.addresses()) != self.last or t - self.last_ok >= self.REFRESH

    def check(self):
        if self.due():
            self.update()

    def status(self):
        with self.lock:
            return {"domain": self.domain or "", "hostname": self.hostname(), "token": bool(self.token()), "result": self.result,
                    "lastOk": int(self.last_ok) if self.last_ok else None}

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self._stop.clear()
        self.thread = threading.Thread(target=self._run, name="duckdns", daemon=True)
        self.thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def poke(self):
        """The settings changed or the address did: look now."""
        with self.lock:
            self.next_try = 0
        self._wake.set()

    def _run(self):
        while not self._stop.is_set():
            try:
                self.check()
            except Exception as ex:                                   # noqa: BLE001 - the updater must not die
                log("remote: DuckDNS:", repr(ex)[:120])
            self._wake.wait(self.TICK)
            self._wake.clear()


class Remote:
    """What the rest of the server sees of remote access: the listener (when enabled), the pairing window and the
    administration API served on port 8098 (GET /api/remote, POST /api/remote/...)."""
    def __init__(self, folder, enabled, port, pair_port, bind="0.0.0.0", now=time.time, autoopen=False, gateway="",
                 public_host="", ipv6=False, make_router=None, duckdns_domain="", duckdns_url=None, duckdns_token=""):
        self.enabled = enabled
        self.port = port
        self.pair_port = pair_port
        self.bind = bind
        self.autoopen, self.gateway, self.public_host, self.ipv6 = bool(autoopen), gateway, public_host, bool(ipv6)
        self.registry = RemoteDevices(folder, now)
        self.pairing = RemotePairing(self.registry, pair_port, port, bind, now)
        self.pairing.on_revoked = lambda i: self.server and self.server.close_device(i)
        self.pairing.endpoints_fn = self.endpoints
        self.server = None
        self.error = None
        self.reach = RemoteReach(port, pair_port, self.reach_config, os.path.join(folder, "router.json"), make_router, now,
                                 self.publish_check, on_change=lambda _state: self.duckdns.poke())
        self.duckdns = DuckDns(os.path.join(folder, "duckdns.token"), duckdns_domain, self.duckdns_addresses, duckdns_url, now)
        if duckdns_token and not self.duckdns.token():
            self.duckdns.set_token(duckdns_token)                  # seeded from the environment, kept in the private file from here on

    def duckdns_addresses(self):
        """(IPv4, IPv6) the router thread found: what DuckDNS is told; None for what is not known (DuckDNS then takes the
        address the request came from)."""
        s = self.reach.state
        v6 = s.get("ipv6")
        return (s["external"] if s.get("mode") == "internet" and s.get("external") else None,
                v6["address"] if v6 and v6.get("pinhole") not in ("refused", "off") else None)

    # ---- from the Internet (milestone 3)

    def reach_config(self):
        gateways = router_candidates(self.gateway, APP_ADDRESS)
        return {"autoopen": self.autoopen, "gateways": gateways, "public_host": self.public_host, "ipv6": self.ipv6,
                "internal": self.internal_address(gateways)}

    @staticmethod
    def internal_address(gateways=()):
        """The address the router sees this host at (a mapping's internal client: MiniUPnPd wants it to be the requester's,
        which after Docker's masquerade is the host's): APP_ADDRESS, else the address that leads to the router."""
        try:
            ip = socket.gethostbyname(str(APP_ADDRESS or "").split(":")[0]) if APP_ADDRESS else ""
        except OSError:
            ip = ""
        if ip and not ip.startswith("127.") and not bridged(ip):
            return ip
        for g in gateways:
            ip = local_ip(g)
            if ip != "0.0.0.0" and not bridged(ip) and not ip.startswith("127."):
                return ip
        return None

    def publish_check(self):
        """Once per new mapping: does the host's own published port reach this server?"""
        if not self.server:
            return None
        host = self.internal_address() or "127.0.0.1"
        self.server.quiet_until = time.time() + 8
        return remote_publish_check(host, self.server.server_address[1], self.registry.server_spki())

    def endpoints(self, lan_host=None):
        """{"lan": "host:port", "wan": "ip-or-name:port" | None, "wan6": "[addr]:port" | None}."""
        port = self.server.server_address[1] if self.server else self.port
        out = {"lan": "%s:%d" % (lan_host, port) if lan_host else None}
        out.update(self.reach.endpoints(self.public_host or self.duckdns_host()) if self.enabled else {"wan": None, "wan6": None})
        return out

    def duckdns_host(self):
        """The DuckDNS name when it is set up (domain and token) and no public name was given: the phone tries it as the wan address."""
        return self.duckdns.hostname() if self.duckdns.configured() else ""

    def reach_status(self, host=None, local=None):
        st = self.reach.status()
        if not self.enabled:
            st = dict(st, mode="lan")
        elif not self.autoopen and st["mode"] == "lan":
            st = dict(st, mode="manual", checking=False)
        lan = self.lan_host(local, host)
        st.update(autoOpen=self.autoopen, publicHost=self.public_host, gateway=self.gateway, ipv6Flag=self.ipv6,
                  duckdns=self.duckdns.status(), endpoints=self.endpoints(lan), manual={"port": self.port, "host": lan, "pairPortOpened": False})
        return st

    def apply_reach_settings(self, autoopen=None, public_host=None, gateway=None, ipv6=None):
        """Live (no restart): the router thread follows. Returns the saved values."""
        if autoopen is not None:
            self.autoopen = bool(autoopen)
        if public_host is not None:
            self.public_host = public_host
        if gateway is not None:
            self.gateway = gateway
        if ipv6 is not None:
            self.ipv6 = bool(ipv6)
        if self.enabled and self.server and self.autoopen:
            self.reach.start()
            self.reach.poke()
        elif not self.autoopen:
            self.reach.stop()           # the mapping goes
        self.reach.version += 1

    def shutdown(self):
        """The process ends (or the mapping must go before a restart): the router's mapping is removed."""
        try:
            self.duckdns.stop()
            self.reach.stop()
        except Exception as ex:          # noqa: BLE001 - never block an exit
            log("remote: shutdown:", repr(ex))

    def start(self):
        if not self.enabled:
            if os.path.exists(self.reach.state_file or ""):        # off, but a mapping of ours was left by a crash
                threading.Thread(target=self.reach.cleanup_leftover, daemon=True).start()
            return
        if self.server:
            return
        try:
            self.server = RemoteServer((self.bind, self.port), self.registry, self.registry.now)
        except OSError as ex:
            self.error = "port"
            log("remote access: cannot listen on port", self.port, repr(ex))
            return
        self.reach.port = self.server.server_address[1]
        self.duckdns.start()
        self.server.endpoints = lambda local: self.endpoints(self.lan_host(local))
        self.server.start()
        log("remote access: mutual TLS on port %d (pairing port %d, opened on demand)" % (self.port, self.pair_port))
        if self.autoopen:
            log("remote: router candidates: %s (internal address %s)" % (", ".join(self.reach_config()["gateways"]) or "none", self.reach_config()["internal"]))
            self.reach.start()

    def stop(self):
        self.duckdns.stop()
        self.reach.stop()
        server, self.server = self.server, None
        self.pairing.cancel()
        if server:
            server.stop()

    def status(self, unlocked=True, ip=None, host=None, local=None):
        reg = self.registry
        out = {"supported": True, "enabled": self.enabled, "running": bool(self.server), "error": self.error,
               "port": self.port, "pairPort": self.pair_port, "pinSet": reg.pin_set(), "locked": not unlocked,
               "lockedFor": reg.pin_locked_for(ip), "reach": {"mode": "lan"}, "maxDevices": REMOTE_MAX_DEVICES,
               "idleDays": REMOTE_IDLE_DAYS}
        if not unlocked:
            return out
        out["reach"] = self.reach_status(host, local)
        live = set(self.server.conns.values()) if self.server else set()
        out["devices"] = [{"id": d["id"], "name": d["name"], "created": d["created"], "lastSeen": d.get("lastSeen"),
                           "lastIp": d.get("lastIp"), "live": d["id"] in live} for d in reg.active()]
        out["pairing"] = self.pairing.status()
        return out

    @staticmethod
    def _clean_name(value):
        return re.sub(r"[\x00-\x1f\"`$\\<>&]", "", str(value or "")).strip()[:40]

    @staticmethod
    def lan_host(local=None, host=None):
        """The address the phone is told to reach the server at: this server's own LAN address (the configured one, else
        the one the page was served on), never a name the page's client chose; the Host header only as the last resort."""
        for cand in (APP_ADDRESS, local):
            if cand and not bridged(cand) and cand not in ("0.0.0.0", "::") \
                    and not str(cand).startswith("127.") and re.match(r"^[A-Za-z0-9.\-]+$", str(cand)):
                return cand
        host = str(host or "")
        host = "" if host.startswith("[") else re.sub(r":\d+$", "", host)
        if host and re.match(r"^[A-Za-z0-9.\-]+$", host) and not host.startswith(("localhost", "127.")):
            return host
        return None

    HOST_RE = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)*$")

    def reach_settings(self, body):
        """POST /api/remote/reach/settings {autoOpen, publicHost, gateway, ipv6}: any of them; saved at once, no restart."""
        new, saved = {}, {}
        if "autoOpen" in body:
            if not isinstance(body["autoOpen"], bool):
                return 400, {"error": "bad_request"}
            new["autoopen"], saved["remote_autoopen"] = body["autoOpen"], body["autoOpen"]
        if "ipv6" in body:
            if not isinstance(body["ipv6"], bool):
                return 400, {"error": "bad_request"}
            new["ipv6"], saved["remote_ipv6"] = body["ipv6"], body["ipv6"]
        if "publicHost" in body:
            host = str(body["publicHost"] or "").strip().lower()
            if host.startswith("[") and host.endswith("]"):
                host = host[1:-1]
            if host:
                try:
                    ok = ipaddress.ip_address(host).is_global           # a public address: not this host, not a LAN one
                except ValueError:
                    ok = bool(self.HOST_RE.match(host)) and not host.startswith(("localhost", "127."))
                if not ok:
                    return 400, {"error": "bad_host"}
            new["public_host"], saved["remote_public_host"] = host, host
        if "duckdnsDomain" in body:
            dom = DuckDns.clean_domain(body["duckdnsDomain"]) if isinstance(body["duckdnsDomain"], str) else None
            if dom is None:
                return 400, {"error": "bad_duckdns_domain"}
            saved["remote_duckdns_domain"] = dom
        if "duckdnsToken" in body:
            tok = body["duckdnsToken"]
            if not isinstance(tok, str) or (tok.strip() and not DuckDns.TOKEN_RE.match(tok.strip())):
                return 400, {"error": "bad_duckdns_token"}
        if "gateway" in body:
            gw = str(body["gateway"] or "").strip()
            if gw and not all(re.match(r"^\d{1,3}(\.\d{1,3}){3}$", x) for x in re.split(r"[,\s]+", gw) if x):
                return 400, {"error": "bad_gateway"}
            new["gateway"], saved["remote_gateway"] = gw, gw
        if "duckdnsToken" in body:                      # everything checked: only now does anything change
            self.duckdns.set_token(body["duckdnsToken"])
        if saved:
            save_settings_quiet(saved)
        if "remote_duckdns_domain" in saved:
            self.duckdns.domain = saved["remote_duckdns_domain"]
        if "duckdnsDomain" in body or "duckdnsToken" in body:
            self.duckdns.last = None
            self.duckdns.poke()
        self.apply_reach_settings(**new)
        return 200, {"ok": True}

    def admin(self, method, path, body, token=None, host=None, ip=None, local=None):
        """(HTTP status, body) of the administration API. Everything but the (reduced) status and the PIN check
        needs the PIN's token (header X-Remote-Admin) when a PIN is set."""
        reg = self.registry
        rest = path[len("/api/remote"):].strip("/")
        if method == "GET":
            if rest:
                return 404, {"error": "not_found"}
            return 200, self.status(reg.unlocked(token), ip, host, local)
        if method != "POST":
            return 405, {"error": "bad_method"}
        if rest == "" and body.get("action"):
            rest = str(body["action"]).replace("_", "/")
        if rest == "pin/verify":
            tok, err = reg.pin_verify(body.get("pin"), ip)
            if err:
                return (429 if err == "pin_locked" else 403), {"error": err, "lockedFor": reg.pin_locked_for(ip)}
            return 200, {"ok": True, "token": tok}
        if not reg.unlocked(token):
            return 403, {"error": "pin_required"}
        parts = rest.split("/")
        if rest in ("enable", "disable"):
            on = rest == "enable"
            if on != self.enabled:
                if not on:
                    self.reach.stop()                  # the router's mapping goes before the restart
                save_settings_and_restart({"remote_enabled": on})
                return 200, {"ok": True, "restarting": True}
            return 200, {"ok": True}
        if rest == "reach/settings":
            return self.reach_settings(body)
        if rest == "reach/refresh":
            if self.enabled and self.server and self.autoopen:
                self.reach.start()
                self.reach.poke()
            return 200, {"ok": True}
        if rest == "pairing/start":
            if not (self.enabled and self.server):
                return 409, {"error": "remote_off"}
            host = self.lan_host(local, host)
            if not host:
                return 409, {"error": "no_address"}
            try:
                return 200, self.pairing.start(host)
            except OSError as ex:
                log("remote: cannot open the pairing port", self.pair_port, repr(ex))
                return 409, {"error": "pair_port"}
        if rest == "pairing/cancel":
            self.pairing.cancel()
            return 200, {"ok": True}
        if len(parts) == 3 and parts[0] == "device" and re.match(r"^[0-9a-f]{16}$", parts[1]):
            if parts[2] == "revoke":
                dev = next((d for d in reg.active() if d["id"] == parts[1]), None)
                if not reg.revoke(parts[1]):
                    return 404, {"error": "not_found"}
                log("remote: device \"%s\" (%s) revoked from %s" % (dev["name"] if dev else "?", parts[1], ip or "?"))
                if self.server:
                    self.server.close_device(parts[1])
                return 200, {"ok": True}
            if parts[2] == "rename":
                name = self._clean_name(body.get("name"))
                if not name:
                    return 400, {"error": "bad_request"}
                dev = next((d for d in reg.active() if d["id"] == parts[1]), None)
                old = dev["name"] if dev else "?"
                if not reg.rename(parts[1], name):
                    return 404, {"error": "not_found"}
                log("remote: device \"%s\" (%s) renamed \"%s\" from %s" % (old, parts[1], name, ip or "?"))
                return 200, {"ok": True}
        if rest == "pin/set":
            try:
                reg.pin_store(body.get("pin"))
            except ValueError:
                return 400, {"error": "bad_pin"}
            return 200, {"ok": True, "token": reg.new_token()}
        if rest == "pin/clear":
            reg.pin_clear()
            return 200, {"ok": True}
        if rest == "reset":
            self.pairing.cancel()
            self.reach.stop()                          # the mapping goes with the identity; the new process opens it again
            ids = [d["id"] for d in reg.active()]
            reg.reset()
            if self.server:
                for i in ids:
                    self.server.close_device(i)
                save_settings_and_restart({"remote_enabled": self.enabled})       # the listener takes the new identity
                return 200, {"ok": True, "restarting": True}
            return 200, {"ok": True}
        return 404, {"error": "not_found"}


REMOTE = Remote(os.path.join(DATA_DIR, "remote"), bool(SETTINGS["remote_enabled"]), int(SETTINGS["remote_port"]),
                int(SETTINGS["remote_pair_port"]), autoopen=bool(SETTINGS["remote_autoopen"]), gateway=SETTINGS["remote_gateway"],
                public_host=SETTINGS["remote_public_host"], ipv6=bool(SETTINGS["remote_ipv6"]),
                duckdns_domain=SETTINGS["remote_duckdns_domain"], duckdns_token=ENV("REMOTE_DUCKDNS_TOKEN", "").strip())
atexit.register(REMOTE.shutdown)               # a clean exit (SIGTERM goes through sys.exit) takes the router's mapping away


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

    def app_base(self):
        """This server's address as the page reached it (for the OPPO and the USB player), else the LAN one."""
        host = self.headers.get("Host") or ""
        return ("http://" + host) if re.match(r"^[A-Za-z0-9.\-]+(:\d+)?$", host) and not host.startswith(("localhost", "127.")) else DLNA_BASE

    def send_bytes(self, data, ctype, filename=None):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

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
            if what == "queue":                 # the USB player's queue is in the status (now.queue): no file states
                return self.send_json({"tracks": []})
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
        if not PI:
            return self.send_json({"error": "not_configured"}, 409)
        started = time.time()
        try:
            result = PI.play_tidal(kind, ident, ids, body.get("start") or 0, shuffle=bool(body.get("shuffle")),
                                   start_id=str(body.get("startId") or "") or None)
            log("play: started on the USB player in %.1f s" % (time.time() - started))
            return self.send_json(result)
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
                if not PI:
                    return self.send_json({"error": "not_configured"}, 409)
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
            if not PI:
                return self.send_json({"error": "not_configured"}, 409)
            return self.send_json(getattr(PI, "play_uid" if name == "play" else name)(body))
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
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def remote_api(self, method, url, body):
        """Remote access administration (the page's settings): see Remote.admin. A PIN, when set, is checked there."""
        problem = remote_request_problem(method, self.headers)
        if problem:
            return self.send_json({"error": problem}, 403)
        code, obj = REMOTE.admin(method, url.path, body, self.headers.get("X-Remote-Admin"), self.headers.get("Host"),
                                 self.client_address[0], self.connection.getsockname()[0])
        return self.send_json(obj, code)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(url.query)
        if url.path == "/api/remote" or url.path.startswith("/api/remote/"):
            return self.remote_api("GET", url, {})
        if url.path.startswith("/pi/tidal/"):
            return self.send_pi_tidal(url.path)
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
                path = artist_image_file(artist, (q.get("kind") or ["photo"])[0])
                if not path:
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
            return self.send_json(artist_detail(artist))
        if url.path.startswith("/api/album/") and url.path.endswith("/info"):
            album = LIB.album(url.path.split("/")[3])
            if not album:
                return self.send_json({"error": "not_found"}, 404)
            return self.send_json(album_info_view(album))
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
            info = album_detail(album)
            return self.send_json(info)
        if url.path.startswith(("/api/tidal/", "/api/cover/t")):
            return self.tidal_get(url, q)
        if url.path == "/api/tv/scene":                    # the player's TV page (player patch 1.4+)
            if not PI:
                return self.send_json({"error": "not_configured"}, 409)
            try:
                text = TvScene.scene((q.get("lang") or ["fr"])[0], (q.get("scene") or [""])[0])
            except Exception as ex:                      # noqa: BLE001 - the page keeps its last scene
                log("tv scene failed:", repr(ex))
                return self.send_json({"error": "scene_failed"}, 500)
            if text is None:
                self.send_response(204)
                self.end_headers()
                return
            data = text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if url.path.startswith("/api/tv/img/"):            # the player's TV page: covers and its background
            if url.path == "/api/tv/img/kbd.png":
                path = TvImages.keyboard(TvScene.KEYS, 6, 84, 72, 94, 84)
                if not path:
                    return self.send_json({"error": "not_found"}, 404)
                return self.send_file(path, "image/png", "public, max-age=604800")
            m = re.fullmatch(r"/api/tv/img/(cover|bg)/([A-Za-z0-9_-]{0,48})\.jpg", url.path)
            if not m:
                return self.send_json({"error": "not_found"}, 404)
            arg = lambda k, d="": (q.get(k) or [d])[0]
            try:
                if m.group(1) == "cover":
                    path = TvImages.cover(m.group(2), int(arg("s", "172")), arg("f") if arg("f") in ("round", "logo") else "", arg("b")[:16])
                else:
                    path = TvImages.background("" if m.group(2) == "none" else m.group(2), arg("l"))
            except (OSError, ValueError) as ex:
                log("tv image failed:", url.path, repr(ex))
                path = None
            if not path:
                return self.send_json({"error": "not_found"}, 404)
            return self.send_file(path, "image/png" if path.endswith(".png") else "image/jpeg", "public, max-age=604800")
        if url.path.startswith("/api/cover/"):
            album = LIB.album(url.path.rsplit("/", 1)[1])
            if not album or not album["cover"]:
                return self.send_json({"error": "not_found"}, 404)
            path, ctype = album_cover_file(album, q.get("s", ["300"])[0])
            if not path:
                return self.send_json({"error": "not_found"}, 404)
            return self.send_file(path, ctype, "public, max-age=604800")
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
        if url.path == "/api/status":
            if not PI:
                return self.send_json({"reachable": False, "configured": False})
            return self.send_json(PI.status())
        if url.path == "/api/queue":
            try:
                if not PI:
                    return self.send_json({"error": "not_configured"}, 409)
                return self.send_json(PI.view((q.get("from") or [None])[0], (q.get("limit") or [None])[0]))
            except ValueError as ex:
                return self.send_json({"error": str(ex)}, 400)
        if url.path == "/api/roon":
            return self.send_json(ROON.view())
        if url.path.startswith("/api/roon/cover/"):
            m = re.fullmatch(r"/api/roon/cover/([0-9a-f]{16})\.jpg", url.path)
            path = ROON.cover_file(m.group(1)) if m else None
            if not path or not os.path.isfile(path):
                return self.send_json({"error": "not_found"}, 404)
            with open(path, "rb") as f:
                png = f.read(4) == b"\x89PNG"
            return self.send_file(path, "image/png" if png else "image/jpeg", "public, max-age=86400")
        if url.path == "/api/settings":
            return self.send_json(settings_view())
        if url.path == "/api/player/setup":
            return self.send_json(PlayerSetup.view())
        if url.path.startswith("/api/oppo-patch/"):
            meta = OppoPatch.ensure()
            if url.path == "/api/oppo-patch/manifest":         # read by the patch's update.sh on the OPPO
                if "have=" in (url.query or ""):
                    OppoPatch.record(url.query, self.client_address[0], "check")
                if not meta:
                    return self.send_json({"error": "no_player_patch"}, 404)
                return self.send_bytes(("version=%s\nmd5=%s\n" % (meta["version"], meta["md5"])).encode(), "text/plain; charset=utf-8")
            if url.path == "/api/oppo-patch/bundle.tar.gz":
                return self.send_file(os.path.join(OppoPatch.DIR, "bundle.tar.gz"), "application/gzip", "no-store")
            if url.path == "/api/oppo-patch/stick.zip":        # the USB stick, with this server's address
                host = self.headers.get("Host") or ""
                base = ("http://" + host) if re.match(r"^[A-Za-z0-9.\-]+(:\d+)?$", host) and not host.startswith(("localhost", "127.")) else DLNA_BASE
                try:
                    return self.send_bytes(OppoPatch.stick_zip(base), "application/zip", "oppo-dac71-usb-stick.zip")
                except RuntimeError as ex:
                    return self.send_json({"error": str(ex)}, 404)
            if url.path == "/api/oppo-patch/report":           # update.sh: how an update went
                q = urllib.parse.parse_qs(url.query or "")
                event = (q.get("event") or [""])[0]
                if event not in ("updated", "failed"):
                    return self.send_json({"error": "bad_request"}, 400)
                OppoPatch.record(url.query, self.client_address[0], event)
                return self.send_json({"ok": True})
            if url.path == "/api/oppo-patch/info":
                return self.send_json(dict(meta or {}, oppo=OppoPatch.view()))
            if url.path == "/api/oppo-patch/install":
                return self.send_json(PatchInstall.view())
            return self.send_json({"error": "not_found"}, 404)
        if url.path in ("/api/dac/fw/mch.bin", "/api/dac/fw/oppo.bin"):    # read by the USB player's agent
            DacFirmware.ensure()
            return self.send_file(os.path.join(DacFirmware.DIR, url.path.rsplit("/", 1)[1]), "application/octet-stream", "no-store")
        if url.path == "/api/dac/flash":
            return self.send_json(DacFlash.view())
        if url.path == "/api/dac/firmware":
            return self.send_json(DacFirmware.ensure() or {})
        if url.path == "/api/jb":
            return self.send_json(Jailbreak.view())
        if url.path == "/api/jb/patch":
            return self.send_json({"lost": patch_lost()})
        if url.path == "/api/jb/sticks":
            return self.send_json(Jailbreak.sticks())
        if url.path.startswith("/api/jb/file/"):            # read by the USB player's agent
            try:
                local = Jailbreak.file_path(url.path.rsplit("/", 1)[1])
            except (RuntimeError, OSError) as ex:
                return self.send_json({"error": str(ex)}, 502)
            if not local:
                return self.send_json({"error": "not_found"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(os.path.getsize(local)))
            self.end_headers()
            with open(local, "rb") as f:
                shutil.copyfileobj(f, self.wfile, 1 << 20)
            return None
        if url.path == "/api/jb/zip":                       # the stick without a USB player
            q = urllib.parse.parse_qs(url.query or "")
            kind, region = (q.get("kind") or ["jailbreak"])[0], (q.get("region") or [""])[0]
            try:
                return Jailbreak.zip_to(self, kind, region, self.app_base())
            except (RuntimeError, OSError) as ex:
                return self.send_json({"error": str(ex)}, 409)
        if url.path == "/api/setup/state":
            return self.send_json(setup_state())
        if url.path == "/api/setup/scan":
            return self.send_json(FirstSetup.view())
        if url.path == "/api/updates":
            return self.send_json(Updates.view())
        if url.path == "/api/favorites":
            return self.send_json(FAVORITES.get())
        if url.path == "/api/later":
            return self.send_json(later_ids())
        if url.path == "/api/folders":
            return self.send_json(library_folders())
        if url.path == "/api/playlists":
            return self.send_json(library_playlists())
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
                                   "learn": dict(getattr(PI, "learn", None) or {}) if PI else {},
                                   "mpd": PI.index_progress() if PI else {}})
        if url.path == "/api/stats":
            return self.send_json(LIB.stats())
        if url.path == "/api/sacd":
            try:
                return self.send_json({"priority": PI.sacd_priority() if PI else None})
            except (OSError, RuntimeError, sqlite3.Error) as ex:
                log("SACD priority unavailable:", repr(ex))
                return self.send_json({"priority": None})
        if url.path == "/api/events":
            return self.send_json(list(PUSH_EVENTS))
        return self.send_json({"error": "not_found"}, 404)

    def player_post(self, action, body):
        """The USB player's install assistant (see PlayerSetup)."""
        if action == "scan":
            return self.send_json(PlayerSetup.scan())
        if action == "connect":
            host, user, password = (str(body.get(k) or "").strip() for k in ("host", "user", "password"))
            if not host or not user or not password or not HOST_RE.match(host):
                return self.send_json({"error": "bad_request"}, 400)
            return self.send_json(PlayerSetup.connect(host, user, password))
        if action == "probe":
            music = str(body.get("music") or "").strip()
            if not re.match(r"^(nfs|smb)://[^/\s]+/\S.*$", music):
                return self.send_json({"error": "bad_share"}, 400)
            PlayerSetup.probe(music, str(body.get("smb_user") or ""), str(body.get("smb_password") or ""))
            return self.send_json(PlayerSetup.view())
        if action == "install":
            music = str(body.get("music") or "").strip()
            if not re.match(r"^(nfs|smb)://[^/\s]+/\S.*$", music):
                return self.send_json({"error": "bad_share"}, 400)
            server = str(body.get("server") or "").strip().rstrip("/")
            if not re.match(r"^https?://[^/\s]+$", server) or re.match(r"^https?://(localhost|127\.)", server):
                server = DLNA_BASE
            name = re.sub(r"[\x00-\x1f\"`$\\]", "", str(body.get("name") or "OPPO UDP-205"))[:40] or "OPPO UDP-205"
            PlayerSetup.install({"server": server, "music": music, "name": name,
                                 "smb_user": str(body.get("smb_user") or ""), "smb_password": str(body.get("smb_password") or ""),
                                 "airplay": bool(body.get("airplay")), "spotify": bool(body.get("spotify")),
                                 "upnp": bool(body.get("upnp")), "roon": bool(body.get("roon")), "dsp": body.get("dsp", True) is not False,
                                 "updates": bool(body.get("updates"))})
            return self.send_json(PlayerSetup.view())
        if action == "reset":
            if PlayerSetup.state.get("phase") in ("installing", "updating"):
                return self.send_json({"error": "busy"}, 409)
            PlayerSetup.reset()
            try:
                os.remove(SETUP_FILE)
            except OSError:
                pass
            return self.send_json(PlayerSetup.view())
        if action in ("update", "options"):
            if playing_now():
                return self.send_json({"error": "playing"}, 409)
            changes = None
            if action == "options":               # Settings › USB player: its renderers and its name, without reinstalling
                changes = {x: bool(body.get(x)) for x in PLAYER_RENDERERS if x in body}
                if "name" in body:
                    name = re.sub(r"[\x00-\x1f\"`$\\]", "", str(body.get("name") or "")).strip()[:40]
                    if name:
                        changes["name"] = name
                if not changes:
                    return self.send_json({"error": "bad_request"}, 400)
            try:
                PlayerSetup.update_player(password=str(body.get("password") or "") or None, changes=changes)
            except RuntimeError as ex:
                return self.send_json({"error": str(ex)}, 409)
            return self.send_json(PlayerSetup.view())
        return self.send_json({"error": "not_found"}, 404)

    PHONE_DIAG_MAX = 16 * 1024

    def phone_diag(self):
        """POST /api/phone/diag {text <= 16 KB}: what the phone app shows when it cannot reach the paired server. Local addresses only
        (the plain port is never reachable from outside anyway); the text is cleaned of control characters and written to the log."""
        try:
            local = ipaddress.ip_address(self.client_address[0].split("%")[0]).is_private
        except ValueError:
            local = False
        if not local:
            return self.send_json({"error": "forbidden"}, 403)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length <= 0 or length > self.PHONE_DIAG_MAX * 2:
            return self.send_json({"error": "bad_request"}, 413 if length > 0 else 400)
        try:
            body = json.loads(self.rfile.read(length))
            text = body["text"] if isinstance(body, dict) else None
        except (ValueError, KeyError, RecursionError):
            text = None
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8", "replace")) > self.PHONE_DIAG_MAX:
            return self.send_json({"error": "bad_request"}, 400)
        text = "".join(ch for ch in text if ch in "\n\t" or (ch >= " " and ch != "\x7f" and not "\x80" <= ch < "\xa0" and ch not in "\u2028\u2029"))
        if not PHONE_DIAG_LIMITER.take(self.client_address[0]):         # 5 an hour per address: the log cannot be flooded from the network
            return self.send_json({"error": "rate_limited"}, 429)
        log("phone diag from %s:\n%s" % (self.client_address[0], "\n".join("  | " + line for line in text.split("\n"))))
        return self.send_json({"ok": True})

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/api/jb/backup":                     # the USB player sends the player's backup (raw files)
            return self.send_json(Jailbreak.receive_backup(self, url.query))
        if url.path == "/api/phone/diag":                    # a phone's diagnostic over the plain port: local network only, logged, never stored or run
            return self.phone_diag()
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except ValueError:
            return self.send_json({"error": "bad_request"}, 400)
        if url.path == "/api/remote" or url.path.startswith("/api/remote/"):
            return self.remote_api("POST", url, body if isinstance(body, dict) else {})
        if url.path.startswith("/api/tidal/"):
            return self.tidal_post(url, body)
        if url.path.startswith("/api/queue/"):
            return self.queue_post(url, body)
        if url.path.startswith("/api/radio/"):
            return self.radio_post(url, body)
        try:
            if url.path == "/api/tv/key":                 # a key of the player's TV page
                try:
                    TvScene.key(str(body.get("key") or ""), str(body.get("item") or ""))
                except Exception as ex:                  # noqa: BLE001 - the page carries on with its scene
                    log("tv key failed:", body.get("key"), body.get("item"), repr(ex))
                return self.send_json({"ok": True})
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
                if not PI:
                    return self.send_json({"error": "not_configured"}, 409)
                started = time.time()
                PI.play(album, None if disc is None else int(disc), None if track is None else int(track))
                log("play: started on the USB player in %.1f s" % (time.time() - started))
                remember_played(album["id"])
                return self.send_json({"ok": True, "player": "pi"})
            if url.path in ("/api/sacd", "/api/seek") and not PI:
                return self.send_json({"error": "not_configured"}, 409)
            if url.path == "/api/sacd":
                return self.send_json({"ok": True, "restarted": PI.set_sacd_priority(str(body.get("priority", "")))})
            if url.path == "/api/seek":
                PI.seek(float(body.get("position", 0)))
                return self.send_json({"ok": True})
            if url.path == "/api/key" and PI and str(body.get("key", "")) in (
                    "toggle", "play", "pause", "next", "prev", "stop", "repeat_all", "repeat_one", "repeat_off", "shuffle"):
                log("key for the USB player:", body.get("key"))
                return self.send_json({"ok": True, "reply": PI.key(str(body.get("key"))), "player": "pi"})
            if url.path == "/api/key":                # the OPPO's remote keys (power, Pure Audio, menus…)
                agent = self.headers.get("User-Agent") or ""
                origin = ("android app" if "OppoMusicAndroid" in agent else "android notification" if "Dalvik" in agent
                          else "page" if "Mozilla" in agent else "other client (%s)" % agent[:40])
                log("key from the %s:" % origin, str(body.get("key", ""))[:20])
                return self.send_json({"ok": True, "reply": OPPO.key(str(body.get("key", "")))})
            if url.path == "/api/setup/scan":
                return self.send_json(FirstSetup.scan(str(body.get("host") or "")))
            if url.path in ("/api/dac/flash", "/api/dac/test"):
                try:
                    if url.path == "/api/dac/test":
                        return self.send_json(dac_channel_test(int(body.get("channel") or 0)))
                    return self.send_json(DacFlash.start(str(body.get("target") or "")))
                except (RuntimeError, ValueError) as ex:
                    return self.send_json({"error": str(ex)}, 409)
            if url.path == "/api/oppo-patch/install":     # the player patch over SSH (jailbroken OPPO with SSH)
                ip = str(body.get("ip") or OPPO_HOST or "").strip()
                if not HOST_RE.match(ip):
                    return self.send_json({"error": "bad_address"}, 400)
                if playing_now():
                    return self.send_json({"error": "playing"}, 409)
                host = self.headers.get("Host") or ""
                base = ("http://" + host) if re.match(r"^[A-Za-z0-9.\-]+(:\d+)?$", host) and not host.startswith(("localhost", "127.")) else DLNA_BASE
                return self.send_json(PatchInstall.start(ip, str(body.get("password") or "") or None, base))
            if url.path == "/api/jb/power":
                ip = str(body.get("ip") or "").strip()
                if not HOST_RE.match(ip):
                    return self.send_json({"error": "bad_address"}, 400)
                return self.send_json(oppo_power_on(ip))
            if url.path in ("/api/jb/stick", "/api/jb/read", "/api/jb/answer"):
                try:
                    if url.path == "/api/jb/answer":
                        a = body.get("answer")
                        return self.send_json(dict(Jailbreak.save(answer=a if a in (True, False) else None), ok=True))
                    if playing_now():
                        return self.send_json({"error": "playing"}, 409)
                    if url.path == "/api/jb/read":
                        return self.send_json(Jailbreak.read(str(body.get("dev") or "")))
                    return self.send_json(Jailbreak.start(str(body.get("kind") or ""), str(body.get("dev") or ""),
                                                          str(body.get("region") or ""), self.app_base()))
                except RuntimeError as ex:
                    return self.send_json({"error": str(ex)}, 409)
            if url.path == "/api/setup/oppo":
                ip = str(body.get("ip") or "").strip()
                if not HOST_RE.match(ip):
                    return self.send_json({"error": "bad_address"}, 400)
                return self.send_json(FirstSetup.check_oppo(ip))
            if url.path == "/api/setup/save":
                settings, error = setup_save(body)
                if error:
                    return self.send_json({"error": error}, 400)
                return self.send_json({"ok": True, "restarting": True})
            if url.path == "/api/pi/hello":
                return self.send_json(pi_hello(body, self.client_address[0]))
            if url.path.startswith("/api/player/"):
                return self.player_post(url.path[12:], body)
            if url.path == "/api/updates/check":
                Updates.check()
                return self.send_json(Updates.view())
            if url.path == "/api/updates/apply":
                try:
                    return self.send_json(Updates.apply(str(body.get("what") or "all"), body.get("password") or None))
                except RuntimeError as ex:
                    return self.send_json({"error": str(ex)}, 409)
            if url.path == "/api/settings":
                settings, error = clean_settings(body)
                if error:
                    return self.send_json({"error": error}, 400)
                if not settings.get("app_address"):
                    seen = page_address(self.headers.get("Host"))
                    if seen:                      # a container's own address is no use to the player: the page's is
                        settings["app_address"] = seen
                        log("settings: this server's address taken from the page:", seen)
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
            if url.path == "/api/later":
                album_id, on = str(body.get("album", "")), bool(body.get("on"))
                if not LIB.album(album_id):
                    return self.send_json({"error": "not_found"}, 404)
                later_set(album_id, on)
                return self.send_json({"ok": True, "later": later_ids()})
            if url.path == "/api/dr":
                return self.send_json({"ok": True, "started": DR.start(), "dr": DR.state()})
            if url.path == "/api/covers":
                return self.send_json({"ok": True, "started": Covers.start(), "covers": Covers.state()})
            if url.path == "/api/test/oppo":
                host = str(body.get("oppo_host") or "").strip()
                if not host:
                    return self.send_json({"error": "oppo_host:required"}, 400)
                return self.send_json(probe_ip_control(host, str(body.get("oppo_ip_control") or "").strip()))
            if url.path == "/api/roon":
                try:
                    ROON.configure(body if isinstance(body, dict) else {})
                except ValueError as ex:
                    return self.send_json({"error": str(ex)}, 400)
                return self.send_json(ROON.view())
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
    does for the official app on port 4360. Answer 200; keep the recent events (Oppo.setup_item waits for one) and
    refresh the status."""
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
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_POST = do_GET



class QuietHTTPServer(ThreadingHTTPServer):
    """A page or a player leaving in the middle of a request (a closed tab, a phone asleep) is no error: those were
    printed as full tracebacks, which buried the real ones in the log."""
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def main():
    if not CONFIGURED:
        log("not set up yet: open the page's settings (the OPPO's and the USB player's addresses are needed)")
    log("OPPO USB Music", VERSION, "| music:", MUSIC_ROOT, "| libraries:", LIBRARIES or ["(all)"],
        "| OPPO:", OPPO_HOST, "| USB player:", SETTINGS["pi_host"] or "-",
        "| audio files:", "on" if AUDIO_FILES else "off", "| app address:", "%s:%d" % (APP_ADDRESS, PUSH_PORT))
    threading.Thread(target=Thumbs.setup, daemon=True).start()
    threading.Thread(target=volume_mode_sync, daemon=True).start()
    PlayerSetup.load()
    threading.Thread(target=Updates.loop, daemon=True).start()
    LIB.load_index()
    threading.Thread(target=lambda: (LIB.scan(), Watch.after_scan()), daemon=True).start()
    if DENON:
        DENON.start()
    if PI:
        log("Pi: MPD at %s:%d plays everything (the OPPO is its DAC)" % (PI.host, PI.port))
        PI.start()
        threading.Thread(target=RADIO.warm, daemon=True).start()
    if ROON.cfg["enabled"]:
        ROON.start()
    if TIDAL_ENABLED:
        log("Tidal: on | quality:", SETTINGS["tidal_quality"], "| cache:", SETTINGS["tidal_cache_dir"],
            "(share: %s, %d GB)" % (SETTINGS["tidal_cache_nfs"], SETTINGS["tidal_cache_gb"]))
        threading.Thread(target=tidal_prepare, daemon=True).start()
    if PUSH_PORT:
        try:
            push = QuietHTTPServer(("0.0.0.0", PUSH_PORT), PushHandler)
            push.daemon_threads = True
            threading.Thread(target=push.serve_forever, daemon=True).start()
        except OSError as ex:
            log("cannot listen for the OPPO's notifications on port", PUSH_PORT, repr(ex))
    REMOTE.start()
    server = QuietHTTPServer(("0.0.0.0", PORT), Handler)
    server.daemon_threads = True
    log("listening on port", PORT)
    # As PID 1 in a container, SIGTERM is ignored unless handled: docker stop would wait 10 s.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    server.serve_forever()


def run_newest_copy():
    """Runs the newest of the container's server.py and the update in DATA_DIR/app (see Updates.apply)."""
    base = ENV("OUM_BASE_SERVER") or os.path.abspath(__file__)
    os.environ["OUM_BASE_SERVER"] = base          # kept through the restarts (execv)
    best, best_key = base, None
    for path in (base, os.path.join(DATA_DIR, "app", "server.py")):
        try:
            with open(path, encoding="utf-8") as f:
                m = re.search(r'^VERSION = "([^"]+)"', f.read(), re.M)
        except OSError:
            continue
        key = version_key(m.group(1)) if m else None
        if key and (best_key is None or key > best_key):
            best, best_key = path, key
    if os.path.abspath(best) != os.path.abspath(__file__):
        log("running", best)
        os.execv(sys.executable, [sys.executable, best])


if __name__ == "__main__":
    run_newest_copy()
    main()
