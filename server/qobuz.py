"""Qobuz catalogue for OPPO USB Music: FOUNDATION ONLY (not wired to playback, off by default, not published).

Qobuz has no public API for individuals (see notes/qobuz-api-research.md): what is here is read-only browsing code
with every dependency injected, so that it can be tested without any network and so that the owner decides
(see the three decisions of notes/qobuz-fonctionnalites.md) before a real client is used.

- the JSON shapes: albums, tracks, artists, playlists, search, as the Tidal tab's JSON (TidalCatalog.album_json...) so that
  the page's cards, shelves and rows are reused; ids are Qobuz's (album ids are strings, track ids integers); images
  point to our own proxy (/api/qobuz/cover/...), never to Qobuz directly from the page;
- QobuzSession: the user's token (and the application id the user supplies) kept in a private file; no password is
  ever stored, nothing is embedded in the repository;
- QobuzClient: one request at a time, spaced, with a pause after 429 / 403, a signature only when a secret was supplied;
- QobuzCatalog: home, search, album, artist, playlist, favourites, purchases with small in-memory caches.

An explicit test of track/getFileUrl is added below, behind its own function, called only on the owner's say-so for one track at a time."""
import base64
import hashlib
import ipaddress
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://www.qobuz.com/api.json/0.2/"
SPACING = 0.25                      # seconds between two requests
PAUSE_429, PAUSE_403 = 60, 1800     # a rate limit waits a minute, a refusal (abuse, suspension) half an hour
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
IMAGE_RE = re.compile(r"^https://static\.qobuz\.com/images/[A-Za-z0-9_./-]{1,160}$")
FEATURED = ("album-of-the-week", "qobuzissims", "press-awards", "new-releases", "most-streamed")
VALIDATE = "user/get"               # a cheap authenticated call that tells whether a pasted token is valid (to confirm live)
QUALITIES = {"mp3": 5, "lossless": 6, "hires96": 7, "hires": 27}      # Qobuz's format_id of each setting


class QobuzError(Exception):
    """An error with a stable code (qobuz_not_connected, qobuz_login_required, qobuz_paused, ...) and an HTTP status."""
    def __init__(self, code, status=502):
        super().__init__(code)
        self.code, self.status = code, status


# ---------------------------------------------------------------------------------------------------- JSON shapes

def quality_of(item):
    """'hires' (24 bits or more, streamable as such), 'lossless' (16/44.1), 'high' (MP3 only), from an album or a track."""
    if not isinstance(item, dict):
        return "lossless"
    bits = item.get("maximum_bit_depth") or 16
    rights = item.get("rights") if isinstance(item.get("rights"), dict) else {}      # artist/page's tracks: flags under "rights"
    if item.get("hires_streamable") or rights.get("hires_streamable") or (item.get("hires") and bits >= 24):
        return "hires"
    if item.get("streamable", rights.get("streamable")) is False and not (item.get("previewable") or rights.get("previewable")):
        return "high"
    return "lossless"


def image_of(item, order=("large", "extralarge", "mega", "medium", "small", "thumbnail", "back")):
    """The URL of the best image of an album / artist / playlist dict (a string, or a dict by size), or None."""
    img = item.get("image") if isinstance(item, dict) else None
    if isinstance(img, str):
        return img if IMAGE_RE.match(img) else None
    if isinstance(img, dict):
        for k in order:
            if isinstance(img.get(k), str) and IMAGE_RE.match(img[k]):
                return img[k]
    return None


COVER_DIRS = {}                     # cover id -> "xx/yy" folders seen in the answers (the proxy rebuilds the address)
COVER_ID_RE = re.compile(r"^[0-9A-Za-z]{4,40}$")
COVER_SIZES = (50, 230, 300, 600)   # the sizes static.qobuz.com serves (plus "org", never asked)


def cover_path(url, size):
    """Our proxy's path of a Qobuz image: /api/qobuz/cover/<file name without extension>?s=<size> (the proxy rebuilds
    the URL; a Qobuz cover is https://static.qobuz.com/images/covers/<xx>/<yy>/<id>_<size>.jpg)."""
    m = re.match(r"^https://static\.qobuz\.com/images/covers/([0-9a-z]{2}/[0-9a-z]{2})/([0-9A-Za-z]+)_[0-9]+\.jpg$", url or "")
    if not m:
        return None
    if len(COVER_DIRS) > 20000:
        COVER_DIRS.clear()
    COVER_DIRS[m.group(2)] = m.group(1)
    return "/api/qobuz/cover/%s?s=%d" % (m.group(2), size)


def cover_url(cover_id, size):
    """static.qobuz.com address of a cover id at the nearest served size, or None when the id or the host is not ours."""
    if not COVER_ID_RE.match(str(cover_id or "")):
        return None
    try:
        size = int(size)
    except (TypeError, ValueError):
        return None
    size = min(COVER_SIZES, key=lambda n: (abs(n - size), n))
    folders = COVER_DIRS.get(cover_id) or "%s/%s" % (cover_id[-2:], cover_id[-4:-2])
    return "https://static.qobuz.com/images/covers/%s/%s_%d.jpg" % (folders.lower(), cover_id, size)


class QobuzCovers:
    """Qobuz images through this service, kept in a folder (300 MB at most, least recently used first). `fetch(url)`
    returns the bytes or None (replaced in the tests); only https://static.qobuz.com/images/ is ever requested."""
    CAP = 300 * 2 ** 20

    def __init__(self, folder, fetch):
        self.dir, self.fetch, self.lock, self.used = folder, fetch, threading.Lock(), None

    def get(self, cover_id, size):
        """Path of the image in the cache, fetched first when needed; None when unavailable."""
        url = cover_url(cover_id, size)
        if not url or not IMAGE_RE.match(url):
            return None
        n = int(re.search(r"_([0-9]+)\.jpg$", url).group(1))
        path = os.path.join(self.dir, "%s-%d.jpg" % (cover_id, n))
        if os.path.isfile(path):
            try:
                os.utime(path)
            except OSError:
                pass
            return path
        data = self.fetch(url)
        if not data:
            return None
        try:
            os.makedirs(self.dir, exist_ok=True)
            tmp = "%s.%d.tmp" % (path, threading.get_ident())
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except OSError:
            return None
        self._added(len(data))
        return path

    def _files(self):
        out = []
        for e in os.scandir(self.dir):
            try:
                if e.is_file() and e.name.endswith(".jpg"):
                    st = e.stat()
                    out.append((st.st_mtime, e.path, st.st_size))
            except OSError:
                pass
        return out

    def _added(self, size):
        with self.lock:
            self.used = sum(n for _, _, n in self._files()) if self.used is None else self.used + size
            if self.used <= self.CAP:
                return
            for _, path, n in sorted(self._files()):
                if self.used <= self.CAP * 0.9:
                    break
                try:
                    os.remove(path)
                    self.used -= n
                except OSError:
                    pass


def _date(ts):
    try:
        return time.strftime("%Y-%m-%d", time.gmtime(int(ts)))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def album_json(a):
    ar = a.get("artist") or {}
    title = a.get("title") or ""
    version = a.get("version")
    if version and version.casefold() not in title.casefold():
        title += " (%s)" % version
    rate = a.get("maximum_sampling_rate")
    out = {"id": str(a.get("id")), "title": title, "artist": ar.get("name") or "", "artistId": ar.get("id"),
           "year": int(str(a.get("release_date_original") or a.get("release_date_stream") or "0")[:4] or 0) or None,
           "date": a.get("release_date_original") or _date(a.get("released_at")),
           "tracks": a.get("tracks_count"), "duration": a.get("duration"), "quality": quality_of(a),
           "atmos": False, "cover": cover_path(image_of(a), 320), "explicit": bool(a.get("parental_warning")),
           "type": a.get("product_type") or a.get("release_type") or "album"}
    if a.get("maximum_bit_depth") and rate:
        out["format"] = {"bits": int(a["maximum_bit_depth"]), "rate": int(round(float(rate) * 1000))}
    return out


