#!/usr/bin/env python3
"""
Tests for esp32flash.py's transfer logic.

This file exists because the --after bug shipped: esptool defaults to
--after hard-reset, so a backup ended by rebooting the board. On a native-USB
part that re-enumerates under a different identity on a different path, and the
`idf.py flash` that followed opened a port that no longer existed. Nothing in
this file's logic had a test.

Run:  python3 tools/test_flash.py
"""
import contextlib
import hashlib
import inspect
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import esp32flash  # noqa: E402
from esp32flash import (read_with_fallback, looks_like_baud_failure,  # noqa: E402
                        report_board_state, BAUD_LADDER, parse_size)

FAIL = []


def check(name, got, want):
    if got == want:
        print(f"  PASS  {name}")
    else:
        print(f"  FAIL  {name}\n          got:  {got!r}\n          want: {want!r}")
        FAIL.append(name)


class FakeEsp:
    """Records every invocation; replays a scripted list of outcomes."""
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def run(self, port, subcmd, *args, **kw):
        self.calls.append({"port": port, "subcmd": subcmd, "args": args, **kw})
        rc, blob = self.outcomes.pop(0) if self.outcomes else (0, "")
        return rc, blob, ""


CORRUPT = "A fatal error occurred: Serial data stream stopped: Possible serial noise"
DEAD = "A fatal error occurred: Failed to connect to ESP32: No serial data received"


def tf(_b):
    return 60


print("--after is threaded through every attempt")

esp = FakeEsp([(0, "")])
read_with_fallback(esp, "/dev/x", 0, 1024, "/tmp/o", tf, baud=460800,
                   after="no-reset")
check("single attempt carries after", esp.calls[0].get("after"), "no-reset")
check("and carries the pinned baud", esp.calls[0].get("baud"), 460800)

# The regression that mattered: a retry must not silently drop it.
esp = FakeEsp([(1, CORRUPT), (0, "")])
rc, _blob, used, _at = read_with_fallback(esp, "/dev/x", 0, 1024, "/tmp/o",
                                          tf, after="no-reset")
check("ladder stepped down after corruption", len(esp.calls), 2)
check("every attempt carries after",
      [c.get("after") for c in esp.calls], ["no-reset", "no-reset"])
check("second attempt used the next rung down",
      [c.get("baud") for c in esp.calls], [BAUD_LADDER[0], BAUD_LADDER[1]])
check("returns the baud that worked", used, BAUD_LADDER[1])

esp = FakeEsp([(0, "")])
read_with_fallback(esp, "/dev/x", 0, 1024, "/tmp/o", tf)
check("after=None is not passed as a string", esp.calls[0].get("after"), None)

print("\nladder only retries speed failures")

esp = FakeEsp([(1, DEAD)])
rc, _b, _u, _a = read_with_fallback(esp, "/dev/x", 0, 1024, "/tmp/o", tf)
check("a chip that will not answer is not retried slower", len(esp.calls), 1)
check("and the failure is returned", rc, 1)

esp = FakeEsp([(1, CORRUPT), (1, CORRUPT), (1, CORRUPT)])
rc, _b, _u, _a = read_with_fallback(esp, "/dev/x", 0, 1024, "/tmp/o", tf)
check("exhausts the whole ladder on repeated corruption",
      len(esp.calls), len(BAUD_LADDER))
check("gives up with a failure", rc, 1)

esp = FakeEsp([(1, CORRUPT)])
read_with_fallback(esp, "/dev/x", 0, 1024, "/tmp/o", tf, baud=230400)
check("an explicitly pinned baud is NOT laddered", len(esp.calls), 1)

print("\nevery rung is timed separately, not the ladder as a whole")

# The bug this replaced: cmd_backup wrapped the WHOLE ladder in one timer and
# stored that as read_seconds, so a discarded fast attempt was charged to the
# slower read that actually produced the image. Every USB-Serial/JTAG board in
# this repo falls back, so every one of them recorded an inflated figure.
# Ticks are the real LilyGo numbers: 460800 died at 5.3s, 230400 read 16MB.
class FakeClock:
    """read_with_fallback calls the clock twice per rung: start, then end."""
    def __init__(self, ticks):
        self.ticks = list(ticks)

    def __call__(self):
        return self.ticks.pop(0)


esp = FakeEsp([(1, CORRUPT), (0, "")])
rc, _b, used, attempts = read_with_fallback(
    esp, "/dev/x", 0, 1024, "/tmp/o", tf,
    clock=FakeClock([0.0, 5.3, 5.3, 756.5]))
check("one record per rung attempted", len(attempts), 2)
check("each record names its rung",
      [a["baud"] for a in attempts], [BAUD_LADDER[0], BAUD_LADDER[1]])
check("the discarded rung is timed on its own", attempts[0]["seconds"], 5.3)
check("the successful rung excludes the discarded one",
      attempts[1]["seconds"], 751.2)
check("only the rung that worked is marked ok",
      [a["ok"] for a in attempts], [False, True])

# The invariant that makes both numbers safe to publish side by side.
check("ladder time is exactly the sum of its rungs",
      round(sum(a["seconds"] for a in attempts), 1), 756.5)
check("and it exceeds the transfer time by the discarded attempt",
      round(sum(a["seconds"] for a in attempts) - attempts[1]["seconds"], 1),
      5.3)

esp = FakeEsp([(0, "")])
_rc, _b, _u, attempts = read_with_fallback(
    esp, "/dev/x", 0, 1024, "/tmp/o", tf, clock=FakeClock([10.0, 22.5]))
check("a first-try read records a single attempt", len(attempts), 1)
check("with no discarded time to subtract", attempts[0]["seconds"], 12.5)

# Rounding happens at record time, not at report time. Storing the raw float
# instead would leave ladder_seconds == sum(rungs) true only to within float
# error, and the README publishes both numbers side by side.
esp = FakeEsp([(0, "")])
_rc, _b, _u, attempts = read_with_fallback(
    esp, "/dev/x", 0, 1024, "/tmp/o", tf, clock=FakeClock([0.0, 1.0 / 3]))
check("each rung is rounded as it is recorded, not when reported",
      attempts[0]["seconds"], 0.3)

esp = FakeEsp([(1, CORRUPT), (1, CORRUPT), (1, CORRUPT)])
_rc, _b, _u, attempts = read_with_fallback(
    esp, "/dev/x", 0, 1024, "/tmp/o", tf,
    clock=FakeClock([0, 1, 1, 3, 3, 6]))
check("an exhausted ladder still reports every rung it burned",
      [(a["baud"], a["seconds"]) for a in attempts],
      [(BAUD_LADDER[0], 1.0), (BAUD_LADDER[1], 2.0), (BAUD_LADDER[2], 3.0)])
