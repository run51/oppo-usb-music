"""Remote access (milestones 1 and 2): registry, PIN, pairing, mutual TLS, whitelist, the read-only API, streaming.
Run: python3 -I server/tests/test_remote.py
Needs nothing but the standard library (and the openssl binary for two of the tests, skipped without it)."""
import base64
import gzip
import hashlib
import http.client
import io
import math
import random
import re
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="oum-remote-test-")
os.environ.update(DATA_DIR=os.path.join(TMP, "data"), MUSIC_ROOT=os.path.join(TMP, "music"))
os.makedirs(os.environ["MUSIC_ROOT"], exist_ok=True)
sys.path.insert(0, os.path.dirname(HERE))
import server as S            # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


def new_device_key():
    d = S.X509Lite.gen_key()
    return d, S.X509Lite.spki(S.X509Lite.pub_of(d))


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="reg-", dir=TMP)
        self.clock = Clock()
        self.remote = S.Remote(self.dir, True, 0, 0, bind="127.0.0.1", now=self.clock)
        self.reg = self.remote.registry
        self.saved = []
        self._orig = S.save_settings_and_restart
        S.save_settings_and_restart = lambda s: self.saved.append(s)

    def tearDown(self):
        S.save_settings_and_restart = self._orig
        self.remote.stop()


class RegistryTests(Base):
    def test_files_are_private(self):
        self.reg.ensure_identity()
        self.reg.pin_store("1234")
        self.assertEqual(os.stat(self.dir).st_mode & 0o777, 0o700)
        for name in os.listdir(self.dir):
            self.assertEqual(os.stat(os.path.join(self.dir, name)).st_mode & 0o777, 0o600, name)

    def test_identity_is_stable_and_pin_hash_is_not_the_pin(self):
        a = self.reg.server_spki()
        self.assertEqual(S.RemoteDevices(self.dir, self.clock).server_spki(), a)
        self.reg.pin_store("987654")
        self.assertNotIn("987654", open(os.path.join(self.dir, "admin.json")).read())

    def test_server_cert_renewal_keeps_the_key(self):
        a = self.reg.server_spki()
        self.reg.state["serverNotAfter"] = 0
        self.assertEqual(self.reg.server_spki(), a)
        self.assertGreater(self.reg.state["serverNotAfter"], self.clock())

    def test_add_authorize_expire_revoke(self):
        _, spki = new_device_key()
        dev, cert = self.reg.add_device("Phone", spki, "192.168.1.9")
        self.assertEqual(self.reg.authorize(cert, "192.168.1.10")["id"], dev["id"])
        self.assertEqual(self.reg.active()[0]["lastIp"], "192.168.1.10")
        self.assertIsNone(self.reg.authorize(b"not a cert", "1.2.3.4"))
        self.clock.t += 179 * 86400                       # still inside the 180 days: using it renews the period
        self.assertIsNotNone(self.reg.authorize(cert, None))
        self.clock.t += 179 * 86400
        self.assertIsNotNone(self.reg.authorize(cert, None))
        self.clock.t += 181 * 86400                       # idle for more than 180 days
        self.assertIsNone(self.reg.authorize(cert, None))
        self.assertIsNone(self.reg.check(dev["id"]))

    def test_revoke_and_rename(self):
        _, spki = new_device_key()
        dev, cert = self.reg.add_device("Phone", spki, "192.168.1.9")
        self.assertTrue(self.reg.rename(dev["id"], "Pixel"))
        self.assertEqual(self.reg.active()[0]["name"], "Pixel")
        self.assertTrue(self.reg.revoke(dev["id"]))
        self.assertIsNone(self.reg.authorize(cert, None))
        self.assertFalse(self.reg.revoke(dev["id"]))
        self.assertEqual(S.RemoteDevices(self.dir).devices[0]["revoked"], True)       # kept on disk

    def test_max_devices_counts_only_active(self):
        devs = [self.reg.add_device("d%d" % i, new_device_key()[1], "10.0.0.1")[0] for i in range(S.REMOTE_MAX_DEVICES)]
        first = devs[0]
        with self.assertRaises(RuntimeError):
            self.reg.add_device("one too many", new_device_key()[1], "10.0.0.1")
        self.reg.revoke(first["id"])
        self.reg.add_device("fits again", new_device_key()[1], "10.0.0.1")

    def test_bad_spki_and_reset(self):
        with self.assertRaises(ValueError):
            self.reg.add_device("x", b"\x00" * 91, "10.0.0.1")
        _, cert = self.reg.add_device("Phone", new_device_key()[1], "10.0.0.1")
        old = self.reg.server_spki()
        self.reg.reset()
        self.assertIsNone(self.reg.authorize(cert, None))
        self.assertNotEqual(self.reg.server_spki(), old)

    @unittest.skipUnless(shutil.which("openssl"), "no openssl")
    def test_openssl_accepts_the_certificates(self):
        d, spki = new_device_key()
        dev, cert = self.reg.add_device("Phone", spki, "10.0.0.1")
        ca = os.path.join(self.dir, "device-ca.crt")
        dev_pem = os.path.join(self.dir, "dev.pem")
        open(dev_pem, "w").write(S.X509Lite.pem("CERTIFICATE", cert))
        r = subprocess.run(["openssl", "verify", "-CAfile", ca, "-purpose", "sslclient", dev_pem], capture_output=True, text=True)
        self.assertIn("OK", r.stdout, r.stdout + r.stderr)


