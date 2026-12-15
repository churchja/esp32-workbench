# When it does not work

## The board will not connect

Work through these in order; each is more intrusive than the last.

1. **Nothing on `--list`.** Unplugged, or a charge-only USB cable — a
   surprisingly common cause with cables that came with something else. Try a
   different cable before anything else.
2. **Port appears, esptool times out.** Something else holds it. Close any
   serial monitor (`pio device monitor` in another terminal is the usual
   culprit).
3. **Still failing.** Force the bootloader: hold **BOOT**, tap **RESET**,
   release BOOT. The board now waits for a flash operation instead of running
   firmware.
4. **Native-USB boards vanish mid-operation.** Chips with native USB
   re-enumerate on reset, so the port path can change. Re-run `--list`.
5. **Connects then drops under load.** Insufficient supply current — try a
   powered hub or a different port. Boards with displays and radios draw more
   than some hubs deliver.

### The port moved the moment esptool connected

A native-USB board running TinyUSB firmware (seen: QT Py ESP32-S2) reboots into
its ROM loader when esptool sends its connect reset, and the loader comes up on
a **different port**. Measured behaviour, in `README.md` under *"The QT Py S2
moves ports, and its stub read stalls however it is entered"*.

- **Entering the loader by hand does not fix the stall.** Hold BOOT, tap RESET,
  `backup --port <loader port>` read 4MB in 33s in September and stalled three
  times out of three in December, on the same flash contents. Do not tell the
  user it is the quick route, and do not send them for another cable.
- **The cause is known.** On a USB-OTG part under macOS 27 the stub never
  delivers a frame whose SLIP-encoded length is N×64+1 bytes. It depends only
  on the data in each 4KB block (block `0x6000` of the stock QT Py bootloader
  is one), so it stalls at the same place on every board carrying those bytes,
  at every baud rate. Proven with eleven predicted reads; see the README.
  USB-Serial/JTAG parts (S3, C6, P4) are not affected. It is specific to
  esptool's **legacy** stub: esptool 5.7.0's default stub read all of the same
  frames on the same board, and 5.7.0 forced back to the legacy stub
  (`ESPTOOL_STUB_VERSION=1`) stalled again.
- **This Mac runs esptool 5.7.0 since 2026-12-15**, and only the QT Py S2 has
  been run on it. Under its new stub that board is back in its firmware about
  a second after every session, `--after no-reset` included, so `flash`,
  `restore` and `erase` never reach their write session. For those, on that
  board, prefix the command with `ESPTOOL_STUB_VERSION=1` (the legacy stub
  keeps the loader up; measured, and a two-file `flash` was done that way).
  `backup` works with or without the variable: with it, the legacy stub
  stalls ("No more data to read from the serial port" in 5.7.0's words) and
  the read goes round the stall in pieces. Every other board is unvalidated
  on 5.7.0:
  if a baud ladder or a parked loader behaves differently from its profile,
  suspect the stub before the board.
- Untried: a hand-entered loader read with `backup --no-stub --port <loader
  port>`. Offer it as an experiment, not as a fix.
- `esp32flash.py backup` on the firmware port follows the board by itself and
  prints that it did, and **reads around the stall by itself**: expect
  *"esptool's flasher stub stalled mid-read"*, then `piece 1 … piece N`, then
  *"the chip's MD5 of the whole flash matches the image"*. Measured on a QT Py
  S2, 4MB, nothing pressed: about **80 seconds** once the board has one
  verified backup to plan from, about **4 minutes** for its first (it finds
  each bad block by stalling on it, then reads the flash a second time so the
  MD5 can match). A stall line or an MD5 mismatch in that output is the
  procedure working, not a fault. Do not interrupt it and do not swap cables.
- Only if reading around fails does it fall back to the ROM loader, and says
  so: about 2.4 KB/s, **29 minutes for 4MB**. That read is **best effort**: of
  those measured, five completed and at least four were cut off when the board
  left its loader (*"Device not configured"*), cause unknown. If it fails, do
  not loop on it; read the trail it prints and change something physical.
- `backup --no-stub` goes straight to the ROM loader. There is no longer a
  routine reason to use it.
- `restore`, `flash` and `erase` **refuse** such a board with exit code 6.
  That is deliberate. Enter the loader by hand and pass `--port`.
- A failed run prints what it saw at each step. Read that list before
  theorising — the last esptool error alone is usually "No such file", which
  only says the port had already gone.
- Options go on either side of the subcommand:
  `esp32flash.py --after no-reset backup` and
  `esp32flash.py backup --after no-reset` are the same command.

## Vision debugging — use this, it is the highest-leverage tool here

When the board runs but looks wrong, **ask the user to photograph the screen
and paste the image in.** You have no eyes on the panel and cannot infer from
source what a display is physically doing. Visual faults have distinct
signatures that are obvious in a photo and near-impossible to deduce otherwise:

| What the photo shows | Almost always means |
|---|---|
| Image shifted by a fixed pixel count | Row/column offset wrong for this panel variant — same controller, different glass origin |
| Previous image visible underneath | Framebuffer not cleared, or e-paper needing a full refresh rather than partial |
| Colours inverted or swapped | RGB/BGR order, or an inversion flag the panel needs and the driver defaults off |
| Mirrored horizontally or vertically | Rotation/mirror bits in the MADCTL register |
| Right edge wrapping to the left | Stride/width mismatch — driver configured for a wider panel |
| Ghosting or streaking on e-paper | Insufficient refresh passes, or wrong waveform LUT |
| Text rotated 90° | Rotation set for a different physical orientation than the user is holding |

Ask for the photo early. It is faster than reading the driver, and it is
evidence rather than inference.

## Build failures

- **App too large** — change the partition scheme before cutting features (see
  `flashing.md`).
- **Library compiles but crashes at boot** — usually a pin conflict with a
  strapping pin or PSRAM line. Check the profile's pin map and its provenance;
  an `unverified` pin is the first suspect.
- **PSRAM not detected** — must be enabled explicitly
  (`board_build.arduino.memory_type`, or `-DBOARD_HAS_PSRAM`) *and* be present
  per the probed eFuse features. If probing did not report PSRAM, the board
  does not have it, whatever the listing said.

## Runtime failures

- **Boot loop with a backtrace** — read the monitor. The backtrace names the
  fault; do not guess without it.
- **Brownout detector triggered** — power, not code. Same causes as the
  connection drop above.
- **Board boots to the wrong firmware after flashing** — an OTA data partition
  is pointing at a different app slot. Check the partition table.

## When a fix does not work

Return to observation rather than trying a variant of the same fix. Re-read the
boot log, re-take the photo, re-probe. One hypothesis per attempt; a failed fix
means the diagnosis was wrong, not that the implementation was close.