check("and marks none of them ok", any(a["ok"] for a in attempts), False)

# A dead chip is not retried, but the attempt it did make is still on record.
esp = FakeEsp([(1, DEAD)])
_rc, _b, _u, attempts = read_with_fallback(
    esp, "/dev/x", 0, 1024, "/tmp/o", tf, clock=FakeClock([0, 4.0]))
check("a non-speed failure is still timed and recorded",
      [(a["baud"], a["seconds"], a["ok"]) for a in attempts],
      [(BAUD_LADDER[0], 4.0, False)])

# Durations must not be able to run backwards when NTP steps the system clock.
check("the default clock is monotonic, not wall time",
      inspect.signature(read_with_fallback).parameters["clock"].default,
      time.monotonic)


print("\nthe manifest records the split, not just the function")

# read_with_fallback returning the right numbers is worth nothing if cmd_backup
# writes the wrong ones, and cmd_backup is where the original bug lived. Every
# assertion above passes against a cmd_backup that reinstates the whole-ladder
# value -- verified by mutation -- because nothing exercised the manifest.
class Args:
    port, size, baud, after, timeout = "/dev/x", None, None, "no-reset", 60


class WritingEsp(FakeEsp):
    """FakeEsp that also produces the image file esptool would have written."""
    version = "5.2.0-fake"

    def run(self, port, subcmd, *args, **kw):
        rc, so, se = super().run(port, subcmd, *args, **kw)
        if rc == 0 and subcmd == "read-flash":
            with open(args[2], "wb") as fh:
                fh.write(b"\0" * int(args[1]))
        return rc, so, se


SILICON = ({"mac": {"value": "aa:bb:cc:dd:ee:ff"},
            "flash_size": {"value": "1024"},
            "chip": {"value": "ESP32-S3 (fake)"}}, {})


def run_backup(outcomes, ticks):
    """Drive cmd_backup end to end and return the manifest entry it wrote."""
    tmp = tempfile.mkdtemp()
    real_backups, real_probe = esp32flash.BACKUPS, esp32flash.probe_silicon
    esp32flash.BACKUPS = tmp
    esp32flash.probe_silicon = lambda esp, port: SILICON
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            esp32flash.cmd_backup(WritingEsp(outcomes), Args(),
                                  clock=FakeClock(ticks))
        with open(os.path.join(tmp, "aabbccddeeff", "manifest.json")) as fh:
            return json.load(fh)["backups"][-1]
    finally:
        esp32flash.BACKUPS, esp32flash.probe_silicon = real_backups, real_probe
        shutil.rmtree(tmp, ignore_errors=True)


entry = run_backup([(1, CORRUPT), (0, "")], [0.0, 5.3, 5.3, 756.5])
check("read_seconds is the successful rung ALONE", entry["read_seconds"], 751.2)
check("ladder_seconds is the wall time including the discard",
      entry["ladder_seconds"], 756.5)
check("the two differ by exactly the discarded attempt",
      round(entry["ladder_seconds"] - entry["read_seconds"], 1), 5.3)
check("every rung reached the manifest",
      [(a["baud"], a["seconds"], a["ok"]) for a in entry.get("attempts", [])],
      [(BAUD_LADDER[0], 5.3, False), (BAUD_LADDER[1], 751.2, True)])
check("and the recorded baud is the one that worked",
      entry["baud"], BAUD_LADDER[1])
check("ladder_seconds equals the sum of the recorded rungs",
      entry["ladder_seconds"],
      round(sum(a["seconds"] for a in entry["attempts"]), 1))

entry = run_backup([(0, "")], [100.0, 142.5])
check("a first-try backup records the two figures as equal",
      (entry["read_seconds"], entry["ladder_seconds"]), (42.5, 42.5))
check("and still carries an attempts list",
      [(a["baud"], a["ok"]) for a in entry.get("attempts", [])],
      [(BAUD_LADDER[0], True)])

# Absence of "attempts" is what marks the eight pre-change entries as
# whole-ladder. A new entry must never be written without it.
check("no entry is written without the marker key",
      all(k in entry for k in ("read_seconds", "ladder_seconds", "attempts")),
      True)


print("\nthe manifest says WHICH firmware the image holds, not just that it is intact")

# sha256 proves the bytes did not rot. It cannot say the bytes are the RIGHT
# firmware. That distinction is not academic: reflashing a XIAO ESP32-S3 on
# 2026-09-05 left project_name, app_version, idf_version, build_date and
# build_time byte-for-byte identical, because those describe the precompiled
# arduino-esp32 framework rather than the application. Judged on any field but
# the ELF hash, the flash had done nothing.

def image_with_apps(offsets, size=0x300000, sha_byte=0xAB, misaligned=()):
    """Build a fake flash image carrying an esp_app_desc_t at each offset."""
    buf = bytearray(size)
    for i, off in enumerate(list(offsets) + list(misaligned)):
        d = bytearray(256)
        d[0:4] = struct.pack("<I", 0xABCD5432)          #   0 magic
        d[4:8] = struct.pack("<I", 0)                   #   4 secure_version
        d[16:48] = b"1.0\0".ljust(32, b"\0")            #  16 version
        d[48:80] = b"arduino-lib-builder\0".ljust(32, b"\0")
        d[80:96] = b"12:12:53\0".ljust(16, b"\0")
        d[96:112] = b"Mar  5 2024\0".ljust(16, b"\0")
        d[112:144] = b"v4.4.7-dirty\0".ljust(32, b"\0")
        d[144:176] = bytes([(sha_byte + i) & 0xFF]) * 32  # 144 app_elf_sha256
        buf[off + esp32flash.APP_DESC_OFFSET:
            off + esp32flash.APP_DESC_OFFSET + 256] = d
    return bytes(buf)


def sha_of(blob):
    with tempfile.NamedTemporaryFile(delete=False) as fh:
        fh.write(blob)
        p = fh.name
    try:
        return esp32flash.app_sha_from_image(p)
    finally:
        os.unlink(p)


check("finds the descriptor at the usual app0 offset",
      sha_of(image_with_apps([0x10000])), "ab" * 32)

# An OTA board carries two app images. The one that BOOTS is the lower offset,
# so returning app1's hash would name firmware the board is not running.
check("with two app partitions it reports the lower offset, not the last found",
      sha_of(image_with_apps([0x10000, 0x210000])), "ab" * 32)

# The scan is 64KB-aligned on purpose: app partitions must be. Without that,
# any 4 bytes of compressed data that happen to equal the magic would be read
# as a descriptor and produce a confident, wrong hash.
check("a magic sequence at a non-aligned offset is not mistaken for a descriptor",
      sha_of(image_with_apps([], misaligned=[0x18800])), None)

