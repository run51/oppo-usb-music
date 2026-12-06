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

No audio is requested here: playing a track (a file URL) is a separate, later piece."""
import hashlib
import json
import os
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
    if item.get("hires_streamable") or (item.get("hires") and bits >= 24):
        return "hires"
    if item.get("streamable") is False and not item.get("previewable"):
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


def cover_path(url, size):
    """Our proxy's path of a Qobuz image: /api/qobuz/cover/<file name without extension>?s=<size> (the proxy rebuilds
    the URL; a Qobuz cover is https://static.qobuz.com/images/covers/<xx>/<yy>/<id>_<size>.jpg)."""
    m = re.match(r"^https://static\.qobuz\.com/images/covers/[0-9a-z]{2}/[0-9a-z]{2}/([0-9A-Za-z]+)_[0-9]+\.jpg$", url or "")
    return "/api/qobuz/cover/%s?s=%d" % (m.group(1), size) if m else None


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


def track_json(t):
    ar = t.get("performer") or {}
    al = t.get("album") or {}
    ar = ar or al.get("artist") or {}
    title = t.get("title") or ""
    if t.get("version") and t["version"].casefold() not in title.casefold():
        title += " (%s)" % t["version"]
    return {"id": t.get("id"), "title": title, "artist": ar.get("name") or "", "artistId": ar.get("id"),
            "album": al.get("title") or "", "albumId": str(al["id"]) if al.get("id") is not None else None,
            "duration": t.get("duration"), "quality": quality_of(t), "explicit": bool(t.get("parental_warning")),
            "available": bool(t.get("streamable", True)) or bool(t.get("previewable")),
            "preview": bool(t.get("previewable")) and not t.get("streamable", True),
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
    return {"id": ar.get("id"), "name": ar.get("name") or "", "picture": cover_path(image_of(ar), 320)}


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
    def __init__(self, path, write_private, read_json):
        self.path, self._write, self._read = path, write_private, read_json
        self.lock = threading.Lock()
        self.data = None

    def load(self):
        with self.lock:
            if self.data is None:
                d = self._read(self.path) or {}
                self.data = d if isinstance(d, dict) else {}
            return dict(self.data)

    def save(self, token, app_id, secret=None, user=None):
        if not (isinstance(token, str) and 8 <= len(token) <= 400 and re.match(r"^[\x21-\x7e]+$", token)):
            raise QobuzError("qobuz_bad_token", 400)
        if not (isinstance(app_id, str) and re.match(r"^[0-9]{6,12}$", app_id)):
            raise QobuzError("qobuz_bad_app_id", 400)
        if secret is not None and not (isinstance(secret, str) and re.match(r"^[0-9a-f]{32}$", secret)):
            raise QobuzError("qobuz_bad_secret", 400)
        data = {"token": token, "app_id": app_id, "secret": secret, "user": user, "saved": int(time.time())}
        with self.lock:
            self._write(self.path, data)
            self.data = data

    def clear(self):
        with self.lock:
            self.data = {}
            try:
                os.remove(self.path)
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

    def get(self, method, params=None, signed=False, auth=True):
        s = self.session.load()
        if not s.get("app_id") or (auth and not s.get("token")):
            raise QobuzError("qobuz_not_connected", 401)
        if self.paused_for():
            raise QobuzError("qobuz_paused", 503)
        params = {k: v for k, v in (params or {}).items() if v is not None}
        if signed:
            if not s.get("secret"):
                raise QobuzError("qobuz_no_secret", 400)
            ts = int(self.clock())
            params["request_ts"], params["request_sig"] = ts, request_sig(method, params, ts, s["secret"])
        url = API_BASE + method + "?" + urllib.parse.urlencode(params)
        headers = {"X-App-Id": s["app_id"], "Accept": "application/json", "User-Agent": "OPPO-USB-Music"}
        if auth and s.get("token"):
            headers["X-User-Auth-Token"] = s["token"]
        with self.lock:                                  # one request at a time, spaced
            wait = self.last + SPACING - self.clock()
            if wait > 0:
                self.sleep(wait)
            try:
                resp = self.opener(urllib.request.Request(url, headers=headers), 20)
                body = resp.read()
            except urllib.error.HTTPError as ex:
                self.last = self.clock()
                self.log("qobuz request refused:", method, ex.code)           # never the URL, the token or the answer
                if ex.code == 429:
                    self.paused_until = self.clock() + PAUSE_429
                    raise QobuzError("qobuz_paused", 503)
                if ex.code == 403:
                    self.paused_until = self.clock() + PAUSE_403
                    raise QobuzError("qobuz_paused", 503)
                if ex.code == 401:
                    raise QobuzError("qobuz_login_required", 401)
                if ex.code == 404:
                    raise QobuzError("not_found", 404)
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

    def favorites(self, kind="albums", offset=0, limit=100):
        if kind not in ("albums", "tracks", "artists"):
            raise ValueError("bad_kind")
        offset, limit = max(0, int(offset)), max(1, min(100, int(limit)))
        shape = {"albums": album_json, "tracks": track_json, "artists": artist_json}[kind]
        def build():
            raw = self.client.get("favorite/getUserFavorites", {"type": kind, "offset": offset, "limit": limit}, signed=True)
            node = raw.get(kind) or {}
            return {"items": [shape(x) for x in (node.get("items") or []) if isinstance(x, dict)], "total": node.get("total")}
        return self.cached("fav:%s:%d:%d" % (kind, offset, limit), self.FAV_TTL, build)

    def purchases(self, kind="albums", offset=0, limit=100):
        if kind not in ("albums", "tracks"):
            raise ValueError("bad_kind")
        offset, limit = max(0, int(offset)), max(1, min(100, int(limit)))
        shape = album_json if kind == "albums" else track_json
        def build():
            raw = self.client.get("purchase/getUserPurchases", {"type": kind, "offset": offset, "limit": limit}, signed=True)
            node = raw.get(kind) or {}
            return {"items": [shape(x) for x in (node.get("items") or []) if isinstance(x, dict)], "total": node.get("total")}
        return self.cached("buy:%s:%d:%d" % (kind, offset, limit), self.FAV_TTL, build)
