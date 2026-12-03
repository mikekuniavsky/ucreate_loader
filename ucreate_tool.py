#!/usr/bin/env python3
"""
ucreate_tool.py - careful writer for the Mattel/Radica uCreate Music mixer.

Commands (add --simulate to any of them to rehearse against a copy of the backup):

  sudo python3 ucreate_tool.py write-record  --slot A|B  (--wav FILE | --test-tone)
  sudo python3 ucreate_tool.py restore-record --slot A|B
  sudo python3 ucreate_tool.py write-loop    --slot riffs2 (--wav FILE | --test-tone)
  sudo python3 ucreate_tool.py restore-loop  --slot riffs2

  Loop names: backbeats1-3, riffs1-3, licks1-3, runs1-3, voice1-2 (or numbers 1-14).
  sudo python3 ucreate_tool.py restore-loops                 # all 14 factory loops

Safety model
  * Only erase blocks 0x06-0x17 (loop table + 14 loops) and 0x1A-0x1D (the two
    recording slots) are allowed. Everything else is refused in code.
  * The loop table must match ucreate_flash.bin before anything is touched, and
    it is never modified: each new sound goes into an existing slot's exact
    footprint, keeping that slot's header.
  * Read-modify-write: every affected 64 KB block is read, patched in memory,
    erased, rewritten in full and verified. After every erase and write it reads
    a window including the neighbouring areas and stops if anything outside the
    target block changed.

Format notes (from the backup + U-load v0.1 by marbs, GPLv2)
  * Addresses are 16-bit word addresses; one read/write page = 2048 bytes = 0x400 words.
  * Erase "block" n covers words 0x20000 + n*0x8000 ... +0x7FFF (64 KB).
  * A slot is 80,014 bytes: 12-byte header, 80,000 samples of unsigned 8-bit
    audio (assumed 16 kHz = 5 s), then FF FF. Audio bytes never use 0xFF.
"""
import argparse, ctypes.util, os, struct, sys, time, wave, math

VID, PID = 0x1B3F, 0x3201
EP_OUT, EP_IN = 0x02, 0x81
PAGE, PAGE_W = 0x800, 0x400
BLOCK_W = 0x8000
RATE = 16000
N_SAMPLES = 80000
SLOT_BYTES = 12 + N_SAMPLES + 2
REC_WORD = {1: 0xF0000, 2: 0x100000}
ALLOWED_BLOCKS = set(range(0x06, 0x18)) | {0x1A, 0x1B, 0x1C, 0x1D}
LOOP_TABLE_W = 0x50000
# Loop slot numbers are the IDs Mattel stored in each loop header (1-14).
LOOP_NAMES = {1: "backbeats1", 2: "backbeats2", 3: "backbeats3", 4: "riffs1", 5: "riffs2",
              6: "riffs3", 7: "licks1", 8: "licks2", 9: "licks3", 10: "runs1", 11: "runs2",
              12: "runs3", 13: "voice1", 14: "voice2"}   # 13/14: the manual's "2 voice files"
REC_NAMES = {1: "A", 2: "B"}


def parse_slot(text, kind):
    t = text.strip().lower().replace(" ", "").replace("-", "").replace("_", "")
    names = LOOP_NAMES if kind == "loop" else REC_NAMES
    for n, name in names.items():
        if t in (str(n), name.lower()):
            return n
    raise argparse.ArgumentTypeError(
        f"unknown {kind} slot {text!r}; use one of: " + ", ".join(f"{n}/{v}" for n, v in names.items()))
REC_HEADER = bytes([0x34, 0x12, 0x60, 0x00, 0x1A, 0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF])


class Abort(Exception):
    pass


def block_of(word):
    return (word - 0x20000) // BLOCK_W


def block_start(block):
    return 0x20000 + block * BLOCK_W


