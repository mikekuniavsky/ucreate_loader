# uCreate loader

![alt text](https://github.com/mikekuniavsky/ucreate_loader/blob/main/uCreate%20loader%20Screenshot%202026-12-03.png?raw=true "uCreate loader screenshot")

Load your own sounds onto a Mattel/Radica **uCreate Music** (N9496, 2009): the 12 loop
buttons (back beats, riffs, licks, runs), the two built-in voice files, and recordings A and B.
It runs on a current Mac with no extra drivers. Linux should also work.

- **ucreate_studio.py** – a local web app. Drop audio files onto pads, pick the 5-second section
  you want, hear how your loops sound together at the uCreate's real quality, then send them to the device.
- **ucreate_tool.py** – the same operations from the command line.
- **ucreate_audio.py** – sound conversion: reading WAV and `.lop` files, tempo fitting, sample-pack scanning.
- **ucreate_probe.py** – read-only: identifies the device and backs up its whole memory.

## Getting started (macOS)

```
brew install libusb
python3 -m pip install -r requirements.txt   # pyusb and numpy
brew install rubberband                    # optional: higher-quality tempo changes
```

Turn the uCreate on and connect it with a USB **data** cable. Many mini-USB cables only charge.

1. **Back up the device first.** This file is your only way back to the factory sounds.

   ```
   sudo python3 ucreate_probe.py --dump    # writes ucreate_flash.bin (about 25 s)
   ```

2. **Open the studio.**

   ```
   sudo python3 ucreate_studio.py
   ```

   It opens a page in your browser. Click a pad to choose which loop plays in each column, the
   way the device's touch panel works, then press play to hear the mix. Drop an audio file (WAV,
   AIFF, MP3, M4A, …) on a pad to replace that sound. Press **Send to uCreate** when you're
   happy with it, then switch the uCreate off and on.

   `python3 ucreate_studio.py --simulate` runs it without a device, against a copy of your backup.

`sudo` is needed because macOS claims the uCreate as a storage device; the tools take it over
only while they're reading or writing, then hand it back.

### Sample packs

Every folder of WAV or `.lop` files inside the project folder shows up in the studio's
**Sample packs** browser, grouped by kit. Use `--packs /some/folder` to look somewhere else.
Preview a sound, drag it onto a pad (or pick a pad from its menu), or press **Load onto pads**
to fill all 12 button pads from a kit in one go. Sounds in a `Drum_Hits` or `One shots`
folder are treated as one-shots and placed as they are.

A loop's tempo is read from its file or folder name, such as `Beat(120BPM).wav` or
`Kit09 (120 BPM)`. If there isn't one, it's guessed from the length, assuming 1, 2, 4 or
8 bars, and marked as a guess.

**Why tempo matters.** Every uCreate loop slot is 5.0 seconds long, and the factory loops
are all two bars at 96 BPM, which is exactly 5.0 seconds. 96 BPM is also the device's
default tempo. Its BPM buttons work like a turntable: at a faster tempo, every sound plays
faster and higher (tested on a real unit). The device doesn't display its tempo, and
holding the BPM button returns it to 96, the only tempo you can set exactly.

Most sample-pack loops are two bars at another tempo, so a 120 BPM loop lasts 4.0 seconds.
Padding it with silence breaks the loop, and just slowing it down lowers its pitch. Instead,
each loop is prepared for the tempo you'll **play the uCreate at**, chosen under "Play at":

1. The loop is stretched from its own tempo to the play-at tempo, keeping its pitch. If the
   two are the same, nothing is stretched.
2. It's slowed down like a tape so its two bars fill the 5-second slot.
3. When the uCreate is set to the play-at tempo, its speed-up restores the original pitch.

- **96 BPM (default)** plays correctly at power-on and in time with the factory loops.
- **Kit's own tempo** needs no stretching at all, so loops sound exactly as recorded, and
  with a little more high end, since the device's speed-up raises the effective sample
  rate. You have to set the uCreate to the kit's tempo, so the studio shows which tempo
  that is and plays a click to tap the uCreate's BPM button along with. Being a couple of
  BPM off only shifts the pitch slightly (2 BPM at 125 is about a quarter of a semitone).
- **Other** prepares loops for any tempo in between, with less stretching than going all
  the way to 96.

