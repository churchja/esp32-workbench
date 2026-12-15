#!/usr/bin/env python3
"""
esp32flash.py -- guarded backup / restore / flash for ESP32 boards.

The governing rule: NO WRITE HAPPENS WITHOUT A VERIFIED BACKUP OF THAT
SPECIFIC BOARD.

"That specific board" means keyed by eFuse MAC, not by port and not by board
model. Ports are reassigned every replug; two boards of the same model are
physically different objects with different factory firmware. The MAC is the
only stable identity, so backups live under backups/<mac>/ and the gate looks
there and nowhere else.

Commands:
  backup    read the entire flash to a timestamped image + sha256 manifest
  verify    re-hash a stored backup and confirm it still matches its manifest
  list      show every backup held for every board
  restore   write a stored backup back to the chip
  flash     write a new image, but ONLY behind the gate
  erase     erase the chip, but ONLY behind the gate
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
BACKUPS = os.path.join(REPO, "backups")
sys.path.insert(0, HERE)

from esp32ident import (Esptool, enumerate_ports, probe_silicon,  # noqa: E402
                        parse_app_desc, APP_DESC_OFFSET)

SIZE_RE = re.compile(r"^(\d+)\s*(B|KB|MB|GB)?$", re.I)
UNITS = {"B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3}


# Read speed is a per-board property, not a constant.
#
# Measured on an ESP32-S3 over native USB (256KB reads):
#     115200 OK 23.5s | 230400 OK 12.4s | 460800 FAIL | 921600 FAIL
# Both failures were "Serial data stream stopped: Possible serial noise or
# corruption", reproducible in <6s. Writes tolerated 460800 fine, reads did
# not -- so a single default is wrong in one direction or the other. Try fast,
# step down on corruption, and record what worked.
BAUD_LADDER = (460800, 230400, 115200)

CORRUPTION_MARKERS = (
    "serial data stream stopped",
    "possible serial noise",
    "invalid head of packet",
    "timed out waiting for packet",
    # esptool 5.x emits this for a short read mid-transfer:
    #   "Corrupt data, expected 0x1000 bytes but received 0xff2 bytes"
    # It is a speed failure and was NOT recognised as one, so the ladder
    # classified it as "a real failure, not a speed one" and returned without
    # ever trying the next rung -- while the banner it had already printed
    # promised 460800/230400/115200 "in turn".
    #
    # Caught on the classic ESP32 (489d31027e98): 460800 failed with a
    # recognised marker, 230400 then failed with THIS one, and 115200 was never
    # attempted. Two consecutive runs failed at 0x07a000 and 0x326000 -- a
    # MOVING failure point, which is what distinguishes serial corruption from
    # a bad flash address, and the reason this belongs here.
    "corrupt data",
)


def looks_like_baud_failure(output):
    low = (output or "").lower()
    return any(m in low for m in CORRUPTION_MARKERS)


# A second failure family that must NOT be read as a speed problem.
#
# Measured 2026-12-15 on the QT Py ESP32-S2 (d4f98d66124a) after its firmware
# had reset it into the ROM loader: with esptool's flasher stub, read-flash
# delivered blocks 0x0000-0x6000 and then went silent --
#     "Packet content transfer stopped"  /  "The chip stopped responding."
# -- at EXACTLY the same block at 115200 and at 460800. A failure point that
# does not move with the baud rate is not serial corruption, so stepping down
# the ladder cannot help. The ROM loader without the stub read the same flash
# correctly: 4MB in 1722s, app image SHA-256 valid.
#
# What it is NOT, each ruled out on the hardware: a watchdog (RTC WDT and both
# timer-group WDTs read disabled, SWD on auto-feed) and a stub that dies on its
# own (it answered register reads for 8s idle). The cause is not known.
#
# It is NOT the way the loader was entered, which is what this comment first
# implied: the same evening the stub stalled three times out of three after
# BOOT+RESET by hand. Nor is it the data: the board read 4MB through the stub
# in 33s on 2026-09-04, and blocks 0x0000-0x8FFF are byte-identical in that
# image and this one. Whatever changed is outside the flash at that address --
# host, cable or port, or what is now wired to the board's pins.
STUB_STALL_MARKERS = ("packet content transfer stopped",)

# ROM-loader read rate, measured: 4194304 bytes in 1722.3s over USB-OTG.
ROM_READ_BPS = 2400
ROM_BAUD = 115200   # esptool's own default: no baud-change command is sent


def looks_like_stub_stall(output):
    low = (output or "").lower()
    return any(m in low for m in STUB_STALL_MARKERS)


ERROR_LINE_RE = re.compile(
    r"fatal error occurred|FatalError:|serial exception|SerialException:"
    r"|^esptool attempt \d+ of \d+", re.I)


def esptool_failure(output, tail=1500):
    """
    Say what went wrong FIRST, then show the tail.

    The tail alone used to be the whole report, and it hid the cause. esptool
    5.x runs its teardown after a failed command, the teardown then fails too
    ("The chip stopped responding"), and that second traceback is ~1500
    characters long -- so the last 1500 characters of output were exactly one
    traceback about the wrong error. The stub stall above was invisible until
    esptool was run by hand.
    """
    text = output or ""
    causes = []
    for line in text.splitlines():
        s = line.strip()
        if s and ERROR_LINE_RE.search(s) and s not in causes:
            causes.append(s)
    if not causes:
        return text[-tail:]
    return ("esptool said, in order:\n"
            + "\n".join(f"  {c}" for c in causes[:8])
            + "\n\n--- end of its output ---\n" + text[-tail:])


def read_with_fallback(esp, port, address, size, dest, timeout_for, baud=None,
                       after=None, clock=time.monotonic, no_stub=False):
    """
    Read flash, stepping down the baud ladder on corruption-type failures.

    Returns (rc, output, baud_used, attempts). A non-corruption failure is
    returned immediately rather than retried -- a chip that will not answer at
    all is not going to answer slower.

    `attempts` is one dict per rung tried, in order:

        {"baud": 460800, "seconds": 5.3, "ok": False}
        {"baud": 230400, "seconds": 751.2, "ok": True}

    Each rung is timed SEPARATELY, which is the point. The caller used to wrap
    the whole ladder in one timer and record that as `read_seconds`, so a
    discarded 460800 attempt was silently added to the time attributed to the
    230400 read. That value was a valid upper bound but was presented as a
    measurement, and it inflated exactly the boards that fall back -- which in
    this repo is every board except the two USB-OTG S2s, the CH340 bridge
    included. Timing per rung also turns "the ladder fails fast" from a claim
    in a profile note into recorded data.

    `clock` is injectable so the timing is testable without sleeping. It
    defaults to time.monotonic, NOT time.time: these are durations, and
    time.time can step backwards when NTP corrects the system clock.

    `after` is passed to every attempt. It matters: esptool defaults to
    --after hard-reset, so a backup ends by rebooting the board. On a
    native-USB part that re-enumerates under a different identity on a
    different port path, and the NEXT command targets a port that no longer
    exists. That is exactly how an `idf.py flash` right after a backup failed
    with "could not open /dev/cu.usbmodem01".

    `no_stub` reads through the ROM loader alone. There is no ladder then: the
    ROM read is bounded by one command round trip per 64 bytes, not by the
    line rate, so it runs once at esptool's default baud. Each rung it
    produces is marked "no_stub": True so the manifest can tell a 29-minute
    ROM read from a 33-second stub read at the same nominal baud.
    """
    if no_stub:
        ladder = [baud or ROM_BAUD]
        extra = {"no_stub": True}
    else:
        ladder = [baud] if baud else list(BAUD_LADDER)
        extra = {}
    attempts = []
    last = (1, "", None, attempts)
    for b in ladder:
        t0 = clock()
        rc, so, se = esp.run(port, "read-flash", str(address), str(size), dest,
                             timeout=timeout_for(b), baud=b, after=after,
                             **extra)
        # Rounded at record time, not at report time, so that
        # ladder_seconds == sum(a["seconds"] for a in attempts) exactly.
        attempts.append({"baud": b, "seconds": round(clock() - t0, 1),
                         "ok": rc == 0, **extra})
        blob = so + se
        if rc == 0:
            return rc, blob, b, attempts
        last = (rc, blob, b, attempts)
        if not looks_like_baud_failure(blob):
            return last                      # a real failure, not a speed one
        if b != ladder[-1]:
            warn(f"{b} baud failed (serial corruption) after "
                 f"{attempts[-1]['seconds']:.0f}s; retrying at "
                 f"{ladder[ladder.index(b) + 1]}")
        if os.path.exists(dest):
            os.remove(dest)
    return last


def parse_size(text):
    m = SIZE_RE.match(str(text).strip())
    if not m:
        return None
    n = int(m.group(1))
    return n * UNITS.get((m.group(2) or "B").upper(), 1)


def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def pick_port(explicit):
    if explicit:
        return explicit
    ports = enumerate_ports()
    if not ports:
        die("No USB serial device found. Plug the board in "
            "(and check the cable carries data, not just power).")
    if len(ports) > 1:
        warn(f"{len(ports)} boards attached; using {ports[0]['device']}. "
             f"Pass --port to choose.")
    return ports[0]["device"]


def die(msg, code=1):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(code)


def warn(msg):
    print(f"WARN: {msg}", file=sys.stderr)


def info(msg):
    print(msg, file=sys.stderr)


def usb_devices():
    """Device paths of every USB serial port present right now."""
    return {p["device"] for p in enumerate_ports()}


def moved_port(port, seen_before, wait=4.0, clock=time.monotonic,
               sleep=time.sleep):
    """
    After a failed connect: did `port` vanish and exactly ONE new USB serial
    port take its place? Return that port, else None.

    That pair of events is what a native-USB board does when its firmware
    honours esptool's reset request: the application drops USB, the ROM loader
    brings it back up under Espressif's own VID/PID, and the OS files it under
    a different path. Seen on the QT Py ESP32-S2: /dev/cu.usbmodem1101
    (239a:8111) becomes /dev/cu.usbmodem01 (303a:0002) about 0.3s later.

    Decided by what happened, not by a VID/PID table, which could never be
    complete. "Exactly one" is deliberate: with two new ports there is no
    telling which is this board, and guessing a port is how the wrong board
    gets written to.
    """
    deadline = clock() + wait
    while True:
        now = usb_devices()
        new = now - set(seen_before)
        if port not in now and len(new) == 1:
            return next(iter(new))
        if clock() >= deadline:
            return None
        sleep(0.25)


class SoftEntryEsp:
    """
    Esptool proxy for a board that reaches its ROM loader by SOFTWARE reset.

    Such a board behaves differently from one entered by hand, and every
    difference below was measured on the QT Py ESP32-S2 on 2026-12-15:

    - The loader sits on a different port (`rom_port`) from the firmware
      (`run_port`), and stays there while nobody talks to it (watched 45s).
    - Whether it SURVIVES a session depends on how the session ends:
        stub session ending in --after no-reset    loader stays (watched 35s)
        ROM-only session (--no-stub flash-id)      back in firmware within 2s
        port closed with the stub still running    back in firmware at 1.5s
        stub read that stalled                     back in firmware
      None of this showed in September, when the loader was entered by hand.
      Whether a hand-entered loader behaves differently has NOT been measured.
    - Sessions here use --before no-reset: the loader is already up, and that
      is the only connect mode it was measured with.

    Because the outcome differs, nothing here assumes it. Before each run()
    the proxy WATCHES where the board settled: still in the loader, it is
    used as it stands; back in its firmware, it is kicked into the loader
    again through the firmware port. Callers keep making their usual sequence
    of esp.run() calls and never see the port move.

    READS ONLY. Nothing here has been verified for write-flash or erase-flash,
    and a write that loses its loader halfway is exactly the accident this
    repo exists to prevent. cmd_backup is the only caller.
    """

    SETTLE = 2.0   # USB CDC is not ready the instant the port node appears

    def __init__(self, esp, run_port, rom_port, fresh=True,
                 clock=time.monotonic, sleep=time.sleep):
        self._esp = esp
        self.run_port = run_port
        self.rom_port = rom_port
        self._clock = clock
        self._sleep = sleep
        # fresh: the loader is up and has not been spoken to yet. False when
        # a session has already closed on it, i.e. the board is rebooting.
        self._fresh = fresh
        self.entries = 1 if fresh else 0
        # What was seen and done, in order, with seconds since the proxy took
        # over. Printed with any failure: a board that changes port between
        # sessions cannot be diagnosed from the last esptool error alone.
        self._t0 = clock()
        self.trail = []

    def __getattr__(self, name):
        return getattr(self._esp, name)

    def _note(self, what):
        self.trail.append(f"{self._clock() - self._t0:6.1f}s  {what}")

    def trail_text(self):
        if not self.trail:
            return ""
        return ("\n\nWhat this tool saw and did after the board moved to its "
                "ROM loader, in order:\n"
                + "\n".join(f"  {line}" for line in self.trail))

    def _wait(self, port, present, secs):
        deadline = self._clock() + secs
        while (port in usb_devices()) != present:
            if self._clock() >= deadline:
                return False
            self._sleep(0.25)
        return True

    STEADY = 4.0   # loader present this long after a session = it stayed

    def settled(self, secs=25):
        """
        Where did the board end up after the last session: "rom", "run", or
        None if neither showed within `secs`.

        "rom" needs the loader port to be CONTINUOUSLY present for STEADY
        seconds. A shorter look would be fooled twice over: the port is still
        there for 1.5s before a reboot takes it away, and a loader that is
        staying blips off the bus for under a second as the stub hands back.
        """
        deadline = self._clock() + secs
        rom_since = None
        while True:
            now = usb_devices()
            if self.run_port in now:
                return "run"
            if self.rom_port in now:
                if rom_since is None:
                    rom_since = self._clock()
                if self._clock() - rom_since >= self.STEADY:
                    return "rom"
            else:
                rom_since = None
            if self._clock() >= deadline:
                return None
            self._sleep(0.25)

    def enter(self):
        if self._fresh and self.rom_port in usb_devices():
            self._note(f"loader newly entered on {self.rom_port}; used as is")
            self._sleep(self.SETTLE)
            return
        where = self.settled()
        if where == "rom":
            self._note(f"board watched: still in the loader on "
                       f"{self.rom_port} ({self.STEADY:.0f}s steady)")
            return
        if where is None:
            self._note("board watched: on neither port")
            die(f"After the last esptool session the board showed up on "
                f"neither {self.run_port} nor {self.rom_port}. Tap RESET (or "
                f"replug it) and re-run." + self.trail_text())
        self._note(f"board watched: back in its firmware on {self.run_port}")
        self._sleep(self.SETTLE)
        # Expected to FAIL: the port vanishes under esptool as the firmware
        # resets into the loader. One attempt -- retrying a port that has
        # deliberately gone away only burns seconds.
        rc, so, se = self._esp.run(self.run_port, "flash-id",
                                   after="no-reset", timeout=60, attempts=1)
        self._note(f"reset request sent through {self.run_port}: esptool "
                   f"rc {rc}" + ("" if rc == 0 else
                                 f" ({Esptool._first_error(so + se)})"))
        if not self._wait(self.rom_port, True, 15):
            self._note(f"loader did NOT appear on {self.rom_port} within 15s")
            die(f"The board left {self.run_port} but its ROM loader did not "
                f"appear on {self.rom_port}. Enter it by hand instead: hold "
                f"BOOT, tap RESET, then re-run with --port {self.rom_port}."
                + self.trail_text())
        self._note(f"loader appeared on {self.rom_port}")
        self._sleep(self.SETTLE)
        self.entries += 1

    def run(self, port, subcmd, *args, **kw):
        kw["before"] = "no-reset"
        out = (1, "", "")
        how = subcmd + (" --no-stub" if kw.get("no_stub") else "")
        if kw.get("after"):
            how += f" --after {kw['after']}"
        for last_try in (False, True):
            self.enter()
            self._fresh = False
            t0 = self._clock()
            out = self._esp.run(self.rom_port, subcmd, *args, **kw)
            blob = (out[1] or "") + (out[2] or "")
            self._note(f"{how} on {self.rom_port}: rc {out[0]} after "
                       f"{self._clock() - t0:.0f}s"
                       + ("" if out[0] == 0 else
                          f" ({Esptool._first_error(blob)})")
                       + (f"; port now "
                          f"{'present' if self.rom_port in usb_devices() else 'GONE'}"
                          if out[0] else ""))
            if out[0] == 0 or last_try:
                break
            if not Esptool._port_not_ready(blob):
                break
            # The loader was there when the session started and gone before it
            # finished. Two ways this has been seen on the QT Py ESP32-S2:
            # a loader that looked settled after a stalled stub and left the
            # moment its port was opened, and -- measured 2026-12-15 19:34 --
            # a ROM-loader read cut off part-way, 100s into one attempt and
            # 29s into the next, the port answering "Device not configured".
            # Why the board leaves mid-read is NOT known; the same read ran
            # 1722s, 111s and 113s without it. Nothing was changed on the
            # chip; watch where it lands and go again, once.
        return out


UNREACHABLE_HINT = (
    "\n\nCommon causes: board is in run mode and needs BOOT held "
    "while you tap RESET; another program is holding the port "
    "(close any serial monitor); charge-only USB cable.")


def identity_of(sil):
    """(mac, flash_bytes, chip) from a successful probe, or die."""
    mac = sil.get("mac", {}).get("value")
    if not mac:
        die("Chip responded but no MAC was readable. Refusing to proceed: "
            "without a stable identity the backup gate cannot work.")
    size = parse_size(sil.get("flash_size", {}).get("value", ""))
    chip = sil.get("chip", {}).get("value", "unknown")
    return mac, size, chip


def open_for_read(esp, port):
    """
    Return (esp, port, mac, flash_bytes, chip) for a READ, following the board
    if its firmware reset it into the ROM loader on another port. In that case
    the returned esp is a SoftEntryEsp and the returned port is the loader's.
    """
    seen = usb_devices()
    sil, _diag = probe_silicon(esp, port)
    if "_probe_error" in sil:
        rom = moved_port(port, seen)
        if not rom:
            die("Could not reach the chip:\n"
                + str(sil["_probe_error"]["value"]) + UNREACHABLE_HINT)
        info(f"{port} vanished and {rom} appeared: the board's firmware reset "
             f"it into the ROM loader. Following it there. A loader entered "
             f"this way can drop back to the firmware when a session ends, so "
             f"the board is checked, and re-entered if need be, before each "
             f"step.")
        esp = SoftEntryEsp(esp, port, rom)
        port = rom
        sil, _diag = probe_silicon(esp, port)
        if "_probe_error" in sil:
            die(f"Reached the ROM loader on {rom} but could not talk to it:\n"
                + str(sil["_probe_error"]["value"])
                + "\n\nEnter it by hand instead: hold BOOT, tap RESET, then "
                  f"re-run with --port {rom}.")
    return (esp, port) + identity_of(sil)


def board_identity(esp, port):
    """Return (mac, flash_bytes, chip). Everything downstream keys off this."""
    seen = usb_devices()
    sil, _diag = probe_silicon(esp, port)
    if "_probe_error" in sil:
        rom = moved_port(port, seen)
        if rom:
            # Refuse rather than follow. This is the path the WRITE commands
            # take, and a loader entered by software lasts one session: the
            # identity check that just ran would be its last.
            die(f"{port} vanished and {rom} appeared: the board's firmware "
                f"reset it into the ROM loader, and a loader entered that way "
                f"reboots as soon as one esptool session closes. `backup` "
                f"follows it automatically; the write commands deliberately "
                f"do not, because that path is unverified for writes.\n\n"
                f"Enter the loader by hand -- hold BOOT, tap RESET -- and "
                f"re-run with --port {rom}. Entered that way it stays put.",
                code=6)
        die("Could not reach the chip:\n"
            + str(sil["_probe_error"]["value"]) + UNREACHABLE_HINT)
    return identity_of(sil)


APP_PART_ALIGN = 0x10000   # ESP-IDF requires app partitions on 64KB boundaries


def app_sha_from_image(path):
    """Return the primary app's app_elf_sha256 from a full-flash image, or None.

    Read from the IMAGE, never the chip. The manifest describes an image, the
    descriptor is already inside it, and doing it offline means this also works
    on a backup taken years ago with the board long gone.

    Why it is worth recording at all: every OTHER field in esp_app_desc_t can be
    identical across completely different firmware. Reflashing a XIAO ESP32-S3
    on 2026-09-05 changed the app entirely while project_name, app_version,
    idf_version, build_date and build_time all stayed byte-for-byte the same --
    they describe the precompiled arduino-esp32 framework, not the application.
    The ELF hash was the only field that moved. A backup that cannot say which
    firmware it holds can only be verified as intact, not as correct.

    esp_app_desc_t sits APP_DESC_OFFSET into an app partition, and app
    partitions are 64KB-aligned, so scan those boundaries. Lowest offset wins:
    that is app0/ota_0, the partition that boots.
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    want = APP_DESC_OFFSET + 256
    with open(path, "rb") as fh:
        for off in range(0, max(0, size - want) + 1, APP_PART_ALIGN):
            fh.seek(off)
            desc = parse_app_desc(fh.read(want))
            if desc:
                return desc["app_elf_sha256"]
    return None