# ----------------------------------------------------------------------------- transport
class Device:
    """Real device over USB Bulk-Only Transport with GeneralPlus vendor commands."""

    def __init__(self):
        try:
            import usb.core, usb.util, usb.backend.libusb1
        except ImportError:
            raise Abort("pyusb isn't installed: python3 -m pip install pyusb")
        self.usb = usb
        be = None
        for c in (ctypes.util.find_library("usb-1.0"), "/opt/homebrew/lib/libusb-1.0.dylib",
                  "/usr/local/lib/libusb-1.0.dylib", "/opt/local/lib/libusb-1.0.dylib"):
            if c and (os.path.exists(c) or not c.startswith("/")):
                be = usb.backend.libusb1.get_backend(find_library=lambda _x, c=c: c)
                if be:
                    break
        if not be:
            raise Abort("libusb not found: brew install libusb")
        self.dev = usb.core.find(idVendor=VID, idProduct=PID, backend=be)
        if self.dev is None:
            raise Abort("No uCreate found. Is it switched on and plugged in with the data cable?")
        try:
            if self.dev.is_kernel_driver_active(0):
                self.dev.detach_kernel_driver(0)
        except NotImplementedError:
            pass
        except usb.core.USBError as e:
            raise Abort(f"Couldn't take the device from macOS ({e}). Run with sudo.")
        try:
            self.dev.set_configuration(1)
        except usb.core.USBError:
            pass
        usb.util.claim_interface(self.dev, 0)
        self.tag = 0x2000
        serial = usb.util.get_string(self.dev, self.dev.iSerialNumber) or ""
        print(f"Connected: {serial}")

    def close(self):
        u = self.usb
        try:
            u.util.release_interface(self.dev, 0)
            self.dev.attach_kernel_driver(0)
        except Exception:
            pass
        u.util.dispose_resources(self.dev)

    def _cbw(self, length, din, cdb):
        self.tag = (self.tag + 1) & 0xFFFFFFFF
        cdb = bytes(cdb).ljust(16, b"\0")
        return struct.pack("<4sIIBBB", b"USBC", self.tag, length, 0x80 if din else 0, 0, len(cdb)) + cdb

    def _csw(self, timeout):
        raw = bytes(self.dev.read(EP_IN, 13, timeout))
        if len(raw) != 13 or raw[:4] != b"USBS":
            raise Abort(f"Unexpected status block from device: {raw.hex()}")
        _, tag, residue, status = struct.unpack("<4sIIB", raw)
        if tag != self.tag:
            raise Abort(f"Status tag mismatch (got {tag:#x}, expected {self.tag:#x})")
        return status

    @staticmethod
    def _cdb(op, word, b8):
        return [0xFD, op, *struct.pack(">I", word), 0x05, 0x00, b8, 0, 0, 0, 0, 0, 0x47, 0x50]

    def read_page(self, word):
        for attempt in range(3):
            try:
                self.dev.write(EP_OUT, self._cbw(PAGE, True, self._cdb(0x28, word, 0x04)), 1000)
                data = bytes(self.dev.read(EP_IN, PAGE, 2000))
                st = self._csw(1000)
                if st == 0 and len(data) == PAGE:
                    return data
            except self.usb.core.USBError:
                time.sleep(0.05)
        raise Abort(f"Read failed at word {word:#x}")

    def write_page(self, word, data):
        assert len(data) == PAGE
        self.dev.write(EP_OUT, self._cbw(PAGE, False, self._cdb(0x2A, word, 0x04)), 1000)
        self.dev.write(EP_OUT, data, 3000)
        st = self._csw(3000)
        if st != 0:
            raise Abort(f"Device reported failure writing word {word:#x} (status {st})")

    def erase_block(self, block):
        if block not in ALLOWED_BLOCKS:
            raise Abort(f"Refusing to erase block {block:#x}: outside the loop/recording areas")
        self.dev.write(EP_OUT, self._cbw(0, False, self._cdb(0x20, block, 0x00)), 1000)
        st = self._csw(5000)
        if st != 0:
            raise Abort(f"Device reported failure erasing block {block:#x} (status {st})")


class Simulated:
    """Same interface, backed by a copy of the flash backup. For dry runs."""

    def __init__(self, image):
        self.mem = bytearray(image[: 8 << 20])
        print("SIMULATION: using a copy of the backup, no device involved")

    def close(self):
        pass

    def read_page(self, word):
        return bytes(self.mem[word * 2: word * 2 + PAGE])

    def write_page(self, word, data):
        a = word * 2
        # NAND/NOR semantics: writing can only clear bits
        self.mem[a:a + PAGE] = bytes(x & y for x, y in zip(self.mem[a:a + PAGE], data))

    def erase_block(self, block):
        if block not in ALLOWED_BLOCKS:
            raise Abort(f"Refusing to erase block {block:#x}")
        a = block_start(block) * 2
        self.mem[a:a + BLOCK_W * 2] = b"\xFF" * (BLOCK_W * 2)


