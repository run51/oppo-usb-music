"""No Qobuz wording in the Tidal card, and both languages have every key of the new login. Run: python3 -I server/tests/test_tidal_texts.py"""
import os
import re
import unittest

PAGE = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "index.html"), encoding="utf-8").read()


def tidal_card_code():
    a = PAGE.index("  function tidalSettings(box, info, onState)")
    return PAGE[a:PAGE.index("// ---------------------------------------------------------------- Qobuz (read only")]


def texts():
    out = {}
    for m in re.finditer(r'\b([a-z][a-z0-9_]*): ("(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')', PAGE):
        out.setdefault(m.group(1), []).append(m.group(2)[1:-1])
    return out


class TidalTexts(unittest.TestCase):
    def test_keys_used_by_the_tidal_card_never_say_qobuz(self):
        code, all_texts = tidal_card_code(), texts()
        keys = set(re.findall(r"\bt\('([a-z][a-z0-9_]*)'", code)) | set(re.findall(r"\b(s_td_[a-z0-9_]+|err_tidal_[a-z0-9_]+)\b", PAGE))
        self.assertGreater(len(keys), 30)
        for k in sorted(keys):
            self.assertFalse(k.startswith(("qb_", "s_qb_", "err_qobuz_")), "Qobuz key used by Tidal: " + k)
            for v in all_texts.get(k, []):
                self.assertNotRegex(v, r"(?i)qobuz", "%s: %s" % (k, v))

    def test_both_languages_have_every_login_key(self):
        keys = set(re.findall(r"\b(s_td_[a-z0-9_]+|err_tidal_[a-z0-9_]+)\b", PAGE)) | {"td_paste_addr"}
        all_texts = texts()
        for k in sorted(keys):
            if k in all_texts:
                self.assertGreaterEqual(len(all_texts[k]), 2, "missing in one language: " + k)

    def test_server_pages_of_the_callback_name_only_tidal(self):
        import sys
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_remote as T
        for kind, (fr, en) in T.S.Handler.TIDAL_OAUTH_TEXTS.items():
            for part in fr + en:
                self.assertNotRegex(part, r"(?i)qobuz")


if __name__ == "__main__":
    unittest.main()