def board_dir(mac):
    return os.path.join(BACKUPS, mac.replace(":", ""))


def manifest_path(mac):
    return os.path.join(board_dir(mac), "manifest.json")


def load_manifest(mac):
    p = manifest_path(mac)
    if not os.path.exists(p):
        return {"mac": mac, "backups": []}
    with open(p) as fh:
        return json.load(fh)


def save_manifest(mac, man):
    os.makedirs(board_dir(mac), exist_ok=True)
    with open(manifest_path(mac), "w") as fh:
        json.dump(man, fh, indent=2)


def verified_backups(mac):
    """Backups that exist on disk AND still hash to their recorded sha256."""
    man = load_manifest(mac)
    good = []
    for entry in man.get("backups", []):
        path = os.path.join(board_dir(mac), entry["file"])
        if not os.path.exists(path):
            continue
        if sha256_file(path) == entry.get("sha256"):
            good.append(entry)
    return good


# --------------------------------------------------------------------------
# The gate
# --------------------------------------------------------------------------

def require_backup(mac, chip, args, action, address=None, length=None):
    """
    Refuse a destructive operation unless a verified backup of THIS board
    exists. This is deliberately annoying. Bricking a board is more annoying.
    """
    good = verified_backups(mac)
    if good:
        newest = sorted(good, key=lambda e: e["created"])[-1]
        info(f"[gate] OK -- {len(good)} verified backup(s) for {mac}; "
             f"newest {newest['file']} ({newest['created']})")
    else:
        if not args.no_backup_i_accept_the_risk:
            die(
                f"BLOCKED: no verified backup exists for board {mac}.\n\n"
                f"  About to: {action}\n"
                f"  Board:    {chip} @ {mac}\n\n"
                f"Take one first:\n"
                f"  python3 tools/esp32flash.py backup --port {args.port or '<port>'}\n\n"
                f"A full backup of an 8MB board takes about 3 minutes at the "
                f"default 460800 baud (measured 12 min at 115200), and is "
                f"the only thing standing between you and an unrecoverable "
                f"factory image. If you genuinely do not want it, pass\n"
                f"  --no-backup-i-accept-the-risk\n"
                f"which exists to be typed deliberately, not reached for by habit.",
                code=4)
        warn(f"Proceeding WITHOUT a backup of {mac} because "
             f"--no-backup-i-accept-the-risk was passed. "
             f"The factory firmware will be unrecoverable.")

    # Second gate: confirmation naming the board and the exact range.
    if not args.yes:
        rng = ""
        if address is not None:
            rng = f"  Range:    {address}" + (f" .. +{length}" if length else "")
        die(
            f"CONFIRMATION REQUIRED\n"
            f"  Action:   {action}\n"
            f"  Board:    {chip} @ {mac}\n"
            f"  Port:     {args.port}\n"
            + (rng + "\n" if rng else "") +
            f"\nRe-run with --yes once you have read the above and it names "
            f"the board you actually meant.",
            code=5)


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def report_board_state(after, port, soft=None):
    """
    State the board is in now, and what that means for the NEXT command.

    This is the information whose absence caused a real failure: a backup ended
    with esptool's default hard-reset, the board rebooted and re-enumerated
    under a different VID/PID on a different path, and the flash that followed
    opened a port that had ceased to exist.

    `soft` is the SoftEntryEsp when the loader was entered by software. What
    --after asked for does not settle the matter then -- such a loader stays
    after some sessions and reboots into the firmware after others -- so the
    board is LOOKED AT and the report says where it actually is. A few seconds
    of watching beats a confident sentence about a port that has gone.
    """
    if soft is not None:
        where = soft.settled()
        if where == "run":
            info(f"Board is back in its FIRMWARE on {soft.run_port}. Its ROM "
                 f"loader was entered by software for this operation and has "
                 f"gone again; {soft.rom_port} no longer exists.")
        elif where == "rom":
            info(f"Board is still in its ROM LOADER on {soft.rom_port}, "
                 f"entered by software. Tap RESET to run its firmware again.")
        else:
            info(f"Board is on neither {soft.run_port} nor {soft.rom_port} "
                 f"right now. Tap RESET, or replug it.")
    elif after == "no-reset":
        info(f"Board left in DOWNLOAD MODE on {port} -- the next flash or dump "
             f"can use it directly. Tap RESET to run its firmware again. Do not "
             f"leave it parked indefinitely; a resident stub can drop USB.")
    else:
        info(f"Board was RESET and is running its firmware again.")
        info(f"  If the SoC provides USB itself (S2/S3/C3/C6/C5/H2/P4), it "
             f"re-enumerates and {port} may no longer exist -- re-check with "
             f"tools/usbwatch.py --once, or use --after no-reset to keep it "
             f"parked in download mode.")
        info(f"  Behind a UART bridge (CH340/CP210x/FTDI) the port is stable: "
             f"the bridge stays enumerated regardless of what the SoC does.")