def _name(x):
    """A name that is a string (most answers) or {"display": ...} (artist/page's)."""
    x = x.get("name") if isinstance(x, dict) else x
    if isinstance(x, dict):
        x = x.get("display")
    return str(x) if x else ""


def track_json(t):
    rights = t.get("rights") if isinstance(t.get("rights"), dict) else {}
    ar = t.get("performer") or t.get("artist") or {}
    al = t.get("album") or {}
    ar = ar or al.get("artist") or {}
    streamable = t.get("streamable", rights.get("streamable", True))
    previewable = t.get("previewable", rights.get("previewable"))
    title = t.get("title") or ""
    if t.get("version") and t["version"].casefold() not in title.casefold():
        title += " (%s)" % t["version"]
    return {"id": t.get("id"), "title": title, "artist": _name(ar), "artistId": ar.get("id"),
            "album": al.get("title") or "", "albumId": str(al["id"]) if al.get("id") is not None else None,
            "duration": t.get("duration"), "quality": quality_of(t), "explicit": bool(t.get("parental_warning")),
            "available": bool(streamable) or bool(previewable),
            "preview": bool(previewable) and not streamable,
            "cover": cover_path(image_of(al), 160)}


def credits_of(t):
    """[{name, roles[]}] from Qobuz's 'performers' text ("Name, Role, Role - Other, Role"), plus the composer."""
    out = []
    for part in str(t.get("performers") or "").split(" - "):
        bits = [b.strip() for b in part.split(",") if b.strip()]
        if bits:
            out.append({"name": bits[0], "roles": bits[1:]})
    comp = (t.get("composer") or {}).get("name")
    if comp and not any(c["name"] == comp for c in out):
        out.append({"name": comp, "roles": ["Composer"]})
    return out


def artist_json(ar):
    return {"id": ar.get("id"), "name": _name(ar), "picture": cover_path(image_of(ar), 320)}


def playlist_json(p):
    imgs = p.get("images300") or p.get("images150") or p.get("images") or []
    cover = cover_path(imgs[0], 320) if imgs and isinstance(imgs[0], str) else None
    owner = (p.get("owner") or {}).get("name")
    return {"id": str(p.get("id")), "title": p.get("name") or "", "tracks": p.get("tracks_count"),
            "duration": p.get("duration"), "cover": cover, "creator": owner}


def album_detail(a):
    """An album page: album_json plus the tracks, label, genre, UPC, awards, booklet, description."""
    items = []
    for i, t in enumerate(((a.get("tracks") or {}).get("items")) or []):
        tj = track_json(dict(t, album=t.get("album") or {k: a.get(k) for k in ("id", "title", "image", "artist")}))
        items.append({"n": t.get("track_number") or i + 1, "id": tj["id"], "title": tj["title"], "duration": tj["duration"],
                      "quality": tj["quality"], "explicit": tj["explicit"], "volume": t.get("media_number") or 1,
                      "artist": tj["artist"], "available": tj["available"], "preview": tj["preview"],
                      "credits": credits_of(t)})
    goodies = [g for g in (a.get("goodies") or []) if isinstance(g, dict)]
    out = album_json(a) | {"cover600": cover_path(image_of(a), 600), "copyright": a.get("copyright"), "items": items,
                           "label": (a.get("label") or {}).get("name"), "genre": (a.get("genre") or {}).get("name"),
                           "upc": a.get("upc"), "description": _plain(a.get("description")),
                           "awards": [x.get("name") for x in (a.get("awards") or []) if isinstance(x, dict) and x.get("name")],
                           "booklet": any("livret" in str(g.get("name", "")).lower() or "booklet" in str(g.get("name", "")).lower()
                                          or g.get("file_format_id") == 21 for g in goodies),
                           "media": a.get("media_count") or 1}
    return out


def _plain(html):
    """A description without its markup."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(html or ""))).strip() or None


# ---------------------------------------------------------------------------------------------------- session

class QobuzSession:
    """The user's token and the application id (and optional secret) the user supplies, in one private file."""
    FILE_KEYS = ("app_id", "secret", "token")

    def __init__(self, path, write_private, read_json, file_path=None):
        self.path, self._write, self._read = path, write_private, read_json
        self.file_path = file_path          # optional qobuz.json of the owner (app_id, secret, token; no e-mail, no password)
        self.lock = threading.Lock()
        self.data = None

    def _file(self):
        d = self._read(self.file_path) if self.file_path else None
        return {k: v for k, v in d.items() if k in self.FILE_KEYS and isinstance(v, str) and v.strip()} if isinstance(d, dict) else {}

    def _loaded(self):
        if self.data is None:
            d = self._read(self.path) or {}
            self.data = d if isinstance(d, dict) else {}
        return self.data

    def load(self):
        """session.json's values; what the file route (qobuz.json) has is used for the keys session.json lacks, unless
        they were forgotten on purpose (disconnect, refused token: "ignore_file")."""
        with self.lock:
            d = dict(self._loaded())
            ignore = d.get("ignore_file") or []
            for k, v in self._file().items():
                if not d.get(k) and k not in ignore:
                    d[k], d["from_file_" + k] = v.strip(), True
            return d

    def file_keys(self):
        """The keys the file route provides now (names only)."""
        with self.lock:
            return sorted(self._file()) if self.file_path else []

    def save_app(self, app_id, secret=None, candidates=None, auto=False, private_key=None):
        """The application id (and secret) alone, before any sign-in; the token, if any, is left as it is."""
        if not (isinstance(app_id, str) and re.match(r"^[0-9]{6,12}$", app_id)):
            raise QobuzError("qobuz_bad_app_id", 400)
        if secret is not None and not (isinstance(secret, str) and re.match(r"^[0-9a-f]{32}$", secret)):
            raise QobuzError("qobuz_bad_secret", 400)
        with self.lock:
            d = dict(self._loaded())
            d["app_id"] = app_id
            if secret is not None:
                d["secret"] = secret
            if private_key:
                d["private_key"] = private_key
            elif not auto:
                d.pop("private_key", None)
            d["auto"] = bool(auto)                       # the application id was found by discover(), not typed
            if candidates:
                d["candidates"] = list(candidates)
            elif not auto:
                d.pop("candidates", None)
            d["ignore_file"] = [k for k in (d.get("ignore_file") or []) if k not in ("app_id",) + (("secret",) if secret else ())]
            self._write(self.path, d)
            self.data = d

    def save(self, token, app_id, secret=None, user=None, keep=("auto", "candidates", "private_key", "redirect")):
        if not (isinstance(token, str) and 8 <= len(token) <= 400 and re.match(r"^[\x21-\x7e]+$", token)):
            raise QobuzError("qobuz_bad_token", 400)
        if not (isinstance(app_id, str) and re.match(r"^[0-9]{6,12}$", app_id)):
            raise QobuzError("qobuz_bad_app_id", 400)
        if secret is not None and not (isinstance(secret, str) and re.match(r"^[0-9a-f]{32}$", secret)):
            raise QobuzError("qobuz_bad_secret", 400)
        data = {"token": token, "app_id": app_id, "secret": secret, "user": user, "saved": int(time.time())}   # never a password or an e-mail
        with self.lock:
            old = self._loaded()
            for k in keep:
                if old.get(k) and old.get("app_id") == app_id and not (k == "candidates" and secret):
                    data[k] = old[k]
            self._write(self.path, data)
            self.data = data

    PENDING_TTL = 600

    def start_pending(self, kind, redirect):
        """A browser sign-in was started from this server (the callback route only accepts a code while one is pending)."""
        with self.lock:
            self.pending = {"t": time.time(), "kind": kind, "redirect": redirect}

    def pending_now(self, consume=False):
        with self.lock:
            p = getattr(self, "pending", None)
            if p and time.time() - p["t"] > self.PENDING_TTL:
                p = self.pending = None
            if consume:
                self.pending = None
            return dict(p) if p else None

    def remember_redirect(self, kind):
        """Which redirect worked ('lan' or 'localhost'): later sign-ins start with it."""
        if kind not in ("lan", "localhost"):
            return
        with self.lock:
            d = dict(self._loaded())
            if d.get("redirect") != kind:
                d["redirect"] = kind
                try:
                    self._write(self.path, d)
                except OSError:
                    pass
                self.data = d

    def mark_secret(self, state):
        """'validated' (a signed call was accepted) or 'refused' (Qobuz refused the signature); forgotten when the secret changes."""
        with self.lock:
            d = dict(self._loaded())
            if d.get("secret") and d.get("secret_state") != state:
                d["secret_state"] = state
                try:
                    self._write(self.path, d)
                except OSError:
                    pass
                self.data = d

    def drop_token(self):
        """The token was refused: it is forgotten (the application id stays), so Qobuz is no longer 'configured'."""
        with self.lock:
            d = dict(self._loaded())
            d.pop("token", None)
            d.pop("secret", None)
            d["expired"] = True                          # the page offers a new sign-in
            d["ignore_file"] = sorted(set(d.get("ignore_file") or []) | {"token", "secret"})
            self.data = d
            try:
                self._write(self.path, d)
            except OSError:
                pass

    def clear(self):
        with self.lock:
            self.data = {"ignore_file": list(self.FILE_KEYS)} if self.file_path and self._file() else {}
            try:
                os.remove(self.path)
            except OSError:
                pass
            if self.data:
                try:
                    self._write(self.path, self.data)
                except OSError:
                    pass

    @property
    def connected(self):
        return bool(self.load().get("token"))


