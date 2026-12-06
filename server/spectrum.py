"""Live spectrum analyzer building blocks (not wired to playback yet).

SpectrumAnalyzer turns interleaved signed 16-bit PCM into log-spaced band levels (0..255) at a fixed frame rate,
with attack/decay smoothing. FrameRing keeps the latest frames, numbered, and encodes a batch for
GET /api/tv/spectrum?since=<n>. numpy is used for the FFT when installed; otherwise a pure-python radix-2 FFT
(the server image has no numpy)."""
import array
import cmath
import math
import struct
import threading
import time

try:                                            # optional speed-up
    import numpy as _np
except ImportError:                             # pragma: no cover - depends on the image
    _np = None

HEADER = struct.Struct(">BBBBI")                # bands, count, fps, flags (bit0 active, bit1 resync, high nibble = version), last seq
VERSION = 1
FLAG_ACTIVE, FLAG_RESYNC = 1, 2                # audio is flowing / frames before `since` were lost

# UDP datagram to the player (docs/spectrum-protocol.md): magic, sequence u32 BE, bands u8, flags u8, then the levels
UDP_MAGIC = b"OMSP"
UDP_HEAD = struct.Struct(">4sIBB")
UDP_FLAG_AUDIO = 1
UDP_MAX = 58                                    # whole datagram, bytes (the patch takes 14..58): at most 58 - 10 = 48 bands

# Pi forwarder stream header (docs/spectrum-protocol.md): magic, rate u32 BE, channels u8, bits u8, 2 zero bytes
FWD_MAGIC = b"SPF1"
FWD_HEAD = struct.Struct(">4sIBBxx")


def encode_udp(seq, levels, audio=True):
    """One datagram: 'OMSP', seq (u32, wraps), n (u8), flags (bit0 audio flowing), n level bytes."""
    levels = bytes(levels)
    if UDP_HEAD.size + len(levels) > UDP_MAX:
        raise ValueError("too many bands for one datagram")
    return UDP_HEAD.pack(UDP_MAGIC, seq & 0xFFFFFFFF, len(levels), UDP_FLAG_AUDIO if audio else 0) + levels


def decode_udp(blob):
    """Inverse of encode_udp: (seq, audio, levels bytes). ValueError when it is not a valid datagram."""
    if len(blob) < UDP_HEAD.size or len(blob) > UDP_MAX:
        raise ValueError("bad spectrum datagram size")
    magic, seq, n, flags = UDP_HEAD.unpack_from(blob)
    if magic != UDP_MAGIC or len(blob) != UDP_HEAD.size + n:
        raise ValueError("bad spectrum datagram")
    return seq, bool(flags & UDP_FLAG_AUDIO), blob[UDP_HEAD.size:]


def band_edges(bands=40, low=40.0, high=16000.0):
    """bands+1 log-spaced edges in Hz."""
    r = (high / low) ** (1.0 / bands)
    return [low * r ** i for i in range(bands + 1)]


def _fft(x):
    """In-place iterative radix-2 FFT of a list of complex numbers (len power of 2)."""
    n = len(x)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j |= bit
        if i < j:
            x[i], x[j] = x[j], x[i]
    size = 2
    while size <= n:
        half = size >> 1
        step = [cmath.exp(-2j * math.pi * k / size) for k in range(half)]
        for start in range(0, n, size):
            for k in range(half):
                a, b = x[start + k], x[start + k + half] * step[k]
                x[start + k], x[start + k + half] = a + b, a - b
        size <<= 1
    return x


