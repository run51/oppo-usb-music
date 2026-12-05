"""Remote access from the Internet (milestone 3): the router automation against local fakes only.
A fake UPnP IGD (HTTP SOAP plus an SSDP responder on 127.0.0.1) and a fake NAT-PMP/PCP responder: no packet ever leaves
this machine and no real router, NAS or phone is involved.
Run: python3 -I server/tests/test_router.py"""
import http.server
import json
import os
import re
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="oum-router-test-")
os.environ.update(DATA_DIR=os.path.join(TMP, "data"), MUSIC_ROOT=os.path.join(TMP, "music"))
os.makedirs(os.environ["MUSIC_ROOT"], exist_ok=True)
sys.path.insert(0, os.path.dirname(HERE))
import server as S            # noqa: E402

HOST = "10.0.0.208"        # what the mapping's internal client is (the host's LAN address in the deployment)
PORT, PAIR = 8101, 8102
PUBLIC = "8.8.4.4"            # any address Python calls global: it is only text in the fake's answers


def soap_reply(action, svc, fields):
    inner = "".join("<%s>%s</%s>" % (k, v, k) for k, v in fields.items())
    return ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
            '<s:Body><u:%sResponse xmlns:u="%s">%s</u:%sResponse></s:Body></s:Envelope>' % (action, svc, inner, action)).encode()


def fault(code, text="x"):
    return ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault><faultcode>s:Client</faultcode>'
            '<faultstring>UPnPError</faultstring><detail><UPnPError xmlns="urn:schemas-upnp-org:control-1-0"><errorCode>%d</errorCode>'
            '<errorDescription>%s</errorDescription></UPnPError></detail></s:Fault></s:Body></s:Envelope>' % (code, text)).encode()


