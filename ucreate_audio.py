"""
ucreate_audio.py - turning sound files into uCreate slots.

Every loop slot on the uCreate holds 5.0 s of 16 kHz audio, and the factory loops
are all two bars at 96 BPM (8 beats in exactly 5.0 s), 96 being the device's
default tempo. The device changes tempo like a turntable: at T BPM it plays every
slot T/96 times faster, so pitch rises with tempo (confirmed on hardware).

So a loop is prepared for the tempo T the user will play the uCreate at:
  1. stretch it (keeping pitch) from its own tempo to T; skipped when T is the
     loop's own tempo, so no processing artifacts at all in that case;
  2. slow it down like a tape so its two bars fill the 5.0 s slot (its 96 BPM form);
  3. the device's speed-up at T restores the original pitch exactly.
T = 96 gives a loop that plays correctly at power-on, alongside the factory loops.
The stretch is a transient-aware WSOLA, or Rubber Band if `rubberband` is installed.
Doing both steps at once: stretch at a sample rate of 16000*T/96, which makes the
stretched 2 bars exactly the slot length.

Also: reading WAV (PCM or float, any rate, any channel count) and .lop files,
reading a tempo from a file or folder name, and scanning sample packs.

Run `python3 ucreate_audio.py` for a self-test (synthetic signals, needs only numpy).


NOTES FOR PEOPLE (AND AGENTS) WORKING ON THIS
==============================================

Hardware facts this module relies on (all tested on a real unit, Dec 2026)
-------------------------------------------------------------------------
* Playback is unsigned 8-bit at 16 kHz: a 440/880/1760 Hz test tone written to a
  recording slot played back at the expected pitch and length.
* Factory loops are 80,000 samples = 5.0 s = 2 bars at 96 BPM (two of them line up
  exactly with a 96 BPM grid; the others are consistent with it).
* The tempo is varispeed: pressing BPM + while a factory loop played raised its pitch
  ("chipmunks"). So at T BPM the device plays every slot T/96 times faster.
* The device has no tempo display. Holding BPM returns it to 96 (manual), so 96 is the
  only tempo that can be set exactly; tapping BPM sets the tempo from your taps.

Why not the obvious approaches
------------------------------
* Padding a 4.0 s loop (2 bars at 120 BPM) with silence: the slot always loops at
  5.0 s, so you'd hear a gap and the loop would drift against every other loop.
* Speeding it to 5.0 s like a tape: correct timing, but the pitch drops (by 96/120,
  almost 4 semitones) unless the device is then set to 120 BPM. That IS the right
  answer when the user plays at the loop's own tempo, so it's what "Kit's own tempo"
  does (fit_loop returns how="tape"); for any other play-at tempo a pitch-preserving
  stretch is needed first.

The built-in stretch, and a bug worth knowing about
---------------------------------------------------
stretch_builtin() cuts the audio at drum hits (onsets()), copies the first 12 ms of
each hit untouched, and time-stretches only the sound between hits with WSOLA. That
keeps attacks crisp and lands every hit on the new grid instead of smearing or
doubling it, which plain WSOLA does to drums.

Every cut joins two independently stretched pieces, so the waveform's phase jumps at
the join. On a real hit nobody hears that. On a steady note it adds up: the first
onset detector (4 ms energy frames, compared with the previous frame only) found 41
"hits" in a pure 110 Hz tone, and the stretched tone came out at 112 Hz (+1.8%, about
a third of a semitone). onsets() now compares each frame with the loudest level of the
previous 40 ms and needs a 5 dB rise: a steady tone gives no cuts and exact pitch.
9 dB was tried too; it also fixed the pitch but missed hi-hats between kicks, letting
drum timing drift by 10-14 ms. 5 dB keeps both right (results below).

How it was verified, and how to check changes
---------------------------------------------
* Pitch: for real loops, don't use the single loudest FFT bin; on bass lines it jumps
  between notes and harmonics and gave misleading 0.92-0.98 "ratios". Compare the
  average log-frequency spectrum of input and output and find the shift that lines
  them up. Measured that way, the built-in stretch and Rubber Band both give a ratio of
  1.000 (0.17% resolution) on bass, synth and full-mix MusicRadar loops at play-at
  tempos of 96 and 110, and tape mode gives 1.000 at the loop's own tempo.
* Timing: use the tape version as the reference, since resampling moves every hit to
  exactly the right place, then cross-correlate onset envelopes in 0.25 s windows.
  Median offset on MusicRadar drum loops at 96 BPM: built-in 4-6 ms, Rubber Band
  2-6 ms, plain WSOLA 8-12 ms.
* Robustness: all 223 sounds in the MusicRadar "Berlin Beat" pack (125 loops in both
  tempo modes plus 98 one-shots) convert to exactly the slot length without errors.
* self_test() at the bottom repeats the synthetic parts of this (pitch on a pure tone,
  onset counts, hit positions, output lengths). Run it after changing anything here.
  Current results: pitch within 0.4%, every hit within 1.6 ms of its exact position.
  When measuring hit timing, locate hits by their energy peak, not with onsets():
  onsets() reports the quiet point before an attack, which on a steady tone can be
  any zero crossing within a period and adds up to ~10 ms of measurement noise.
"""
import os, re, shutil, struct, subprocess, tempfile, wave
import numpy as np

