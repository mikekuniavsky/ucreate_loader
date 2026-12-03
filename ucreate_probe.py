#!/usr/bin/env python3
"""
ucreate_probe.py - READ-ONLY probe for the Mattel/Radica uCreate Music mixer.

It never writes or erases anything on the device. It:
  1. finds the device (VID 0x1b3f, PID 0x3201) and prints its USB descriptors
  2. takes the interface over from macOS's mass-storage driver (needs sudo)
  3. sends TEST UNIT READY and the GeneralPlus "get ID" vendor read
  4. reads the loop-sample table area (word address 0x50000) and the two
     recording slots, and saves those reads to files
  5. optionally (--dump) reads the whole flash to ucreate_flash.bin as a backup

Protocol details come from marbs' U-load v0.1 (GPLv2): standard USB mass-storage
Bulk-Only Transport, carrying vendor SCSI commands with opcode 0xFD that end in
the letters "GP". Addresses are in 16-bit words; each read returns 2048 bytes
(0x400 words).

Setup (macOS):
    brew install libusb
    python3 -m pip install pyusb
Run:
    sudo python3 ucreate_probe.py            # quick probe
    sudo python3 ucreate_probe.py --dump     # also back up the full flash (16 MB)
"""
import argparse, ctypes.util, os, struct, sys, time

try:
    import usb.core, usb.util, usb.backend.libusb1
except ImportError:
    sys.exit("pyusb isn't installed: python3 -m pip install pyusb")

VID, PID = 0x1B3F, 0x3201
EP_OUT, EP_IN = 0x02, 0x81
PAGE = 0x800            # bytes per read
PAGE_WORDS = 0x400      # address step per read

LOG = []
def log(*a):
    s = " ".join(str(x) for x in a)
    print(s)
    LOG.append(s)

def backend():
    cands = [ctypes.util.find_library("usb-1.0"),
             "/opt/homebrew/lib/libusb-1.0.dylib",
             "/usr/local/lib/libusb-1.0.dylib",
             "/opt/local/lib/libusb-1.0.dylib"]
    for c in cands:
        if c and (os.path.exists(c) or not c.startswith("/")):
            b = usb.backend.libusb1.get_backend(find_library=lambda _x, c=c: c)
            if b:
                return b
    sys.exit("Couldn't find libusb. Install it with: brew install libusb")

class UCreate:
    def __init__(self):
        self.dev = usb.core.find(idVendor=VID, idProduct=PID, backend=backend())
        if self.dev is None:
            sys.exit("No uCreate found (VID 1b3f / PID 3201). Is it on and plugged in with a data cable?")
        self.tag = 0x1000

    def describe(self):
        d = self.dev
        log(f"Found device: bus {d.bus} address {d.address}, USB {d.bcdUSB:#06x}, "
            f"device rev {d.bcdDevice:#06x}")
        for idx, name in ((d.iManufacturer, "Manufacturer"), (d.iProduct, "Product"),
                          (d.iSerialNumber, "Serial")):
            try:
                log(f"  {name}: {usb.util.get_string(d, idx) if idx else '-'}")
            except Exception as e:
                log(f"  {name}: (couldn't read: {e})")
        for cfg in d:
            for intf in cfg:
                log(f"  Interface {intf.bInterfaceNumber}: class {intf.bInterfaceClass:#04x} "
                    f"subclass {intf.bInterfaceSubClass:#04x} protocol {intf.bInterfaceProtocol:#04x}")
                for ep in intf:
                    log(f"    endpoint {ep.bEndpointAddress:#04x} type {ep.bmAttributes & 3} "
                        f"maxpacket {ep.wMaxPacketSize}")

    def claim(self):
        d = self.dev
        try:
            if d.is_kernel_driver_active(0):
                log("macOS's driver has the interface; detaching it (needs sudo)...")
                d.detach_kernel_driver(0)
        except NotImplementedError:
            pass
        except usb.core.USBError as e:
            sys.exit(f"Couldn't detach macOS's driver ({e}). Run with sudo; if you already did, tell Claude.")
        try:
            d.set_configuration(1)
        except usb.core.USBError as e:
            log(f"  set_configuration: {e} (usually harmless)")
        try:
            usb.util.claim_interface(d, 0)
        except usb.core.USBError as e:
            sys.exit(f"Couldn't claim the interface ({e}). Run with sudo.")
        log("Interface claimed.")

    def release(self):
        try:
            usb.util.release_interface(self.dev, 0)
            self.dev.attach_kernel_driver(0)
        except Exception:
            pass
        usb.util.dispose_resources(self.dev)

    # --- Bulk-Only Transport ---------------------------------------------------
    def _cbw(self, length, direction_in, cdb):
        self.tag = (self.tag + 1) & 0xFFFFFFFF
        cdb = bytes(cdb).ljust(16, b"\0")
        return struct.pack("<4sIIBBB", b"USBC", self.tag, length,
                           0x80 if direction_in else 0x00, 0, len(cdb)) + cdb

    def _csw(self, timeout=500):
        try:
            raw = bytes(self.dev.read(EP_IN, 13, timeout))
        except usb.core.USBTimeoutError:
            return None
        if len(raw) == 13 and raw[:4] == b"USBS":
            _, tag, residue, status = struct.unpack("<4sIIB", raw)
            return status
        return ("odd", raw.hex())

    def command_in(self, cdb, length, timeout=1000):
        self.dev.write(EP_OUT, self._cbw(length, True, cdb), timeout)
        data = bytes(self.dev.read(EP_IN, length, timeout)) if length else b""
        return data, self._csw()

    def test_unit_ready(self):
        _, st = self.command_in([0x00, 0, 0, 0, 0, 0], 0)
        return st

    def vendor_read(self, word_addr):
        # FD 28 <addr BE32> 05 00 04 00 00 00 00 00 'G' 'P'   (from U-load's Read())
        cdb = [0xFD, 0x28, *struct.pack(">I", word_addr), 0x05, 0x00, 0x04,
               0, 0, 0, 0, 0, 0x47, 0x50]
        return self.command_in(cdb, PAGE)

