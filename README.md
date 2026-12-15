# esp32-workbench

[![ESP-IDF](https://img.shields.io/badge/ESP--IDF-v6.0.3-informational)](.idf-version)
[![hardware validated](https://img.shields.io/badge/hardware%20validated-ESP32--S3%20%7C%20S2%20%7C%20ESP8266-success)](#validated-hardware)
[![tests](https://img.shields.io/badge/tests-no%20CI%2C%20run%20.%2Fsmoke.sh-lightgrey)](#is-it-working)

<sub>No "build passing" badge: there is no CI on this repo, so such a badge
would assert something nothing checks. Run <code>./smoke.sh</code> — it tells
you the truth about your machine, which a static image cannot.</sub>


Identify, read, back up, and program any ESP32-family board over USB — without
destroying what was already on it.

Built around one idea: **a board identified once should never need identifying
again.** Probing writes to a persistent, provenance-tagged profile, so knowledge
accumulates instead of evaporating when a session ends.

## Quick start

```bash
python3 tools/esp32ident.py --list      # what is attached?
python3 tools/esp32ident.py --save      # identify it, write boards/<mac>.yaml
python3 tools/esp32flash.py backup      # full flash image + sha256 manifest
python3 tools/esp32dump.py  --all       # partitions, filesystems, NVS, forensics

# ESP-IDF (primary). Version pinned in .idf-version.
IDF_TOOLS_PATH=~/.espressif-6.0.3 . ~/esp/esp-idf-v6.0.3/export.sh
cp -r templates/idf-base projects/my-thing && cd projects/my-thing
idf.py set-target esp32c6 && idf.py build && idf.py flash
```

## Installing ESP-IDF

```bash
git clone -b v6.0.3 --recursive https://github.com/espressif/esp-idf.git ~/esp/esp-idf-v6.0.3
cd ~/esp/esp-idf-v6.0.3
export IDF_TOOLS_PATH="$HOME/.espressif-6.0.3"      # isolated per version
./install.sh esp32,esp32s3,esp32c3,esp32c5,esp32c6  # limits the toolchain download
```

~4.0GB repo plus ~1.7GB toolchains. `IDF_TOOLS_PATH` is set per version so two
IDF lines can coexist without colliding. Add a shell helper:

```bash
idf603() { export IDF_TOOLS_PATH="$HOME/.espressif-6.0.3"; . "$HOME/esp/esp-idf-v6.0.3/export.sh"; }
```

**Why v6.0.3:** full ESP32-C5/C6/H2/P4 support, and in Espressif's Service
period until ~2027-03. The v5.5 line entered Maintenance in July 2026 — their
own policy table answers "recommended for new projects?" with *No*. v6.1 was
eight days old with zero bugfix releases at time of choosing. Choosing v6.x
means giving up the Arduino-as-component path, which is why `templates/pio-base`
is kept for Arduino work.

Inside Claude Code, the skill at `.claude/skills/esp32-workbench/` loads
automatically when you work in this repo.

## Layout

| Path | What it is |
|---|---|
| `tools/esp32ident.py` | Six-stage identification. **Read-only — no write path exists** |
| `tools/esp32flash.py` | Backup / restore / flash / erase, behind the write gate |
| `tools/esp32dump.py` | Partition dump, SPIFFS/LittleFS extraction, NVS parse, forensics |
| `tools/cmpflash.py` | Compare two flash images region by region; separates a booted board from a failed restore |
| `tools/gate.py` | The backup-gate decision, as a pure testable function |
| `tools/validate_profiles.py` | Enforces provenance rules; `--todo` lists open research, `--stale` which profiles a re-probe would improve |
| `tools/doctor.py` | Is it operational *here*? Versions, wiring, writability |
| `tools/usbwatch.py` | Watches USB devices arrive and leave, and says what each identity *means* |
| `tools/test_*.py` | 701 assertions across 9 files; no hardware needed |
| `smoke.sh` | One command: readiness + unit + schema + real ESP-IDF and PlatformIO builds |
| `boards/` | One profile per physical board, keyed by eFuse MAC. **The asset — commit these** |
| `templates/idf-base/` | **The default.** ESP-IDF starter that drives no peripheral at all |
| `templates/idf-usb-console/` | Sibling for **USB-OTG parts (S2)**, where a console needs TinyUSB |
| `templates/pio-base/` | PlatformIO/Arduino sibling, for the Arduino display-library ecosystem |
| `projects/` | Applications built on top of the bench, one directory each. Referenced throughout this file and previously not listed here |
| `backups/` | Flash images (gitignored) + manifests (tracked) |
| `firmware/` | Locally-built firmware, **binaries tracked** — deliberately inconsistent with `backups/`, see note |
| `docs/` | Design rationale, recommendations, and the build log |
| `.claude/skills/esp32-workbench/` | The skill and its references |

**Why `firmware/` tracks binaries when `backups/` does not.** The `backups/`
rule is that a multi-megabyte flash image is reproducible from the board it came
off, so the manifest — what, when, which hash — is the record worth keeping.
`firmware/marauder-v6_1-ip5306/` breaks that rule on purpose: it holds a build
for `489d3102a948`, which has **no USB path**, so there is no board to re-read it
from and no way to recover that unit except by putting one of these files on an
SD card. Reproducing it needs the whole pinned toolchain.

The unpatched **control** build is tracked for a different reason: it is the
evidence that the patched one is trustworthy, and a hash alone cannot be
re-verified against a binary nobody kept. Both are ~1.7MB and both are in git
history permanently. That is a real cost, accepted knowingly, and named here so
the next person does not assume `firmware/` should follow the `backups/` rule.

### Which template

| Your board | Template | Why |
|---|---|---|
| S3, C3, C6, C5, H2, P4 | `idf-base` | USB-Serial/JTAG gives a secondary console free; readable unchanged |
| **ESP32-S2** | **`idf-usb-console`** | USB-OTG only — no secondary console exists, so TinyUSB must drive it |
| classic ESP32 behind a bridge | `idf-base` | UART *is* the console |
| anything needing TFT_eSPI, LovyanGFX, GxEPD2 | `pio-base` | the Arduino ecosystem, which ESP-IDF does not replace |

`idf-base` drives **no peripheral at all** — no GPIO, no radios — which is what
makes it safe to flash onto a board whose pin map is unverified. `idf-usb-console`
deliberately breaks that to drive the USB-OTG peripheral, and costs a manual
BOOT+RESET before every reflash, because TinyUSB owns USB and esptool has
nothing to handshake with. They are siblings for that reason, not versions.

## The two rules

**1. No write without a verified backup of that specific board.** Keyed by eFuse
MAC — not by port (reassigned every replug) and not by model (shared by many
physical objects). Enforced in two places: `esp32flash.py` gates its own
`flash`/`erase`, and a PlatformIO pre-upload hook gates `pio run -t upload`,
`-t uploadfs`, and the MCP server's `upload_firmware`. Verified by running it,
not just asserted. Bypass with `ESP32_NO_GATE=1` (PlatformIO) or
`--no-backup-i-accept-the-risk` (esp32flash), both verbose on purpose.

**2. Every fact carries its provenance.** `probed` came off the silicon and is
unarguable. `unverified` is a guess and must never be wired to power. Five
levels sit between. A value with no provenance is a schema violation, because a
plausible pin number with no traceable origin is indistinguishable from an
invention.

## What this cannot do

**Recover source code.** The chip holds a stripped binary; the C++ ceased to
exist at compile time. Recoverable: the flash image, partition layout, unpacked
filesystem contents, NVS key/values, and build fingerprints — project name, IDF
version, toolchain, build host paths, embedded URLs. Not the source.

## Validated hardware

Every claim below was produced by running against the board, not by reading a
datasheet. Values are lifted from `boards/*.yaml`, so they cannot drift from
what the tools actually recorded.

| Board | Chip | `set-target` | Flash | PSRAM | USB interface | Parts | Max baud | Profile |
|---|---|---|---|---|---|---|---|---|
| ESP32-S3 devkit | `ESP32-S3` | `esp32s3` | 8MB | 8MB (AP_3v3) | `USB-Serial/JTAG` | 4 | **230400** | `e072a1fb9c5c` |
| M5 Stamp S3 | `ESP32-S3` | `esp32s3` | 8MB | none | `USB-Serial/JTAG` | 6 | **230400** | `3cdc75edd7b0` |
| Cardputer ADV (Stamp **S3A**) | `ESP32-S3` | `esp32s3` | 8MB | none | `USB-Serial/JTAG` | 4 | **230400** | `aca704007f60` |
| LilyGo T-Display S3 AMOLED | `ESP32-S3` | `esp32s3` | **16MB** | 8MB (AP_3v3) | `USB-Serial/JTAG` | 6 | **230400** | `e4b0638aec2c` |
| Adafruit QT Py ESP32-S2 **A** | `ESP32-S2FNR2` | `esp32s2` | 4MB | 2MB | `USB-OTG` | 6 | **460800** | `d4f98d661364` |
| Adafruit QT Py ESP32-S2 **B** | `ESP32-S2FNR2` | `esp32s2` | 4MB | 2MB | `USB-OTG` | 6 | **460800** | `d4f98d66124a` |
| FutureProofHomes Satellite1 CORE rev4.1 | `ESP32-S3` | `esp32s3` | 16MB | 8MB | `USB-Serial/JTAG` | 5 | **230400** | `d83bda407850` |
| M5Stack Capsule v1.1 | `ESP32-S3` | `esp32s3` | 8MB | none | `USB-Serial/JTAG` | 6 | **230400** | `aca7040355d0` |
| Flipper Zero Wi-Fi Module v1 | `ESP32-S2` | `esp32s2` | 4MB | none | `USB-OTG` | 5 | **460800** | `3030f9837418` |
| CH340 board (ESP8266) | `ESP8266EX` | `**none**` | 4MB | none | `CH340 bridge` | 0 | **230400** | `bcddc2246e97` |
| Seeed XIAO ESP32-S3 *(name inferred)* | `ESP32-S3` | `esp32s3` | 8MB | 8MB (AP_3v3) | `USB-Serial/JTAG` | 4 | **230400** | `dcb4d93b42ac` |
| HoneyHoney Marauder Double Barrel — *2nd (Flipper-side) ESP32* | `ESP32-D0WD-V3` | `esp32` | 4MB | none | `CH340 bridge` | 5 | **230400** | `489d31027e98` |
| ESP32-C6 devkit *(model not identified)* | `ESP32-C6FH4` | `esp32c6` | 4MB | none | `USB-Serial/JTAG` | 5 | **460800** | `e4b0634134d0` |
| M5Stack Tab5 *(owner-confirmed)* | `ESP32-P4` | `esp32p4` | **16MB** | not probed *(32MB per vendor)* | `USB-Serial/JTAG` | 5 | **460800** | `e8f60ae2fbcd` |
| ESP32-S3 board *(model not identified)* | `ESP32-S3` | `esp32s3` | 8MB | 8MB (AP_3v3) | `USB-Serial/JTAG` | 6 | **230400** *(backup ladder)* | `e072a1fb9c00` |
| ESP32-S3 board *(model not identified)* | `ESP32-S3` | `esp32s3` | 8MB | 8MB (AP_3v3) | `USB-Serial/JTAG` | 6 | **230400** *(backup ladder)* | `e072a1fbd190` |

The last two rows have no `board:` section in their profiles yet, so they carry
no model name and no tested `read_baud_max`. Their baud figure is what the
backup ladder recorded in `backups/<mac>/manifest.json` — 460800 failed and
230400 read the full 8MB, on every backup that tried both — not a deliberate
four-rate test like the other rows.

Backup and hash-verify: **all sixteen profiled boards**. `backups/` holds
**nineteen** directories, and the mismatch is the point — see below; two of
the extra three (`e072a1fb9c74`, `e072a1fbd2b4`) are boards with verified
backups and no profile yet. Restore:
verified on the S3 devkit, both
QT Pys, and the ESP8266, and performed on the LilyGo after its variant scan; the
M5 Stamp, the Cardputer ADV and the Flipper module have not been written to.
Console over USB: free on every S3, needs `templates/idf-usb-console` on all
three S2s, and is UART by nature on the CH340 board.

**A thirteenth board exists that cannot be backed up at all.** `489d3102a948`
is the *other* ESP32 inside the same enclosure as `489d31027e98` — the one with
the screen, the SD card and the battery. It has no USB data path: seven
connection strategies across both USB-C ports, a switch, and both boot buttons
under cold resets all reached the other unit or nothing. Its only firmware route
is the vendor's SD-card updater, driven from its own touchscreen.

So it gets a `backups/` directory holding an upstream release asset and a custom
build — both labelled *not backups*, since they cover the app region only and
have never been compared against its silicon — and a `sibling_board` section
inside its twin's profile rather than a profile of its own. That is a compromise,
not a design; `esp32ident.py` cannot reach it.

The gate behaved correctly the whole time and that is worth stating precisely:
it is keyed by eFuse MAC, it shows nothing for `489d3102a948`, and it would
refuse to flash it. It was never wrong. It was never *asked*. A session spent
carefully protecting one board gave its twin nothing, because a gate only guards
boards you point it at.

**The two QT Py rows are identical in every column but the profile id.** Same
product string, VID/PID, chip, partition layout, factory images and build dates.
Only the eFuse MAC separates them — which is the collision the MAC-keyed design
exists to prevent, and it went untested until a second QT Py appeared, because
every earlier board was a different model. They landed on separate profiles, so
board A kept its backup manifest and verified read ceiling instead of being
silently overwritten.

**The four S3 rows carry two further lessons**, and they are different in kind.

*Silicon can differ under one `set-target`.* The devkit and the LilyGo have 8MB
PSRAM; neither Stamp nor the Capsule has any. The eFuse says so in words —
`Embedded PSRAM 8MB` on three boards, `Embedded Flash 8MB` on the three M5Stack
ones — and it **names the flash vendor**, agreeing with the JEDEC id read
separately: `(XMC)` against `0x20` on the Capsule, `(GD)` against `0xc8` on the
Stamp S3. Two independent readings of one fact from different parts of the chip. The LilyGo also carries **16MB** of flash, double
every other board here. `set-target` is `esp32s3` for all four, so a build
config valid on one can mismanage memory *or overrun flash* on another.
`chip_features` and `flash_size` are read from the silicon rather than inferred
from a part number, which is what catches it. Even the flash vendor differs —
GigaDevice on the Stamp S3, XMC on the Stamp S3A — both described as "8MB
embedded".

The LilyGo is the clearest case of PSRAM being a *consequence* of the board's
job rather than a spec-sheet upgrade: an AMOLED framebuffer does not fit in
internal SRAM, so the panel forces the memory. Reading `chip_features` predicts
what a board is built to do.

*Partition layout is a **firmware** decision recorded in hardware.* The Stamp S3
carries M5Stack's stock dual 3.19MB OTA slots plus 1.5MB SPIFFS. The Stamp S3A,
running Bruce, has a **single 4.875MB app** and **3MB SPIFFS** — it spent the OTA
partner slot to buy a larger image and filesystem. Coherent for a tool storing
captures and scripts, but it means no A/B rollback, so reflashing must go
through the ROM bootloader. Reading the layout tells you what a board is *for*,
not merely what it is.

The **M5Stack Capsule** turned that comparison into a controlled one. Three
M5Stack boards, and the layouts split against the hardware rather than with it:

| Board | Flash vendor | `partition_table_md5` |
|---|---|---|
| M5 Stamp S3 | GigaDevice `0xc8` | `467eb896e29d…` |
| **Capsule** | **XMC `0x20`** | **`467eb896e29d…`** — identical |
| Cardputer ADV | XMC `0x20` | `d179fad57629…` — different |

Different silicon, same table; same silicon, different table. The variable that
tracks is **which firmware shipped**, and nothing else. Two products sharing a
vendor's stock layout collide exactly; one that was reflashed with Bruce
diverges. This is the sharpest available demonstration that a partition table is
not a hardware fingerprint — a lesson that cost real effort to learn on the
LilyGo, where the table was read as identifying and was not.

Three mechanisms had to cooperate for the QT Py pair, each verified in passing:
the USB-serial fallback keyed B's first (failed) probe correctly and its derived
MAC later matched eFuse exactly; `adopt_orphans` did **not** fire, matching only
on exact normalized-serial equality — two boards differing in the last three
octets are precisely what a looser rule would have collapsed; and `mac` upgraded
`inferred` → `probed` in place on B's successful probe.

Note the baud row. Across **seven** boards the ceiling tracks the **USB
interface**, not the individual board:

| Interface | Boards | Max read baud |
|---|---|---|
| USB-OTG | **3** × ESP32-S2 | **460800** |
| USB-Serial/JTAG | **8** × ESP32-S3 | 230400 |
| CH340 UART bridge | **2** — ESP8266 and classic ESP32 | 230400 |

Every board within an interface agrees exactly, with **zero disagreement inside
any group**. USB-Serial/JTAG now has four boards from four vendors — an
Espressif devkit, an M5 Stamp S3, a Stamp S3A and a LilyGo T-Display S3 AMOLED —
different MACs, different flash vendors, different flash *sizes* (8MB vs 16MB),
different partition layouts, all capping at 230400 and all failing reproducibly
at 460800.

An earlier version of this file claimed the ceiling was per-board, arguing that
"the two native boards disagree with each other". That conflated USB-OTG with
USB-Serial/JTAG — different peripherals — and was written from three data
points. The fourth broke it; split by interface, all agreed. Boards **five,
six, seven and eight** each tested the corrected claim rather than producing it,
and it held every time.

The ladder is still the right design, but for the plainer reason: **no constant
works.** 460800 makes S3 and ESP8266 backups *fail*; 115200 makes all three S2s
four times slower than necessary. `esp32flash.py` negotiates rather than assumes.

`n` is still small — sixteen boards, three interfaces. Treat the table as a
measured pattern, not a law. The CH340 row also acquired a wrinkle worth knowing:
one physical board can expose **two connectors with different reset wiring**. On
`489d31027e98` the micro-USB has full auto-reset while the USB-C has EN but not
DTR→GPIO0, so the same chip at the same baud either connects unattended or
returns `Wrong boot mode detected (0x13)` depending purely on which socket the
cable is in.
The pattern's strength is that boards five through ten *tested* it rather than
producing it; its weakness is that every board in a group shares one SoC family,
so what is measured is a *peripheral*, not an interface in the abstract.

The Flipper module improved that in one specific way. The USB-OTG group was two
**same-model twins** — two Adafruit QT Pys, identical in every column but the
profile id — which is weak evidence for anything beyond that model. The Flipper
module is a different vendor, a different flash manufacturer (`0x5e`, new to
this repo), a different partition layout, no PSRAM, and an Arduino build a
year older, and it landed on the same rung at nearly the same speed. That is a
genuinely independent specimen where the group previously had one.

The USB-Serial/JTAG group finally got its non-S3 specimen, and it broke the
pattern. Every S3 on that interface caps at 230400 (fails 460800). The first
**ESP32-C6** — native USB-Serial/JTAG, the same peripheral family — backed up at
**460800 on the first attempt**, no ladder discard (4MB in 14.9s). So the 230400
ceiling was never a property of the USB-Serial/JTAG peripheral at large; it is
specific to the S3. The ESP32-P4 that
followed (an M5Stack Tab5) did the same: 16MB at 460800 on the first attempt,
71s. Two non-S3 parts on this interface, both at 460800, so the S3 is the
outlier. A C3 or C5 would add a third. The C6 also adds a radio the bench had not
seen: IEEE 802.15.4 (Thread/Zigbee), alongside Wi-Fi 6.

**The bridge group got its second specimen, and it is the strongest kind.** Until
now the CH340 rung rested on one board, and that board was an ESP8266 — so
"bridge caps at 230400" and "the ESP8266 caps at 230400" were the same claim
wearing two hats. A **classic ESP32-D0WD-V3** behind the same CH340 separates
them: different SoC, different architecture, different flash vendor (`0x68`, new
here), a partition table where the ESP8266 has none. It capped at exactly
230400, failing at 460800, agreeing with the ESP8266 to the rung.

That specimen also fills the last gap in the chip lineup. Every other board here
is an S3, an S2 or an ESP8266; this is the first **classic ESP32**, and the only
one whose `chip_features` reads `Wi-Fi, BT` rather than Wi-Fi alone. Its
`idf_target` resolved to `esp32` by longest-prefix from `esp32d0wdv3` — the same
matcher that had to *not* collapse `esp8266ex` to `esp32`, now exercised on a
part number that genuinely should reduce.

It produced a **clean 4MB bridge timing**, which did not previously exist: 198.3s
against 182.0s predicted, **8.9% over model**. The ESP8266's 202s carried an
unrecorded ladder discard and was explicitly labelled a ceiling on the error
rather than the error; with a clean figure from the same interface at the same
size and rate, the two agree once that caveat is applied.

And it set a new floor for the cost of a failed rung — **2.5s**, against 4.7s,
7.4s and 9.5s. The spread across four measurements is now nearly fourfold, which
is why that number is recorded per attempt rather than assumed.

**What it does not yet validate:** the template table's *"classic ESP32 behind a
bridge → `idf-base`, UART is the console"* row. This board has been identified
and backed up, not built for or flashed. The row is now *testable* for the first
time; it is not yet tested.

Timing corroborates the mechanism. Against the 10-bits-per-byte serial framing
model, the S3 (USB-Serial/JTAG) measured 731s vs 728 predicted, the ESP8266
(real UART bridge) 202s vs 182, and the LilyGo 756.5s vs 728 — so the model
does not drift with image size. Only the S2's **USB-OTG** ran far faster than
predicted (33s vs 91), because OTG CDC does not throttle to the nominal baud.
The model stays a safe *upper* bound, which is all the derived timeout needs.

**Two of those four figures are upper bounds, not measurements** — and they are
the last ones recorded that way. Backups timed the *whole* baud ladder and
stored that as `read_seconds`, so a discarded 460800 attempt was charged to the
rung that actually produced the image:

| figure | rung | clean? |
|---|---|---|
| S3 731s vs 728 | pinned 115200, no ladder | **clean** |
| S2 33s vs 91 | 460800, first rung took it | **clean** |
| ESP8266 202s vs 182 | fell back from 460800 | inflated by an unrecorded amount |
| LilyGo 756.5s vs 728 | fell back from 460800 | inflated by an unrecorded amount |

So the ESP8266's "11% over model" and the LilyGo's "3.9%" are **ceilings on the
error, not the error**. Seven of the ten boards fall back — the six
USB-Serial/JTAG boards and the CH340 bridge; the three USB-OTG S2s never do —
so any laddered duration in a *pre-change* manifest carries the same inflation.

Two boards have now been backed up *after* the fix, and between them they show
both shapes. The Flipper module took the first rung, so its figures are equal:
`read_seconds` 33.2, `ladder_seconds` 33.2, one `attempts` entry marked `ok`.
The Satellite1 fell back, and its figures diverge:

| key | value |
|---|---|
| `read_seconds` | **750.5** — the 230400 rung alone |
| `ladder_seconds` | **755.2** — wall time the operator waited |
| `attempts` | `{460800, 4.7s, ok:false}`, `{230400, 750.5s, ok:true}` |

Exactly the discarded attempt apart, with the rungs summing to the ladder total
— the invariant `test_flash.py` asserts, now observed on hardware rather than
against a scripted clock.

It also produced a number that did not previously exist: **the cost of a failed
rung**. Two have now been measured, and the result is that it is not a constant:

| Board | Discarded 460800 attempt |
|---|---|
| Satellite1 CORE | 4.7s |
| M5Stack Capsule | 7.4s |
| LilyGo T-Display | **9.5s** |

Twice the spread between the extremes. The S3 devkit's profile has claimed *"reproducible in <6s"* since the
first day, hand-measured on that one board and stated as though it described the
failure mode; the Capsule exceeds it. That note now carries a caveat rather than
being deleted, because the bound was true where it was taken.

Predicting the Capsule's fallback at "about 4.7s" before the read was the same
error in miniature — one measurement promoted to a constant, committed within
the hour of writing that pattern down. The timer records the cost per attempt
precisely so it does not have to be assumed.

**The LilyGo settled the question of what the old field measured**, because it is
the only board read both before and after the fix:

| Run | `read_seconds` | `ladder_seconds` | discard |
|---|---|---|---|
| #1, pre-fix | **756.5** (whole-ladder) | not recorded | not recorded |
| #2, post-fix | 747.3 (clean) | **756.8** | 9.5s |

The old field and the new `ladder_seconds` agree to **0.3 seconds** on the same
board doing the same operation. That is direct evidence the old `read_seconds`
really was whole-ladder time and that `ladder_seconds` reproduces it exactly,
rather than an argument from reading the code. The clean read is 747.3s — 2.6%
over model, not the 3.9% the inflated figure implied.

And 750.5s is the first *clean* 16MB timing here — 3.1% over the model, against
the LilyGo's whole-ladder 3.9% for the same size and rate. The two boards are
within about a second of each other once the discard is removed, which is what
the caveat on those older figures predicted.

`read_with_fallback` now times each rung separately and returns them:

| manifest key | meaning |
|---|---|
| `read_seconds` | the successful rung alone — what the transfer actually cost |
| `ladder_seconds` | wall time the operator waited, discarded attempts included |
| `attempts` | `{baud, seconds, ok}` per rung, in order |

`ladder_seconds` is exactly `sum(a.seconds for a in attempts)`. `test_flash.py`
asserts that on `read_with_fallback`'s return value **and** on the manifest
`cmd_backup` actually writes. The second is the one that matters: reinstating
the old whole-ladder value passed every assertion the first had, because
nothing exercised the manifest write — which is where the bug lived.

**The eight entries written before this change carry no `attempts` key**; for
those, read `read_seconds` as whole-ladder time. They were left as recorded
rather than retro-fitted, since the split cannot be recovered after the fact.
(Eight entries across seven files — the S3 devkit has two, and its first
predates the ladder entirely.)

The per-rung records also turn "the ladder fails fast" — until now a claim in a
profile note — into data the next backup collects on its own.

**The S3 proved the happy path.** Identify, back up (8MB), flash different
firmware, run it, restore — and the restored image is **byte-identical** by
SHA-256 across all 8,388,608 bytes. It also established the repo's first
`verified` fact by physical test: 256KB reads succeeded at 115200 and 230400,
and failed reproducibly at 460800 and 921600.

**The S2 proved the failure paths**, and was worth more. It carries `tinyuf2`
alongside an Arduino app plus a FAT partition, so USB is claimed by application
firmware and esptool often cannot auto-enter the bootloader. Bugs only it could
find:

- a probe that fails still reads USB, so `profile_key()` hashed and orphaned a
  second profile for one board
- `--after hard-reset` ended every probe stage by resetting, consuming the
  single manual BOOT+RESET the pipeline depended on
- the same default in `backup` re-enumerated the board mid-workflow, so the
  `idf.py flash` that followed opened a port that no longer existed
- **and the same default again in `restore`, `flash` and `erase`**, found five
  months later — the earlier fix was applied where the symptom appeared rather
  than everywhere the pattern lived (see below)
- back-to-back esptool calls contended for the USB CDC endpoint
- a failed probe **downgraded** a `probed` MAC to `inferred`, because the merge
  only filled in absent fields — a guess overwriting a measurement
- its USB identity is **mode-dependent** — `239a:8111` "QT Py ESP32-S2" under
  tinyuf2, `303a:0002` "ESP32-S2" under the ROM bootloader *or* an app using
  native CDC, which are indistinguishable from the descriptor alone

Its restore was verified **by region**, which a whole-image hash could not do:
bootloader, partition table, `ota_0`, `ota_1`, `uf2` and `ffat` all
byte-identical; 50 bytes of 4,194,304 differ, all inside `nvs`, written by
tinyuf2 when the restored firmware booted. A whole-image SHA-256 answers "did
the write land" but cannot separate "restore failed" from "board booted and did
its job". Comparing against the probed partition table can — a concrete reason
the profile carries the layout and not just the sizes.

Both boards independently confirmed that the USB serial-number descriptor
equals the eFuse MAC (`E0:72:A1:FB:9C:5C`, `d4:f9:8d:66:13:64`). That is what
`profile_key()` falls back to when a probe cannot reach the chip — recorded as
`inferred`, never `probed`, because two-for-two is a strong hint and not a
measurement.

**The CH340 board closed the bridge path**, which had never met hardware —
both other boards are native USB. It probed clean on the first attempt: no
BOOT+RESET, no port churn, no vanishing. Every problem that dominated the S2
work came from the SoC *being* the USB device; here the CH340 is, and it stays
enumerated regardless of what the SoC does.

It also turned out to be an **ESP8266, not an ESP32**, which tested more than
intended. `ESP8266EX` normalises to `esp8266ex`, matches no ESP-IDF target, and
`idf_target` is emitted as `None` with provenance `unverified` and a note naming
what it normalised to. It did not invent `esp8266` — and did not fall back to
`esp32`, which a prefix matcher written slightly differently would have, since
both begin with `esp`. Its `usb_product` is `USB2.0-Serial`: the *bridge chip's*
generic string, naming neither the board nor the SoC, unlike the S2's
`QT Py ESP32-S2`.

> **Scope: ESP8266 support stops at identification, backup and restore.** There
> is no IDF target, no ESP32-style partition table, and no app descriptor, so
> those sections are empty rather than wrong — the pipeline degrades stage by
> stage. Building for one needs ESP8266_RTOS_SDK, not ESP-IDF, so there is no
> `idf.py flash` path here and none is claimed. Treat it as a probe, back-up
> and restore target, not a build target.

`restore` was exercised and verified **byte-exact**: 4,194,304 bytes read back
after the write hashed identically to the backup.

Across three restores the picture is consistent, and the S2's delta is a
*reproducible signature* rather than an explanation:

| Board | Result |
|---|---|
| ESP8266 | bit-identical — its firmware writes nothing to flash on boot |
| ESP32-S2, restore #1 | 50 bytes, all in `nvs` |
| ESP32-S2, restore #2 | **50 bytes, all in `nvs`** — same count, same region |

A **second** QT Py — a different board of the same model — then showed **49**,
which is the useful result:

| Board | Restore | Image | `nvs` delta | Every other region |
|---|---|---|---|---|
| ESP8266 | #1 | 4MB | 0 | identical |
| QT Py A | #1 | 4MB | 50 | identical |
| QT Py A | #2 | 4MB | 50 | identical |
| QT Py B | #1 | 4MB | **49** | identical |
| **LilyGo** | #1 | **16MB** | **0** | identical |
| **Flipper module** | #1 | 4MB | **0** | identical |

The same board reproduces exactly; a different board of the same model does
not. So the count is **device-specific** — MAC-derived values, a differing key
length — rather than a fixed firmware signature. An earlier version of this
file said tinyuf2 "initialises the same NVS keys on every boot", implying an
identical count. That was built on one board and the second narrowed it.

**The LilyGo is the strongest row.** It is the first 16MB verification — double
the previous largest image — and the first verified after *different* firmware
ran on the board: `projects/i2c-variant-scan` was flashed onto it, ran, and was
then restored. **Zero differing bytes across all 16,777,216**, every region, with
the read-back sha256 equal to the backup's.

A caveat was written down *before* that measurement: the verification came hours
and several power cycles after the restore, so a non-zero `nvs` delta could not
have been attributed to the restore rather than to the firmware's own boots. The
zero result makes it moot — nothing wrote to flash at all, so there was nothing
for the extra boots to confound. It is recorded in the profile anyway, because it
was the right caveat for the result it was written against.

The comparison itself was validated before being trusted, against two controls:
the backup against itself (every region zero) and against an unrelated 16MB image
(differences everywhere, with the per-region totals **reconciling exactly** with
the whole-image count). That reconciliation is the load-bearing check — it proves
the regions leave no gap where a difference could hide and be silently
under-reported.

**The Flipper module's restore is the only one that proves the write happened.**
Every other row restored over firmware that differed from the backup, so a match
meant something. This board was **bit-identical to a backup taken six hours and
several power cycles earlier** — its firmware writes nothing to flash — which
made the obvious test worthless: restoring bytes that are already present and
finding a match is indistinguishable from the write doing nothing at all.

So the flash was **erased first** and confirmed blank — 0 of 131,072 bytes
non-`0xff`, byte 0 going `0xe9` → `0xff` — before the restore ran. Only then does
a bit-identical read-back mean the restore actually wrote. That check is the
difference between a verification and a tautology.

It is also the first USB-OTG restore verified on a board that is **not** an
Adafruit QT Py. The two QT Pys are same-model twins, so everything known about
restoring over USB-OTG previously rested on one product.

What holds across all six restores is the claim that matters: **`restore` is
exact.** Bootloader, partition table, both app slots, `uf2` and `ffat` are
byte-perfect every time, and every byte that moves is inside the one partition
designed to be written. A whole-image SHA-256 reports only "mismatch" and
leaves you guessing; the region breakdown separates *restore failed* from
*firmware booted and did its job* — which is why the profile carries the
partition layout and not just the sizes.

**Console over USB on the S2 took a third approach.** Parts with a
USB-Serial/JTAG controller (S3/C3/C6/C5/H2/P4) get a secondary console for free
and `templates/idf-base` is readable over USB unchanged. The S2 has only
USB-OTG, and two approaches failed on hardware — the stock template, and
`CONFIG_ESP_CONSOLE_USB_CDC=y` — each flashed and hash-verified, each producing
a board that ran correctly and presented **no USB device at all**.

`templates/idf-usb-console` solves it with `espressif/esp_tinyusb`, which drives
the OTG peripheral itself. Verified on the QT Py: enumerated as `303a:4001` and
printed its self-report over CDC.

It is a **sibling** of `idf-base`, deliberately not a change to it. `idf-base`
drives no peripheral at all, which is what makes it safe on a board whose pin
map is unverified; a USB device stack is a peripheral. Keeping them separate
preserves that guarantee for every other board.

### The field that identifies a build, and the four that do not

The README already says an `arduino-lib-builder` stamp identifies a *build*, not
a board — the M5Stack Capsule and the LilyGo carry byte-identical ones. Flashing
LilyGO's published factory image onto the LilyGo pushed that further, because
here the stamp could not even distinguish **two different builds of the same
project on the same board**.

LilyGO ships a factory image for this family, and not where you would look for
it: all fourteen releases carry **zero assets**, so the Releases page is empty.
The image lives in the git tree at `firmware/firmware.bin` on `master`
(2,566,928 bytes, last changed 2026-01-07).

Its descriptor is byte-identical to the one already on the board:

| field | resident app | published image |
|---|---|---|
| project | `arduino-lib-builder` | same |
| version | `esp-idf: v4.4.7 38eeba213a` | same |
| built | `Mar  5 2024 12:12:53` | same, to the second |
| **`app_elf_sha256`** | `61d714e4…` | **`b697e0d2…`** |

Four fields agree and the binaries are 70.7% different. `esp_app_desc_t` carries
exactly **one** field that identifies a build, and it is none of the readable
ones. The profile has recorded `app_elf_sha256` since the first probe; the
mistake was reaching for the version string first.

**The diff before the flash is what made it a safe operation**, and it is worth
copying as a procedure. Comparing the downloaded image against the backup
region by region:

| region | result |
|---|---|
| bootloader (32KB) | **identical** — 0 bytes differ |
| partition table (4KB) | **identical** — 0 bytes differ |
| app0, over the image's extent | 1,769,209 of 2,501,392 differ (70.7%) |

Same bootloader and same layout means only `app0` changes — which is what
reduced this from "flash a vendor blob and hope" to a bounded operation.

One reading needed correcting along the way. A first scan reported the backup
"contains data" past the published image's extent, which looks like stale bytes
from an earlier, larger flash. Walking the six ESP image segments to find where
each app *actually* ends shows the resident app simply ran **8,784 bytes
further**, and everything past it was cleanly `0xff`. The scan had compared
against the wrong boundary — the image's length rather than the app's.

**Verifying the flash needed evidence the board could not give in words.** After
flashing, every readable descriptor field is exactly what it was before. Only
`app_elf_sha256` moved, to `b697e0d2…`, matching the downloaded image.

And the console stayed silent — which proves nothing on its own, so it was not
treated as proof. Earlier the same night `projects/i2c-variant-scan` printed over
this board's USB-Serial/JTAG console, so the path works and this firmware simply
does not use it. Positive evidence came from a **20KB read** of `nvs` instead:
**688 of 20,480 bytes changed** against the pre-flash backup, so the firmware
booted and wrote. A targeted partition read is a cheap boot check when a board
has nothing to say — seconds rather than the twelve minutes a full image costs.

**What the flash actually gained, and how to find that out.** The display looked
identical afterwards, which is the *expected* result — `initSequence.cpp/.h`, the
RM67162 single-SPI init, has had zero commits since 2024-12-18, so nothing
touched this board's display path. But "identical UI" is not "identical
firmware", and 70.7% of the bytes differ. Comparing the symbol strings compiled
into each binary answers what changed without any source to diff:

| symbol | published image | resident app |
|---|---|---|
| **PCF85063** — the RTC at `0x51` | 2 references | **0** |
| CST816 — the touch controller at `0x15` | 6 | 4 |
| `beginAMOLED_191_SPI` | 1 | 1 |

**The original firmware carried no RTC driver at all.** The board has a PCF85063
— the I2C scan found it at `0x51`, and it is one of the three devices that
identified this unit as the Plus — and the firmware it shipped with could not
talk to it. That is a concrete functional gain, established by comparing two
binaries rather than inferred from a file date.

**And it corrects a claim the research produced.** The source sweep concluded
that `BOARD_AMOLED_191_SPI` first appears in library v1.1.0 (2024-10-14), so
firmware carrying a March 2024 stamp "predates its own board support". The
resident binary contains `beginAMOLED_191_SPI`, so it does not.

The reason is the same stamp failing one level deeper: `Mar 5 2024 12:12:53` is
the **arduino-lib-builder core's** build time, not the sketch's. It cannot date
the firmware. The resident app was built at some unknown point *after* October
2024 while reporting a March 2024 timestamp.

That single field has now failed four distinct ways in this repo: it does not
identify a board (it collides across LilyGO and M5Stack), it does not identify a
build (two different binaries share it byte-for-byte), it cannot distinguish two
builds of the same project on the same board, and it does not date the firmware
it is attached to. `app_elf_sha256` does the first three; nothing in the
descriptor does the fourth.

### The first upgrade the gate was actually built for

Every flash before this one was a test: write something, prove it ran, restore.
The Satellite1 was the first time the promise was cashed in for real work —
a firmware upgrade the operator wanted to **keep**. It went from Satellite1
`v0.0.5-beta.1` (ESPHome 2024.11.2, IDF 4.4.8, Dec 2024) to `v0.2.0` (ESPHome
2026.4.5, IDF 5.5.4, May 2026), about thirteen releases.

The interesting part is what had to be checked first, because a vendor factory
image is not a restore — it carries its **own partition table**, and writing one
that disagrees with the board's silently strands whatever lived in the old
layout.

Three checks, in order, all before anything was written:

1. **Parse the image's partition table and compare it entry-by-entry** against
   the probed one. Identical offsets throughout; `nvs` differed only in size,
   `0x6d000` → `0x70000` at the same `0xf90000` start — growing to fill the
   flash, which does not invalidate existing entries.
2. **Confirm the image's span.** 3,334,320 bytes written at `0x0` reaches
   `0x32e0f0`. `nvs` at `0xf90000` is nowhere near it, so Wi-Fi credentials and
   entity states were never at risk.
3. **Confirm a verified backup existed** — which is the gate's job, and it said
   so before allowing the write.

Afterwards the board was re-probed rather than trusted: `app0` reads project
`satellite1`, version `2026.4.5`, IDF `5.5.4`, built `May 28 2026 21:52:27`, and
the flashed table matches the image byte-for-byte.

**A check that looked like a test and was not.** The first attempt at step 1
hashed the image's table with a hand-rolled md5 over the `0xff`-stripped region
and compared it against the profile's `partition_table_md5`. Those are different
computations over different byte ranges — the profile records the md5 record
**ESP-IDF embeds in the table itself** (magic `EBEB`, covering only the bytes of
real entries). The two numbers were never comparable, and confirming it after
the fact showed the hand-rolled method returns `cc9a39b7…` where the tool
reports `67654859…` for the very same bytes. The conclusion survived only
because step 1 was then done properly by parsing. It belongs to the pattern
catalogued in [the build log](docs/session-2026-09-04.md#1-checks-that-report-success-for-the-wrong-reason)
— a check that cannot distinguish *"I compared them"* from *"I compared the
wrong things."*

**The validator caught the other half.** `board.firmware_running` was written
with provenance `verified` and rejected:

```
ERROR d83bda407850.yaml: board.firmware_running claims 'verified'
  but no verification_log entry tests it
```

Top provenance requires its method on the record. The rule fired on the person
writing the profile, which is the only place it could usefully fire.

**The one thing a backup here does not cover.** The Satellite1's XMOS XU316 has
its **own SPI flash**, written by the ESP32 over SPI — `esptool` cannot see it,
so the 16MB image does not contain it. It is not unrecoverable: the ESPHome
build embeds an XMOS image and reflashes it on boot, so the co-processor follows
whatever ESP32 firmware is running. But it means the guarantee is narrower than
on the other eight boards. Restoring the pre-update image would put back
`v0.0.5-beta.1`, which would then reflash the XMOS to *its* embedded version —
recovery by a different route than "restore the image", and worth knowing before
relying on one.

#### An option that is ignored is worse than one that does not exist

`--after` was found and fixed once, in `backup`. It was still live in
**`restore`, `flash` and `erase`**, because the fix went where the symptom
appeared rather than everywhere the pattern occurred.

The consequence was measured, not theorised. Verifying the Satellite1's restore,
the board was parked in download mode at every step precisely so nothing would
boot — and the read-back still showed **65 bytes changed in `nvs`**. Two
consecutive `nvs` reads came back identical, ruling out esptool connects as the
cause. Reading the source explained it:

```python
rc, so, se = esp.run(port, "write-flash", "0x0", path,
                     timeout=args.timeout, baud=args.baud)   # no after=
```

`--after no-reset` was parsed, accepted, and dropped. esptool applied its own
default of `hard-reset`, the board booted, ESPHome wrote to `nvs`. **The delta
read as firmware behaviour until the code was read** — which is the damage a
silently-ignored option does. It does not fail; it produces the opposite
outcome and lets you attribute it to something else.

`flash` and `erase` dropped `--baud` too, so those ran at esptool's default rate
whatever was asked for.

Three things were true of all three functions and of none of `backup`:

- **They had no tests at all** — which is why a fix to `backup` did not travel.
  Nineteen assertions now cover them, and reverting any part of the fix fails
  between one and three of them.
- **They never called `report_board_state()`.** The function existed and only
  `backup` used it, so after a restore, flash or erase nobody was told whether
  the port had moved or the board was parked — the exact information whose
  absence caused the original failure.
- **`erase` is where it matters most.** An erased USB-OTG part has no firmware
  left to bring USB up, so it disappears entirely and needs BOOT+RESET.
  Measured three times on the Flipper module. Saying so is the difference
  between an expected outcome and an apparent brick.

## What identification cannot reach

Six boards were identified down to flash vendor and partition layout. The
seventh stops sooner, and the reason is worth recording because it is a limit
of the method, not a gap in the effort.

**"LilyGo T-Display S3 AMOLED" is a family, not a board.** At least six ship
under names that close to each other:

| Variant | Panel | Controller |
|---|---|---|
| T-Display-AMOLED-Lite 1.47" | 194×368 | SH8501 |
| T-Display-S3 AMOLED 1.91" | 240×536 | RM67162 (QSPI) |
| T-Display-S3 AMOLED **Plus** 1.91" | 240×536 | RM67162 (single SPI) |
| T4-S3 2.41" | 450×600 | RM690B0 |
| T-Display-S3-AMOLED-1.64 | 280×456 | — |
| T-Display-S3-AMOLED 1.43/1.75" | 466×466 round | CO5300 or SH8601 |

Every one is ESP32-S3R8 with 16MB flash and 8MB OPI PSRAM. **The eFuse reading
that separated the other six boards separates nothing here.**

> **Resolved on hardware.** An I2C scan pinned it: **T-Display-S3 AMOLED Plus
> 1.91"**, RM67162 over *single SPI*. Read the rest of this section anyway — the
> interesting part is what the answer did to the guesses that preceded it.

Nor does anything else the probe collects, and this generalises:

| Field | Why it does not identify a board |
|---|---|
| `partition_table_md5` | byte-for-byte espressif's `arduino-esp32` `default_16MB.csv` |
| USB `303a:1001` | the generic Espressif native USB-Serial/JTAG ID |
| app `arduino-lib-builder / v4.4.7` | the standard arduino-esp32 core build stamp |

**Those three identify a *build*, not a board.** On the other six they happened
to correlate with one, which is a different thing and easy to mistake for the
same thing.

The **Capsule proved it without being asked to.** Its app descriptor is
byte-identical to the LilyGo's — same project, same IDF version, same build date
**and the same build second**:

```
arduino-lib-builder | esp-idf: v4.4.7 38eeba213a | Mar  5 2024 12:12:53
```

Two unrelated vendors, an M5Stack device and a LilyGO one, shipping the same
`arduino-lib-builder` artifact. Their ELF hashes differ (`a2d0f822…` vs
`61d714e4…`), so the *applications* are not the same — only the stamp collides.
Which is the whole point: a field that two different products can share to the
second is not an identifier, however specific it looks.

Five source lanes were searched — LilyGO's repos, the ESP Component Registry,
`esp-bsp`, panel drivers, and the schematics. Results, recorded in the profile
with source URLs:

- **No BSP exists** for any variant, so the research queue's own "check for a
  BSP first" shortcut is closed here. `espressif/esp-bsp` ships 26 board support
  packages — ESP-BOX, Korvo, six M5Stack boards, Waveshare — and not one LilyGO.
  *(A panel driver does exist, which this first pass missed; see below.)*
- The circumstantial case for the 1.91" non-touch board is real but weak: its
  board JSON matches flash size, flash mode, memory type, USB hwids and
  partition file. The same file would match several siblings, so it is recorded
  as `community` provenance and labelled circumstantial, not as an answer.

### A driver does exist, and the first search was malformed

The line above originally read *"a panel driver must be written or a third-party
one adopted."* Re-checking once the variant was known found one already
published:

**`crosser/esp-lcd-panel-rm67162` v0.3.0** — "ESP LCD RM67162 OLED driver",
ESP-IDF ≥ 5.0, ships an `rm67162_lvgl-demo` example. Its readme is unusually
well matched to this board:

> only works when the controller is connected over **3-Wire SPI**, and does not
> use DC pin … tested only against: **LilyGO T-Display-S3-AMOLED** dev module.

Three-wire SPI is how this board is wired (`RM67162_AMOLED_SPI`, `d2 = d3 = -1`),
not the QSPI mode its siblings use. **Caveat: 17 total downloads and one
maintainer.** A lead worth trying, not a vendor artifact.

It also **corroborates GPIO38 from an unrelated direction.** The readme notes the
LilyGO board "has a Display Power GPIO pin that needs to be set to high to enable
display", and that the Waveshare board it also supports has none (pass `-1`).
Someone writing a driver against working hardware reached the same pin and the
same meaning this repo took from a schematic.

Two other routes exist if it does not fit: `esp-bsp` ships **`esp_bsp_generic`**,
which configures an SPI display on arbitrary pins via Kconfig; and Espressif
publishes `esp_lcd_sh8601` and `esp_lcd_co5300` — official drivers for the panels
on *other* variants of this family, though not this one.

**Why the first pass said none existed.** Its registry queries used `?search=`,
which the API rejects as an unknown field. Four searches returned no results
because they were **malformed, not because nothing was there.** The correct
parameter is `?q=`, established by running a control query for a component known
to exist — the same discipline that catches a test suite reporting zero failures
because it counted the wrong thing.

**`pinmap` now holds pins, every one `unverified`.** The driver example's
`Kconfig.projbuild` supplied a third independent set — SCK 47, D0 18, D1 7,
D2 48, D3 5, CS 6, RST 17 active-high, **PWR 38 on-level 1**, button 0, geometry
240x536 — agreeing exactly with LilyGO's own header and factory example. Three
sources reaching the same numbers separately is strong evidence, and still not a
measurement on this unit, so every entry is `unverified` and the validator emits
a *"do not drive this pin"* warning for each. That is the design working, not
noise.

GPIO38 is the best-corroborated pin here: LilyGO's Touch and Plus schematics
label it `OL_EN`, and the driver example independently defaults the panel-power
pin to 38 at active-high, its readme noting the Waveshare board it also supports
has none. Three sources, two of them arrived at from working hardware rather
than from a schematic.

Two caveats travel with the map. All three sources describe the **non-touch
QSPI** board, so `D2`/`D3` are unused on this Plus's regular-SPI wiring, and
GPIO21/GPIO4 carry different functions here. And the earlier claim that this
driver suits the Plus because it is "3-wire SPI" was **wrong**: three-wire means
*no DC pin*, a protocol choice, not a single data lane. The example's bus width
is a separate Kconfig option that defaults to QSPI. It does offer "Regular SPI",
which `projects/lilygo-amoled-demo` selects along with the Plus's 40MHz rate.

**It was flashed, and the panel stayed black.** The reason is worth recording,
because the driver is not misconfigured — it is the wrong tool, and no setting
fixes it. `LilyGo_AMOLED.h` carries **two init command arrays for the same
controller**:

| config | init sequence | board |
|---|---|---|
| `RM67162_AMOLED` | `rm67162_cmd` | QSPI siblings |
| `RM67162_AMOLED_SPI` | **`rm67162_spi_cmd`** | this Plus |

**Bus width and init sequence are independent.** Selecting "Regular SPI" changes
how bytes are clocked out, not which commands are sent — so the panel receives
an init sequence its wiring does not accept, every ESP32-side call returns
success, and the screen stays dark. The driver would need `rm67162_spi_cmd`
added; that is a bounded piece of work, not a config change.

**It works now, and the fix was in a layer none of that touched.** See below.

The vendor block also gave a pin no other source had — **TE on GPIO9**.

And a real defect in the example, fixed in `projects/lilygo-amoled-demo`: its
`spi_bus_config_t` compound literal leaves `data4`–`data7_io_num`
zero-initialised, and **0 is a valid GPIO**, so the SPI driver claimed GPIO0 —
the S3's BOOT strapping pin. The app drove it low and the board came up in
`boot:0x21 (DOWNLOAD)` on every subsequent reset. The
`spi_common: GPIO 0 is conflict` warning at init says exactly this; it was
dismissed here as benign once, which it is not. Pinning the unused lines to `-1`
fixed it, confirmed by the warning disappearing from a power-on boot log.

### The panel lights: it was the transport, not the init

Six configuration permutations failed — bus width, init sequence, the GPIO0
conflict, bypassing LVGL, power polarity, D2/D3 — and every one of them sat in a
layer **above** a transport that could never have worked.

`LilyGo_AMOLED.cpp::writeCommand()` settled it in one glance:

```c
if (spiDev) {                                 // the Plus's SPI path
    digitalWrite(boards->display.d1, LOW);    // GPIO7 LOW  = COMMAND
    spiDev->write(cmd);
    digitalWrite(boards->display.d1, HIGH);   // GPIO7 HIGH = DATA
```

**GPIO7 is a DC pin.** This board is conventional 4-wire SPI. The driver's
transport embeds control bytes in a 32-bit command word and uses no DC line —
its readme says so plainly. Those are different protocols on the same wires, and
no pin value, bus width, polarity or init sequence bridges them.

`projects/lilygo-amoled-demo` now drives it: `dc_gpio_num = 7`,
`lcd_cmd_bits = 8`, LilyGO's `rm67162_spi_cmd` sequence, regular SPI at 40MHz.
Full-screen white, red, green and blue confirmed on the panel **in that order**,
painted directly before `lv_init()` so nothing in LVGL could explain the result
either way. The pin map is now **`verified`** on hardware: PWR 38, RST 17,
SCK 47, MOSI 18, CS 6, DC 7.

The colours settle two further things and deliberately not a third:

| claim | status | why |
|---|---|---|
| RGB565, no swap, not inverted | **verified** | byte-swapped RGB565 shows red as dark blue-green; an inverted panel shows complements. Neither happened |
| addressing covers 240×536 | **verified** | 16-row stripes over the full height left no unpainted band and did not wrap |
| orientation (`swap_xy(true)`, `mirror(true,false)`) | **verified** | needed the LVGL scroll text — the first asymmetric content — which reads upright and left-to-right |

Writing them separately is the point. It would have been easy to call "the
display works" one verified fact. It is three, and the **third needed a
different experiment**: a uniform colour is rotation-invariant, so the fills that
proved colour format and addressing were structurally incapable of settling
orientation however carefully they were run.

The LilyGo's display is now fully characterised — pins, transport, init
sequence, colour format, addressing and orientation, all verified on the board
rather than read from a document. It began the night as *"no ESP-IDF support
exists for this variant."*

**Reported upstream:**
[crosser/esp-lcd-panel-rm67162#5](https://github.com/crosser/esp-lcd-panel-rm67162/issues/5).
The two additions live in `projects/lilygo-amoled-demo/components/`, each behind
a Kconfig option defaulting **off**, so the existing code paths are byte-identical
when they are not selected. The issue says plainly what was *not* tested: there
is no QSPI board here, so it is unproven that this does not regress the boards
the driver was written against — and issue #1 on that repo is a user reporting it
working out of the box on a Waveshare 1.91", which is exactly the configuration
at risk. "Both options default off" is an argument, not a test, and it is
labelled as one.

**The wrong correction cost most of the time.** An earlier reading here was that
GPIO7 "becomes DC" — which was right. It was then overturned, and the overturning
written into this file and the profile, because the struct's separate `DC` field
reads `BOARD_NONE_PIN`. That field is unused on this path; LilyGO drives
`display.d1` directly. **The struct said one thing and the code consuming the
struct said another**, and the struct was believed.

Two lessons worth more than the pin map. `esp_lcd_panel_io_spi` accepts both
framings through one API — `lcd_cmd_bits = 32` with no DC, or `8` with a DC pin.
Both compile, both return `ESP_OK`, and **nothing on this bus reads back**, so
the wrong choice is silent rather than wrong. And when a second attempt in a
layer fails, that is the signal to go read the layer below, not to permute the
one you are in.

**A note on debugging a self-emissive panel.** An AMOLED has no backlight, so
*unpowered* and *powered, initialised, drawing all-zero pixels* are the same
observation. "Black" therefore narrows nothing — the discriminating test is a
**solid bright fill**, which takes the graphics stack out of the question. That
test was never run here, so it also remains unexcluded that the panel is simply
dead. The profile records this as `inferred`, not `verified`, for that reason.

Two LilyGO-owned sources assign
different *functions* to the same GPIOs on boards both label 1.91":

| GPIO | One build | Another build |
|---|---|---|
| **38** | `PIN_LED` — green LED, confirmed in the schematic netlist | **`OL_EN` — AMOLED panel power enable** |
| **21** | button with a 10K pull-up | touch controller INT |
| **4** | battery sense ADC (1.91") | **SD-card MISO (T4-S3)** |

Writing either set down would be a coin flip on a live rail. The QSPI pins two
repos *do* agree on are kept as a note-level lead, not a pinmap, because a third
vendor file disagrees.

A second pass corroborated each finding against a *different* source than the
one it came from — 24 checks, 21 agreeing at low risk. It sharpened the picture
in one direction only: **more variant-dependent, not less.**

The one contradiction is instructive. The first pass reported the battery
divider ratio as "not established"; the second extracted the vendor schematic's
Altium netlist and found it exactly — `BAT → R15 10K → BAT_VOLT → R16 10K → GND`,
ratio **2.0** on GPIO4, independently confirmed by the driver's
`analogReadMilliVolts(adcPins) * 2`. A value, from a vendor source, corroborated
twice. It is still not in the profile as a value, because of what came with it:

| Variant | Battery sense |
|---|---|
| 1.91" QSPI | `adcPins = 4`, no PMU — **ratio 2.0 applies** |
| 1.91" SPI / Plus | `adcPins = 4` but a PMU shadows it; reads BQ25896 over I2C. The ADC path is dead code |
| 1.47" Lite | `adcPins = -1`, AXP2101 — **no divider exists** |
| 2.41" T4-S3 | `adcPins = -1`, SY6970 — no divider, and **GPIO4 is SD-card MISO** |

A hardcoded `analogRead(4) * 2` is correct on one of four boards, reads a card
data line on another, and on the remaining two returns a plausible-looking wrong
number instead of failing. That is worse than having no value at all — which is
the argument for `status: blocked` over a best guess, stated as evidence rather
than as caution.

Worth separating, because it changes what is actually risky: the display **bus**
parameters — clock, command/address bits, SPI mode — cannot damage anything if
wrong. Worst case is a blank or garbled panel. The hazard is entirely in the
*pins* that travel alongside them.

One source turned out to disagree with the hardware outright: the non-touch
schematic shows a **W25Q32 (4MB)** where this unit probed **W25Q128 (16MB)**.
A published vendor schematic is one source, not ground truth — recorded as a
`schematic_trust` queue entry so the next reader does not take it on faith.

Four of the five queue entries are `blocked` on resolving the variant — and the
research turned up a **programmatic** way to do that, which is better than the
one I first wrote down. LilyGO's own library autodetects the board by I2C probe
in `LilyGo_AMOLED::begin()`:

| Probe | Result |
|---|---|
| `Wire.begin(1,2)` → AXP2101 present | 1.47" Lite |
| `Wire.begin(3,2)` → CST816 present | a 1.91" **touch** board… |
| …then `0x51` (PCF85063 RTC) present / absent | …**Plus** (SPI) / **Touch** (QSPI) |
| `Wire.begin(6,7)` → SY6970 present | 2.41" T4-S3 |
| none of the above | 1.91" **non-touch** (QSPI) |

Non-destructive, vendor-sanctioned — their library runs it on every boot across
every family member — and it costs one flash, which the gate permitted because
this board has a verified backup.

`projects/i2c-variant-scan` reproduces that sequence and reports only. It ran:

```
pair A  SDA=1  SCL=2   -> no devices
pair B  SDA=3  SCL=2   -> 0x15 0x51 0x6b

VARIANT : T-Display-S3 AMOLED Plus 1.91in (RM67162, single SPI)
BASIS   : CST816 (0x15) AND PCF85063 RTC (0x51) on SDA=3/SCL=2
```

`0x15` CST816 says a 1.91" touch board; `0x51` PCF85063 RTC says **Plus**, not
Touch; `0x6b` BQ25896 is the `BOARD_AMOLED_191_SPI` PMU. Three independent
confirmations on one bus. Pair C was never driven — the scan exits at the first
hit, as LilyGO's own autodetect does, so the display-bus pins were never touched.

### What the answer did to the guesses

This is the part worth keeping. **Every one of the three GPIO conflicts resolved
to the side that would have been wrong**, and the circumstantial evidence pointed
at the wrong board:

| Recorded before the scan | After |
|---|---|
| "consistent with the 1.91" **non-touch** board" — its board JSON matched flash size, mode, memory type, hwids *and* partition file | **Wrong.** It matched a *sibling* |
| GPIO38 — `PIN_LED` or `OL_EN`? | **`OL_EN`** — panel power enable |
| GPIO21 — button or touch INT? | **touch INT** |
| GPIO4 — battery ADC, divider 2.0? | **dead code**, shadowed by the BQ25896; battery is read over I2C |
| QSPI pins two repos agreed on | **inapplicable** — the Plus is single SPI, `d2 = d3 = -1` |

Four board-JSON fields matched and the conclusion was still wrong, because those
fields are shared across a product line. **Four matching fields is not
identification.** The corroboration pass had predicted exactly this — *"the same
board file would match several siblings"* — which is why it was filed as
circumstantial and never written into a pinmap.

Had the "obvious" values from the older non-touch repo been recorded, driving
GPIO38 as an indicator LED would have gated the display rail, and
`analogRead(4) * 2` would have returned a plausible wrong battery voltage rather
than failing. The entry is kept in the profile as `value: WRONG` — a record of a
failed inference, since the inference was reasonable and still wrong.

### `--after no-reset` on an S2: wrong twice, then measured

This section has been wrong in two different directions, and the answer was in
this file the whole time.

**First version:** *"safe on an S3 and fatal on an S2"*, from three observed port
losses on the Flipper module. **Second version:** a retraction, after the
`--after` bug showed that `restore`, `flash` and `erase` silently discarded the
option — so the operations measured were not the operations requested, and the
one that genuinely used `no-reset` had parked successfully.

**Then it was actually tested,** with all three write paths fixed:

| step | operation | port after |
|---|---|---|
| 1 | `backup --after no-reset` | **survived** |
| 2 | `restore --after no-reset` | **survived** |
| 3 | chained `read-flash` on the same port, no BOOT+RESET | **worked** |
| 4 | chained `flash-id` immediately after | failed — *"port is busy or doesn't exist"* |
| 5 | same command retried | **worked** |

Step 4 is not a port loss. Polling every 0.5s after an operation:

```
0.5s  --
1.0s  present
1.5s … 10.0s  present
```

**The port re-enumerates for under a second after every esptool operation, then
returns and stays.** A command issued inside that window fails. It is a race,
not a loss — and `--after no-reset` works fine on a USB-OTG part.

**This was already documented.** Two hundred lines up, in the defects the QT Py
exposed: *"back-to-back esptool calls contended for the USB CDC endpoint."* Same
mechanism, same chip family, found months earlier. When the Flipper module's
port vanished, that finding was not applied — a new mechanism was invented for
an already-explained symptom, and written up as `verified` with a plausible
story about hardware peripherals versus firmware.

**What is true, in the end:**

- On a USB-OTG part every esptool call cycles the CDC endpoint. **Allow ~1s
  between back-to-back commands**, or retry once on "port is busy".
- `--after no-reset` parks an S2 correctly and the port is usable afterwards.
- The two genuine losses tonight were **hard-resets** — caused by the `--after`
  bug — into states with no USB provider at all: once into erased flash, once
  into firmware that presents no USB device. Those needed BOOT+RESET because
  nothing was left to enumerate, not because parking is unsafe.
- An erased USB-OTG part still cannot bring USB up on its own after a reset.
  That claim survives all three versions of this section.

The section is kept in full because the failure is the lesson: **a symptom with
an existing explanation in the same document was given a new one.** The invented
mechanism was independently true — USB-OTG really is firmware-provided — which
is exactly what made it comfortable enough to publish without checking whether
the repo had already answered the question.

### The QT Py S2 moves ports, and its stub read stalls however it is entered

Measured 2026-12-15 on the QT Py ESP32-S2 (`d4f98d66124a`) running an Arduino
sketch with TinyUSB CDC. `backup` was pointed at the firmware's port with no
button pressed, and failed in three separate ways. Two were this repo's bugs and
one is the board.

**Bug 1 — options before the subcommand were dropped.**
`esp32flash.py --port P --after no-reset backup` parsed, ran, and used neither
value. The shared options are declared on a parent parser that every subparser
inherits, and `set_defaults()` on the top-level parser rewrote the defaults on
those shared actions, so the subparser overwrote what the main parser had just
read. This is the `--after` bug a third time, one level further out. Options are
now honoured on either side of the subcommand, and the tests parse both orders.

**Bug 2 — the failure report hid the failure.** The report was the last 1500
characters of esptool's output. esptool 5.x runs its teardown after a failed
command, the teardown fails as well, and its traceback is about 1500 characters
long: the report was reliably one traceback about the wrong error. The same thing
happened one layer down, where a port-not-ready retry returned only the last
attempt, so "the port died under me" was replaced by "no such file". The report
now lists esptool's error lines in order, every retried attempt, each read
attempt and how it was made, and — when the board moved ports — everything the
tool saw and did, with timestamps.

**The board.** esptool's default connect reset, sent to the firmware's port,
makes the sketch reboot into the ROM loader. The firmware port
(`/dev/cu.usbmodem1101`, `239a:8111`) vanishes under esptool and the loader
appears about 0.3s later somewhere else (`/dev/cu.usbmodem01`, `303a:0002`).
What that loader did next (every row was measured on a software-entered loader;
the stall and the return to the firmware were later seen on a hand-entered one
too):

| what was done to the software-entered loader | what it did |
|---|---|
| nothing | stayed (watched 45s) |
| stub session ending `--after no-reset` | stayed (watched 35s) |
| ROM-only session (`--no-stub flash-id`) | back in the firmware within 2s |
| port closed with the stub still running | back in the firmware at 1.5s |
| `read-flash` through the stub | **stalled after block 0x6000**: *"Packet content transfer stopped"*, at 115200 and at 460800 alike |
| port next opened after that stall | back in the firmware |
| `read-flash --no-stub` | **worked three times** (4MB in 1722s at ~2.4 KB/s with a valid app SHA-256; 256KB in 111s and 113s) and was **cut off mid-read twice** (see below) |

The stall is not a speed failure — it does not move with the baud rate — so the
ladder no longer steps down on it. It is not a watchdog either: the RTC watchdog
and both timer-group watchdogs read disabled, and an idle stub answered register
reads for 8s. **The cause is not known.** The same board entered by hand read
4MB through the stub in 33s in September; repeated by hand later this evening,
it stalled three times out of three (below).

**What `backup` does now:**

- If the port vanishes and exactly one new USB serial port appears, it follows
  the board there and says so. Two new ports is a refusal, not a guess.
- Before every session on such a loader it *watches* where the board is (the
  loader must be continuously present for 4s to count as having stayed) and
  re-enters through the firmware port if the board went back.
- A stub stall is **read around**: the flash comes through the stub in pieces
  cut inside each block the stub cannot deliver, and the assembled image is
  checked against the chip's own MD5 of the whole flash (*"So `backup` reads
  around it"*, below). Only if that fails does it fall back to the ROM loader,
  once, with the time it will take stated up front. `--no-stub` goes there
  directly.
- The manifest entry records `"piecewise": {...}`, `"no_stub": true` and
  `"bootloader_entry": "software"` when they apply. A ROM read is ~50x slower
  than a stub read at the same nominal baud, and a piecewise entry's
  `read_seconds` covers every piece, stall and re-entry plus the MD5 check.
- At the end it reports where the board actually is, by looking.

**`restore`, `flash` and `erase` do not follow.** They stop with exit code 6 and
ask for BOOT+RESET. A loader that can leave between sessions has been measured
for reads only, and a write that loses its loader halfway is the accident this
repo exists to prevent.

**Verified on hardware:** both start states, with esptool's default
`--after hard-reset` — from the firmware port and from the already-entered
loader port — completed a 256KB read with no button pressed, and three
independent reads agreed byte for byte outside `nvs`.

**Then it failed, and the new report showed how.** The same 256KB run with
`--after no-reset` from the firmware port, 19:34 the same evening:

```
  0.0s  loader newly entered on /dev/cu.usbmodem01; used as is
  2.7s  flash-id --after no-reset: rc 0
  7.4s  board watched: still in the loader (4s steady)
 11.7s  read-flash (stub): rc 2 after 4s        <- the stall
 13.5s  board watched: back in its firmware on /dev/cu.usbmodem1101
 18.8s  reset request sent; loader appeared on /dev/cu.usbmodem01
125.7s  read-flash --no-stub: rc 2 after 105s   <- "Device not configured"
130.9s  board back in its firmware; re-entered
167.4s  read-flash --no-stub: rc 2 after 34s    <- "Device not configured"
```

The tool did what it is built to do — followed, fell back, re-entered, retried
once, stopped. What failed is the board: **the software-entered loader dropped
off the bus in the middle of a ROM-loader read**, about 100s into the first
attempt and 29s into the second, and came back as the firmware. An earlier run
that evening had failed the same way with only its last line captured.

So the ROM-loader fallback is **not reliable on this board**: three reads
completed and at least two were cut short, with nothing in the commands to tell
them apart. Whether `--after no-reset` has anything to do with it is not known;
it is passed only to esptool's teardown and the reads died long before that.
A flaky cable would look the same. Nothing was written to the chip in any of
it.

Two things this corrects. The comment that explained an earlier failure as *"the
chip hangs on the loader port until the port is next opened"* was a guess: here
the board was back in its firmware two seconds after the stall, with no open in
between. And the report used to end at *"No such file or directory"*, which was
the third retry describing a port that had already gone; the first attempt's
*"Device not configured"* is the line that matters and is now kept.

**What stands, and what no longer does.** Entering the loader by hand (hold
BOOT, tap RESET) and running `backup --port <loader port>` read 4MB through the
stub in 33s in September. That is one run, three months old.

Later the same evening three more runs were started directly on the loader port.
The stub stalled in all three. The ROM reads that followed were cut off after
about 21s and 30s, and once the reset request sent through the firmware port did
not bring the loader back within 15s. **BOOT+RESET was pressed before each of
them** (the operator's word; the tool cannot tell). So hand entry does not avoid
the stall, the stall has nothing to do with how the loader was entered, and this
section's first heading — *"A loader the firmware entered is not the loader you
entered by hand"* — was wrong about the one thing that mattered. It has been
renamed. A hand-entered loader also went back to the firmware after the stall,
exactly as a software-entered one does.

September therefore needs another explanation, and the flash contents are not
it. Checked from the two saved images, no hardware involved: blocks
`0x0000`–`0x8FFF` are byte-identical between them, and the block the stub never
delivers (`0x6000`) frames to the same 4161-byte SLIP packet in both — not a
multiple of the 64-byte USB packet, which rules out the missing-zero-length-
packet stall as well. The same bytes went through the same esptool 5.2.0 stub in
33s then and do not now.

What is left is whatever changed outside the flash at that address: the host
(macOS, pyserial), the cable or port, or what is wired to the board's pins.

Three of those can be closed from records, without touching the board:

- **The wiring did not change.** The board was already on its carrier PCB in
  September (the operator's word).
- **esptool, pyserial and Python did not change.** esptool 5.2.0, pyserial 3.5
  and Python 3.13.1 were all installed on 2026-04-06 and not since.
- **macOS did.** The September read ran on 26.6.2. The machine went to 26.7.1
  on 2026-10-08 and to 27.0.1 on 2026-10-18.

And the manifests in `backups/` say what that upgrade has and has not been
tested against. Since 2026-10-18 there are some sixty stub reads on record, all
clean — and **every one is a USB-Serial/JTAG part** (S3, plus the C6 and P4 just
before). The last USB-OTG stub reads were on 2026-09-04 and -05, three boards,
4MB in 33s each, all on macOS 26.6.2. Tonight's is the first USB-OTG read
attempted on macOS 27.

That makes "the stub's USB-OTG CDC against macOS 27" the leading suspect, and
no more than that: one board, one cable, one evening. USB-Serial/JTAG is a
different USB implementation in the chip, so its clean record says nothing
either way. The cable and port have still not been varied. What would settle
it is cheap: read **another USB-OTG board** (`d4f98d661364` or `3030f9837418`)
on this machine. If it stalls after block `0x6000` too, it is the host and not
this board. **Not determined.**

**Then it was determined, on the second board.** QT Py **A** (`d4f98d661364`,
bare, nothing wired to it) was plugged into the same cable and port. Its stub
read stalled exactly as B's had. So it is not B, and not B's carrier.

A and B share a bootloader — their first `0x9000` bytes are identical — which is
why both died at the same block. And the number that explains it had already
been printed in this file and waved away: block `0x6000` frames to **4161**
bytes. That is not a multiple of 64. It is **65 × 64 + 1**.

**The stub never delivers a frame whose SLIP-encoded length is N×64+1 bytes** —
one whose closing `0xC0` travels alone in a final one-byte USB packet. Eleven
reads on board A, each predicted from a reference image *before* it was run:

| read | frame | mod 64 | predicted | got |
|---|---|---|---|---|
| `0x0000`+`0x6000`, the six blocks before | — | 2, 2, 14, 55, 31, 40 | ok | ok |
| `0x6000`+`0x1000`, the block alone | 4161 | **1** | stall | **stall** |
| `0x7000`+`0x39000`, everything after it | — | never 1 | ok | ok, 228KB in 3s |
| `0x5F01`+`0x1000`, the same bytes shifted | — | 9 | ok | ok |
| `0x2B4F4`+`0x1000`, a different window | — | **1** | stall | **stall** |
| `0x2C4F4`+`0x1000`, its neighbour | — | 34 | ok | ok |
| `0x1ED8`+`0x1000` | 4160 | 0 | — | ok |
| `0x1EAB`+`0x1000` | 4159 | 63 | — | ok |
| `0x26F3`+`0x800`, a 2KB read | 2113 | **1** | stall | **stall** |
| `0x1000`+`0x7F`, a 127-byte read | 129 | **1** | stall | **stall** |
| `0x1000`+`0x800`, a 2KB read | 2050 | 2 | ok | ok |

Eleven for eleven. Only the remainder matters: not the address, not the read
size, not the baud rate. An exact multiple of 64 is fine; one byte over is not.

What this settles:

- **Not the cable or port.** A bad cable does not pick frames by their length
  modulo 64.
- **Not the boards.** Two of them, one bare.
- **Not new data.** A's September image has three such blocks (`0x6000`,
  `0xB2000`, `0x2E2000`) and they read through the stub in 33s then. B's
  current image has four.
- **So the host changed.** esptool 5.2.0 and pyserial 3.5 are the same files as
  in September; macOS went 26.6.2 → 27.0.1. This last step is by elimination —
  nobody has put the same board on a 26.x machine tonight — and whether the
  fault is in macOS's CDC driver or in how the stub ends a transfer is not
  known. USB-Serial/JTAG parts are unaffected: sixty clean reads since the
  upgrade.

It is rare enough to work around: 4 blocks in 1024.

**So `backup` reads around it.** Three parts, each there because of something
measured:

- **The cut.** esptool counts its 4KB blocks from the start of each read, so a
  read that *ends* one byte short of a bad block's end turns it into a
  4095-byte block, and the read after it starts on that last byte and so cuts
  every later block somewhere else. Dropping one byte takes 1 off the frame,
  or 2 if the byte was a `0xC0`/`0xDB`: N×64+1 becomes N×64 or N×64−1 and
  cannot be N×64+1 again. No other cut has that guarantee — at the half, 63
  escapes in the first half make the half block bad too. Nothing is skipped
  and nothing is read twice; a bad block costs one extra esptool session.
- **The plan.** The board's newest verified backup predicts which blocks will
  stall, so a repeat backup never stalls at all. It only predicts. Where it is
  wrong, or there is no earlier image, the read stalls, esptool's last
  progress line says on which block, and the plan is redrawn around what was
  *measured*. Once the stalled block's bytes are in hand its frame length is
  computed and recorded, so every backup re-tests the rule.
- **The check.** Each piece is verified by esptool against the stub's MD5, but
  the pieces come from separate sessions, a stall in between reboots the board,
  and every boot rewrites `nvs`. An image whose pieces straddle a boot can be
  one that never existed on the chip. So `verify-flash` asks the chip for the
  MD5 of the whole flash in one go and only a match is kept; on a mismatch the
  flash is read again, planned from the image just read, which then meets no
  stall and so no boot.

It gives up, and falls back to the ROM loader, after 16 stalls; when two
stalled blocks turn out not to be N×64+1 frames; when a block and the same
block one byte shorter both stall, which the rule does not allow; or after
three passes without a matching MD5. None of those has happened on hardware.

Measured on board A (`d4f98d661364`) on 2026-12-15, each time with nothing
pressed on the board, 4MB:

| Start | Planned from | Stalls | Passes | Read | Wall clock |
|---|---|---|---|---|---|
| firmware port | September image; whole-image read tried first and stalled (9s) | 0 | 1 | 64s | 90s |
| firmware port | the image above; board now known to stall, whole-image read skipped | 0 | 1 | 61s | 77s |
| firmware port | nothing (empty backup folder) | 3 | 2 | 194s | 219s |
| loader port, loader entered by the firmware | nothing (empty backup folder) | 3 | 2 | 207s | 227s |

Against 1722s and 1748s through the ROM loader. Every run cut at the same
three places, `0x6FFF`, `0xB2FFE` and `0x2E2FFD` — the three blocks the
September image predicted — and all six stalls of the two unplanned runs were
on blocks that framed to N×64+1 bytes once read (4161 each, in the run whose
lengths were printed). Both unplanned runs failed their first MD5 check and
passed their second, as the `nvs` reasoning says they must. The first image
kept differs from September's in 680 bytes, all between `0xA036` and
`0xAF38`: inside `nvs`.

Two things went wrong on the way, both worth more than the runs that worked:

- The first unit-test trace of a *stale* plan burned its whole stall budget.
  A clean 4KB block one byte short frames to 4097 = 64×64+1, so the stale
  image "predicted" that the one safe cut was the bad one, and the planner
  believed the prediction over the stall it had just measured. A measurement
  now settles the block and both its one-byte neighbours, whatever any image
  says.
- The first hardware run fell back to the ROM loader anyway. After the
  whole-image stall the loader stayed on the bus for the six seconds it was
  watched, then left the moment the first piece opened its port. That was
  already on record for this board; the new reader treated a lost port as
  final. A piece that loses its port is now read again once the board has
  been found on its other port — the fourth row of the table is that exact
  sequence, repeated on purpose.

Not validated: board B (four bad blocks, on its carrier PCB) has not been read
this way; nor has a loader entered with BOOT+RESET, a flash larger than 4MB,
or any other USB-OTG board. The fallbacks to the ROM loader are covered by
unit tests only.

**And it is the legacy stub, not esptool's host code.** esptool 5.3.0 made a
rewritten flasher stub the default; 5.7.0 ships both and
`ESPTOOL_STUB_VERSION=1` selects the old one. 5.7.0 was installed in a
virtualenv of its own (the workbench still runs 5.2.0) and the reads the frame
rule says must stall were made three ways on board A, same cable, same port,
same evening:

| read | 5.2.0 | 5.7.0, new stub | 5.7.0, legacy stub |
|---|---|---|---|
| `0x1000`+`0x800` (control, frame 2050) | ok | ok | ok |
| `0x6000`+`0x1000` (4161) | **stall** | ok | **stall** |
| `0x1000`+`0x7F` (129) | *(stalled earlier)* | ok | **stall** |
| `0x26F3`+`0x800` (2113) | *(stalled earlier)* | ok | **stall** |
| `0x2B4F4`+`0x1000` | *(stalled earlier)* | ok | **stall** |
| `0x0`+`0x400000`, the whole flash | *(stalls at `0x6000`)* | ok, 89s | **stall** |

Every read the new stub returned matched the reference image; the whole-flash
read differs from it only inside `nvs`. So the same host code stalls with the
old stub and does not with the new one. What "the host changed" now means is
narrower: the legacy stub ends an N×64+1 transfer in a way macOS 26 accepted
and macOS 27 does not. Whether that is a stub bug macOS used to forgive or a
macOS regression is still not known, and no longer needs to be.

Three things this does *not* say. The workbench has not been moved to 5.7.0:
nothing but these reads has been run on it, on one board. The new stub is
slower here — 89s for 4MB including about 10s of connecting, against 33s for
the legacy stub in September and 61s for the piecewise read above. And under
5.7.0 the legacy stub's failure is worded *"No more data to read from the
serial port"* with no progress lines, so `backup`'s stall detection, which
looks for *"Packet content transfer stopped"*, would not recognise it there.

**Then the Mac was moved to 5.7.0** (2026-12-15, `pip install esptool==5.7.0`
over 5.2.0). What that has and has not shown:

- The unit tests pass, which says little: they run against fakes.
- `backup` of board A from its firmware port is one plain read again — no
  stall, no pieces, 88s for the read and 100s wall clock, verified.
- The "this board has stalled before, skip the plain read" shortcut now only
  trusts manifest entries recorded under the *same* esptool version. A stall
  under 5.2.0's stub says nothing about 5.7.0's.
- **The new stub does not leave this board in its loader.** After a session
  that ended with `--after no-reset` the loader port was there at 0.0s, gone at
  1.1s, and the firmware was back at 1.6s. The same 5.7.0 with
  `ESPTOOL_STUB_VERSION=1` kept the loader through three sessions (off the bus
  from 0.3s to 0.5s after each, then back), as 5.2.0 did. So under the new
  stub `--after no-reset` cannot park this board, and `flash`, `restore` and
  `erase` — one session to identify the board, a second to write — cannot
  reach their second session on a loader the firmware entered. On this board
  they need `ESPTOOL_STUB_VERSION=1`.
- **A write, the same night.** Board A took TinyUF2 0.36.0's `bootloader.bin`
  at 0x1000 and `tinyuf2.bin` at 0x2d0000 through `flash` with
  `ESPTOOL_STUB_VERSION=1`: two commands, the loader parked between them. Read
  back afterwards, both regions equal the files byte for byte; the partition
  table, otadata, both app slots and ffat are unchanged, and 195 nvs bytes
  differ. The 2022 Arduino app (IDF v4.4.3) boots under the IDF v6.1
  bootloader: the board was back as `239a:8111` 0.3s after the reset. UF2 mode
  itself (double-tap RESET) was not checked. The reflash also left this board
  one N×64+1 block (0xB2000, in the app) where it had three.
- **`backup` with `ESPTOOL_STUB_VERSION=1` failed outright at first**: the
  stall at 0xB2000 came back in the new wording, went unrecognised, and the
  command exited 1 after 13s without trying pieces. Both the wording and
  5.7.0's progress form (`Reading from 0x<address>`, the read's start plus the
  bytes received; it prints no byte counts) are understood now, and the same
  command completes: 2 pieces, 62s, the chip's MD5 matched. That run was
  planned from the previous image and nothing stalled in it, so locating a
  stall from the address line has only been checked against the failed run's
  log (its last line was 0x000b2000, the block the image predicts), not by a
  run that depended on it.
- **Board B took the same two files** the same way, after a verified backup
  under the legacy stub (5 pieces, 71s, nothing stalled). Read back: both
  regions equal the files, partition table, otadata, both app slots and ffat
  unchanged, and the same 72 nvs keys in the same 5 namespaces (5347 bytes
  moved: page rotation from the boots). Its IDF v5.5.5 app boots under the
  new bootloader. UF2 mode was not checked on either board.
- **The "stalled before" shortcut must also match the stub.** The first
  default-stub backup of board B after that legacy-stub backup took the
  shortcut, read in pieces under a stub that drops the loader after every
  session, never got a matching MD5 in three passes and fell back to the ROM
  read (stopped at 10 minutes). Manifest entries now record `esptool_stub`
  (`ESPTOOL_STUB_VERSION`, or `default`), and only an entry under the same
  esptool *and* the same stub sends a backup straight to pieces. The next
  default-stub backup was one plain read, 92s, verified.
- Seen once and not fixed: `backup --port` given the *loader* port of a board
  that then dropped back to its firmware took the firmware port for the loader
  ("Following it there") and could not connect. Re-running on the port that
  existed worked.
- Still not tested on 5.7.0: `restore`, `erase`, a loader entered with
  BOOT+RESET, and every board except this one. The USB-Serial/JTAG baud
  figures in the hardware table were all measured with the legacy stub.

The lesson is the one this file keeps relearning. The paragraph above computed
4161, saw that it was not a multiple of 64, and concluded the packet length was
irrelevant. Ruling out the hypothesis that was thought of is not the same as
ruling out the variable.

**A fourth by-hand run completed.** BOOT+RESET, `backup --port` on the loader
port: the stub stalled after 6s as before, the loader stayed on its port this
time, and the ROM-loader read that followed ran to the end — 4MB in 1748s,
recorded in the manifest as `full-20261215T020511Z`. It matches the evening's
first image byte for byte outside `nvs`. So the slow read can finish on a
hand-entered loader, and the stub stall is now five for five that day.

Still untried: any read at all on a different cable and port, and `--no-stub`
from the start on a hand-entered loader. Neither matters as much as it did:
the stall no longer leads to the ROM loader.

The refusal of the write commands is covered by unit tests only.

### Not validated

- **The EUI64 MAC path on C5 and H2.** The path itself is validated: the first
  C6 (`e4b0634134d0`, 2026-10-11) printed all three MAC lines (`MAC:
  e4:b0:63:ff:fe:41:34:d0`, `BASE MAC`, `MAC_EXT: ff:fe`) and was keyed on its
  BASE MAC, not on `e4b063fffe41`, the truncated EUI64 the early parser would
  have produced. C5 and H2 print the same three lines through the same code, so
  what is untested is only that those chips do it the same way.

  This bullet said no C6 had been seen for seventeen days after one had. The C6
  commit updated the speed paragraph that the board answered and missed this
  one, the same drift as the bridge-chip note below.
- **Bridge chips other than CH340.** The bridge path itself is validated — the
  CH340 board closed it, and is described above. But `esp32ident.py` also
  claims **CP210x** (`10c4:ea60/ea70/ea71`) and **FTDI**
  (`0403:6001/6010/6015`), and neither has met hardware. They share the code
  path CH340 exercised, so this is a narrower gap than it looks: what is
  untested is the VID/PID table entries, not the logic around them.

  An earlier version of this file listed the whole bridge path here as untested
  while the CH340 section three screens up said it was closed. Two prose claims
  about the same fact, drifting apart because nothing checks prose.

## Is it working?

```bash
./smoke.sh
```

Exit 0 all green · 1 degraded (warnings, core paths fine) · 2 something failed.

It runs five layers, which prove progressively more:

| # | Layer | Proves | Needs a board? |
|---|---|---|---|
| 1 | `tools/doctor.py` | esptool present and which dialect, platform installed, gate wired, `backups/` writable | no |
| 2 | `tools/test_*.py` | pure logic: binary parsers, banner parsing, gate decision, provenance, per-rung timing | no |
| 3 | `validate_profiles.py` | every stored profile satisfies the schema | no |
| 4 | **real ESP-IDF** | `idf-base` builds for `esp32c6`; the gate fires on `idf.py flash` and correctly ignores `--dry-run` | no |
| 5 | real PlatformIO | template compiles; the pre-upload hook actually fires | no |

Layer 4 is the one that matters most and was missing from this table until an
audit caught it: it is the only layer that exercises the **primary** framework
and the gate mechanism most flashing actually goes through.

`doctor.py` is the one to run when something feels off — it cross-checks its own
reading of the esptool dialect against what `Esptool()` concludes, so a silent
disagreement (which would make every flash command use the wrong spelling)
shows up as a failure rather than a mystery.

### First contact — when a board is finally attached

Everything above passes with no hardware. The serial layer does not, so run this
once, in order, the first time you plug something in:

```bash
python3 tools/doctor.py                       # 'board' should turn OK
python3 tools/esp32ident.py --list            # port visible?

ESP32_RECORD_FIXTURE=tests/fixtures/mychip.txt   python3 tools/esp32ident.py --save          # identify AND record real output

python3 tools/test_banner.py                  # fixtures now test conformance
python3 tools/validate_profiles.py            # profile satisfies the schema
python3 tools/esp32flash.py backup            # ~3 min for 8MB at 460800 baud
python3 tools/esp32flash.py verify            # hash matches
./smoke.sh                                    # should go all green
```

The `ESP32_RECORD_FIXTURE` step matters more than it looks. It captures esptool's
real banner text, which converts `test_banner.py` from fixtures *I* wrote into
conformance tests against *your* hardware — and permanently pins the format so a
future esptool upgrade breaks a test instead of breaking a backup.

That is not hypothetical. The banner parser was originally written against
esptool 4.x conventions (`Chip is`, `Crystal is`, one `MAC:` line). esptool 5.2.0
emits `Chip type:`, `Crystal frequency:`, and on C6/C5/H2 **three** MAC lines
where the first is an 8-byte EUI64. The old parser matched none of the first two
and silently truncated the EUI64 into a wrong 6-byte identity — and identity is
the backup key. Caught by reading esptool's source; it would otherwise have
surfaced as a mystery on first contact. First contact came 2026-10-11 with a
C6, and the fixed parser keyed it correctly.

### What is still not covered

Anything that opens a serial port: the esptool subprocess calls themselves,
timeout and retry behaviour, `restore`, and bootloader-entry edge cases. Parsing
of their output is now tested; the I/O around it is not.

## Requirements

esptool (5.x or 4.x — the dialect is detected at runtime), PlatformIO, Python 3.
`pyserial` ships with esptool. Optional: `mklittlefs`/`mkspiffs` (PlatformIO
fetches them on first LittleFS build) or `littlefs-python` for filesystem
extraction.