class FakeIGD:
    """A router's UPnP IGD: description, SOAP control and a unicast SSDP responder, all on 127.0.0.1."""
    def __init__(self, version=2, ext_ip=PUBLIC, permanent_only=False, deny=False, v6=False, port_match=False, conflict_all=False,
                 ssdp=True, location=None, ctl_host=None):
        self.version, self.ext_ip = version, ext_ip
        self.permanent_only, self.deny, self.v6, self.port_match, self.conflict_all = permanent_only, deny, v6, port_match, conflict_all
        self.maps = {}                       # external port -> entry (TCP only)
        self.calls = []                      # (action, args)
        self.pinholes = {}
        self.lock = threading.Lock()
        self.svc = "urn:schemas-upnp-org:service:WANIPConnection:%d" % version
        self.svc6 = "urn:schemas-upnp-org:service:WANIPv6FirewallControl:1"
        self.foreign(55000, "10.0.0.50", 55000, "Roon")
        self.foreign(8096, "10.0.0.208", 8096, "Emby")
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = fake.description().encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                action = self.headers["SOAPAction"].strip('"').split("#")[1]
                svc = self.headers["SOAPAction"].strip('"').split("#")[0]
                args = {e.tag.rsplit("}", 1)[-1]: (e.text or "") for e in ET.fromstring(data).iter() if len(e) == 0}
                code, body = fake.act(action, svc, args)
                self.send_response(code)
                self.send_header("Content-Type", "text/xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.http_port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.location = location or "http://127.0.0.1:%d/desc.xml" % self.http_port
        self.ctl_host = ctl_host
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.udp.settimeout(0.2)
        self.ssdp_port = self.udp.getsockname()[1]
        self.searches = 0
        self.alive = True
        if ssdp:
            threading.Thread(target=self.serve_ssdp, daemon=True).start()

    def serve_ssdp(self):
        while self.alive:
            try:
                data, addr = self.udp.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            if data.startswith(b"M-SEARCH"):
                self.searches += 1
                st = re.search(rb"ST: (\S+)", data).group(1).decode()
                reply = ("HTTP/1.1 200 OK\r\nCACHE-CONTROL: max-age=120\r\nST: %s\r\nUSN: uuid:fake::%s\r\nEXT:\r\nSERVER: Fake MiniUPnPd/2.3.8\r\n"
                         "LOCATION: %s\r\n\r\n" % (st, st, self.location)).encode()
                self.udp.sendto(reply, addr)

    def description(self):
        ctl = self.ctl_host or ""
        v6 = ('<service><serviceType>%s</serviceType><controlURL>/ctl/IP6FCtl</controlURL></service>' % self.svc6) if self.v6 else ""
        return ('<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device><deviceType>urn:schemas-upnp-org:device:InternetGatewayDevice:%d</deviceType>'
                '<serviceList>%s</serviceList><deviceList><device><deviceType>urn:schemas-upnp-org:device:WANDevice:1</deviceType><deviceList><device>'
                '<deviceType>urn:schemas-upnp-org:device:WANConnectionDevice:1</deviceType><serviceList><service><serviceType>%s</serviceType>'
                '<controlURL>%s/ctl/IPConn</controlURL></service></serviceList></device></deviceList></device></deviceList></device></root>'
                % (self.version, v6, self.svc, ctl))

    def foreign(self, ext, client, port, desc):
        self.maps[ext] = {"client": client, "port": str(port), "desc": desc, "lease": "0"}

    def mine(self):
        return {e: m for e, m in self.maps.items() if m["desc"] == S.ROUTER_DESCRIPTION}

    def act(self, action, svc, a):
        with self.lock:
            self.calls.append((action, dict(a)))
            if action == "GetExternalIPAddress":
                return 200, soap_reply(action, svc, {"NewExternalIPAddress": self.ext_ip})
            if action == "GetSpecificPortMappingEntry":
                m = self.maps.get(int(a["NewExternalPort"]))
                if not m:
                    return 500, fault(714, "NoSuchEntryInArray")
                return 200, soap_reply(action, svc, {"NewInternalPort": m["port"], "NewInternalClient": m["client"], "NewEnabled": "1",
                                                     "NewPortMappingDescription": m["desc"], "NewLeaseDuration": m["lease"]})
            if action in ("AddPortMapping", "AddAnyPortMapping"):
                if self.deny:
                    return 500, fault(606, "Action not authorized")
                ext = int(a["NewExternalPort"])
                if self.permanent_only and a["NewLeaseDuration"] != "0":
                    return 500, fault(725, "OnlyPermanentLeasesSupported")
                if action == "AddAnyPortMapping":
                    while ext in self.maps and self.maps[ext]["desc"] != a["NewPortMappingDescription"]:
                        ext += 1000
                elif self.port_match and ext != int(a["NewInternalPort"]):
                    return 500, fault(724, "SamePortValuesRequired")
                elif self.conflict_all or (ext in self.maps and (self.maps[ext]["client"], self.maps[ext]["port"], self.maps[ext]["desc"])
                                           != (a["NewInternalClient"], a["NewInternalPort"], a["NewPortMappingDescription"])):
                    return 500, fault(718, "ConflictInMappingEntry")
                self.maps[ext] = {"client": a["NewInternalClient"], "port": a["NewInternalPort"], "desc": a["NewPortMappingDescription"],
                                  "lease": a["NewLeaseDuration"]}
                return 200, soap_reply(action, svc, {"NewReservedPort": ext} if action == "AddAnyPortMapping" else {})
            if action == "DeletePortMapping":
                if int(a["NewExternalPort"]) not in self.maps:
                    return 500, fault(714)
                del self.maps[int(a["NewExternalPort"])]
                return 200, soap_reply(action, svc, {})
            if action == "GetFirewallStatus":
                return 200, soap_reply(action, svc, {"FirewallEnabled": "1", "InboundPinholeAllowed": "1"})
            if action == "AddPinhole":
                uid = len(self.pinholes) + 7
                self.pinholes[uid] = dict(a)
                return 200, soap_reply(action, svc, {"UniqueID": uid})
            if action == "UpdatePinhole":
                return (200, soap_reply(action, svc, {})) if int(a["UniqueID"]) in self.pinholes else (500, fault(702))
            if action == "DeletePinhole":
                self.pinholes.pop(int(a["UniqueID"]), None)
                return 200, soap_reply(action, svc, {})
            return 500, fault(401)

    def count(self, action):
        return sum(1 for c, _ in self.calls if c == action)

    def close(self):
        self.alive = False
        self.httpd.shutdown()
        self.httpd.server_close()
        self.udp.close()


class FakePmp:
    """UDP 5351 of a router: NAT-PMP (RFC 6886) and PCP v2 MAP (RFC 6887)."""
    def __init__(self, pmp=True, pcp=True, ext_ip=PUBLIC, taken=()):
        self.pmp, self.pcp, self.ext_ip, self.taken = pmp, pcp, ext_ip, set(taken)
        self.maps = {}                       # internal port -> (external port, nonce or None)
        self.log = []
        self.epoch = 1000
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.alive = True
        threading.Thread(target=self.serve, daemon=True).start()

    def assign(self, want):
        return want if want not in self.taken else want + 1000

    def serve(self):
        while self.alive:
            try:
                d, addr = self.sock.recvfrom(1100)
            except socket.timeout:
                continue
            except OSError:
                return
            r = self.answer(d)
            if r:
                self.sock.sendto(r, addr)

    def answer(self, d):
        if d[0] == 0:
            if not self.pmp:
                return None
            if d[1] == 0:
                self.log.append(("pmp-addr",))
                return struct.pack(">BBHI", 0, 128, 0, self.epoch) + socket.inet_aton(self.ext_ip)
            _, _, _, iport, want, life = struct.unpack(">BBHHHI", d[:12])
            self.log.append(("pmp-map", iport, want, life))
            if life == 0:
                self.maps.pop(iport, None)
                return struct.pack(">BBHIHHI", 0, 130, 0, self.epoch, iport, 0, 0)
            ext = self.maps.get(iport, (self.assign(want), None))[0]
            self.maps[iport] = (ext, None)
            return struct.pack(">BBHIHHI", 0, 130, 0, self.epoch, iport, ext, life)
        if d[0] == 2:
            if not self.pcp:
                return struct.pack(">BBHI", 0, 128, 1, self.epoch)           # a NAT-PMP-only router: unsupported version
            life = struct.unpack(">I", d[4:8])[0]
            nonce = d[24:36]
            iport, want = struct.unpack(">HH", d[40:44])
            self.log.append(("pcp-map", iport, want, life, nonce.hex()))
            if life == 0:
                if self.maps.get(iport, (0, None))[1] == nonce:
                    del self.maps[iport]
                ext = 0
            else:
                ext = self.maps.get(iport, (self.assign(want), nonce))[0]
                self.maps[iport] = (ext, nonce)
            return (struct.pack(">BBBBII", 2, 0x81, 0, 0, life, self.epoch) + b"\0" * 12 + nonce + struct.pack(">B3xHH", 6, iport, ext)
                    + b"\0" * 10 + b"\xff\xff" + socket.inet_aton(self.ext_ip))
        return None

    def close(self):
        self.alive = False
        self.sock.close()


def make_router(igd=None, pmp=None, port=PORT, want=None, order=("igd", "pcp", "natpmp"), **kw):
    return S.Router(HOST, port, ["127.0.0.1"], want_port=want, forbidden=[PAIR], ssdp_port=igd.ssdp_port if igd else 9, pmp_port=pmp.port if pmp else 9,
                    multicast=None, timeout=0.6, udp_wait=0.05, order=order, **kw)


class Fakes(unittest.TestCase):
    def setUp(self):
        self.fakes = []

    def tearDown(self):
        for f in self.fakes:
            f.close()

    def igd(self, **kw):
        f = FakeIGD(**kw)
        self.fakes.append(f)
        return f

    def pmp(self, **kw):
        f = FakePmp(**kw)
        self.fakes.append(f)
        return f


class IgdTests(Fakes):
    def test_add_verify_renew_and_delete_leave_other_mappings_alone(self):
        igd = self.igd()
        before = {e: dict(m) for e, m in igd.maps.items()}
        r = make_router(igd)
        m = r.open()
        self.assertEqual((m["method"], m["port"], m["external_ip"], m["lease"]), ("igd", PORT, PUBLIC, 3600))
        mine = igd.mine()
        self.assertEqual(list(mine), [PORT])
        self.assertEqual(mine[PORT], {"client": HOST, "port": str(PORT), "desc": "OPPO USB Music remote", "lease": "3600"})
        self.assertGreaterEqual(igd.count("GetSpecificPortMappingEntry"), 1)              # it checked before and after
        m2, remapped = r.renew()
        self.assertFalse(remapped)
        r.close()
        self.assertEqual(igd.maps, before)                                                  # exactly what was there before
        self.assertEqual([a for c, a in igd.calls if c == "DeletePortMapping"], [{"NewRemoteHost": "", "NewExternalPort": str(PORT), "NewProtocol": "TCP"}])

    def test_wanipconnection_v1(self):
        igd = self.igd(version=1)
        m = make_router(igd).open()
        self.assertEqual(m["port"], PORT)
        self.assertEqual(igd.count("AddAnyPortMapping"), 0)

    def test_a_taken_port_gives_another_and_the_owner_is_never_touched(self):
        igd = self.igd()
        igd.foreign(PORT, "10.0.0.77", 9000, "Somebody else's")
        before = dict(igd.maps[PORT])
        r = make_router(igd)
        m = r.open()
        self.assertNotEqual(m["port"], PORT)
        self.assertGreaterEqual(m["port"], 20000)
        self.assertNotIn(m["port"], (PORT, PAIR))
        self.assertEqual(igd.maps[PORT], before)
        r.close()
        self.assertEqual(igd.maps[PORT], before)
        self.assertNotIn(m["port"], igd.maps)

    def test_same_port_mapped_by_a_person_is_not_ours_either(self):
        igd = self.igd()
        igd.foreign(PORT, HOST, PORT, "manual forward")               # same target, other description: not our entry
        r = make_router(igd)
        m = r.open()
        self.assertNotEqual(m["port"], PORT)
        r.close()
        self.assertEqual(igd.maps[PORT]["desc"], "manual forward")

    def test_v2_asks_the_router_when_every_chosen_port_conflicts(self):
        igd = self.igd()
        orig = igd.act

        def act(action, svc, a):
            if action == "AddPortMapping":
                with igd.lock:
                    igd.calls.append((action, dict(a)))
                return 500, fault(718)
            return orig(action, svc, a)
        igd.act = act
        m = make_router(igd).open()
        self.assertEqual(igd.count("AddAnyPortMapping"), 1)
        self.assertIn(m["port"], igd.mine())

    def test_only_permanent_leases_are_retried_with_zero_and_deleted_on_close(self):
        igd = self.igd(permanent_only=True)
        r = make_router(igd)
        m = r.open()
        self.assertTrue(m["permanent"])
        self.assertEqual(igd.mine()[PORT]["lease"], "0")
        r.close()
        self.assertEqual(igd.mine(), {})

    def test_same_port_required(self):
        igd = self.igd(port_match=True)
        m = make_router(igd, want=PORT + 5).open()
        self.assertEqual(m["port"], PORT)

    def test_not_authorized_is_denied_and_nothing_is_stored(self):
        igd = self.igd(deny=True)
        with self.assertRaises(S.RouterError) as cm:
            make_router(igd, order=("igd",)).open()
        self.assertEqual(cm.exception.code, "denied")
        self.assertEqual(igd.mine(), {})

    def test_router_restart_the_mapping_vanishes_and_renew_adds_it_again(self):
        igd = self.igd()
        r = make_router(igd)
        r.open()
        del igd.maps[PORT]                                           # the router rebooted
        ok, ip = r.check()
        self.assertFalse(ok)
        m, remapped = r.renew()
        self.assertTrue(remapped)
        self.assertEqual(list(igd.mine()), [PORT])

    def test_close_never_deletes_an_entry_that_is_no_longer_ours(self):
        igd = self.igd()
        r = make_router(igd)
        r.open()
        igd.foreign(PORT, "10.0.0.99", 1234, "someone replaced it")
        r.close()
        self.assertEqual(igd.count("DeletePortMapping"), 0)
        self.assertEqual(igd.maps[PORT]["desc"], "someone replaced it")

    def test_a_port_taken_while_we_were_away_is_left_alone_on_renew(self):
        igd = self.igd()
        r = make_router(igd)
        r.open()
        igd.foreign(PORT, "10.0.0.99", 1234, "taken")
        m, remapped = r.renew()
        self.assertTrue(remapped)
        self.assertNotEqual(m["port"], PORT)
        self.assertEqual(igd.maps[PORT]["desc"], "taken")

    def test_the_pairing_port_is_never_mapped(self):
        with self.assertRaises(S.RouterError):
            S.Router(HOST, PAIR, ["127.0.0.1"], forbidden=[PAIR])
        igd = self.igd()
        for ext in range(PORT, PORT + 1):
            igd.foreign(ext, "10.0.0.5", 1, "x")
        r = make_router(igd)
        r.open()
        self.assertNotIn(str(PAIR), [m["port"] for m in igd.maps.values()])
        self.assertTrue(all(a.get("NewInternalPort") != str(PAIR) and a.get("NewExternalPort") != str(PAIR) for c, a in igd.calls))

    def test_ssdp_location_must_be_the_answering_address(self):
        igd = self.igd(location="http://10.255.255.1:5000/desc.xml")
        r = make_router(igd, order=("igd",))
        with self.assertRaises(S.RouterError) as cm:
            r.open()
        self.assertEqual(cm.exception.code, "no_answer")
        self.assertEqual(igd.calls, [])

    def test_a_control_url_on_another_host_is_ignored(self):
        igd = self.igd(ctl_host="http://10.255.255.1:5000")
        with self.assertRaises(S.RouterError):
            make_router(igd, order=("igd",)).open()
        self.assertEqual(igd.calls, [])

    def test_description_is_capped(self):
        igd = self.igd()
        igd.description = lambda: "<root>" + "x" * 70000 + "</root>"
        with self.assertRaises(S.RouterError):
            make_router(igd, order=("igd",)).open()

    def test_no_internal_address_is_an_error_not_a_guess(self):
        r = S.Router(None, PORT, ["127.0.0.1"], multicast=None)
        with self.assertRaises(S.RouterError) as cm:
            r.open()
        self.assertEqual(cm.exception.code, "no_address")

    def test_unicast_ssdp_is_what_finds_it(self):
        igd = self.igd()
        make_router(igd).open()
        self.assertGreaterEqual(igd.searches, 1)

    def test_ipv6_pinhole_open_renew_delete(self):
        igd = self.igd(v6=True)
        r = make_router(igd)
        r.open()
        self.assertEqual(r.open_pinhole("2001:db8::5", PORT), "open")
        self.assertEqual(len(igd.pinholes), 1)
        self.assertEqual(list(igd.pinholes.values())[0]["InternalPort"], str(PORT))
        self.assertEqual(r.open_pinhole("2001:db8::5", PORT), "open")
        self.assertEqual((igd.count("AddPinhole"), igd.count("UpdatePinhole")), (1, 1))
        r.close()
        self.assertEqual(igd.pinholes, {})

    def test_no_firewall_control_is_reported(self):
        igd = self.igd()
        r = make_router(igd)
        r.open()
        self.assertEqual(r.open_pinhole("2001:db8::5", PORT), "no_firewall_control")


class PmpTests(Fakes):
    def test_nat_pmp_when_there_is_no_igd_and_no_pcp(self):
        pmp = self.pmp(pcp=False)
        r = make_router(None, pmp)
        m = r.open()
        self.assertEqual((m["method"], m["port"], m["external_ip"]), ("natpmp", PORT, PUBLIC))
        self.assertEqual(pmp.maps, {PORT: (PORT, None)})
        r.renew()
        r.close()
        self.assertEqual(pmp.maps, {})
        self.assertEqual(pmp.log[-1][:2], ("pmp-map", PORT))
        self.assertEqual(pmp.log[-1][3], 0)                         # a delete is a lifetime of 0

    def test_pcp_is_preferred_to_nat_pmp_and_deleted_with_its_nonce(self):
        pmp = self.pmp()
        r = make_router(None, pmp)
        m = r.open()
        self.assertEqual(m["method"], "pcp")
        self.assertEqual(pmp.maps[PORT][0], PORT)
        self.assertFalse([e for e in pmp.log if e[0].startswith("pmp")])
        r.close()
        self.assertEqual(pmp.maps, {})

    def test_the_igd_is_preferred_to_pcp(self):
        igd, pmp = self.igd(), self.pmp()
        self.assertEqual(make_router(igd, pmp).open()["method"], "igd")
        self.assertEqual(pmp.log, [])

    def test_igd_refusing_falls_back_to_pcp(self):
        igd, pmp = self.igd(deny=True), self.pmp()
        self.assertEqual(make_router(igd, pmp).open()["method"], "pcp")

    def test_a_taken_external_port_is_reported_as_assigned(self):
        pmp = self.pmp(taken=[PORT])
        m = make_router(None, pmp).open()
        self.assertEqual(m["port"], PORT + 1000)

    def test_renewal_after_a_router_restart_maps_again(self):
        pmp = self.pmp(pcp=False)
        r = make_router(None, pmp)
        r.open()
        pmp.maps.clear()
        pmp.epoch = 5                                               # restarted: the epoch went back
        m, remapped = r.renew()
        self.assertTrue(remapped)
        self.assertIn(PORT, pmp.maps)

    def test_nobody_answers(self):
        with self.assertRaises(S.RouterError) as cm:
            make_router().open()
        self.assertEqual(cm.exception.code, "no_answer")

    def test_the_pairing_port_is_not_mapped_by_pcp_either(self):
        pmp = self.pmp()
        make_router(None, pmp).open()
        self.assertNotIn(PAIR, pmp.maps)
        self.assertTrue(all(e[1] != PAIR for e in pmp.log if e[0].endswith("map")))


class HelperTests(unittest.TestCase):
    def test_classification(self):
        self.assertEqual([S.router_classify(x) for x in ("8.8.4.4", "100.64.0.1", "100.127.255.254", "100.128.0.1", "10.1.2.3", "192.168.0.9", "172.20.0.1", "169.254.1.1")],
                         ["public", "cgnat", "cgnat", "public", "private", "private", "private", "private"])

    def test_candidates_configured_first_then_the_hosts_lan(self):
        with tempfile.NamedTemporaryFile("w", suffix=".route", delete=False) as f:
            f.write("Iface\tDestination\tGateway\tFlags\n" "eth0\t00000000\t0100000A\t0003\n")
        try:
            self.assertEqual(S.router_default_gateway(f.name), "10.0.0.1")
            c = S.router_candidates("192.168.9.1", "10.0.0.208", f.name)
            self.assertEqual(c, ["192.168.9.1", "10.0.0.1", "10.0.0.254"])
            self.assertEqual(S.router_candidates("", "", f.name), ["10.0.0.1"])
        finally:
            os.remove(f.name)

    def test_the_docker_bridge_is_not_the_router(self):
        with tempfile.NamedTemporaryFile("w", suffix=".route", delete=False) as f:
            f.write("Iface\tDestination\tGateway\tFlags\n" "eth0\t00000000\t010011AC\t0003\n")      # 172.17.0.1
        real = S.os.path.exists
        S.os.path.exists = lambda p: True if p == "/.dockerenv" else real(p)
        try:
            self.assertEqual(S.router_candidates("", "10.0.0.208", f.name), ["10.0.0.1", "10.0.0.254"])
        finally:
            S.os.path.exists = real
            os.remove(f.name)

    def test_global_ipv6_skips_temporary_deprecated_and_local(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write("20010db8000000000000000000000005 02 40 00 00 eth0\n"       # stable global (documentation prefix: not global to Python)
                    "2a0123450000000000000000000000aa 02 40 00 00 eth0\n"
                    "2a0123450000000000000000000000bb 02 40 00 01 eth0\n"       # temporary
                    "2a0123450000000000000000000000cc 02 40 00 20 eth0\n"       # deprecated
                    "fe800000000000000000000000000001 02 40 20 80 eth0\n"       # link local
                    "00000000000000000000000000000001 01 80 10 80 lo\n")
        try:
            self.assertEqual(S.remote_global_ipv6(f.name), ["2a01:2345::aa"])
        finally:
            os.remove(f.name)


def reach_for(igd=None, pmp=None, now=time.time, record=None, **cfg):
    config = dict(autoopen=True, gateways=["127.0.0.1"], public_host="", ipv6=False, internal=HOST)
    config.update(cfg)
    reach = S.RemoteReach(PORT, PAIR, lambda: config, record, lambda internal, port, gws, forbidden, logf:
                          S.Router(internal, port, gws, forbidden=forbidden, ssdp_port=igd.ssdp_port if igd else 9,
                                   pmp_port=pmp.port if pmp else 9, multicast=None, timeout=0.6, udp_wait=0.05, logf=logf),
                          now)
    return reach, config


class ReachTests(Fakes):
    def test_public_address_is_internet_and_gives_a_wan_endpoint(self):
        igd = self.igd()
        reach, _ = reach_for(igd)
        reach.cycle()
        st = reach.status()
        self.assertEqual((st["mode"], st["method"], st["external"], st["port"], st["error"]), ("internet", "igd", PUBLIC, PORT, None))
        self.assertTrue(st["since"] and st["lastRenew"])
        self.assertEqual(reach.endpoints()["wan"], "%s:%d" % (PUBLIC, PORT))
        reach.stop()
        self.assertEqual(igd.mine(), {})

    def test_the_reported_port_is_the_one_the_router_gave(self):
        igd = self.igd()
        igd.foreign(PORT, "10.0.0.77", 9000, "x")
        reach, _ = reach_for(igd)
        reach.cycle()
        port = reach.status()["port"]
        self.assertNotEqual(port, PORT)
        self.assertEqual(reach.endpoints()["wan"], "%s:%d" % (PUBLIC, port))
        reach.stop()

    def test_cgnat_is_detected_and_no_wan_endpoint_is_given(self):
        for ip, problem in (("100.64.7.7", "cgnat"), ("10.0.0.9", "double_nat"), ("192.168.1.1", "double_nat")):
            igd = self.igd(ext_ip=ip)
            reach, _ = reach_for(igd)
            reach.cycle()
            st = reach.status()
            self.assertEqual((st["mode"], st["problem"]), ("cgnat", problem), ip)
            self.assertIsNone(reach.endpoints()["wan"])
            reach.stop()

    def test_a_public_host_overrides_the_endpoint(self):
        igd = self.igd(ext_ip="100.64.7.7")
        reach, _ = reach_for(igd)
        reach.cycle()
        self.assertEqual(reach.endpoints("home.example.org")["wan"], "home.example.org:%d" % PORT)
        reach.stop()

    def test_no_router_answer_is_manual_with_a_reason(self):
        reach, _ = reach_for(None)
        reach.cycle()
        st = reach.status()
        self.assertEqual((st["mode"], st["error"], st["external"]), ("manual", "no_answer", None))
        self.assertIsNone(reach.endpoints()["wan"])
        self.assertGreater(reach.failures, 0)

    def test_denied_is_manual(self):
        igd = self.igd(deny=True)
        reach, _ = reach_for(igd)
        reach.cycle()
        st = reach.status()
        self.assertEqual((st["mode"], st["error"]), ("manual", "denied"))

    def test_the_external_address_changing_is_tracked(self):
        igd = self.igd()
        reach, _ = reach_for(igd)
        reach.cycle()
        v = reach.version
        seen = []
        reach.on_change = seen.append
        igd.ext_ip = "8.8.8.8"
        reach.cycle()
        self.assertEqual(reach.status()["external"], "8.8.8.8")
        self.assertGreater(reach.version, v)
        self.assertTrue(seen)
        self.assertEqual(reach.endpoints()["wan"], "8.8.8.8:%d" % PORT)
        reach.stop()

    def test_a_router_restart_is_noticed_by_the_next_look(self):
        igd = self.igd()
        reach, _ = reach_for(igd)
        reach.cycle()
        del igd.maps[PORT]
        adds = igd.count("AddPortMapping")
        reach.cycle()
        self.assertGreater(igd.count("AddPortMapping"), adds)
        self.assertEqual(list(igd.mine()), [PORT])
        self.assertEqual(reach.status()["mode"], "internet")
        reach.stop()

    def test_the_lease_is_renewed_at_half_of_it(self):
        igd = self.igd()
        t = [1_800_000_000.0]
        reach, _ = reach_for(igd, now=lambda: t[0])
        reach.cycle()
        adds = igd.count("AddPortMapping")
        reach.cycle()
        self.assertEqual(igd.count("AddPortMapping"), adds)            # only looked at
        t[0] += 1900
        reach.cycle()
        self.assertEqual(igd.count("AddPortMapping"), adds + 1)
        reach.stop()

    def test_stop_removes_the_mapping_and_the_record(self):
        igd = self.igd()
        rec = os.path.join(TMP, "router-%d.json" % id(igd))
        reach, _ = reach_for(igd, record=rec)
        reach.cycle()
        self.assertTrue(os.path.exists(rec))
        self.assertEqual(os.stat(rec).st_mode & 0o777, 0o600)
        reach.stop()
        self.assertEqual(igd.mine(), {})
        self.assertFalse(os.path.exists(rec))
        self.assertEqual(igd.maps.keys(), {55000, 8096})

    def test_a_mapping_left_by_a_crash_is_removed_from_its_record(self):
        igd = self.igd()
        rec = os.path.join(TMP, "router-%d.json" % id(igd))
        reach, _ = reach_for(igd, record=rec)
        reach.cycle()
        reach.thread = None
        fresh, _ = reach_for(igd, record=rec)
        self.assertTrue(fresh.cleanup_leftover())
        self.assertEqual(igd.mine(), {})
        self.assertFalse(os.path.exists(rec))
        self.assertEqual(set(igd.maps), {55000, 8096})

    def test_leftover_cleanup_never_removes_a_foreign_entry(self):
        igd = self.igd()
        rec = os.path.join(TMP, "router-%d.json" % id(igd))
        reach, _ = reach_for(igd, record=rec)
        reach.cycle()
        igd.foreign(PORT, "10.0.0.99", 1, "someone else now")
        fresh, _ = reach_for(igd, record=rec)
        fresh.cleanup_leftover()
        self.assertEqual(igd.maps[PORT]["desc"], "someone else now")
        self.assertEqual(igd.count("DeletePortMapping"), 0)

    def test_autoopen_off_sends_nothing_and_releases(self):
        igd = self.igd()
        reach, cfg = reach_for(igd)
        reach.cycle()
        cfg["autoopen"] = False
        calls = len(igd.calls)
        reach.cycle()
        self.assertEqual(igd.mine(), {})
        self.assertEqual(reach.status()["mode"], "manual")
        calls = len(igd.calls)
        reach.cycle()
        self.assertEqual(len(igd.calls), calls)                       # nothing more is sent while it is off
        self.assertEqual(igd.count("AddPortMapping"), 1)

    def test_ipv6_is_reported_and_the_pinhole_only_when_asked(self):
        igd = self.igd(v6=True)
        reach, cfg = reach_for(igd)
        reach.ipv6 = lambda: ["2a01:2345::aa"]
        reach.cycle()
        self.assertEqual(reach.status()["ipv6"], {"address": "2a01:2345::aa", "pinhole": "off"})
        self.assertEqual(igd.pinholes, {})
        self.assertIsNone(reach.endpoints()["wan6"])                   # no pinhole asked: the address is not offered to phones
        cfg["ipv6"] = True
        reach.cycle()
        self.assertEqual(reach.status()["ipv6"]["pinhole"], "open")
        self.assertEqual(len(igd.pinholes), 1)
        self.assertEqual(reach.endpoints()["wan6"], "[2a01:2345::aa]:%d" % PORT)
        reach.stop()
        self.assertEqual(igd.pinholes, {})

    def test_turning_ipv6_off_closes_the_pinhole_and_stops_advertising(self):
        igd = self.igd(v6=True)
        reach, cfg = reach_for(igd, ipv6=True)
        reach.ipv6 = lambda: ["2a01:2345::aa"]
        reach.cycle()
        self.assertEqual(len(igd.pinholes), 1)
        self.assertTrue(reach.endpoints()["wan6"])
        cfg["ipv6"] = False
        reach.cycle()
        self.assertEqual(igd.pinholes, {})                              # closed now, not at the next stop
        self.assertEqual(reach.status()["ipv6"]["pinhole"], "off")
        self.assertIsNone(reach.endpoints()["wan6"])
        cfg["ipv6"] = True
        reach.cycle()
        self.assertEqual(len(igd.pinholes), 1)
        self.assertTrue(reach.endpoints()["wan6"])
        reach.stop()

    def test_a_permanent_mapping_left_by_a_crash_is_removed_at_start_with_remote_on(self):
        igd = self.igd(permanent_only=True)
        rec = os.path.join(TMP, "router-%d.json" % id(igd))
        first, _ = reach_for(igd, record=rec)
        first.cycle()
        first.thread = None                                             # a crash: no stop, the permanent mapping stays
        self.assertEqual(len(igd.mine()), 1)
        self.assertTrue(os.path.exists(rec))
        fresh, _ = reach_for(igd, record=rec)
        fresh.cycle()
        self.assertEqual(igd.count("DeletePortMapping"), 1)             # the recorded one went (it was ours) ...
        self.assertEqual(len(igd.mine()), 1)                            # ... and one is made again
        self.assertEqual(fresh.status()["mode"], "internet")
        fresh.stop()
        self.assertEqual(igd.mine(), {})

    def test_the_start_sweep_leaves_a_foreign_entry_alone(self):
        igd = self.igd()
        rec = os.path.join(TMP, "router-%d.json" % id(igd))
        first, _ = reach_for(igd, record=rec)
        first.cycle()
        first.thread = None
        igd.foreign(PORT, "10.0.0.99", 1, "someone else now")
        fresh, _ = reach_for(igd, record=rec)
        fresh.cycle()
        self.assertEqual(igd.count("DeletePortMapping"), 0)
        self.assertEqual(igd.maps[PORT]["desc"], "someone else now")
        fresh.stop()

    def test_the_thread_opens_the_port_and_stops_cleanly(self):
        igd = self.igd()
        reach, _ = reach_for(igd)
        reach.start()
        for _ in range(100):
            if reach.status()["mode"] == "internet":
                break
            time.sleep(0.05)
        self.assertEqual(reach.status()["mode"], "internet")
        reach.stop()
        self.assertEqual(igd.mine(), {})
        self.assertFalse(reach.thread)


class RemoteIntegration(Fakes):
    """The Remote object with a real listener and a fake router: status, endpoints, settings, disable and reset."""
    def setUp(self):
        super().setUp()
        self.dir = tempfile.mkdtemp(prefix="reg-", dir=TMP)
        self.igd_ = self.igd()
        self.saved = []
        self._orig = (S.save_settings_and_restart, S.save_settings_quiet)
        S.save_settings_and_restart = lambda s: self.saved.append(("restart", s))
        S.save_settings_quiet = lambda s: self.saved.append(("quiet", s))
        igd = self.igd_
        self.remote = S.Remote(self.dir, True, 0, 0, bind="127.0.0.1", autoopen=True, make_router=lambda internal, port, gws, forbidden, logf:
                               S.Router(internal, port, gws, forbidden=forbidden, ssdp_port=igd.ssdp_port, pmp_port=9, multicast=None,
                                        timeout=0.6, udp_wait=0.05, logf=logf))
        self.remote.reach.config = lambda: {"autoopen": self.remote.autoopen, "gateways": ["127.0.0.1"], "public_host": self.remote.public_host,
                                            "ipv6": False, "internal": HOST}
        self.remote.start()
        self.port = self.remote.server.server_address[1]
        self.remote.pairing.main_port = self.port

    def tearDown(self):
        S.save_settings_and_restart, S.save_settings_quiet = self._orig
        self.remote.stop()
        super().tearDown()

    def wait_mode(self, mode):
        for _ in range(200):
            if self.remote.reach.status()["mode"] == mode:
                return
            time.sleep(0.05)
        self.fail("mode %s not reached: %s" % (mode, self.remote.reach.status()))

    def test_status_endpoints_and_the_pairing_payload_carry_the_wan_address(self):
        self.wait_mode("internet")
        code, st = self.remote.admin("GET", "/api/remote", {}, None, "10.0.0.208:8098")
        self.assertEqual(code, 200)
        r = st["reach"]
        self.assertEqual((r["mode"], r["method"], r["external"], r["autoOpen"]), ("internet", "igd", PUBLIC, True))
        self.assertEqual(r["manual"]["port"], self.remote.port)
        self.assertEqual(r["endpoints"]["wan"], "%s:%d" % (PUBLIC, r["port"]))
        code, payload = self.remote.admin("POST", "/api/remote/pairing/start", {}, None, "10.0.0.208:8098")
        self.assertEqual(payload["endpoints"]["wan"], "%s:%d" % (PUBLIC, r["port"]))
        self.assertTrue(payload["endpoints"]["lan"].endswith(":%d" % self.port))
        mapped = {m["port"] for m in self.igd_.mine().values()}
        self.assertEqual(mapped, {str(self.port)})                    # the main port only; the pairing listener is never mapped
        self.assertNotIn(str(payload["pairPort"]), mapped)

    def test_publish_self_test(self):
        self.assertEqual(S.remote_publish_check("127.0.0.1", self.port, self.remote.registry.server_spki()), "ok")
        self.assertEqual(S.remote_publish_check("127.0.0.1", self.port, "00" * 32), "other_server")
        dead = socket.socket()
        dead.bind(("127.0.0.1", 0))
        free = dead.getsockname()[1]
        dead.close()
        self.assertEqual(S.remote_publish_check("127.0.0.1", free, "00" * 32, 0.5), "not_published")

    def test_a_public_host_is_validated_and_becomes_the_wan_endpoint(self):
        self.wait_mode("internet")
        for bad in ("a b", "x" * 300, "http://x", "localhost", "127.0.0.1", "-bad.example"):
            self.assertEqual(self.remote.admin("POST", "/api/remote/reach/settings", {"publicHost": bad}, None)[0], 400, bad)
        self.assertEqual(self.remote.admin("POST", "/api/remote/reach/settings", {"publicHost": "Home.Example.org"}, None)[0], 200)
        self.assertEqual(self.remote.endpoints("10.0.0.208")["wan"], "home.example.org:%d" % self.remote.reach.status()["port"])
        self.assertIn(("quiet", {"remote_public_host": "home.example.org"}), self.saved)

    def test_toggling_auto_open_off_removes_the_mapping_and_on_opens_it(self):
        self.wait_mode("internet")
        self.assertEqual(self.remote.admin("POST", "/api/remote/reach/settings", {"autoOpen": False}, None)[0], 200)
        self.assertEqual(self.igd_.mine(), {})
        st = self.remote.admin("GET", "/api/remote", {}, None)[1]["reach"]
        self.assertEqual((st["mode"], st["autoOpen"]), ("manual", False))
        self.assertEqual(self.remote.admin("POST", "/api/remote/reach/settings", {"autoOpen": "yes"}, None)[0], 400)
        self.remote.admin("POST", "/api/remote/reach/settings", {"autoOpen": True}, None)
        self.wait_mode("internet")
        self.assertEqual(len(self.igd_.mine()), 1)

    def test_disable_and_reset_remove_the_mapping_before_the_restart(self):
        self.wait_mode("internet")
        self.assertEqual(len(self.igd_.mine()), 1)
        self.remote.admin("POST", "/api/remote/disable", {}, None)
        self.assertEqual(self.igd_.mine(), {})
        self.assertEqual(self.saved[-1], ("restart", {"remote_enabled": False}))
        self.remote.reach.start()
        self.wait_mode("internet")
        self.remote.admin("POST", "/api/remote/reset", {}, None)
        self.assertEqual(self.igd_.mine(), {})
        self.assertEqual(set(self.igd_.maps), {55000, 8096})

    def test_stop_is_the_clean_shutdown(self):
        self.wait_mode("internet")
        self.remote.shutdown()
        self.assertEqual(self.igd_.mine(), {})

    def test_refresh_and_a_locked_status(self):
        self.wait_mode("internet")
        calls = self.igd_.count("GetExternalIPAddress")
        self.remote.admin("POST", "/api/remote/reach/refresh", {}, None)
        for _ in range(100):
            if self.igd_.count("GetExternalIPAddress") > calls:
                break
            time.sleep(0.05)
        self.assertGreater(self.igd_.count("GetExternalIPAddress"), calls)
        self.remote.registry.pin_store("1234")
        st = self.remote.admin("GET", "/api/remote", {}, None)[1]
        self.assertEqual(st["reach"], {"mode": "lan"})              # nothing of the router's state before the PIN


class FakeDuckDns:
    """A DuckDNS stand-in on 127.0.0.1: records every GET /update and answers OK, KO or 500."""
    def __init__(self):
        self.requests, self.answer, self.status = [], b"OK", 200
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                import urllib.parse
                u = urllib.parse.urlsplit(self.path)
                outer.requests.append((u.path, {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}))
                self.send_response(outer.status)
                self.send_header("Content-Length", str(len(outer.answer)))
                self.end_headers()
                self.wfile.write(outer.answer)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/update" % self.httpd.server_address[1]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


TOKEN = "01234567-89ab-cdef-0123-456789abcdef"


class DuckDnsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)
        self.fake = FakeDuckDns()
        self.addrs = ("8.8.4.4", None)
        self.t = [1000.0]
        self.dd = S.DuckDns(os.path.join(self.dir, "remote", "duckdns.token"), "Home.duckdns.org", lambda: self.addrs, self.fake.url, lambda: self.t[0])

    def tearDown(self):
        self.fake.close()

    def logs(self, fn):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            fn()
        return buf.getvalue()

    def test_names_and_token_are_validated_and_the_token_file_is_private(self):
        self.assertEqual(S.DuckDns.clean_domain("Home.duckdns.org"), "home")
        self.assertEqual(S.DuckDns.clean_domain(" box "), "box")
        self.assertEqual(S.DuckDns.clean_domain(""), "")
        for bad in ("a b", "x.y.z", "-a", "a-", "a" * 64, "http://x", "a/b", "é"):
            self.assertIsNone(S.DuckDns.clean_domain(bad), bad)
        self.assertFalse(self.dd.configured())
        self.assertFalse(self.dd.set_token("short"))
        self.assertFalse(self.dd.set_token("has space 12345678"))
        self.assertTrue(self.dd.set_token(TOKEN))
        self.assertEqual(self.dd.token(), TOKEN)
        self.assertEqual(os.stat(self.dd.token_file).st_mode & 0o777, 0o600)
        self.assertTrue(self.dd.configured())
        self.assertNotIn(TOKEN, json.dumps(self.dd.status()))
        self.assertTrue(self.dd.set_token(""))
        self.assertFalse(os.path.exists(self.dd.token_file))

    def test_it_updates_when_the_address_changes_and_not_otherwise(self):
        self.dd.set_token(TOKEN)
        self.dd.check()
        self.assertEqual(self.fake.requests, [("/update", {"domains": "home", "token": TOKEN, "ip": "8.8.4.4"})])
        self.dd.check()
        self.t[0] += 600
        self.dd.check()
        self.assertEqual(len(self.fake.requests), 1)                               # same address: nothing sent
        self.addrs = ("8.8.8.8", "2001:4860::1")
        self.dd.check()
        self.assertEqual(self.fake.requests[-1][1], {"domains": "home", "token": TOKEN, "ip": "8.8.8.8", "ipv6": "2001:4860::1"})
        self.t[0] += S.DuckDns.REFRESH + 1
        self.dd.check()
        self.assertEqual(len(self.fake.requests), 3)                               # a lost update heals
        self.addrs = (None, None)
        self.dd.check()
        self.assertNotIn("ip", self.fake.requests[-1][1])                          # unknown: DuckDNS takes the request's address
        self.assertEqual(self.dd.status()["result"], "ok")

    def test_refusals_and_errors_back_off_and_never_log_the_token(self):
        self.dd.set_token(TOKEN)
        self.fake.answer = b"KO"
        out = self.logs(self.dd.check)
        self.assertEqual(self.dd.status()["result"], "ko")
        self.assertIn("refused", out)
        self.assertNotIn(TOKEN, out)
        self.dd.check()
        self.assertEqual(len(self.fake.requests), 1)                               # backing off
        self.t[0] += 61
        self.fake.answer = b"OK"
        self.dd.check()
        self.assertEqual((len(self.fake.requests), self.dd.status()["result"]), (2, "ok"))
        self.fake.close()                                                          # nobody answers any more
        self.addrs = ("8.8.8.8", None)
        out = self.logs(self.dd.check)
        self.assertEqual(self.dd.status()["result"], "error")
        self.assertNotIn(TOKEN, out)
        self.assertIn("no answer", out)
        self.fake = FakeDuckDns()                                                  # for tearDown

    def test_it_does_nothing_without_a_domain_and_a_token(self):
        self.dd.check()
        self.dd.domain = ""
        self.dd.set_token(TOKEN)
        self.dd.check()
        self.assertEqual(self.fake.requests, [])

    def test_the_thread_updates_on_a_poke(self):
        self.dd.set_token(TOKEN)
        self.dd.start()
        try:
            for _ in range(100):
                if self.fake.requests:
                    break
                time.sleep(0.05)
            self.assertEqual(len(self.fake.requests), 1)
            self.addrs = ("8.8.8.8", None)
            self.dd.poke()
            for _ in range(100):
                if len(self.fake.requests) > 1:
                    break
                time.sleep(0.05)
            self.assertEqual(self.fake.requests[-1][1]["ip"], "8.8.8.8")
        finally:
            self.dd.stop()


class DuckDnsRemoteTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)
        self.fake = FakeDuckDns()
        self.saved = []
        self._orig = S.save_settings_quiet
        S.save_settings_quiet = lambda s: self.saved.append(s)

    def tearDown(self):
        S.save_settings_quiet = self._orig
        self.fake.close()

    def test_reach_settings_check_everything_before_changing_anything(self):
        r = S.Remote(self.dir, True, 8101, 8102, bind="127.0.0.1", duckdns_domain="home", duckdns_url=self.fake.url)
        for bad in ({"duckdnsToken": TOKEN, "gateway": "not an address"}, {"duckdnsToken": TOKEN, "publicHost": "http://x"},
                    {"duckdnsToken": TOKEN, "duckdnsDomain": "-bad-"}, {"duckdnsToken": TOKEN, "autoOpen": "yes"},
                    {"duckdnsToken": TOKEN, "ipv6": 1}, {"autoOpen": False, "duckdnsToken": "bad token!"},
                    {"autoOpen": False, "publicHost": "a b"}):
            self.assertEqual(r.reach_settings(bad)[0], 400, bad)
            self.assertEqual(r.duckdns.token(), "", bad)             # no token written
            self.assertEqual(self.saved, [], bad)                    # nothing saved
        self.assertEqual(r.reach_settings({"duckdnsToken": TOKEN, "gateway": "10.0.0.1"})[0], 200)
        self.assertEqual(r.duckdns.token(), TOKEN)

    def test_the_duckdns_name_is_the_wan_endpoint_unless_a_public_host_is_set(self):
        r = S.Remote(self.dir, True, 8101, 8102, bind="127.0.0.1", duckdns_domain="home", duckdns_url=self.fake.url)
        self.assertIsNone(r.endpoints("10.0.0.208")["wan"])                      # no token yet: not set up
        r.duckdns.set_token(TOKEN)
        self.assertEqual(r.endpoints("10.0.0.208")["wan"], "home.duckdns.org:8101")
        r.public_host = "box.synology.me"
        self.assertEqual(r.endpoints("10.0.0.208")["wan"], "box.synology.me:8101")      # the public host field wins

    def test_the_token_can_be_seeded_from_the_environment_once(self):
        r = S.Remote(self.dir, True, 8101, 8102, bind="127.0.0.1", duckdns_domain="home", duckdns_url=self.fake.url, duckdns_token=TOKEN)
        self.assertEqual(r.duckdns.token(), TOKEN)
        self.assertEqual(os.stat(r.duckdns.token_file).st_mode & 0o777, 0o600)
        r2 = S.Remote(self.dir, True, 8101, 8102, bind="127.0.0.1", duckdns_domain="home", duckdns_url=self.fake.url, duckdns_token="aaaaaaaa-bbbb")
        self.assertEqual(r2.duckdns.token(), TOKEN)                                  # the file stays

    def test_settings_validate_store_and_never_return_the_token(self):
        r = S.Remote(self.dir, True, 8101, 8102, bind="127.0.0.1", duckdns_url=self.fake.url)
        admin = lambda b: r.admin("POST", "/api/remote/reach/settings", b, None)
        for bad in ({"duckdnsDomain": "a b"}, {"duckdnsDomain": 5}, {"duckdnsToken": "x"}, {"duckdnsToken": 5}):
            self.assertEqual(admin(bad)[0], 400, bad)
        self.assertEqual(admin({"duckdnsDomain": "Home.duckdns.org", "duckdnsToken": TOKEN})[0], 200)
        self.assertIn({"remote_duckdns_domain": "home"}, self.saved)
        self.assertEqual(r.duckdns.domain, "home")
        st = r.admin("GET", "/api/remote", {}, None)[1]["reach"]
        self.assertEqual((st["duckdns"]["domain"], st["duckdns"]["token"], st["duckdns"]["hostname"]), ("home", True, "home.duckdns.org"))
        self.assertNotIn(TOKEN, json.dumps(st))
        self.assertEqual(st["endpoints"]["wan"], "home.duckdns.org:8101")
        self.assertEqual(admin({"duckdnsToken": ""})[0], 200)
        self.assertFalse(r.admin("GET", "/api/remote", {}, None)[1]["reach"]["duckdns"]["token"])