# ----------------------------------------------------------------------------- audio
def test_tone():
    """Three beeps one second apart (440, 880, 1760 Hz), then four clicks every
    half second. At 16 kHz it lasts 5 s; at 8 kHz it would last 10 s, an octave lower."""
    s = [0.0] * N_SAMPLES
    for i, f in enumerate((440, 880, 1760)):
        start = i * RATE
        for n in range(int(0.4 * RATE)):
            env = min(1.0, n / 160, (0.4 * RATE - n) / 800)
            s[start + n] = 0.7 * env * math.sin(2 * math.pi * f * n / RATE)
    for k in range(4):
        start = int((3.0 + 0.5 * k) * RATE)
        for n in range(400):
            s[start + n] = 0.8 * math.exp(-n / 60) * (1 if (n // 8) % 2 else -1)
    return s


def load_wav(path):
    try:
        import numpy as np
    except ImportError:
        raise Abort("Converting a WAV needs numpy: python3 -m pip install numpy")
    with wave.open(path, "rb") as w:
        ch, sw, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        raw = w.readframes(n)
    if sw == 1:
        x = (np.frombuffer(raw, np.uint8).astype(float) - 128) / 128
    elif sw == 2:
        x = np.frombuffer(raw, "<i2").astype(float) / 32768
    elif sw == 3:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3)
        x = ((b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16)) << 8 >> 8) / 8388608
    elif sw == 4:
        x = np.frombuffer(raw, "<i4").astype(float) / 2147483648
    else:
        raise Abort(f"Unsupported WAV sample width {sw}")
    x = x.reshape(-1, ch).mean(axis=1)
    if rate != RATE:
        if rate > RATE:  # windowed-sinc low-pass at 0.45 * 16 kHz before resampling
            fc = 0.45 * RATE / rate
            t = np.arange(-64, 65)
            h = np.sinc(2 * fc * t) * np.hamming(len(t))
            x = np.convolve(x, h / h.sum(), mode="same")
        tn = np.arange(int(len(x) * RATE / rate)) / RATE
        x = np.interp(tn, np.arange(len(x)) / rate, x)
    secs = len(x) / RATE
    if len(x) > N_SAMPLES:
        print(f"Note: {secs:.2f}s long, keeping the first 5.00s")
        x = x[:N_SAMPLES]
    peak = np.abs(x).max()
    if peak > 0:
        x = x * (0.75 / peak)  # leave headroom; the device clips easily
    fade = min(len(x), 160)
    x[-fade:] *= np.linspace(1, 0, fade)
    x = list(x) + [0.0] * (N_SAMPLES - len(x))
    return x


def to_slot(samples):
    audio = bytes(max(0, min(254, int(round(128 + 127 * v)))) for v in samples)
    assert len(audio) == N_SAMPLES
    return REC_HEADER + audio + b"\xFF\xFF"


def save_preview(slot_bytes, path):
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(1); w.setframerate(RATE)
        w.writeframes(slot_bytes[12:slot_bytes.find(b"\xFF\xFF", 12)])


# ----------------------------------------------------------------------------- operations
def read_window(dev, w0, w1):
    return b"".join(dev.read_page(w) for w in range(w0, w1, PAGE_W))


def check_changes(before, after, w0, allowed, what):
    """Abort if any page outside `allowed` word ranges differs."""
    bad = []
    for i in range(0, len(before), PAGE):
        w = w0 + i // 2
        if before[i:i + PAGE] != after[i:i + PAGE] and not any(a <= w < b for a, b in allowed):
            bad.append(w)
    if bad:
        raise Abort(f"STOPPED after {what}: data outside the target changed at words "
                    + ", ".join(hex(w) for w in bad[:8]) + (" ..." if len(bad) > 8 else ""))


def loop_slots(backup):
    """[(word_start, word_end, ff_offset)] for the 14 loops, from the table in the backup."""
    t = struct.unpack("<29I", backup[LOOP_TABLE_W * 2 + 8: LOOP_TABLE_W * 2 + 8 + 116])
    bounds = [t[0]] + [t[i] for i in range(1, 28, 2)]
    out = []
    for k in range(14):
        s, e = bounds[k], bounds[k + 1]
        b = backup[s * 2:e * 2]
        out.append((s, e, b.find(b"\xFF\xFF", 12)))
    return out


def loop_payload(backup, slot, samples):
    """New slot bytes with the same footprint, header and tail as the factory slot."""
    s, e, ff = loop_slots(backup)[slot - 1]
    old = backup[s * 2:e * 2]
    n = ff - 12
    audio = bytes(max(0, min(254, int(round(128 + 127 * v)))) for v in samples[:n])
    audio += b"\x80" * (n - len(audio))
    new = old[:12] + audio + old[ff:]
    assert len(new) == len(old)
    return s, new