check("a blank image yields None rather than a fabricated hash",
      sha_of(bytes(0x40000)), None)
check("an image shorter than one descriptor does not raise",
      sha_of(b"\x00" * 16), None)
check("a missing file yields None rather than an exception",
      esp32flash.app_sha_from_image("/nonexistent/never/created.bin"), None)


class AppEsp(WritingEsp):
    """WritingEsp whose image actually contains an app descriptor."""

    def run(self, port, subcmd, *args, **kw):
        rc, so, se = FakeEsp.run(self, port, subcmd, *args, **kw)
        if rc == 0 and subcmd == "read-flash":
            # SILICON reports a 1KB flash, so 0x10000 is past the end -- and
            # bytearray slice assignment EXTENDS rather than raising, so a
            # descriptor written there produces a malformed fixture silently.
            # 0 is 64KB-aligned and fits, which is all this test needs.
            n = int(args[1])
            with open(args[2], "wb") as fh:
                fh.write(image_with_apps([0], size=n))
        return rc, so, se


def run_backup_with(esp_cls, outcomes, ticks):
    tmp = tempfile.mkdtemp()
    real_backups, real_probe = esp32flash.BACKUPS, esp32flash.probe_silicon
    esp32flash.BACKUPS = tmp
    esp32flash.probe_silicon = lambda esp, port: SILICON
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            esp32flash.cmd_backup(esp_cls(outcomes), Args(), clock=FakeClock(ticks))
        with open(os.path.join(tmp, "aabbccddeeff", "manifest.json")) as fh:
            return json.load(fh)["backups"][-1]
    finally:
        esp32flash.BACKUPS, esp32flash.probe_silicon = real_backups, real_probe
        shutil.rmtree(tmp, ignore_errors=True)


# The extractor being right is worth nothing if cmd_backup never calls it --
# the exact shape of the original read_seconds bug.
entry = run_backup_with(AppEsp, [(0, "")], [0.0, 12.0])
check("cmd_backup writes the app hash into the manifest",
      entry.get("app_elf_sha256"), "ab" * 32)
# `x != sha256` alone passes when x is None -- it did, while the assertion
# above was failing. Assert the SHAPE too, or the check is decorative.
check("and it is a 64-char hex digest distinct from the image sha256",
      (len(entry["app_elf_sha256"] or ""), entry["app_elf_sha256"] != entry["sha256"]),
      (64, True))

# A bootloader-only or erased chip has no descriptor. Recording None is the
# honest answer; omitting the key would read as 'not yet supported'.
entry = run_backup_with(WritingEsp, [(0, "")], [0.0, 12.0])
check("an image with no app records the key as None, not absent",
      ("app_elf_sha256" in entry, entry["app_elf_sha256"]), (True, None))


print("\nevery write path forwards --after and --baud to esptool")

# These three functions had NO tests, which is exactly why the --after bug
# survived here after being fixed in backup. An option that is parsed, accepted
# and then dropped is worse than one that does not exist: the operator is told
# nothing and gets the opposite behaviour. Measured consequence -- a restore run
# with --after no-reset hard-reset a Satellite1 anyway, its firmware booted and
# wrote 65 bytes to nvs, and the delta read as firmware behaviour until the
# source was read.


class RecordingEsp(FakeEsp):
    version = "5.2.0-fake"

    def run(self, port, subcmd, *args, **kw):
        rc, so, se = super().run(port, subcmd, *args, **kw)
        if subcmd == "write-flash" and len(args) >= 2 and os.path.isdir(
                os.path.dirname(args[1]) or "."):
            pass
        return rc, so, se


def make_board(tmp, mac="aa:bb:cc:dd:ee:ff", payload=b"\x00" * 4096):
    """A board dir with one backup whose sha256 matches, so the gate passes."""
    d = os.path.join(tmp, mac.replace(":", ""))
    os.makedirs(d, exist_ok=True)
    name = "full-test-4096.bin"
    with open(os.path.join(d, name), "wb") as fh:
        fh.write(payload)
    digest = hashlib.sha256(payload).hexdigest()
    with open(os.path.join(d, "manifest.json"), "w") as fh:
        json.dump({"mac": mac, "backups": [{
            "file": name, "sha256": digest, "bytes": len(payload),
            "created": "2026-09-05T00:00:00+00:00"}]}, fh)
    return d


def drive(cmd, **overrides):
    """Run one esp32flash command against a fake chip; return the esptool calls."""
    tmp = tempfile.mkdtemp()
    make_board(tmp)
    real_backups, real_probe = esp32flash.BACKUPS, esp32flash.probe_silicon
    esp32flash.BACKUPS = tmp
    esp32flash.probe_silicon = lambda esp, port: SILICON
    esp = RecordingEsp([(0, "")] * 4)

    class A:
        port, timeout, baud, after = "/dev/x", 60, None, "hard-reset"
        yes, no_backup_i_accept_the_risk = True, False
        file, image, address, size = None, None, "0x10000", None
    a = A()
    for k, v in overrides.items():
        setattr(a, k, v)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            {"restore": esp32flash.cmd_restore,
             "flash": esp32flash.cmd_flash,
             "erase": esp32flash.cmd_erase}[cmd](esp, a)
    finally:
        esp32flash.BACKUPS, esp32flash.probe_silicon = real_backups, real_probe
        shutil.rmtree(tmp, ignore_errors=True)
    return [c for c in esp.calls if c["subcmd"] in ("write-flash", "erase-flash")]


IMG = os.path.join(tempfile.mkdtemp(), "payload.bin")
open(IMG, "wb").write(b"\xa5" * 2048)

for cmd, extra in (("restore", {}), ("flash", {"image": IMG}), ("erase", {})):
    calls = drive(cmd, after="no-reset", **extra)
    check(f"{cmd} reaches esptool once", len(calls), 1)
    check(f"{cmd} forwards --after no-reset", calls[0].get("after"), "no-reset")

    calls = drive(cmd, after="hard-reset", **extra)
    check(f"{cmd} forwards --after hard-reset", calls[0].get("after"), "hard-reset")

    calls = drive(cmd, baud=921600, after="no-reset", **extra)
    check(f"{cmd} forwards --baud", calls[0].get("baud"), 921600)

# The specific regression: esptool's OWN default is hard-reset, so a dropped
# after= is not a missing flag, it is the opposite behaviour applied silently.
calls = drive("restore", after="no-reset")
check("a dropped after= would read as None, not as no-reset",
      calls[0].get("after") is not None, True)


