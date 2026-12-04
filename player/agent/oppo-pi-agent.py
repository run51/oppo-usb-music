#!/usr/bin/env python3
"""oppo-pi-agent: who plays on the OPPO's USB DAC input from the Pi, and handing it over.

The USB link to the OPPO takes one player at a time (bit-perfect: nothing is mixed): MPD (OPPO USB Music), AirPlay
(shairport-sync), Spotify Connect (librespot / raspotify), Tidal Connect and Roon (Roon Bridge's RAATServer). The last one
started takes the DAC:
  - a renderer about to play (its hook calls POST /event {source, event: "start"}): MPD is stopped, or the renderer
    holding the DAC is restarted (its session drops), then the hook returns and the renderer opens the DAC;
  - OPPO USB Music about to play with MPD: POST /release {for: "mpd"} frees the DAC the same way;
  - Roon has no hook: RAATServer opens the DAC when a Roon zone plays, and the agent sees it as the owner (source
    "roon", with the stream's format from hw_params). Roon Bridge is stopped ("parked") whenever anything else takes the
    DAC, so that Roon can never hit a busy device, and started again once the DAC has been idle for a few seconds.
OPPO USB Music is told of every change (POST <OPPO_MUSIC_URL>/api/pi/source) so it wakes the OPPO, sets its USB input
and the amplifier's, and shows what plays; it can also ask GET /status. AirPlay's titles and cover come from
shairport-sync's metadata pipe, Spotify's from librespot's events; Tidal Connect taken when a phone connects to it.
It also keeps OPPO USB Music's libraries in MPD's music folder (POST /libraries {names}: a link made for each new one).
It also writes USB sticks plugged into the Pi for the OPPO's own USB port (/stick: the jailbreak, the way back,
the player patch) and reads them back. Standard library only. Port 8095 (LAN): /status, /cover/<source>, /event (from
this machine), /release, /libraries, /dsp, /dac, /stick.
"""
import base64, hashlib, json, math, os, re, socket, struct, subprocess, threading, time, urllib.request, wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONF = {"PORT": "8095", "CARD": "O71", "OPPO_MUSIC_URL": "", "AIRPLAY_PIPE": "/tmp/shairport-sync-metadata",
        "MPD": "127.0.0.1:6600", "MUSIC_MOUNT": "/mnt/musique", "MPD_MUSIC": "/var/lib/mpd/music"}
try:
    with open("/etc/default/oppo-pi-agent", encoding="utf-8") as f:
        for line in f:
            k, sep, v = line.strip().partition("=")
            if sep and not k.startswith("#"):
                CONF[k.strip()] = v.strip().strip('"')
except OSError:
    pass
STATUS = "/proc/asound/%s/pcm0p/sub0/status" % CONF["CARD"]
try:
    with open("/etc/oppo-usb-music/version", encoding="utf-8") as f:   # written by install.sh
        VERSION = f.read().strip() or None
except OSError:
    VERSION = None
UNITS = {"airplay": "shairport-sync", "spotify": "raspotify", "tidal": "tidal-connect"}
COMMS = {"mpd": "mpd", "shairport-sync": "airplay", "librespot": "spotify", "tidal_connect_a": "tidal", "RAATServer": "roon"}
NAMES = {"mpd": "MPD", "airplay": "AirPlay", "spotify": "Spotify Connect", "tidal": "Tidal Connect", "upnp": "UPnP", "roon": "Roon"}
ROON_DIR = "/opt/RoonBridge"                 # Roon Labs' installer puts Roon Bridge here (service: roonbridge)
ROON_PARKED = "/run/oppo-pi-agent-roon-parked"   # present while we keep Roon Bridge stopped (survives an agent restart)
ROON_IDLE = 8                                # seconds the DAC stays free before Roon Bridge is started again
HW_PARAMS = "/proc/asound/%s/pcm0p/sub0/hw_params" % CONF["CARD"]

lock = threading.Lock()
state = {"source": None, "since": 0, "renderers": {k: {"active": False, "meta": {}} for k in ("airplay", "spotify", "tidal", "roon")}}
covers = {}                                  # source -> (content type, bytes)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def owner():
    """Who has the DAC open: "mpd", "airplay", "spotify", "tidal", "roon", "other", or None."""
    try:
        text = open(STATUS).read()
    except OSError:
        return None
    m = re.search(r"owner_pid\s*:\s*(\d+)", text)
    if "closed" in text or not m:
        return None
    pid = m.group(1)
    try:
        with open("/proc/%s/status" % pid) as f:     # owner_pid is the thread that opened it (MPD: "output:…")
            pid = next((line.split()[1] for line in f if line.startswith("Tgid:")), pid)
        comm = open("/proc/%s/comm" % pid).read().strip()
        if comm.startswith("mono"):                  # Roon Bridge 1.8 (Mono): "mono-sgen", argv[0] "RAATServer"
            comm = open("/proc/%s/cmdline" % pid, "rb").read().split(b"\0")[0].decode("utf-8", "replace").rsplit("/", 1)[-1]
    except OSError:
        return "other"
    return COMMS.get(comm, "other")


