#!/usr/bin/env python3
"""
ucreate_studio.py - a local web UI for loading sounds onto the uCreate Music.

    cd ~/projects/ucreate
    sudo python3 ucreate_studio.py              # with the uCreate plugged in and on
    python3 ucreate_studio.py --simulate        # no device: works on a copy of the backup

It prints a localhost link and opens it in your browser. Needs ucreate_tool.py,
ucreate_audio.py, studio.html and ucreate_flash.bin in the same folder, and numpy.
All writing goes through ucreate_tool.rmw(), so it has the same safety checks as
the command-line tool.

Sample packs: every folder of WAV or .lop files inside the project folder (or the
folder given with --packs) shows up in the studio's pack browser.


NOTES FOR PEOPLE (AND AGENTS) READING THIS TO UNDERSTAND THE DEVICE
====================================================================

Where things live
-----------------
    studio.html        the page: pads, mix preview (Web Audio), pack browser, editor
        |  JSON + raw audio over http://127.0.0.1 (access key required, see make_handler)
    ucreate_studio.py  THIS FILE: holds the 16 slots' contents in memory, converts
        |              sounds, and decides what to send. It never touches USB itself.
        +-- ucreate_audio.py  reading WAV/.lop, resampling, tempo fitting, pack scanning
        +-- ucreate_tool.py   everything that talks to the device: the USB transport
                              (Device), the flash layout (loop_slots, REC_WORD, ...), and
                              rmw(), the only function that erases or writes flash
    ucreate_flash.bin  the user's full 8 MB backup (ucreate_probe.py --dump). Used here
                       as the reference for the loop table, factory sounds and slot
                       headers, and as the starting image in --simulate mode.

What the device is (summary; the README has the full table and credits)
-----------------------------------------------------------------------
* Mattel/Radica uCreate Music (2009), a GeneralPlus chip (going by its USB IDs; the
  board hasn't been photographed yet). Over USB it is a USB 1.1
  mass-storage device (VID 1b3f, PID 3201) that also presents a 64 KB read-only
  virtual CD ("MyUCreateMusic", an autorun page pointing at Mattel's dead download site).
* The flash is reached with vendor SCSI commands carried in Bulk-Only-Transport CBWs:
  opcode 0xFD, sub-command 0x28 read / 0x2A write / 0x20 erase, CDB ends in "GP".
  This was worked out by marbs for U-load (2011); ucreate_tool.Device implements it.
* Addresses are 16-bit WORD addresses. A read/write page is 2048 bytes (0x400 words).
  Erase block n covers words 0x20000 + n*0x8000 (64 KB).
* The device is in "USB mode" whenever it sees USB power (the blue light blinks); its
  audio engine and buttons don't run then. Changes are heard after a power cycle.
* Sound is unsigned 8-bit PCM at 16 kHz (verified on hardware with a test tone).
* Slot layout ("a .lop file" is exactly one slot's bytes):
      12-byte header   34 12 60 00 xx 00 FF FF <slot id, u32 LE>   (empty: starts 00 00)
      audio            unsigned 8-bit samples; 0xFF is never used inside audio
      FF FF            terminator, sometimes followed by a 00 pad byte
* Directory ("MUXIOSGN" table) at word 0x50000 lists 14 loop slots (12 button loops +
  2 "voice files"), then recordings A/B (words 0xF0000, 0x100000), the virtual-CD
  area (0x110000-0x118400) and other regions. Loop slots are about 40,000 words
  (80,014 bytes); a few are a handful of bytes shorter.
* Factory loops are 2 bars at 96 BPM = exactly 5.0 s, and 96 is the device's default
  tempo. The tempo buttons work like a turntable (confirmed: pitch rises with tempo):
  at T BPM every slot plays T/96 faster. There is no tempo display; holding BPM
  returns to 96, the only tempo that can be set exactly.
* So each loop is prepared for a "play-at" tempo T chosen in the page: stretched from
  its own tempo to T (pitch kept), then slowed like a tape so 2 bars fill the 5.0 s
  slot. At T on the device it sounds exactly as recorded. T = the loop's own tempo
  needs no stretch at all; T = 96 plays correctly at power-on with the factory loops.
  See ucreate_audio.fit_loop.

Invariants this file relies on (don't break them without re-testing on hardware)
--------------------------------------------------------------------------------
1. The loop table is never changed. Every new sound is written into the existing
   footprint of its slot, keeping that slot's original 12-byte header and tail bytes
   (ucreate_tool.loop_payload). So slot sizes here are fixed: see slot_len().
2. Only ucreate_tool.rmw() erases or writes. It checks the table against the backup,
   refuses any block outside the loop/recording areas, and reads back after every
   erase and write. This file only builds (word address, bytes) patches for it.
3. Audio bytes are clamped to 0..254 so a sample never forms the FF FF terminator.
4. The server runs as root (needed to take the USB device from macOS). Treat every
   request as untrusted: it only serves 127.0.0.1, checks the Host header (against DNS
   rebinding), requires a random per-run access key, never accepts file paths from the
   browser (pack files are referred to by index into a list the server built itself),
   and hands any files it writes back to the real user (give_to_user).

Data model
----------
* A "slot id" (sid) is "L1".."L14" for loop slots (L1-L12 are the 4x3 button pads,
  L13/L14 the voice files) or "A"/"B" for the recordings.
* self.factory[sid]  slot bytes from the backup (what the unit shipped with, as dumped)
* self.current[sid]  slot bytes last read from the device (or the backup if offline)
* self.pending[sid]  (slot bytes, label) waiting for "Send to uCreate"
* self.meta[sid]     for pending sounds from a sample pack: which pack file (path
                     relative to the packs folder) and, for tempo-fitted loops, the
                     source BPM and the play-at tempo they were prepared for. The page
                     uses "file" to show, in the pack list, which pad each sound is on.
* self.sent[sid]     what was last sent to each slot (label, tempos, SHA-1 of the bytes),
                     saved in ucreate_studio_state.json so the page can still say
                     "this set is for 125 BPM" after a restart. Only trusted while the
                     slot's bytes on the device still match the stored hash.
* self.version       bumped on every change; the page uses it to know when to refetch
                     audio for the pads

HTTP API (all require the access key: X-Token header or ?t= query)
-------------------------------------------------------------------
  GET  /                      the page (studio.html with the key filled in)
  GET  /api/state             slots, device status, progress log
  GET  /api/audio/<sid>       a slot's audio as a 16 kHz 8-bit WAV (?v=current|factory)
  GET  /api/packs             scanned kits and files (?rescan=1 to rescan the folder)
  GET  /api/preview/<fid>     a pack file converted for a slot (?slot=L1&tempo=96)
  GET  /api/lop/<sid>         a slot as a downloadable .lop file
  GET  /api/set.zip           all 16 slots as .lop files plus set.json
  POST /api/upload/<sid>      raw float32 LE samples at 16 kHz (the page decodes and
                              resamples dropped audio files itself with Web Audio)
  POST /api/uploadlop/<sid>   a .lop file's bytes
  POST /api/assign            {"file": fid, "slot": sid, "tempo": 96 | 125 | "kit"}
  POST /api/assignkit         {"kit": kid, "tempo": ...}: fill the pads from a kit
                              ("tempo" is the play-at tempo; "kit" = the loop's own
                              tempo. The old {"mode": "stretch"|"tape"} still works.)
  POST /api/saveset           {"name": ...}: write all slots to Saved sets/<name>/*.lop
  POST /api/revert/<sid>      drop the pending change
  POST /api/revertall         drop every pending change
  POST /api/factoryall        queue the factory sound for every slot that differs
  POST /api/factory/<sid>     queue the factory sound for that slot
  POST /api/write             send all pending changes (background thread; poll state)
  POST /api/refresh           re-read the device (background thread)

Testing without hardware
------------------------
  python3 ucreate_studio.py --simulate --no-browser
uses ucreate_tool.Simulated: an in-memory copy of the backup that behaves like flash
(erase sets 0xFF, programming can only clear bits), so the whole send/verify path runs.
The audio conversion has its own self-test: python3 ucreate_audio.py. Its module notes
record how pitch and timing were measured, and a pitch bug that was found and fixed.
"""
import argparse, hashlib, io, json, os, re, secrets, struct, subprocess, sys, threading, time, wave, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

