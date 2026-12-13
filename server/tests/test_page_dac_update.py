"""Settings > General > Updates: the USB DAC firmware line. Behind (installed 3.40, 3.42 out): "Installed 3.40 · 3.42 is
available" + "Update the firmware", the explicit panel, then the progress (the setup assistant's own engine, here on its
simulation, ?simuler); up to date: one line, no button; not applicable (OPPO's own firmware, DAC unknown): nothing.
A dot on the Settings entry (the "Update" pill) when behind. Headless Chromium as test_page_settings.
Run: python3 server/tests/test_page_dac_update.py"""
import http.server
import json
import os
import threading
import unittest

import test_page_remote as T
import test_page_settings as S

BEHIND = {"version": "3.40", "latest": "3.42", "behind": True, "multichannel": True, "known": True, "ours": True}
BODY = r"""
      await wait(600);
      location.hash = '#/settings'; await wait(1200);
      out.pill = (q('.set-row[data-sec="general"] .set-pill') || {}).textContent || null;
      location.hash = '#/settings/general'; await wait(900);
      out.line = text('[data-upd-dac]'); out.updText = text('#updates');
      out.btn = text('[data-dac-update]');
      %ACT%
"""
ACT_FLOW = r"""
      q('[data-dac-update]').click(); await wait(300);
      out.ask = text('[data-dac-ask]'); out.askBtns = qa('[data-dac-ask] button').map(function (b) { return b.textContent; });
      q('[data-dac-ask] .su-ask-btns .btn:not(.primary)').click(); await wait(200);
      out.cancelled = text('[data-dac-update]');
      q('[data-dac-update]').click(); await wait(300);
      q('[data-dac-go]').click(); await wait(2500);
      out.steps = qa('[data-upd-dac] .su-prog li').length; out.head = text('[data-upd-dac] h4');
      await wait(9000);
      out.done = text('[data-upd-dac] .result');
      out.doneOk = !!q('[data-upd-dac] .result.ok');
"""


@unittest.skipUnless(T.CHROME and os.path.exists(T.CHROME), "no headless Chromium")
class DacUpdateLine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), S.H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    def page(self, dac, act="", lang="en", query="?home", **kw):
        S.reset(updates=dict(S.UPDATES, dac=dac) if dac is not None else dict(S.UPDATES))
        return S.run(self.httpd, BODY.replace("%ACT%", act), lang=lang, query=query, **kw)

    def test_behind_flow(self):
        r = self.page(BEHIND, ACT_FLOW, query="?home&simuler=oui")
        self.assertEqual(r.get("error"), None)
        self.assertEqual(r["pill"], "Update")
        self.assertIn("Installed 3.40 · 3.42 is available", r["line"])
        self.assertEqual(r["btn"], "Update the firmware")
        for word in ("USB input", "nothing playing", "about a minute", "Do not unplug", "back to normal"):
            self.assertIn(word, r["ask"])
        self.assertIn("Update now", r["askBtns"])
        self.assertIn("Update the firmware", r["cancelled"])
        self.assertEqual(r["steps"], 6)
        self.assertEqual(r["head"], "Updating the USB DAC firmware")
        self.assertTrue(r["doneOk"], r)
        self.assertIn("updated", r["done"])

    def test_panel_amp_sentence(self):
        act = "q('[data-dac-update]').click(); await wait(300); out.ask = text('[data-dac-ask]');"
        no = self.page(dict(BEHIND, amp=False), act)["ask"]
        self.assertIn("Sound stops", no)
        for w in ("Denon", "muted", "amplifier"):
            self.assertNotIn(w, no)
        yes = self.page(dict(BEHIND, amp=True), act)["ask"]
        self.assertIn("The Denon is muted", yes)

    def test_behind_fr(self):
        r = self.page(BEHIND, lang="fr")
        self.assertIn("Installé 3.40 · 3.42 est disponible", r["line"])
        self.assertEqual(r["btn"], "Mettre à jour le firmware")
        self.assertEqual(r["pill"], "Mise à jour")

    def test_up_to_date(self):
        r = self.page(dict(BEHIND, version="3.42", behind=False))
        self.assertIsNone(r["btn"])
        self.assertIn("USB DAC firmware 3.42", r["updText"])
        self.assertIsNone(r["line"])
        self.assertNotEqual(r["pill"], "Update")

    def test_hidden_cases(self):
        for dac in (None, {"version": None, "latest": "3.42", "behind": False, "multichannel": False, "known": True, "ours": False},
                    {"version": None, "latest": "3.42", "behind": False, "multichannel": False, "known": False, "ours": False}):
            r = self.page(dac)
            self.assertIsNone(r["btn"]); self.assertIsNone(r["line"])
            self.assertNotIn("USB DAC firmware", r["updText"] or "")
            self.assertNotEqual(r["pill"], "Update")


if __name__ == "__main__":
    unittest.main()