def hexdump(b, n=128):
    out = []
    for i in range(0, min(n, len(b)), 16):
        chunk = b[i:i + 16]
        out.append(f"  {i:04x}  {chunk.hex(' '):<47}  "
                   + "".join(chr(c) if 32 <= c < 127 else "." for c in chunk))
    return "\n".join(out)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dump", action="store_true", help="also back up the full 16 MB flash")
    ap.add_argument("--out", default=".", help="folder for output files")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    uc = UCreate()
    uc.describe()
    uc.claim()
    try:
        log(f"TEST UNIT READY status: {uc.test_unit_ready()}")

        data, st = uc.vendor_read(0x00040000)   # U-load's GetID command
        log(f"\nGet ID (status {st}):")
        log(hexdump(data, 64))
        if data[:2] == b"MU":
            log("  ID string: " + data[4:0x2A].split(b"\0")[0].decode("ascii", "replace"))
        open(os.path.join(a.out, "id_0x40000.bin"), "wb").write(data)

        for name, addr in (("samples_0x50000", 0x50000),
                           ("record1_0xF0000", 0xF0000),
                           ("record2_0x100000", 0x100000)):
            data, st = uc.vendor_read(addr)
            log(f"\nRead {name} (status {st}):")
            log(hexdump(data, 128))
            open(os.path.join(a.out, name + ".bin"), "wb").write(data)

        if a.dump:
            path = os.path.join(a.out, "ucreate_flash.bin")
            pages = 16 * 512
            log(f"\nDumping {pages * PAGE // 1024 // 1024} MB to {path} — don't unplug...")
            t0 = time.time()
            bad = 0
            with open(path, "wb") as f:
                for i in range(pages):
                    for attempt in range(3):
                        try:
                            data, st = uc.vendor_read(i * PAGE_WORDS)
                            if len(data) == PAGE:
                                break
                        except usb.core.USBError:
                            time.sleep(0.05)
                    else:
                        data, bad = b"\xEE" * PAGE, bad + 1
                    f.write(data)
                    if i % 256 == 0:
                        print(f"\r  {i * 100 // pages:3d}%", end="", flush=True)
            log(f"\r  done in {time.time() - t0:.0f}s, {bad} unreadable pages (filled with 0xEE)")
    finally:
        uc.release()
        open(os.path.join(a.out, "probe_log.txt"), "w").write("\n".join(LOG) + "\n")
        print(f"\nSaved probe_log.txt and .bin files to {os.path.abspath(a.out)}")

if __name__ == "__main__":
    main()
