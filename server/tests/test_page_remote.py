"""Remote mode page: the heart on an album (sent through the app's bridge, optimistic, the choices the app has not delivered
laid over the server's list), the Folders and Playlists sections, in a headless browser with a stub of the app's bridge.
Skipped without a headless Chromium (CHROME_FOR_TESTS, or Playwright's; CHROME_LIBS: a folder of shared libraries it needs).
Run: python3 -I server/tests/test_page_remote.py"""
import glob
import html as htmllib
import http.server
import json
import os
import re
import subprocess
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
INDEX = os.path.join(os.path.dirname(HERE), "index.html")
CHROME = os.environ.get("CHROME_FOR_TESTS") or next(iter(sorted(glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/chrome-linux/headless_shell")))), None)

A1, A2, A3 = "aaaaaaaaaaa1", "aaaaaaaaaaa2", "aaaaaaaaaaa3"


ART1 = "bbbbbbbbbbb1"


def album(i, artist, title, n=3):
    return {"id": i, "artist": artist, "artistId": ART1 if i == A1 else None, "title": title, "year": 2020, "tags": [], "format": "FLAC", "channels": 2, "layouts": ["2.0"],
            "added": 1, "genre": "", "hires": False, "dr": None, "composers": [], "cover": False, "inFolder": False, "count": 1, "n": n}


LIBRARY = {"artists": [{"id": ART1, "name": "Miles", "cover": None, "albums": [A1, A2], "photo": False}], "composers": [], "scannedAt": 1, "scanning": False, "queueStreams": True, "remote": True, "configured": False,
           "albums": [album(A1, "Miles", "Kind of Blue"), album(A2, "Miles", "Sketches"), album(A3, "Zed", "Loose")]}
def track(n, key, title, ok=True):
    return {"n": n, "key": key, "title": title, "duration": 200 + n, "remotePlayable": ok, "remoteMode": "orig", "source": {"format": "FLAC", "rate": 44100, "bits": 16, "channels": 2}}


def album_detail(i):
    base = dict(next(a for a in LIBRARY["albums"] if a["id"] == i), discs=[], tracks=[])
    if i == A3:             # a two-disc album (disc images)
        base["discs"] = [{"name": "Disc 1", "tracks": [track(1, "d0:1", "Disc one"), track(2, "d0:2", "Disc two")], "areas": []},
                         {"name": "Disc 2", "tracks": [track(1, "d1:1", "Other disc")], "areas": []}]
    else:
        base["tracks"] = [track(1, "f:1", "One"), track(2, "f:2", "Two", False)]
    return base


TRACKS = [[A1, -1, 1, "One", "", 201, 1], [A1, -1, 2, "Two", "", 202, 0], [A3, 0, 1, "Disc one", "", 201, 1]]
FOLDERS = {"folders": [{"dir": "", "album": A3}, {"dir": "Jazz/Miles/Kind of Blue", "album": A1}, {"dir": "Jazz/Miles/Sketches", "album": A2}]}

STUB = r"""
<script>
(function () {
  window.__dlset = { quality: 'cd', wifiOnly: true, smart: false }; window.__dlInfo = []; window.__dlActive = undefined;
  window.__pb = { auto: true, wifi: 'orig', mobile: 'balanced', levels: ['orig', 'hires96', 'cd', 'balanced', 'bandwidth'], network: 'wifi', ceiling: 'orig', using: 'orig', steps: 0, reason: '' };
  window.__later = []; window.__laterPending = {}; window.__homeLater = true; window.__fav = []; window.__pending = %PENDING%; window.__calls = []; window.__local = { state: 'idle' };
  window.__dl = { tracks: { 'aaaaaaaaaaa2': { 'f:1': 'smart' } }, albums: { 'aaaaaaaaaaa2': { origin: 'smart', n: 1, bytes: 1000 } } };
  window.__queue = { index: 0, repeat: 'off', qv: 1, items: [{ album: 'aaaaaaaaaaa1', key: 'f:1', title: 'One', artist: 'Miles', albumTitle: 'Kind of Blue', duration: 201 },
    { album: 'aaaaaaaaaaa1', key: 'f:2', title: 'Two', artist: 'Miles', albumTitle: 'Kind of Blue', duration: 202 }] };
  window.OppoMusic = {
    mode: function () { return location.search.indexOf('home') >= 0 ? 'local' : 'remote'; }, version: function () { return '1.0'; },
    remoteState: function () { return JSON.stringify({ paired: true, server: 'test:8099' }); },
    remoteHello: function () { setTimeout(function () { window.onRemoteHello && window.onRemoteHello(JSON.stringify({ ok: true, ms: 12, server: { name: 'Test server', version: '1.0.28-test' } })); }, 50); }, diagInfo: function () { return JSON.stringify({ mode: 'remote' }); },
    localState: function () { return JSON.stringify(window.__local); },
    localControl: function (c, a) { window.__calls.push(['localControl', c, a]); },
    playLocal: function (j) { window.__calls.push(['playLocal', JSON.parse(j)]); },
    %FAVAPI%
    %NEWAPI%
  };
})();
</script>
"""
NEW_API = """queueAdd: function (j, where) { window.__calls.push(['queueAdd', where, JSON.parse(j).items.map(function (x) { return x.key; })]); },
    queueEdit: function (op, a, b) { window.__calls.push(['queueEdit', op, a, b]); },
    localQueue: function () { return JSON.stringify(window.__queue); },
    download: function (a, k) { window.__calls.push(['download', a, k]); var d = window.__dl; d.tracks[a] = d.tracks[a] || {}; d.tracks[a][k || 'f:1'] = 'manual'; d.albums[a] = { origin: 'manual', n: 1, bytes: 1000 }; },
    downloadRemove: function (a, k) { window.__calls.push(['downloadRemove', a, k]); var d = window.__dl; if (k) delete d.tracks[a][k]; else delete d.tracks[a]; if (!d.tracks[a] || !Object.keys(d.tracks[a]).length) delete d.albums[a]; },
    downloadKeep: function (a) { window.__calls.push(['downloadKeep', a]); var d = window.__dl; Object.keys(d.tracks[a] || {}).forEach(function (k) { d.tracks[a][k] = 'manual'; }); if (d.albums[a]) d.albums[a].origin = 'manual'; },
    downloadState: function (a) { var d = window.__dl, base = { queue: [], used: 5e8, limit: 8e9, free: 2e10, quality: window.__dlset.quality, wifiOnly: window.__dlset.wifiOnly, smart: window.__dlset.smart, levels: ['orig', 'cd', 'balanced', 'bandwidth', 'hires96'], active: window.__dlActive };
      return JSON.stringify(Object.assign(base, a ? { tracks: d.tracks[a] || {} } : { albums: d.albums })); },
    setDownloadSettings: function (j) { var o = JSON.parse(j); window.__calls.push(['setDownloadSettings', o]); Object.assign(window.__dlset, o); return OppoMusic.downloadState(''); },
    downloadedAlbums: function () { return JSON.stringify(window.__dlInfo); },
    copyDiag: function () { window.__calls.push(['copyDiag']); },
    playbackSettings: function () { return JSON.stringify(window.__pb); },
    setPlayback: function (j) { var o = JSON.parse(j); window.__calls.push(['setPlayback', o]); Object.assign(window.__pb, o); return JSON.stringify(window.__pb); },
    openDownloads: function () { window.__calls.push(['openDownloads']); },
    appInfo: function () { return JSON.stringify({ name: '1.0.13-beta', code: 17 }); },
    downloadedMap: function () { var d = window.__dl, keys = {}; Object.keys(d.tracks).forEach(function (a) { keys[a] = Object.keys(d.tracks[a]); }); return JSON.stringify({ albums: d.albums, keys: keys }); },
    deviceId: function () { return 'dddddddddddddddd'; },"""
FAV_API = """favorite: function (a, on) { window.__fav.push([a, on]); return true; },
    favoritePending: function () { return JSON.stringify(window.__pending); },
    later: function (a, on) { window.__later.push([a, on]); window.__laterPending[a] = !!on; return true; },
    laterPending: function () { return JSON.stringify(window.__laterPending); },
    homeLater: function () { return window.__homeLater; },
    setHomeLater: function (on) { window.__homeLater = !!on; },"""

CHECKS = r"""
<script>
window.addEventListener('load', function () {
  var out = {}, q = function (s) { return document.querySelector(s); };
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function text(s) { var n = q(s); return n ? n.textContent.replace(/\s+/g, ' ').trim() : null; }
  function click(s) { var n = q(s); if (n) n.click(); return !!n; }
  (async function () {
    try {
      await wait(500);
      // heart on the album page
      location.hash = '#/album/aaaaaaaaaaa2'; await wait(500);
      out.favHidden = !!q('[data-fav-album]') && getComputedStyle(q('[data-fav-album]')).display === 'none';
      out.favPresent = !!q('[data-fav-album]');
      out.favBefore = q('[data-fav-album]') && q('[data-fav-album]').getAttribute('aria-pressed');
      click('[data-fav-album]'); await wait(200);
      out.favAfter = q('[data-fav-album]') && q('[data-fav-album]').getAttribute('aria-pressed');
      out.sent = window.__fav.slice();
      out.toast = text('#toast');
      // Listen later: the clock on the album page, the home row, the switch
      out.laterBtn = !!q('[data-later-album]');
      out.laterBefore = q('[data-later-album]') && q('[data-later-album]').getAttribute('aria-pressed');
      click('[data-later-album]'); await wait(200);
      out.laterAfter = q('[data-later-album]') && q('[data-later-album]').getAttribute('aria-pressed');
      out.laterSent = window.__later.slice();
      out.laterToast = text('#toast');
      location.hash = '#/home'; await wait(500);
      out.laterShelf = Array.prototype.map.call(document.querySelectorAll('.sec'), function (s) { return text('#' + (s.id || 'x')) || s.querySelector('h2').textContent + ':' + Array.prototype.map.call(s.querySelectorAll('.acard .t'), function (n) { return n.textContent; }).join('|'); })
        .filter(function (x) { return /^(Listen later|À écouter plus tard):/.test(x); });
      out.laterMark = document.querySelectorAll('.later-mark').length;
      window.__homeLater = false; location.hash = '#/library'; await wait(200); location.hash = '#/home'; await wait(400);
      out.laterShelfOff = document.querySelectorAll('.later-mark').length;
      window.__homeLater = true;
      // library: folders
      location.hash = '#/library'; await wait(400);
      out.tabs = Array.prototype.map.call(document.querySelectorAll('[role=tab]'), function (b) { return b.firstChild.textContent; });
      var tabs = document.querySelectorAll('[role=tab]');
      tabs[tabs.length - 3].click(); await wait(500);
      out.rootFolders = Array.prototype.map.call(document.querySelectorAll('[data-folder-open]'), function (b) { return b.getAttribute('data-folder-open'); });
      out.rootAlbums = Array.prototype.map.call(document.querySelectorAll('.acard .t'), function (n) { return n.textContent; });
      click('[data-folder-open="Jazz"]'); await wait(200);
      click('[data-folder-open="Jazz/Miles"]'); await wait(200);
      out.leafFolders = Array.prototype.map.call(document.querySelectorAll('[data-folder-open]'), function (b) { return b.getAttribute('data-folder-open'); });
      click('[data-folder-open="Jazz/Miles/Sketches"]'); await wait(200);
      out.leafAlbums = Array.prototype.map.call(document.querySelectorAll('.acard .t'), function (n) { return n.textContent; });
      out.crumbs = Array.prototype.map.call(document.querySelectorAll('[data-folder]'), function (b) { return b.textContent; });
      click('[data-folder=""]'); await wait(200);
      out.backToRoot = Array.prototype.map.call(document.querySelectorAll('[data-folder-open]'), function (b) { return b.getAttribute('data-folder-open'); });
      // playlists
      tabs = document.querySelectorAll('[role=tab]');
      tabs[tabs.length - 2].click(); await wait(400);
      out.playlists = text('main');
      out.playlistsEmpty = !!q('[data-playlists-empty]');

      // ---- milestone 7: menus, queue, downloads, now playing, lyrics, offline, wording
      var OLD = typeof OppoMusic.queueAdd !== 'function';
      m7: {
      function setLocal(o) { window.__local = o; window.onLocalState(JSON.stringify(o)); }
      function acts() { return Array.prototype.map.call(document.querySelectorAll('.sheet .sheet-it'), function (b) { return b.getAttribute('data-act'); }); }
      function labels() { return Array.prototype.map.call(document.querySelectorAll('.sheet .sheet-it'), function (b) { return b.textContent.replace(/\s+/g, ' ').trim(); }); }
      function item(act) { return q('.sheet .sheet-it[data-act="' + act + '"]'); }
      function calls(name) { return window.__calls.filter(function (c) { return c[0] === name; }); }
      function closeSheet() { var sc = q('.scrim'); if (sc) sc.click(); }
      var ACTIVE = { state: 'playing', item: { album: 'aaaaaaaaaaa1', key: 'f:1', title: 'One', artist: 'Miles', albumTitle: 'Kind of Blue', duration: 201, mode: 'orig',
        source: { format: 'FLAC', rate: 44100, bits: 16, channels: 2 } }, index: 0, count: 2, position: 10, duration: 201, buffering: false, error: null, session: true, repeat: 'off', qv: 1, signal: { format: 'FLAC', rate: 44100, bits: 16, channels: 2, delivered: 'orig' } };
      location.hash = '#/album/aaaaaaaaaaa1'; await wait(700);
      out.albumActions = Array.prototype.map.call(document.querySelectorAll('.actions > *'), function (n) { return n.getAttribute('aria-label') || n.className; });
      out.albumPlayLabel = text('.play-btn');
      out.rowMores = document.querySelectorAll('.trow .row-more').length;
      // the album's "..." menu
      click('.actions button[aria-haspopup="dialog"]'); await wait(200);
      out.albumMenu = acts(); out.albumMenuLabels = labels();
      if (OLD) { closeSheet(); break m7; }                 // an older app: only what it can do
      item('next').click(); await wait(300);
      out.queueNext = calls('queueAdd').slice();
      click('.actions button[aria-haspopup="dialog"]'); await wait(200);
      item('end').click(); await wait(300);
      out.queueEnd = calls('queueAdd').slice(1);
      out.queueToast = text('#toast');
      // a track row's menu: Download for a track
      var rows = document.querySelectorAll('.trow');
      rows[0].querySelector('.row-more').click(); await wait(200);
      out.trackMenu = acts();
      item('dl').click(); await wait(900);
      out.trackDownload = calls('download').slice();
      out.badge = Array.prototype.map.call(document.querySelectorAll('.trow'), function (r) { return r.getAttribute('data-dl'); });
      document.querySelectorAll('.trow')[0].querySelector('.row-more').click(); await wait(200);
      out.trackMenu2 = acts(); closeSheet(); await wait(100);
      // the album download button and its caption: a downloaded album is removed by a tap, a tap on an empty one downloads
      out.dlBtnBefore = q('[data-dl-album]').getAttribute('aria-pressed');
      out.dlCaptionBefore = text('[data-dl-cap]');
      click('[data-dl-album]'); await wait(900);
      out.dlRemoved = calls('downloadRemove').slice();
      out.dlBtnAfter = q('[data-dl-album]').getAttribute('aria-pressed');
      out.dlBadgesAfter = Array.prototype.map.call(document.querySelectorAll('.trow'), function (r) { return r.getAttribute('data-dl'); });
      click('[data-dl-album]'); await wait(900);
      out.dlAlbumCalls = calls('download').slice(1);
      out.dlBtnAgain = q('[data-dl-album]').getAttribute('aria-pressed');
      // a smart download: the badge is dimmed and the menu offers to keep it
      location.hash = '#/album/aaaaaaaaaaa2'; await wait(700);
      out.smartBadge = q('.trow') && q('.trow').getAttribute('data-dl');
      out.smartCaption = text('[data-dl-cap]');
      click('.actions button[aria-haspopup="dialog"]'); await wait(200);
      out.smartMenu = acts();
      item('dlkeep').click(); await wait(800);
      out.kept = calls('downloadKeep').slice();
      out.keptBadge = q('.trow') && q('.trow').getAttribute('data-dl');
      // the multi-disc album says just "Play"
      location.hash = '#/album/aaaaaaaaaaa3'; await wait(700);
      out.multiDiscPlay = text('.play-btn');
      // search results: a track this server cannot stream stays, greyed
      location.hash = '#/search'; await wait(300);
      var inp = q('#q'); inp.value = 'o'; inp.dispatchEvent(new Event('input', { bubbles: true })); await wait(500);
      out.searchRows = Array.prototype.map.call(document.querySelectorAll('.lrow'), function (r) { return [r.querySelector('.t1').textContent, r.classList.contains('na'), r.disabled]; });
      inp.value = 'on'; inp.dispatchEvent(new Event('input', { bubbles: true })); await wait(500);
      out.searchOne = Array.prototype.map.call(document.querySelectorAll('.lrow'), function (r) { return [r.querySelector('.t1').textContent, r.classList.contains('na'), r.disabled]; });
      inp.value = 'tw'; inp.dispatchEvent(new Event('input', { bubbles: true })); await wait(500);
      out.searchTwo = Array.prototype.map.call(document.querySelectorAll('.lrow'), function (r) { return [r.querySelector('.t1').textContent, r.classList.contains('na'), r.disabled]; });
      // wording: an album and an artist never looked up at home
      location.hash = '#/album/aaaaaaaaaaa1'; await wait(900);
      out.infoNote = q('main').textContent.indexOf((/^fr/.test(navigator.language) ? 'Pas encore recherché' : 'Not looked up yet')) >= 0;
      out.infoHome = /once at home|une fois à la maison/.test(q('main').textContent);
      out.infoRetry = Array.prototype.some.call(document.querySelectorAll('button'), function (b) { return /Retry|Réessayer/.test(b.textContent); });
      location.hash = '#/artist/bbbbbbbbbbb1'; await wait(900);
      out.artistNote = q('main').textContent.indexOf((/^fr/.test(navigator.language) ? 'Pas encore recherché' : 'Not looked up yet')) >= 0;
      out.artistHome = /once at home|une fois à la maison/.test(q('main').textContent);
      out.artistEdit = !!q('a[href^="#/artist-edit"]');
      // the home card: the phone's own player, then the toggle
      setLocal(ACTIVE);
      location.hash = '#/'; await wait(700);
      out.homeCard = text('[data-local-resume] .resume-title');
      out.homeCardSub = text('[data-local-resume] .resume-sub');
      out.homeBar = !!q('#resume-bar');
      click('[data-local-resume] .fab'); await wait(100);
      out.homeToggle = calls('localControl').slice();
      // now playing: heart, repeat, shuffle, queue, lyrics, the album's tracks
      location.hash = '#/now'; await wait(900);
      out.nowTools = Array.prototype.map.call(document.querySelectorAll('.np-tools .tool'), function (b) { return b.getAttribute('aria-label'); });
      out.nowPos = text('[data-np-pos]');
      out.nowList = Array.prototype.map.call(document.querySelectorAll('.np-list .trow'), function (r) { return [r.querySelector('.tt1').textContent, r.classList.contains('na')]; });
      click('.np-tools .tool[aria-pressed]'); await wait(200);
      out.nowHeart = window.__fav.slice();
      var tools = document.querySelectorAll('.np-tools .tool');
      var byLabel = function (re) { return Array.prototype.filter.call(tools, function (b) { return re.test(b.getAttribute('aria-label')); })[0]; };
      byLabel(/^(Repeat|Répéter)/).click(); await wait(100);
      byLabel(/^(Shuffle|Mélanger)/).click(); await wait(100);
      out.nowEdits = calls('queueEdit').slice();
      byLabel(/^(Queue|File d)/).click(); await wait(300);
      out.queueRows = Array.prototype.map.call(document.querySelectorAll('[data-rq-row]'), function (r) { return [r.querySelector('b').textContent, r.classList.contains('cur')]; });
      document.querySelectorAll('[data-rq-row]')[0].querySelectorAll('.rq-act')[1].click(); await wait(100);       // down
      document.querySelectorAll('[data-rq-row]')[1].querySelector('.rq-act').click(); await wait(100);              // up
      document.querySelectorAll('[data-rq-row]')[1].querySelectorAll('.rq-act')[2].click(); await wait(100);       // remove
      document.querySelectorAll('[data-rq-row]')[1].querySelector('.rq-go').click(); await wait(100);              // play it
      out.queueEdits = calls('queueEdit').slice(2);
      out.upDisabled = document.querySelectorAll('[data-rq-row]')[0].querySelector('.rq-act').disabled;
      byLabel(/^(Lyrics|Paroles)/).click(); await wait(600);
      out.lyricsNote = text('.lyrics');
      out.lyricsShown = !q('.lyrics').hidden && !q('.np-cover').hidden;          // the cover stays, the lyrics are under it
      out.lyricsUnder = q('.lyrics').classList.contains('under');
      byLabel(/^(More|Plus)|…|actions/i).click(); await wait(200);
      out.nowMenu = acts();
      closeSheet(); await wait(100);
      // a track in a multi-disc album: "Track 1/1 · Disc 2"
      setLocal(Object.assign({}, ACTIVE, { item: Object.assign({}, ACTIVE.item, { album: 'aaaaaaaaaaa3', key: 'd1:1', title: 'Other disc' }), qv: 2 })); await wait(700);
      out.discPos = text('[data-np-pos]');
      // settings: language, versions, downloads
      location.hash = '#/settings/general'; await wait(900);
      out.langButtons = Array.prototype.map.call(document.querySelectorAll('#s-language button'), function (b) { return b.textContent; });
      location.hash = '#/settings/phone'; await wait(300);
      out.appVersion = text('#s-ph-aver'); out.serverVersion = text('#s-ph-sver');
      out.dlSummary = text('#s-ph-dl-open .t2');
      out.setGroups = Array.prototype.map.call(document.querySelectorAll('#s-phone .sgroup > h3'), function (n) { return n.textContent; });
      out.setRows = Array.prototype.map.call(document.querySelectorAll('#s-ph-downloads .srow'), function (n) { return [n.id, text('#' + n.id + ' .t1'), (n.querySelector('.val') || {}).textContent || '', n.getAttribute('aria-checked')]; });
      out.homeRowBefore = q('#s-ph-later').getAttribute('aria-checked'); out.homeRowText = text('#s-ph-later .t1');
      click('#s-ph-later'); await wait(100);
      out.homeRowAfter = q('#s-ph-later').getAttribute('aria-checked'); out.homeStored = window.__homeLater; window.__homeLater = true;
      out.pairedRow = text('#s-ph-state .t1'); out.pairedHello = text('#s-ph-hello');
      out.addr = text('#s-ph-addr'); out.mode = text('#s-ph-mode');
      out.advClosed = !q('#s-ph-adv').open;
      click('#s-ph-dl-wifi'); await wait(100);
      out.wifiOnlyAfter = q('#s-ph-dl-wifi').getAttribute('aria-checked');
      click('#s-ph-dl-q'); await wait(150);
      out.dlSheet = Array.prototype.map.call(document.querySelectorAll('.pick-sheet .pick-it'), function (b) { return [b.getAttribute('data-pick'), b.getAttribute('aria-checked')]; });
      out.dlSheetTitle = text('.pick-sheet h3');
      click('.pick-sheet .pick-it[data-pick="balanced"]'); await wait(150);
      out.dlQuality = text('#s-ph-dl-q .val');
      out.smartRow = text('#s-ph-dl-smart .val') + ' | ' + text('#s-ph-dl-smart .t2');
      click('#s-ph-dl-smart'); await wait(100);
      out.openSmart = calls('openDownloads').length;
      click('#s-ph-dl-open'); await wait(100);
      out.openDl = calls('openDownloads').length;
      out.setCalls = calls('setDownloadSettings').slice();
      click('#s-ph-diag-copy'); out.copied = calls('copyDiag').length;

      // with no server: albums that are not on the phone are dimmed
      setLocal({ state: 'idle' });
      document.documentElement.classList.add('offline');
      location.hash = '#/library'; await wait(700);
      document.documentElement.classList.add('offline');
      var tab = Array.prototype.filter.call(document.querySelectorAll('[role=tab]'), function (b) { return /^(Albums)/.test(b.firstChild.textContent); })[0];
      if (tab) tab.click(); await wait(500);
      out.dimmed = Array.prototype.map.call(document.querySelectorAll('a.acard.dl-no'), function (n) { return n.getAttribute('href'); }).sort();
      out.notDimmed = Array.prototype.map.call(document.querySelectorAll('a.acard:not(.dl-no)'), function (n) { return n.getAttribute('href'); }).sort();
      out.longPressHost = document.querySelectorAll('a.acard[data-menu]').length;
      // ---- milestone 8: the downloaded albums are easy to find
      document.documentElement.classList.remove('offline');
      window.__dl.albums['aaaaaaaaaaa2'] = { origin: 'manual', n: 3, bytes: 1000 };               // A2 whole, A1 one track of three
      location.hash = '#/'; await wait(900);
      out.navTabs = Array.prototype.map.call(document.querySelectorAll('#tabbar .tab'), function (a) { return [a.getAttribute('data-nav'), a.textContent.trim()]; });
      out.sideNav = Array.prototype.map.call(document.querySelectorAll('#sidebar .side-link'), function (a) { return a.getAttribute('data-nav'); });
      out.homeDl = Array.prototype.map.call(document.querySelectorAll('[data-dl-home] .acard'), function (a) { return a.getAttribute('href'); }).sort();
      out.homeDlTitle = text('[data-dl-home] h2');
      var dlHome = q('[data-dl-home]'), dev = q('#home-dev');
      out.homeDlFirst = !!dlHome && (!dev || !!(dlHome.compareDocumentPosition(dev) & Node.DOCUMENT_POSITION_FOLLOWING));
      out.homeTiles = Array.prototype.map.call(document.querySelectorAll('[data-dl-home] .acard'), function (a) { var t = a.querySelector('.dl-tile'); return [a.getAttribute('href'), t && t.getAttribute('data-dl-tile'), t && t.title]; }).sort();
      location.hash = '#/downloaded'; await wait(700);
      out.dlPage = Array.prototype.map.call(document.querySelectorAll('main .acard'), function (a) { return a.getAttribute('href'); }).sort();
      out.dlPageCurrent = Array.prototype.map.call(document.querySelectorAll('#tabbar .tab[aria-current]'), function (a) { return a.getAttribute('data-nav'); });
      click('[data-dl-manage]'); await wait(100);
      out.dlManage = calls('openDownloads').length;
      // the library: tiles, filter
      location.hash = '#/library'; await wait(700);
      tab = Array.prototype.filter.call(document.querySelectorAll('[role=tab]'), function (b) { return /^(Albums)/.test(b.firstChild.textContent); })[0];
      if (tab) tab.click(); await wait(500);
      out.libTiles = Array.prototype.map.call(document.querySelectorAll('main .acard'), function (a) { var t = a.querySelector('.dl-tile'); return [a.getAttribute('href'), t ? t.getAttribute('data-dl-tile') : null]; }).sort();
      var chip = Array.prototype.filter.call(document.querySelectorAll('.fchip'), function (b) { return /Downloaded only|Téléchargés seulement/.test(b.textContent); })[0];
      out.hasChip = !!chip;
      if (chip) chip.click(); await wait(500);
      out.filtered = Array.prototype.map.call(document.querySelectorAll('main .acard'), function (a) { return a.getAttribute('href'); }).sort();
      // tracks tab: badge, filter
      var chip2 = Array.prototype.filter.call(document.querySelectorAll('.fchip'), function (b) { return /Downloaded only|Téléchargés seulement/.test(b.textContent); })[0];
      if (chip2) chip2.click(); await wait(400);
      tabs = document.querySelectorAll('[role=tab]');
      Array.prototype.filter.call(tabs, function (b) { return /^(Tracks|Pistes)/.test(b.firstChild.textContent); })[0].click(); await wait(600);
      out.trackRowsAll = Array.prototype.map.call(document.querySelectorAll('main .lrow'), function (r) { return [r.querySelector('.t1').textContent, r.getAttribute('data-dl')]; });
      click('[data-dl-filter]'); await wait(500);
      out.trackRowsDl = Array.prototype.map.call(document.querySelectorAll('main .lrow'), function (r) { return r.querySelector('.t1').textContent; });
      click('[data-dl-filter]'); await wait(300);
      // the signal path: every box has its label, the chain fits the screen
      setLocal(Object.assign({}, ACTIVE, { signal: { format: 'SACD', rate: 2822400, bits: 1, channels: 6, area: 'mch', delivered: 'opus', dBitrate: 96000, dRate: 48000, steps: ['dsd2pcm', 'downmix', 'resample', 'opus'], level: 'bandwidth' } }));
      location.hash = '#/now'; await wait(900);
      out.sigLabels = Array.prototype.map.call(document.querySelectorAll('#rp-path .step'), function (n) { return [n.querySelector('small').textContent, n.querySelector('b').textContent]; });
      var sp = q('#rp-path'); out.sigFits = sp.scrollWidth <= sp.clientWidth + 1 && sp.getBoundingClientRect().right <= window.innerWidth;
      out.sigArrowsPaired = Array.prototype.every.call(document.querySelectorAll('#rp-path .arr'), function (n) { return n.parentNode.classList.contains('pair') && !!n.nextSibling; });
      // a live station: no queue, seek, lyrics, heart; "Live"; the signal path; what failed
      var LIVE = { state: 'playing', item: { album: '', key: '', url: 'https://stream.example/gold', sid: 'flacstation', codec: 'flac', relay: true, title: 'Gold FLAC', artist: 'FLAC 16/48 · France', albumTitle: '', cover: '', mode: 'radio', duration: 0 },
        index: 0, count: 1, position: 0, duration: 0, buffering: false, error: null, session: true, repeat: 'off', qv: 5,
        signal: { format: 'FLAC', rate: 44100, bits: 16, channels: 2, delivered: 'flac', steps: ['flac'], dRate: 48000, dBits: 16, level: 'cd', cache: 'live' } };
      setLocal(LIVE); location.hash = '#/now'; await wait(900);
      function shown(sel) { var n = q(sel); return !!n && n.getBoundingClientRect().width > 0 && !n.hidden; }
      out.liveHidden = { prev: shown('[data-rnp=prev]'), next: shown('[data-rnp=next]'), seek: shown('[data-rnp=seek]'), toggle: shown('[data-ltoggle]') };
      out.liveTools = Array.prototype.map.call(document.querySelectorAll('.np-tools .tool'), function (b) { return [b.getAttribute('aria-label'), b.hidden || b.getBoundingClientRect().width === 0]; });
      out.livePos = text('[data-np-pos]');
      out.liveSig = Array.prototype.map.call(document.querySelectorAll('#rp-path .step'), function (n) { return [n.querySelector('small').textContent, n.querySelector('b').textContent]; });
      out.liveLyrics = shown('.lyrics');
      out.noTitle = [text('.np-title'), text('.np-sub'), text('#mini .m-title'), text('#mini .m-sub')];
      setLocal(Object.assign({}, LIVE, { onAir: 'Bill Evans - Waltz for Debby', qv: 5.5 })); await wait(500);
      out.onAir = [text('.np-title'), text('.np-sub'), text('#mini .m-title'), text('#mini .m-sub')];
      setLocal(LIVE); await wait(400);
      out.onAirGone = [text('.np-title'), text('.np-sub')];
      setLocal(Object.assign({}, LIVE, { error: 'station_format', state: 'paused', qv: 6 })); await wait(600);
      out.liveErr = text('.rp-note');
      setLocal(Object.assign({}, LIVE, { error: 'network', state: 'paused', qv: 7, signal: { format: 'MP3', delivered: 'direct' }, item: Object.assign({}, LIVE.item, { codec: 'mp3', relay: false }) })); await wait(600);
      out.liveNetErr = text('.rp-note');
      out.directSig = Array.prototype.map.call(document.querySelectorAll('#rp-path .step'), function (n) { return n.querySelector('small').textContent; });
      setLocal(Object.assign({}, ACTIVE, { qv: 8 })); await wait(600);
      out.afterLive = { prev: shown('[data-rnp=prev]'), seek: shown('[data-rnp=seek]') };
      // the server looks up lyrics, the album information and the biography; the page asks again while it runs
      await fetch('/__reset');                                                                  // the stub's counters: the first asks are "pending" again
      setLocal(Object.assign({}, ACTIVE, { item: Object.assign({}, ACTIVE.item, { key: 'f:2', title: 'Two' }), qv: 3 }));
      location.hash = '#/now'; await wait(700);
      var lb = Array.prototype.filter.call(document.querySelectorAll('.np-tools .tool'), function (b) { return /^(Lyrics|Paroles)/.test(b.getAttribute('aria-label')); })[0];
      if (!q('.lyrics') || q('.lyrics').hidden) lb.click();
      await wait(600);
      out.lyricsWhilePending = text('.lyrics');
      await wait(9000);
      out.lyricsAfterPoll = text('.lyrics');
      location.hash = '#/album/aaaaaaaaaaa2'; await wait(1000);
      out.infoWhilePending = text('main');
      await wait(5000);
      out.infoAfterPoll = text('main');
      location.hash = '#/artist/bbbbbbbbbbb1'; await wait(1000);
      out.bioWhilePending = text('main');
      await wait(5000);
      out.bioAfterPoll = text('main');
      }
    } catch (e) { out.error = String(e && e.stack || e); }
    var pre = document.createElement('pre'); pre.id = '__result'; pre.textContent = JSON.stringify(out); document.body.appendChild(pre);
  })();
});
</script>
"""

NARROW = r"""
<script>
window.addEventListener('load', function () {
  var out = {}, q = function (s) { return document.querySelector(s); };
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function text(s) { var n = q(s); return n ? n.textContent.replace(/\s+/g, ' ').trim() : null; }
  function hrefs() { return Array.prototype.map.call(document.querySelectorAll('main .acard'), function (a) { return a.getAttribute('href'); }).sort(); }
  function titles() { return Array.prototype.map.call(document.querySelectorAll('main .acard .t'), function (a) { return a.textContent; }).sort(); }
  function fits() { return document.documentElement.scrollWidth <= window.innerWidth; }
  (async function () {
    try {
      await wait(500);
      out.width = window.innerWidth;
      // the Downloaded tab: the title and the button never overlap on a narrow phone
      location.hash = '#/downloaded'; await wait(700);
      var h = q('.rc-head h1').getBoundingClientRect(), b = q('.rc-head .btn').getBoundingClientRect();
      out.noOverlap = h.bottom <= b.top + 1 || h.right <= b.left + 1;
      out.titleFits = q('.rc-head h1').scrollWidth <= q('.rc-head h1').clientWidth + 1;
      out.headFits = fits();
      out.first = hrefs();
      // a download that finishes shows up without leaving the tab (a single track makes the album appear)
      window.__dl.albums['aaaaaaaaaaa1'] = { origin: 'manual', n: 1, bytes: 5e6 }; window.__dl.tracks['aaaaaaaaaaa1'] = { 'f:1': 'manual' };
      await wait(3500);
      out.afterDownload = hrefs();
      // held by the app but unknown to the server's library: the app's own copy of its tags
      window.__dl.albums['cccccccccccc'] = { origin: 'manual', n: 2, bytes: 1000 }; window.__dl.tracks['cccccccccccc'] = { 'f:1': 'manual', 'f:2': 'manual' };
      window.__dlInfo = [{ id: 'cccccccccccc', artist: 'Phone Only', artistId: null, title: 'Only here', year: 2001, tags: [], format: 'FLAC', channels: 2, layouts: ['2.0'], added: 1, genre: '', hires: false, dr: null, composers: [], cover: false, n: 2, inFolder: true, count: 2 }];
      await wait(3500);
      out.withInfo = titles();
      // ... and with an app that cannot say: never "nothing downloaded" when something is held
      window.__dlInfo = []; window.__dl.albums = { dddddddddddd: { origin: 'manual', n: 2, bytes: 1000 } }; window.__dl.tracks = { dddddddddddd: { 'f:1': 'manual', 'f:2': 'manual' } };
      location.hash = '#/'; await wait(200); location.hash = '#/downloaded'; await wait(500);
      out.unlisted = text('[data-dl-none]');
      window.__dl.albums = {}; window.__dl.tracks = {};
      await wait(3500);
      out.none = text('[data-dl-none]');
      // the album page: the size at the download quality, then the progress, then done
      location.hash = '#/album/aaaaaaaaaaa3'; await wait(900);
      out.sizeLine = text('[data-dl-cap]');
      window.__dlActive = { album: 'aaaaaaaaaaa3', key: 'd0:1', title: 'Disc one', done: 1, total: 2, albumDone: 20971520, albumTotal: 52428800 };
      await wait(3000);
      out.progress = text('[data-dl-cap]');
      out.bar = q('[data-dl-cap] .bar i') && q('[data-dl-cap] .bar i').style.width;
      // home and settings fit
      window.__dlActive = undefined;
      location.hash = '#/'; await wait(800);
      out.homeFits = fits(); out.phoneCard = text('[data-phone-card]');
      var pc = q('[data-phone-card]').getBoundingClientRect(); out.cardInside = pc.left >= 0 && pc.right <= window.innerWidth;
      location.hash = '#/settings'; await wait(800);
      out.settingsFits = fits();
      location.hash = '#/settings/phone'; await wait(500);
      out.phoneFits = fits();
      var rows = Array.prototype.slice.call(document.querySelectorAll('#s-phone .srow'));
      out.rowsInside = rows.every(function (r) { var x = r.getBoundingClientRect(); return x.left >= 0 && x.right <= window.innerWidth; });
    } catch (e) { out.error = String(e && e.stack || e); }
    var pre = document.createElement('pre'); pre.id = '__result'; pre.textContent = JSON.stringify(out); document.body.appendChild(pre);
  })();
});
</script>
"""

HOME = r"""
<script>
window.addEventListener('load', function () {
  var out = {}, q = function (s) { return document.querySelector(s); };
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function text(s) { var n = q(s); return n ? n.textContent.replace(/\s+/g, ' ').trim() : null; }
  (async function () {
    try {
      // (the stub has no real server settings: the server's own part of the page fails after the block is drawn, so look at the block when it appears)
      new MutationObserver(function () {
        if (!q('#s-phone') || out.hasBlock) return;
        out.hasBlock = true;
        out.groups = Array.prototype.map.call(document.querySelectorAll('#s-phone .sgroup > h3'), function (n) { return n.textContent; });
        out.mode = text('#s-ph-mode');
        out.noLanguageInBlock = !q('#s-phone #s-language');
      }).observe(document.body, { childList: true, subtree: true });
      await wait(500);
      location.hash = '#/settings'; await wait(1200);
    } catch (e) { out.error = String(e && e.stack || e); }
    var pre = document.createElement('pre'); pre.id = '__result'; pre.textContent = JSON.stringify(out); document.body.appendChild(pre);
  })();
});
</script>
"""

STATE = {"later": [A1], "favs": [A1], "pending": {}, "bridge": True, "hits": {}, "checks": None, "query": ""}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        ctype = "application/json"
        if path in ("/", "/index.html"):
            with open(INDEX, encoding="utf-8") as f:
                page = f.read()
            stub = (STUB.replace("%PENDING%", json.dumps(STATE["pending"])).replace("%FAVAPI%", FAV_API if STATE["bridge"] else "")
                    .replace("%NEWAPI%", NEW_API if STATE["bridge"] else ""))
            page = page.replace("<head>", "<head>" + stub, 1).replace("</body>", (STATE["checks"] or CHECKS) + "</body>", 1)
            body, ctype = page.encode("utf-8"), "text/html; charset=utf-8"
        elif re.match(r"^/r/v1/size/[0-9a-f]{12}$", path):
            body = json.dumps({"album": path.rsplit("/", 1)[1], "level": "cd", "bytes": 52428800, "tracks": []}).encode()
        elif path == "/__reset":
            STATE["hits"] = {}
            body = b"{}"
        elif path == "/api/library":
            body = json.dumps(LIBRARY).encode()
        elif path == "/api/folders":
            body = json.dumps(FOLDERS).encode()
        elif path == "/api/playlists":
            body = json.dumps({"playlists": [], "soon": ["listen_later"]}).encode()
        elif path == "/api/favorites":
            body = json.dumps(STATE["favs"]).encode()
        elif path == "/api/later":
            body = json.dumps(STATE["later"]).encode()
        elif path == "/api/history":
            body = json.dumps(STATE.get("history", [])).encode()
        elif path == "/api/tracks":
            body = json.dumps({"tracks": TRACKS}).encode()
        elif re.match(r"^/api/album/[0-9a-f]{12}$", path):
            body = json.dumps(album_detail(path.rsplit("/", 1)[1])).encode()
        elif re.match(r"^/api/album/[0-9a-f]{12}/info$", path):
            if path.startswith("/api/album/" + A2):          # looked up by the server: pending, then known
                n = STATE["hits"][path] = STATE["hits"].get(path, 0) + 1
                body = json.dumps({"pending": True, "tagLabel": "", "tagged": False} if n == 1 else
                                  {"tagLabel": "", "tagged": True, "about": {"en": {"text": "About Sketches text", "source": "Wikipedia", "url": "https://example.org"}}}).encode()
            else:
                body = json.dumps({"tagLabel": "", "tagged": False, "notCached": True}).encode()
        elif re.match(r"^/api/artist/[0-9a-f]{12}$", path):
            n = STATE["hits"][path] = STATE["hits"].get(path, 0) + 1
            base = {"id": ART1, "name": "Miles", "albums": [A1, A2], "composed": [], "composer": False, "custom": False}
            body = json.dumps(dict(base, pending=True) if n <= 1 else dict(base, bio={"en": {"text": "Miles biography text", "source": "Wikipedia", "url": "https://example.org"}})).encode()
        elif path == "/api/lyrics":
            if "track=2" in self.path:                         # the second track: pending, then found
                n = STATE["hits"]["lyrics2"] = STATE["hits"].get("lyrics2", 0) + 1
                body = json.dumps({"found": False, "pending": True} if n == 1 else {"found": True, "plain": "la la la", "synced": None, "source": "LRCLIB"}).encode()
            else:
                body = json.dumps({"found": False, "notCached": True}).encode()
        else:
            body = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def run_page(httpd, lang, width=420, budget=90000):
    STATE["hits"] = {}
    profile = tempfile.mkdtemp(prefix="oum-chrome-")
    r = subprocess.run([CHROME, "--no-sandbox", "--disable-gpu", "--headless", "--user-data-dir=" + profile, "--lang=" + lang, "--accept-lang=" + lang,
                        "--user-agent=Mozilla/5.0 (Linux; Android 14) OppoMusicAndroid/1.0.9-test", "--window-size=%d,900" % width,
                        "--virtual-time-budget=%d" % budget, "--dump-dom", "http://127.0.0.1:%d/%s" % (httpd.server_address[1], STATE["query"])],
                       capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, **({"LD_LIBRARY_PATH": os.environ["CHROME_LIBS"]} if os.environ.get("CHROME_LIBS") else {})))
    m = re.search(r'<pre id="__result">(.*?)</pre>', r.stdout, re.S)
    if not m:
        raise AssertionError("the page did not finish: " + r.stdout[-600:] + r.stderr[-300:])
    return json.loads(htmllib.unescape(m.group(1)))


@unittest.skipUnless(CHROME and os.path.exists(CHROME), "no headless Chromium")
class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        STATE.update(favs=[A1, A2], pending={A2: False}, bridge=True)
        cls.en = run_page(cls.httpd, "en")
        cls.fr = run_page(cls.httpd, "fr")
        if os.environ.get("DUMP_PAGE"):
            print(json.dumps(cls.en, indent=1, ensure_ascii=False))
        STATE.update(pending={}, bridge=False)
        cls.old_app = run_page(cls.httpd, "en")

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_no_script_error(self):
        for r in (self.en, self.fr, self.old_app):
            self.assertNotIn("error", r)

    def test_heart_is_back_optimistic_and_sent_through_the_bridge(self):
        r = self.en
        self.assertTrue(r["favPresent"])
        self.assertFalse(r["favHidden"])
        self.assertEqual(r["favBefore"], "false")                     # the app's pending "off" is laid over the server's list
        self.assertEqual(r["favAfter"], "true")                       # optimistic: no wait for the server
        self.assertEqual(r["sent"], [[A2, True]])
        self.assertEqual(r["toast"], "Add to favourites")
        self.assertEqual(self.fr["toast"], "Ajouter aux favoris")

    def test_listen_later_clock_row_and_pending(self):
        r = self.en
        self.assertTrue(r["laterBtn"])
        self.assertEqual(r["laterBefore"], "false")
        self.assertEqual(r["laterAfter"], "true")
        self.assertEqual(r["laterSent"], [[A2, True]])
        self.assertEqual(r["laterToast"], "Added to Listen later")
        self.assertEqual(self.fr["laterToast"], "Ajouté à « À écouter plus tard »")
        self.assertEqual(r["laterShelf"], ["Listen later:Sketches|Kind of Blue"])         # the album just added (still pending in the app) comes first
        self.assertEqual(self.fr["laterShelf"], ["À écouter plus tard:Sketches|Kind of Blue"])
        self.assertEqual(r["laterMark"], 2)
        self.assertEqual(r["laterShelfOff"], 0)                      # the phone's switch hides the row
        self.assertFalse(self.old_app["laterBtn"])                   # an older app has no clock away from home

    def test_pending_choices_win_over_the_server_list(self):
        # A2 is a favourite on the server, but the app holds an undelivered "off" for it
        self.assertEqual(self.en["favBefore"], "false")

    def test_an_older_app_gets_no_heart(self):
        self.assertTrue(self.old_app["favPresent"])
        self.assertTrue(self.old_app["favHidden"])                    # (the button is in the page but not shown)
        self.assertEqual(self.old_app["sent"], [])

    def test_folders_section(self):
        r = self.en
        self.assertEqual(r["tabs"][-3:], ["Folders", "Playlists", "Smart lists"])
        self.assertEqual(self.fr["tabs"][-3:], ["Dossiers", "Listes de lecture", "Listes intelligentes"])
        self.assertEqual(r["rootFolders"], ["Jazz"])
        self.assertEqual(r["rootAlbums"], ["Loose"])                  # an album at the root of the music folder
        self.assertEqual(r["leafFolders"], ["Jazz/Miles/Kind of Blue", "Jazz/Miles/Sketches"])
        self.assertEqual(r["leafAlbums"], ["Sketches"])
        self.assertEqual(r["crumbs"], ["Library", "Jazz", "Miles", "Sketches"])
        self.assertEqual(r["backToRoot"], ["Jazz"])

    def test_playlists_section_is_a_placeholder(self):
        self.assertTrue(self.en["playlistsEmpty"])
        self.assertIn("No playlists yet.", self.en["playlists"])
        self.assertIn("Listen Later is coming later.", self.en["playlists"])
        self.assertIn("Aucune liste de lecture", self.fr["playlists"])
        self.assertIn("Écouter plus tard arrivera plus tard.", self.fr["playlists"])

    # ---- milestone 7: the phone's menus, queue, downloads, now playing, lyrics, offline, wording

    def test_album_menu_has_what_works_away_from_home(self):
        r = self.en
        self.assertEqual(r["albumActions"], ["play-btn", "Favourite", "Remove from Listen later", "Download", "More actions", "dl-cap"])
        self.assertEqual(r["albumMenu"], ["play", "next", "end", "fav", "later", "artist", "dl"])          # no "view the album" on its own page
        self.assertEqual(r["albumMenuLabels"][1:3], ["Play next", "Add to the queue"])
        for bad in ("radio", "aradio", "edit", "oppo", "pi", "tidal"):
            self.assertNotIn(bad, r["albumMenu"] + r["trackMenu"] + r["nowMenu"])                # nothing that needs home
        self.assertEqual(self.fr["albumMenuLabels"][1], "Lire ensuite")

    def test_play_next_and_add_go_to_the_phones_queue(self):
        r = self.en
        self.assertEqual(r["queueNext"], [["queueAdd", "next", ["f:1"]]])                          # only what this server can stream
        self.assertEqual(r["queueEnd"], [["queueAdd", "end", ["f:1"]]])
        self.assertEqual(r["queueToast"], "Added to the queue")

    def test_track_rows_have_a_menu_with_download(self):
        r = self.en
        self.assertEqual(r["rowMores"], 1)                                                         # the track that cannot play has none
        self.assertEqual(r["trackMenu"], ["play", "next", "end", "fav", "artist", "dl"])
        self.assertEqual(r["trackDownload"], [["download", A1, "f:1"]])
        self.assertEqual(r["badge"], ["manual", None])
        self.assertEqual(r["trackMenu2"][-1], "dldrop")                                           # now it can be removed

    def test_album_download_button_toggles_and_shows_badges(self):
        r = self.en
        self.assertEqual(r["dlBtnBefore"], "true")
        self.assertEqual(r["dlCaptionBefore"], "Downloaded · available offline · 1 KB")
        self.assertEqual(r["dlRemoved"], [["downloadRemove", A1, ""]])
        self.assertEqual(r["dlBtnAfter"], "false")
        self.assertEqual(r["dlBadgesAfter"], [None, None])
        self.assertEqual(r["dlAlbumCalls"], [["download", A1, ""]])
        self.assertEqual(r["dlBtnAgain"], "true")

    def test_smart_downloads_are_marked_and_can_be_kept(self):
        r = self.en
        self.assertEqual(r["smartBadge"], "smart")
        self.assertIn("Smart download", r["smartCaption"])
        self.assertEqual(r["smartMenu"][-2:], ["dldrop", "dlkeep"])
        self.assertEqual(r["kept"], [["downloadKeep", A2]])
        self.assertEqual(r["keptBadge"], "manual")

    def test_multi_disc_album_just_says_play(self):
        self.assertEqual(self.en["multiDiscPlay"], "Play")
        self.assertEqual(self.fr["multiDiscPlay"], "Lire")

    def test_unplayable_tracks_are_greyed_in_search(self):
        self.assertEqual(self.en["searchOne"], [["One", False, False], ["Disc one", False, False]])
        self.assertEqual(self.en["searchTwo"], [["Two", True, True]])

    def test_not_cached_wording_and_no_retry_or_edit_away_from_home(self):
        r = self.en
        for k in ("en", "fr"):
            x = getattr(self, k)
            self.assertFalse(x["infoNote"])                                  # the server looks it up: no "open it once at home"
            self.assertFalse(x["infoHome"])
            self.assertFalse(x["artistNote"])
            self.assertFalse(x["artistHome"])
        self.assertFalse(r["infoRetry"])
        self.assertFalse(r["artistEdit"])
        self.assertIn("No lyrics found", r["lyricsNote"])
        self.assertIn("Pas de paroles trouvées", self.fr["lyricsNote"])

    def test_home_card_follows_the_phones_player(self):
        r = self.en
        self.assertEqual(r["homeCard"], "One")
        self.assertEqual(r["homeCardSub"], "Miles — Kind of Blue")
        self.assertTrue(r["homeBar"])
        self.assertEqual(r["homeToggle"], [["localControl", "toggle", 0]])

    def test_now_playing_has_heart_menu_queue_shuffle_repeat_lyrics(self):
        r = self.en
        self.assertEqual(r["nowTools"], ["Favourite", "Shuffle what comes next", "Repeat: off", "Lyrics", "Queue", "More actions"])
        self.assertEqual(r["nowHeart"][-1], [A1, False])                                          # the heart toggles A1 (a favourite on the server)
        self.assertEqual(r["nowEdits"], [["queueEdit", "repeat", 1, 0], ["queueEdit", "shuffle", 0, 0]])
        self.assertEqual(r["nowMenu"], ["fav", "album", "artist", "dldrop"])           # no play / queue items on the playing track; it was downloaded above
        self.assertTrue(r["lyricsShown"])
        self.assertTrue(r["lyricsUnder"])
        self.assertEqual(self.fr["nowTools"][2], "Répéter : non")

    def test_now_playing_queue_view_edits_the_queue(self):
        r = self.en
        self.assertEqual(r["queueRows"], [["One", True], ["Two", False]])
        self.assertEqual(r["queueEdits"], [["queueEdit", "move", 0, 1], ["queueEdit", "move", 1, 0], ["queueEdit", "remove", 1, 0], ["queueEdit", "jump", 1, 0]])
        self.assertTrue(r["upDisabled"])                                                          # the first row cannot go up

    def test_now_playing_lists_the_album_and_says_which_track(self):
        r = self.en
        self.assertEqual(r["nowPos"], "Track 1/2")
        self.assertEqual(r["nowList"], [["One", False], ["Two", True]])
        self.assertEqual(r["discPos"], "Track 1/1 · Disc 2")

    def test_settings_have_language_versions_and_downloads(self):
        r = self.en
        self.assertEqual(r["langButtons"], ["Automatic", "Français", "English"])
        self.assertEqual(self.fr["langButtons"][0], "Automatique")
        self.assertEqual(r["appVersion"], "1.0.13-beta")
        self.assertEqual(r["serverVersion"], "1.0.28-test")
        self.assertIn("used of", r["dlSummary"])
        self.assertEqual(r["openDl"], 2)                                                # (the smart downloads row, then the storage row)
        self.assertEqual(r["openSmart"], 1)

    def test_settings_this_phone_cards(self):
        r = self.en
        self.assertEqual(r["setGroups"], ["Playback", "Downloads", "Home", "Remote access"])
        self.assertEqual(self.fr["setGroups"], ["Lecture", "Téléchargements", "Accueil", "Accès à distance"])
        self.assertEqual((r["homeRowBefore"], r["homeRowAfter"], r["homeStored"]), ("true", "false", False))
        self.assertEqual(r["homeRowText"], "Show “Listen later” on the home page")
        self.assertEqual(self.fr["homeRowText"], "Afficher « À écouter plus tard » sur l’accueil")
        self.assertEqual([x[:2] for x in r["setRows"]], [["s-ph-dl-wifi", "Download on Wi-Fi only"], ["s-ph-dl-q", "Download quality"], ["s-ph-dl-smart", "Smart downloads"], ["s-ph-dl-open", "Storage"]])
        self.assertEqual(r["setRows"][0][3], "true")                                    # Wi-Fi only is on by default
        self.assertEqual(r["setRows"][1][2], "CD quality")
        self.assertEqual(r["smartRow"], "Configure | Off · Keep a selection of albums up to date")
        self.assertEqual(r["pairedRow"], "Paired with Test server")                     # the name the server gave in its hello
        self.assertIn("Encrypted connection OK", r["pairedHello"])
        self.assertEqual(r["addr"], "test:8099")                                        # the address is under Advanced
        self.assertEqual(r["mode"], "Away from home (encrypted connection)")
        self.assertTrue(r["advClosed"])
        self.assertEqual(r["copied"], 1)

    def test_download_settings_are_saved_through_the_bridge(self):
        r = self.en
        self.assertEqual(r["wifiOnlyAfter"], "false")
        self.assertEqual(r["dlSheet"], [["orig", "false"], ["cd", "true"], ["balanced", "false"], ["bandwidth", "false"], ["hires96", "false"]])
        self.assertEqual(r["dlSheetTitle"], "Download quality")
        self.assertEqual(r["dlQuality"], "Balanced (Opus 320)")
        self.assertEqual(r["setCalls"], [["setDownloadSettings", {"wifiOnly": False}], ["setDownloadSettings", {"quality": "balanced"}]])
        self.assertEqual(self.fr["dlSheetTitle"], "Qualité des téléchargements")

    def test_offline_dims_albums_that_are_not_downloaded(self):
        r = self.en
        self.assertEqual(r["dimmed"], ["#/album/" + A3])
        self.assertEqual(r["notDimmed"], ["#/album/" + A1, "#/album/" + A2])
        self.assertEqual(r["longPressHost"], 3)                                                   # album tiles carry the menu

    def test_an_older_app_gets_no_queue_or_download_items(self):
        r = self.old_app
        self.assertEqual(r["albumMenu"], ["play", "artist"])
        self.assertNotIn("Download", r["albumActions"])

    def test_a_live_station_hides_the_queue_controls_and_says_what_failed(self):
        for r in (self.en, self.fr):
            self.assertEqual(r["liveHidden"], {"prev": False, "next": False, "seek": False, "toggle": True})
            self.assertFalse(r["liveLyrics"])
            self.assertEqual(len(r["liveSig"]), 3)                                             # FLAC -> the server's relay -> the phone
            self.assertEqual(r["liveSig"][1][1], "FLAC 16/48")
            self.assertEqual(len(r["directSig"]), 2)                                           # a direct station: source -> phone, no server box
            self.assertTrue(r["afterLive"]["prev"] and r["afterLive"]["seek"])                  # back to a track: the controls return
        self.assertEqual(self.en["livePos"], "Live")
        self.assertEqual(self.fr["livePos"], "En direct")
        self.assertEqual(self.en["liveErr"], "This station's format cannot be played by the phone.")
        self.assertEqual(self.fr["liveErr"], "Le format de cette station ne peut pas être lu par le téléphone.")
        self.assertNotEqual(self.en["liveNetErr"], self.en["liveErr"])                          # a network failure is worded apart
        visible = [lab for lab, hidden in self.en["liveTools"] if not hidden]
        self.assertEqual(visible, [])                                                           # no heart, shuffle, repeat, lyrics, queue, menu

    def test_a_station_shows_the_title_on_air_when_it_sends_one(self):
        for r in (self.en, self.fr):
            self.assertEqual(r["noTitle"][:2], ["Gold FLAC", "FLAC 16/48 · France"])               # no ICY title: exactly as before
            self.assertEqual(r["onAir"][:2], ["Bill Evans - Waltz for Debby", "Gold FLAC"])        # the title first, the station under it
            self.assertEqual(r["onAirGone"], ["Gold FLAC", "FLAC 16/48 · France"])
            if r["onAir"][2] is not None:                                                         # the mini player says the same
                self.assertEqual(r["onAir"][2:], ["Bill Evans - Waltz for Debby", "Gold FLAC"])

    def test_a_station_item_carries_its_codec_for_the_phones_choice(self):
        with open(INDEX, encoding="utf-8") as f:
            page = f.read()
        self.assertIn("sid: st.id || '', codec: st.codec || '', bitrate: st.bitrate || 0, relay: !!st.relay", page)

    def test_every_box_of_the_signal_path_has_a_label_and_the_chain_wraps(self):
        for r in (self.en, self.fr):
            self.assertTrue(all(lab.strip() for lab, _ in r["sigLabels"]), r["sigLabels"])
            self.assertEqual(len(r["sigLabels"]), 6)                                 # source, four steps, phone
            self.assertTrue(r["sigFits"])
            self.assertTrue(r["sigArrowsPaired"])
        self.assertEqual([lab for lab, _ in self.en["sigLabels"]], ["Source", "Server", "Processing", "Processing", "Delivered", "Phone"])
        self.assertEqual(self.en["sigLabels"][-2][0], "Delivered")
        self.assertEqual(self.fr["sigLabels"][-2][0], "Livré")
        self.assertEqual(self.en["sigLabels"][-2][1][:4], "Opus")

    def test_downloaded_is_in_the_navigation_and_on_the_home_page(self):
        for r in (self.en, self.fr):
            self.assertIn("downloaded", [n[0] for n in r["navTabs"]])
            self.assertIn("downloaded", r["sideNav"])
            self.assertEqual(r["homeDl"], ["#/album/" + A1, "#/album/" + A2])
            self.assertTrue(r["homeDlFirst"])                                        # before the rest of the home page
        self.assertEqual(self.en["homeDlTitle"], "Downloaded")
        self.assertEqual(self.fr["homeDlTitle"], "Téléchargés")
        self.assertEqual([n[1] for n in self.en["navTabs"] if n[0] == "downloaded"], ["Downloaded"])
        self.assertEqual([n[1] for n in self.fr["navTabs"] if n[0] == "downloaded"], ["Téléchargés"])

    def test_downloaded_page_lists_the_albums_and_manages_downloads(self):
        r = self.en
        self.assertEqual(r["dlPage"], ["#/album/" + A1, "#/album/" + A2])
        self.assertEqual(r["dlPageCurrent"], ["downloaded"])
        self.assertEqual(r["dlManage"], 3)                                           # (two calls earlier, from the settings rows)

    def test_full_and_partial_badges_on_album_tiles(self):
        r = self.en
        tiles = {t[0]: t[1] for t in r["libTiles"]}
        self.assertEqual(tiles["#/album/" + A2], "full")
        self.assertEqual(tiles["#/album/" + A1], "part")
        self.assertIsNone(tiles["#/album/" + A3])
        home = {t[0]: (t[1], t[2]) for t in r["homeTiles"]}
        self.assertEqual(home["#/album/" + A2], ("full", "Downloaded"))
        self.assertEqual(home["#/album/" + A1], ("part", "Partly downloaded (1 of 3 tracks)"))
        self.assertEqual({t[0]: t[1] for t in self.fr["libTiles"]}["#/album/" + A1], "part")

    def test_downloaded_only_filter_in_albums_and_tracks(self):
        r = self.en
        self.assertTrue(r["hasChip"])
        self.assertEqual(r["filtered"], ["#/album/" + A1, "#/album/" + A2])
        self.assertEqual(r["trackRowsAll"], [["Disc one", None], ["One", "manual"], ["Two", None]])          # sorted by title; the badge only on the downloaded one
        self.assertEqual(r["trackRowsDl"], ["One"])

    def test_the_page_asks_again_while_the_server_looks_things_up(self):
        for r in (self.en, self.fr):
            self.assertIn("la la la", r["lyricsAfterPoll"])
            self.assertIn("About Sketches text", r["infoAfterPoll"])
            self.assertIn("Miles biography text", r["bioAfterPoll"])
        self.assertNotIn("la la la", self.en["lyricsWhilePending"])
        self.assertIn("Looking for the lyrics", self.en["lyricsWhilePending"])
        self.assertIn("Recherche des paroles", self.fr["lyricsWhilePending"])
        self.assertNotIn("About Sketches text", self.en["infoWhilePending"])
        self.assertNotIn("Miles biography text", self.en["bioWhilePending"])

    def test_extension_hook_for_menus_exists(self):
        with open(INDEX, encoding="utf-8") as f:
            page = f.read()
        self.assertIn("var REMOTE_MENU_EXTRA = [];", page)
        self.assertIn("REMOTE_MENU_EXTRA.forEach", page)


@unittest.skipUnless(CHROME and os.path.exists(CHROME), "no headless Chromium")
class NarrowPhoneTests(unittest.TestCase):
    """A 400 px wide phone: the Downloaded tab, the home card, Settings and the album's download line."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        STATE.update(favs=[A1, A2], pending={}, bridge=True, checks=NARROW)
        try:
            cls.en = run_page(cls.httpd, "en", width=400, budget=40000)
            cls.fr = run_page(cls.httpd, "fr", width=400, budget=40000)
            STATE.update(checks=HOME, query="?home")
            cls.home = run_page(cls.httpd, "en", width=400, budget=20000)
        finally:
            STATE.update(checks=None, query="")

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_no_script_error(self):
        for r in (self.en, self.fr, self.home):
            self.assertNotIn("error", r)

    def test_this_phone_block_is_on_top_of_the_server_settings_at_home(self):
        r = self.home
        self.assertTrue(r["hasBlock"], r)
        self.assertEqual(r["groups"], ["Playback", "Downloads", "Home", "Remote access"])
        self.assertEqual(r["mode"], "At home (local network)")
        self.assertTrue(r["noLanguageInBlock"])                  # at home the language stays with the server's settings

    def test_downloaded_title_and_button_do_not_overlap(self):
        for r in (self.en, self.fr):
            self.assertLessEqual(r["width"], 400)
            self.assertTrue(r["noOverlap"])
            self.assertTrue(r["titleFits"])
            self.assertTrue(r["headFits"])

    def test_downloaded_list_follows_the_downloads(self):
        r = self.en
        self.assertEqual(r["first"], ["#/album/" + A2])
        self.assertEqual(r["afterDownload"], ["#/album/" + A1, "#/album/" + A2])                 # a single downloaded track is enough
        self.assertIn("Only here", r["withInfo"])                                                 # an album the server's library does not list
        self.assertEqual(len(r["withInfo"]), 3)

    def test_something_held_is_never_called_nothing(self):
        self.assertEqual(self.en["unlisted"], "1 on this phone, but the library does not list them (yet).")
        self.assertEqual(self.fr["unlisted"], "1 sur ce téléphone, mais la bibliothèque ne les liste pas (encore).")
        self.assertEqual(self.en["none"], "Nothing downloaded yet.")

    def test_album_download_line_has_size_and_progress(self):
        self.assertEqual(self.en["sizeLine"], "CD quality · about 50 MB")
        self.assertEqual(self.fr["sizeLine"], "Qualité CD · environ 50 Mo")
        self.assertEqual(self.en["progress"], "Downloading… 40 % · 20 MB of 50 MB")
        self.assertEqual(self.fr["progress"], "Téléchargement… 40 % · 20 Mo sur 50 Mo")
        self.assertEqual(self.en["bar"], "40%")

    def test_home_card_and_settings_fit(self):
        for r in (self.en, self.fr):
            self.assertTrue(r["homeFits"])
            self.assertTrue(r["cardInside"])
            self.assertTrue(r["settingsFits"])
            self.assertTrue(r["phoneFits"])
            self.assertTrue(r["rowsInside"])
        self.assertEqual(self.en["phoneCard"], "Listening on this phoneConnected · OriginalQuality")


if __name__ == "__main__":
    unittest.main()