def mpd(cmd):
    host, _, port = CONF["MPD"].rpartition(":")
    with socket.create_connection((host, int(port)), timeout=3) as s:
        f = s.makefile("rwb")
        f.readline()
        f.write((cmd + "\n").encode()); f.flush()
        return f.readline().decode().strip()


def mpd_quote(arg):
    return '"' + str(arg).replace("\\", "\\\\").replace('"', '\\"') + '"'


def ensure_libraries(names):
    """OPPO USB Music's libraries in MPD's music folder: a link to each one (a folder at the top of the share, mounted at
    MUSIC_MOUNT), made when missing, then MPD's database updated for it. Returns what MPD sees, made and lacks."""
    seen, made, missing = [], [], []
    for name in names or []:
        name = str(name).strip().strip("/")
        if not name or "/" in name or name.startswith("."):
            continue
        target, link = os.path.join(CONF["MUSIC_MOUNT"], name), os.path.join(CONF["MPD_MUSIC"], name)
        if os.path.lexists(link):
            seen.append(name)
        elif os.path.isdir(target):
            os.symlink(target, link)
            made.append(name)
            seen.append(name)
        else:
            missing.append(name)
    for name in made:
        try:
            log("library", name, "added to MPD:", mpd("update " + mpd_quote(name)))
        except Exception as ex:                  # noqa: BLE001 - MPD finds it at its next update
            log("MPD update of", name, "failed:", ex)
    return {"seen": seen, "made": made, "missing": missing}


def free_for(newcomer):
    """Frees the DAC for newcomer: stops MPD, or restarts the renderer holding it; waits until it is closed."""
    if newcomer != "roon":
        roon_park()                          # Roon Bridge steps aside whoever comes (it also drops a Roon session playing)
    holder = owner()
    if holder in (None, newcomer):
        return holder
    log("DAC held by", holder, "-> freed for", newcomer)
    try:
        if holder == "roon":
            pass                             # parked just above: RAATServer is gone, the DAC closes
        elif holder == "mpd":
            mpd("stop")
        elif holder in UNITS:
            subprocess.run(["systemctl", "restart", UNITS[holder]], timeout=15, check=False)
            with lock:
                state["renderers"][holder]["active"] = False
    except Exception as ex:                  # noqa: BLE001 - try anyway, the newcomer reports its own failure
        log("could not free the DAC:", ex)
    for _ in range(40):
        if owner() in (None, newcomer):
            break
        time.sleep(0.1)
    return holder


def roon_present():
    return os.path.exists(ROON_DIR + "/start.sh")


def roon_park():
    """Stops Roon Bridge (a Roon zone playing on it ends; the device leaves Roon's list until it is back) so that nobody
    meets a DAC Roon holds, and Roon never finds it busy. Started again by roon_watch once the DAC has been idle."""
    if not roon_present() or os.path.exists(ROON_PARKED):
        return False
    try:
        if subprocess.run(["systemctl", "is-active", "--quiet", "roonbridge"], timeout=5).returncode != 0:
            return False
        log("Roon Bridge stopped: the DAC is wanted by another player")
        open(ROON_PARKED, "w").close()
        subprocess.run(["systemctl", "stop", "roonbridge"], timeout=30, check=False)
    except (OSError, subprocess.SubprocessError) as ex:
        log("Roon Bridge not stopped:", ex)
        return False
    with lock:
        state["renderers"]["roon"]["active"] = False
        if state["source"] == "roon":
            state["source"] = None
    return True


def roon_unpark():
    try:
        os.remove(ROON_PARKED)
    except OSError:
        pass
    log("DAC idle: Roon Bridge started again")
    subprocess.run(["systemctl", "start", "roonbridge"], timeout=30, check=False)


def roon_params():
    """The stream Roon plays, as ALSA opened it: {format, rate, channels} (hw_params of the DAC's playback substream)."""
    try:
        text = open(HW_PARAMS).read()
    except OSError:
        return {}
    got = dict(re.findall(r"^(\w+):\s*(\S+)", text, re.M))
    try:
        return {"format": got["format"], "rate": int(got["rate"].split()[0]), "channels": int(got["channels"])}
    except (KeyError, ValueError):
        return {}


def roon_watch():
    """Roon has no hook: RAATServer owning the DAC is a Roon zone playing (its stream's format is read from ALSA); it
    leaving (debounced: a format change between two tracks reopens the device) is the end. After a parking, Roon Bridge
    starts again once the DAC has been idle ROON_IDLE seconds."""
    away = idle = 0
    seen = {}
    while True:
        time.sleep(1)
        try:
            o = owner()
            if o == "roon":
                away = 0
                params = roon_params()
                if not state["renderers"]["roon"]["active"]:
                    event("roon", "start", params or None)
                    seen = params
                elif params and params != seen:
                    seen = params
                    event("roon", "meta", params)
            elif state["renderers"]["roon"]["active"]:
                away += 1
                if away >= 3:
                    event("roon", "stop")
                    away = 0
            idle = idle + 1 if (o is None and os.path.exists(ROON_PARKED)) else 0
            if idle >= ROON_IDLE:
                idle = 0
                roon_unpark()
        except Exception as ex:              # noqa: BLE001 - the watch goes on
            log("roon watch:", ex)