class PinTests(Base):
    def test_no_pin_means_unlocked(self):
        self.assertTrue(self.reg.unlocked(None))

    def test_pin_gates_the_admin_api(self):
        code, out = self.remote.admin("POST", "/api/remote/pin/set", {"pin": "2468"})
        self.assertEqual(code, 200)
        tok = out["token"]
        self.assertEqual(self.remote.admin("GET", "/api/remote", {}, None)[1]["locked"], True)
        self.assertNotIn("devices", self.remote.admin("GET", "/api/remote", {}, None)[1])
        self.assertEqual(self.remote.admin("POST", "/api/remote/pairing/cancel", {}, None)[0], 403)
        self.assertEqual(self.remote.admin("POST", "/api/remote/pin/clear", {}, "wrong")[0], 403)
        self.assertIn("devices", self.remote.admin("GET", "/api/remote", {}, tok)[1])
        code, out = self.remote.admin("POST", "/api/remote/pin/verify", {"pin": "2468"})
        self.assertEqual(code, 200)
        self.assertEqual(self.remote.admin("POST", "/api/remote/pin/clear", {}, out["token"])[0], 200)
        self.assertTrue(self.reg.unlocked(None))

    def test_five_failures_lock_for_fifteen_minutes(self):
        self.reg.pin_store("2468")
        for _ in range(4):
            self.assertEqual(self.remote.admin("POST", "/api/remote/pin/verify", {"pin": "0000"})[1]["error"], "bad_pin")
        code, out = self.remote.admin("POST", "/api/remote/pin/verify", {"pin": "0000"})
        self.assertEqual((code, out["error"]), (429, "pin_locked"))
        self.assertEqual(self.remote.admin("POST", "/api/remote/pin/verify", {"pin": "2468"})[0], 429)    # even the right one
        self.assertEqual(self.remote.admin("GET", "/api/remote", {}, None)[1]["lockedFor"], 900)
        self.clock.t += 899
        self.assertEqual(self.remote.admin("POST", "/api/remote/pin/verify", {"pin": "2468"})[0], 429)
        self.clock.t += 2
        self.assertEqual(self.remote.admin("POST", "/api/remote/pin/verify", {"pin": "2468"})[0], 200)
        self.assertEqual(S.RemoteDevices(self.dir, self.clock).pin_locked_for(), 0)

    def test_global_lockout_survives_a_restart(self):
        self.reg.pin_store("2468")
        for i in range(S.REMOTE_PIN_GLOBAL_TRIES):
            self.reg.pin_verify("1", "10.0.%d.%d" % (i // 4, i % 4))        # 4 tries each: no single source is locked
        self.assertGreater(S.RemoteDevices(self.dir, self.clock).pin_locked_for("10.9.9.9"), 0)

    def test_throttling_is_per_source_with_a_global_cap(self):
        self.reg.pin_store("2468")
        for _ in range(5):
            self.reg.pin_verify("0", "10.0.0.1")
        self.assertGreater(self.reg.pin_locked_for("10.0.0.1"), 0)
        self.assertEqual(self.reg.pin_locked_for("10.0.0.2"), 0)               # another source is not locked by it
        self.assertEqual(self.reg.pin_verify("2468", "10.0.0.2")[1], None)
        for i in range(S.REMOTE_PIN_GLOBAL_TRIES):                              # many sources: the global cap
            self.reg.pin_verify("0", "10.1.0.%d" % i)
        self.assertGreater(self.reg.pin_locked_for("10.5.5.5"), 0)
        self.assertEqual(self.reg.pin_verify("2468", "10.5.5.5")[1], "pin_locked")
        self.assertEqual(self.reg.pin_locked_for("127.0.0.1"), 0)               # the server's own console is exempt
        self.assertEqual(self.reg.pin_verify("2468", "127.0.0.1")[1], None)

    def test_hash_runs_outside_the_lock_and_parallel_tries_are_counted(self):
        self.reg.pin_store("2468")
        real = S.hashlib.pbkdf2_hmac
        started = threading.Event()

        def slow(*a, **k):
            started.set()
            time.sleep(0.8)
            return real(*a, **k)
        S.hashlib.pbkdf2_hmac = slow
        try:
            th = threading.Thread(target=self.reg.pin_verify, args=("0", "10.0.0.1"))
            th.start()
            started.wait(2)
            t = time.time()
            self.reg.new_token()                                  # needs the registry lock
            self.assertLess(time.time() - t, 0.4)
            th.join()
            results = []
            ths = [threading.Thread(target=lambda: results.append(self.reg.pin_verify("0", "10.0.0.7")[1])) for _ in range(12)]
            [x.start() for x in ths]
            [x.join() for x in ths]
        finally:
            S.hashlib.pbkdf2_hmac = real
        self.assertLessEqual(results.count("bad_pin") + results.count("pin_locked"), 12)
        self.assertLessEqual(results.count("bad_pin"), 4)             # at most 5 tries were ever evaluated per source

    def test_deleting_admin_json_is_the_recovery(self):
        self.reg.pin_store("2468")
        self.assertTrue(self.reg.pin_set())
        os.unlink(os.path.join(self.dir, "admin.json"))
        self.assertFalse(self.reg.pin_set())
        self.assertTrue(self.reg.unlocked(None))
        self.assertEqual(self.remote.admin("GET", "/api/remote", {}, None)[1]["locked"], False)

    def test_token_expires_and_bad_pin_is_refused(self):
        self.assertEqual(self.remote.admin("POST", "/api/remote/pin/set", {"pin": "12"})[0], 400)
        tok = self.remote.admin("POST", "/api/remote/pin/set", {"pin": "2468"})[1]["token"]
        self.clock.t += S.REMOTE_ADMIN_TOKEN_TTL - 1
        self.assertTrue(self.reg.unlocked(tok))             # use keeps it alive
        self.clock.t += S.REMOTE_ADMIN_TOKEN_TTL + 1
        self.assertFalse(self.reg.unlocked(tok))

    def test_enable_goes_through_the_settings_save(self):
        self.remote.enabled = False
        self.assertEqual(self.remote.admin("POST", "/api/remote/enable", {})[1], {"ok": True, "restarting": True})
        self.assertEqual(self.saved, [{"remote_enabled": True}])


def tls_client(pin=None, cert=None, key=None):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE                     # the pin is checked by the caller, as the phone does
    if cert:
        ctx.load_cert_chain(cert, key)
    return ctx


def spki_pin(sock):
    der = sock.getpeercert(binary_form=True)
    return S.X509Lite.spki_sha256(der)


class Phone:
    """A test phone: a key, a pairing over TLS, then mutual-TLS requests."""
    def __init__(self, dirname):
        self.d, self.spki = new_device_key()
        self.dir = dirname
        self.key = os.path.join(dirname, "phone.key")
        open(self.key, "w").write(S.X509Lite.key_pem(self.d))
        self.crt = os.path.join(dirname, "phone.crt")

    def pair(self, payload, host="127.0.0.1", code=None, name="Test phone"):
        raw = socket.create_connection((host, payload["pairPort"]), 5)
        s = tls_client().wrap_socket(raw)
        assert spki_pin(s) == payload["spki"], "pin mismatch"
        body = json.dumps({"code": code or payload["code"], "name": name, "spki": base64.b64encode(self.spki).decode()}).encode()
        s.sendall(b"POST /r/v1/pair HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        data = b""
        while True:
            try:
                chunk = s.recv(65536)
            except (ssl.SSLError, OSError):
                break
            if not chunk:
                break
            data += chunk
        s.close()
        head, _, rest = data.partition(b"\r\n\r\n")
        status = int(head.split()[1])
        obj = json.loads(rest) if rest else {}
        if status == 200:
            open(self.crt, "w").write(S.X509Lite.pem("CERTIFICATE", base64.b64decode(obj["cert"])))
        return status, obj

    def conn(self, port, host="127.0.0.1"):
        c = http.client.HTTPSConnection(host, port, context=tls_client(cert=self.crt, key=self.key), timeout=5)
        return c


class AdminGuardTests(unittest.TestCase):
    def test_host_origin_and_content_type(self):
        P = S.remote_request_problem
        ok = {"Host": "192.168.1.5:8098", "Content-Type": "application/json"}
        self.assertIsNone(P("POST", ok))
        self.assertIsNone(P("POST", dict(ok, Origin="http://192.168.1.5:8098")))
        self.assertIsNone(P("GET", {"Host": "nas:8098"}))
        self.assertIsNone(P("GET", {"Host": "localhost:8098"}))
        self.assertIsNone(P("GET", {"Host": "[::1]:8098"}))
        self.assertIsNone(P("GET", {"Host": "box.local:8098"}))
        self.assertEqual(P("GET", {"Host": "evil.example.com:8098"}), "bad_host")        # DNS rebinding
        self.assertEqual(P("GET", {}), "bad_host")
        self.assertEqual(P("POST", dict(ok, Origin="http://evil.example.com")), "bad_origin")
        self.assertEqual(P("POST", dict(ok, Origin="http://192.168.1.5:9999")), "bad_origin")
        self.assertEqual(P("POST", dict(ok, Origin="null")), "bad_origin")
        self.assertEqual(P("POST", {"Host": "192.168.1.5", "Content-Type": "text/plain"}), "bad_content_type")
        self.assertEqual(P("POST", {"Host": "192.168.1.5"}), "bad_content_type")
        os.environ["REMOTE_ALLOWED_HOSTS"] = "music.example.org"
        try:
            self.assertIsNone(P("GET", {"Host": "music.example.org"}))
        finally:
            del os.environ["REMOTE_ALLOWED_HOSTS"]

    def test_phone_diag_on_the_plain_port_is_logged_small_and_local(self):
        lines = []
        old_log = S.log
        S.log = lambda *a, **k: lines.append(" ".join(str(x) for x in a))
        srv = S.QuietHTTPServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            def post(body):
                c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
                c.request("POST", "/api/phone/diag", body, {"Content-Type": "application/json"})
                r = c.getresponse()
                return r.status, r.read()
            st, _ = post(json.dumps({"text": "mode remote (away)\x00\x07\napp 1.0.6-beta"}).encode())
            self.assertEqual(st, 200)
            self.assertTrue(any("phone diag from 127.0.0.1" in l and "app 1.0.6-beta" in l and "\x00" not in l and "\x07" not in l for l in lines))
            self.assertEqual(post(b'{"text": "' + b"x" * 17000 + b'"}')[0], 400)             # over 16 KB
            self.assertEqual(post(b'{"text": "' + b"x" * 40000 + b'"}')[0], 413)             # not even read
            self.assertEqual(post(b"not json")[0], 400)
            self.assertEqual(post(b'{"text": ""}')[0], 400)
            self.assertEqual(post(b'{"other": 1}')[0], 400)
            self.assertEqual(post(b"[" * 30000)[0], 400)                                    # a RecursionError on parse is a bad request
            logged = [l for l in lines if "phone diag from" in l][0]
            self.assertTrue(all(x.startswith("  | ") for x in logged.split("\n")[1:]), logged)      # every line of the text is marked: it cannot pass for a log line
            S.PHONE_DIAG_LIMITER.buckets.clear()
            sent = [post(json.dumps({"text": "line\n2026-12-05 00:00:00 forged entry"}).encode())[0] for _ in range(7)]
            self.assertEqual(sent, [200] * 5 + [429] * 2)                                    # 5 an hour per address
            self.assertFalse(any(l.startswith("2026-12-05 00:00:00 forged") for l in "\n".join(lines).split("\n")))
        finally:
            S.PHONE_DIAG_LIMITER.buckets.clear()
            srv.shutdown()
            S.log = old_log

    def test_through_the_real_handler(self):
        srv = S.QuietHTTPServer(("127.0.0.1", 0), S.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            def call(method, host, ctype=None, origin=None, body=b""):
                c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
                c.putrequest(method, "/api/remote", skip_host=True)
                c.putheader("Host", host)
                if ctype:
                    c.putheader("Content-Type", ctype)
                if origin:
                    c.putheader("Origin", origin)
                c.putheader("Content-Length", str(len(body)))
                c.endheaders(body)
                r = c.getresponse()
                return r.status, r.read()
            self.assertEqual(call("GET", "127.0.0.1:1")[0], 200)
            self.assertEqual(call("GET", "evil.example.com")[0], 403)
            self.assertEqual(call("POST", "127.0.0.1:1", "text/plain", body=b'{"action":"pairing_cancel"}')[0], 403)
            self.assertEqual(call("POST", "127.0.0.1:1", "application/json", "http://evil.example.com", b'{"action":"pairing_cancel"}')[0], 403)
            self.assertEqual(call("POST", "127.0.0.1:1", "application/json", "http://127.0.0.1:1", b'{"action":"pairing_cancel"}')[0], 200)
        finally:
            srv.shutdown()
            srv.server_close()


class EndToEndTests(Base):
    def setUp(self):
        super().setUp()
        self.remote.start()
        self.port = self.remote.server.server_address[1]
        self.remote.pairing.main_port = self.port
        self.tmp = tempfile.mkdtemp(dir=TMP)

    def pairing(self):
        code, payload = self.remote.admin("POST", "/api/remote/pairing/start", {}, None, "192.168.1.5:8098")
        self.assertEqual(code, 200, payload)
        return payload

    def test_payload_shape(self):
        p = self.pairing()
        self.assertEqual(sorted(p), ["code", "endpoints", "exp", "lan", "pairPort", "sid", "spki", "v"])
        self.assertEqual(p["endpoints"], {"lan": p["lan"], "wan": None, "wan6": None})
        self.assertEqual(len(p["code"]), 32)
        self.assertEqual(p["lan"], "192.168.1.5:%d" % self.port)
        self.assertEqual(p["exp"], int(self.clock() + 300))
        self.assertEqual(p["spki"], self.reg.server_spki())

    def test_pair_then_hello_then_revoke(self):
        phone = Phone(self.tmp)
        p = self.pairing()
        status, obj = phone.pair(p)
        self.assertEqual(status, 200, obj)
        self.assertEqual(obj["serverSpki"], p["spki"])
        self.assertEqual(obj["endpoints"]["lan"], p["lan"])
        c = phone.conn(self.port)
        c.request("GET", "/r/v1/hello")
        r = c.getresponse()
        hello = json.loads(r.read())
        self.assertEqual(r.status, 200)
        self.assertEqual(hello["device"]["name"], "Test phone")
        self.assertEqual(hello["device"]["id"], obj["deviceId"])
        self.assertEqual(hello["server"]["version"], S.VERSION)
        self.assertNotIn("Python", r.getheader("Server") or "")
        c.request("GET", "/r/v1/hello")                      # keep-alive: same connection
        r = c.getresponse()
        r.read()
        self.assertEqual(r.status, 200)
        self.assertTrue(self.remote.status()["devices"][0]["live"])
        code, _ = self.remote.admin("POST", "/api/remote/device/%s/revoke" % obj["deviceId"], {})
        self.assertEqual(code, 200)
        with self.assertRaises((http.client.HTTPException, OSError)):      # the live connection was closed
            c.request("GET", "/r/v1/hello")
            c.getresponse().read()
        c2 = phone.conn(self.port)
        with self.assertRaises((http.client.HTTPException, OSError)):      # a new one is refused
            c2.request("GET", "/r/v1/hello")
            c2.getresponse().read()

    def test_revoke_and_rename_are_logged_and_the_list_has_dates(self):
        phone = Phone(self.tmp)
        status, obj = phone.pair(self.pairing())
        self.assertEqual(status, 200)
        lines = []
        orig = S.log
        S.log = lambda *a: lines.append(" ".join(str(x) for x in a))
        try:
            code, _ = self.remote.admin("POST", "/api/remote/device/%s/rename" % obj["deviceId"], {"name": "Kitchen"}, None, None, "192.168.1.9")
            self.assertEqual(code, 200)
            dev = self.remote.status()["devices"][0]
            for k in ("created", "lastSeen", "lastIp"):
                self.assertIn(k, dev)
            self.assertTrue(dev["created"] and dev["lastSeen"])
            code, _ = self.remote.admin("POST", "/api/remote/device/%s/revoke" % obj["deviceId"], {}, None, None, "192.168.1.9")
            self.assertEqual(code, 200)
            self.assertEqual(self.remote.admin("POST", "/api/remote/device/%s/revoke" % obj["deviceId"], {}, None, None, "192.168.1.9")[0], 404)
        finally:
            S.log = orig
        self.assertIn('remote: device "Test phone" (%s) renamed "Kitchen" from 192.168.1.9' % obj["deviceId"], lines)
        self.assertIn('remote: device "Kitchen" (%s) revoked from 192.168.1.9' % obj["deviceId"], lines)
        self.assertEqual(len([x for x in lines if "revoked" in x]), 1)

    def test_the_page_names_the_date_and_marks_this_phone(self):
        page = open(os.path.join(os.path.dirname(HERE), "index.html"), encoding="utf-8").read()
        self.assertIn("OppoMusic.deviceId()", page)
        self.assertIn("rm_this_phone", page)
        self.assertIn("rm_revoke_confirm', d.name, when(d.created)", page)
        self.assertIn("(paired on {1})", page)
        self.assertIn("(appairé le {1})", page)

    def test_pairing_code_is_single_use_and_closes_the_port(self):
        phone = Phone(self.tmp)
        p = self.pairing()
        self.assertEqual(phone.pair(p)[0], 200)
        time.sleep(1.2)
        self.assertFalse(self.remote.pairing.is_open())
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", p["pairPort"]), 2).close()
        self.assertEqual(len(self.reg.active()), 1)

    def test_five_wrong_codes_close_the_window(self):
        p = self.pairing()
        phone = Phone(self.tmp)
        for i in range(5):
            st, obj = phone.pair(p, code="0" * 32)
            self.assertEqual((st, obj["error"]), (403, "bad_code"))
        time.sleep(1.2)
        self.assertFalse(self.remote.pairing.is_open())
        self.assertEqual(self.remote.pairing.complete({"code": p["code"]}, "127.0.0.1")[0], 403)    # too late, even right
        self.assertEqual(self.reg.active(), [])

    def test_window_expires(self):
        self.pairing()
        self.clock.t += 301
        self.assertEqual(self.remote.pairing.complete({"code": "x"}, "127.0.0.1"), (403, {"error": "closed"}))
        self.assertFalse(self.remote.status()["pairing"]["open"])

    def test_pairing_refuses_public_sources(self):
        p = self.pairing()
        self.assertEqual(self.remote.pairing.complete({"code": p["code"], "name": "x", "spki": ""}, "8.8.8.8"), (403, {"error": "closed"}))
        self.assertFalse(S.remote_private_address("8.8.8.8"))
        self.assertFalse(S.remote_private_address("100.64.1.1"))
        for ip in ("192.168.1.1", "10.1.2.3", "172.16.0.9", "169.254.1.1", "127.0.0.1", "fd00::1", "fe80::1", "::ffff:192.168.1.4"):
            self.assertTrue(S.remote_private_address(ip), ip)

    def test_pair_networks_opt_in(self):
        N = S.remote_pair_networks
        self.assertEqual(N(""), [])
        nets = N("100.64.0.0/10, junk, 0.0.0.0/0, ::/0, 4.0.0.0/7, 10.1.2.3/32, fd7a::/48, , 8.0.0.0/8")
        self.assertEqual(sorted(str(n) for n in nets), ["10.1.2.3/32", "100.64.0.0/10", "8.0.0.0/8", "fd7a::/48"])
        old = os.environ.get("REMOTE_PAIR_NETWORKS")
        os.environ["REMOTE_PAIR_NETWORKS"] = "100.64.0.0/10"
        try:
            self.assertTrue(S.remote_pair_source_ok("100.101.102.103"))
            self.assertTrue(S.remote_pair_source_ok("::ffff:100.101.102.103"))
            self.assertTrue(S.remote_pair_source_ok("192.168.1.4"))          # home still accepted
            self.assertFalse(S.remote_pair_source_ok("100.128.0.1"))         # outside the listed range
            self.assertFalse(S.remote_pair_source_ok("8.8.8.8"))
            self.assertFalse(S.remote_pair_source_ok("not an ip"))
            p = self.pairing()
            srv = self.remote.pairing.server
            self.assertEqual(srv.identify(None, "100.101.102.103"), {"refused": None})
            self.assertEqual(self.remote.pairing.complete({"code": "0" * 32}, "100.101.102.103")[1]["error"], "bad_code")
            real = S.remote_private_address
            S.remote_private_address = lambda ip: ip == "127.0.0.1" and False
            try:
                spki = base64.b64encode(new_device_key()[1]).decode()
                code, obj = self.remote.pairing.complete({"code": p["code"], "name": "VPN phone", "spki": spki}, "100.101.102.103")
            finally:
                S.remote_private_address = real
            self.assertEqual(code, 200, obj)
        finally:
            if old is None:
                del os.environ["REMOTE_PAIR_NETWORKS"]
            else:
                os.environ["REMOTE_PAIR_NETWORKS"] = old
        self.assertFalse(S.remote_pair_source_ok("100.101.102.103"))          # opt-in only: refused again without it

    def test_non_private_source_gets_a_403_not_a_dropped_connection(self):
        p = self.pairing()
        srv = self.remote.pairing.server
        self.assertEqual(srv.identify(None, "192.168.1.8"), {"refused": None})
        self.assertEqual(srv.identify(None, "100.101.102.103"), {"refused": "not_home_network"})
        self.assertEqual(srv.identify(None, "100.101.102.103"), {"refused": "not_home_network"})
        self.assertEqual(sum(1 for k in srv.logged if k == "pair:100.101.102.103"), 1)           # one log mark per address
        # over the wire: pretend the loopback client is a Tailscale address
        real = S.remote_private_address
        S.remote_private_address = lambda ip: False
        try:
            st, obj = Phone(self.tmp).pair(p)
        finally:
            S.remote_private_address = real
        self.assertEqual((st, obj), (403, {"error": "not_home_network"}))
        self.assertEqual(self.reg.active(), [])
        self.assertTrue(self.remote.pairing.is_open())                  # the window and its code are untouched

    def test_pairing_listener_is_closed_outside_a_window(self):
        self.assertIsNone(self.remote.pairing.server)
        self.assertEqual(self.remote.admin("POST", "/api/remote/pairing/cancel", {})[0], 200)

    def test_max_devices_409_and_bad_spki_400(self):
        for i in range(S.REMOTE_MAX_DEVICES):
            self.reg.add_device("d%d" % i, new_device_key()[1], "10.0.0.1")
        p = self.pairing()
        st, obj = Phone(self.tmp).pair(p)
        self.assertEqual((st, obj["error"]), (409, "max_devices"))
        p = self.pairing()
        c = self.remote.pairing.complete({"code": p["code"], "name": "x", "spki": base64.b64encode(b"junk").decode()}, "127.0.0.1")
        self.assertEqual(c[0], 400)

    def test_no_client_certificate_gets_an_alert_and_no_http(self):
        raw = socket.create_connection(("127.0.0.1", self.port), 5)
        s = tls_client().wrap_socket(raw)
        try:
            s.sendall(b"GET /r/v1/hello HTTP/1.1\r\nHost: x\r\n\r\n")
            data = s.recv(4096)
        except (ssl.SSLError, OSError):
            data = b""
        self.assertNotIn(b"HTTP/", data)
        s.close()

    @unittest.skipUnless(shutil.which("openssl"), "no openssl")
    def test_openssl_s_client_without_a_certificate(self):
        for flag in ("-tls1_3", "-tls1_2"):
            # TLS 1.3 shows the server's alert only after the client finished: keep stdin open until it had time to arrive
            p = subprocess.Popen(["openssl", "s_client", "-connect", "127.0.0.1:%d" % self.port, flag],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                p.stdin.write(b"GET /r/v1/hello HTTP/1.1\r\nHost: x\r\n\r\n")
                p.stdin.flush()
                time.sleep(1.0)
                p.stdin.close()
                out = p.stdout.read()
                p.wait(20)
            finally:
                p.kill()
                p.stdout.close()
            self.assertNotIn(b"HTTP/1", out, flag)
            low = out.lower()
            self.assertTrue(b"alert" in low or b"handshake failure" in low or b"certificate required" in low
                            or b"read r" in low or b"read:errno" in low, (flag, out[-600:]))

    def test_a_certificate_of_another_ca_is_refused(self):
        other = S.RemoteDevices(tempfile.mkdtemp(dir=TMP))
        d, spki = new_device_key()
        _, cert = other.add_device("evil", spki, "1.1.1.1")
        phone = Phone(self.tmp)
        phone.d = d
        open(phone.key, "w").write(S.X509Lite.key_pem(d))
        open(phone.crt, "w").write(S.X509Lite.pem("CERTIFICATE", cert))
        c = phone.conn(self.port)
        with self.assertRaises((http.client.HTTPException, OSError)):
            c.request("GET", "/r/v1/hello")
            c.getresponse().read()

    def test_a_valid_ca_certificate_not_in_the_registry_is_refused(self):
        phone = Phone(self.tmp)
        p = self.pairing()
        self.assertEqual(phone.pair(p)[0], 200)
        self.reg.devices.clear()                            # the registry forgot it (the certificate is still signed by the CA)
        c = phone.conn(self.port)
        with self.assertRaises((http.client.HTTPException, OSError)):
            c.request("GET", "/r/v1/hello")
            c.getresponse().read()

    def test_whitelist_and_8098_paths_are_absent(self):
        phone = Phone(self.tmp)
        self.assertEqual(phone.pair(self.pairing())[0], 200)
        c = phone.conn(self.port)
        for path in ("/api/status", "/api/settings", "/api/play", "/api/remote", "/api/queue", "/api/volume",
                     "/pi/tidal/x", "/fonts/a.woff2", "/r/v1/hello/", "/r/v1/hello/../hello", "/r/v1/pair", "/r/v1/"):
            c.request("GET", path)
            r = c.getresponse()
            self.assertEqual(r.read(), b"", path)
            self.assertEqual(r.status, 404, path)
        c.request("POST", "/r/v1/hello", body=b"{}")
        r = c.getresponse()
        r.read()
        self.assertEqual(r.status, 405)
        c = phone.conn(self.port)
        c.request("GET", "/r/v1/hello?x=1")                  # a query string is ignored, the path stays exact
        r = c.getresponse()
        r.read()
        self.assertEqual(r.status, 200)

    def test_concurrent_posts_pair_only_one_device(self):
        p = self.pairing()
        out = []

        def go():
            out.append(self.remote.pairing.complete({"code": p["code"], "name": "x", "spki": base64.b64encode(new_device_key()[1]).decode()}, "127.0.0.1")[0])
        ths = [threading.Thread(target=go) for _ in range(12)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        self.assertEqual(sorted(out), [200] + [403] * 11)
        self.assertEqual(len(self.reg.active()), 1)

    def test_concurrent_wrong_codes_never_exceed_the_tries(self):
        p = self.pairing()
        out = []
        ths = [threading.Thread(target=lambda: out.append(self.remote.pairing.complete({"code": "0" * 32}, "127.0.0.1")[1]["error"])) for _ in range(30)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        self.assertEqual(out.count("bad_code"), S.REMOTE_PAIR_TRIES)
        self.assertEqual(self.remote.pairing.complete({"code": p["code"]}, "127.0.0.1")[1]["error"], "closed")
        self.assertEqual(self.reg.active(), [])

    def test_repairing_replaces_the_old_entry_without_a_new_slot(self):
        devs = [self.reg.add_device("d%d" % i, new_device_key()[1], "10.0.0.1")[0] for i in range(S.REMOTE_MAX_DEVICES)]
        with self.assertRaises(RuntimeError):
            self.reg.add_device("new", new_device_key()[1], "10.0.0.1")
        dev, _ = self.reg.add_device("d0 again", new_device_key()[1], "10.0.0.1", replace=devs[0]["id"])
        self.assertEqual(dev["replaced"], devs[0]["id"])
        self.assertEqual(len(self.reg.active()), S.REMOTE_MAX_DEVICES)
        self.assertIsNone(self.reg.check(devs[0]["id"]))

    def test_the_lan_endpoint_is_the_servers_own_address(self):
        old = S.APP_ADDRESS
        try:
            S.APP_ADDRESS = ""
            self.assertEqual(S.Remote.lan_host("192.168.1.9", "evil.example.com:8098"), "192.168.1.9")
            self.assertEqual(S.Remote.lan_host("127.0.0.1", "192.168.1.5:8098"), "192.168.1.5")        # unknown: the Host header
            self.assertIsNone(S.Remote.lan_host(None, "localhost:8098"))
            S.APP_ADDRESS = "192.168.1.20"
            self.assertEqual(S.Remote.lan_host("192.168.1.9", "evil.example.com"), "192.168.1.20")
        finally:
            S.APP_ADDRESS = old
        code, p = self.remote.admin("POST", "/api/remote/pairing/start", {}, None, "evil.example.com:8098", "192.168.1.7", "192.168.1.9")
        self.assertEqual(p["lan"], "192.168.1.9:%d" % self.port)

    def test_a_slow_pairing_client_is_cut_off_overall(self):
        p = self.pairing()
        self.remote.pairing.server.max_lifetime = 1
        raw = socket.create_connection(("127.0.0.1", p["pairPort"]), 5)
        s = tls_client().wrap_socket(raw)
        t = time.time()
        s.sendall(b"POST /r/v1/pair HTTP/1.1\r\nContent-Length: 100\r\n\r\n")
        try:
            for _ in range(8):                                  # a byte every 0.4 s would pass a per-read timeout
                time.sleep(0.4)
                s.sendall(b"x")
        except OSError:
            pass
        try:
            s.settimeout(3)
            s.recv(10)
        except OSError:
            pass
        self.assertLess(time.time() - t, 4.5)
        self.assertEqual(self.reg.active(), [])

    def test_failure_tables_are_pruned_and_capped(self):
        srv = self.remote.server
        now = self.clock()
        for i in range(10):
            srv.fails["10.0.0.%d" % i] = __import__("collections").deque([now - 700])        # old
            srv.banned["10.1.0.%d" % i] = now - 5                                              # expired
            srv.logged["10.2.0.%d" % i] = now - 4000                                           # older than an hour
        srv.fails["10.3.0.1"] = __import__("collections").deque([now - 10])
        srv.banned["10.3.0.2"] = now + 1000
        srv.logged["10.3.0.3"] = now - 10
        srv.fails["10.3.0.9"] = __import__("collections").deque()
        srv.prune()
        self.assertEqual(list(srv.fails), ["10.3.0.1"])
        self.assertEqual(list(srv.banned), ["10.3.0.2"])
        self.assertEqual(list(srv.logged), ["10.3.0.3"])
        srv.table_cap = 5
        for i in range(20):
            srv.banned["10.4.0.%d" % i] = now + 100 + i
        srv.prune()
        self.assertEqual(len(srv.banned), 5)
        self.assertIn("10.4.0.19", srv.banned)                  # the newest stay
        self.assertEqual(self.remote.server.max_per_ip, 8)
        self.assertEqual(S.RemotePairServer.max_per_ip, 2)
        self.assertEqual(self.remote.server.fail_limit, 10)

    def test_handler_shares_nothing_with_the_page(self):
        self.assertFalse(issubclass(S.RemoteHandler, S.Handler))
        self.assertFalse(issubclass(S.RemotePairHandler, S.Handler))
        self.assertIn(("GET", "/r/v1/hello"), S.RemoteHandler.ROUTES)
        page_only = [n for n in dir(S.Handler) if n.startswith(("send_pi", "tidal_", "queue_", "radio_"))]
        self.assertTrue(page_only)
        for n in page_only:
            self.assertFalse(hasattr(S.RemoteHandler, n), n)
        section = open(S.__file__).read().split("class RemoteHandler(")[1].split("class RemotePairHandler")[0]
        for token in ("TIDAL", "PI.", "OPPO.", "DENON", "ROON", "Updates", "REMOTE.admin", "Handler.do_", "SETTINGS", "Enrich"):
            self.assertNotIn(token, section, token)

    def test_per_ip_limit_and_ban(self):
        srv = self.remote.server
        srv.max_per_ip = 2
        socks = [socket.create_connection(("127.0.0.1", self.port), 5) for _ in range(2)]
        time.sleep(0.3)
        third = socket.create_connection(("127.0.0.1", self.port), 5)
        third.settimeout(2)
        self.assertEqual(third.recv(10), b"")               # closed at once, no handshake
        for s in socks + [third]:
            s.close()
        srv.fail_limit = 3
        srv.max_per_ip = 8
        for _ in range(3):
            s = socket.create_connection(("127.0.0.1", self.port), 5)
            s.sendall(b"GET / HTTP/1.1\r\n\r\n")             # clear text on a TLS port: handshake failure
            s.settimeout(2)
            try:
                s.recv(100)
            except OSError:
                pass
            s.close()
        time.sleep(0.5)
        self.assertGreater(srv.banned.get("127.0.0.1", 0), self.clock())
        s = socket.create_connection(("127.0.0.1", self.port), 5)
        s.settimeout(2)
        self.assertEqual(s.recv(10), b"")
        s.close()

    def test_silent_client_does_not_block_others(self):
        phone = Phone(self.tmp)
        self.assertEqual(phone.pair(self.pairing())[0], 200)
        slow = socket.create_connection(("127.0.0.1", self.port), 5)        # connects and says nothing
        c = phone.conn(self.port)
        c.request("GET", "/r/v1/hello")
        self.assertEqual(c.getresponse().status, 200)
        slow.close()



# ------------------------------------------------------------------------------------------------ milestone 2

FFMPEG = os.environ.get("FFMPEG_FOR_TESTS") or shutil.which("ffmpeg") or next(
    (p for p in ("/tmp/vtools/pkgs/imageio_ffmpeg/binaries/ffmpeg-linux-x86_64-v9.0.2",) if os.path.isfile(p)), None)


def fake_flac(path, channels=2, rate=44100, bits=16, seconds=10, size=300_000, seed=1):
    """A file that reads as FLAC to the server (STREAMINFO is right) with bytes that are only pseudo-random."""
    info = struct.pack(">HHII", 4096, 4096, 0, 0)[:10] + struct.pack(">Q", (rate << 44) | ((channels - 1) << 41) | ((bits - 1) << 36) | int(rate * seconds)) + b"\0" * 16
    rnd = random.Random(seed)
    with open(path, "wb") as f:
        f.write(b"fLaC" + bytes([0x80, 0, 0, 34]) + info + rnd.randbytes(size))


def make_dsf(path, seconds=0.12, amplitude=0.4, freq=1000.0):
    """A stereo DSD64 DSF file: a 2nd-order sigma-delta of a sine."""
    rate, n = 2822400, int(2822400 * seconds)
    bits = bytearray((n + 7) // 8)
    i1 = i2 = 0.0
    w = 2 * math.pi * freq / rate
    for k in range(n):
        x = amplitude * math.sin(w * k)
        y = 1.0 if i2 >= 0 else -1.0
        i1 += x - y
        i2 += i1 - y
        if y > 0:
            bits[k >> 3] |= 1 << (k & 7)
    per = ((len(bits) + 4095) // 4096) * 4096
    block = bytes(bits).ljust(per, b"\x69")                       # DSD silence pattern as padding
    data = b""
    for off in range(0, per, 4096):
        data += block[off:off + 4096] * 2                          # both channels carry the same signal
    total = 28 + 52 + 12 + len(data)
    with open(path, "wb") as f:
        f.write(b"DSD " + struct.pack("<QQQ", 28, total, 0))
        f.write(b"fmt " + struct.pack("<QIIIIIIQII", 52, 1, 0, 2, 2, rate, 1, n, 4096, 0))
        f.write(b"data" + struct.pack("<Q", 12 + len(data)) + data)


def fake_toc(path):
    if str(path).endswith(".iso"):
        return {"area": "mch", "tracks": [{"n": 1, "title": "Disc one", "duration": 120.0}, {"n": 2, "title": "Disc two", "duration": 90.0}],
                "areas": [{"channels": "5.1"}]}
    return None


def build_library(music):
    """Albums made of files: returns {name: album id}. The SACD tables are faked (no ISO to read)."""
    def put(rel, writer=None, data=None):
        full = os.path.join(music, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if writer:
            writer(full)
        else:
            with open(full, "wb") as f:
                f.write(data)
        return full
    put("Alpha/Album One (2020)/01 One.flac", lambda p: fake_flac(p))
    put("Alpha/Album One (2020)/02 Two.mp3", data=b"ID3" + bytes(range(256)) * 40)
    put("Alpha/Album One (2020)/03 Three.dsf", lambda p: make_dsf(p, 0.02))
    put("Alpha/Album One (2020)/04 Four.flac", lambda p: fake_flac(p, channels=6, rate=48000, bits=24, seed=4))
    put("Alpha/Album One (2020)/05 Five.wav", data=b"RIFF" + struct.pack("<I", 36 + 4000) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 2, 44100, 176400, 4, 16) + b"data" + struct.pack("<I", 4000) + bytes(4000))
    put("Alpha/Album One (2020)/06 Six.ape", data=b"MAC " + bytes(2000))
    put("Alpha/Album One (2020)/cover.jpg", data=b"\xff\xd8\xff\xe0" + b"jpeg-ish" * 50 + b"\xff\xd9")
    put("Beta/Disc Album (2019)/disc.iso", data=b"\0" * 4096)
    put("Gamma/Plain (2018)/01 Only.flac", lambda p: fake_flac(p, seed=7))
    artists, albums, problems = {}, {}, []
    for name in sorted(os.listdir(music)):
        S.LIB._scan_artist("", name, os.path.join(music, name), artists, albums, problems)
    for a in albums.values():
        a["dr"], a["composers"] = None, a["tagComposers"]
    listed = S.group_artists(albums)
    S.LIB.artists, S.LIB.albums, S.LIB.composers = listed, albums, S.group_composers(albums, listed)
    S.LIB._tracks, S.LIB.scanned_at = None, 1_800_000_000.0
    return {a["title"]: a["id"] for a in albums.values()}


class ApiBase(Base):
    """A started remote listener, one paired phone and a small library."""
    @classmethod
    def setUpClass(cls):
        cls._toc, S.sacd_toc = S.sacd_toc, fake_toc
        cls.music = os.path.join(TMP, "music-m2-%d" % id(cls))
        S.MUSIC_ROOT = cls.music_root = cls.music
        cls.ids = build_library(cls.music)
        cls.one = cls.ids["Album One"]

    @classmethod
    def tearDownClass(cls):
        S.sacd_toc = cls._toc
        S.MUSIC_ROOT = os.path.join(TMP, "music")
        S.LIB.albums, S.LIB.artists, S.LIB.composers = {}, [], []

    def setUp(self):
        super().setUp()
        self.remote.start()
        self.port = self.remote.server.server_address[1]
        self.remote.pairing.main_port = self.port
        self.tmp = tempfile.mkdtemp(dir=TMP)
        self.phone = Phone(self.tmp)
        code, payload = self.remote.admin("POST", "/api/remote/pairing/start", {}, None, "192.168.1.5:8098")
        status, self.paired = self.phone.pair(payload)
        self.assertEqual(status, 200)
        self.c = self.phone.conn(self.port)
        self.saved_ffmpeg = S.DR.ffmpeg
        S.HISTORY.items = []
        try:
            os.remove(S.HISTORY.path)
        except OSError:
            pass

    def tearDown(self):
        S.DR.ffmpeg = self.saved_ffmpeg
        self.c.close()
        super().tearDown()

    def get(self, path, headers=None, conn=None):
        c = conn or self.c
        c.request("GET", path, headers=headers or {})
        r = c.getresponse()
        return r, r.read()

    def jget(self, path, headers=None):
        r, body = self.get(path, headers)
        self.assertEqual(r.status, 200, (path, body[:200]))
        return json.loads(body)

    def track_key(self, album, n):
        return "f:%d" % n


class BrowseTests(ApiBase):
    def test_library_etag_gzip_and_forced_flags(self):
        r, body = self.get("/api/library")
        self.assertEqual(r.status, 200)
        self.assertIsNone(r.getheader("Content-Encoding"))
        lib = json.loads(body)
        self.assertTrue(lib["remote"])
        self.assertEqual((lib["configured"], lib["pi"], lib["denon"]), (False, False, False))
        self.assertEqual({a["title"] for a in lib["albums"]}, {"Album One", "Disc Album", "Plain"})
        etag = r.getheader("ETag")
        self.assertTrue(etag)
        r, body = self.get("/api/library", {"Accept-Encoding": "gzip"})
        self.assertEqual(r.getheader("Content-Encoding"), "gzip")
        self.assertEqual(r.getheader("Vary"), "Accept-Encoding")
        self.assertEqual(json.loads(gzip.decompress(body))["albums"], lib["albums"])
        self.assertEqual(r.getheader("ETag"), etag)
        r, body = self.get("/api/library", {"If-None-Match": etag, "Accept-Encoding": "gzip"})      # same connection: keep-alive
        self.assertEqual((r.status, body), (304, b""))
        r, body = self.get("/api/library", {"If-None-Match": 'W/"nope", ' + etag})
        self.assertEqual(r.status, 304)
        r, body = self.get("/api/library", {"If-None-Match": '"stale"'})
        self.assertEqual(r.status, 200)
        r, body = self.get("/api/library", {"Accept-Encoding": "gzip;q=0, identity"})
        self.assertIsNone(r.getheader("Content-Encoding"))

    def test_album_page_has_keys_sources_and_no_edit_flags(self):
        a = self.jget("/api/album/" + self.one)
        for k in ("customCover", "inFolder", "tagCover", "dir", "orig", "lib", "folder_cover"):
            self.assertNotIn(k, a)
        by = {t["n"]: t for t in a["tracks"]}
        for t in a["tracks"]:
            self.assertEqual(t["key"], "f:%d" % t["n"])
            self.assertNotIn("file", t)
        self.assertEqual(by[1]["source"], {"format": "FLAC", "rate": 44100, "bits": 16, "channels": 2})
        self.assertEqual((by[1]["remoteMode"], by[1]["remotePlayable"]), ("orig", True))
        self.assertEqual((by[2]["remoteMode"], by[2]["source"]["format"]), ("orig", "MP3"))
        self.assertEqual((by[3]["remoteMode"], by[3]["source"]["format"], by[3]["source"]["bits"]), ("convert", "DSF", 1))
        self.assertEqual(by[3]["source"]["rate"], 2822400)
        self.assertEqual((by[4]["remoteMode"], by[4]["source"]["channels"]), ("convert", 6))
        self.assertEqual((by[5]["remoteMode"], by[5]["source"]["channels"]), ("orig", 2))
        self.assertEqual(by[6]["remoteMode"], "convert")
        S.DR.ffmpeg = None
        a = self.jget("/api/album/" + self.one)
        self.assertEqual([t["remotePlayable"] for t in a["tracks"]], [True, True, False, False, True, False])
        d = self.jget("/api/album/" + self.ids["Disc Album"])
        self.assertEqual(d["tracks"], [])
        self.assertNotIn("file", d["discs"][0])
        self.assertEqual([(t["key"], t["remotePlayable"]) for t in d["discs"][0]["tracks"]], [("d0:1", False), ("d0:2", False)])
        self.assertNotIn(self.music, json.dumps(a))                       # no folder of this machine in the answer

    def test_same_json_as_the_page_apart_from_the_remote_flavour(self):
        page = S.album_detail(S.LIB.album(self.one))
        remote = self.jget("/api/album/" + self.one)
        for k in ("id", "title", "artist", "year", "format", "tags", "cover", "count"):
            if k in page:
                self.assertEqual(remote.get(k), page[k], k)
        self.assertEqual([t["title"] for t in remote["tracks"]], [t["title"] for t in page["tracks"]])
        self.assertIn("customCover", page)               # the page's own flavour is untouched

    def test_cover_artist_tracks_favorites_history_info_lyrics(self):
        r, body = self.get("/api/cover/" + self.one + "?s=600")
        self.assertEqual((r.status, r.getheader("Content-Type")), (200, "image/jpeg"))
        etag = r.getheader("ETag")
        r, body = self.get("/api/cover/" + self.one, {"If-None-Match": etag})
        self.assertEqual((r.status, body), (304, b""))
        self.assertEqual(self.get("/api/cover/" + self.ids["Disc Album"])[0].status, 404)       # no cover file
        lib = self.jget("/api/library")
        artist = next(a for a in lib["artists"] if a["name"] == "Alpha")
        info = self.jget("/api/artist/" + artist["id"])
        self.assertEqual(info["albums"], [self.one])
        self.assertEqual(self.get("/api/artist/" + artist["id"] + "/image")[0].status, 404)       # none known, nothing fetched
        self.assertEqual(self.jget("/api/artist/%s/appears-on" % artist["id"]), {"ids": []})
        rows = self.jget("/api/tracks")["tracks"]
        self.assertEqual(len(rows), 6 + 2 + 1)
        self.assertTrue(all(len(r) == 7 and r[6] in (0, 1) for r in rows))            # a last bit: can this server stream it
        S.DR.ffmpeg = None
        S.LIB.gen += 1
        flags = {(r[0], r[1], r[2]): r[6] for r in self.jget("/api/tracks")["tracks"]}
        self.assertEqual(flags[(self.one, -1, 1)], 1)                                  # a stereo FLAC plays as it is
        self.assertEqual(flags[(self.one, -1, 4)], 0)                                  # a 6-channel file needs ffmpeg
        self.assertEqual([v for k, v in flags.items() if k[1] >= 0], [0, 0])           # so does a disc image
        S.FAVORITES.items = [self.one]
        self.assertEqual(self.jget("/api/favorites"), [self.one])
        S.HISTORY.items = [{"album": self.one, "at": 5}]
        self.assertEqual(self.jget("/api/history"), [{"album": self.one, "at": 5}])
        # a lookup is now the server's own, asynchronous (RemoteLookupTests): with the worker held back, nothing is looked up
        # inline and the answers are "pending" (or the cached-only one when limited)
        calls = []
        orig = (S.AlbumInfo.get, S.Artists.get, S.Lyrics.get, S.RemoteLookup.submit)
        S.RemoteLookup.submit = classmethod(lambda cls, key, dev, fn: calls.append(key) or "limited")
        try:
            info = self.jget("/api/album/%s/info" % self.one)
            self.assertEqual((info["tagged"], info.get("notCached")), (False, True))
            self.assertTrue(self.jget("/api/artist/" + artist["id"]).get("notCached"))
            self.assertEqual(self.jget("/api/lyrics?album=%s&track=1" % self.one), {"found": False, "notCached": True})
        finally:
            S.RemoteLookup.submit = orig[3]
        self.assertEqual([k[0] for k in calls], ["album", "artist", "lyrics"])
        self.assertEqual(self.get("/api/lyrics?album=zzz&track=1")[0].status, 404)
        self.assertEqual(self.get("/api/lyrics?album=%s&track=x" % self.one)[0].status, 400)

    def test_page_and_fonts(self):
        r, body = self.get("/", {"Accept-Encoding": "gzip"})
        self.assertEqual((r.status, r.getheader("Content-Encoding")), (200, "gzip"))
        self.assertIn(b"<html", gzip.decompress(body))
        etag = r.getheader("ETag")
        self.assertEqual(self.get("/index.html", {"If-None-Match": etag})[0].status, 304)
        self.assertEqual(self.get("/manifest.webmanifest")[0].getheader("Content-Type"), "application/manifest+json")
        self.assertEqual(self.get("/icon.png")[0].getheader("Content-Type"), "image/png")
        fonts = sorted(os.listdir(os.path.join(os.path.dirname(HERE), "fonts")))
        woff = [f for f in fonts if f.endswith(".woff2")][0]
        r, body = self.get("/fonts/" + woff)
        self.assertEqual((r.status, r.getheader("Content-Type")), (200, "font/woff2"))
        for bad in ("OFL-inter.txt", "nope.woff2", "..%2fserver.py", "%2e%2e/server.py", "..", "a/b.woff2"):
            r, body = self.get("/fonts/" + bad)
            self.assertEqual((r.status, body), (404, b""), bad)

    def test_unknown_ids_and_shapes(self):
        for path in ("/api/album/000000000000", "/api/album/000000000000/info", "/api/artist/000000000000",
                     "/api/artist/000000000000/image", "/api/cover/000000000000"):
            self.assertEqual(self.get(path)[0].status, 404, path)
        for path in ("/api/album/" + self.one.upper(), "/api/album/short", "/api/album/" + self.one + "/", "/api/album/" + self.one + "x",
                     "/api/cover/t123", "/api/cover/" + self.one + "/x", "/api/album/../library", "/api/album/%2e%2e/library"):
            r, body = self.get(path)
            self.assertEqual((r.status, body), (404, b""), path)

    def test_every_page_path_that_is_not_remote_is_an_empty_404(self):
        """Every literal path the page's own server answers (its source is read), except the ones the remote port offers."""
        src = open(S.__file__).read()
        handler = src[src.index("class Handler(BaseHTTPRequestHandler):"):]
        paths = set(re.findall(r'"(/(?:api|pi|sendPushMsg|fonts)[^"\s%]*)"', handler))
        paths |= {"/api/album/%s/%s" % (self.one, x) for x in ("edit", "cover", "identify", "tagcover", "covers")}
        paths |= {"/api/artist/%s/%s" % (self.one, x) for x in ("candidates", "tidal", "tidal/candidates", "choose", "refresh", "photo")}
        paths |= {"/api/tidal/status", "/api/cover/t9", "/pi/tidal/x", "/api/radio/stations", "/api/pi/cover/x", "/api/roon/cover/x",
                  "/api/tv/img/kbd.png", "/api/jb/file/x", "/api/queue/play", "/api/player/setup", "/api/oppo-patch/manifest"}
        allowed = {p for (_m, p) in S.RemoteHandler.ROUTES}
        paths = sorted(p for p in paths if p not in allowed and not p.endswith("/") and p != "/fonts/")
        self.assertGreater(len(paths), 60)
        for path in paths:
            for method in ("GET", "POST"):
                self.c.request(method, path, body=b"{}" if method == "POST" else None, headers={"Content-Type": "application/json"})
                r = self.c.getresponse()
                body = r.read()
                self.assertEqual((r.status, body), (404, b""), (method, path))
                if r.getheader("Connection") == "close":
                    self.c = self.phone.conn(self.port)

    def test_methods_other_than_get_on_read_paths_are_refused(self):
        for method in ("POST", "PUT", "DELETE"):
            self.c.request(method, "/api/library", body=b"{}")
            r = self.c.getresponse()
            self.assertEqual((r.status, r.read()), (405, b""))
            self.c = self.phone.conn(self.port)

    def test_a_revoked_device_gets_nothing(self):
        self.jget("/api/library")
        self.remote.admin("POST", "/api/remote/device/%s/revoke" % self.paired["deviceId"], {})
        with self.assertRaises((http.client.HTTPException, OSError)):
            self.get("/api/library")


class LimitTests(ApiBase):
    def test_burst_then_limited_then_refilled(self):
        srv = self.remote.server
        srv.limiter = S.RemoteLimiter(self.clock, 2.0, 5.0)
        codes = [self.get("/api/favorites")[0].status for _ in range(7)]
        self.assertEqual(codes, [200] * 5 + [429] * 2)
        r, body = self.get("/api/favorites")
        self.assertEqual(json.loads(body), {"error": "rate_limited"})
        self.assertEqual(r.getheader("Retry-After"), "1")
        self.clock.t += 1.0
        self.assertEqual(self.get("/api/favorites")[0].status, 200)
        self.assertEqual(self.get("/api/favorites")[0].status, 200)
        self.assertEqual(self.get("/api/favorites")[0].status, 429)

    def test_default_budget_takes_a_grid_of_covers(self):
        for _ in range(150):
            self.assertEqual(self.get("/api/cover/" + self.one)[0].status, 200)

    def test_header_and_body_caps(self):
        self.c.request("GET", "/api/favorites", headers={"X-%d" % i: "v" for i in range(60)})
        r = self.c.getresponse()
        r.read()
        self.assertEqual(r.status, 431)
        c = self.phone.conn(self.port)
        c.request("GET", "/api/favorites", headers={"X-Long": "a" * 9000})
        with self.assertRaises((http.client.HTTPException, OSError)):
            c.getresponse().read()
        c = self.phone.conn(self.port)
        c.request("POST", "/r/v1/played", body=b"x" * 70000, headers={"Content-Type": "application/json"})
        try:
            r = c.getresponse()
            r.read()
            self.assertEqual(r.status, 413)
        except (http.client.HTTPException, OSError):
            pass                                            # the server may close before the sender has finished
        c = self.phone.conn(self.port)
        c.putrequest("POST", "/r/v1/played")
        c.putheader("Content-Length", "abc")
        c.endheaders()
        self.assertEqual(c.getresponse().status, 400)


class OriginalStreamTests(ApiBase):
    def stream(self, key, query="q=orig", headers=None, album=None):
        return self.get("/r/v1/stream/%s/%s?%s" % (album or self.one, key, query), headers)

    def file_bytes(self, name):
        return open(os.path.join(self.music, "Alpha", "Album One (2020)", name), "rb").read()

    def test_whole_file_and_headers(self):
        r, body = self.stream("f:1")
        data = self.file_bytes("01 One.flac")
        self.assertEqual((r.status, body), (200, data))
        self.assertEqual(r.getheader("Content-Type"), "audio/flac")
        self.assertEqual(r.getheader("Accept-Ranges"), "bytes")
        self.assertEqual(r.getheader("Content-Length"), str(len(data)))
        self.assertEqual([r.getheader(h) for h in ("X-Source-Format", "X-Source-Rate", "X-Source-Bits", "X-Source-Channels", "X-Delivered")],
                         ["FLAC", "44100", "16", "2", "orig"])
        for key, name, ctype in (("f:2", "02 Two.mp3", "audio/mpeg"), ("f:5", "05 Five.wav", "audio/wav")):
            r, body = self.stream(key)
            self.assertEqual((r.status, body, r.getheader("Content-Type")), (200, self.file_bytes(name), ctype), key)
        self.assertEqual(self.stream("f%3A1")[1], data)                       # an encoded colon

    def test_ranges(self):
        data = self.file_bytes("01 One.flac")
        n = len(data)
        for rng, want, line in (("bytes=0-9", data[:10], "0-9/%d" % n), ("bytes=1000-1999", data[1000:2000], "1000-1999/%d" % n),
                                ("bytes=-10", data[-10:], "%d-%d/%d" % (n - 10, n - 1, n)),
                                ("bytes=%d-" % (n - 5), data[-5:], "%d-%d/%d" % (n - 5, n - 1, n)),
                                ("bytes=%d-%d" % (n - 3, n + 100), data[-3:], "%d-%d/%d" % (n - 3, n - 1, n))):
            r, body = self.stream("f:1", headers={"Range": rng})
            self.assertEqual((r.status, body), (206, want), rng)
            self.assertEqual(r.getheader("Content-Range"), "bytes " + line)
            self.assertEqual(r.getheader("Content-Length"), str(len(want)))
        for rng in ("bytes=%d-" % n, "bytes=%d-%d" % (n + 5, n + 9), "bytes=50-10"):
            r, body = self.stream("f:1", headers={"Range": rng})
            self.assertEqual((r.status, body, r.getheader("Content-Range")), (416, b"", "bytes */%d" % n), rng)
        r, body = self.stream("f:1", headers={"Range": "bytes=0-1,5-6"})      # several ranges: the whole file
        self.assertEqual((r.status, body), (200, data))
        r, body = self.stream("f:1", headers={"Range": "garbage"})
        self.assertEqual(r.status, 200)

    def test_not_found_conflicts_and_bad_requests(self):
        for path in ("/r/v1/stream/%s/f:99" % self.one, "/r/v1/stream/%s/d5:1" % self.one, "/r/v1/stream/%s/d0:1" % self.one,
                     "/r/v1/stream/000000000000/f:1", "/r/v1/stream/%s/f:0" % self.one):
            self.assertEqual(self.get(path)[0].status, 404, path)
        for path in ("/r/v1/stream/%s/f:1?q=lossless" % self.one, "/r/v1/stream/%s/f:1?q=../../etc/passwd" % self.one,
                     "/r/v1/stream/%s/f:1?t=abc" % self.one, "/r/v1/stream/%s/f:1?t=-5" % self.one, "/r/v1/stream/%s/f:1?t=1e9" % self.one):
            r, body = self.get(path)
            self.assertEqual((r.status, json.loads(body)), (400, {"error": "bad_request"}), path)
        S.DR.ffmpeg = FFMPEG
        r, body = self.get("/r/v1/stream/%s/d0:1?q=orig" % self.ids["Disc Album"])         # not a real disc image
        self.assertEqual((r.status, json.loads(body)), (500, {"error": "convert_failed"}))
        self.assertEqual(self.get("/r/v1/stream/%s/d0:9" % self.ids["Disc Album"])[0].status, 404)
        d = self.jget("/api/album/" + self.ids["Disc Album"])
        self.assertEqual(d["discs"][0]["tracks"][0]["key"], "d0:1")

    def test_traversal_attempts_never_reach_a_file(self):
        outside = os.path.join(TMP, "outside-secret.flac")
        fake_flac(outside, seed=9)
        folder = os.path.join(self.music, "Alpha", "Album One (2020)")
        link = os.path.join(folder, "07 Seven.flac")
        os.symlink(outside, link)                         # a file in the library that points outside the music folder
        try:
            artists, albums, problems = {}, {}, []
            S.LIB._scan_artist("", "Alpha", os.path.join(self.music, "Alpha"), artists, albums, problems)
            album = albums[self.one]
            self.assertIn("07 Seven.flac", [t["file"] for t in album["tracks"]])
            with S.LIB.lock:
                saved, S.LIB.albums[self.one] = S.LIB.albums[self.one], album
            try:
                self.assertEqual(self.get("/r/v1/stream/%s/f:7" % self.one)[0].status, 404)
                self.assertEqual(self.stream("f:1")[0].status, 200)
            finally:
                with S.LIB.lock:
                    S.LIB.albums[self.one] = saved
        finally:
            os.remove(link)
        a = self.one
        attempts = ["/r/v1/stream/../../etc/passwd", "/r/v1/stream/%s/../../../etc/passwd" % a, "/r/v1/stream/%s/f:1/../f:2" % a,
                    "/r/v1/stream/%s/%%2e%%2e%%2f%%2e%%2e%%2fetc%%2fpasswd" % a, "/r/v1/stream/%2e%2e%2f%2e%2e%2fetc/passwd/f:1",
                    "/r/v1/stream/%s/f:1%%00.flac" % a, "/r/v1/stream/%s/f:1;x" % a, "/r/v1/stream/%s//f:1" % a, "/r/v1/stream//f:1",
                    "/r/v1/stream/%s/Alpha/Album%%20One%%20(2020)/01%%20One.flac" % a, "/r/v1/stream/%s/..%%5cf:1" % a,
                    "/r/v1/stream/Alpha/f:1", "/r/v1/stream/%s/f:1/" % a, "/r/v1/stream/%s/F:1" % a, "/r/v1/stream/%s/f:+1" % a,
                    "/r/v1/stream/%s/f:1234" % a, "/r/v1/stream/%s/f:-1" % a]
        for path in attempts:
            r, body = self.get(path)
            self.assertIn(r.status, (400, 404), path)
            self.assertNotIn(b"root:", body, path)
            if r.getheader("Connection") == "close":
                self.c = self.phone.conn(self.port)

    def test_every_track_is_one_connection_of_many(self):
        for _ in range(5):
            self.assertEqual(self.stream("f:1", headers={"Range": "bytes=0-99"})[0].status, 206)    # keep-alive, same connection


@unittest.skipUnless(FFMPEG, "no ffmpeg here")
class ConversionTests(ApiBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.media = os.path.join(TMP, "media-m2")
        os.makedirs(cls.media, exist_ok=True)
        cls.surround = os.path.join(cls.media, "surround.flac")
        cls.dsf = os.path.join(cls.media, "dsd.dsf")
        subprocess.run([FFMPEG, "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
                        "-af", "pan=5.1|c0=c0|c1=0.5*c0|c2=0.7*c0|c3=0.1*c0|c4=0.3*c0|c5=0.3*c0", "-sample_fmt", "s16", cls.surround], check=True)
        make_dsf(cls.dsf, 0.3, 0.4)
        folder = os.path.join(cls.music, "Alpha", "Album One (2020)")
        shutil.copy(cls.surround, os.path.join(folder, "04 Four.flac"))
        shutil.copy(cls.dsf, os.path.join(folder, "03 Three.dsf"))
        artists, albums, problems = {}, {}, []
        S.LIB._scan_artist("", "Alpha", os.path.join(cls.music, "Alpha"), artists, albums, problems)
        S.LIB.albums[cls.one] = albums[cls.one]
        S.LIB._tracks = None

    def setUp(self):
        super().setUp()
        S.DR.ffmpeg = FFMPEG

    def decode_info(self, body, tail=()):
        path = os.path.join(self.tmp, "out.flac")
        open(path, "wb").write(body)
        r = subprocess.run([FFMPEG, "-nostdin", "-i", path, "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True)
        peak = re.search(r"max_volume: (-?[\d.]+) dB", r.stderr)
        secs = re.findall(r"time=(\d+):(\d+):([\d.]+)", r.stderr)[-1]
        return S.flac_info(io.BytesIO(body[4:])), float(peak.group(1)), int(secs[0]) * 3600 + int(secs[1]) * 60 + float(secs[2])

    def test_multichannel_flac_becomes_stereo_flac(self):
        r, body = self.get("/r/v1/stream/%s/f:4?q=orig" % self.one)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("Content-Type"), "audio/flac")
        self.assertEqual(r.getheader("Transfer-Encoding"), "chunked")
        self.assertIsNone(r.getheader("Content-Length"))
        self.assertEqual(r.getheader("X-Delivered"), "flac")
        self.assertEqual([r.getheader(h) for h in ("X-Source-Format", "X-Source-Rate", "X-Source-Bits", "X-Source-Channels")], ["FLAC", "48000", "16", "6"])
        self.assertAlmostEqual(float(r.getheader("X-Duration")), 3.0, 1)
        info, peak, secs = self.decode_info(body)
        self.assertEqual((info["channels"], info["rate"], info["bits"]), (2, 48000, 16))
        self.assertAlmostEqual(secs, 3.0, 1)
        self.assertLess(peak, -0.5)                                   # the downmix leaves headroom
        self.assertGreater(peak, -20)
        self.assertEqual(self.jget("/api/album/" + self.one)["tracks"][3]["remoteMode"], "convert")

    def test_seek_restarts_ffmpeg(self):
        r, body = self.get("/r/v1/stream/%s/f:4?q=orig&t=1.5" % self.one)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader("X-Start"), "1.500")
        _info, _peak, secs = self.decode_info(body)
        self.assertAlmostEqual(secs, 1.5, 1)

    def test_dsd_becomes_24_bit_88k_with_gain(self):
        r, body = self.get("/r/v1/stream/%s/f:3?q=orig" % self.one)
        self.assertEqual(r.status, 200)
        self.assertEqual([r.getheader(h) for h in ("X-Source-Format", "X-Source-Rate", "X-Source-Bits", "X-Source-Channels")], ["DSF", "2822400", "1", "2"])
        info, peak, secs = self.decode_info(body)
        self.assertEqual((info["channels"], info["rate"], info["bits"]), (2, 88200, 24))
        self.assertAlmostEqual(secs, 0.3, 1)
        # a sine at 40 % modulation: -8 dBFS from the decoder, +6 dB of gain -> about -2 dBFS, under the limiter's ceiling
        self.assertTrue(-3.2 < peak < -0.2, peak)

    def test_unindexed_format_is_probed(self):
        shutil.copy(self.surround, os.path.join(self.music, "Alpha", "Album One (2020)", "06 Six.ape"))     # not an APE, but ffmpeg reads it
        r, body = self.get("/r/v1/stream/%s/f:6?q=orig" % self.one)
        self.assertEqual(r.status, 200, body[:100])
        self.assertEqual(r.getheader("X-Source-Channels"), "6")
        self.assertEqual(self.decode_info(body)[0]["channels"], 2)

    def test_garbage_gives_a_clean_500(self):
        folder = os.path.join(self.music, "Alpha", "Album One (2020)")
        open(os.path.join(folder, "06 Six.ape"), "wb").write(b"MAC " + bytes(2000))
        r, body = self.get("/r/v1/stream/%s/f:6?q=orig" % self.one)
        self.assertEqual((r.status, json.loads(body)), (500, {"error": "convert_failed"}))
        self.assertEqual(self.remote.server.streams.live(), [])


class ConvertLimitTests(ApiBase):
    """The conversion's plumbing with a process that never ends (no ffmpeg needed)."""
    ENDLESS = [sys.executable, "-c", "import sys,time\nf=open(sys.argv[1],'wb',buffering=0)\nwhile True:\n f.write(b'x'*65536); time.sleep(0.005)"]

    def setUp(self):
        super().setUp()
        S.DR.ffmpeg = "fake-ffmpeg"
        self._args = S.remote_convert_args
        S.remote_convert_args = lambda plan, start=0.0, ffmpeg=None, out=None, **kw: self.ENDLESS + [out]

    def tearDown(self):
        S.remote_convert_args = self._args
        for p in self.remote.server.streams.live():
            p.kill()
        super().tearDown()

    def open_stream(self, phone_conn=None):
        c = phone_conn or self.phone.conn(self.port)
        self._n = getattr(self, "_n", 0) + 1                # a different start each time: every stream is its own run
        c.request("GET", "/r/v1/stream/%s/f:4?q=orig&t=%d" % (self.one, self._n))
        r = c.getresponse()
        return c, r

    def wait(self, cond, secs=8):
        end = time.time() + secs
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.05)
        return cond()

    def test_ffmpeg_is_killed_when_the_client_leaves(self):
        c, r = self.open_stream()
        self.assertEqual(r.status, 200)
        r.read(1000)
        procs = self.remote.server.streams.live()
        self.assertEqual(len(procs), 1)
        c.close()
        self.assertTrue(self.wait(lambda: procs[0].poll() is not None), "ffmpeg still running")
        self.assertTrue(self.wait(lambda: self.remote.server.streams.slots == []))

    def test_a_client_that_vanishes_while_ffmpeg_is_quiet_is_noticed(self):
        S.remote_convert_args = lambda plan, start=0.0, ffmpeg=None, out=None, **kw: [
            sys.executable, "-c", "import sys,time\nopen(sys.argv[1],'wb',buffering=0).write(b'x'*100)\ntime.sleep(120)", out]
        c, r = self.open_stream()
        self.assertEqual(r.read(100), b"x" * 100)
        procs = self.remote.server.streams.live()
        t0 = time.time()
        c.sock.shutdown(socket.SHUT_WR)               # no TLS close notify: only a FIN reaches the server
        self.assertTrue(self.wait(lambda: procs[0].poll() is not None, 5), "ffmpeg still running")
        self.assertLess(time.time() - t0, 3)

    def test_revoked_device_is_cut_mid_stream(self):
        c, r = self.open_stream()
        r.read(1000)
        procs = self.remote.server.streams.live()
        code, _ = self.remote.admin("POST", "/api/remote/device/%s/revoke" % self.paired["deviceId"], {})
        self.assertEqual(code, 200)
        self.assertTrue(self.wait(lambda: procs[0].poll() is not None), "ffmpeg survived the revocation")
        with self.assertRaises((http.client.HTTPException, OSError)):
            for _ in range(2000):
                if not r.read(65536):
                    raise OSError("closed")
        self.assertTrue(self.wait(lambda: self.remote.server.streams.slots == []))

    def test_limits_per_device_and_total(self):
        self.remote.server.max_per_ip = 20
        opened = [self.open_stream() for _ in range(2)]
        self.assertTrue(all(r.status == 200 for _c, r in opened))
        c3, r3 = self.open_stream()
        self.assertEqual(r3.status, 429)
        self.assertEqual(json.loads(r3.read()), {"error": "busy"})
        self.assertEqual(r3.getheader("Retry-After"), "2")
        # another device takes the total to 4, a fifth is refused whoever asks
        extra = []
        for i in range(2):
            ph = Phone(tempfile.mkdtemp(dir=TMP))
            _c, payload = self.remote.admin("POST", "/api/remote/pairing/start", {}, None, "192.168.1.5:8098")
            self.assertEqual(ph.pair(payload, name="Second %d" % i)[0], 200)
            extra.append(ph)
        a = [self.open_stream(extra[0].conn(self.port)) for _ in range(2)]
        self.assertTrue(all(r.status == 200 for _c, r in a))
        c5, r5 = self.open_stream(extra[1].conn(self.port))
        self.assertEqual(r5.status, 429)
        self.assertEqual(len(self.remote.server.streams.live()), 4)
        for c, _r in opened + a:
            c.close()
        self.assertTrue(self.wait(lambda: self.remote.server.streams.slots == []))
        c6, r6 = self.open_stream()
        self.assertEqual(r6.status, 200)
        c6.close()

    def test_no_ffmpeg_is_a_503_and_originals_still_play(self):
        S.DR.ffmpeg = None
        r, body = self.get("/r/v1/stream/%s/f:4?q=orig" % self.one)
        self.assertEqual((r.status, json.loads(body)), (503, {"error": "no_ffmpeg"}))
        self.assertEqual(self.get("/r/v1/stream/%s/f:1?q=orig" % self.one)[0].status, 200)
        self.assertEqual(self.jget("/r/v1/hello")["ffmpeg"], False)


class NativeEndpointTests(ApiBase):
    def post(self, path, obj, headers=None, raw=None):
        h = {"Content-Type": "application/json"} | (headers or {})
        self.c.request("POST", path, body=raw if raw is not None else json.dumps(obj), headers=h)
        r = self.c.getresponse()
        body = r.read()
        return r.status, (json.loads(body) if body else None)

    def test_hello_describes_the_server(self):
        h = self.jget("/r/v1/hello")
        self.assertEqual(h["levels"], ["orig"] if not h["ffmpeg"] else S.remote_levels_available(h["capabilities"]))
        self.assertIsInstance(h["ffmpeg"], bool)
        self.assertEqual(h["features"]["browse"], True)
        self.assertEqual(h["features"]["convert"], h["ffmpeg"])
        self.assertEqual(h["features"]["sacd"], bool(h["ffmpeg"] and h["capabilities"]["dsd"]))
        self.assertEqual(h["limits"], {"convertPerDevice": 2, "convertTotal": 4, "prepareItems": 4})
        self.assertEqual(sorted(h["endpoints"]), ["lan", "wan", "wan6"])
        self.assertEqual((h["endpoints"]["wan"], h["endpoints"]["wan6"]), (None, None))

    def test_played_feeds_the_history_once(self):
        at = int(time.time()) - 100
        body = {"album": self.one, "key": "f:1", "at": at, "seconds": 61.5}
        self.assertEqual(self.post("/r/v1/played", body), (200, {"ok": True, "recorded": True}))
        self.assertEqual(self.jget("/api/history"), [{"album": self.one, "at": at}])
        self.assertEqual(self.post("/r/v1/played", body), (200, {"ok": True, "recorded": False}))         # idempotent
        self.assertEqual(self.jget("/api/history"), [{"album": self.one, "at": at}])
        plain = self.ids["Plain"]
        self.post("/r/v1/played", {"album": plain, "key": "f:1", "at": at + 10, "seconds": 5})
        self.post("/r/v1/played", {"album": self.one, "key": "f:2", "at": at - 50, "seconds": 5})         # older than what is there
        self.assertEqual([h["album"] for h in self.jget("/api/history")], [plain, self.one])
        self.post("/r/v1/played", {"album": self.one, "key": "f:2", "at": at + 50, "seconds": 5})
        self.assertEqual([(h["album"], h["at"]) for h in self.jget("/api/history")], [(self.one, at + 50), (plain, at + 10)])
        self.assertEqual(self.post("/r/v1/played", {"album": self.ids["Disc Album"], "key": "d0:2", "at": at, "seconds": 5})[0], 200)

    def test_played_is_schema_checked(self):
        at = int(time.time()) - 10
        good = {"album": self.one, "key": "f:1", "at": at, "seconds": 3}
        for bad in ({**good, "extra": 1}, {k: v for k, v in good.items() if k != "seconds"}, {**good, "album": "nope"},
                    {**good, "album": "0" * 12}, {**good, "key": "f:99"}, {**good, "key": "../x"}, {**good, "at": "now"},
                    {**good, "at": True}, {**good, "at": 1.5}, {**good, "seconds": -1}, {**good, "seconds": 1e9}, {**good, "seconds": "3"},
                    {**good, "at": at + 100000}, {**good, "at": 5}, [1, 2], "x", None):
            status, obj = self.post("/r/v1/played", bad)
            self.assertIn(status, (400, 404), bad)
        self.assertEqual(self.post("/r/v1/played", None, raw=b"{not json")[0], 400)
        self.assertEqual(self.post("/r/v1/played", good, headers={"Content-Type": "text/plain"})[0], 400)
        self.assertEqual(self.jget("/api/history"), [])
        self.assertEqual(self.post("/r/v1/played", good)[0], 200)

    def test_played_is_rate_limited(self):
        at = int(time.time()) - 10
        codes = [self.post("/r/v1/played", {"album": self.one, "key": "f:1", "at": at + i, "seconds": 1})[0] for i in range(63)]
        self.assertEqual(codes[:60], [200] * 60)
        self.assertEqual(codes[60:], [429] * 3)

    def test_folders_and_playlists_are_read_only_and_match_the_page(self):
        folders = self.jget("/api/folders")
        self.assertEqual(folders, S.library_folders())
        rows = folders["folders"]
        self.assertEqual(sorted(r["album"] for r in rows), sorted(S.LIB.albums))
        self.assertTrue(all(set(r) == {"dir", "album"} and "\\" not in r["dir"] and not r["dir"].startswith("/") for r in rows))
        self.assertEqual(rows, sorted(rows, key=lambda r: (r["dir"].casefold(), r["album"])))
        self.assertEqual(next(r["dir"] for r in rows if r["album"] == self.one), S.LIB.album(self.one)["dir"].replace(os.sep, "/"))
        self.assertEqual(self.jget("/api/playlists"), {"playlists": [], "soon": ["listen_later"]})
        h = self.jget("/r/v1/hello")["features"]
        self.assertTrue(h["folders"] and h["playlists"])
        for path in ("/api/folders", "/api/playlists"):
            self.c.request("POST", path, body="{}", headers={"Content-Type": "application/json"})
            r = self.c.getresponse()
            r.read()
            self.assertEqual(r.status, 405, path)

    def test_favorite_toggles_idempotently_like_the_page(self):
        plain = self.ids["Plain"]
        before = list(S.FAVORITES.get())
        self.assertEqual(self.post("/r/v1/favorite", {"album": plain, "on": True}), (200, {"ok": True, "favorite": True, "changed": True}))
        self.assertEqual(S.FAVORITES.get()[0], plain)                                                      # an added album goes first
        self.assertEqual(self.jget("/api/favorites")[0], plain)
        self.assertEqual(self.post("/r/v1/favorite", {"album": plain, "on": True}), (200, {"ok": True, "favorite": True, "changed": False}))
        self.assertEqual(S.FAVORITES.get().count(plain), 1)
        self.assertEqual(self.post("/r/v1/favorite", {"album": plain, "on": False}), (200, {"ok": True, "favorite": False, "changed": True}))
        self.assertEqual(self.post("/r/v1/favorite", {"album": plain, "on": False}), (200, {"ok": True, "favorite": False, "changed": False}))
        self.assertEqual(S.FAVORITES.get(), [i for i in before if i != plain])
        self.assertTrue(self.jget("/r/v1/hello")["features"]["favorite"])

    def test_later_toggles_idempotently_and_is_listed_newest_first(self):
        S.LATER.items = []
        plain, one = self.ids["Plain"], self.one
        self.assertEqual(self.post("/r/v1/later", {"album": plain, "on": True}), (200, {"ok": True, "later": True, "changed": True}))
        self.assertEqual(self.post("/r/v1/later", {"album": one, "on": True}), (200, {"ok": True, "later": True, "changed": True}))
        self.assertEqual(self.jget("/api/later"), [one, plain])                                            # newest first
        self.assertEqual(self.post("/r/v1/later", {"album": plain, "on": True})[1]["changed"], False)
        self.assertEqual(self.jget("/api/later"), [one, plain])
        self.assertEqual(self.post("/r/v1/later", {"album": plain, "on": False})[1]["changed"], True)
        self.assertEqual(self.post("/r/v1/later", {"album": plain, "on": False})[1]["changed"], False)
        self.assertEqual(self.jget("/api/later"), [one])
        self.assertTrue(self.jget("/r/v1/hello")["features"]["later"])
        S.LATER.items = []

    def test_later_is_schema_checked(self):
        S.LATER.items = []
        good = {"album": self.one, "on": True}
        for bad in ({**good, "extra": 1}, {"album": self.one}, {**good, "album": "nope"}, {**good, "on": 1}, [1], None):
            self.assertEqual(self.post("/r/v1/later", bad)[0], 400, bad)
        self.assertEqual(self.post("/r/v1/later", {"album": "0" * 12, "on": True})[0], 404)
        self.assertEqual(self.post("/r/v1/later", good, headers={"Content-Type": "text/plain"})[0], 400)
        self.assertEqual(S.LATER.get(), [])

    def test_a_played_album_leaves_listen_later(self):
        S.LATER.items = []
        a, b = self.ids["Plain"], self.one
        S.later_set(a, True)
        S.later_set(b, True)
        added = {x["album"]: x["at"] for x in S.LATER.get()}
        self.assertEqual(self.post("/r/v1/played", {"album": a, "key": "f:1", "at": added[a] - 100, "seconds": 5})[0], 200)   # from before it was added: stays
        self.assertEqual(S.later_ids().count(a), 1)
        S.remember_played(a)                                # playback started now: leaves
        self.assertEqual(S.later_ids(), [b])
        self.assertEqual(self.post("/r/v1/played", {"album": b, "key": "f:1", "at": int(time.time()) + 5, "seconds": 5})[0], 200)   # a phone's report after it was added: leaves
        self.assertEqual(S.later_ids(), [])

    def test_favorite_is_schema_checked_and_rate_limited(self):
        good = {"album": self.one, "on": True}
        before = list(S.FAVORITES.get())
        for bad in ({**good, "extra": 1}, {"album": self.one}, {"on": True}, {**good, "album": "nope"}, {**good, "album": 5},
                    {**good, "on": 1}, {**good, "on": "true"}, {**good, "on": None}, [1], "x", None):
            self.assertEqual(self.post("/r/v1/favorite", bad)[0], 400, bad)
        self.assertEqual(self.post("/r/v1/favorite", {"album": "0" * 12, "on": True})[0], 404)
        self.assertEqual(self.post("/r/v1/favorite", None, raw=b"{no")[0], 400)
        self.assertEqual(self.post("/r/v1/favorite", good, headers={"Content-Type": "text/plain"})[0], 400)
        self.assertEqual(S.FAVORITES.get(), before)
        codes = [self.post("/r/v1/favorite", {"album": self.one, "on": i % 2 == 0})[0] for i in range(63)]
        self.assertEqual(codes[:59], [200] * 59)                       # 60 a minute, one went to the unknown album's 404
        self.assertEqual(codes[59:], [429] * 4)

    def test_diag_is_stored_logged_and_schema_checked(self):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            status, obj = self.post("/r/v1/diag", {"kind": "crash", "text": "java.lang.Boom\n\tat x.y(Z.java:1)\x1b[31m\nfake: 2026 line"})
        self.assertEqual((status, obj), (200, {"ok": True}))
        self.assertIn("remote diag from", buf.getvalue())
        self.assertIn("java.lang.Boom", buf.getvalue())
        self.assertNotIn("\x1b", buf.getvalue())
        folder = os.path.join(self.remote.server.registry.dir, "diag")
        files = os.listdir(folder)
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].endswith("-crash.txt"))
        self.assertEqual(oct(os.stat(os.path.join(folder, files[0])).st_mode & 0o777), "0o600")
        self.assertIn("at x.y(Z.java:1)", open(os.path.join(folder, files[0])).read())
        for bad in ({"kind": "crash"}, {"kind": "other", "text": "x"}, {"kind": "log", "text": ""}, {"kind": "log", "text": 5},
                    {"kind": "log", "text": "x", "extra": 1}, {"kind": "log", "text": "x" * (16 * 1024 + 1)}, [1], "x", None):
            self.assertEqual(self.post("/r/v1/diag", bad)[0], 400, bad)
        self.assertEqual(self.post("/r/v1/diag", None, raw=b"{no")[0], 400)
        self.assertEqual(self.post("/r/v1/diag", {"kind": "log", "text": "x"}, headers={"Content-Type": "text/plain"})[0], 400)
        self.assertEqual(self.post("/r/v1/diag", {"kind": "log", "text": "x" * (16 * 1024)})[0], 200)      # exactly the limit

    def test_diag_text_cannot_forge_a_log_line(self):
        import io, contextlib
        buf = io.StringIO()
        text = "ok\n2026-01-01 00:00:00 remote: paired \"Evil\" from 1.2.3.4\r2026-01-01 remote: revoked\u2028remote: x\x85y\nlast"
        with contextlib.redirect_stdout(buf):
            self.assertEqual(self.post("/r/v1/diag", {"kind": "log", "text": text})[0], 200)
        lines = buf.getvalue().rstrip("\n").split("\n")
        self.assertTrue(lines[0].endswith("log:") or "remote diag from" in lines[0])
        self.assertGreater(len(lines), 3)
        self.assertTrue(all(ln.startswith("  | ") for ln in lines[1:]), lines)         # nothing of the phone's starts a line of the log
        self.assertFalse(any("\r" in ln or "\u2028" in ln or "\x85" in ln for ln in lines))

    def test_diag_with_a_lone_surrogate_is_a_400_not_a_crash(self):
        for raw in (b'{"kind": "log", "text": "\\ud800"}', b'{"kind": "log", "text": "a\\udfffb"}'):
            self.assertEqual(self.post("/r/v1/diag", None, raw=raw)[0], 400, raw)
        self.assertEqual(self.post("/r/v1/diag", {"kind": "log", "text": "fine \u00e9"})[0], 200)

    def test_diag_pruning_drops_the_oldest_whatever_the_device(self):
        folder = os.path.join(self.remote.server.registry.dir, "diag")
        os.makedirs(folder, exist_ok=True)
        old_keep = S.RemoteHandler.DIAG_KEEP
        S.RemoteHandler.DIAG_KEEP = 3
        try:
            for i, name in enumerate(("zzzz-20200101-000000-crash.txt", "aaaa-20200102-000000-crash.txt", "mmmm-20200103-000000-log.txt",
                                      "bbbb-20200104-000000-log.txt")):        # the device ids sort against the age
                p = os.path.join(folder, name)
                open(p, "w").write("x")
                os.utime(p, (1000000 + i * 100, 1000000 + i * 100))
            with __import__("contextlib").redirect_stdout(__import__("io").StringIO()):
                self.assertEqual(self.post("/r/v1/diag", {"kind": "log", "text": "new"})[0], 200)
            left = sorted(os.listdir(folder))
            self.assertEqual(len(left), 3)
            self.assertNotIn("zzzz-20200101-000000-crash.txt", left)           # the oldest went, not the one sorting first
            self.assertNotIn("aaaa-20200102-000000-crash.txt", left)
            self.assertIn("bbbb-20200104-000000-log.txt", left)
            self.assertTrue(any(n.endswith("-log.txt") and n[:8].isdigit() for n in left))     # the new one: timestamp first
        finally:
            S.RemoteHandler.DIAG_KEEP = old_keep

    def test_diag_is_rate_limited_per_device(self):
        with __import__("contextlib").redirect_stdout(__import__("io").StringIO()):
            codes = [self.post("/r/v1/diag", {"kind": "log", "text": "n%d" % i})[0] for i in range(7)]
        self.assertEqual(codes, [200] * 5 + [429] * 2)

    def test_now_is_a_trimmed_read_only_summary(self):
        self.assertEqual(self.jget("/r/v1/now"), {"state": None, "kind": None, "playing": False})
        old = S.PI

        class FakePi:
            def status(inner):
                return {"state": "PLAY", "title": "One", "track": 1, "tracks": 3, "position": 12.5, "duration": 200.0,
                        "now": {"album": self_one, "mode": "mpd", "player": "pi"}, "album": {"id": self_one, "title": "Album One", "artist": "Alpha", "cover": True},
                        "chain": {"secret": 1}, "denon": {"x": 1}, "volume": {"x": 1}, "signal": "FLAC"}
        self_one = self.one
        S.PI = FakePi()
        S.RemoteNow.view = None
        try:
            v = self.jget("/r/v1/now")
        finally:
            S.PI = old
            S.RemoteNow.view = None
        self.assertEqual(v, {"state": "PLAY", "playing": True, "kind": "library", "album": self.one, "title": "One", "artist": "Alpha",
                             "albumTitle": "Album One", "track": 1, "tracks": 3, "elapsed": 12.5, "duration": 200.0})
        self.assertEqual(self.post("/r/v1/now", {})[0], 405)


# ------------------------------------------------------------------------------------------------ review fixes

class RemoteLookupTests(ApiBase):
    def setUp(self):
        super().setUp()
        S.RemoteLookup.idle()
        S.RemoteLookup.buckets.clear()
        S.RemoteLookup.failed.clear()
        S.RemoteLookup.now = staticmethod(self.clock)
        self.saved = (S.Lyrics.get, S.AlbumInfo.get, S.Artists.get, S.Covers._get)
        self.gate = threading.Event()
        self.calls = []

    def tearDown(self):
        self.gate.set()
        S.RemoteLookup.idle()
        S.Lyrics.get, S.AlbumInfo.get, S.Artists.get, S.Covers._get = self.saved
        S.RemoteLookup.now = staticmethod(time.time)
        S.RemoteLookup.buckets.clear()
        shutil.rmtree(S.Lyrics.DIR, ignore_errors=True)
        super().tearDown()

    def fake_lyrics(self, album, disc, n):
        self.calls.append(("lyrics", n))
        self.gate.wait(5)
        os.makedirs(S.Lyrics.DIR, exist_ok=True)
        track = S.Lyrics.describe(album, disc, n)
        with open(os.path.join(S.Lyrics.DIR, "%s-f-%d.json" % (album["id"], n)), "w") as f:
            json.dump({"found": True, "title": track["title"], "plain": "la la", "synced": None, "source": "LRCLIB"}, f)
        return {"found": True}

    def test_lyrics_are_looked_up_by_the_server_and_polled(self):
        S.Lyrics.get = classmethod(lambda cls, a, d, n: self.fake_lyrics(a, d, n))
        url = "/api/lyrics?album=%s&track=1" % self.one
        self.assertEqual(self.jget(url), {"found": False, "pending": True})
        self.assertEqual(self.jget(url), {"found": False, "pending": True})        # still running: one lookup, not two
        self.gate.set()
        self.assertTrue(S.RemoteLookup.idle())
        r = self.jget(url)
        self.assertEqual((r["found"], r["plain"]), (True, "la la"))
        self.assertEqual(len(self.calls), 1)

    def test_a_failed_lookup_is_not_repeated_for_a_while(self):
        S.Lyrics.get = classmethod(lambda cls, a, d, n: self.calls.append(n) or {"error": "lyrics_unreachable"})
        url = "/api/lyrics?album=%s&track=1" % self.one
        self.jget(url)
        S.RemoteLookup.idle()
        self.assertEqual(self.jget(url), {"found": False})                          # neutral: nothing found
        self.assertEqual(self.jget(url), {"found": False})
        self.assertEqual(self.calls, [1])
        self.clock.t += S.RemoteLookup.FAIL_TTL + 1
        self.assertEqual(self.jget(url), {"found": False, "pending": True})          # tried again later
        S.RemoteLookup.idle()
        self.assertEqual(self.calls, [1, 1])

    def test_album_info_and_artist_bio_are_pending_then_answered(self):
        def album_get(album, refresh=False, release=None):
            self.gate.wait(5)
            self.calls.append("album")
            return {"about": {}}
        S.AlbumInfo.get = classmethod(lambda cls, album: album_get(album))
        S.Artists.get = classmethod(lambda cls, artist: self.calls.append("artist") or {"name": artist["name"]})
        lib = self.jget("/api/library")
        artist = next(a for a in lib["artists"] if a["name"] == "Alpha")
        for path in (S.Artists.path(artist["id"]), S.AlbumInfo.path(self.one) if hasattr(S.AlbumInfo, "path") else ""):      # another test may have kept them
            if path and os.path.exists(path):
                os.remove(path)
        info = self.jget("/api/album/%s/info" % self.one)
        self.assertTrue(info["pending"])
        self.assertNotIn("notCached", info)
        self.gate.set()
        S.RemoteLookup.idle()
        self.assertEqual(self.calls.count("album"), 1)
        a = self.jget("/api/artist/" + artist["id"])
        self.assertTrue(a.get("pending"))
        S.RemoteLookup.idle()
        self.assertEqual(self.calls.count("artist"), 1)

    def test_one_lookup_at_a_time(self):
        running, peak = [0], [0]
        lock = threading.Lock()

        def slow(cls, album, disc, n):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.05)
            with lock:
                running[0] -= 1
            return {"found": False}
        S.Lyrics.get = classmethod(slow)
        for n in (1, 2, 3, 4):
            self.jget("/api/lyrics?album=%s&track=%d" % (self.one, n))
        S.RemoteLookup.idle()
        self.assertEqual(peak[0], 1)

    def test_a_device_bucket_then_the_cached_answer(self):
        S.Lyrics.get = classmethod(lambda cls, a, d, n: self.calls.append(n) or {"found": False})
        burst = S.RemoteLookup.DEVICE[0]
        seen = []
        for n in range(1, 7):                                   # 6 tracks of the album
            seen.append(self.jget("/api/lyrics?album=%s&track=%d" % (self.one, n)))
            S.RemoteLookup.idle()
        self.assertEqual(len(self.calls), min(6, burst))
        S.RemoteLookup.buckets.clear()
        S.RemoteLookup.failed.clear()
        # the bucket of this device is empty: a lookup is refused, the cached-only answer comes back
        S.RemoteLookup.buckets[self.paired["deviceId"]] = [0.0, self.clock()]
        self.calls.clear()
        r = self.jget("/api/lyrics?album=%s&track=2" % self.one)
        self.assertEqual(r, {"found": False, "notCached": True})
        self.assertEqual(self.calls, [])
        self.clock.t += 16                                       # a token is back
        self.assertTrue(self.jget("/api/lyrics?album=%s&track=2" % self.one).get("pending"))

    def test_the_whole_port_has_a_bucket_too(self):
        S.Lyrics.get = classmethod(lambda cls, a, d, n: {"found": False})
        S.RemoteLookup.buckets[None] = [0.0, self.clock()]
        self.assertEqual(S.RemoteLookup.submit(("x", 1), "dev-a", lambda: None), "limited")
        self.assertEqual(S.RemoteLookup.submit(("x", 1), "dev-b", lambda: None), "limited")
        self.clock.t += 5
        self.assertEqual(S.RemoteLookup.submit(("x", 1), "dev-b", lambda: None), "pending")
        S.RemoteLookup.idle()

    def test_no_wording_about_opening_it_at_home(self):
        page = open(os.path.join(os.path.dirname(HERE), "index.html"), encoding="utf-8").read()
        self.assertNotIn("once at home", page)
        self.assertNotIn("une fois à la maison", page)
        self.assertNotIn("not_cached", page)


class ReviewFixTests(ApiBase):
    def test_eight_keep_alive_connections_and_the_ninth_is_refused(self):
        conns = []
        try:
            for _ in range(8):
                c = self.phone.conn(self.port)
                c.request("GET", "/r/v1/hello")
                self.assertEqual(c.getresponse().read() and 200, 200)
                conns.append(c)
            time.sleep(0.3)
            ninth = socket.create_connection(("127.0.0.1", self.port), 5)
            ninth.settimeout(3)
            self.assertEqual(ninth.recv(10), b"")
            ninth.close()
            for c in conns:                                   # all still alive and answering
                c.request("GET", "/r/v1/hello")
                self.assertEqual(c.getresponse().status, 200)
        finally:
            for c in conns:
                c.close()

    def test_other_methods_never_run_a_route(self):
        S.HISTORY.items = []
        body = json.dumps({"album": self.one, "key": "f:1", "at": int(time.time()), "seconds": 30})
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"):
            for path in ("/r/v1/played", "/api/library", "/r/v1/hello"):
                c = self.phone.conn(self.port)
                c.request(method, path, body=None if method == "HEAD" else body, headers={"Content-Type": "application/json"})
                r = c.getresponse()
                self.assertEqual((r.status, r.read()), (405, b""), (method, path))
                c.close()
            c = self.phone.conn(self.port)
            c.request(method, "/nope")
            r = c.getresponse()
            self.assertEqual((r.status, r.read()), (404, b""))
            c.close()
        self.assertEqual(S.HISTORY.items, [])

    def test_album_view_has_no_file_names_or_edit_flag(self):
        a = self.jget("/api/album/" + self.ids["Disc Album"])
        self.assertNotIn("edited", a)
        self.assertEqual([d["name"] for d in a["discs"]], ["Disc 1"])
        self.assertNotIn("disc.iso", json.dumps(a))

    def test_library_is_an_allow_list_and_hello_hides_the_host_name(self):
        lib = self.jget("/api/library")
        for k in ("error", "scanProgress", "radioCountry", "audioFiles", "enriching", "version"):
            self.assertNotIn(k, lib)
        self.assertEqual(sorted(set(lib) - {"artists", "composers", "albums"}),
                         ["configured", "denon", "pi", "queueStreams", "radio", "remote", "scannedAt", "scanning"])
        h = self.jget("/r/v1/hello")
        self.assertNotEqual(h["server"]["name"], socket.gethostname())
        self.assertTrue(h["server"]["name"].startswith("OPPO Music "))
        self.assertEqual(h["server"]["name"], self.jget("/r/v1/hello")["server"]["name"])

    def test_images_outside_the_known_folders_or_not_images_are_not_sent(self):
        album = S.LIB.album(self.one)
        outside = os.path.join(TMP, "secret.jpg")
        open(outside, "wb").write(b"\xff\xd8secret")
        link = os.path.join(self.music, "Alpha", "Album One (2020)", "link.jpg")
        os.symlink(outside, link)
        old = album["cover"]
        try:
            album["cover"] = os.path.relpath(link, self.music)
            S.Thumbs.PIL = None                              # no thumbnail: the raw file would be the answer
            r, body = self.get("/api/cover/" + self.one)
            self.assertEqual(r.status, 404, body[:40])
            txt = os.path.join(self.music, "Alpha", "Album One (2020)", "cover.txt")
            open(txt, "w").write("not an image")
            album["cover"] = os.path.relpath(txt, self.music)
            self.assertEqual(self.get("/api/cover/" + self.one)[0].status, 404)
            album["cover"] = old
            self.assertEqual(self.get("/api/cover/" + self.one)[0].status, 200)
        finally:
            album["cover"] = old
            os.remove(link)

    def test_a_track_outside_the_music_folder_is_not_probed_or_played(self):
        outside = os.path.join(TMP, "outside.mp3")
        open(outside, "wb").write(b"ID3" + bytes(300))
        album = S.LIB.album(self.one)
        name = "02 Two.mp3"
        real = os.path.join(self.music, "Alpha", "Album One (2020)", name)
        keep = open(real, "rb").read()
        probes = []
        orig = S.RemoteProbe.get
        S.RemoteProbe.get = classmethod(lambda cls, path: probes.append(path) or {})
        try:
            os.remove(real)
            os.symlink(outside, real)
            self.assertEqual(self.get("/r/v1/stream/%s/f:2" % self.one)[0].status, 404)
            a = self.jget("/api/album/" + self.one)
            t2 = next(t for t in a["tracks"] if t["n"] == 2)
            self.assertFalse(t2["remotePlayable"])
        finally:
            S.RemoteProbe.get = orig
            os.remove(real)
            open(real, "wb").write(keep)
        self.assertEqual(probes, [])

    def test_every_request_is_charged_even_a_404(self):
        self.remote.server.limiter = S.RemoteLimiter(self.clock, 1.0, 3.0)
        codes = [self.get("/nope")[0].status for _ in range(4)]
        self.assertEqual(codes, [404, 404, 404, 429])

    def test_library_and_tracks_are_serialized_once_per_generation(self):
        calls = []
        orig = S.LIB.summary
        S.LIB.summary = lambda: calls.append(1) or orig()
        try:
            r1, b1 = self.get("/api/library")
            r2, b2 = self.get("/api/library")
            self.assertEqual((len(calls), b1, r1.getheader("ETag")), (1, b2, r2.getheader("ETag")))
            S.LIB.gen += 1
            self.get("/api/library")
            self.assertEqual(len(calls), 2)
        finally:
            S.LIB.summary = orig
        r, _ = self.get("/api/tracks")
        self.assertEqual(self.get("/api/tracks", {"If-None-Match": r.getheader("ETag")})[0].status, 304)

    def test_the_gzip_memo_is_locked(self):
        self.assertTrue(hasattr(self.remote.server.gzip_lock, "acquire"))
        errors = []

        def hit():
            try:
                c = self.phone.conn(self.port)
                for _ in range(5):
                    c.request("GET", "/api/library", headers={"Accept-Encoding": "gzip"})
                    r = c.getresponse()
                    r.read()
                    if r.status != 200:
                        errors.append(r.status)
                c.close()
            except Exception as ex:
                errors.append(repr(ex))
        ts = [threading.Thread(target=hit) for _ in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(errors, [])


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
