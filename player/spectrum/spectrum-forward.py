#!/usr/bin/env python3
"""Spectrum forwarder (Pi side): serves the PCM of MPD's "spectrum" fifo output to one TCP client (OPPO USB Music's
server, which analyses it for the TV full-screen player's live spectrum).

* It always keeps the fifo drained (a fifo nobody reads fills up; MPD's fifo output must never wait for a reader). Without a
  client the PCM is thrown away. The fifo only carries data while the server has enabled the output.
* One client at a time (a new one replaces the old one); optional --allow list of client addresses.
* Stream: a 12-byte header, then the raw PCM exactly as MPD writes it:
    "SPF1", sample rate (u32 big endian), channels (u8), bits per sample (u8, 16), 2 zero bytes
  (the format is the one of the fifo output in mpd.conf: 44100:16:8, signed 16-bit little endian, interleaved).
* Python 3 standard library only. Idle cost: none (it sleeps in select()).

  spectrum-forward.py [--fifo PATH] [--port 47282] [--rate 44100] [--channels 8] [--allow IP[,IP...]]"""
import argparse
import errno
import fcntl
import os
import select
import socket
import struct
import sys
import time

F_SETPIPE_SZ = 1031
HEAD = struct.Struct(">4sIBBxx")


def log(*a):
    print(*a, flush=True)


class Fifo:
    """The fifo, opened read+write non-blocking (no HUP/EOF without a writer: select() just sleeps). MPD removes and
    re-creates the file at each restart: the inode is checked once a second and the fifo reopened."""

    def __init__(self, path):
        self.path, self.fd, self.ino, self.checked = path, None, None, 0.0
        self.failed = None                       # errno of the last failed open, logged once per kind

    def open(self):
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_NONBLOCK)
        except OSError as ex:
            if ex.errno != self.failed:
                self.failed = ex.errno
                log("fifo not opened (%s: %s); MPD creates it when it starts with the 'spectrum' output" % (
                    errno.errorcode.get(ex.errno, ex.errno), ex.strerror))
            return False
        self.failed = None
        try:
            fcntl.fcntl(fd, F_SETPIPE_SZ, 262144)
        except OSError:
            pass
        self.fd, self.ino = fd, os.fstat(fd).st_ino
        log("fifo open:", self.path)
        return True

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
        self.fd = self.ino = None

    def check(self, now):
        if now - self.checked < 1.0:
            return
        self.checked = now
        try:
            same = os.stat(self.path).st_ino == self.ino
        except OSError:
            same = False
        if self.fd is not None and not same:
            log("fifo replaced or removed")
            self.close()
        if self.fd is None:
            self.open()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fifo", default="/var/lib/mpd/spectrum.fifo")
    ap.add_argument("--port", type=int, default=47282)
    ap.add_argument("--rate", type=int, default=44100)
    ap.add_argument("--channels", type=int, default=8)
    ap.add_argument("--allow", default="", help="comma separated client addresses (default: any)")
    a = ap.parse_args()
    allow = {x.strip() for x in a.allow.split(",") if x.strip()}
    head = HEAD.pack(b"SPF1", a.rate, a.channels, 16)
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", a.port))
    srv.listen(1)
    fifo, client = Fifo(a.fifo), None
    log("listening on", a.port, "| fifo", a.fifo, "| clients allowed:", sorted(allow) or "any")
    while True:
        now = time.time()
        fifo.check(now)
        rl = [srv] + ([fifo.fd] if fifo.fd is not None else []) + ([client] if client else [])
        ready, _, _ = select.select(rl, [], [], 1.0)
        if srv in ready:
            c, addr = srv.accept()
            if allow and addr[0] not in allow:
                log("refused", addr[0])
                c.close()
            else:
                if client:
                    client.close()
                c.settimeout(1.0)
                c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                try:
                    c.sendall(head)
                    client = c
                    log("client", addr[0])
                except OSError:
                    c.close()
        if client and client in ready:           # the client sends nothing: readable means it left
            try:
                gone = client.recv(1) == b""
            except OSError:
                gone = True
            if gone:
                client.close()
                client = None
                log("client left")
        if fifo.fd is not None and fifo.fd in ready:
            try:
                data = os.read(fifo.fd, 65536)
            except BlockingIOError:
                continue
            except OSError:
                fifo.close()
                continue
            if client and data:
                try:
                    client.sendall(data)
                except OSError:                    # too slow or gone: the server reconnects (it also drops the whole stream)
                    client.close()
                    client = None
                    log("client dropped")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