def rmw(dev, backup, patches, what):
    """patches: list of (word_addr, bytes). Rewrite every affected block."""
    if dev.read_page(LOOP_TABLE_W)[:0x200] != backup[LOOP_TABLE_W * 2: LOOP_TABLE_W * 2 + 0x200]:
        raise Abort("The loop table doesn't match ucreate_flash.bin. Different unit, or changed since the backup?")
    blocks = sorted({b for w, d in patches for b in range(block_of(w), block_of(w + (len(d) + 1) // 2 - 1) + 1)})
    for b in blocks:
        if b not in ALLOWED_BLOCKS:
            raise Abort(f"Refusing: {what} would touch block {b:#x}")
    w0, w1 = block_start(blocks[0]) - 0x2000, block_start(blocks[-1]) + BLOCK_W + 0x2000
    print(f"{what}: blocks {', '.join(hex(b) for b in blocks)}")
    print("Reading current contents...")
    cur = bytearray(read_window(dev, w0, w1))
    target = bytearray(cur)
    for w, d in patches:
        a = (w - w0) * 2
        target[a:a + len(d)] = d
    if target == cur:
        print("Already up to date, nothing to write.")
        return
    for b in blocks:
        bs, be = block_start(b), block_start(b) + BLOCK_W
        a0, a1 = (bs - w0) * 2, (be - w0) * 2
        if target[a0:a1] == cur[a0:a1]:
            continue
        print(f"  block {b:#x}: erase", end="", flush=True)
        dev.erase_block(b)
        after = read_window(dev, w0, w1)
        check_changes(bytes(cur), after, w0, [(bs, be)], f"erasing block {b:#x}")
        if after[a0:a1] != b"\xFF" * (a1 - a0):
            raise Abort(f"STOPPED: block {b:#x} did not read back as erased")
        print(", write", end="", flush=True)
        for p in range(a0, a1, PAGE):
            page = bytes(target[p:p + PAGE])
            if page != b"\xFF" * PAGE:
                dev.write_page(w0 + p // 2, page)
        after = read_window(dev, w0, w1)
        check_changes(bytes(cur), after, w0, [(bs, be)], f"writing block {b:#x}")
        if after[a0:a1] != bytes(target[a0:a1]):
            first = next(i for i in range(a0, a1) if after[i] != target[i])
            raise Abort(f"STOPPED: block {b:#x} read back wrong at word {w0 + first // 2:#x}. "
                        "Run restore-loops / restore-record to put things back from the backup.")
        cur[a0:a1] = after[a0:a1]
        print(", verified")
    print("Verified OK. Switch the uCreate off and on again to hear it.")


def get_samples(a):
    return test_tone() if a.test_tone else load_wav(a.wav)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backup", default="ucreate_flash.bin")
    ap.add_argument("--simulate", action="store_true", help="rehearse against a copy of the backup")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, slots in (("write-record", (1, 2)), ("restore-record", (1, 2)),
                        ("write-loop", range(1, 15)), ("restore-loop", range(1, 15)), ("restore-loops", None)):
        p = sub.add_parser(name)
        p.add_argument("--backup", default=argparse.SUPPRESS)
        p.add_argument("--simulate", action="store_true", default=argparse.SUPPRESS)
        if slots:
            kind = "rec" if "record" in name else "loop"
            p.add_argument("--slot", type=lambda x, k=kind: parse_slot(x, k), required=True,
                           help="recording: A or B (or 1/2); loop: 1-14 or a name like riffs2, licks3, voice1")
        if name.startswith("write"):
            g = p.add_mutually_exclusive_group(required=True)
            g.add_argument("--wav")
            g.add_argument("--test-tone", action="store_true")
    a = ap.parse_args()

    try:
        if not os.path.exists(a.backup):
            raise Abort(f"Backup {a.backup} not found. Run ucreate_probe.py --dump first.")
        backup = open(a.backup, "rb").read()[: 8 << 20]

        if a.cmd == "write-record":
            payload = to_slot(get_samples(a))
            save_preview(payload, f"preview_record{a.slot}.wav")
            patches, what = [(REC_WORD[a.slot], payload)], f"Recording {REC_NAMES[a.slot]}"
        elif a.cmd == "restore-record":
            w = REC_WORD[a.slot]
            patches, what = [(w, backup[w * 2: w * 2 + SLOT_BYTES])], f"Restore recording {REC_NAMES[a.slot]}"
        elif a.cmd == "write-loop":
            w, payload = loop_payload(backup, a.slot, get_samples(a))
            save_preview(payload, f"preview_loop{a.slot}.wav")
            patches, what = [(w, payload)], f"Loop {a.slot} ({LOOP_NAMES[a.slot]})"
        elif a.cmd == "restore-loop":
            s, e, _ = loop_slots(backup)[a.slot - 1]
            patches, what = [(s, backup[s * 2:e * 2])], f"Restore loop {a.slot} ({LOOP_NAMES[a.slot]})"
        else:
            s, e = loop_slots(backup)[0][0], loop_slots(backup)[-1][1]
            patches, what = [(s, backup[s * 2:e * 2])], "Restore all 14 loops"
        if a.cmd.startswith("write"):
            print(f"Saved preview_{'record' if 'record' in a.cmd else 'loop'}{a.slot}.wav (what will be written)")

        dev = Simulated(backup) if a.simulate else Device()
        try:
            rmw(dev, backup, patches, what)
        finally:
            dev.close()
    except Abort as e:
        sys.exit(f"\n{e}\nStopped here; nothing after this step was done. Paste this output to Claude.\n"
                 "Anything already erased can be put back from the backup with the restore-* commands.")


if __name__ == "__main__":
    main()
