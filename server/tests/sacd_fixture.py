"""Small synthetic SACD disc images for the tests (not real discs): areas with plain DSD, or with 'DST' frames that are
DST's uncompressed form (header byte 0x00 + the raw DSD frame + random padding, so frame sizes vary)."""
import math
import random
import struct

REV = bytes(int("{:08b}".format(i)[::-1], 2) for i in range(256))


def sine_bits(seconds, amplitude=0.4, freq=1000.0):
    """MSB-first DSD64 bytes of a sine from a 2nd-order sigma-delta modulator (one channel)."""
    rate, n = 2822400, int(round(2822400 * seconds))
    bits = bytearray(n // 8)
    i1 = i2 = 0.0
    w = 2 * math.pi * freq / rate
    for k in range(n):
        x = amplitude * math.sin(w * k)
        y = 1.0 if i2 >= 0 else -1.0
        i1 += x - y
        i2 += i1 - y
        if y > 0:
            bits[k >> 3] |= 0x80 >> (k & 7)
    return bytes(bits)


def make_sacd_iso(path, areas, seconds=0.4, tracks=2, dst=False, raw_sectors=False, tone=None, seed=1):
    """areas: {"2ch": 2, "mch": 6} (area name -> channels). Every track lasts `seconds` (a multiple of 1/75 s).
    tone: the one channel's bytes to use for every channel (else a 1 kHz sine). Returns {area: [frame list per track]}."""
    frames_per_track = int(round(seconds * 75))
    one = tone or sine_bits(frames_per_track / 75.0)
    rnd = random.Random(seed)
    content = {}
    for name, ch in areas.items():
        content[name] = []
        for t in range(tracks):
            frames = []
            for f in range(frames_per_track):
                chunk = one[f * 4704:(f + 1) * 4704]
                fr = bytearray(4704 * ch)
                for c in range(ch):                  # channel c carries the tone, the odd ones shifted by a byte
                    fr[c::ch] = chunk if c % 2 == 0 else chunk[1:] + chunk[:1]
                fr = bytes(fr)
                if dst:
                    fr = b"\x00" + fr + bytes(rnd.randrange(256) for _ in range(rnd.randrange(0, 40)))
                frames.append(fr)
            content[name].append(frames)
    write_iso(path, {name: (areas[name], dst, content[name]) for name in areas}, raw_sectors)
    return content


def write_iso(path, areas, raw_sectors=False):
    """areas: {name: (channels, dst, [frames of track 1, frames of track 2...])}: the image of a disc with these frames."""
    sectors = []                                   # audio sectors of all areas, in order
    toc = {}
    AUDIO0 = 600
    for name, (ch, dst, track_frames) in areas.items():
        starts, lens = [], []
        for frames in track_frames:
            first = AUDIO0 + len(sectors)
            packets, used = [], 0                    # the packets of the sector being filled: (frame start, bytes)

            def flush():
                nonlocal packets, used
                if packets:
                    head = bytes([(len(packets) << 5) | (1 if dst else 0)])
                    for start, d in packets:
                        head += bytes([(start << 7) | (2 << 3) | (len(d) >> 8), len(d) & 255])
                    sectors.append((head + b"".join(d for _s, d in packets)).ljust(2048, b"\0"))
                    packets, used = [], 0
            for fr in frames:
                rest, start = fr, 1
                while True:
                    room = 2048 - 1 - 2 * (len(packets) + 1) - used
                    if len(packets) == 7 or room <= 0:
                        flush()
                        continue
                    piece = rest[:room]
                    packets.append((start, piece))
                    used += len(piece)
                    rest, start = rest[len(piece):], 0
                    if not rest:
                        break
            flush()
            starts.append(first)
            lens.append(AUDIO0 + len(sectors) - first)
        toc[name] = (ch, dst, starts, lens, [len(f) for f in track_frames])
    master = bytearray(2048)
    master[:8] = b"SACDMTOC"
    area_at = {"2ch": 540, "mch": 560}
    for name in toc:
        sa, za = (72, 86) if name == "mch" else (64, 84)
        master[sa:sa + 4] = struct.pack(">I", area_at[name])
        master[za:za + 2] = struct.pack(">H", 3)
    image = {510: bytes(master)}
    for name, (ch, dst, starts, lens, nfr) in toc.items():
        t = bytearray(2048 * 3)
        t[0:8] = b"MULCHTOC" if name == "mch" else b"TWOCHTOC"
        t[20] = 4
        t[21] = 0 if dst else 2
        t[32] = ch
        t[69] = len(starts)
        t[2048:2056] = b"SACDTRL1"
        t[4096:4104] = b"SACDTRL2"
        pos = 0
        for i in range(len(starts)):
            t[2048 + 8 + 4 * i:2048 + 12 + 4 * i] = struct.pack(">I", starts[i])
            t[2048 + 1028 + 4 * i:2048 + 1032 + 4 * i] = struct.pack(">I", lens[i])
            frames = nfr[i]
            t[4096 + 8 + 4 * i:4096 + 11 + 4 * i] = bytes([pos // (75 * 60), pos // 75 % 60, pos % 75])
            t[4096 + 8 + 1020 + 4 * i:4096 + 11 + 1020 + 4 * i] = bytes([frames // (75 * 60), frames // 75 % 60, frames % 75])
            pos += frames
        for k in range(3):
            image[area_at[name] + k] = bytes(t[2048 * k:2048 * (k + 1)])
    with open(path, "wb") as f:
        total = AUDIO0 + len(sectors)
        for lsn in range(total):
            if lsn in image:
                data = image[lsn]
            elif lsn >= AUDIO0:
                data = sectors[lsn - AUDIO0]
            else:
                data = bytes(2048)
            f.write((bytes(12) + data + bytes(4)) if raw_sectors else data)