# The helper modules sit next to this file; import them from there even when the
# script is started from another folder.
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ucreate_tool as tool  # noqa: E402
try:
    # Audio conversion needs numpy. Without it the studio still works for dropped
    # files (the browser does that conversion) and .lop files; only packs are disabled.
    import ucreate_audio as audio  # noqa: E402  (needs numpy)
    AUDIO_ERROR = None
except ImportError as e:
    audio = None
    AUDIO_ERROR = f"Sample packs need numpy: python3 -m pip install numpy ({e})"

RATE = tool.RATE  # 16000 Hz: the device's playback rate, confirmed on hardware
DEVICE_BPM = 96.0  # the device's default tempo; factory loops are 2 bars at 96 BPM
STATE_FILE = os.path.join(HERE, "ucreate_studio_state.json")


def sha(data):
    return hashlib.sha1(data).hexdigest()


def parse_tempo(value, mode=None, own_bpm=None):
    """The play-at tempo for a request. `value` is a number or "kit" (= the loop's
    own tempo, so no stretch). Requests from older pages send mode instead."""
    if value is None:
        value = "kit" if mode == "tape" else DEVICE_BPM
    if value == "kit":
        return float(own_bpm or DEVICE_BPM)
    return min(240.0, max(40.0, float(value)))

# The four rows of loop buttons on the device, top to bottom, and the loop-slot
# numbers (= the slot ids stored in each factory loop header) behind each row.
# Confirmed on hardware: a test tone written to slot 1 played from Back beats 1, and
# each factory loop (extracted from the backup) was matched to its button by ear.
GROUPS = [("backbeats", "Back beats", [1, 2, 3]), ("riffs", "Riffs", [4, 5, 6]),
          ("licks", "Licks", [7, 8, 9]), ("runs", "Runs", [10, 11, 12])]