print("\nevery write path states what the board is doing afterwards")

# report_board_state existed but only backup called it. After a restore, flash
# or erase the port may have moved or the board may be parked, and the operator
# is the one who has to know.
def stdout_of(cmd, **kw):
    tmp = tempfile.mkdtemp()
    make_board(tmp)
    real_backups, real_probe = esp32flash.BACKUPS, esp32flash.probe_silicon
    esp32flash.BACKUPS = tmp
    esp32flash.probe_silicon = lambda esp, port: SILICON

    class A:
        port, timeout, baud, after = "/dev/x", 60, None, "hard-reset"
        yes, no_backup_i_accept_the_risk = True, False
        file, image, address, size = None, None, "0x10000", None
    a = A()
    for k, v in kw.items():
        setattr(a, k, v)
    err = io.StringIO()
    try:
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            {"restore": esp32flash.cmd_restore,
             "flash": esp32flash.cmd_flash,
             "erase": esp32flash.cmd_erase}[cmd](
                 RecordingEsp([(0, "")] * 4), a)
    finally:
        esp32flash.BACKUPS, esp32flash.probe_silicon = real_backups, real_probe
        shutil.rmtree(tmp, ignore_errors=True)
    return err.getvalue()

for cmd, extra in (("restore", {}), ("flash", {"image": IMG}), ("erase", {})):
    out = stdout_of(cmd, after="no-reset", **extra)
    check(f"{cmd} says the board is parked", "DOWNLOAD MODE" in out, True)
    out = stdout_of(cmd, after="hard-reset", **extra)
    check(f"{cmd} warns the port may vanish after a reset",
          "may no longer exist" in out, True)


print("\nfailure classification")
check("serial corruption is a speed failure", looks_like_baud_failure(CORRUPT), True)
check("no-serial-data is not", looks_like_baud_failure(DEAD), False)
check("empty output is not", looks_like_baud_failure(""), False)

# esptool 5.x short-read wording. Absent from CORRUPTION_MARKERS, the ladder
# treated this as a hard failure and stopped one rung early -- on hardware, it
# never tried 115200 after 230400 failed. The failure address moved between
# runs (0x07a000, then 0x326000), which is the signature of a speed problem
# rather than a bad address.
SHORT_READ = ("A fatal error occurred: Corrupt data, expected 0x1000 bytes "
              "but received 0xff2 bytes.")
check("esptool 5.x short read is a speed failure",
      looks_like_baud_failure(SHORT_READ), True)

# The ladder must actually EXHAUST its rungs on that wording. Asserting the
# classifier alone would pass even if read_with_fallback ignored it.
_short = FakeEsp([(1, SHORT_READ), (1, SHORT_READ), (0, "")])
_rc, _out, _baud, _att = read_with_fallback(
    _short, "/dev/x", 0, 16, "/tmp/o", tf,
    clock=FakeClock([0.0, 1.0, 1.0, 2.0, 2.0, 3.0]))
check("ladder reaches the last rung on a short read", _baud, 115200)
check("all three rungs were tried", [a["baud"] for a in _att],
      [460800, 230400, 115200])

print("\nthe board's post-op state is stated, not left to be discovered")

import io, contextlib  # noqa: E402


def say(after):
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        report_board_state(after, "/dev/cu.usbmodem01")
    return buf.getvalue()


hard, stay = say("hard-reset"), say("no-reset")
check("hard-reset warns the port may vanish", "may no longer exist" in hard, True)
check("hard-reset names the escape hatch", "--after no-reset" in hard, True)
# Written while debugging two native-USB boards, and wrong for the very next
# board type tested: a CH340 bridge keeps its port across a reset, because the
# bridge chip stays enumerated regardless of what the SoC does.
check("hard-reset does not assume native USB",
      "bridge" in hard.lower(), True)
check("hard-reset states the bridge case is stable",
      "stable" in hard.lower(), True)
check("no-reset says the board is parked", "DOWNLOAD MODE" in stay, True)
check("no-reset warns against leaving it parked", "drop USB" in stay, True)
check("both name the port", "/dev/cu.usbmodem01" in hard and
      "/dev/cu.usbmodem01" in stay, True)

print("\nsize parsing")
for raw, want in (("8MB", 8388608), ("4MB", 4194304), ("512KB", 524288),
                  ("1024", 1024), ("nonsense", None), ("", None)):
    check(f"parse_size({raw!r})", parse_size(raw), want)


print("\nshared flags work on BOTH sides of the subcommand")

# The --after bug's second life. Every flag below was accepted before the
# subcommand and then silently replaced by its default, because
# ap.set_defaults() rewrote .default on action objects that parents=[common]
# shares with each subparser. `--port P --after no-reset backup` therefore ran
# on an auto-picked port and ended in a hard reset. Found on 2026-12-15 on a
# QT Py ESP32-S2 that kept rebooting out of a backup that had asked it not to.
from esp32flash import parse_args  # noqa: E402

BEFORE = parse_args(["--port", "P", "--after", "no-reset", "--baud", "9600",
                     "--timeout", "7", "--yes", "--no-stub", "backup"])
AFTER = parse_args(["backup", "--port", "P", "--after", "no-reset", "--baud",
                    "9600", "--timeout", "7", "--yes", "--no-stub"])
for key, want in (("port", "P"), ("after", "no-reset"), ("baud", 9600),
                  ("timeout", 7), ("yes", True), ("no_stub", True)):
    check(f"--{key} given BEFORE the subcommand survives it",
          getattr(BEFORE, key), want)
    check(f"--{key} given after the subcommand still works",
          getattr(AFTER, key), want)

bare = parse_args(["backup"])
check("unspecified flags still get their defaults",
      (bare.port, bare.after, bare.baud, bare.timeout, bare.yes,
       bare.no_stub, bare.no_backup_i_accept_the_risk),
      (None, "hard-reset", None, 1800, False, False, False))
check("a flag repeated after the subcommand wins",
      parse_args(["--after", "no-reset", "backup", "--after",
                  "hard-reset"]).after, "hard-reset")
check("the safety confirmation is not lost before the subcommand",
      parse_args(["--yes", "erase"]).yes, True)
check("nor the gate bypass",
      parse_args(["--no-backup-i-accept-the-risk", "erase"]
                 ).no_backup_i_accept_the_risk, True)


print("\na failed esptool run reports its CAUSE, not just its last 1500 chars")

from esp32flash import (esptool_failure, looks_like_stub_stall,  # noqa: E402
                        ROM_BAUD, SoftEntryEsp, moved_port)