RATE = 16000
DEVICE_BPM = 96.0
AUDIO_EXT = (".wav", ".wave", ".lop")
SKIP_DIRS = {"__pycache__", ".git", "node_modules", ".Trash"}


# ----------------------------------------------------------------------------- reading
def _wav_header(path):
    """Return (fmt_tag, channels, rate, bits, data_offset, data_bytes)."""
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise ValueError("not a WAV file")
        fmt = None
        while True:
            ch = f.read(8)
            if len(ch) < 8:
                break
            cid, size = ch[:4], struct.unpack("<I", ch[4:])[0]
            if cid == b"fmt ":
                body = f.read(size)
                tag, chans, rate, _, _, bits = struct.unpack("<HHIIHH", body[:16])
                if tag == 0xFFFE and len(body) >= 26:
                    tag = struct.unpack("<H", body[24:26])[0]
                fmt = (tag, chans, rate, bits)
            elif cid == b"data":
                if fmt is None:
                    raise ValueError("WAV data before format")
                off = f.tell()
                f.seek(0, 2)
                size = min(size, f.tell() - off)
                return fmt + (off, size)
            else:
                f.seek(size, 1)
            if size % 2:
                f.seek(1, 1)
    raise ValueError("WAV has no audio data")


def wav_info(path):
    tag, ch, rate, bits, off, size = _wav_header(path)
    frames = size // max(1, ch * bits // 8)
    return rate, frames / rate


def read_wav(path):
    tag, ch, rate, bits, off, size = _wav_header(path)
    with open(path, "rb") as f:
        f.seek(off)
        raw = f.read(size)
    width = bits // 8
    raw = raw[: len(raw) // (width * ch) * width * ch]
    if tag == 3 and bits == 32:
        x = np.frombuffer(raw, "<f4").astype(np.float64)
    elif tag == 3 and bits == 64:
        x = np.frombuffer(raw, "<f8").astype(np.float64)
    elif tag == 1 and bits == 8:
        x = (np.frombuffer(raw, np.uint8).astype(np.float64) - 128) / 128
    elif tag == 1 and bits == 16:
        x = np.frombuffer(raw, "<i2") / 32768.0
    elif tag == 1 and bits == 24:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
        x = ((b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)) << 8 >> 8) / 8388608.0
    elif tag == 1 and bits == 32:
        x = np.frombuffer(raw, "<i4") / 2147483648.0
    else:
        raise ValueError(f"unsupported WAV format (tag {tag}, {bits}-bit)")
    return x.reshape(-1, ch).mean(axis=1), rate


def lop_audio(data):
    """The audio bytes of a .lop file / slot: after the 12-byte header, up to FF FF."""
    if len(data) < 14 or data[2:4] != b"\x60\x00":
        raise ValueError("not a .lop file")
    end = data.find(b"\xFF\xFF", 12)
    return data[12:end if end > 0 else len(data)]


def read_lop(path):
    a = np.frombuffer(lop_audio(open(path, "rb").read()), np.uint8).astype(np.float64)
    return (a - 128) / 128, RATE


def read_audio(path):
    return read_lop(path) if path.lower().endswith(".lop") else read_wav(path)