class DisabledTests(unittest.TestCase):
    def test_a_disabled_remote_sends_nothing(self):
        igd = FakeIGD()
        try:
            d = tempfile.mkdtemp(dir=TMP)
            r = S.Remote(d, False, 0, 0, bind="127.0.0.1", autoopen=True)
            r.start()
            time.sleep(0.3)
            self.assertEqual((igd.calls, igd.searches), ([], 0))
            self.assertIsNone(r.server)
            self.assertEqual(r.endpoints("10.0.0.208"), {"lan": "10.0.0.208:0", "wan": None, "wan6": None})
        finally:
            igd.close()

    def test_a_leftover_record_is_cleaned_up_when_remote_is_off(self):
        igd = FakeIGD()
        try:
            d = tempfile.mkdtemp(dir=TMP)
            on = S.Remote(d, True, PORT, PAIR, bind="127.0.0.1", autoopen=True, make_router=lambda internal, port, gws, forbidden, logf:
                          S.Router(internal, port, gws, forbidden=forbidden, ssdp_port=igd.ssdp_port, pmp_port=9, multicast=None, timeout=0.6, logf=logf))
            on.reach.config = lambda: {"autoopen": True, "gateways": ["127.0.0.1"], "public_host": "", "ipv6": False, "internal": HOST}
            on.reach.cycle()
            self.assertEqual(len(igd.mine()), 1)
            on.reach.thread = None                                   # a crash: no stop, no release
            off = S.Remote(d, False, PORT, PAIR, bind="127.0.0.1", autoopen=True, make_router=on.reach.make_router)
            off.start()
            for _ in range(100):
                if not igd.mine():
                    break
                time.sleep(0.05)
            self.assertEqual(igd.mine(), {})
        finally:
            igd.close()


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