# Shaped like the real thing: the cause is printed first, then esptool 5.x's
# teardown fails as well and buries it under a second, longer traceback.
STALL = ("Reading from 0x00006000 [    ]   0.6% 24576/4194304 bytes...\n"
         "Traceback (most recent call last):\n"
         "esptool.util.FatalError: Packet content transfer stopped\n"
         "During handling of the above exception, another exception "
         "occurred:\n"
         + "  File \"loader.py\", line 495, in command\n    p = self.read()\n"
         * 40
         + "StopIteration\n\n"
         "A fatal error occurred: The chip stopped responding.\n")

check("premise: the old 1500-char tail did NOT contain the cause",
      "Packet content transfer stopped" in STALL[-1500:], False)
report = esptool_failure(STALL)
check("the cause is now in the report",
      "Packet content transfer stopped" in report, True)
check("and is named before the teardown's follow-on error",
      report.index("Packet content transfer stopped")
      < report.index("The chip stopped responding"), True)
check("the tail is still shown, for whoever needs it",
      report.endswith(STALL[-1500:]), True)
check("output with no recognisable error line falls back to the tail",
      esptool_failure("x" * 4000), "x" * 1500)
check("empty output does not raise", esptool_failure(None), "")


print("\na stub stall is not a baud failure")

check("the stall is recognised", looks_like_stub_stall(STALL), True)
check("a corruption failure is not a stall", looks_like_stub_stall(CORRUPT),
      False)
check("and the stall is NOT classed as a speed problem",
      looks_like_baud_failure(STALL), False)

# It stalled at the same block at 115200 and at 460800. Stepping down the
# ladder would spend three attempts proving what one already showed.
esp = FakeEsp([(1, STALL), (0, ""), (0, "")])
rc, blob, baud, attempts = read_with_fallback(esp, "/dev/x", 0, 1024,
                                              "/tmp/o", tf)
check("so the ladder stops at the first rung", len(esp.calls), 1)
check("and hands the failure back", rc, 1)


print("\n--no-stub reads once, through the ROM loader")

esp = FakeEsp([(0, "")])
rc, blob, baud, attempts = read_with_fallback(esp, "/dev/x", 0, 1024,
                                              "/tmp/o", tf, no_stub=True)
check("one call, no ladder", len(esp.calls), 1)
check("it asks esptool for no stub", esp.calls[0].get("no_stub"), True)
check("at esptool's default baud, so no baud change is sent",
      esp.calls[0].get("baud"), ROM_BAUD)
check("the rung is marked in the record",
      attempts, [{"baud": ROM_BAUD, "seconds": attempts[0]["seconds"],
                  "ok": True, "no_stub": True}])

esp = FakeEsp([(0, "")])
read_with_fallback(esp, "/dev/x", 0, 1024, "/tmp/o", tf)
check("an ordinary read does not mention the stub at all",
      "no_stub" in esp.calls[0], False)


print("\nEsptool.run turns the new arguments into the right command line")

import esp32ident  # noqa: E402


def argv_for(hyphenated, outputs=None, **kw):
    """Run Esptool.run against a fake subprocess; return every argv it issued."""
    e = esp32ident.Esptool.__new__(esp32ident.Esptool)
    e.exe, e.version, e.hyphenated = "esptool", "5.2.0", hyphenated
    seen, outs = [], list(outputs or [])

    class R:
        def __init__(self, text):
            self.returncode = 2 if text else 0
            self.stdout, self.stderr = "", text

    def fake_run(argv, **_k):
        seen.append(argv)
        return R(outs.pop(0) if outs else "")

    real_run, real_sleep = esp32ident.subprocess.run, esp32ident.time.sleep
    esp32ident.subprocess.run = fake_run
    esp32ident.time.sleep = lambda _s: None
    try:
        e.run("/dev/x", "read-flash", "0", "16", "/tmp/o", **kw)
    finally:
        esp32ident.subprocess.run = real_run
        esp32ident.time.sleep = real_sleep
    return seen


a = argv_for(True, before="no-reset", no_stub=True, after="no-reset")[0]
check("--before reaches esptool with its value",
      a[a.index("--before") + 1], "no-reset")
check("--no-stub reaches esptool", "--no-stub" in a, True)
check("both are GLOBAL options, placed before the subcommand",
      max(a.index("--before"), a.index("--no-stub")) < a.index("read-flash"),
      True)
a = argv_for(False, before="no-reset")[0]
check("esptool 4.x gets the underscore spelling of the value",
      a[a.index("--before") + 1], "no_reset")
a = argv_for(True)[0]
check("neither appears unless asked for",
      "--before" in a or "--no-stub" in a, False)

GONE = "A fatal error occurred: Could not open /dev/x, the port is busy"
check("a port that is not ready is still tried three times by default",
      len(argv_for(True, outputs=[GONE, GONE, GONE])), 3)
check("attempts=1 makes an EXPECTED failure cost one try",
      len(argv_for(True, outputs=[GONE, GONE, GONE], attempts=1)), 1)


print("\na board that re-enumerates into its ROM loader is recognised")

RUN, ROM = "/dev/run", "/dev/rom"


class Timeline:
    """Fake clock + sleep, and a scripted answer to 'which ports exist now'."""
    def __init__(self, frames):
        self.t = 0.0
        self.frames = list(frames)

    def clock(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def ports(self):
        frame = self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]
        return [{"device": d} for d in frame]


def moved(frames, port=RUN, seen=(RUN,)):
    tl = Timeline(frames)
    real = esp32flash.enumerate_ports
    esp32flash.enumerate_ports = tl.ports
    try:
        return moved_port(port, set(seen), wait=4.0, clock=tl.clock,
                          sleep=tl.sleep)
    finally:
        esp32flash.enumerate_ports = real


check("old port gone, exactly one new one: that is the board",
      moved([[ROM]]), ROM)
check("it may take a moment to appear",
      moved([[], [], [ROM]]), ROM)
check("old port still there: nothing moved", moved([[RUN]]), None)
check("old port still there beside a newcomer: not this board",
      moved([[RUN, ROM]]), None)
check("TWO new ports: refuse to guess which is the board",
      moved([[ROM, "/dev/other"]]), None)
check("old port gone and nothing new: just unplugged", moved([[]]), None)
check("a port that was already there is not 'new'",
      moved([["/dev/bystander"]], seen=(RUN, "/dev/bystander")), None)


print("\nSoftEntryEsp re-enters the loader only when the board has left it")