def audio_info(path):
    if path.lower().endswith(".lop"):
        return RATE, len(lop_audio(open(path, "rb").read())) / RATE
    return wav_info(path)


# ----------------------------------------------------------------------------- DSP
def _fftconvolve(x, h):
    n = len(x) + len(h) - 1
    m = 1 << (n - 1).bit_length()
    y = np.fft.irfft(np.fft.rfft(x, m) * np.fft.rfft(h, m), m)[:n]
    d = (len(h) - 1) // 2
    return y[d:d + len(x)]


def resample(x, n_out):
    """Resample x so that it spans exactly n_out samples (band-limited)."""
    x = np.asarray(x, dtype=np.float64)
    if n_out <= 0 or len(x) == 0:
        return np.zeros(max(0, n_out))
    ratio = n_out / len(x)
    if ratio < 1.0:  # anti-alias low-pass at the new Nyquist
        fc = 0.47 * ratio
        taps = min(4095, int(10 / fc)) | 1
        t = np.arange(taps) - taps // 2
        h = 2 * fc * np.sinc(2 * fc * t) * np.blackman(taps)
        x = _fftconvolve(x, h / h.sum())
    pos = (np.arange(n_out) + 0.5) / ratio - 0.5
    return np.interp(pos, np.arange(len(x)), x)


def onsets(x, sr=RATE, min_gap=0.09, rise_db=5.0):
    """Sample positions of percussive onsets (always includes 0).

    An onset is a jump in high-frequency energy of at least `rise_db` above the
    loudest level of the preceding ~40 ms, so steady tones and sustained notes don't
    count (cutting them would add phase jumps and shift the pitch). Each cut is moved
    back to the quietest point just before the attack.

    Thresholds were tuned on MusicRadar drum, bass and synth loops plus synthetic tones;
    see the module notes before changing `rise_db` or the 40 ms look-back."""
    x = np.asarray(x, dtype=np.float64)
    hop, win = int(sr * 0.004), int(sr * 0.016)
    hp = np.diff(x, prepend=x[0])                       # emphasise attacks
    n = (len(hp) - win) // hop
    if n < 12:
        return [0]
    sq = np.concatenate([[0.0], np.cumsum(hp ** 2)])
    idx = np.arange(n) * hop
    e = (sq[idx + win] - sq[idx]) / win
    db = 10 * np.log10(e + 1e-12)
    floor = db.max() - 45                               # ignore near-silence
    look = int(0.04 * sr / hop)
    out, last = [0], -10 ** 9
    for i in range(look + 2, n - 1):
        prev = db[i - look:i - 1].max()
        if db[i] > floor and db[i] - prev >= rise_db and db[i] >= db[i + 1] - 1:
            p = idx[i] + win // 2
            if p - last >= min_gap * sr and p - out[-1] >= min_gap * sr:
                lo = max(out[-1] + 1, p - win)
                q = lo + int(np.argmin(np.abs(x[lo:p]))) if p > lo else p
                out.append(q)
                last = p
    return out