def cmd_backup(esp, args, clock=time.monotonic):
    esp, port, mac, size, chip = open_for_read(esp, args.port)
    soft = esp if isinstance(esp, SoftEntryEsp) else None
    no_stub = bool(getattr(args, "no_stub", False))
    if not size:
        die("Flash size could not be detected; refusing to guess. "
            "Pass --size (e.g. --size 8MB).")
    if args.size:
        size = parse_size(args.size)

    os.makedirs(board_dir(mac), exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"full-{stamp}-{size}.bin"
    dest = os.path.join(board_dir(mac), name)

    # Derive the timeout instead of guessing it.
    #
    # Measured on an ESP32-S3 over native USB: 8MB at 115200 baud took >12 min,
    # against a fixed 900s timeout -- a ~20% margin. A slightly slower board or
    # a 16MB flash would have blown it, and esptool buffers the whole read in
    # memory, so a timeout destroys the work with no partial file to salvage.
    #
    # Serial framing is 10 bits per byte, so bytes/(baud/10) is the floor.
    # 3x that plus 60s of handshake covers stub upload, retries and overhead.
    def timeout_for(b):
        # Serial framing is 10 bits/byte; 3x plus handshake covers stub upload
        # and retries. Derived, not guessed -- a fixed 900s once came within
        # ~2 min of destroying a 731s read with no partial file to salvage.
        return max(args.timeout, int(size / (b / 10.0) * 3 + 60))

    def rom_timeout_for(_b):
        # The ROM loader's rate does not follow the baud, so neither can its
        # timeout. Twice the measured time: at 2400 B/s a 4MB read is 29 min,
        # and like every esptool read it leaves nothing behind if cut short.
        return max(args.timeout, int(size / ROM_READ_BPS * 2 + 60))

    rom_minutes = size / ROM_READ_BPS / 60

    if no_stub:
        info(f"Reading {size/1048576:.2g}MB from {chip} @ {mac} through the "
             f"ROM loader, no stub (--no-stub): about {rom_minutes:.0f} min")
    elif args.baud:
        info(f"Reading {size/1048576:.0f}MB from {chip} @ {mac} at "
             f"{args.baud} baud (pinned)")
    else:
        info(f"Reading {size/1048576:.0f}MB from {chip} @ {mac}; trying "
             f"{'/'.join(str(b) for b in BAUD_LADDER)} baud in turn")
    info("Do not unplug.")
    seen = usb_devices()
    attempts = []
    raced = False
    while True:
        rc, blob, baud_used, more = read_with_fallback(
            esp, port, 0, size, dest,
            rom_timeout_for if no_stub else timeout_for,
            baud=None if no_stub else args.baud, after=args.after,
            clock=clock, no_stub=no_stub)
        attempts = attempts + more
        if rc == 0:
            break
        if os.path.exists(dest):
            os.remove(dest)
        stalled = looks_like_stub_stall(blob)
        gone = Esptool._port_not_ready(blob)
        moved = None
        if not soft and (stalled or gone):
            # The mirror image of open_for_read: the command was STARTED on a
            # software-entered loader, so nothing has yet shown where the
            # firmware lives. The failed session closing sent the board back
            # there; the port it reappears on is its run port.
            moved = moved_port(port, seen, wait=6.0)
            if moved:
                # However it was entered: a loader reached with BOOT+RESET
                # did exactly this too, three times, on 2026-12-15.
                info(f"{port} vanished and {moved} appeared: the board has "
                     f"left its ROM loader and is running its firmware. "
                     f"Re-entering it through {moved}.")
                soft = esp = SoftEntryEsp(esp, moved, port, fresh=False)
        if stalled and not no_stub:
            # Not a rung of the baud ladder: the stall is at the same block
            # at every rate. The ROM loader is the path measured to work.
            warn(f"esptool's flasher stub stalled mid-read (\"Packet content "
                 f"transfer stopped\"). That is not a speed problem, so it is "
                 f"not being retried slower. Falling back to the ROM loader "
                 f"without the stub: about {rom_minutes:.0f} min for this "
                 f"flash. Entering the loader by hand (hold BOOT, tap RESET) "
                 f"did NOT avoid this stall on the board where it was first "
                 f"seen, so there is no quicker route to offer; a different "
                 f"cable or USB port is the untried variable.")
            no_stub = True
            continue
        if moved and gone and not raced:
            # The read lost a race with that reboot and never reached the
            # chip. Now that the board can be re-entered, it gets one more go.
            raced = True
            continue
        break
    so, se = blob, ""
    if rc != 0:
        if os.path.exists(dest):
            os.remove(dest)
        hint = ""
        if rc == 124:
            hint = (f"\n\nThe read timed out. esptool buffers "
                    f"the whole image in memory, so there is no partial file to "
                    f"keep. Retry faster:\n"
                    f"  python3 tools/esp32flash.py backup --baud 921600\n"
                    f"or allow more time with --timeout.")
        elif looks_like_stub_stall(so + se):
            hint = ("\n\nThe stub stalled mid-read. Read through the ROM "
                    "loader instead (slow: about 2.4 KB/s):\n"
                    "  python3 tools/esp32flash.py backup --no-stub\n"
                    "Try a different cable or USB port first; entering the "
                    "loader by hand has not been seen to help.")
        rungs = "\n\nRead attempts, in order:\n" + "\n".join(
            f"  {a['baud']} baud, {'ROM loader (no stub)' if a.get('no_stub') else 'stub'}: "
            f"{'ok' if a['ok'] else 'failed'} after {a['seconds']:.0f}s"
            for a in attempts) if len(attempts) > 1 else ""
        trail = ""
        if soft:
            trail = soft.trail_text()
            if Esptool._port_not_ready(so + se):
                # Say where the board is NOW, by looking, and name the one
                # combination nobody has tried yet -- as untried, not as a fix.
                where = soft.settled(secs=8)
                now = {"run": f"back in its firmware on {soft.run_port}",
                       "rom": f"in its ROM loader on {soft.rom_port}",
                       None: "on neither port (tap RESET or replug it)"}[where]
                hint += (f"\n\nThe ROM loader this board's firmware put it in "
                         f"did not last the read: the port went away under "
                         f"esptool. Nothing on the chip was changed. The board "
                         f"is now {now}.\nThis read has completed on some "
                         f"runs and been cut off on others, cause unknown. "
                         f"Before retrying, change the cable or USB port. "
                         f"Untried so far: a loader entered by hand (hold "
                         f"BOOT, tap RESET, release BOOT) read without the "
                         f"stub:\n"
                         f"  python3 tools/esp32flash.py backup --no-stub "
                         f"--port {soft.rom_port}")
        die("read-flash failed:\n" + esptool_failure(so + se) + hint + rungs
            + trail)

    # read_seconds is the SUCCESSFUL rung alone. ladder_seconds is the wall
    # time the operator actually waited, discarded attempts included. They
    # differ whenever the ladder steps down, and conflating them is what this
    # split exists to stop. Entries written before this change have no
    # "attempts" key -- for those, read_seconds is whole-ladder time.
    transfer = next(a["seconds"] for a in attempts if a["ok"])
    ladder_seconds = round(sum(a["seconds"] for a in attempts), 1)
    discarded = [a for a in attempts if not a["ok"]]

    digest = sha256_file(dest)
    actual = os.path.getsize(dest)
    if actual != size:
        warn(f"expected {size} bytes, got {actual}")

    # Recorded only when true, so entries from an ordinary backup keep the
    # shape they have always had. Both change how the timing must be read:
    # a ROM-loader read is ~50x slower than a stub read at the same baud.
    how = {}
    if no_stub:
        how["no_stub"] = True
    if soft:
        how["bootloader_entry"] = "software"

    man = load_manifest(mac)
    man["mac"] = mac
    man["chip"] = chip
    man.setdefault("backups", []).append({
        **how,
        "file": name, "sha256": digest, "bytes": actual,
        # sha256 proves the image is INTACT; app_elf_sha256 says WHICH firmware
        # it holds. None when the image carries no app descriptor (a blank or
        # bootloader-only chip), which is itself worth recording.
        "app_elf_sha256": app_sha_from_image(dest),
        "created": datetime.now(timezone.utc).isoformat(),
        "chip": chip, "read_seconds": transfer,
        "ladder_seconds": ladder_seconds,
        "attempts": attempts,
        "baud": baud_used,
        "esptool_version": esp.version,
    })
    save_manifest(mac, man)

    info(f"Backup complete: {transfer:.0f}s at {baud_used} baud"
         + (" through the ROM loader (no stub)" if no_stub else ""))
    if discarded:
        info("  ladder: " + ", ".join(
            f"{a['baud']} failed after {a['seconds']:.0f}s" for a in discarded)
            + f" -> {ladder_seconds:.0f}s wall total")
    report_board_state(args.after, port, soft=soft)
    print(dest)
    print(f"sha256 {digest}")
    return 0


def cmd_verify(esp, args):
    if args.mac:
        macs = [args.mac]
    elif os.path.isdir(BACKUPS):
        # Skip dotfiles -- macOS drops .DS_Store into every directory it opens,
        # and it is not a MAC address.
        macs = [d for d in os.listdir(BACKUPS)
                if not d.startswith(".")
                and os.path.isdir(os.path.join(BACKUPS, d))]
    else:
        macs = []
    if not macs:
        info("No backups stored yet.")
        return 0
    bad = 0
    for raw in macs:
        mac = raw if ":" in raw else ":".join(
            raw[i:i + 2] for i in range(0, len(raw), 2))
        man = load_manifest(mac)
        for e in man.get("backups", []):
            path = os.path.join(board_dir(mac), e["file"])
            if not os.path.exists(path):
                print(f"MISSING  {mac}  {e['file']}")
                bad += 1
                continue
            ok = sha256_file(path) == e.get("sha256")
            print(f"{'OK      ' if ok else 'CORRUPT '} {mac}  {e['file']}  "
                  f"{e['bytes']} bytes  {e['created']}")
            if not ok:
                bad += 1
    return 1 if bad else 0


def cmd_list(esp, args):
    if not os.path.isdir(BACKUPS) or not os.listdir(BACKUPS):
        print("No backups yet. Take one before flashing anything:")
        print("  python3 tools/esp32flash.py backup")
        return 0
    for d in sorted(os.listdir(BACKUPS)):
        p = os.path.join(BACKUPS, d, "manifest.json")
        if not os.path.exists(p):
            continue
        with open(p) as fh:
            man = json.load(fh)
        print(f"{man.get('mac', d)}  {man.get('chip', '?')}")
        for e in man.get("backups", []):
            print(f"    {e['created']}  {e['file']}  {e['bytes']} bytes")
    return 0


def cmd_restore(esp, args):
    port = args.port
    mac, _size, chip = board_identity(esp, port)
    good = verified_backups(mac)
    if not good:
        die(f"No verified backup exists for {mac}; nothing to restore.")
    entry = next((e for e in good if e["file"] == args.file), None) if args.file \
        else sorted(good, key=lambda e: e["created"])[-1]
    if not entry:
        die(f"Backup {args.file} not found or failed verification for {mac}.")
    path = os.path.join(board_dir(mac), entry["file"])

    if not args.yes:
        die(f"CONFIRMATION REQUIRED\n"
            f"  Action:   restore factory image, overwriting current firmware\n"
            f"  Board:    {chip} @ {mac}\n"
            f"  Image:    {entry['file']} ({entry['bytes']} bytes)\n"
            f"  Port:     {port}\n\nRe-run with --yes.", code=5)

    info(f"Restoring {entry['file']} to {chip} @ {mac}")
    # after= is not optional. Omitting it lets esptool apply its OWN default of
    # hard-reset, so --after no-reset is accepted on the command line and then
    # silently discarded -- the board reboots, its firmware runs, and it writes
    # to nvs. That is not hypothetical: it put 65 bytes into a Satellite1's nvs
    # during a restore verification that had explicitly asked for no-reset, and
    # the delta looked like firmware behaviour until the code was read. An
    # ignored option is worse than an absent one.
    rc, so, se = esp.run(port, "write-flash", "0x0", path,
                         timeout=args.timeout, baud=args.baud, after=args.after)
    if rc != 0:
        die("write-flash failed:\n" + esptool_failure(so + se))
    info("Restore complete.")
    report_board_state(args.after, port)
    return 0


def cmd_flash(esp, args):
    port = args.port
    mac, _size, chip = board_identity(esp, port)
    if not os.path.exists(args.image):
        die(f"Image not found: {args.image}")
    require_backup(mac, chip, args,
                   action=f"write {os.path.basename(args.image)} to flash",
                   address=args.address,
                   length=f"{os.path.getsize(args.image)} bytes")
    # Same contract as restore: forward both. Dropping baud here also meant
    # --baud was silently ignored on every flash.
    rc, so, se = esp.run(port, "write-flash", args.address, args.image,
                         timeout=args.timeout, baud=args.baud, after=args.after)
    if rc != 0:
        die("write-flash failed:\n" + esptool_failure(so + se))
    info("Flash complete.")
    report_board_state(args.after, port)
    return 0


def cmd_erase(esp, args):
    port = args.port
    mac, _size, chip = board_identity(esp, port)
    require_backup(mac, chip, args, action="ERASE THE ENTIRE FLASH")
    rc, so, se = esp.run(port, "erase-flash", timeout=args.timeout,
                         baud=args.baud, after=args.after)
    if rc != 0:
        die("erase-flash failed:\n" + esptool_failure(so + se))
    info("Erase complete. The board now has no firmware and will not boot "
         "until something is written.")
    # An erased USB-OTG part (S2) cannot bring USB up at all -- there is no
    # firmware left to do it -- so it vanishes entirely and needs BOOT+RESET.
    # Measured three times on a Flipper Zero Wi-Fi Module. Saying so here is
    # the difference between an expected outcome and an apparent brick.
    report_board_state(args.after, port)
    return 0


SHARED_DEFAULTS = dict(port=None, timeout=1800, baud=None, after="hard-reset",
                       yes=False, no_backup_i_accept_the_risk=False,
                       no_stub=False)


def parse_args(argv=None):
    # Shared flags are attached to BOTH the main parser and every subparser so
    # they work on either side of the subcommand. argparse would otherwise
    # reject `... flash x.bin --yes`, which is how everyone types it -- a bad
    # failure on a safety confirmation, since it trains retry-until-it-works.
    # SUPPRESS defaults keep an unspecified subparser copy from clobbering a
    # value given before the subcommand.
    #
    # The real defaults are applied AFTER parsing, from SHARED_DEFAULTS, and
    # never through ap.set_defaults(). set_defaults() does not just record a
    # default: it overwrites .default on every matching action object, and
    # parents=[common] SHARES those objects with each subparser. So calling it
    # turned every SUPPRESS back into a real value, the subparser then wrote
    # that value over whatever preceded the subcommand, and
    #     esp32flash.py --port P --after no-reset backup
    # ran against an auto-picked port with a hard reset. Found 2026-12-15 when
    # a board kept rebooting out of a backup that had asked it not to.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--port", default=argparse.SUPPRESS)
    common.add_argument("--timeout", type=int, default=argparse.SUPPRESS)
    common.add_argument("--after", default=argparse.SUPPRESS,
                        choices=("hard-reset", "no-reset"),
                        help="what to do when the operation finishes. "
                             "hard-reset (default) returns the board to running "
                             "its firmware but re-enumerates it, changing the "
                             "port; no-reset parks it in download mode so the "
                             "next flash can use the same port.")
    common.add_argument("--baud", type=int, default=argparse.SUPPRESS,
                        help="pin a serial rate; default is to try "
                             "460800/230400/115200 and use the first that works")
    common.add_argument("--yes", action="store_true", default=argparse.SUPPRESS,
                        help="confirm a destructive operation")
    common.add_argument("--no-backup-i-accept-the-risk", action="store_true",
                        default=argparse.SUPPRESS,
                        help="bypass the backup gate (deliberately verbose)")
    common.add_argument("--no-stub", action="store_true",
                        default=argparse.SUPPRESS,
                        help="backup only: read through the ROM loader "
                             "without esptool's flasher stub. About 2.4 KB/s "
                             "(29 min for 4MB), so use it when the stub "
                             "stalls, not by habit. backup falls back to it "
                             "by itself when it sees that stall.")

    ap = argparse.ArgumentParser(
        description=__doc__, parents=[common],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("backup", parents=[common]); b.add_argument("--size")
    sub.add_parser("list", parents=[common])
    v = sub.add_parser("verify", parents=[common]); v.add_argument("--mac")
    r = sub.add_parser("restore", parents=[common]); r.add_argument("--file")
    f = sub.add_parser("flash", parents=[common])
    f.add_argument("image"); f.add_argument("--address", default="0x10000")
    sub.add_parser("erase", parents=[common])

    args = ap.parse_args(argv)
    for key, value in SHARED_DEFAULTS.items():
        if not hasattr(args, key):
            setattr(args, key, value)
    return args


def main():
    args = parse_args()
    esp = Esptool()
    if not esp.exe:
        die("esptool not found. Install: pip install esptool")

    if args.cmd in ("list", "verify"):
        return {"list": cmd_list, "verify": cmd_verify}[args.cmd](esp, args)

    args.port = pick_port(args.port)
    return {
        "backup": cmd_backup, "restore": cmd_restore,
        "flash": cmd_flash, "erase": cmd_erase,
    }[args.cmd](esp, args)


if __name__ == "__main__":
    sys.exit(main())