def notify():
    """Tells OPPO USB Music what plays now (in the background: a hook must not wait for it)."""
    url = CONF.get("OPPO_MUSIC_URL")
    if not url:
        return
    body = json.dumps(view()).encode()

    def send():
        try:
            req = urllib.request.Request(url.rstrip("/") + "/api/pi/source", data=body, headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).read()
        except Exception as ex:              # noqa: BLE001 - OPPO USB Music may be down: it asks /status when it comes back
            log("OPPO USB Music not told:", ex)
    threading.Thread(target=send, daemon=True).start()


def usb_dac():
    """The OPPO's USB chip as the USB bus sees it: its product name and firmware version (bcdDevice), e.g.
    "OPPO UDP-205 USB DAC 7.1" 3.40 (this project's firmware) or OPPO's own 1.18."""
    base = "/sys/bus/usb/devices"
    try:
        for d in os.listdir(base):
            p = os.path.join(base, d)
            try:
                with open(os.path.join(p, "idVendor")) as f:
                    if f.read().strip().lower() != "22d9":
                        continue
                with open(os.path.join(p, "bcdDevice")) as f:
                    bcd = f.read().strip()
                with open(os.path.join(p, "product")) as f:
                    product = f.read().strip()
            except OSError:
                continue
            return {"product": product, "version": "%d.%02d" % (int(bcd[:2]), int(bcd[2:])) if len(bcd) == 4 and bcd.isdigit() else bcd,
                    "multichannel": "7.1" in product}
    except OSError:
        pass
    return None


# ------------------------------------------------------------------ the OPPO's USB chip: firmware, channel test
DAC_FW = os.path.join(os.path.dirname(os.path.abspath(__file__)), "oppo-dac-fw")
DAC_UNITS = ("mpd", "shairport-sync", "raspotify", "upmpdcli", "tidal-connect")
dac_job = {"phase": "idle"}
dac_lock = threading.Lock()


def dac_flash(body):
    """POST /dac/flash {firmware: "mch"|"oppo", sha256}: a firmware from OPPO USB Music only (the address in this agent's settings),
    checked against its sha256, then written by oppo-dac-fw while MPD and the renderers are stopped (they start again
    after). Progress: GET /dac."""
    want = str(body.get("sha256") or "").lower()
    base = (CONF.get("OPPO_MUSIC_URL") or "").rstrip("/")
    fw = str(body.get("firmware") or "")
    url = "%s/api/dac/fw/%s.bin" % (base, fw) if fw in ("mch", "oppo") else str(body.get("url") or "")
    if not base or not url.startswith(base + "/api/dac/fw/") or not re.match(r"^[0-9a-f]{64}$", want):
        return {"error": "refused"}
    with dac_lock:
        if dac_job.get("phase") == "running":
            return dict(dac_job)
        dac_job.clear()
        dac_job.update(phase="running", step="download", log=[], started=int(time.time()))

    def add(line):
        with dac_lock:
            dac_job["log"].append(line[:300])

    def work():
        stopped = []
        try:
            data = urllib.request.urlopen(url, timeout=60).read()
            if hashlib.sha256(data).hexdigest() != want:
                raise RuntimeError("bad_checksum")
            with open("/tmp/oppo-dac-fw.bin", "wb") as f:
                f.write(data)
            add("firmware: %d bytes, sha256 checked" % len(data))
            for unit in DAC_UNITS:
                if subprocess.run(["systemctl", "is-active", "--quiet", unit], timeout=10).returncode == 0:
                    subprocess.run(["systemctl", "stop", unit], timeout=30)
                    stopped.append(unit)
            add("stopped while writing: " + (", ".join(stopped) or "nothing"))
            p = subprocess.Popen(["python3", DAC_FW, "flash", "/tmp/oppo-dac-fw.bin"], stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True)
            last = ""
            for line in p.stdout:
                line = line.rstrip()
                if line.startswith("@@step "):
                    with dac_lock:
                        dac_job["step"] = line[7:]
                elif line:
                    add(line)
                    last = line
            p.wait(timeout=300)
            result = json.loads(last) if last.startswith("{") else {}
            with dac_lock:
                dac_job.update(phase="done" if result.get("ok") else "failed", result=result, error=result.get("error"))
        except Exception as ex:              # noqa: BLE001
            with dac_lock:
                dac_job.update(phase="failed", error=str(ex)[:120])
        finally:
            for unit in stopped:
                subprocess.run(["systemctl", "start", unit], timeout=30, check=False)
            with dac_lock:
                dac_job.update(finished=int(time.time()), usb_dac=usb_dac())
            log("USB DAC firmware:", dac_job.get("phase"), dac_job.get("error") or "", json.dumps(dac_job.get("usb_dac")))
    threading.Thread(target=work, daemon=True).start()
    with dac_lock:
        return dict(dac_job)