def audio_of(slot_bytes):
    """The audio part of a slot: after the 12-byte header, up to the FF FF terminator."""
    ff = slot_bytes.find(b"\xFF\xFF", 12)
    return slot_bytes[12:ff]


def wav_bytes(pcm):
    """Wrap unsigned 8-bit 16 kHz samples in a WAV so the browser can play them."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(1); w.setframerate(RATE); w.writeframes(pcm)
    return buf.getvalue()


def give_to_user(path):
    """Files written while running under sudo should belong to the real user."""
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if uid and gid and os.geteuid() == 0:
        try:
            os.chown(path, int(uid), int(gid))
        except OSError:
            pass


class Studio:
    """All state behind the page. One instance per server; see the module notes
    for what each dictionary holds. Methods that touch the device take self.lock."""

    def __init__(self, backup, simulate, packs_root=HERE):
        self.backup = backup            # first 8 MB of ucreate_flash.bin (the chip is 8 MB;
                                        # a 16 MB dump repeats itself)
        self.packs_root = packs_root
        self.kits, self.files = [], []  # filled by scan(); files are referred to by index
        self.file_index = {}            # pack path relative to packs_root -> file index
        self.preview_cache = {}         # (fid, slot length, mode, start bar) -> conversion
        self.meta = {}         # sid -> {"bpm": source tempo, "fit": how, "target": play-at tempo}
        self.sent = {}         # sid -> what was last sent there (see module notes)
        if not simulate:
            try:
                with open(STATE_FILE) as fh:
                    self.sent = json.load(fh).get("sent", {})
            except (OSError, ValueError):
                pass
        self.simulate = simulate
        # In simulation one Simulated device persists for the whole run, so writes
        # are visible to later reads exactly as they would be on hardware.
        self.sim_dev = tool.Simulated(backup) if simulate else None
        self.lock = threading.Lock()    # one device operation at a time
        # [(word_start, word_end, ff_offset)] for the 14 loop slots, read from the
        # directory table in the backup. The table is never rewritten, so this is fixed.
        self.loops = tool.loop_slots(backup)
        # The 16 slots the page shows. "num" is the loop-slot number (1-14) or the
        # recording number (1 = A at word 0xF0000, 2 = B at word 0x100000).
        self.slots = {}
        for gid, glabel, nums in GROUPS:
            for i, n in enumerate(nums, 1):
                self.slots[f"L{n}"] = dict(id=f"L{n}", kind="loop", num=n, group=gid,
                                           label=f"{glabel} {i}", name=tool.LOOP_NAMES[n])
        # Loop slots 13/14 are the manual's "2 voice files (5 sec. each)". No button
        # plays them and their use is unknown (demo mode is a guess). Reset does not
        # copy them into the recordings. They are editable like any loop.
        self.slots["L13"] = dict(id="L13", kind="loop", num=13, group="voice", label="Voice file 1", name="voice1")
        self.slots["L14"] = dict(id="L14", kind="loop", num=14, group="voice", label="Voice file 2", name="voice2")
        # Recordings A/B: the user-recording slots (mic / line in on the device). Same
        # size as a loop slot. An empty one has a header starting 00 00 and 0x80 silence.
        self.slots["A"] = dict(id="A", kind="rec", num=1, group="rec", label="Recording A", name="A")
        self.slots["B"] = dict(id="B", kind="rec", num=2, group="rec", label="Recording B", name="B")
        self.factory = {sid: self._extract(backup, sid) for sid in self.slots}
        self.current = dict(self.factory)   # until refresh() reads the real device
        self.source = "backup file"
        self.pending = {}      # sid -> (bytes, filename)
        self.device = None     # serial string when last seen
        self.busy = False      # True while a background read or write runs
        self.log = []          # progress lines from tool.rmw(), shown on the page
        self._continue = False # the last logged print ended without a newline
        self.error = None
        self.version = 0

    def _range(self, sid):
        """(first word, end word) of a slot in flash."""
        s = self.slots[sid]
        if s["kind"] == "loop":
            w0, w1, _ = self.loops[s["num"] - 1]
            return w0, w1
        w0 = tool.REC_WORD[s["num"]]
        return w0, w0 + tool.SLOT_BYTES // 2

    def _extract(self, image, sid, base_word=0):
        """A slot's bytes from a memory image that starts at word `base_word`.
        Word addresses are converted to byte offsets with *2 (16-bit words)."""
        w0, w1 = self._range(sid)
        return image[(w0 - base_word) * 2:(w1 - base_word) * 2]

    def _open(self):
        """Open the device for one operation. Opening detaches macOS's mass-storage
        driver (hence sudo); closing hands the device back so macOS can remount it.
        Holding it open between operations is avoided on purpose."""
        if self.simulate:
            return self.sim_dev
        return tool.Device()

    def _close(self, dev):
        if not self.simulate:
            dev.close()

    def say(self, *a, **k):
        """Stand-in for print() inside ucreate_tool while a write runs, so its progress
        reaches the page. rmw() prints "erase", ", write", ", verified" on one line
        using end="", which is why continuation is tracked."""
        line = " ".join(str(x) for x in a)
        if line.startswith("Verified OK"):
            return   # replaced by a friendlier final line in write()
        if self._continue and self.log:
            self.log[-1] += line
        else:
            self.log.append(line.strip())
        self._continue = k.get("end", "\n") == ""
        print(*a, **k)

    def refresh(self):
        """Read every slot from the device."""
        with self.lock:
            self.busy = True
            self.error = None
            try:
                dev = self._open()
                try:
                    # One window covering the table and all 14 loop slots (about 1.1 MB),
                    # rounded out to whole pages: one read per 2 KB page, about 2 s on USB 1.1.
                    lo, hi = self.loops[0][0] - 0x100, self.loops[-1][1]
                    lo -= lo % tool.PAGE_W
                    hi += -hi % tool.PAGE_W
                    img = tool.read_window(dev, lo, hi)
                    cur = {}
                    for sid, s in self.slots.items():
                        if s["kind"] == "loop":
                            cur[sid] = self._extract(img, sid, lo)
                        else:
                            # Recordings start page-aligned; 40 pages cover the 80,014-byte slot.
                            w0, w1 = self._range(sid)
                            r = tool.read_window(dev, w0, w0 + 40 * tool.PAGE_W)
                            cur[sid] = r[:(w1 - w0) * 2]
                    self.current = cur
                    self.source = "simulated device" if self.simulate else "uCreate"
                    self.device = "Simulated uCreate" if self.simulate else "uCreate connected"
                finally:
                    self._close(dev)
            except tool.Abort as e:
                # No device / couldn't claim it: keep showing the backup's sounds.
                self.device = None
                self.source = "backup file"
                self.error = str(e)
            except Exception as e:  # USB errors etc.
                self.device = None
                self.source = "backup file"
                self.error = f"Couldn't read the uCreate: {e}"
            finally:
                self.busy = False
                self.version += 1

    def set_pending(self, sid, samples, filename, normalize=True):
        """Queue a sound for a slot. `samples` are floats in -1..1 at 16 kHz.

        Loop slots go through tool.loop_payload, which keeps the slot's original header
        and tail and its exact length (invariant 1). Recordings get a fresh header
        (tool.REC_HEADER, the "in use" form 34 12 ...) and a short fade at the end."""
        s = self.slots[sid]
        if normalize:
            peak = max((abs(x) for x in samples), default=0)
            if peak > 0:
                # 0.75 leaves headroom: the device sums several loops and clips easily.
                samples = [x * (0.75 / peak) for x in samples]
        if s["kind"] == "loop":
            _, payload = tool.loop_payload(self.backup, s["num"], samples)
        else:
            samples = list(samples[:tool.N_SAMPLES])
            for i in range(min(160, len(samples))):   # 10 ms fade-out avoids a click
                samples[-1 - i] *= i / 160
            payload = tool.to_slot(samples + [0.0] * (tool.N_SAMPLES - len(samples)))
        self.pending[sid] = (payload, filename)
        self.meta.pop(sid, None)
        self.version += 1

    # ------------------------------------------------------------------ packs
    def scan(self):
        """Find sample packs under packs_root (see ucreate_audio.scan_packs)."""
        if not audio:
            return
        self.kits, self.files = audio.scan_packs(self.packs_root)
        self.file_index = {self.rel(f["path"]): f["id"] for f in self.files}
        self.preview_cache = {}

    def rel(self, path):
        """A pack file's path relative to the packs folder: stable across rescans and
        restarts, unlike its index, so that's what meta and the state file store."""
        return os.path.relpath(path, self.packs_root)

    def slot_len(self, sid):
        """Number of audio samples a slot holds. Loop slots differ by a few samples
        (79,983-80,000 in the factory layout) because the table is kept as it is."""
        s = self.slots[sid]
        if s["kind"] == "loop":
            return self.loops[s["num"] - 1][2] - 12
        return tool.N_SAMPLES

    def convert(self, fid, sid, tempo, start_bar=0):
        """Samples (floats, 16 kHz) for pack file `fid` placed in slot `sid`, prepared
        to sound right when the uCreate is set to `tempo` BPM."""
        f = self.files[fid]
        key = (fid, self.slot_len(sid), round(tempo, 2), start_bar)
        if key in self.preview_cache:
            return self.preview_cache[key]
        x, sr = audio.read_audio(f["path"])
        n = self.slot_len(sid)
        info = {"bpm": None, "fit": "as is"}
        if f["kind"] == "lop":
            # Already device audio: copy as is (no tempo change, no level change).
            y = audio.fit_oneshot(x, sr, n)
        elif f["kind"] == "loop" and self.slots[sid]["kind"] == "loop":
            # A loop going into a loop slot: take 2 bars, stretch them to the play-at
            # tempo, then slow them so they fill the 5.0 s slot (ucreate_audio.fit_loop).
            bars = 2
            starts = max(1, (f["bars"] or 2) - bars + 1)
            y, how = audio.fit_loop(x, sr, f["bpm"], n, start_bar=min(start_bar, starts - 1),
                                    bars=bars, target=tempo)
            y = audio.level(y)
            info = {"bpm": f["bpm"], "fit": how, "target": tempo}
        else:
            # One-shots, and loops going into a recording slot: placed at original speed,
            # padded with silence or cut at the slot length.
            y = audio.level(audio.fit_oneshot(x, sr, n))
        out = (y, info)
        if len(self.preview_cache) > 64:
            self.preview_cache.clear()
        self.preview_cache[key] = out
        return out

    def assign(self, fid, sid, tempo, start_bar=0):
        """Convert pack file `fid` and queue it for slot `sid`."""
        y, info = self.convert(fid, sid, tempo, start_bar)
        f = self.files[fid]
        label = f["name"]
        if info["bpm"] and info["fit"] != "none needed" and "bpm" not in label.lower():
            label += f" (from {info['bpm']:g} BPM)"
        self.set_pending(sid, [float(v) for v in y], label, normalize=False)
        self.meta[sid] = dict(info, file=self.rel(f["path"]))

    def assign_kit(self, kid, tempo):
        """Fill pads from one kit. Saved sets (files named after slots) go back to
        their own slots; other kits are spread over the 4 rows by filename keywords
        (ucreate_audio.auto_assign)."""
        kit = next(k for k in self.kits if k["id"] == kid)
        picks = audio.auto_assign(kit, self.files)
        for sid, fid in picks.items():
            if sid in self.slots:
                self.assign(fid, sid, tempo)
        return picks

    def slot_bytes(self, sid):
        """What a slot will contain after the next send (pending, else current)."""
        return self.pending[sid][0] if sid in self.pending else self.current[sid]

    def set_zip(self):
        """All 16 slots as <pad name>.lop plus a set.json describing where each came from."""
        buf = io.BytesIO()
        names = {}
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for sid, s in self.slots.items():
                fn = f"{s['name']}.lop"
                z.writestr(fn, self.slot_bytes(sid))
                names[fn] = self.pending[sid][1] if sid in self.pending else ("factory" if self.slot_bytes(sid) == self.factory[sid] else "from device")
            z.writestr("set.json", json.dumps({"made_with": "uCreate loader", "rate": RATE, "slots": names}, indent=2))
        return buf.getvalue()

    def save_set(self, name):
        """Write all slots to <packs_root>/Saved sets/<name>/ as .lop files. The name
        comes from the browser, so it is reduced to safe characters (no path parts)."""
        name = re.sub(r"[^A-Za-z0-9 _.()-]", "", name).strip()[:60] or "My set"
        base = os.path.join(self.packs_root, "Saved sets")
        d = os.path.join(base, name)
        for p in (base, d):
            os.makedirs(p, exist_ok=True)
            give_to_user(p)
        for sid, s in self.slots.items():
            fp = os.path.join(d, f"{s['name']}.lop")
            with open(fp, "wb") as fh:
                fh.write(self.slot_bytes(sid))
            give_to_user(fp)
        self.scan()
        return name

    def packs_state(self):
        """Kits and files for the page, without local paths."""
        files = [{k: v for k, v in f.items() if k != "path"} for f in self.files]
        return dict(kits=self.kits, files=files, error=AUDIO_ERROR,
                    rubberband=bool(audio and (audio.shutil.which("rubberband") or audio.shutil.which("rubberband-r3"))))

    def write(self):
        """Send every pending change in one tool.rmw() call. rmw works out which 64 KB
        blocks the patches touch, then for each block: read, patch in memory, erase,
        verify erased, write, read back and compare, stopping at the first surprise.
        Runs in a background thread; the page polls /api/state for the log."""
        if not self.pending:
            return
        with self.lock:
            self.busy = True
            self.error = None
            self.log = []
            tool.print = self.say   # route rmw()'s progress output to the page
            try:
                sending = dict(self.pending)
                patches = [(self._range(sid)[0], data) for sid, (data, _) in sending.items()]
                names = ", ".join(self.slots[sid]["label"] for sid in self.pending)
                dev = self._open()
                try:
                    tool.rmw(dev, self.backup, patches, f"Sending {names}")
                finally:
                    self._close(dev)
                self.pending = {}
                self.remember_sent(sending)
                self.say("Sent and verified. Switch the uCreate off and on to hear the new sounds.")
            except tool.Abort as e:
                # rmw stopped on purpose (table mismatch, verify failure, refused block).
                # Its message says what happened; the restore-* commands undo partial work.
                self.error = str(e)
                self.say(str(e))
            except Exception as e:
                self.error = f"Sending failed: {e}"
                self.say(self.error)
            finally:
                tool.print = print
                self.busy = False
                self.version += 1
        self.refresh()   # show what is really on the device now

    def remember_sent(self, sending):
        """Record what each slot now holds, so labels and the play-at tempo survive a
        refresh or restart. Not saved to disk in --simulate mode."""
        for sid, (data, label) in sending.items():
            if data == self.factory[sid]:
                self.sent.pop(sid, None)
                continue
            m = self.meta.get(sid, {})
            self.sent[sid] = {"label": label, "bpm": m.get("bpm"), "target": m.get("target"),
                              "file": m.get("file"), "sha": sha(data)}
        if self.simulate:
            return
        try:
            with open(STATE_FILE, "w") as fh:
                json.dump({"sent": self.sent}, fh, indent=1)
            give_to_user(STATE_FILE)
        except OSError:
            pass

    def state(self):
        """Everything the page needs to draw the pads and status."""
        out = []
        for sid, s in self.slots.items():
            p = self.pending.get(sid)
            d = dict(s)
            d["pending"] = bool(p)
            d["filename"] = p[1] if p else None
            d["isFactory"] = (p[0] if p else self.current[sid]) == self.factory[sid]
            d["empty"] = set(audio_of(p[0] if p else self.current[sid])) <= {0x80}  # all silence
            d["length"] = len(audio_of(p[0] if p else self.current[sid]))
            # Fingerprint of what this slot will hold: the page caches pad audio by it,
            # so only pads that actually changed are fetched again.
            d["rev"] = sha(p[0] if p else self.current[sid])[:12]
            m = self.meta.get(sid) if p else None
            d["onDevice"] = None
            if not p:
                e = self.sent.get(sid)
                if e and e.get("sha") == sha(self.current[sid]):
                    m, d["onDevice"] = e, e["label"]   # the slot still holds what we sent
            d["sourceBpm"] = m.get("bpm") if m else None
            d["target"] = m.get("target") if m else None
            # Index of the pack file this slot's sound came from (None if it didn't, or
            # if that file is no longer in the packs folder).
            d["file"] = self.file_index.get(m.get("file")) if m else None
            out.append(d)
        return dict(slots=out, groups=[[g, l] for g, l, _ in GROUPS], device=self.device,
                    source=self.source, busy=self.busy, log=self.log[-12:], error=self.error,
                    simulate=self.simulate, version=self.version, rate=RATE, deviceBpm=DEVICE_BPM)