def request_sig(method, params, ts, secret):
    """The signature of a signed call: md5 of the method name without its slash, the parameters sorted by name
    (name then value, no separators; the signature itself and the app id excluded), the timestamp and the secret."""
    flat = "".join("%s%s" % (k, params[k]) for k in sorted(params) if k not in ("request_ts", "request_sig", "app_id"))
    return hashlib.md5((method.replace("/", "") + flat + str(ts) + secret).encode()).hexdigest()


# ---------------------------------------------------------------------------------------------------- client

class QobuzClient:
    """GET <API_BASE><method>?... with the application id and the user's token. `opener(request, timeout)` returns an
    object with .read() and raises urllib.error.HTTPError, like urllib.request.urlopen (replaced in the tests)."""
    def __init__(self, session, opener=None, log=lambda *a: None, clock=time.time, sleep=time.sleep):
        self.session, self.log, self.clock, self.sleep = session, log, clock, sleep
        self.opener = opener or (lambda req, timeout: urllib.request.urlopen(req, timeout=timeout))
        self.lock, self.last, self.paused_until = threading.Lock(), 0.0, 0.0

    def paused_for(self):
        return max(0, int(self.paused_until - self.clock()))

    def post(self, method, body, auth=True):
        """POST a JSON body (dynamic/suggest: a read, the answer is a list of tracks)."""
        return self.get(method, None, auth=auth, body=body)

    def post_form(self, method, form):
        """POST an application/x-www-form-urlencoded body, as the web player does (favorite/create, favorite/delete)."""
        return self.get(method, None, form=form)

    def get(self, method, params=None, signed=False, auth=True, body=None, form=None, bad_request=None, secret=None, probe=False, text=None, errors=None, token=None):
        s = self.session.load()
        if not s.get("app_id") or (auth and not s.get("token")):
            raise QobuzError("qobuz_not_connected", 401)
        if self.paused_for():
            raise QobuzError("qobuz_paused", 503)
        params = {k: v for k, v in (params or {}).items() if v is not None}
        tried_unsigned = False
        if signed == "auto":                             # signed when a secret was given, else tried unsigned (the web player's own list calls are)
            signed, tried_unsigned = bool(s.get("secret")), not s.get("secret")
        if signed:
            secret = secret or s.get("secret")           # `secret`: a candidate being tried (see find_secret), not yet kept
            if not secret:
                raise QobuzError("qobuz_no_secret", 400)
            ts = int(self.clock())
            params["request_ts"], params["request_sig"] = ts, request_sig(method, params, ts, secret)
        url = API_BASE + method + "?" + urllib.parse.urlencode(params)
        headers = {"X-App-Id": s["app_id"], "Accept": "application/json", "User-Agent": "OPPO-USB-Music"}
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        elif form is not None:
            data, headers["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
        elif text is not None:
            data, headers["Content-Type"] = text.encode(), "text/plain;charset=UTF-8"
        if token or (auth and s.get("token")):
            headers["X-User-Auth-Token"] = token or s["token"]
        with self.lock:                                  # one request at a time, spaced
            wait = self.last + SPACING - self.clock()
            if wait > 0:
                self.sleep(wait)
            try:
                resp = self.opener(urllib.request.Request(url, data=data, headers=headers), 20)
                body = resp.read()
            except urllib.error.HTTPError as ex:
                self.last = self.clock()
                self.log("qobuz request refused:", method, ex.code)           # never the URL, the token or the answer
                if ex.code == 429:
                    self.paused_until = self.clock() + PAUSE_429
                    raise QobuzError("qobuz_paused", 503)
                if errors and ex.code in errors:             # the caller maps these statuses itself (no pause, no forgetting of the token)
                    raise QobuzError(errors[ex.code], ex.code)
                if probe and ex.code in (401, 402, 403, 404):    # a signature probe: the signature was read, the rest is the account's business
                    return {"probe": ex.code}
                if ex.code == 403:
                    self.paused_until = self.clock() + PAUSE_403
                    raise QobuzError("qobuz_paused", 503)
                if ex.code == 401:
                    if auth:
                        self.session.drop_token()
                    raise QobuzError("qobuz_login_required" if auth else "qobuz_bad_credentials", 401)
                if ex.code == 404:
                    raise QobuzError("not_found", 404)
                if ex.code == 400 and bad_request:           # e.g. user/login with an application id Qobuz does not know
                    raise QobuzError(bad_request, 400)
                if ex.code == 400 and tried_unsigned:        # an unsigned list call refused: it wants the signature, so the secret
                    raise QobuzError("qobuz_no_secret", 400)
                raise QobuzError("qobuz_refused", 502)
            except (urllib.error.URLError, OSError, ValueError):
                self.last = self.clock()
                raise QobuzError("qobuz_unreachable", 502)
            self.last = self.clock()
        try:
            out = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            raise QobuzError("qobuz_error", 502)
        if not isinstance(out, dict):
            raise QobuzError("qobuz_error", 502)
        return out


# ---------------------------------------------------------------------------------------------------- catalogue

class QobuzCatalog:
    """What the Qobuz tab shows, as JSON shaped like the Tidal tab's. Answers are kept in memory a few minutes."""
    HOME_TTL, PAGE_TTL, FAV_TTL = 600, 600, 300

    def __init__(self, client, clock=time.time):
        self.client, self.clock = client, clock
        self.cache, self.lock = {}, threading.RLock()
        self.suggest_at = -1e9

    def cached(self, key, ttl, build):
        with self.lock:
            hit = self.cache.get(key)
            if hit and hit[0] > self.clock():
                return hit[1]
        value = build()
        with self.lock:
            self.cache[key] = (self.clock() + ttl, value)
            if len(self.cache) > 300:
                now = self.clock()
                for k in [k for k, v in self.cache.items() if v[0] < now] or list(self.cache)[:100]:
                    self.cache.pop(k, None)
        return value

    def clear(self):
        with self.lock:
            self.cache.clear()

    @staticmethod
    def _id(value):
        value = str(value)
        if not ID_RE.match(value):
            raise ValueError("bad_id")
        return value

    def home(self, personal=True):
        """{rows: [{key, items}]}: the editorial shelves (no account data), then 'favourite hi-res albums' when connected."""
        def build():
            rows = []
            for kind in FEATURED:
                try:
                    raw = self.client.get("album/getFeatured", {"type": kind, "limit": 20, "offset": 0})
                except QobuzError as ex:
                    if ex.code in ("qobuz_not_connected", "qobuz_login_required", "qobuz_paused"):
                        raise
                    continue                                                 # one shelf missing does not hide the others
                items = ((raw.get("albums") or {}).get("items")) or []
                if items:
                    rows.append({"key": kind, "items": [album_json(a) for a in items if isinstance(a, dict)]})
            return {"rows": rows}
        out = dict(self.cached("home", self.HOME_TTL, build))
        return out

    def search(self, query, limit=20):
        query = str(query or "").strip()[:100]
        if not query:
            return {"albums": [], "tracks": [], "artists": [], "playlists": []}
        def build():
            raw = self.client.get("catalog/search", {"query": query, "limit": limit})
            pick = lambda k: [x for x in (((raw.get(k) or {}).get("items")) or []) if isinstance(x, dict)]
            return {"albums": [album_json(a) for a in pick("albums")], "tracks": [track_json(t) for t in pick("tracks")],
                    "artists": [artist_json(a) for a in pick("artists")], "playlists": [playlist_json(p) for p in pick("playlists")]}
        return self.cached("search:" + query.casefold(), self.PAGE_TTL, build)

    def album(self, album_id):
        album_id = self._id(album_id)
        return self.cached("album:" + album_id, self.PAGE_TTL,
                           lambda: album_detail(self.client.get("album/get", {"album_id": album_id})))

    def artist(self, artist_id):
        artist_id = str(int(artist_id))
        def build():
            raw = self.client.get("artist/page", {"artist_id": artist_id})
            bio = _plain(((raw.get("biography") or {}).get("content")))
            top = [track_json(t) for t in (raw.get("top_tracks") or []) if isinstance(t, dict)]
            return artist_json(raw) | {"bio": bio, "top": top,
                                       "similar": [artist_json(a) for a in ((raw.get("similar_artists") or {}).get("items") or []) if isinstance(a, dict)]}
        return self.cached("artist:" + artist_id, self.PAGE_TTL, build)

    def playlist(self, playlist_id):
        playlist_id = str(int(playlist_id))
        def build():
            raw = self.client.get("playlist/get", {"playlist_id": playlist_id, "extra": "tracks", "limit": 500})
            items = [track_json(t) for t in (((raw.get("tracks") or {}).get("items")) or []) if isinstance(t, dict)]
            return playlist_json(raw) | {"items": items}
        return self.cached("playlist:" + playlist_id, self.PAGE_TTL, build)

    def track(self, track_id):
        """One track by id (track/get): used to build a play queue of loose tracks, as the Tidal tab's `track` does."""
        track_id = str(int(track_id))
        return self.cached("track:" + track_id, self.PAGE_TTL, lambda: track_json(self.client.get("track/get", {"track_id": track_id})))

    # ------------------------------------------------------------------ radios
    # Qobuz has no radio of its own. What exists (checked against a real account, see notes/qobuz-radio.md):
    #   dynamic/suggest (POST)         tracks "like" a seed track: up to 30, full track objects (no 'limit' above 30); the answer is
    #                                  kept per account for a short while whatever the seed is, so it is asked once a minute at most
    #   artist/getSimilarArtists       the similar artists of an artist (id, name, albums_count), up to the 'total' asked for
    #   artist/page                    the artist's top tracks (and 5 similar artists)
    # (track/getRadio, artist/getRadio, artist/get?extra=similarArtists answer 400.) A radio is a list of track dicts shaped
    # like track_json's; only tracks that can be streamed are kept (no previews, no unavailable tracks), each once.
    SUGGEST_MAX, SUGGEST_GAP = 30, 60.0
    RADIO_SIMILAR, RADIO_PER_ARTIST, RADIO_OWN = 6, 2, 5

    @staticmethod
    def playable(tj):
        return bool(tj.get("available")) and not tj.get("preview") and tj.get("id") is not None

    @staticmethod
    def title_key(tj):
        """The artist and title of a track without its brackets and punctuation: a remaster is the same song."""
        text = re.sub(r"[(\[][^)\]]*[)\]]", " ", "%s %s" % (tj.get("artist") or "", tj.get("title") or ""))
        return re.sub(r"[\W_]+", " ", text.casefold()).strip()

    def _unique(self, tracks, skip_ids=(), skip_titles=()):
        """The playable tracks of the list, each song once, without the ids and songs to skip."""
        ids, titles, out = {str(i) for i in skip_ids}, set(skip_titles), []
        for tj in tracks:
            key = self.title_key(tj)
            if not self.playable(tj) or str(tj["id"]) in ids or key in titles:
                continue
            ids.add(str(tj["id"]))
            titles.add(key)
            out.append(tj)
        return out

    def remember(self, tracks):
        """The tracks' JSON kept as `track(id)`'s answer: a queue of radio tracks needs no request per track."""
        for tj in tracks:
            if tj.get("id") is not None:
                with self.lock:
                    self.cache["track:%s" % tj["id"]] = (self.clock() + self.PAGE_TTL, tj)

    def similar_artists(self, artist_id, limit=20):
        """[{id, name, picture}] Qobuz gives as like this artist (artist/getSimilarArtists)."""
        artist_id = str(int(artist_id))
        def build():
            raw = self.client.get("artist/getSimilarArtists", {"artist_id": artist_id, "limit": limit})
            return [artist_json(a) for a in (((raw.get("artists") or {}).get("items")) or []) if isinstance(a, dict) and a.get("id")]
        return self.cached("similar:%s:%d" % (artist_id, limit), self.PAGE_TTL, build)

    def _seed(self, track_id):
        """What dynamic/suggest wants of a seed track: its ids of track, artist, genre and label (track/get)."""
        def build():
            raw = self.client.get("track/get", {"track_id": track_id})
            al = raw.get("album") or {}
            who = raw.get("performer") or al.get("artist") or {}
            self.remember([track_json(raw)])
            return {"track_id": int(track_id), "artist_id": who.get("id"), "genre_id": (al.get("genre") or {}).get("id"),
                    "label_id": (al.get("label") or {}).get("id")}
        return self.cached("seed:" + track_id, self.PAGE_TTL, build)

    def track_radio(self, track_id, skip_ids=(), skip_titles=()):
        """{"items": [track JSON]}: Qobuz's suggestions from this track (dynamic/suggest), else, when it was asked a minute ago
        or is empty, the top tracks of similar artists. The seed itself is not in it."""
        track_id = str(int(track_id))
        def build():
            seed, items = self._seed(track_id), []
            with self.lock:
                free = self.clock() - self.suggest_at >= self.SUGGEST_GAP
                if free:
                    self.suggest_at = self.clock()
            if free:
                try:
                    raw = self.client.post("dynamic/suggest", {"limit": self.SUGGEST_MAX, "listened_tracks_ids": [int(track_id)],
                                                               "track_to_analyse": [{k: v for k, v in seed.items() if v is not None}]})
                    items = [track_json(t) for t in (((raw.get("tracks") or {}).get("items")) or []) if isinstance(t, dict)]
                except QobuzError as ex:
                    if ex.code in ("qobuz_not_connected", "qobuz_login_required", "qobuz_paused"):
                        raise
            items = self._unique(items, {track_id})
            if len(items) < 5 and seed.get("artist_id"):
                items = self._unique(items + self.artist_radio(seed["artist_id"], own=2)["items"], {track_id})
            self.remember(items)
            return {"items": items}
        out = self.cached("trackradio:" + track_id, self.FAV_TTL, build)
        return {"items": self._unique(out["items"], skip_ids, skip_titles)} if (skip_ids or skip_titles) else out

    def artist_radio(self, artist_id, own=None, rng=random, extra=None, same=None):
        """{"artist", "similar": [names Qobuz gave], "items": [track JSON]}: the artist's top tracks, then those of similar artists, the artist's
        first. Similar artists: Qobuz's; none known -> extra(name) gives names (our similarity graph) looked up in the
        catalogue (same(a, b): whether two names are one artist)."""
        artist_id = str(int(artist_id))
        own = self.RADIO_OWN if own is None else own
        page = self.artist(artist_id)
        name = page.get("name") or ""
        similar = [a for a in self.similar_artists(artist_id) if str(a["id"]) != artist_id]
        known = [a["name"] for a in similar]                 # Qobuz's own answer (what the similarity graph may learn)
        if not similar and extra and name:
            same = same or (lambda a, b: str(a).casefold() == str(b).casefold())
            for wanted in list(extra(name))[:self.RADIO_SIMILAR * 2]:
                try:
                    found = self.client.get("catalog/search", {"query": str(wanted)[:100], "limit": 5})
                except QobuzError as ex:
                    if ex.code in ("qobuz_not_connected", "qobuz_login_required", "qobuz_paused"):
                        raise
                    continue
                hit = next((artist_json(a) for a in (((found.get("artists") or {}).get("items")) or [])
                            if isinstance(a, dict) and a.get("id") and same(_name(a), wanted)), None)
                if hit and str(hit["id"]) != artist_id and all(hit["id"] != x["id"] for x in similar):
                    similar.append(hit)
                if len(similar) >= self.RADIO_SIMILAR:
                    break
        mine = self._unique(page.get("top") or [])
        rng.shuffle(mine)
        mine = mine[:own]
        theirs, seen = [], {str(t["id"]) for t in mine}
        pool = list(similar[:self.RADIO_SIMILAR * 2])
        rng.shuffle(pool)
        for a in pool[:self.RADIO_SIMILAR]:
            try:
                top = self.artist(str(a["id"])).get("top") or []
            except (QobuzError, ValueError) as ex:
                if isinstance(ex, QobuzError) and ex.code in ("qobuz_not_connected", "qobuz_login_required", "qobuz_paused"):
                    raise
                continue
            top = self._unique(top, seen)
            rng.shuffle(top)
            theirs.append(top[:self.RADIO_PER_ARTIST])
            seen.update(str(t["id"]) for t in top[:self.RADIO_PER_ARTIST])
        padded = [g + [None] * (self.RADIO_PER_ARTIST - len(g)) for g in theirs]
        flat = [t for round_ in zip(*padded) for t in round_ if t]       # one of each artist, then their second ones
        items, mine_left = mine[:1], mine[1:]
        for i, t in enumerate(flat):                                      # the artist first, then two of theirs for one of his own
            items.append(t)
            if i % 2 == 1 and mine_left:
                items.append(mine_left.pop(0))
        items += mine_left
        items = self._unique(items)
        self.remember(items)
        return {"artist": name, "similar": known, "items": items}

    def favorites(self, kind="albums", offset=0, limit=100):
        if kind not in ("albums", "tracks", "artists"):
            raise ValueError("bad_kind")
        offset, limit = max(0, int(offset)), max(1, min(100, int(limit)))
        shape = {"albums": album_json, "tracks": track_json, "artists": artist_json}[kind]
        def build():
            raw = self.client.get("favorite/getUserFavorites", {"type": kind, "offset": offset, "limit": limit}, signed="auto")
            node = raw.get(kind) or {}
            return {"items": [shape(x) for x in (node.get("items") or []) if isinstance(x, dict)], "total": node.get("total")}
        return self.cached("fav:%s:%d:%d" % (kind, offset, limit), self.FAV_TTL, build)

    FAV_KINDS = {"album": "albums", "track": "tracks", "artist": "artists"}

    def fav_ids(self):
        """{"album": set of ids, "track": set, "artist": set} of the favourites (strings), kept a few minutes."""
        def build():
            raw = self.client.get("favorite/getUserFavoriteIds", {}, signed="auto")
            out = {}
            for kind, plural in self.FAV_KINDS.items():
                got = raw.get(plural + "_ids")
                if not isinstance(got, list):
                    got = raw.get(plural)
                out[kind] = {str(x.get("id") if isinstance(x, dict) else x) for x in (got or [])}
            return out
        return self.cached("fav-ids", self.FAV_TTL, build)

    def favorite(self, kind, item_id, on):
        """Adds or removes an album, a track or an artist from the Qobuz favourites; returns {ok, kind, id, favorite}."""
        item_id = str(item_id)
        if kind not in self.FAV_KINDS:
            raise ValueError("bad_kind")
        if not (re.match(r"^[0-9A-Za-z]{1,40}$", item_id) if kind == "album" else item_id.isdigit() and len(item_id) < 20):
            raise ValueError("bad_id")
        self.client.post_form("favorite/create" if on else "favorite/delete", {kind + "_ids": item_id})
        with self.lock:
            for key in [k for k in self.cache if k.startswith(("fav:", "fav-ids", "home"))]:
                del self.cache[key]
        return {"ok": True, "kind": kind, "id": item_id, "favorite": bool(on)}

    def purchases(self, kind="albums", offset=0, limit=100):
        if kind not in ("albums", "tracks"):
            raise ValueError("bad_kind")
        offset, limit = max(0, int(offset)), max(1, min(100, int(limit)))
        shape = album_json if kind == "albums" else track_json
        def build():
            raw = self.client.get("purchase/getUserPurchases", {"type": kind, "offset": offset, "limit": limit}, signed="auto")
            node = raw.get(kind) or {}
            return {"items": [shape(x) for x in (node.get("items") or []) if isinstance(x, dict)], "total": node.get("total")}
        return self.cached("buy:%s:%d:%d" % (kind, offset, limit), self.FAV_TTL, build)


def file_url(client, track_id, quality):
    """The one signed call this foundation makes: track/getFileUrl for a single track, at the format_id the
    quality setting asks for. Returns {url, format, bits, rate, mime} or raises QobuzError (qobuz_no_secret if the
    session has no secret, qobuz_hires_not_streamable if Qobuz refuses the quality because of the subscription)."""
    fmt = QUALITIES.get(quality, QUALITIES["hires"])
    raw = client.get("track/getFileUrl", {"track_id": int(track_id), "format_id": fmt, "intent": "stream"}, signed=True)
    url = raw.get("url")
    if not url:
        raise QobuzError("qobuz_hires_not_streamable", 502)
    return {"url": url, "format": format_of(raw), "bits": raw.get("bit_depth") or None, "rate": raw.get("sampling_rate") or None,
            "mime": raw.get("mime_type") or ""}


def format_of(raw):
    mime = (raw.get("mime_type") or "").lower()
    if "flac" in mime:
        return "flac"
    if "mpeg" in mime or "mp3" in mime:
        return "mp3"
    return ""


QUALITY_STEPS = ("hires", "hires96", "lossless", "mp3")     # falling back one notch at a time on qobuz_hires_not_streamable


class QobuzTrackFile:
    """A Qobuz track written to a cache file (the USB player's /pi/qobuz/<token>.flac): file_url() is the only API
    call, the audio itself is fetched directly at the URL it gives (Qobuz's CDN, not the throttled API), with its own
    opener (injectable, like QobuzClient's). The requested quality is tried first; when Qobuz refuses it
    (qobuz_hires_not_streamable: the subscription does not give it), the next lower quality is tried, down to mp3,
    before giving up. No DASH, no segments, no remux: the file Qobuz serves is written as is."""
    def __init__(self, client, opener=None, user_agent="OPPO-USB-Music"):
        self.client, self.agent = client, user_agent
        self.opener = opener or (lambda req, timeout: urllib.request.urlopen(req, timeout=timeout))

    def stream(self, track_id, quality):
        """file_url()'s answer, stepping down from quality on qobuz_hires_not_streamable. Re-raises any other error
        (qobuz_no_secret, qobuz_not_connected, qobuz_paused…) at once: those do not get better one quality down."""
        start = QUALITY_STEPS.index(quality) if quality in QUALITY_STEPS else 0
        last = None
        for q in QUALITY_STEPS[start:]:
            try:
                return file_url(self.client, track_id, q)
            except QobuzError as ex:
                if ex.code != "qobuz_hires_not_streamable":
                    raise
                last = ex
        raise last or QobuzError("qobuz_hires_not_streamable", 502)

    def fetch(self, track, dest, abort, quality, info=None):
        """Downloads track (a dict with at least "id") to dest ("<dest>.part" renamed once complete). Returns
        {path, format, bits, rate}. QobuzError: refused (also when every quality down to mp3 was refused);
        RuntimeError("aborted") when `abort` is set before or during the download."""
        if abort.is_set():
            raise RuntimeError("aborted")
        info = info or self.stream(track["id"], quality)
        part = dest + ".part"
        try:
            req = urllib.request.Request(info["url"], headers={"User-Agent": self.agent})
            with self.opener(req, 20) as r:
                with open(part, "wb") as f:
                    while True:
                        if abort.is_set():
                            raise RuntimeError("aborted")
                        chunk = r.read(1 << 16)
                        if not chunk:
                            break
                        f.write(chunk)
            size = os.path.getsize(part)
            if size < 1024:
                raise QobuzError("qobuz_empty", 502)
            os.replace(part, dest)
        except BaseException:
            try:
                os.remove(part)
            except OSError:
                pass
            raise
        return {"path": dest, "format": info.get("format"), "bits": info.get("bits"), "rate": info.get("rate")}


def login(session, client, catalog, token, app_id, secret=None):
    """Keeps the pasted token, checks it with one authenticated call, and forgets it again when Qobuz refuses it
    (nothing stays configured then). Returns the account's display name (may be None)."""
    session.save(token, app_id, secret)
    catalog.clear()
    try:
        who = client.get(VALIDATE)
    except QobuzError as ex:
        session.clear()
        raise QobuzError("qobuz_bad_token" if ex.code in ("qobuz_login_required", "not_found") else ex.code,
                         401 if ex.code in ("qobuz_login_required", "not_found") else ex.status)
    name = who.get("display_name") or who.get("login")
    session.save(token, app_id, secret, user=str(name)[:60] if name else None)
    return name


# ---------------------------------------------------------------------------------------------------- sign-in with the account

def _plan_of(who):
    """(plan label, best quality the account streams: hires | lossless | mp3 | none) from user/login's or user/get's answer."""
    cred = who.get("credential") if isinstance(who.get("credential"), dict) else {}
    par = cred.get("parameters") if isinstance(cred.get("parameters"), dict) else {}
    sub = who.get("subscription") if isinstance(who.get("subscription"), dict) else {}
    label = cred.get("label") or sub.get("offer") or ""
    best = "hires" if par.get("hires_streaming") else "lossless" if par.get("lossless_streaming") else "mp3" if (par or cred) else "none"
    return str(label)[:60], best


WEB = "https://play.qobuz.com"
FETCH_LIMIT = 16 << 20              # the web player's script is about 9 MB
FETCH_TIMEOUT = 15
BUNDLE_RE = re.compile(r'<script[^>]+src="([^"]*bundle[^"]*\.js)"')
APP_ID_RES = (re.compile(r'production:\{api:\{appId:"([0-9]{6,12})"'), re.compile(r'\bappId:"([0-9]{9})"'))
PRIVATE_KEY_RE = re.compile(r'privateKey:\s*"([A-Za-z0-9]{6,30})"')     # the web player's OAuth key (qobuz-dl PR 331)
SEED_RE = re.compile(r'[a-z]\.initialSeed\("([\w=]+)",window\.utimezone\.([a-z]+)\)')
INFO_RE = re.compile(r'name:"\w+/([A-Za-z]+)",info:"([\w=]+)",extras:"([\w=]+)"')


def allowed_url(url):
    """HTTPS, a qobuz.com host: nothing else is ever fetched for the discovery (replaced in the tests)."""
    u = urllib.parse.urlsplit(url)
    host = (u.hostname or "").lower()
    return u.scheme == "https" and (host == "qobuz.com" or host.endswith(".qobuz.com"))


class _SameSite(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_url(newurl):
            raise urllib.error.URLError("redirect refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(url, opener):
    if not allowed_url(url):
        raise QobuzError("qobuz_discovery_failed", 502)
    req = urllib.request.Request(url, headers={"User-Agent": "OPPO-USB-Music", "Accept": "text/html,application/javascript,*/*"})
    try:
        if opener is None:
            r = urllib.request.build_opener(_SameSite).open(req, timeout=FETCH_TIMEOUT)
        else:
            r = opener(req, FETCH_TIMEOUT)
        data = r.read(FETCH_LIMIT + 1)
    except (urllib.error.URLError, OSError, ValueError):
        raise QobuzError("qobuz_discovery_failed", 502)
    if isinstance(data, str):
        data = data.encode()
    if len(data) > FETCH_LIMIT:
        raise QobuzError("qobuz_discovery_failed", 502)
    return data.decode("utf-8", "replace")


def parse_bundle(text):
    """(application id or None, [candidate signing secrets, 32 hex characters each]) from the web player's script.
    The candidates are what the player assembles from its seeds (base64 of seed+info+extras without the last 44
    characters, the scheme the open tools use); which one Qobuz accepts is found by find_secret()."""
    app_id = None
    for rx in APP_ID_RES:
        m = rx.search(text)
        if m:
            app_id = m.group(1)
            break
    infos = {tz.lower(): (i, e) for tz, i, e in INFO_RE.findall(text)}
    out = []
    for seed, tz in SEED_RE.findall(text):
        if tz in infos:
            try:
                cand = base64.b64decode((seed + infos[tz][0] + infos[tz][1])[:-44]).decode("ascii")
            except (ValueError, UnicodeError):
                continue
            if re.match(r"^[0-9a-f]{32}$", cand) and cand not in out:
                out.append(cand)
    return app_id, out


def parse_private_key(text):
    m = PRIVATE_KEY_RE.search(text)
    return m.group(1) if m else None


def discover(opener=None):
    """Reads Qobuz's public web player (the login page, then its script) from this server and returns
    {"app_id", "candidates"}; qobuz_discovery_failed when the site is unreachable or its shape changed. Nothing found is
    logged or returned by the API: the caller keeps it in the private session file only."""
    page = _fetch(WEB + "/login", opener)
    m = BUNDLE_RE.search(page)
    if not m:
        raise QobuzError("qobuz_discovery_failed", 502)
    bundle = _fetch(urllib.parse.urljoin(WEB + "/login", m.group(1)), opener)
    app_id, cands = parse_bundle(bundle)
    if not app_id:
        raise QobuzError("qobuz_discovery_failed", 502)
    return {"app_id": app_id, "candidates": cands, "private_key": parse_private_key(bundle)}


def sample_track(client):
    """The id of a streamable track of the catalogue (a search), or None."""
    found = client.get("catalog/search", {"query": "jazz", "limit": 10, "type": "tracks"})
    return next((t.get("id") for t in ((found.get("tracks") or {}).get("items") or []) if isinstance(t, dict) and t.get("streamable") and t.get("id")), None)


def find_secret(client, candidates):
    """The candidate Qobuz's signature check accepts, or None. One signed track/getFileUrl per candidate on a track of
    the catalogue (found by a search), only to see whether the signature is read: 400 is a refused signature, any other
    answer means it was accepted, and the file URL, if any, is never read or kept."""
    if not candidates:
        return None
    tid = sample_track(client)
    if not tid:
        return None
    for cand in candidates:
        try:
            client.get("track/getFileUrl", {"track_id": int(tid), "format_id": QUALITIES["mp3"], "intent": "stream"}, signed=True, secret=cand,
                       bad_request="qobuz_bad_signature", probe=True)
        except QobuzError as ex:
            if ex.code == "qobuz_bad_signature":
                continue
            raise
        return cand
    return None


def sign_in(session, client, catalog, email, password, discover=None, opener=None):
    """The card's one form. With no application id yet, it is found first (discover(): qobuz_discovery_failed when it
    cannot be: the page then opens the manual block). ONE user/login call with it keeps ONLY the token and the display
    name (the e-mail and the password live in this function's frame and in the request, nowhere else: not stored, not
    logged, not in any error), then the signing secret is looked for among the candidates (best effort: browsing works
    without it). Errors: qobuz_discovery_failed, qobuz_bad_credentials (401), qobuz_bad_app_id (400), plus the client's
    (qobuz_paused, qobuz_unreachable...). Returns the account's display name (may be None)."""
    if not (isinstance(email, str) and isinstance(password, str) and 3 <= len(email.strip()) <= 200 and 1 <= len(password) <= 200):
        raise QobuzError("qobuz_bad_credentials", 400)
    s = session.load()
    if not s.get("app_id"):
        found = (discover or globals()["discover"])()
        session.save_app(found["app_id"], candidates=found["candidates"], auto=True, private_key=found.get("private_key"))
        s = session.load()
    out = client.get("user/login", {"email": email.strip(), "password": password}, auth=False, bad_request="qobuz_bad_app_id")
    token = out.get("user_auth_token")
    user = out.get("user") if isinstance(out.get("user"), dict) else {}
    if not isinstance(token, str):
        raise QobuzError("qobuz_error", 502)
    name = user.get("display_name") or user.get("login")
    session.save(token, s["app_id"], s.get("secret") or None, user=str(name)[:60] if name else None)
    catalog.clear()
    detect_secret(session, client)
    return name


def redetect(session, client, discover=None):
    """'Detect again': reads the web player once more, refreshes the candidates (same application id only) and looks for
    the secret. True when a secret is kept. qobuz_discovery_failed when the site cannot be read or names another application."""
    found = (discover or globals()["discover"])()
    s = session.load()
    if s.get("app_id") and s["app_id"] != found["app_id"]:
        raise QobuzError("qobuz_discovery_failed", 502)
    session.save_app(found["app_id"], candidates=found["candidates"], auto=s.get("auto", not s.get("app_id")), private_key=found.get("private_key"))
    return detect_secret(session, client)


def detect_secret(session, client):
    """Looks for the signing secret among the kept candidates and keeps the one that works. Best effort; True when a secret is kept."""
    s = session.load()
    if s.get("secret") or not s.get("token") or not s.get("candidates"):
        return bool(s.get("secret"))
    try:
        found = find_secret(client, s["candidates"])
    except QobuzError:
        return False
    if found:
        session.save(s["token"], s["app_id"], found, user=s.get("user"))
        session.mark_secret("validated")
    return bool(found)


def check(client):
    """The 'Test' button: user/get with the stored token. {user, plan, quality} (quality: the best the account streams).
    qobuz_login_required (the token is refused: it is forgotten, the page offers a new sign-in) or the client's errors."""
    who = client.get(VALIDATE)
    plan, best = _plan_of(who)
    name = who.get("display_name") or who.get("login")
    return {"user": str(name)[:60] if name else None, "plan": plan, "quality": best}


def test_track(client, track_id, quality):
    """The optional, explicit test of one track's getFileUrl (owner's say-so): {format, bits, rate}, never the URL."""
    info = file_url(client, track_id, quality)
    return {"format": info["format"], "bits": info["bits"], "rate": info["rate"]}


# ---------------------------------------------------------------------------------------------------- browser sign-in (OAuth)
# The flow the open tools use now that user/login answers 401 (vitiko98/qobuz-dl pull request 331, `qobuz-dl oauth`):
#  1. the user opens  https://www.qobuz.com/signin/oauth?ext_app_id=<web player app id>&redirect_url=http://localhost:<port>
#     and signs in on Qobuz's own page (the password never reaches this server);
#  2. Qobuz redirects the browser to the redirect_url with ?code=<code> (or ?code_autorisation=<code>);
#  3. GET oauth/callback?code=<code>&private_key=<the web player's key>&app_id=<app id>  ->  {"token": ...};
#  4. that token is the user token (X-User-Auth-Token); the PR then POSTs user/login ("extra=partner") with it for the profile.
# The application id and the private key come from the web player's script (discover()). When the browser is not on the
# server's machine, the redirect page does not load: the user pastes the address he landed on (or just the code).
OAUTH_URL = "https://www.qobuz.com/signin/oauth"
CODE_RE = re.compile(r"^[A-Za-z0-9._~%+=-]{4,400}$")


CALLBACK_PATH = "/api/qobuz/oauth-callback"


def lan_host_ok(host):
    """localhost, a private / loopback / link-local / CGNAT (VPN) address, a .local name or a one-label LAN name: the places
    a home server is reached at. Never a public name or address."""
    host = (host or "").lower().strip("[]")
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local or (ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"))
    except ValueError:
        pass
    if host == "localhost" or host.endswith(".local"):
        return re.match(r"^[a-z0-9.-]{1,100}$", host) is not None
    return re.match(r"^[a-z0-9-]{1,63}$", host) is not None and not host.isdigit()


def _split_origin(url):
    u = urllib.parse.urlsplit(str(url or ""))
    try:
        port = u.port
    except ValueError:
        return None
    if u.scheme != "http" or not lan_host_ok(u.hostname) or u.query or u.fragment or u.username or (port is not None and not 1 <= port <= 65535):
        return None
    return u, port or 80


def redirect_ok(url):
    """The redirects this server asks Qobuz for: http://localhost:<port> (the form the open tools use) or one of our own
    addresses on a LAN host with the callback path."""
    got = _split_origin(url)
    return bool(got) and got[0].path in ("", CALLBACK_PATH)


def lan_redirect(origin):
    """Our own callback address on the host the browser used to open the page (None when that host is not a LAN one)."""
    got = _split_origin(origin)
    if not got or got[0].path not in ("", "/"):
        return None
    u, port = got
    host = u.hostname if ":" not in u.hostname else "[%s]" % u.hostname
    return "http://%s:%d%s" % (host, port, CALLBACK_PATH)


def oauth_begin(session, origin, port, mode=None, discover=None):
    """Starts a browser sign-in: {"url": address to open on Qobuz, "kind": "lan" | "localhost"}. The LAN address of this
    server is tried first (Qobuz may send the browser straight back to it and the card finishes by itself), unless the
    last working redirect was localhost or mode asks for it; localhost is the form the open tools use (the address
    is then pasted back). A pending sign-in is recorded: the callback accepts a code only while one is."""
    pref = mode if mode in ("lan", "localhost") else (session.load().get("redirect") or "lan")
    lan = lan_redirect(origin) if pref == "lan" else None
    redirect, kind = (lan, "lan") if lan else ("http://localhost:%d" % int(port), "localhost")
    url = oauth_url(session, redirect, discover)
    session.start_pending(kind, redirect)
    return {"url": url, "kind": kind}


def oauth_callback(session, client, catalog, query):
    """GET /api/qobuz/oauth-callback?code=... (or code_autorisation=...), where Qobuz sent the browser. Only while a sign-in
    started here is pending (10 minutes); the code is used once, never echoed or logged. Returns the display name."""
    pending = session.pending_now(consume=True)
    if not pending:
        raise QobuzError("qobuz_oauth_no_pending", 400)
    q = urllib.parse.parse_qs(query or "")
    code = next((q[k][0] for k in ("code", "code_autorisation") if q.get(k) and CODE_RE.match(q[k][0])), None)
    if not code:
        raise QobuzError("qobuz_oauth_bad_code", 400)
    name = oauth_finish(session, client, catalog, code, _remember=False)
    session.remember_redirect(pending["kind"])
    return name


def oauth_url(session, redirect, discover=None):
    """The address to open on Qobuz (app id and private key found first when the session has none). Returns it."""
    s = session.load()
    if not s.get("app_id") or not s.get("private_key"):
        found = (discover or globals()["discover"])()
        if s.get("app_id") and s["app_id"] != found["app_id"]:
            raise QobuzError("qobuz_discovery_failed", 502)        # a typed application id of another application: not mixed
        if not found.get("private_key"):
            raise QobuzError("qobuz_oauth_unavailable", 502)
        session.save_app(found["app_id"], candidates=found["candidates"], auto=s.get("auto", not s.get("app_id")), private_key=found["private_key"])
        s = session.load()
    if not redirect_ok(redirect):
        raise QobuzError("bad_request", 400)
    return "%s?ext_app_id=%s&redirect_url=%s" % (OAUTH_URL, s["app_id"], redirect)


def code_of(pasted):
    """The authorisation code from what the user pasted: the whole address he was redirected to (code= or
    code_autorisation=, in the query or after #), or the bare code. None when there is none."""
    text = str(pasted or "").strip()
    if not text:
        return None
    if "=" in text or "?" in text or "/" in text:
        if "://" not in text:
            text = "http://x/" + text if text.startswith(("?", "#")) else "http://" + text
        u = urllib.parse.urlsplit(text)
        for part in (u.query, u.fragment):
            q = urllib.parse.parse_qs(part)
            for k in ("code", "code_autorisation"):
                if q.get(k) and CODE_RE.match(q[k][0]):
                    return q[k][0]
        return None
    return text if CODE_RE.match(text) else None


def oauth_finish(session, client, catalog, pasted, _remember=True):
    """Step 3-4: the code becomes the user token (kept, with the display name, in the private session file only).
    Errors: qobuz_oauth_bad_code (nothing usable pasted), qobuz_oauth_unavailable (no app id / private key: sign-in
    was not started), qobuz_oauth_refused (Qobuz refused the code: expired or already used; 403 does NOT pause the
    client), qobuz_error, plus the client's. Returns the display name (may be None)."""
    code = code_of(pasted)
    if not code:
        raise QobuzError("qobuz_oauth_bad_code", 400)
    s = session.load()
    if not s.get("app_id") or not s.get("private_key"):
        raise QobuzError("qobuz_oauth_unavailable", 400)
    out = client.get("oauth/callback", {"code": code, "private_key": s["private_key"], "app_id": s["app_id"]}, auth=False,
                     errors={400: "qobuz_oauth_refused", 401: "qobuz_oauth_refused", 403: "qobuz_oauth_refused"})
    token = out.get("token") or out.get("user_auth_token")
    if not isinstance(token, str):
        raise QobuzError("qobuz_error", 502)
    name = None
    try:                                                    # the profile, as the open tools ask for it (best effort)
        who = client.get("user/login", {}, auth=False, text="extra=partner", token=token)
        user = who.get("user") if isinstance(who.get("user"), dict) else {}
        name = user.get("display_name") or user.get("login")
    except QobuzError as ex:
        if ex.code == "qobuz_paused":
            raise
    session.save(token, s["app_id"], s.get("secret") or None, user=str(name)[:60] if name else None)
    catalog.clear()
    if not name:
        try:
            who = client.get(VALIDATE)
            name = who.get("display_name") or who.get("login")
            session.save(token, s["app_id"], session.load().get("secret") or None, user=str(name)[:60] if name else None)
        except QobuzError as ex:
            if ex.code == "qobuz_login_required":
                raise QobuzError("qobuz_oauth_refused", 401)
    detect_secret(session, client)
    if _remember:                                           # pasted back: the redirect worked when the address was ours
        pending = session.pending_now(consume=True)
        host = urllib.parse.urlsplit(str(pasted)).hostname if "://" in str(pasted) else None
        if pending and host and host == urllib.parse.urlsplit(pending["redirect"]).hostname:
            session.remember_redirect(pending["kind"])
    return name


# ---------------------------------------------------------------------------------------------------- the card's Test: does playback work?

URL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def target_of(text):
    """What the user typed in 'album or track to try': a track id (digits), an album id (letters and digits) or a Qobuz
    address (play.qobuz.com/album/..., open.qobuz.com/track/..., with or without a language and a slug). Returns
    ("track" | "album", id), or None for an empty field; raises qobuz_bad_target when it is neither."""
    text = str(text or "").strip()
    if not text:
        return None
    if "/" in text or "?" in text:
        path = urllib.parse.urlsplit(text if "://" in text else "http://" + text).path
        parts = [p for p in path.split("/") if p]
        for i, p in enumerate(parts):
            if p in ("track", "album") and i + 1 < len(parts):
                ident = parts[-1] if p == "album" else parts[i + 1]
                if URL_ID_RE.match(ident):
                    return (p, ident)
        raise QobuzError("qobuz_bad_target", 400)
    if not URL_ID_RE.match(text):
        raise QobuzError("qobuz_bad_target", 400)
    return ("track", text) if text.isdigit() and len(text) <= 10 else ("album", text)


def streamable_track_of(client, target):
    """The id of the track to try: the given one, the first streamable track of the given album, or one picked from the
    catalogue. QobuzError qobuz_track_not_streamable when the album has none."""
    kind, ident = target or (None, None)
    if kind == "track":
        return int(ident)
    if kind == "album":
        album = client.get("album/get", {"album_id": ident})
        items = (album.get("tracks") or {}).get("items") or []
        tid = next((t.get("id") for t in items if isinstance(t, dict) and t.get("streamable") and t.get("id")), None)
        if not tid:
            raise QobuzError("qobuz_track_not_streamable", 404)
        return int(tid)
    tid = sample_track(client)
    if not tid:
        raise QobuzError("qobuz_track_not_streamable", 404)
    return int(tid)


def playback_check(session, client, target, quality):
    """Proof that playback works: a signed track/getFileUrl on a streamable track (the given one, one of the given album,
    or one picked automatically), stepping down in quality like the player does. Never returns the file URL or the secret.
    {"ok": True, "format", "bits", "rate"} or {"ok": False, "reason": <code>} with reason one of qobuz_no_secret,
    qobuz_bad_signature (the secret is refused: it is marked so), qobuz_not_allowed (the subscription does not allow the
    track), qobuz_track_not_streamable, qobuz_hires_not_streamable, or the client's (qobuz_paused, qobuz_unreachable...).
    A good answer marks the secret validated."""
    s = session.load()
    if not s.get("secret"):
        if not detect_secret(session, client):
            return {"ok": False, "reason": "qobuz_no_secret"}
    try:
        tid = streamable_track_of(client, target)
        last = None
        start = QUALITY_STEPS.index(quality) if quality in QUALITY_STEPS else 0
        for q in QUALITY_STEPS[start:]:
            raw = client.get("track/getFileUrl", {"track_id": tid, "format_id": QUALITIES[q], "intent": "stream"}, signed=True,
                             bad_request="qobuz_bad_signature", errors={403: "qobuz_not_allowed", 404: "qobuz_track_not_streamable"})
            if raw.get("url"):
                session.mark_secret("validated")
                return {"ok": True, "format": format_of(raw), "bits": raw.get("bit_depth") or None, "rate": raw.get("sampling_rate") or None}
            last = "qobuz_hires_not_streamable"
        return {"ok": False, "reason": last or "qobuz_hires_not_streamable"}
    except QobuzError as ex:
        if ex.code == "qobuz_bad_signature":
            session.mark_secret("refused")
        if ex.code == "qobuz_login_required":
            raise
        return {"ok": False, "reason": ex.code}