class SpectrumAnalyzer:
    """feed(pcm_bytes) -> list of frames (each: bytes of `bands` values 0..255), one per 1/fps s of audio.

    Channels are averaged (a 7.1 stream is analysed as a whole, not just its front pair). Level mapping:
    a full-scale sine in one band reads about 255 and `floor_db` below that reads 0."""

    def __init__(self, rate=44100, channels=2, bands=40, fps=25, nfft=2048, low=40.0, high=16000.0,
                 floor_db=-70.0, attack=0.6, decay=0.85):
        if nfft & (nfft - 1):
            raise ValueError("nfft must be a power of two")
        self.rate, self.channels, self.bands, self.fps, self.nfft = rate, channels, bands, fps, nfft
        self.gain_db = 0.0                      # added to every band's level before the mapping (DSD streams: MPD converts them lower)
        self.mix = channels                     # leading channels averaged (a 2-channel source in an 8-channel stream: 2)
        self.floor_db, self.attack, self.decay = floor_db, attack, decay
        high = min(high, rate / 2.0 * 0.95)
        self.edges = band_edges(bands, low, high)
        res = self.res = rate / float(nfft)
        self.ranges = []                        # FFT bin range of each band, at least one bin
        prev = 1
        for b in range(bands):
            lo = max(prev, int(round(self.edges[b] / res)))
            hi = max(lo + 1, int(round(self.edges[b + 1] / res)))
            self.ranges.append((lo, min(hi, nfft // 2)))
            prev = min(hi, nfft // 2 - 1)
        self.window = [0.5 - 0.5 * math.cos(2 * math.pi * i / (nfft - 1)) for i in range(nfft)]
        self.scale = 4.0 / (nfft * 32768.0)     # |X| of a full-scale sine -> ~1.0 once windowed (Hann gain 0.5)
        self.hop = rate / float(fps)
        self.level = [0.0] * bands              # smoothed, 0..1
        self._tail = array.array("f")           # mono samples (channels averaged in amplitude) not yet consumed
        self._owed = 0.0                        # samples to skip/consume before the next frame (fractional hop)
        self._fresh = 0.0
        self._pending = b""

    def reset(self):
        self.level = [0.0] * self.bands
        self._tail = array.array("f")
        self._owed = self._fresh = 0.0
        self._pending = b""

    def _mono(self, data):
        frame = 2 * self.channels
        data = self._pending + data
        usable = len(data) - len(data) % frame
        self._pending = data[usable:]
        pcm = array.array("h")
        pcm.frombytes(data[:usable])
        if struct.pack("=h", 1) != struct.pack("<h", 1):    # big-endian host
            pcm.byteswap()
        c = self.channels
        m = max(1, min(c, int(self.mix)))
        if c == 1:
            return array.array("f", pcm)
        if m == 1:
            return array.array("f", pcm[::c])
        return array.array("f", (sum(pcm[i:i + m]) / m for i in range(0, len(pcm), c)))

    def _frame(self):
        win = list(self._tail[-self.nfft:])
        if _np is not None:
            spec = _np.abs(_np.fft.rfft(_np.array(win) * _np.array(self.window)))
            mags = spec.tolist()
        else:
            x = [complex(win[i] * self.window[i], 0.0) for i in range(self.nfft)]
            _fft(x)
            mags = [abs(v) for v in x[:self.nfft // 2 + 1]]
        out = bytearray(self.bands)
        floor = self.floor_db
        for b, (lo, hi) in enumerate(self.ranges):
            if hi - lo <= 1:                    # narrower than a bin (bass): interpolate at the band centre
                pos = math.sqrt(self.edges[b] * self.edges[b + 1]) / self.res
                k = min(int(pos), len(mags) - 2)
                frac = min(1.0, pos - k)
                mag = mags[k] * (1 - frac) + mags[k + 1] * frac
            else:
                mag = max(mags[lo:hi])
            peak = mag * self.scale * (10.0 ** (self.gain_db / 20.0) if self.gain_db else 1.0)
            db = 20.0 * math.log10(peak) if peak > 1e-9 else floor
            target = min(1.0, max(0.0, (db - floor) / -floor))
            cur = self.level[b]
            cur = cur + (target - cur) * self.attack if target > cur else max(target, cur * self.decay)
            if cur < 0.02 and target == 0.0:
                cur = 0.0
            self.level[b] = cur
            out[b] = int(cur * 255 + 0.5)
        return bytes(out)

    def feed(self, data):
        mono = self._mono(data)
        frames = []
        pos = 0
        while pos < len(mono):
            take = min(len(mono) - pos, max(1, int(self.hop - self._fresh)))
            self._tail.extend(mono[pos:pos + take])
            pos += take
            self._fresh += take
            if len(self._tail) > self.nfft * 2:
                del self._tail[:len(self._tail) - self.nfft]
            if self._fresh >= self.hop - 1e-9:
                self._fresh -= self.hop
                if len(self._tail) >= self.nfft:
                    frames.append(self._frame())
                else:
                    frames.append(bytes(self.bands))
        return frames


class FrameRing:
    """Numbered frames with their time of arrival; thread safe. Sequence numbers start at 1."""

    def __init__(self, bands=40, fps=25, keep=250):
        self.bands, self.fps, self.keep = bands, fps, keep
        self.lock = threading.Lock()
        self.frames = []                        # (seq, time, bytes)
        self.seq = 0
        self.active_until = 0.0

    def push(self, frames, now=None):
        """Frames of one block of audio arrived `now`; they are spread back over the 1/fps steps before it."""
        now = time.time() if now is None else now
        with self.lock:
            n = len(frames)
            for i, f in enumerate(frames):
                self.seq += 1
                self.frames.append((self.seq, now - (n - 1 - i) / float(self.fps), f))
            del self.frames[:-self.keep]
            if n:
                self.active_until = now + 1.0

    def batch(self, since=0, now=None, delay=0.0, limit=50):
        """(first_seq, [frames]) of frames after `since` that are due (time <= now - delay); resync is True when
        frames after `since` are no longer held (or `since` is ahead of us: the server restarted)."""
        now = time.time() if now is None else now
        with self.lock:
            oldest = self.frames[0][0] if self.frames else self.seq + 1
            resync = since > self.seq or (since + 1 < oldest and self.seq > 0 and since != 0)
            due = [f for f in self.frames if f[0] > since and f[1] <= now - delay]
            if since == 0 or resync:
                due = due[-limit:]
            due = due[:limit]
            return resync, due, self.active_until > now

    def encode(self, since=0, now=None, delay=0.0, limit=50):
        """Binary body: 8-byte header (bands, count, fps, flags, last seq u32 BE, version, 0) then count*bands bytes.
        `last seq` is the sequence of the last frame in the body, or `since` when empty (pass it back as since)."""
        resync, due, active = self.batch(since, now, delay, limit)
        last = due[-1][0] if due else (since if not resync else 0)
        flags = (FLAG_ACTIVE if active else 0) | (FLAG_RESYNC if resync else 0) | VERSION << 4
        body = b"".join(f[2] for f in due)
        return HEADER.pack(self.bands, len(due), self.fps, flags, last) + body


def decode(blob):
    """Inverse of FrameRing.encode (for tests and tools): (bands, fps, flags, last_seq, [frames])."""
    bands, count, fps, flags, last = HEADER.unpack_from(blob)
    version, flags = flags >> 4, flags & 15
    if version != VERSION or len(blob) != HEADER.size + bands * count:
        raise ValueError("bad spectrum body")
    body = blob[HEADER.size:]
    return bands, fps, flags, last, [body[i * bands:(i + 1) * bands] for i in range(count)]