def dac_test(body):
    """POST /dac/test {channel: 1-8}: a short tone on one channel of the eight (FL FR FC LFE RL RR SL SR), straight to
    the OPPO's DAC: two beeps of 0.5 s, 1 kHz (60 Hz on the LFE), -20 dBFS, soft edges, after 4 s of silence (at the
    start of a USB stream the OPPO keeps its outputs muted for about 3.5 s, HDMI handshake included: heard on the
    UDP-205, three beeps after 2 s of silence gave only the last one). The DAC is freed first (MPD stopped); OPPO USB Music refuses while something plays. dry: the tone is made, not played."""
    try:
        ch = int(body.get("channel"))
    except (TypeError, ValueError):
        return {"error": "bad_request"}
    if not 1 <= ch <= 8:
        return {"error": "bad_request"}
    rate, amp, lead, beep, gap = 48000, 0.1, 4.0, 0.5, 0.3
    freq = 60.0 if ch == 4 else 1000.0
    n, fade = int(rate * beep), int(rate * 0.03)
    tone = bytearray()
    zero = [0] * 8
    for i in range(n):
        g = min(1.0, i / fade, (n - 1 - i) / fade)
        row = zero[:]
        row[ch - 1] = int(amp * g * math.sin(2 * math.pi * freq * i / rate) * 2147483647)
        tone += struct.pack("<8i", *row)
    silence = lambda secs: bytearray(int(rate * secs) * 32)      # 8 channels of 32 bits
    frames = silence(lead) + tone + silence(gap) + tone
    path = "/tmp/oppo-channel-test.wav"
    with wave.open(path, "wb") as w:
        w.setnchannels(8)
        w.setsampwidth(4)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    if body.get("dry"):
        return {"ok": True, "dry": True, "channel": ch}
    free_for("test")
    p = subprocess.run(["aplay", "-q", "-D", "plughw:CARD=%s,DEV=0" % CONF["CARD"], path], timeout=15,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return {"ok": p.returncode == 0, "channel": ch, "error": None if p.returncode == 0 else (p.stdout or "aplay")[-200:]}


def hello():
    """At start: tells OPPO USB Music this player is here and its version (a new player shows up by itself in its
    settings). Tried for a while: the server may start later."""
    url = CONF.get("OPPO_MUSIC_URL")
    if not url:
        return
    body = json.dumps({"version": VERSION, "port": int(CONF["PORT"])}).encode()
    for _ in range(20):
        try:
            req = urllib.request.Request(url.rstrip("/") + "/api/pi/hello", data=body, headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).read()
            return
        except Exception:                    # noqa: BLE001 - not up yet
            time.sleep(30)


def view():
    with lock:
        out = json.loads(json.dumps(state))
    out["owner"] = owner()
    for k, r in out["renderers"].items():
        r["name"] = NAMES[k]
        if k in covers:
            r["meta"]["cover"] = "/cover/%s?v=%d" % (k, covers[k][2])
    return out


def event(source, ev, meta=None):
    """A renderer's hook: start (about to play), stop (play ended), meta (titles)."""
    if source not in state["renderers"]:
        return
    if ev == "start":
        free_for(source)
        with lock:
            state["renderers"][source]["active"] = True
            state["source"], state["since"] = source, int(time.time())
    elif ev == "stop":
        with lock:
            state["renderers"][source]["active"] = False
            if state["source"] == source:
                state["source"] = None
    if meta:
        with lock:
            state["renderers"][source]["meta"].update({k: v for k, v in meta.items() if v is not None})
    log("event", source, ev, json.dumps(meta or {}, ensure_ascii=False)[:160])
    notify()


# ------------------------------------------------------------------ AirPlay: shairport-sync's metadata pipe
def airplay_metadata():
    item = re.compile(rb"<item><type>([0-9a-f]{8})</type><code>([0-9a-f]{8})</code><length>(\d+)</length>(?:\s*<data encoding=\"base64\">\s*(.*?)</data>)?</item>", re.S)
    pending = {}
    while True:
        try:
            with open(CONF["AIRPLAY_PIPE"], "rb") as f:
                buf = b""
                while True:
                    chunk = f.read1(65536) if hasattr(f, "read1") else f.read(4096)
                    if not chunk:
                        break
                    buf += chunk
                    while True:
                        m = item.search(buf)
                        if not m:
                            buf = buf[-200000:]
                            break
                        buf = buf[m.end():]
                        code = bytes.fromhex(m.group(2).decode()).decode("latin-1")
                        data = base64.b64decode(m.group(4)) if m.group(4) else b""
                        if code in ("minm", "asar", "asal"):
                            pending[{"minm": "title", "asar": "artist", "asal": "album"}[code]] = data.decode("utf-8", "replace")
                        elif code == "snam":
                            pending["device"] = data.decode("utf-8", "replace")
                        elif code == "PICT" and data:
                            ctype = "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
                            covers["airplay"] = (ctype, data, int(time.time() * 1000))
                            pending["_cover"] = True
                        elif code == "mden" and pending:   # end of a metadata bundle
                            pending.pop("_cover", None)
                            event("airplay", "meta", dict(pending))
                            pending = {}
                        elif code == "pend":
                            covers.pop("airplay", None)
        except FileNotFoundError:
            time.sleep(5)
        except Exception as ex:              # noqa: BLE001
            log("airplay metadata:", ex)
            time.sleep(2)


# ------------------------------------------------------------------ Tidal Connect: a phone connected to it (no hooks)
def tidal_watch():
    """Tidal Connect has no hooks: a phone that takes it holds a connection to its port (2019): taken when one
    appears, left when none remains."""
    port = int(CONF.get("TIDAL_PORT", "2019"))
    had = False
    while True:
        n = 0
        for table in ("/proc/net/tcp", "/proc/net/tcp6"):
            try:
                with open(table) as f:
                    next(f)
                    for line in f:
                        parts = line.split()
                        if parts[3] == "01" and int(parts[1].rsplit(":", 1)[1], 16) == port:
                            n += 1
            except (OSError, StopIteration, ValueError, IndexError):
                pass
        if n and not had:
            event("tidal", "start")
        elif had and not n:
            event("tidal", "stop")
        had = bool(n)
        time.sleep(1)


def owner_watch():
    """The DAC changing hands outside the hooks (a renderer starting to play, MPD stopping): OPPO USB Music is told."""
    last = owner()
    while True:
        time.sleep(1)
        now = owner()
        if now != last:
            log("DAC:", last, "->", now)
            last = now
            notify()


# --- DSP (CamillaDSP via the alsa_cdsp plugin) ------------------------------
# OPPO USB Music owns the DSP config; we write the plugin's config_in template from it
# and, while a stream plays, push the filters live over CamillaDSP's websocket so
# the EQ changes without a gap. The devices block keeps the plugin's $tokens$ (format,
# samplerate, channels get substituted per stream); only filters/pipeline are ours.
DSP_DIR = "/usr/local/etc/camilladsp"
DSP_TEMPLATE = DSP_DIR + "/template.yml"
DSP_ACTIVE = DSP_DIR + "/active.yml"
DSP_SETTINGS = DSP_DIR + "/settings.json"     # read by cdsp-config, once per stream
DSP_WS = ("127.0.0.1", 1234)
DSP_UPSAMPLE = (96000, 192000, 384000)   # fixed PCM targets the OPPO DAC accepts


def dsp_devices(cfg):
    """The CamillaDSP `devices:` block (with the plugin's $tokens$). When upsampling is set,
    capture stays at the source rate ($samplerate$) and playback runs at the fixed target via
    an async resampler; otherwise playback matches the source (bit-exact passthrough)."""
    try:
        up = int(cfg.get("upsample") or 0)
    except (TypeError, ValueError):
        up = 0
    head = ("# Managed by OPPO USB Music. Passthrough is bit-exact; filters/pipeline are the EQ.\n"
            "devices:\n")
    if up in DSP_UPSAMPLE:
        head += ("  samplerate: %d\n"
                 "  capture_samplerate: $samplerate$\n"
                 "  resampler:\n    type: AsyncSinc\n    profile: Balanced\n" % up)
    else:
        head += "  samplerate: $samplerate$\n"
    head += ("  chunksize: 2048\n"
             "  queuelimit: 1\n"
             "  capture:\n"
             "    type: Stdin\n"
             "    channels: $channels$\n"
             "    format: $format$\n"
             "  playback:\n"
             "    type: Alsa\n"
             "    channels: $channels$\n"
             '    device: "hw:CARD=%s,DEV=0"\n'
             "    format: S32_LE\n") % CONF["CARD"]
    return head


DSP_BIQUAD = {"peaking": "Peaking", "lowshelf": "Lowshelf", "highshelf": "Highshelf",
              "lowpass": "Lowpass", "highpass": "Highpass", "notch": "Notch"}


def dsp_build(cfg):
    """A DSP config {headroom, bands:[{on,type,freq,gain,q}]} -> CamillaDSP filters + pipeline."""
    filters, names = {}, []
    try:
        hr = float(cfg.get("headroom") or 0.0)
    except (TypeError, ValueError):
        hr = 0.0
    if abs(hr) > 1e-6:
        filters["headroom"] = {"type": "Gain", "parameters": {"gain": round(hr, 3), "inverted": False, "mute": False}}
        names.append("headroom")
    for i, b in enumerate(cfg.get("bands") or []):
        if not isinstance(b, dict) or not b.get("on", True):
            continue
        bt = DSP_BIQUAD.get(str(b.get("type", "peaking")).lower())
        if not bt:
            continue
        try:
            freq = min(max(float(b.get("freq")), 10.0), 22000.0)
            q = min(max(float(b.get("q") or 0.707), 0.1), 20.0)
            gain = float(b.get("gain") or 0.0)
        except (TypeError, ValueError):
            continue
        params = {"type": bt, "freq": round(freq, 3), "q": round(q, 4)}
        if bt in ("Peaking", "Lowshelf", "Highshelf"):
            params["gain"] = round(gain, 3)
        nm = "band_%d" % (i + 1)
        filters[nm] = {"type": "Biquad", "parameters": params}
        names.append(nm)
    pipeline = [{"type": "Filter", "channels": [0, 1], "names": names}] if names else []
    return filters, pipeline


def dsp_config_text(devices_head, filters, pipeline):
    # filters/pipeline as JSON flow style: valid YAML, and numbers stay numbers.
    return (devices_head
            + "filters: " + json.dumps(filters) + "\n"
            + "mixers: {}\n"
            + "pipeline: " + json.dumps(pipeline) + "\n")


def dsp_write_template(cfg):
    """settings.json for cdsp-config (the alsa_cdsp plugin's config_cmd: the devices block is made per stream, the
    upsampling target in the source's family), and template.yml for a plugin still set up with config_in."""
    filters, pipeline = dsp_build(cfg)
    os.makedirs(DSP_DIR, exist_ok=True)
    try:
        up = int(cfg.get("upsample") or 0)
    except (TypeError, ValueError):
        up = 0
    settings = {"upsample": up if up in DSP_UPSAMPLE else 0, "filters": filters, "pipeline": pipeline,
                "device": "hw:CARD=%s,DEV=0" % CONF["CARD"]}
    tmp = DSP_SETTINGS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(settings, f)
    os.chmod(tmp, 0o644)
    os.replace(tmp, DSP_SETTINGS)
    tmp = DSP_TEMPLATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(dsp_config_text(dsp_devices(cfg), filters, pipeline))
    os.replace(tmp, DSP_TEMPLATE)
    return filters, pipeline


def dsp_running():
    try:
        return subprocess.run(["pgrep", "-x", "camilladsp"], capture_output=True, timeout=3).returncode == 0
    except Exception:                        # noqa: BLE001
        return False


def _ws_frame(payload, opcode=0x1):
    import struct
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    n, hdr = len(payload), bytes([0x80 | opcode])
    if n < 126:
        hdr += bytes([0x80 | n])
    elif n < 65536:
        hdr += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        hdr += bytes([0x80 | 127]) + struct.pack(">Q", n)
    return hdr + mask + masked


def _ws_read(s, buf):
    import struct

    def need(k):
        nonlocal buf
        while len(buf) < k:
            d = s.recv(4096)
            if not d:
                raise OSError("ws closed")
            buf += d
    need(2)
    ln, idx = buf[1] & 0x7f, 2
    if ln == 126:
        need(4); ln, idx = struct.unpack(">H", buf[2:4])[0], 4
    elif ln == 127:
        need(10); ln, idx = struct.unpack(">Q", buf[2:10])[0], 10
    need(idx + ln)
    return buf[idx:idx + ln].decode("utf-8", "replace"), buf[idx + ln:]


def cdsp_ws(messages, timeout=4):
    """Minimal stdlib WebSocket client for CamillaDSP's control socket. Returns the replies."""
    import base64
    key = base64.b64encode(os.urandom(16)).decode()
    s = socket.create_connection(DSP_WS, timeout=timeout)
    try:
        s.settimeout(timeout)
        s.sendall(("GET / HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n"
                   % (DSP_WS[0], DSP_WS[1], key)).encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            d = s.recv(4096)
            if not d:
                raise OSError("ws handshake closed")
            buf += d
        if b" 101 " not in buf.split(b"\r\n", 1)[0]:
            raise OSError("ws handshake refused")
        buf = buf.split(b"\r\n\r\n", 1)[1]
        replies = []
        for msg in messages:
            s.sendall(_ws_frame(msg.encode()))
            reply, buf = _ws_read(s, buf)
            replies.append(reply)
        return replies
    finally:
        try:
            s.close()
        except OSError:
            pass


def dsp_live(filters, pipeline):
    """Push the filters to a running CamillaDSP without restarting audio (same devices block)."""
    try:
        with open(DSP_ACTIVE, encoding="utf-8") as f:
            head = f.read().split("\nfilters:", 1)[0] + "\n"
    except OSError:
        return False
    cfg = dsp_config_text(head, filters, pipeline)
    try:
        cdsp_ws([json.dumps({"SetConfig": cfg})])
        return True
    except OSError as ex:
        log("DSP live push failed:", ex)
        return False


def dsp_apply(cfg):
    filters, pipeline = dsp_write_template(cfg)
    live = dsp_live(filters, pipeline) if dsp_running() else False
    names = pipeline[0]["names"] if pipeline else []
    return {"ok": True, "running": dsp_running(), "live": live, "bands": len(names)}



# ---------------------------------------------------------------------------------------------- USB sticks for the OPPO
# A stick plugged into the Pi, written for the OPPO's own USB port (its AutoScript): the all-in-one jailbreak stick,
# the way back to OPPO's firmware, the player patch alone. The files come from OPPO USB Music only (its /api/jb/
# addresses, each checked against its sha256), the scripts in the request; read back once it has been in the OPPO.
STICK_MNT = "/mnt/oppo-stick"
stick_job = {"phase": "idle"}
stick_lock = threading.Lock()
STICK_OLD = ("oppo-dac71-setup.log", "install_jb.log", "oppo-dac71-result.txt", "oppo-dac71.log", "revert_stock_ujb.log",
             "uninstall_report.log")


def sticks():
    """USB sticks on the Pi: [{dev, disk, fstype, label, size, model}] (FAT32 or not), never the Pi's own disk."""
    try:
        out = json.loads(subprocess.run(["lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,TRAN,FSTYPE,LABEL,SIZE,MODEL,MOUNTPOINT,PKNAME"],
                                        capture_output=True, text=True, timeout=10).stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    root = subprocess.run(["findmnt", "-n", "-o", "SOURCE", "/"], capture_output=True, text=True).stdout.strip()
    found = []
    for disk in out.get("blockdevices") or []:
        if disk.get("type") != "disk" or disk.get("tran") != "usb":
            continue
        parts = disk.get("children") or [disk]
        if any(root and (p.get("path") == root or root.startswith(p.get("path") or "~")) for p in parts):
            continue                                   # (a Pi started from a USB disk)
        for p in parts:
            if p.get("fstype"):
                found.append({"dev": p.get("path"), "disk": disk.get("path"), "fstype": p.get("fstype"),
                              "label": p.get("label") or "", "size": int(p.get("size") or 0),
                              "model": (disk.get("model") or "").strip(), "fat32": p.get("fstype") == "vfat"})
    return found


def stick_mount(dev, ro=False):
    if dev not in [s["dev"] for s in sticks()]:
        raise RuntimeError("no_such_stick")
    subprocess.run(["umount", dev], capture_output=True)
    os.makedirs(STICK_MNT, exist_ok=True)
    r = subprocess.run(["mount", "-t", "vfat", "-o", ("ro," if ro else "") + "utf8,uid=0,gid=0", dev, STICK_MNT],
                       capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise RuntimeError("stick_not_mounted: " + (r.stderr or "").strip()[:80])


def stick_umount():
    subprocess.run(["sync"])
    subprocess.run(["umount", STICK_MNT], capture_output=True, timeout=60)


def stick_set(**kw):
    with stick_lock:
        stick_job.update(kw)


def stick_add(line):
    with stick_lock:
        stick_job.setdefault("log", []).append(line[:300])


def stick_start(kind, work):
    with stick_lock:
        if stick_job.get("phase") == "running":
            return dict(stick_job)
        stick_job.clear()
        stick_job.update(phase="running", kind=kind, log=[], progress=0, started=int(time.time()))

    def run():
        try:
            res = work()
            stick_set(phase="done", result=res)
        except Exception as ex:              # noqa: BLE001
            stick_set(phase="failed", error=str(ex)[:160])
        finally:
            try:
                stick_umount()
            except Exception:                # noqa: BLE001
                pass
            stick_set(finished=int(time.time()))
            log("USB stick:", stick_job.get("kind"), stick_job.get("phase"), stick_job.get("error") or "")
    threading.Thread(target=run, daemon=True).start()
    with stick_lock:
        return dict(stick_job)


def stick_write(body):
    """POST /stick/write {dev, files: [{path, asset, sha256, size}], content: {path: base64}, clear_backup}: what was
    there of an earlier stick removed, the files downloaded from OPPO USB Music (<its address>/api/jb/file/<asset>)
    onto the stick, each one checked, the scripts written. Progress: GET /stick."""
    base = (CONF.get("OPPO_MUSIC_URL") or "").rstrip("/")
    dev = str(body.get("dev") or "")
    files = body.get("files") if isinstance(body.get("files"), list) else []
    content = body.get("content") if isinstance(body.get("content"), dict) else {}
    safe = lambda p: bool(re.match(r"^[A-Za-z0-9_.][A-Za-z0-9_./-]*$", p or "")) and ".." not in p
    if not base or not all(isinstance(f, dict) and re.match(r"^[A-Za-z0-9_.-]+$", str(f.get("asset", ""))) and
                           re.match(r"^[0-9a-f]{64}$", str(f.get("sha256", ""))) and safe(f.get("path")) for f in files) \
            or not all(safe(p) for p in content):
        return {"error": "refused"}

    def work():
        stick_mount(dev)
        need = sum(int(f.get("size") or 0) for f in files) + sum(len(v) for v in content.values())
        st = os.statvfs(STICK_MNT)
        old = 0
        for name in os.listdir(STICK_MNT):
            u = name.upper()
            p = os.path.join(STICK_MNT, name)
            if os.path.isfile(p) and ((u.startswith(("MAIN20X", "UDP20X")) and u.endswith(".BIN")) or u.startswith("BDPPROG_")):
                old += os.path.getsize(p)
        if st.f_bavail * st.f_frsize + old < need + 20 * 1000000:
            raise RuntimeError("stick_too_small")
        import shutil
        if os.path.isdir(os.path.join(STICK_MNT, "AutoScript")):
            shutil.rmtree(os.path.join(STICK_MNT, "AutoScript"))
        if body.get("clear_backup") and os.path.isdir(os.path.join(STICK_MNT, "NAND_backup")):
            shutil.rmtree(os.path.join(STICK_MNT, "NAND_backup"))
        for name in os.listdir(STICK_MNT):
            u = name.upper()
            if (u.startswith(("MAIN20X", "UDP20X")) and u.endswith(".BIN")) or u.startswith("BDPPROG_") or name in STICK_OLD:
                os.remove(os.path.join(STICK_MNT, name))
        stick_add("stick %s mounted, earlier files removed" % dev)
        total, done = float(max(need, 1)), 0
        for f in files:
            target = os.path.join(STICK_MNT, f["path"])
            os.makedirs(os.path.dirname(target), exist_ok=True)
            stick_set(step=f["path"])
            h = hashlib.sha256()
            with urllib.request.urlopen("%s/api/jb/file/%s" % (base, f["asset"]), timeout=60) as r, open(target, "wb") as out:
                for chunk in iter(lambda: r.read(1 << 20), b""):
                    h.update(chunk)
                    out.write(chunk)
                    done += len(chunk)
                    stick_set(progress=round(done / total, 3))
                out.flush()
                os.fsync(out.fileno())
            if h.hexdigest() != f["sha256"]:
                os.remove(target)
                raise RuntimeError("bad_checksum: " + f["path"])
            stick_add("%s: %d bytes, sha256 checked" % (f["path"], os.path.getsize(target)))
        for path, b64 in content.items():
            target = os.path.join(STICK_MNT, path)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as out:
                out.write(base64.b64decode(b64))
        stick_add("scripts: %d files" % len(content))
        stick_set(step="sync", progress=1)
        return {"dev": dev}
    return stick_start("write", work)


def stick_read(body):
    """POST /stick/read {dev, send_backup}: what the stick says after the OPPO (its logs), and the player's backup sent
    to OPPO USB Music (<its address>/api/jb/backup) file by file. Progress and result: GET /stick."""
    base = (CONF.get("OPPO_MUSIC_URL") or "").rstrip("/")
    dev = str(body.get("dev") or "")
    up = base + "/api/jb/backup" if base and body.get("send_backup") else ""

    def text(name):
        try:
            with open(os.path.join(STICK_MNT, name), encoding="utf-8", errors="replace") as f:
                return f.read().strip()[:20000]
        except OSError:
            return None

    def work():
        stick_mount(dev, ro=True)
        res = {n: text(n) for n in ("oppo-dac71-setup.log", "install_jb.log", "oppo-dac71-result.txt", "revert_stock_ujb.log")}
        src = os.path.join(STICK_MNT, "NAND_backup")
        res["backup"] = None
        if os.path.isfile(os.path.join(src, "done")):
            names = sorted(n for n in os.listdir(src) if n != "done" and os.path.isfile(os.path.join(src, n)))
            ident = hashlib.sha256(open(os.path.join(src, "mac_addr_1.bin"), "rb").read()).hexdigest()[:10] \
                if os.path.isfile(os.path.join(src, "mac_addr_1.bin")) else "player"
            size = sum(os.path.getsize(os.path.join(src, n)) for n in names)
            res["backup"] = {"files": len(names), "size": size, "ident": ident}
            if up:
                total, done = float(max(size, 1)), 0
                for n in names:
                    p = os.path.join(src, n)
                    stick_set(step="backup " + n)
                    with open(p, "rb") as f:
                        req = urllib.request.Request("%s?ident=%s&name=%s&size=%d" % (up, ident, n, os.path.getsize(p)),
                                                     data=f, method="POST", headers={"Content-Type": "application/octet-stream",
                                                                                     "Content-Length": str(os.path.getsize(p))})
                        with urllib.request.urlopen(req, timeout=300) as r:
                            r.read()
                    done += os.path.getsize(p)
                    stick_set(progress=round(done / total, 3))
                stick_add("player backup sent: %d files, %d bytes" % (len(names), size))
        return res
    return stick_start("read", work)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache" if ctype == "application/json" else "public, max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/status":
            return self.send(200, dict(view(), version=VERSION, usb_dac=usb_dac()))
        if path.startswith("/cover/") and path[7:] in covers:
            ctype, data, _ = covers[path[7:]]
            return self.send(200, data, ctype)
        if path == "/dsp":
            return self.send(200, {"running": dsp_running()})
        if path == "/dac":
            with dac_lock:
                job = dict(dac_job)
            return self.send(200, {"usb_dac": usb_dac(), "job": job})
        if path == "/stick":
            with stick_lock:
                job = dict(stick_job)
            return self.send(200, {"sticks": sticks(), "job": job})
        return self.send(404, {"error": "not_found"})

    def do_POST(self):
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self.send(400, {"error": "bad_request"})
        if self.path == "/event":
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self.send(403, {"error": "local_only"})
            event(str(body.get("source")), str(body.get("event")), body.get("meta"))
            return self.send(200, {"ok": True})
        if self.path == "/libraries":
            return self.send(200, ensure_libraries(body.get("names") if isinstance(body.get("names"), list) else []))
        if self.path == "/release":
            held = free_for(str(body.get("for") or "mpd"))
            with lock:
                if state["source"] in UNITS:
                    state["renderers"][state["source"]]["active"] = False
                state["source"], state["since"] = None, int(time.time())
            return self.send(200, {"ok": True, "freed": held, "owner": owner()})
        if self.path == "/dsp":
            return self.send(200, dsp_apply(body if isinstance(body, dict) else {}))
        if self.path == "/dac/flash":
            return self.send(200, dac_flash(body if isinstance(body, dict) else {}))
        if self.path == "/dac/test":
            return self.send(200, dac_test(body if isinstance(body, dict) else {}))
        if self.path == "/stick/write":
            return self.send(200, stick_write(body if isinstance(body, dict) else {}))
        if self.path == "/stick/read":
            return self.send(200, stick_read(body if isinstance(body, dict) else {}))
        return self.send(404, {"error": "not_found"})


if __name__ == "__main__":
    threading.Thread(target=airplay_metadata, daemon=True).start()
    threading.Thread(target=tidal_watch, daemon=True).start()
    threading.Thread(target=owner_watch, daemon=True).start()
    threading.Thread(target=roon_watch, daemon=True).start()
    threading.Thread(target=hello, daemon=True).start()
    log("oppo-pi-agent on port", CONF["PORT"], "DAC", CONF["CARD"], "OPPO USB Music", CONF.get("OPPO_MUSIC_URL") or "-")
    ThreadingHTTPServer(("0.0.0.0", int(CONF["PORT"])), Handler).serve_forever()
