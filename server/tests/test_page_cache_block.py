"""Settings > Services: the track cache (size, folder, status) is its own block "Track cache (Tidal and Qobuz)", after the
Tidal and Qobuz blocks, with a pointer line in each card; its values are saved with Tidal on or off (same setting keys).
Run: python3 server/tests/test_page_cache_block.py"""
import http.server
import json
import os
import threading
import unittest

import test_page_remote as T
import test_page_settings as S

BODY = r"""
      await wait(600);
      window.__posts = [];
      var of = window.fetch; window.fetch = function (u, o) { if (o && o.method === 'POST' && /settings$/.test(u)) window.__posts.push(JSON.parse(o.body)); return of.apply(this, arguments); };
      location.hash = '#/settings/services'; await wait(1500);
      var order = qa('#s-tidal, #s-qobuz, #s-cache').map(function (n) { return n.id; });
      out.order = order;
      out.gbIn = q('#s-td-gb') ? q('#s-td-gb').closest('section').id : null;
      out.dirIn = q('#s-td-cache') ? q('#s-td-cache').closest('section').id : null;
      out.stateIn = q('#s-td-cache-state') ? q('#s-td-cache-state').closest('section').id : null;
      out.title = text('#s-cache h2');
      out.ptr = qa('[data-cache-ptr]').map(function (n) { return n.closest('section').id; });
      out.status = text('#s-td-cache-state');
      out.tidalOn = !!q('#s-td-on'); out.noQobuzSwitch = !q('#s-qb-on');
      q('#s-td-gb').value = '25'; q('#s-td-gb').dispatchEvent(new Event('input', { bubbles: true }));
      var sv = q('.save-bar .btn.primary'); if (sv) sv.click(); await wait(500);
      out.posted = window.__posts[0] || null;
      out.fits = document.documentElement.scrollWidth <= window.innerWidth;
"""


@unittest.skipUnless(T.CHROME and os.path.exists(T.CHROME), "no headless Chromium")
class CacheBlock(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), S.H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    def check(self, lang, **over):
        S.reset()
        if over:
            S.CFG["settings"]["settings"].update(over)
        return S.run(self.httpd, BODY, lang=lang, query="?home", ua=S.WEB_UA)

    def test_block(self):
        r = self.check("en")
        self.assertIsNone(r.get("error"), r)
        self.assertEqual(r["order"], ["s-tidal", "s-qobuz", "s-cache"])
        self.assertEqual((r["gbIn"], r["dirIn"], r["stateIn"]), ("s-cache",) * 3)
        self.assertEqual(r["title"], "Track cache (Tidal and Qobuz)")
        self.assertEqual(r["ptr"], ["s-tidal", "s-qobuz"])
        self.assertTrue(r["tidalOn"]); self.assertTrue(r["noQobuzSwitch"]); self.assertTrue(r["fits"])
        self.assertEqual(str(r["posted"]["tidal_cache_gb"]), "25")
        self.assertIn("tidal_enabled", r["posted"])

    def test_fr(self):
        r = self.check("fr")
        self.assertEqual(r["title"], "Cache des morceaux (Tidal et Qobuz)")

    def test_tidal_off_still_saves_cache(self):
        r = self.check("en", tidal_enabled=False)
        self.assertEqual(r["order"], ["s-tidal", "s-qobuz", "s-cache"])
        self.assertEqual(str(r["posted"]["tidal_cache_gb"]), "25")
        self.assertIs(r["posted"]["tidal_enabled"], False)


if __name__ == "__main__":
    unittest.main()
