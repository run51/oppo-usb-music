"""Tidal's page endpoints read for the Tidal tab: the "For you" home feed (v2 home/feed/static), the editorial home (pages/home),
the Explore page (genres, moods, decades) and landing pages (genre, mood, decade, new, top, Hi-Res), with their "See all" pages.
What really answers was captured once with a shape probe (see CHANGELOG 1.0.38 / design note); nothing here guesses beyond it:
a request Tidal refuses, or a module it leaves empty, is simply left out; only the account's own errors (not connected, login
required, paused) are raised to the page. Every request goes through the account (one at a time, throttled); answers are kept
in memory TTL seconds (6 h), so a home view costs one request cold and none afterwards.

TidalHome(catalog): catalog gives account, cached(), cover(), remember_cover(), seen, mix_images, covers shapes."""
import hashlib
import re
import types
import urllib.parse

TTL = 6 * 3600
PATH_RE = re.compile(r"^pages/[A-Za-z0-9_\-]{1,80}$")
DATA_RE = re.compile(r"^pages/data/[0-9A-Za-z\-]{8,64}$")
MORE_RE = re.compile(r"^(pages/[A-Za-z0-9_\-/]{1,200}|home/pages/[A-Za-z0-9_\-]{1,80}/view-all)$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
MIX_RE = re.compile(r"^[0-9a-z]{1,64}$", re.I)

# Titles Tidal sends in English (locale en_US) -> French. Unknown titles (already localized, or new) are shown as received.
FR = {
    "shortcuts": "Raccourcis", "essentials to explore": "Essentials à découvrir", "recently played": "Joué récemment",
    "custom mixes": "Vos mixes", "your forgotten favorites": "Vos favoris oubliés", "your listening history": "Historique de lecture",
    "suggested new albums for you": "Nouveaux albums recommandés", "user playlists you’ll love": "Playlists d’utilisateurs pour vous",
    "user playlists you'll love": "Playlists d’utilisateurs pour vous", "albums you’ll enjoy": "Albums qui devraient vous plaire",
    "albums you'll enjoy": "Albums qui devraient vous plaire", "personal radio stations": "Radios personnelles",
    "radio stations for you": "Radios pour vous", "your favorite artists": "Vos artistes préférés",
    "popular playlists on tidal": "Playlists populaires sur TIDAL", "just updated": "Mises à jour récemment",
    "recommended new tracks": "Nouveaux titres recommandés", "uploads for you": "Uploads pour vous", "the hits": "Les hits",
    "new tracks": "Nouveaux titres", "new albums": "Nouveaux albums", "spotlighted uploads": "Uploads à l’honneur",
    "from our editors": "Choisis par nos éditeurs", "headphone classics": "Classiques au casque", "classic albums": "Albums classiques",
    "top tracks": "Titres les plus écoutés", "top albums": "Albums les plus écoutés", "new arrivals": "Dernières arrivées",
    "new releases for you": "Nouveautés pour vous", "playlists": "Playlists", "essentials playlists": "Playlists Essentials",
    "mood playlists": "Playlists par ambiance", "classics": "Classiques", "mixtape classics": "Mixtapes classiques",
    "produced by": "Produit par", "sampling": "Samples", "guest playlists": "Playlists invitées", "top artists": "Artistes populaires",
    "featured": "À la une", "genres": "Genres", "moods & activities": "Ambiances et activités", "decades": "Décennies",
}
SUBTITLE_FR = {"created by tidal": "Créé par TIDAL", "artist radio": "Radio de l’artiste", "track radio": "Radio du titre"}
MIX_ROLE = (("history", ("HISTORY",)), ("radio", ("TRACK_MIX", "ARTIST_MIX", "SONG_MIX", "VIDEO")), ("mixes", ("DAILY", "DISCOVERY", "WEEKLY", "NEW_ARRIVALS", "SPOTLIGHT")))


def localize(title, lang):
    if lang != "fr" or not title:
        return title or ""
    low = title.strip().lower()
    if low in FR:
        return FR[low]
    m = re.match(r"^(.+?) & more$", title.strip())
    return (m.group(1) + " et plus") if m else title


def s(x, n=300):
    return str(x)[:n] if x is not None else ""


class TidalHome:
    def __init__(self, catalog, log=lambda *a: None):
        self.c, self.log = catalog, log
        self.more_paths = {}           # token -> {"base", "path", "kind", "title", "data", "total"} for the "See all" pages
        self.locale_refused = False

    # ------------------------------------------------------------------ requests

    def get(self, base, path, params):
        """The JSON of one GET (RuntimeError of the account passes through; anything else the caller turns into 'nothing')."""
        sess = self.c.account.get()
        url = sess.config.api_v2_location if base == "v2" else sess.config.api_v1_location
        r = sess.request.request("GET", path, params=params, base_url=url)
        return r.json()

    def safe(self, base, path, params, what):
        try:
            return self.get(base, path, params)
        except RuntimeError:
            raise
        except Exception as ex:
            if type(ex).__name__ not in ("ObjectNotFound", "MetadataNotAvailable"):
                self.log("Tidal: %s unavailable (%s)" % (what, type(ex).__name__))
            return None

    # ------------------------------------------------------------------ items

    def cover(self, image, size=320):
        return self.c.cover(image, size) if image and UUID_RE.match(str(image)) else None

    @staticmethod
    def tags(d):
        meta = d.get("mediaMetadata")
        t = list(meta.get("tags") or []) if isinstance(meta, dict) else []
        modes = d.get("audioModes") if isinstance(d.get("audioModes"), list) else []
        return t, modes

    def quality(self, d):
        t, _ = self.tags(d)
        if "HIRES_LOSSLESS" in t:
            return "hires"
        if "LOSSLESS" in t or d.get("audioQuality") in ("LOSSLESS", "HI_RES_LOSSLESS", "HI_RES"):
            return "lossless"
        return "high"

    def atmos(self, d):
        t, modes = self.tags(d)
        return "DOLBY_ATMOS" in t or "DOLBY_ATMOS" in modes

    @staticmethod
    def artists_of(d):
        out = [a for a in (d.get("artists") or []) if isinstance(a, dict) and a.get("name")]
        if not out and isinstance(d.get("artist"), dict) and d["artist"].get("name"):
            out = [d["artist"]]
        return out

    def album(self, d):
        if not isinstance(d, dict) or d.get("id") is None or not d.get("title"):
            return None
        ars = self.artists_of(d)
        title = d["title"]
        version = d.get("version")
        if version and version.casefold() not in title.casefold():
            title += " (%s)" % version
        date = s(d.get("releaseDate") or d.get("streamStartDate"))[:10] or None
        self.c.remember_cover(d["id"], d.get("cover"))
        return {"k": "album", "id": d["id"], "title": title, "artist": ars[0]["name"] if ars else "", "artistId": ars[0].get("id") if ars else None,
                "year": int(date[:4]) if date and date[:4].isdigit() else None, "date": date, "tracks": d.get("numberOfTracks"), "duration": d.get("duration"),
                "quality": self.quality(d), "atmos": self.atmos(d), "cover": self.cover(d.get("cover")), "explicit": bool(d.get("explicit")), "type": d.get("type") or "ALBUM"}

    def track(self, d):
        if not isinstance(d, dict) or d.get("id") is None or not d.get("title"):
            return None
        ars, al = self.artists_of(d), d.get("album") if isinstance(d.get("album"), dict) else {}
        if al.get("id") is not None:
            self.c.remember_cover(al["id"], al.get("cover"))
        title = d["title"] + (" (%s)" % d["version"] if d.get("version") and d["version"].casefold() not in d["title"].casefold() else "")
        out = {"k": "track", "id": d["id"], "title": title, "artist": ars[0]["name"] if ars else "", "artistId": ars[0].get("id") if ars else None,
               "album": al.get("title") or "", "albumId": al.get("id"), "duration": d.get("duration"), "quality": self.quality(d), "explicit": bool(d.get("explicit")),
               "available": d.get("streamReady") is not False and d.get("allowStreaming") is not False, "cover": self.cover(al.get("cover"), 160)}
        if len(self.c.seen) > 5000:
            self.c.seen.clear()
        self.c.seen[str(d["id"])] = {k: v for k, v in out.items() if k != "k"}
        return out

    def artist(self, d):
        if not isinstance(d, dict) or d.get("id") is None or not d.get("name"):
            return None
        default = getattr(getattr(self.c.account.module, "artist", None), "DEFAULT_ARTIST_IMG", None)
        pic = d.get("picture") if d.get("picture") != default else None
        return {"k": "artist", "id": d["id"], "name": d["name"], "picture": self.cover(pic)}

    def playlist(self, d):
        if not isinstance(d, dict) or not UUID_RE.match(s(d.get("uuid"))):
            return None
        creator = d.get("creator")
        name = creator.get("name") if isinstance(creator, dict) else None
        if d.get("type") == "EDITORIAL" or not name or name == "user":
            name = "TIDAL" if d.get("type") == "EDITORIAL" else None
        cover = self.cover(d.get("squareImage")) or (self.c.cover(d["image"], "480x320") if self.cover(d.get("image")) else None)
        return {"k": "playlist", "id": d["uuid"], "title": d.get("title") or "", "tracks": d.get("numberOfTracks"), "duration": d.get("duration"),
                "cover": cover, "creator": name, "description": s(d.get("description"), 200)}

    @staticmethod
    def image_urls(d):
        """{small, medium, large} of a mix's images: v1 dict SMALL/MEDIUM/LARGE{url}, or a list of {size|width, url}."""
        raw = d.get("images") or d.get("mixImages")
        urls = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(v, dict) and isinstance(v.get("url"), str):
                    urls[k.upper()] = v["url"]
        elif isinstance(raw, list):
            sized = sorted((x for x in raw if isinstance(x, dict) and isinstance(x.get("url"), str)), key=lambda x: int(x.get("width") or 0))
            for x in sized:
                key = str(x.get("size") or "").upper()
                if key:
                    urls[key] = x["url"]
            if not urls and sized:
                for key, x in zip(("SMALL", "MEDIUM", "LARGE"), [sized[0], sized[len(sized) // 2], sized[-1]]):
                    urls[key] = x["url"]
        if not urls:
            return None
        pick = lambda *k: next((urls[x] for x in k if x in urls), None)
        small, medium, large = pick("SMALL", "MEDIUM", "LARGE"), pick("MEDIUM", "LARGE", "SMALL"), pick("LARGE", "MEDIUM", "SMALL")
        return types.SimpleNamespace(small=small, medium=medium, large=large)

    def mix(self, d, lang="en"):
        mid = s(d.get("id") or d.get("mixId"))
        if not isinstance(d, dict) or not MIX_RE.match(mid):
            return None
        title = (d.get("titleTextInfo") or {}).get("text") if isinstance(d.get("titleTextInfo"), dict) else None
        sub = (d.get("subtitleTextInfo") or {}).get("text") if isinstance(d.get("subtitleTextInfo"), dict) else None
        title, sub = title or d.get("title") or "", sub or d.get("subTitle") or ""
        if not title:
            return None
        if lang == "fr":
            sub = SUBTITLE_FR.get(sub.strip().lower(), sub)
        desc = d.get("description")
        text = desc.get("text") if isinstance(desc, dict) else (desc if isinstance(desc, str) and desc != "null" else "")
        images = self.image_urls(d)
        cover = None
        if images and images.small:
            self.c.mix_images[mid] = images
            cover = "/api/tidal/cover/m%s?s=320&v=%s" % (mid, hashlib.md5(images.small.encode()).hexdigest()[:8])
        kind = s(d.get("type") if d.get("type") and "_MIX" in s(d.get("type")) else d.get("mixType"))
        return {"k": "mix", "id": mid, "title": title, "sub": sub, "text": s(text, 200), "cover": cover, "mixType": kind, "date": s(d.get("mixDate")) or None}

    @staticmethod
    def link(d):
        path = d.get("apiPath") if isinstance(d, dict) else None
        if not isinstance(path, str) or not PATH_RE.match(path) or not d.get("title"):
            return None
        return {"k": "link", "title": d["title"], "path": path, "icon": s(d.get("icon"), 40) or None}

    def classify(self, d):
        """Kind of a bare item from its keys (when the module type does not say)."""
        if "apiPath" in d:
            return "link"
        if "mixType" in d or "titleTextInfo" in d or "_MIX" in s(d.get("type")):
            return "mix"
        if "uuid" in d:
            return "playlist"
        if "trackNumber" in d or isinstance(d.get("album"), dict):
            return "track"
        if "artistTypes" in d or ("picture" in d and "name" in d and "cover" not in d):
            return "artist"
        if "numberOfTracks" in d and ("cover" in d or "artists" in d):
            return "album"
        return None

    def item(self, raw, module_kind, lang):
        """One item of a module -> card JSON (with "k"), or None for what is not shown (videos, deep links, unknown)."""
        if not isinstance(raw, dict):
            return None
        data, kind = raw, module_kind
        if isinstance(raw.get("data"), dict) and isinstance(raw.get("type"), str):         # v2 feed wrapper
            data, wrapped = raw["data"], raw["type"].upper()
            kind = {"ALBUM": "album", "ARTIST": "artist", "PLAYLIST": "playlist", "TRACK": "track", "MIX": "mix"}.get(wrapped)
            if kind is None and wrapped in ("DEEP_LINK", "VIDEO", "PAGE", "URL"):
                return None
        elif isinstance(raw.get("item"), dict) and "type" in raw:                         # {type, item}
            data, kind = raw["item"], raw["type"].lower()
        kind = kind or self.classify(data)
        if kind == "video":
            return None
        fn = {"album": self.album, "artist": self.artist, "playlist": self.playlist, "track": self.track, "link": self.link}.get(kind)
        if kind == "mix":
            return self.mix(data, lang)
        return fn(data) if fn else None

    # ------------------------------------------------------------------ modules

    MODULE_KIND = {"ALBUM_LIST": "album", "TRACK_LIST": "track", "ARTIST_LIST": "artist", "PLAYLIST_LIST": "playlist", "MIX_LIST": "mix",
                   "PAGE_LINKS": "link", "PAGE_LINKS_CLOUD": "link", "VIDEO_LIST": "video"}

    @staticmethod
    def modules(body):
        """Every module of a page answer: v1 rows[].modules[], or v2 items[] (type + items)."""
        if not isinstance(body, dict):
            return []
        if isinstance(body.get("rows"), list):
            return [m for row in body["rows"] if isinstance(row, dict) for m in (row.get("modules") or []) if isinstance(m, dict)]
        if isinstance(body.get("items"), list):
            return [m for m in body["items"] if isinstance(m, dict) and "type" in m]
        return []

    def more_token(self, base, path, title, kind):
        if not path or not MORE_RE.match(path):
            return None
        tok = "m" + hashlib.md5((base + path).encode()).hexdigest()[:12]
        if len(self.more_paths) > 600:
            self.more_paths.clear()
        self.more_paths.setdefault(tok, {"base": base, "path": path, "kind": kind, "title": title, "data": None, "total": None})
        return tok

    def shelf(self, mod, idx, lang, base, cap=30):
        """One module -> {key, title, kind, role, items, more, sub}, or None (empty, videos only)."""
        mtype = s(mod.get("type"))
        raw_items = None
        paged = mod.get("pagedList") if isinstance(mod.get("pagedList"), dict) else {}
        for src in (paged.get("items"), mod.get("items"), mod.get("highlights")):
            if isinstance(src, list):
                raw_items = src
                break
        if not raw_items:
            return None
        module_kind = self.MODULE_KIND.get(mtype)
        if module_kind == "video":
            return None
        items = [x for x in (self.item(r, module_kind, lang) for r in raw_items) if x]
        if not items:
            return None
        kinds = {x["k"] for x in items}
        kind = {"album": "albums", "artist": "artists", "playlist": "playlists", "track": "tracks", "mix": "mixes", "link": "links"}[next(iter(kinds))] if len(kinds) == 1 else "mixed"
        role = ""
        if kind == "mixes":
            types = " ".join(x.get("mixType") or "" for x in items)
            role = next((r for r, keys in MIX_ROLE if any(k in types for k in keys)), "mixes")
        elif mtype == "SHORTCUT_LIST":
            kind, role = "shortcuts", "shortcuts"
        elif kind == "mixed" and "mix" in kinds and len(kinds) >= 3:
            role = "recent"
        elif kind == "links":
            role = "links"
        title = s(mod.get("title"), 120) or ""
        title_fr = localize(title, lang)
        more = mod.get("showMore") or mod.get("viewAll")
        tok = None
        if isinstance(more, dict) and more.get("apiPath"):
            tok = self.more_token("v1", more["apiPath"], title_fr, kind)
        elif isinstance(more, str):
            tok = self.more_token("v2", more, title_fr, kind)
        total = paged.get("totalNumberOfItems")
        out = {"key": s(mod.get("moduleId") or mod.get("id") or ("m%d" % idx), 60), "title": title_fr, "kind": kind, "role": role,
               "items": items[:cap], "more": tok if tok and (total is None or total > len(items[:cap])) else None,
               "sub": localize(s(mod.get("subtitle")), lang) if mod.get("subtitle") else "", "total": total}
        if kind == "shortcuts":
            out["items"] = items[:8]
        return out

    def shelves_of(self, body, lang, base, skip_roles=()):
        out, seen_titles = [], set()
        for i, mod in enumerate(self.modules(body)):
            sh = self.shelf(mod, i, lang, base)
            if not sh:
                continue
            key = (sh["title"], sh["kind"], sh["items"][0].get("id") or sh["items"][0].get("path"))
            if key in seen_titles:
                continue
            seen_titles.add(key)
            out.append(sh)
        return out

    # ------------------------------------------------------------------ the views

    def locale(self, lang):
        return "fr_FR" if lang == "fr" and not self.locale_refused else "en_US"

    def foryou(self, lang):
        """The For you feed: shelves of v2 home/feed/static. One request (a second one, in English, when Tidal refuses the French locale)."""
        def build():
            params = {"deviceType": "BROWSER", "locale": self.locale(lang), "platform": "WEB"}
            body = None
            try:
                body = self.get("v2", "home/feed/static", params)
            except RuntimeError:
                raise
            except Exception as ex:
                if params["locale"] != "en_US" and getattr(getattr(ex, "response", None), "status_code", 0) == 400:
                    self.locale_refused = True
                    params["locale"] = "en_US"
                    body = self.safe("v2", "home/feed/static", params, "home feed")
                elif type(ex).__name__ not in ("ObjectNotFound", "MetadataNotAvailable"):
                    self.log("Tidal: home feed unavailable (%s)" % type(ex).__name__)
            return {"shelves": self.shelves_of(body, lang, "v2") if body else [], "locale": params["locale"], "pills": self.pills(body)}
        return self.c.cached("th:foryou:" + lang, TTL, build)

    @staticmethod
    def pills(body):
        vibes = (((body or {}).get("header") or {}).get("vibes") or {}).get("items") if isinstance(body, dict) else None
        return [{"name": s(v.get("name"), 40), "type": s(v.get("type"), 20)} for v in (vibes or []) if isinstance(v, dict) and v.get("name")]

    def picks(self, lang):
        """Team selection: the editorial home (pages/home), one request."""
        def build():
            body = self.safe("v1", "pages/home", {"deviceType": "BROWSER"}, "editorial home")
            return {"shelves": self.shelves_of(body, lang, "v1") if body else []}
        return self.c.cached("th:picks:" + lang, TTL, build)

    def shelves(self, view, lang):
        if view not in ("foryou", "picks"):
            raise ValueError("bad_request")
        return self.foryou(lang) if view == "foryou" else self.picks(lang)

    def recent(self, lang):
        """Recent activity: the "Recently played" shelf of the For you feed (none when the feed has no such shelf)."""
        sh = next((x for x in self.foryou(lang)["shelves"] if x["role"] == "recent"), None)
        return {"shelf": sh}

    def explore(self, lang):
        """Search home: genres, moods, decades and the browse tiles, from pages/explore (one request)."""
        def build():
            body = self.safe("v1", "pages/explore", {"deviceType": "BROWSER"}, "explore page")
            out = {"genres": [], "moods": [], "decades": [], "tiles": [], "more": {}}
            names = ("genres", "moods", "decades")
            order = []
            for mod in self.modules(body):
                if self.MODULE_KIND.get(s(mod.get("type"))) != "link":
                    continue
                links = [x for x in (self.link(i) for i in ((mod.get("pagedList") or {}).get("items") or [])) if x]
                if not links:
                    continue
                more = mod.get("showMore") if isinstance(mod.get("showMore"), dict) else {}
                path = more.get("apiPath") if PATH_RE.match(s(more.get("apiPath"))) else None
                title = s(mod.get("title")).lower()
                kind = "genres" if "genre" in title else "moods" if "mood" in title else "decades" if "decade" in title else None
                if kind and not out[kind]:
                    out[kind] = links
                    if path:
                        out["more"][kind] = path
                elif not kind and not title:
                    out["tiles"] += links
            tiles = {t["path"]: t for t in out["tiles"]}
            for path, key in (("pages/explore_new_music", "new"), ("pages/explore_top_music", "top"), ("pages/hires", "hires")):
                tiles.setdefault(path, {"k": "link", "title": key, "path": path, "icon": None})
            out["tiles"] = [dict(t, key=("new" if t["path"] == "pages/explore_new_music" else "top" if t["path"] == "pages/explore_top_music" else
                                         "hires" if t["path"] == "pages/hires" else "atmos" if "atmos" in (t["path"] + t["title"]).lower() else "")) for t in tiles.values()]
            return out
        return self.c.cached("th:explore:" + lang, TTL, build)

    def page(self, path, lang):
        """A landing page (genre, mood, decade, new, top, Hi-Res, a list of links): its shelves; 'title' = the page's own title."""
        if not PATH_RE.match(path or ""):
            raise ValueError("bad_id")

        def build():
            body = self.safe("v1", path, {"deviceType": "DESKTOP"}, "page " + path)
            return {"path": path, "title": localize(s((body or {}).get("title"), 80), lang) if isinstance(body, dict) else "",
                    "shelves": self.shelves_of(body, lang, "v1") if body else []}
        return self.c.cached("th:page:%s:%s" % (path, lang), TTL, build)

    def more(self, token, offset, limit, lang):
        """One page of a "See all": {items, total, title, kind}. The first request reads the shelf's own page (single-module-page /
        view-all) and keeps its items; later pages are slices of them, then (when the module has a dataApiPath) its next pages."""
        info = self.more_paths.get(token)
        if not info:
            raise ValueError("bad_id")
        offset, limit = max(0, offset), max(1, min(50, limit))

        def build():
            if info.get("items") is None:
                body = self.safe(info["base"], info["path"], {"deviceType": "DESKTOP"} if info["base"] == "v1" else
                                 {"deviceType": "BROWSER", "locale": self.locale(lang), "platform": "WEB"}, "see-all page")
                mods = [m for m in self.modules(body) if (m.get("pagedList") or {}).get("items") or m.get("items")]
                sh = self.shelf(mods[0], 0, lang, info["base"], cap=300) if mods else None
                paged = mods[0].get("pagedList") if mods and isinstance(mods[0].get("pagedList"), dict) else {}
                data = s(paged.get("dataApiPath")).split("?")[0]
                info.update(items=sh["items"] if sh else [], kind=sh["kind"] if sh else info["kind"], data=data if DATA_RE.match(data) else None,
                            total=paged.get("totalNumberOfItems") or (len(sh["items"]) if sh else 0), more_failed=False)
            items = info["items"]
            if offset >= len(items) and info["data"] and not info["more_failed"] and (info["total"] or 0) > offset:
                body = self.safe("v1", info["data"], {"deviceType": "DESKTOP", "offset": offset, "limit": limit}, "see-all page")
                raw = (body or {}).get("items") if isinstance(body, dict) else None
                kind = {"albums": "album", "artists": "artist", "playlists": "playlist", "tracks": "track", "mixes": "mix"}.get(info["kind"])
                got = [x for x in (self.item(r, kind, lang) for r in (raw or [])) if x]
                if not got:
                    info["more_failed"] = True
                have = {(x["k"], x.get("id")) for x in items}
                items += [x for x in got if (x["k"], x.get("id")) not in have]
            page = items[offset:offset + limit]
            total = max(info["total"] or 0, len(items)) if not info["more_failed"] else len(items)
            return {"items": page, "total": total, "title": info["title"], "kind": info["kind"]}
        # a page that came back empty from a failure is not kept long
        return self.c.cached("th:more:%s:%d:%d:%s" % (token, offset, limit, lang), TTL, build)