class Board:
    """
    A native-USB board with a firmware port and a ROM-loader port.

    after_session scripts what each loader session does to it, in order:
    "stay" (loader remains), "leave" (reboots into firmware), or "hung"
    (the session fails port-not-ready AND the board reboots -- what a loader
    left behind by a stalled stub does when its port is next opened).
    """
    def __init__(self, state, after_session):
        self.state = state
        self.script = list(after_session)
        self.calls = []
        self.t = 0.0
        self.version = "5.2.0-fake"

    def clock(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def ports(self):
        return [{"device": {"run": RUN, "rom": ROM}[self.state]}] \
            if self.state in ("run", "rom") else []

    def run(self, port, subcmd, *args, **kw):
        self.calls.append({"port": port, "subcmd": subcmd, **kw})
        if port == RUN and self.state == "run":
            self.state = "rom"            # the firmware honours the reset...
            return 2, "", GONE            # ...and the port vanishes under us
        if port == ROM and self.state == "rom":
            what = self.script.pop(0) if self.script else "stay"
            if what == "hung":
                self.state = "run"
                return 2, "", GONE
            if what == "leave":
                self.state = "run"
            if what == "vanish":
                self.state = "none"
            return 0, "ok", ""
        return 2, "", GONE


def soft_session(board, n, fresh=True):
    """Make n proxy calls against a Board; return (results, board.calls)."""
    real = esp32flash.enumerate_ports
    esp32flash.enumerate_ports = board.ports
    try:
        proxy = SoftEntryEsp(board, RUN, ROM, fresh=fresh, clock=board.clock,
                             sleep=board.sleep)
        return [proxy.run("ignored", "flash-id") for _ in range(n)], \
            board.calls
    finally:
        esp32flash.enumerate_ports = real


out, calls = soft_session(Board("rom", ["stay"]), 1)
check("a fresh loader is used directly, with no kick",
      [(c["port"], c["subcmd"]) for c in calls], [(ROM, "flash-id")])
check("and is never disturbed on connect", calls[0].get("before"), "no-reset")
check("the caller's port argument is replaced by the loader's",
      calls[0]["port"], ROM)

out, calls = soft_session(Board("rom", ["stay", "stay"]), 2)
check("a loader that STAYED is reused without a kick",
      [c["port"] for c in calls], [ROM, ROM])

out, calls = soft_session(Board("rom", ["leave", "stay"]), 2)
check("a loader that LEFT is re-entered through the firmware port",
      [c["port"] for c in calls], [ROM, RUN, ROM])
check("the kick is a single attempt, since it is expected to fail",
      calls[1].get("attempts"), 1)
check("and both real sessions succeeded", [o[0] for o in out], [0, 0])

out, calls = soft_session(Board("rom", ["stay", "hung", "stay"]), 2)
check("a hung loader costs one failed open, then a re-entry and a retry",
      [c["port"] for c in calls], [ROM, ROM, RUN, ROM])
check("and the caller only ever sees the success", out[1][0], 0)

out, calls = soft_session(Board("rom", ["stay", "hung", "hung"]), 2)
check("it retries ONCE, not forever",
      [c["port"] for c in calls], [ROM, ROM, RUN, ROM])
check("and then reports the failure honestly", out[1][0], 2)

out, calls = soft_session(Board("run", ["stay"]), 1, fresh=False)
check("told the board is already back in its firmware, it kicks first",
      [c["port"] for c in calls], [RUN, ROM])

class Lingering(Board):
    """Leaves the loader 1.5s AFTER its session closes, as the real board does."""
    leave_at = None

    def run(self, port, subcmd, *args, **kw):
        was = self.state
        out = super().run(port, subcmd, *args, **kw)
        if port == ROM and was == "rom" and self.state == "run":
            self.state, self.leave_at = "rom", self.t + 1.5
        return out

    def ports(self):
        if self.leave_at is not None and self.t >= self.leave_at:
            self.state, self.leave_at = "run", None
        return super().ports()


# The loader port is still enumerated for 1.5s before the reboot takes it
# away. A proxy that trusted the first glance would open a port that is about
# to vanish; this one must wait it out and then kick.
out, calls = soft_session(Lingering("rom", ["leave", "stay"]), 2)
check("a loader that is ABOUT to leave is not mistaken for one that stayed",
      [c["port"] for c in calls], [ROM, RUN, ROM])


class Blipping(Board):
    """Stays in the loader, but drops off the bus for 0.75s as the stub exits."""
    back_at = None

    def run(self, port, subcmd, *args, **kw):
        out = super().run(port, subcmd, *args, **kw)
        if port == ROM and out[0] == 0:
            self.back_at = self.t + 0.75
        return out

    def ports(self):
        if self.back_at is not None:
            if self.t < self.back_at:
                return []
            self.back_at = None
        return super().ports()


out, calls = soft_session(Blipping("rom", ["stay", "stay"]), 2)
check("a loader that blips off the bus and returns is still reused",
      [c["port"] for c in calls], [ROM, ROM])


err = io.StringIO()
try:
    with contextlib.redirect_stderr(err):
        soft_session(Board("rom", ["vanish"]), 2)
    died = False
except SystemExit:
    died = True
check("a board that disappears entirely stops the run", died, True)
check("with an instruction, not a traceback",
      "Tap RESET" in err.getvalue(), True)


print("\ncmd_backup follows the board, and falls back when the stub stalls")


class StubArgs(Args):
    no_stub = False


def backup_with(esp, args=None, moved_to=None, probe=None, ticks=None):
    """cmd_backup against fakes; returns (manifest entry or None, stderr)."""
    tmp = tempfile.mkdtemp()
    saved = (esp32flash.BACKUPS, esp32flash.probe_silicon,
             esp32flash.moved_port, esp32flash.enumerate_ports,
             SoftEntryEsp.SETTLE, SoftEntryEsp.STEADY)
    esp32flash.BACKUPS = tmp
    esp32flash.probe_silicon = probe or (lambda e, p: SILICON)
    esp32flash.moved_port = lambda *a, **k: moved_to
    if hasattr(esp, "ports"):
        esp32flash.enumerate_ports = esp.ports
    SoftEntryEsp.SETTLE = SoftEntryEsp.STEADY = 0   # no real waiting in a unit test
    err = io.StringIO()
    try:
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            try:
                esp32flash.cmd_backup(esp, args or StubArgs(),
                                      clock=FakeClock(ticks or
                                                      [0.0, 1.0] * 6))
            except SystemExit:
                return None, err.getvalue()
        with open(os.path.join(tmp, "aabbccddeeff", "manifest.json")) as fh:
            return json.load(fh)["backups"][-1], err.getvalue()
    finally:
        (esp32flash.BACKUPS, esp32flash.probe_silicon, esp32flash.moved_port,
         esp32flash.enumerate_ports, SoftEntryEsp.SETTLE,
         SoftEntryEsp.STEADY) = saved
        shutil.rmtree(tmp, ignore_errors=True)


esp = WritingEsp([(1, STALL), (0, "")])
entry, said = backup_with(esp)
reads = [c for c in esp.calls if c["subcmd"] == "read-flash"]
check("a stalled stub is followed by exactly one ROM-loader read",
      [bool(c.get("no_stub")) for c in reads], [False, True])
check("the manifest says the image came through the ROM loader",
      entry.get("no_stub"), True)
check("both attempts are on record, and only the second is marked",
      [(a["ok"], a.get("no_stub", False)) for a in entry["attempts"]],
      [(False, False), (True, True)])
check("the operator is told it is not a speed problem",
      "not a speed problem" in said, True)
check("and is NOT promised that entering by hand is quicker",
      "did NOT avoid this stall" in said and "has worked" not in said, True)
check("but is pointed at the variable nobody has changed yet",
      "different cable or USB port" in said, True)
check("a board that did not move is not marked as software-entered",
      "bootloader_entry" in entry, False)

esp = WritingEsp([(0, "")])
entry, said = backup_with(esp)
check("an ordinary backup entry keeps its old shape",
      "no_stub" in entry or "bootloader_entry" in entry, False)

args = StubArgs()
args.no_stub = True
esp = WritingEsp([(0, "")])
entry, said = backup_with(esp, args=args)
reads = [c for c in esp.calls if c["subcmd"] == "read-flash"]
check("--no-stub goes straight to the ROM loader, once",
      [bool(c.get("no_stub")) for c in reads], [True])
check("and is recorded", entry.get("no_stub"), True)

esp = WritingEsp([(1, STALL), (1, STALL)])
entry, said = backup_with(esp)
check("a ROM read that fails too ends the run, with nothing recorded",
      entry, None)
check("and names the cause", "Packet content transfer stopped" in said, True)


class WritingBoard(Board):
    """Board that also produces the image a read-flash would have written."""
    def __init__(self, state, after_session, stall_stub=True):
        super().__init__(state, after_session)
        self.stall_stub = stall_stub

    def run(self, port, subcmd, *args, **kw):
        if (subcmd == "read-flash" and port == ROM and self.state == "rom"
                and self.stall_stub and not kw.get("no_stub")):
            self.calls.append({"port": port, "subcmd": subcmd, **kw})
            return 2, "", STALL            # hangs on the loader port
        rc, so, se = super().run(port, subcmd, *args, **kw)
        if rc == 0 and subcmd == "read-flash":
            with open(args[2], "wb") as fh:
                fh.write(b"\0" * int(args[1]))
        return rc, so, se


def probe_through(esp, port):
    """probe_silicon stand-in that really issues a flash-id via `esp`."""
    rc, so, se = esp.run(port, "flash-id", after="no-reset")
    if rc != 0:
        return {"_probe_error": {"value": se}}, {}
    return SILICON


class RunArgs(StubArgs):
    port = RUN


# Started on the FIRMWARE port: the probe kicks the board into its loader,
# the stub read stalls and leaves the loader hung, and the ROM read succeeds
# after a re-entry. This is the sequence measured on the QT Py.
board = WritingBoard("run", ["stay", "hung", "leave"])
entry, said = backup_with(board, args=RunArgs(), moved_to=ROM,
                          probe=probe_through)
check("from run mode: the backup completes with no button pressed",
      entry is not None and entry.get("no_stub"), True)
check("and records that the loader was entered by software",
      entry and entry.get("bootloader_entry"), "software")
check("every session on the loader used --before no-reset",
      all(c.get("before") == "no-reset" for c in board.calls
          if c["port"] == ROM), True)
check("the operator is told the board moved",
      f"{RUN} vanished and {ROM} appeared" in said, True)
check("and where it ended up, by looking",
      f"back in its FIRMWARE on {RUN}" in said, True)


class RomArgs(StubArgs):
    port = ROM


# Started on the LOADER port of a software-entered board: nothing has shown
# where the firmware lives until the stalled session sends the board back.
board = WritingBoard("rom", ["stay", "hung", "leave"])
entry, said = backup_with(board, args=RomArgs(), moved_to=RUN,
                          probe=probe_through)
check("from a software-entered loader: the backup also completes",
      entry is not None and entry.get("no_stub"), True)
check("having learned the firmware port from where the board reappeared",
      f"Re-entering it through {RUN}" in said, True)
check("and is recorded as software entry",
      entry and entry.get("bootloader_entry"), "software")


print("\nthe write commands refuse a software-entered loader instead of following it")


def refuse(cmd):
    tmp = tempfile.mkdtemp()
    make_board(tmp)
    saved = (esp32flash.BACKUPS, esp32flash.probe_silicon,
             esp32flash.moved_port)
    esp32flash.BACKUPS = tmp
    esp32flash.probe_silicon = lambda e, p: ({"_probe_error":
                                              {"value": GONE}}, {})
    esp32flash.moved_port = lambda *a, **k: ROM
    esp = RecordingEsp([(0, "")] * 4)

    class A:
        port, timeout, baud, after = RUN, 60, None, "hard-reset"
        yes, no_backup_i_accept_the_risk = True, False
        file, image, address, size = None, IMG, "0x10000", None
    err, code = io.StringIO(), None
    try:
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            {"restore": esp32flash.cmd_restore, "flash": esp32flash.cmd_flash,
             "erase": esp32flash.cmd_erase}[cmd](esp, A())
    except SystemExit as e:
        code = e.code
    finally:
        (esp32flash.BACKUPS, esp32flash.probe_silicon,
         esp32flash.moved_port) = saved
        shutil.rmtree(tmp, ignore_errors=True)
    writes = [c for c in esp.calls
              if c["subcmd"] in ("write-flash", "erase-flash")]
    return code, err.getvalue(), writes


for cmd in ("restore", "flash", "erase"):
    code, said, writes = refuse(cmd)
    check(f"{cmd} stops with its own exit code", code, 6)
    check(f"{cmd} wrote nothing", writes, [])
    check(f"{cmd} says how to enter the loader by hand",
          "hold BOOT, tap RESET" in said and f"--port {ROM}" in said, True)

print("\na failure says what happened at every step, not only at the last one")

DIED = ("A fatal error occurred: Could not open /dev/x, the port is busy or "
        "doesn't exist.\n([Errno 6] Device not configured)")
NOFILE = ("A fatal error occurred: Could not open /dev/x, the port is busy or "
          "doesn't exist.\n([Errno 2] No such file or directory: '/dev/x')")


def result_for(outputs, **kw):
    """Esptool.run against scripted esptool output; returns (rc, out, err)."""
    e = esp32ident.Esptool.__new__(esp32ident.Esptool)
    e.exe, e.version, e.hyphenated = "esptool", "5.2.0", True
    outs = list(outputs)

    class R:
        def __init__(self, text):
            self.returncode = 2 if text else 0
            self.stdout, self.stderr = ("ok", "") if not text else ("", text)

    real_run, real_sleep = esp32ident.subprocess.run, esp32ident.time.sleep
    esp32ident.subprocess.run = lambda argv, **_k: R(outs.pop(0))
    esp32ident.time.sleep = lambda _s: None
    try:
        return e.run("/dev/x", "flash-id", **kw)
    finally:
        esp32ident.subprocess.run = real_run
        esp32ident.time.sleep = real_sleep


# The shape of the real failure: the port dies under the first attempt, and
# the retries can only report that it is gone.
rc, so, se = result_for([DIED, NOFILE, NOFILE])
check("the FIRST attempt's reason survives the retries",
      "esptool attempt 1 of 3 (retried): A fatal error occurred: Could not "
      "open /dev/x, the port is busy or doesn't exist. "
      "([Errno 6] Device not configured)" in so, True)
check("so does the second's", "esptool attempt 2 of 3 (retried):" in so, True)
check("the last attempt is shown once, by its own output",
      "attempt 3 of 3" in so + se, False)
check("and that output is returned untouched", se, NOFILE)
report = esptool_failure(so + se)
check("the report lists them in the order they happened",
      report.index("attempt 1 of 3") < report.index("attempt 2 of 3")
      < report.index("  A fatal error occurred"), True)
check("a retried attempt is a cause line whatever words esptool used",
      "  esptool attempt 1 of 2 (retried): OSError: [Errno 6] Device not "
      "configured" in esptool_failure(
          "esptool attempt 1 of 2 (retried): OSError: [Errno 6] Device not "
          "configured\n" + "x" * 3000 + "\n" + NOFILE), True)
check("the retried attempts are still recognised as port-not-ready",
      esp32ident.Esptool._port_not_ready(so + se), True)

rc, so, se = result_for([DIED, ""])
check("a retry that SUCCEEDS returns clean output, no notes",
      (rc, so, se), (0, "ok", ""))
rc, so, se = result_for([DIED], attempts=1)
check("a single attempt has nothing to add", (so, se), ("", DIED))

first = esp32ident.Esptool._first_error
check("no recognisable error line: the last line stands in for it",
      first("Connecting...\nsomething odd\n"), "something odd")
check("no output at all is said so", first(""), "(no output)")
# Verbatim shape of the stalled stub's output: the cause sits in a traceback,
# above Python's own line about exception chaining.
check("traceback glue is never mistaken for the reason",
      first("Traceback (most recent call last):\n"
            "esptool.util.FatalError: Packet content transfer stopped\n"
            "During handling of the above exception, another exception "
            "occurred:\n"
            "A fatal error occurred: The chip stopped responding.\n"),
      "esptool.util.FatalError: Packet content transfer stopped")
check("a serial exception is named with its errno",
      first("esptool v5.2.0\nA serial exception error occurred: Could not "
            "configure port: (6, 'Device not configured')\n"),
      "A serial exception error occurred: Could not configure port: "
      "(6, 'Device not configured')")


def soft_proxy(board, n, fresh=True):
    """Like soft_session, but hands back the proxy so its trail can be read."""
    real = esp32flash.enumerate_ports
    esp32flash.enumerate_ports = board.ports
    try:
        proxy = SoftEntryEsp(board, RUN, ROM, fresh=fresh, clock=board.clock,
                             sleep=board.sleep)
        for _ in range(n):
            proxy.run("ignored", "read-flash", no_stub=True, after="no-reset")
        return proxy
    finally:
        esp32flash.enumerate_ports = real


def in_order(text, *parts):
    at = -1
    for p in parts:
        at = text.find(p, at + 1)
        if at < 0:
            return p
    return True


trail = soft_proxy(Board("rom", ["stay", "hung", "hung"]), 2).trail_text()
check("the trail records every observation and action, in order",
      in_order(trail,
               f"loader newly entered on {ROM}",
               f"read-flash --no-stub --after no-reset on {ROM}: rc 0",
               f"still in the loader on {ROM}",
               f"on {ROM}: rc 2", "port now GONE",
               f"back in its firmware on {RUN}",
               f"reset request sent through {RUN}",
               f"loader appeared on {ROM}",
               f"on {ROM}: rc 2"), True)
check("each line carries the reason esptool gave",
      trail.count("Could not open /dev/x"), 3)
check("and when it happened", "    0.0s  " in trail and "s  board watched" in trail,
      True)
check("a proxy that has done nothing has nothing to say",
      SoftEntryEsp(Board("rom", []), RUN, ROM).trail_text(), "")

# The run that prompted this: stub stalls, the hung loader is re-entered, and
# the ROM read fails as well. Before, the report was one "No such file" line.
board = WritingBoard("run", ["stay", "hung", "hung"])
entry, said = backup_with(board, args=RunArgs(), moved_to=ROM,
                          probe=probe_through)
check("a backup that fails after following the board records nothing",
      entry, None)
check("and its report shows the proxy's trail",
      in_order(said, "read-flash failed", "What this tool saw and did",
               f"back in its firmware on {RUN}",
               f"reset request sent through {RUN}"), True)
check("and each read attempt with how it was made",
      in_order(said, "Read attempts, in order:", "stub: failed",
               "ROM loader (no stub): failed"), True)
check("it says the loader did not last, and that nothing was changed",
      in_order(said, "did not last the read",
               "Nothing on the chip was changed"), True)
check("where the board is now, by looking",
      f"The board is now back in its firmware on {RUN}" in said, True)
check("the untried combination is offered AS untried, with the port to use",
      in_order(said, "cause unknown", "change the cable or USB port",
               "Untried so far", "hold BOOT, tap RESET",
               f"backup --no-stub --port {ROM}"), True)

esp = WritingEsp([(1, STALL), (1, STALL)])
entry, said = backup_with(esp)
check("a board that never moved gets no trail",
      "What this tool saw and did" in said, False)

err = io.StringIO()
try:
    with contextlib.redirect_stderr(err):
        soft_session(Board("rom", ["vanish"]), 2)
except SystemExit:
    pass
check("a board that disappears is reported with the trail too",
      in_order(err.getvalue(), "Tap RESET", "What this tool saw and did",
               "on neither port"), True)

print()
if FAIL:
    print(f"{len(FAIL)} FAILURE(S): {', '.join(FAIL)}")
    sys.exit(1)
print("all flash tests passed")