def wsola(x, n_out, frame=384, tol=96):
    """Pitch-preserving time-scale change of x to exactly n_out samples.

    WSOLA (waveform-similarity overlap-add): Hann-windowed frames (384 samples, 24 ms
    at 16 kHz) are laid down every frame/2 samples in the output. Each one is taken from
    near its ideal input position, shifted by up to `tol` samples to where it best
    matches the natural continuation of the previous frame, so the waveform stays
    continuous and the pitch is unchanged. `tol` must cover at least half a period of
    the lowest note (96 samples = 6 ms covers down to about 83 Hz).
    Short pieces get a smaller window rather than plain resampling: an earlier version
    resampled them, which shifted the pitch of busy bass lines."""
    x = np.asarray(x, dtype=np.float64)
    n_in = len(x)
    if n_in == 0:
        return np.zeros(n_out)
    if n_in < 2 * frame or n_out < 2 * frame:      # short piece: shrink the window
        frame = max(64, min(n_in, n_out) // 2 // 2 * 2)
        tol = frame // 4
        if n_in < 128 or n_out < 128:
            return resample(x, n_out)
    hs = frame // 2
    alpha = n_out / n_in
    ha = hs / alpha
    w = np.hanning(frame)
    xp = np.concatenate([np.zeros(tol), x, np.zeros(frame + tol + hs)])
    y = np.zeros(n_out + frame)
    ws = np.zeros(n_out + frame)
    prev = 0
    k = 0
    while k * hs < n_out:
        ideal = int(round(k * ha))
        if k == 0:
            pos = 0
        else:
            tmpl = xp[tol + prev + hs: tol + prev + hs + frame]
            lo = ideal  # index into xp, which is shifted by tol
            region = xp[lo: lo + frame + 2 * tol]
            if len(region) < frame + 2 * tol or not tmpl.any():
                pos = ideal
            else:
                c = np.correlate(region, tmpl, mode="valid")
                pos = ideal - tol + int(np.argmax(c))
        pos = max(0, min(pos, n_in - 1))
        seg = xp[tol + pos: tol + pos + frame]
        o = k * hs
        y[o:o + frame] += seg * w
        ws[o:o + frame] += w
        prev = pos
        k += 1
    y = y[:n_out] / np.maximum(ws[:n_out], 1e-3)
    return y


def stretch_builtin(x, n_out):
    """Transient-preserving stretch: split at onsets, keep each attack intact,
    WSOLA the body, so hits land exactly on the new grid and never double up.

    Piece boundaries are scaled positions of the original onsets, so timing errors
    can't accumulate across the loop. Each join is smoothed with a 16-sample blend into
    the audio that originally led into the hit. See the module notes for why false
    onsets matter (they shift the pitch)."""
    x = np.asarray(x, dtype=np.float64)
    alpha = n_out / max(1, len(x))
    cuts = onsets(x) + [len(x)]
    out = []
    done = 0
    for a, b in zip(cuts[:-1], cuts[1:]):
        target_end = int(round(b * alpha)) if b < len(x) else n_out
        tlen = target_end - done
        seg = x[a:b]
        if tlen <= 0 or len(seg) == 0:
            continue
        keep = min(len(seg), tlen, int(0.012 * RATE))        # 12 ms attack, untouched
        body = seg[keep:]
        rest = tlen - keep
        piece = seg[:keep]
        if rest > 0:
            piece = np.concatenate([piece, wsola(body, rest) if len(body) else np.zeros(rest)])
        if out and a >= 16 and len(out[-1]) >= 16:
            # blend the end of the previous piece into the audio that originally led
            # into this attack, so the join is continuous
            f = np.linspace(0, 1, 16)
            out[-1][-16:] = out[-1][-16:] * (1 - f) + x[a - 16:a] * f
        out.append(piece[:tlen].copy())
        done += len(out[-1])
    y = np.concatenate(out) if out else np.zeros(n_out)
    if len(y) != n_out:
        y = np.concatenate([y, np.zeros(max(0, n_out - len(y)))])[:n_out]
    return y


def stretch_rubberband(x, n_out):
    exe = shutil.which("rubberband") or shutil.which("rubberband-r3")
    if not exe:
        return None
    with tempfile.TemporaryDirectory() as d:
        a, b = os.path.join(d, "in.wav"), os.path.join(d, "out.wav")
        with wave.open(a, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
            w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
        r = subprocess.run([exe, "-q", "-t", f"{n_out / len(x):.6f}", "--crisp", "6", a, b],
                           capture_output=True)
        if r.returncode != 0 or not os.path.exists(b):
            return None
        y, sr = read_wav(b)
    return resample(y, n_out) if len(y) != n_out else y


def stretch(x, n_out, engine="auto"):
    if engine in ("auto", "rubberband"):
        y = stretch_rubberband(x, n_out)
        if y is not None:
            return y, "Rubber Band"
    return stretch_builtin(x, n_out), "built-in"


def level(x, rms_target=0.25, peak_max=0.9):
    """Even out loudness (factory loops sit around 0.2-0.3 RMS) without clipping."""
    x = np.asarray(x, dtype=np.float64)
    rms = float(np.sqrt(np.mean(x ** 2))) if len(x) else 0.0
    peak = float(np.max(np.abs(x))) if len(x) else 0.0
    if rms < 1e-5:
        return x
    return x * min(rms_target / rms, peak_max / peak)


# ----------------------------------------------------------------------------- tempo
BPM_RE = re.compile(r"(\d{2,3}(?:\.\d+)?)\s*[-_ ]?\s*bpm", re.I)


def bpm_from_text(text):
    for m in BPM_RE.finditer(text):
        v = float(m.group(1))
        if 40 <= v <= 240:
            return v
    return None


def describe_loop(dur, bpm):
    """(beats, bars, is_whole_bars) for a file of `dur` seconds at `bpm`."""
    beats = dur * bpm / 60
    bars = beats / 4
    whole = round(bars) >= 1 and abs(bars - round(bars)) < 0.03 * max(1, round(bars))
    return beats, bars, whole


def guess_bpm(dur):
    """A file with no tempo in its name: assume 1, 2, 4 or 8 bars, nearest 120 BPM."""
    best = None
    for bars in (1, 2, 4, 8):
        b = 240 * bars / dur
        if 70 <= b <= 180 and (best is None or abs(b - 120) < abs(best - 120)):
            best = b
    return best


def fit_loop(x, sr, bpm, n_out, mode="stretch", start_bar=0, bars=2, engine="auto", target=None):
    """Make a `bars`-bar section of a loop at `bpm` fill n_out samples, prepared so it
    sounds at its original pitch when the uCreate is set to `target` BPM.
    Older callers: mode "stretch" = target 96, mode "tape" = target is the loop's bpm.
    Returns (samples, how) where how is "none needed", "tape" or the stretch engine."""
    spb = 60.0 * sr / bpm                    # samples per beat in the source
    need = int(round(bars * 4 * spb))
    total_bars = max(1, int(round(len(x) / (4 * spb))))
    loop_len = int(round(total_bars * 4 * spb))
    src = x[:loop_len] if len(x) >= loop_len else np.concatenate([x, np.zeros(loop_len - len(x))])
    while len(src) < need + int(start_bar * 4 * spb):                  # 1-bar loop: repeat it
        src = np.concatenate([src, src[:loop_len]])
    a = int(round(start_bar * 4 * spb))
    seg = src[a:a + need]
    if target is None:
        target = DEVICE_BPM if mode == "stretch" else bpm
    # Work at the rate the device will effectively play at when set to `target`.
    # At that rate, 2 bars at `target` BPM are exactly n_out samples, so the stretch
    # goes straight to the slot length and no further resampling is needed.
    work_rate = RATE * target / DEVICE_BPM
    m = int(round(len(seg) * work_rate / sr))
    if abs(m - n_out) <= 0.003 * n_out:                  # loop is already at `target`
        how = "none needed" if abs(target - DEVICE_BPM) < 0.5 else "tape"
        return resample(seg, n_out), how
    return stretch(resample(seg, m), n_out, engine)


def fit_oneshot(x, sr, n_out):
    y = resample(x, int(round(len(x) * RATE / sr))) if sr != RATE else np.asarray(x, float)
    if len(y) > n_out:
        y = y[:n_out].copy()
        y[-160:] *= np.linspace(1, 0, 160)
    return np.concatenate([y, np.zeros(n_out - len(y))])


# ----------------------------------------------------------------------------- packs
HIT_DIR = re.compile(r"(drum[ _-]?hits?|one[ _-]?shots?|hits?$|perc[ _-]?hits?|samples?$)", re.I)
SLOT_WORDS = ["backbeats1", "backbeats2", "backbeats3", "riffs1", "riffs2", "riffs3",
              "licks1", "licks2", "licks3", "runs1", "runs2", "runs3", "voice1", "voice2"]
ROW_WORDS = {
    "backbeats": ["beat", "drum", "groove", "break", "perc", "kick", "hat", "snare", "top", "rhythm"],
    "riffs": ["bass", "riff", "arp", "chord", "stab", "seq", "guitar", "keys", "piano", "organ"],
    "licks": ["lead", "lick", "synth", "bell", "melod", "pluck", "tin", "buzz", "ticker", "hook", "ring", "delay", "pop", "chunk"],
    "runs": ["mix", "fill", "atmos", "pad", "fx", "wobble", "ditz", "glitch", "noise", "vocal", "knackered", "sweep", "riser"],
}


def slot_hint(stem):
    s = re.sub(r"[^a-z0-9]", "", stem.lower())
    for i, w in enumerate(SLOT_WORDS, 1):
        if w in s:
            return f"L{i}"
    m = re.fullmatch(r"(?:rec(?:ording)?)?([ab])", s)
    if m:
        return m.group(1).upper()
    return None


def scan_packs(root):
    """Walk `root`; every folder with audio files becomes a kit."""
    kits = {}
    files = []
    root = os.path.abspath(root)
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in SKIP_DIRS and not d.startswith(".") and not d.startswith("check"))
        rel = os.path.relpath(dp, root)
        if rel == ".":
            continue                                   # loose files in the project folder
        for fn in sorted(fns):
            if not fn.lower().endswith(AUDIO_EXT) or fn.startswith(("preview_", "._")) or "_8k" in fn:
                continue
            path = os.path.join(dp, fn)
            parts = rel.split(os.sep)
            hit_dir = bool(HIT_DIR.search(parts[-1]))
            merge = hit_dir and len(parts) > 2          # Kit/Drum_Hits joins Kit; Pack/Hits stays a kit
            kit_parts = parts[:-1] if merge else parts
            kit_key = "/".join(kit_parts)
            try:
                sr, dur = audio_info(path)
            except Exception:
                continue
            stem = os.path.splitext(fn)[0]
            if kit_key not in kits:
                kname = " / ".join(kit_parts[1:][-2:]) if len(kit_parts) > 2 else kit_parts[-1]
                kits[kit_key] = dict(id=len(kits), key=kit_key, pack=kit_parts[0], name=kname,
                                     bpm=bpm_from_text(kit_parts[-1]), files=[])
            kit = kits[kit_key]
            bpm, src = bpm_from_text(stem), "name"
            if bpm is None and kit["bpm"]:
                bpm, src = kit["bpm"], "folder"
            kind = "lop" if fn.lower().endswith(".lop") else "oneshot" if hit_dir else "loop"
            if kind == "lop":
                bpm = None
            if kind == "loop":
                if bpm is None:
                    g = guess_bpm(dur)
                    if g and dur >= 1.0:
                        bpm, src = g, "guess"
                if bpm is None or not describe_loop(dur, bpm)[2]:
                    kind = "oneshot"
            beats = dur * bpm / 60 if bpm else None
            f = dict(id=len(files), kit=kit["id"], path=path, name=stem, ext=os.path.splitext(fn)[1].lower(),
                     dur=round(dur, 3), rate=sr, bpm=bpm, bpmSource=src if bpm else None,
                     beats=round(beats, 2) if beats else None,
                     bars=int(round(beats / 4)) if (beats and kind == "loop") else None,
                     kind=kind, hint=slot_hint(stem))
            files.append(f)
            kit["files"].append(f["id"])
    out = [k for k in kits.values() if k["files"]]
    for k in out:
        bpms = [files[i]["bpm"] for i in k["files"] if files[i]["kind"] == "loop" and files[i]["bpm"]]
        if not k["bpm"] and bpms:
            k["bpm"] = max(set(bpms), key=bpms.count)
        k["loops"] = sum(1 for i in k["files"] if files[i]["kind"] == "loop")
    return out, files


def auto_assign(kit, files):
    """Choose files for the 12 button slots (and A/B/voices if a set names them)."""
    picks = {}
    ids = list(kit["files"])
    for i in ids:                                      # exact slot names first (saved sets)
        h = files[i]["hint"]
        if h and h not in picks:
            picks[h] = i
    if picks:
        return picks
    loops = [i for i in ids if files[i]["kind"] == "loop"]
    rows = {r: [] for r in ROW_WORDS}
    rest = []

    def score(name, words):
        n = name.lower()
        return max((len(words) - k for k, w in enumerate(words) if w in n), default=0)

    order = sorted(loops, key=lambda i: (0 if "full" in files[i]["name"].lower() else 1, files[i]["name"]))
    for i in order:
        n = files[i]["name"]
        best = max(ROW_WORDS, key=lambda r: score(n, ROW_WORDS[r]))
        if score(n, ROW_WORDS[best]) and len(rows[best]) < 3:
            rows[best].append(i)
        else:
            rest.append(i)
    for r in rows:                                     # top up short rows with leftovers
        while len(rows[r]) < 3 and rest:
            rows[r].append(rest.pop(0))
    base = {"backbeats": 1, "riffs": 4, "licks": 7, "runs": 10}
    for r, lst in rows.items():
        for k, i in enumerate(lst):
            picks[f"L{base[r] + k}"] = i
    return picks


# ----------------------------------------------------------------------------- self-test
def self_test(verbose=True):
    """Quick checks on synthetic signals. Returns True if everything passes."""
    results = []

    def check(name, ok, detail):
        results.append(ok)
        if verbose:
            print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")

    def peak_hz(y, rate, lo=80, hi=150):
        n = 1 << 20
        Y = np.abs(np.fft.rfft(y * np.hanning(len(y)), n))
        f = np.fft.rfftfreq(n, 1 / rate)
        m = (f > lo) & (f < hi)
        return f[m][np.argmax(Y[m])]

    # 1. A steady tone has no onsets; the same tone with 8 hits has 8 (one per beat).
    t = np.arange(4 * RATE) / RATE
    tone = 0.4 * np.sin(2 * np.pi * 110 * t) + 0.2 * np.sin(2 * np.pi * 220 * t)
    hits = tone.copy()
    for b in range(8):
        i = b * RATE // 2
        hits[i:i + 150] += np.random.RandomState(b).randn(150) * np.exp(-np.arange(150) / 30)
    n_tone, n_hits = len(onsets(tone)), len(onsets(hits))
    check("onsets on a steady tone", n_tone == 1, f"{n_tone} (want 1, the start)")
    check("onsets on a tone with 8 hits", n_hits == 8, f"{n_hits} (want 8)")

    # 2. A 2-bar loop at 120 BPM (44.1 kHz source), prepared for several play-at tempos.
    #    Heard at that tempo on the device (played T/96 faster), the tone must still be
    #    110 Hz, every output must be exactly the slot length, and the 8 hits must land
    #    where the tape version (pure resampling, so exact by construction) puts them.
    #    Hits are located by the peak of their high-frequency energy near each beat, not
    #    with onsets(): that reports the quiet point just before an attack, which on a
    #    steady tone can be any zero crossing within a period (9 ms at 110 Hz) and would
    #    make the measurement noisier than the thing being measured.
    sr = 44100
    ts = np.arange(4 * sr) / sr
    src = 0.4 * np.sin(2 * np.pi * 110 * ts) + 0.2 * np.sin(2 * np.pi * 220 * ts)
    for b in range(8):
        i = b * sr // 2
        src[i:i + 400] += np.random.RandomState(b).randn(400) * np.exp(-np.arange(400) / 80)
    n = 80000

    def hit_peaks(y):
        e = np.convolve(np.abs(np.diff(y, prepend=y[0])), np.ones(16) / 16, mode="same")
        beat, w0, w1 = n / 8, int(0.02 * RATE), int(0.04 * RATE)
        out = []
        for k in range(8):
            c = int(k * beat)
            lo = max(0, c - w0)
            out.append(lo + int(np.argmax(e[lo:c + w1])))
        return np.array(out)

    ref = hit_peaks(fit_loop(src, sr, 120, n, target=120)[0])
    for target in (96, 110, 120):
        y, how = fit_loop(src, sr, 120, n, target=target, engine="builtin")
        heard = peak_hz(y, RATE * target / DEVICE_BPM)
        check(f"play-at {target}: length", len(y) == n, f"{len(y)} samples, method {how}")
        check(f"play-at {target}: pitch", abs(heard / 110 - 1) < 0.005, f"{heard:.2f} Hz (want 110)")
        worst_ms = np.abs(hit_peaks(y) - ref).max() / RATE * 1000
        check(f"play-at {target}: hit timing", worst_ms < 6,
              f"worst of 8 hits {worst_ms:.1f} ms from the exact position")
    y, how = fit_loop(src, sr, 120, n, target=120)
    check("play-at = loop's own tempo uses no stretch", how == "tape", f"method {how}")

    if verbose:
        print("all passed" if all(results) else f"{results.count(False)} check(s) failed")
    return all(results)


if __name__ == "__main__":
    import sys
    sys.exit(0 if self_test() else 1)
