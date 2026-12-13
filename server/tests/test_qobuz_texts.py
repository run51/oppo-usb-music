"""No Tidal wording in the Qobuz card or tab: every text key the Qobuz code of the page uses (FR and EN) is scanned, and no
Tidal-only key (s_td_*, td_login*, td_paste...) is reused there. Run: python3 -I server/tests/test_qobuz_texts.py"""
import os
import re
import unittest

PAGE = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "index.html"), encoding="utf-8").read()
# generic strings shared with the Tidal tab that say nothing of any service ("Try again", "Explicit"...)
SHARED_OK = {"s_cache_ptr", "td_play_top", "td_bits_rate", "td_explicit", "td_more", "td_retry", "td_similar", "td_top", "td_track_radio", "td_unavailable"}


def qobuz_code():
    a = PAGE.index("// ---------------------------------------------------------------- Qobuz (read only")
    b = PAGE.index("function qobuzSettingsValues()")
    return PAGE[a:b]


def dictionaries():
    out = {}
    for lang in ("en", "fr"):
        out[lang] = {}
    for m in re.finditer(r'\b([a-z][a-z0-9_]*): ("(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')', PAGE):
        k, v = m.group(1), m.group(2)[1:-1]
        out.setdefault("all", {}).setdefault(k, []).append(v)
    return out["all"]


class QobuzTexts(unittest.TestCase):
    def test_keys_used_by_the_qobuz_code_never_say_tidal(self):
        code, texts = qobuz_code(), dictionaries()
        keys = set(re.findall(r"\bt\('([a-z][a-z0-9_]*)'", code)) | set(re.findall(r"\b(qb_[a-z0-9_]+|s_qb_[a-z0-9_]+|err_qobuz_[a-z0-9_]+|set_qobuz_[a-z0-9_]+)\b", PAGE))
        self.assertGreater(len(keys), 80)
        for k in sorted(keys):
            if k in SHARED_OK:
                continue
            self.assertFalse(k.startswith(("td_", "s_td_")), "Tidal key used by Qobuz: " + k)
            for v in texts.get(k, []):
                self.assertNotRegex(v, r"(?i)tidal", "%s: %s" % (k, v))

    def test_both_languages_have_every_qobuz_key(self):
        keys = set(re.findall(r"\b(s_qb_[a-z0-9_]+|err_qobuz_[a-z0-9_]+)\b", PAGE))
        texts = dictionaries()
        for k in sorted(keys):
            if k in texts:
                self.assertGreaterEqual(len(texts[k]), 2, "missing in one language: " + k)


if __name__ == "__main__":
    unittest.main()