def tool_lop_audio(data):
    """Audio bytes of an uploaded .lop file (same rule as audio_of, plus a format check:
    bytes 2-3 are 60 00 in every factory, U-load and LopGen file seen so far)."""
    if len(data) < 14 or data[2:4] != b"\x60\x00":
        raise ValueError("not a .lop file")
    end = data.find(b"\xFF\xFF", 12)
    return data[12:end if end > 0 else len(data)]


def make_handler(studio, token, html_path):
    """The HTTP request handler. Security model: see invariant 4 in the module notes."""
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass   # keep Terminal quiet; errors are reported to the page instead

        def _ok_origin(self):
            # Reject requests whose Host isn't localhost: blocks DNS-rebinding attacks,
            # where a web page makes its own domain resolve to 127.0.0.1.
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost")

        def _send(self, code, body, ctype="application/json"):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _auth(self, q):
            # The key is accepted as a header (fetch calls) or ?t= (the first page load
            # and plain download links). Constant-time compare.
            t = self.headers.get("X-Token") or q.get("t", [""])[0]
            return self._ok_origin() and secrets.compare_digest(t, token)

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")   # browsers ask without the key
            if not self._auth(q):
                return self._send(403, "Open the link printed in Terminal (it includes an access key).", "text/plain")
            if u.path == "/":
                return self._send(200, open(html_path, encoding="utf-8").read().replace("__TOKEN__", token),
                                  "text/html; charset=utf-8")
            if u.path == "/api/state":
                return self._send(200, studio.state())
            if u.path.startswith("/api/audio/"):
                sid = u.path.rsplit("/", 1)[1]
                if sid not in studio.slots:
                    return self._send(404, {"error": "no such slot"})
                which = q.get("v", ["auto"])[0]
                if which == "factory":
                    data = studio.factory[sid]
                elif which == "current" or sid not in studio.pending:
                    data = studio.current[sid]
                else:
                    data = studio.pending[sid][0]
                return self._send(200, wav_bytes(audio_of(data)), "audio/wav")
            if u.path == "/api/packs":
                if q.get("rescan"):
                    studio.scan()
                return self._send(200, studio.packs_state())
            if u.path.startswith("/api/preview/"):
                try:
                    fid = int(u.path.rsplit("/", 1)[1])
                    sid = q.get("slot", ["L1"])[0]
                    f = studio.files[fid]
                    tempo = parse_tempo(q.get("tempo", [None])[0], q.get("mode", [None])[0], f["bpm"])
                    y, _ = studio.convert(fid, sid if sid in studio.slots else "L1", tempo)
                except (ValueError, IndexError):
                    return self._send(404, {"error": "no such file"})
                except Exception as e:
                    return self._send(500, {"error": f"Couldn't convert: {e}"})
                # Same quantization as a real write (0..254), so the preview is exact.
                pcm = bytes(max(0, min(254, int(round(128 + 127 * v)))) for v in y)
                return self._send(200, wav_bytes(pcm), "audio/wav")
            if u.path.startswith("/api/lop/"):
                sid = u.path.rsplit("/", 1)[1]
                if sid not in studio.slots:
                    return self._send(404, {"error": "no such slot"})
                self.send_response(200)
                data = studio.slot_bytes(sid)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{studio.slots[sid]["name"]}.lop"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if u.path == "/api/set.zip":
                data = studio.set_zip()
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", 'attachment; filename="ucreate-set.zip"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self._send(404, {"error": "not found"})

        def do_POST(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if not self._auth(q):
                return self._send(403, {"error": "forbidden"})
            # Largest legitimate body is a float32 upload of one slot (~320 KB); cap at 640 KB.
            n = int(self.headers.get("Content-Length") or 0)
            if n > 4 * tool.N_SAMPLES * 2:
                return self._send(413, {"error": "too large"})
            body = self.rfile.read(n) if n else b""
            parts = u.path.strip("/").split("/")
            if len(parts) < 2:
                return self._send(404, {"error": "not found"})
            if studio.busy and parts[1] in ("write", "refresh"):
                return self._send(409, {"error": "busy"})
            if parts[:2] == ["api", "upload"] and len(parts) == 3 and parts[2] in studio.slots:
                # Dropped audio files are decoded, trimmed and resampled to 16 kHz in the
                # browser (Web Audio's OfflineAudioContext), then sent as float32 samples.
                if len(body) % 4:
                    return self._send(400, {"error": "expected float32 samples"})
                samples = list(struct.unpack(f"<{len(body) // 4}f", body))
                name = unquote(self.headers.get("X-Filename") or "sound")[:120]
                studio.set_pending(parts[2], samples, name, self.headers.get("X-Normalize", "1") == "1")
                return self._send(200, studio.state())
            if parts[:2] == ["api", "uploadlop"] and len(parts) == 3 and parts[2] in studio.slots:
                try:
                    pcm = tool_lop_audio(body)
                except ValueError:
                    return self._send(400, {"error": "That isn't a .lop file."})
                samples = [(b - 128) / 128 for b in pcm]
                n = studio.slot_len(parts[2])
                samples = (samples + [0.0] * n)[:n]
                name = unquote(self.headers.get("X-Filename") or "sound.lop")[:120]
                studio.set_pending(parts[2], samples, name, normalize=False)
                return self._send(200, studio.state())
            if parts[:2] == ["api", "assign"] or parts[:2] == ["api", "assignkit"] or parts[:2] == ["api", "saveset"]:
                if not audio:
                    return self._send(500, {"error": AUDIO_ERROR})
                try:
                    req = json.loads(body or b"{}")
                    if parts[1] == "assign":
                        if req.get("slot") not in studio.slots:
                            return self._send(400, {"error": "no such slot"})
                        f = studio.files[int(req["file"])]
                        tempo = parse_tempo(req.get("tempo"), req.get("mode"), f["bpm"])
                        studio.assign(int(req["file"]), req["slot"], tempo, int(req.get("startBar", 0)))
                    elif parts[1] == "assignkit":
                        kit = next(k for k in studio.kits if k["id"] == int(req["kit"]))
                        tempo = parse_tempo(req.get("tempo"), req.get("mode"), kit["bpm"])
                        studio.assign_kit(int(req["kit"]), tempo)
                    else:
                        saved = studio.save_set(str(req.get("name", "")))
                        st = studio.state(); st["saved"] = saved
                        return self._send(200, st)
                except (KeyError, ValueError, IndexError, StopIteration):
                    return self._send(400, {"error": "bad request"})
                except Exception as e:
                    return self._send(500, {"error": f"Couldn't convert that sound: {e}"})
                return self._send(200, studio.state())
            if parts == ["api", "factoryall"]:
                for sid in studio.slots:
                    if studio.current[sid] == studio.factory[sid]:
                        studio.pending.pop(sid, None)
                    else:
                        studio.pending[sid] = (studio.factory[sid], "Factory sound")
                    studio.meta.pop(sid, None)
                studio.version += 1
                return self._send(200, studio.state())
            if parts == ["api", "revertall"]:
                studio.pending.clear(); studio.meta.clear(); studio.version += 1
                return self._send(200, studio.state())
            if parts[:2] == ["api", "revert"] and len(parts) == 3 and parts[2] in studio.slots:
                studio.pending.pop(parts[2], None); studio.version += 1
                return self._send(200, studio.state())
            if parts[:2] == ["api", "factory"] and len(parts) == 3 and parts[2] in studio.slots:
                sid = parts[2]
                if studio.current[sid] == studio.factory[sid]:
                    studio.pending.pop(sid, None)   # already factory: nothing to send
                else:
                    studio.pending[sid] = (studio.factory[sid], "Factory sound")
                studio.version += 1
                return self._send(200, studio.state())
            if parts == ["api", "write"]:
                threading.Thread(target=studio.write, daemon=True).start()
                return self._send(202, {"ok": True})
            if parts == ["api", "refresh"]:
                threading.Thread(target=studio.refresh, daemon=True).start()
                return self._send(202, {"ok": True})
            self._send(404, {"error": "not found"})

    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backup", default=os.path.join(HERE, "ucreate_flash.bin"))
    ap.add_argument("--simulate", action="store_true")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--packs", default=HERE, help="folder to look for sample packs in (default: this folder)")
    a = ap.parse_args()
    if not os.path.exists(a.backup):
        sys.exit(f"Backup {a.backup} not found. Run ucreate_probe.py --dump first.")
    backup = open(a.backup, "rb").read()[: 8 << 20]   # the chip is 8 MB; see Studio.__init__
    studio = Studio(backup, a.simulate, os.path.abspath(a.packs))
    studio.scan()
    if AUDIO_ERROR:
        print("Note:", AUDIO_ERROR)
    studio.refresh()
    if studio.error:
        print("Note:", studio.error, "\nShowing the sounds from the backup file; plug in the uCreate and press Reconnect.")

    # A new random key every run; it's in the printed link and nowhere else.
    token = secrets.token_urlsafe(16)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(studio, token, os.path.join(HERE, "studio.html")))
    url = f"http://127.0.0.1:{a.port}/?t={token}"
    print(f"\nuCreate studio is running. Open:\n  {url}\nPress Ctrl-C here to quit.\n")
    if not a.no_browser:
        # Under sudo, open the browser as the real user, not as root.
        user = os.environ.get("SUDO_USER")
        cmd = ["sudo", "-u", user, "open", url] if (user and os.geteuid() == 0) else ["open", url]
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nBye.")


if __name__ == "__main__":
    main()