One-bar loops are played twice; from longer loops, the first two bars are used. The
built-in stretch cuts the loop at each drum hit, keeps every attack intact and stretches
only the sound in between, so hits land on the new beat grid and pitch is unchanged. If
[Rubber Band](https://breakfastquay.com/rubberband/) is installed, it's used instead.
The studio remembers which tempo each sent set was prepared for (in
`ucreate_studio_state.json`), so it can remind you after a restart.

#### How the conversion was checked

`ucreate_audio.py` documents this in detail at the top of the file. In short:

- **A bug that was found and fixed.** The first version of the built-in stretch raised
  the pitch of sustained notes by about 2%, a third of a semitone. It cuts loops at drum
  hits, and its hit detector was mistaking steady tones for hits (41 in a pure 110 Hz
  tone). Each false cut added a small phase jump, and together they shifted the pitch.
  The detector now needs a 5 dB rise above the previous 40 ms. A 9 dB threshold also
  fixed the pitch but missed hi-hats, which let drum timing drift by 10–14 ms.
- **Pitch** was measured by lining up the averaged log-frequency spectrum of each loop
  before and after conversion. Picking the single loudest frequency is misleading on bass
  lines. Both stretch engines, and tape mode, give a ratio of 1.000 on bass, synth and
  full-mix loops.
- **Timing** was measured against the tape version, which places every hit exactly by
  definition. On MusicRadar drum loops at 96 BPM the median error is 4–6 ms for the
  built-in stretch, 2–6 ms for Rubber Band, and 8–12 ms for a plain stretch without the
  drum-hit handling.
- All 223 sounds in the MusicRadar pack convert to exactly the slot length.

Run the self-test after changing the conversion code:

```
python3 ucreate_audio.py
```

It checks hit detection, pitch, output length and hit timing on synthetic loops. It
currently reports pitch within 0.4% and every hit within 1.6 ms of its exact position.

### `.lop` files and sets

A `.lop` file is one uCreate slot saved as a file: a 12-byte header, 8-bit 16 kHz audio,
and an `FF FF` end marker. It's the format the original U-load and LopGen tools used.

- Drop a `.lop` file on a pad, or keep `.lop` files in a pack folder, to load it as it is.
- **Save** on a pad downloads that sound as a `.lop` file.
- **Save pads as a set** writes all 16 sounds to `Saved sets/<name>/` as `.lop` files
  named after their pads (`riffs2.lop`, `A.lop` and so on). A set loads back onto the same pads.
- **Download set** gives you the same files as a zip, for sharing.

### Command line

```
sudo python3 ucreate_tool.py write-loop     --slot riffs2 --wav loop.wav
sudo python3 ucreate_tool.py restore-loop   --slot riffs2
sudo python3 ucreate_tool.py restore-loops                  # all 14 factory loops
sudo python3 ucreate_tool.py write-record   --slot A --wav hello.wav
sudo python3 ucreate_tool.py restore-record --slot A
```

Loop names: `backbeats1`–`3`, `riffs1`–`3`, `licks1`–`3`, `runs1`–`3`, `voice1`–`2`.
Add `--simulate` to rehearse any command against the backup.

## Safety

- The tools only ever erase the loop area (blocks 0x06–0x17) and the two recording slots
  (0x1A–0x1D). Everything else is refused in code.
- New sounds go into each slot's existing footprint, so the directory table at word 0x50000 is
  never changed. Each affected 64 KB block is read, patched, erased, rewritten and read back.
  The tool stops immediately if anything outside the target changed.
- Anything can be put back from `ucreate_flash.bin` with the `restore-*` commands.

## How the uCreate stores sound

What we learned from a full memory dump and tests on a real unit:

| | |
|---|---|
| Interface | USB 1.1 mass storage (VID `1b3f`, PID `3201`, "GENERALPLUS-MSDC") carrying vendor SCSI commands: opcode `0xFD`, sub-command `0x28` read / `0x2A` write / `0x20` erase, ending in `"GP"` |
| Addressing | 16-bit words; one page = 2048 bytes = `0x400` words; erase block *n* = words `0x20000 + n·0x8000` (64 KB) |
| Memory | 8 MB (a 16 MB dump repeats) |
| Audio | unsigned 8-bit PCM, **16 kHz**, 80,000 samples (5.0 s) per slot; `0xFF` is never used in audio |
| Slot | 12-byte header (`34 12 60 00 xx 00 FF FF <id:u32>`; empty slots start `00 00`), audio, `FF FF` terminator |
| Directory | `MUXIOSGN` table at word `0x50000`: 14 loop slots (12 button loops plus 2 voice files), then the recordings (`0xF0000`, `0x100000`), settings and other areas |
| Factory tempo | 96 BPM; each loop is two bars (exactly 5.0 s) |
| Tempo control | Changes playback speed, like a turntable: raising the tempo raises the pitch of every sound. No tempo display; holding BPM returns to 96; tapping BPM sets the tempo from your taps |

Still unknown: the header byte that varies between loops (maybe a level or tempo value), the
effects package (`MUXIXFRS` at word `0x30000`), the resource package (`MUXIIURS` at `0x48000`),
and the recorded-song format.

### The 14 loop slots

The directory lists 14 loop slots, not 12. Each one's header carries the ID shown below:

| Slot | Plays from | | Slot | Plays from |
|---|---|---|---|---|
| 1 | Back beats 1 | | 8 | Licks 2 |
| 2 | Back beats 2 | | 9 | Licks 3 |
| 3 | Back beats 3 | | 10 | Runs 1 |
| 4 | Riffs 1 | | 11 | Runs 2 |
| 5 | Riffs 2 | | 12 | Runs 3 |
| 6 | Riffs 3 | | 13 | Voice file 1 (no button) |
| 7 | Licks 1 | | 14 | Voice file 2 (no button) |

Slots 13 and 14 are the "2 voice files (5 sec. each)" listed in the manual's features. Both are
short vocal samples, but no button plays them. Pressing Reset doesn't copy them into recordings A
or B. They may belong to the demo mode the manual mentions, but that hasn't been confirmed. Earlier
tools never mentioned them; U-load's 12-sample packages left them out but still erased their
memory. Here they can be replaced like any other loop (`--slot voice1`, `--slot voice2`), and the
studio shows them under "Voice files".

### Where our factory-sound findings come from

Everything about the factory sounds in this README was measured from audio read directly off an
original uCreate unit over USB, in the device's native 16 kHz, 8-bit format. We didn't use the
"U-Create Factory loops" archive shared by Ray Burns in the UCreate Music Facebook group, or any
other copies circulating online. The sample rate was then confirmed by playing a test tone written
to the device. Some earlier descriptions say 8 kHz; on this unit the audio plays at 16 kHz.

## Credits and prior work

This project stands on years of community reverse-engineering:

- **marbs** – U-load v0.1, the first open-source uCreate client, released under GPLv2+
  ([original announcement](https://marbs-online.blogspot.com/2011/04/release-u-load.html), 23 April 2011;
  the code was hosted on Gitorious). It worked out the USB protocol, the memory addresses and the
  sample format that this project builds on.
- **Carl "KrimzonNinja" Burns** and **Marcus Holm** – LopGen v0.6 (2014, GPLv2+), the WAV→`.lop`
  converter, and the tutorial videos that got many people loading sounds.
- **Andy Murkin** – a three-part series on the uCreate (2013):
  [Part 1](https://andymurkin.wordpress.com/2013/04/19/ucreate-music-part-1/) and
  [Part 2](https://andymurkin.wordpress.com/2013/05/02/ucreate-music-part-2/) on the hardware and
  his mods, and [Part 3 – the software](https://andymurkin.wordpress.com/2013/05/25/ucreate-music-part-3-the-software/),
  a step-by-step guide to the driver, sample format and U-load workflow, built around Krimzon Ninja's
  tutorial videos.
- **Bryce Belcher** – [UCreateSimulator](https://github.com/Bryce259/UCreateSimulator) (GPL-3.0),
  a lovingly made desktop recreation of the whole toy, effects included.
- **Ray Burns** and the UCreate Music Facebook group, for keeping the factory loops and the know-how
  alive. (We didn't use those loop files; see "Where our factory-sound findings come from".)

The code here is a new Python implementation written from the documented protocol and our own
analysis. It contains no code from those projects.

## License

MIT, see `LICENSE`. uCreate, Radica and Mattel are trademarks of Mattel, Inc. This project isn't
affiliated with them. No Mattel audio is included: the factory sounds stay on your device and in
your own backup.
