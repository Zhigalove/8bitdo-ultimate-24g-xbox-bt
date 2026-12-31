# 8BitDo Ultimate 2.4G — Xbox One S Bluetooth (XInput) Firmware Patch

An open-source firmware patcher and macOS HID flasher for the **8BitDo Ultimate 2.4G Wireless Controller** (hardware `81HA_G`, USB PID `0x3012`, Zhuhai JieLi `AC695x` / `BR23` `pi32v2`, based on stock firmware **v2.04**).

## What It Does

By default, the Ultimate 2.4G only exposes XInput over USB / 2.4G dongle (`X` switch) and uses a limited DInput / Switch profile over Bluetooth (`D` switch).

This patch transforms the controller into:

| Rear Switch | Transport | Behavior |
|---|---|---|
| **X** | 2.4G Dongle / USB | **Unchanged** — stock XInput |
| **D** | Bluetooth (Classic BT BR/EDR) | **Xbox Wireless Controller (`045E:02E0` default, or `--profile 02fd`)** |

### Bluetooth (`D` mode) features
- **Cross-platform native support:**
  - **Windows 10 / 11:** native XInput over Bluetooth via built-in `xinputhid.sys` (no third-party drivers needed)
  - **macOS / iOS / iPadOS:** native `GameController.framework` (`Xbox One`, battery, haptics)
  - **Android 9+ / Linux (`xpadneo` / `hid-microsoft`) / Steam:** native Xbox Wireless Controller layout
  - **Two selectable profiles (`--profile 02e0` default / `02fd` optional):**
    - `02e0` (default): compact 10-button layout (identical to Xbox One S Windows mode and 8BitDo Pro 2) — best compatibility across Windows, macOS, Steam, and older Unity/SDL2 games
    - `02fd`: Xbox One S FW 4.8+ sparse 15-button layout + Consumer AC Back/Home
- **Full 10-bit analog triggers (`LT` / `RT`):** `0..1023` smooth travel
- **Calibrated 16-bit sticks:** preserves 8BitDo's native hardware drift correction and calibration (raw rest `511/512` maps to exact `0x8000` center with zero added deadzone; full `0x0000..0xFFFF` range)
- **Xbox / Home button:** dedicated `Report 0x02` sent on its own L2CAP tick, with state cleanly reset on disconnect
- **Dual rumble motors:** mapped from Xbox `Output Report 0x03` to the controller's left (strong) and right (weak) motors
- **Native battery indicator:** `Report 0x04` (`0x88..0x8B`), sent ~2 seconds after Bluetooth connect (once host drivers finish initializing) and thereafter strictly on charge-level change (zero skipped gameplay frames)
- **Configurable BT polling rate & HCI sniff interval (`--bt-rate 67|120|150|200|300`, default `300`; `--bt-sniff 8|10|12|16|24`, default `10`):** lowers the `Hid_EnableSniff` interval from stock `24` slots (15.0 ms / 66.7 Hz) to `10` slots (6.25 ms) and raises the `Timer0` BT tick divider from stock `9` to `2` (3.33 ms, gated by `hci_can_send_acl_packet_now()`). Verified on Windows 11 (`MediaTek RZ616`) at **~92.8 Hz** (11.2 ms median, 11.5 ms p99, 0 disconnects — on par with 8BitDo Pro 2 BT XInput), and automatically scales up to 133–160 Hz on BT adapters that grant 6.25–7.5 ms sniff windows (macOS `bluetoothd` enforces 15 ms for game controllers regardless).
- **8BitDo Ultimate Software compatible:** USB `2DC8:3012` protocol, profiles, back paddles (`P1`/`P2`), macros, and curves remain fully intact (applied before the BT packer).
  - **Note on 2.4G dongles:** Unplug any 8BitDo 2.4G USB receivers (`2DC8:3106` / `3013`) while configuring the controller over USB, otherwise 8BitDo Ultimate Software prioritizes `PID 0x3013` over wired `PID 0x3012` and gets stuck in a D-mode switching loop.
  - **Note on D-mode profiles:** Over USB in `D` mode, Ultimate Software opens the Android profile view (where the Vibration tab is hidden in the UI), while the firmware still runs rumble at full 100% power by default and applies all button/paddle/stick/trigger settings from the `D` profile slots.
  - **Do not run firmware updates from 8BitDo Ultimate Software**, or it will overwrite the custom firmware with stock.

## Supported Hardware

- **Controller:** 8BitDo Ultimate 2.4G Wireless Controller (`81HA_G`, USB VID `0x2DC8`, PID `0x3012`, bootloader PID `0x3208`)
- **Base stock firmware:** **v2.04** (`SHA-256: b0a5275281862d49084d779115d6319bfff597c58359a7382c8e1575761655d3`)
- **Not compatible** with Ultimate Bluetooth (Switch/Hall-only model), Ultimate 2C, Ultimate C, or wired-only variants.

## Legal & Safety Notice

> **Unofficial project:** Not affiliated with, endorsed by, or supported by 8BitDo or Zhuhai JieLi.
>
> **No proprietary binaries included:** This repository contains only original open-source tooling (MIT license). You must supply your own official stock `v2.04` firmware image (or use `--download` to fetch it directly from 8BitDo's public update server).
>
> **Flash at your own risk:** Flashing custom firmware always carries risk. The bootloader (`uboot.boot`, `0x0000..0x3fff`) and root JLFS directory are **never modified** and are hardware-protected by the `2DC8:3208` bootloader, which keeps hardware recovery (`L1 + R1` on USB plug-in) available.

## Quick Start (Build & Flash on macOS)

### 1. Prerequisites
- Python 3.10+
- Xcode Command Line Tools (`clang`, `swiftc`) for macOS flasher & diagnostics
- [`jvitkauskas/pi32v2-isa`](https://github.com/jvitkauskas/pi32v2-isa) (MIT-0 `pi32v2` assembler/disassembler)

```bash
git clone https://github.com/Zhigalove/8bitdo-ultimate-24g-xbox-bt.git
cd 8bitdo-ultimate-24g-xbox-bt
git clone https://github.com/jvitkauskas/pi32v2-isa.git
make all
```

### 2. Build the Patched Firmware

Fetch the official stock `v2.04` image (SHA-256 verified) and generate the patched `.dat` locally:

```bash
python3 build_xbox_bt.py --download \
  --input ultimate_24g_v2.04.dat \
  --output ultimate_24g_v2.04_xbox_bt.dat
```

(Pass `--disasm` to inspect every assembled `pi32v2` instruction.)

### 3. Enter Hardware Bootloader (`2DC8:3208`)
1. Disconnect USB.
2. Power off the controller completely by holding **Home** for 8–10 seconds.
3. Hold **L1 (LB) + R1 (RB)** together.
4. While holding them, plug the USB-C cable into your Mac.
5. Verify the bootloader is detected:

```bash
./flash_8bitdo_jl --probe
```

### 4. Flash Custom Firmware

```bash
./flash_8bitdo_jl --flash ultimate_24g_v2.04_xbox_bt.dat
```

The flasher automatically:
1. Erases the application partition `[0x4000..0x57000)` (never touching `0x0000..0x3fff`)
2. Writes the patched image in 46-byte HID chunks
3. Commits the buffered 4 KB head (`0xC2`)
4. Verifies Modbus CRC-16 across all `1328/1328` 256-byte blocks (`0xC3`)
5. Reboots the controller into the new firmware (`0x07`)

### 5. Pair Over Bluetooth
1. Unplug USB.
2. On your host OS, **Forget / Remove** any previous `8BitDo Ultimate wireless` Bluetooth entry to clear cached SDP descriptors.
3. Slide the rear switch to **D**, press **Home**, then hold **Star** for 3 seconds to enter pairing mode.
4. Pair with **`Xbox Wireless Controller`**.

### 6. Optional Diagnostics (macOS)
```bash
./gamepad_diag
```
Tests `GameController.framework` + raw IOKit HID reports (sticks, analog triggers, buttons, battery).

## Reverting to Stock Firmware

Put the controller back into bootloader mode (`Home` hold 8–10s -> hold `L1 + R1` -> plug USB) and flash the stock `v2.04` image:

```bash
./flash_8bitdo_jl --flash ultimate_24g_v2.04.dat
```

## Technical Overview

- **SoC:** Zhuhai JieLi `AC695x` (`BR22/BR23`, `pi32v2` ISA), 512 KB SPI flash (`0x80000`), JLFS container.
- **Encryption:** Root directory (`0x0020..0x009f`) uses JieLi `ENC` (`0xFFFF`); application area (`0x4000+`) uses JieLi `SFC` (32-byte blocks, key `0x2F1B`).
- **Flash layout:** All new data (561-byte Xbox `045E:02E0` / 589-byte `045E:02FD` BT HID SDP record + HID Report Descriptor, `xbox_bt_send_report`, and `xbox_bt_rumble_hook`) fits inside the unused `0xFF` tail `0x52ab8..0x53000` (XIP `0x01e52ab8..0x01e53000`) within the original `0x57000` payload — no partition shifts, `cfg_tool.bin`, `tone`, `VM`, `BTIF`, and `USERIF` stay untouched.
- **Hooks:**
  - `app[0x18e4c]`: BT device name -> `"Xbox Wireless Controller"`
  - `app[0x47e10]`: BT PnP SDP -> `VID 0x045E`, `PID 0x02E0` (default) or `0x02FD`, `ver 0x0903`
  - `app[0x0b284]`: BT HID SDP pointer -> `0x01e52ab8`
  - `app[0x0a678..0x0a67c]`: `Hid_EnableSniff` max/min sniff interval -> `10` slots (`6.25 ms`, configurable via `--bt-sniff`)
  - `RAM 0x02000d14` (`app[0x44888]`): `Timer0` BT tick divider -> `2` (`300 Hz` tick, configurable via `--bt-rate`)
  - `RAM 0x02001658` (`app[0x451cc]`): hooks the BT report packer after `0x0d8b4` (profile/calibration pipeline) -> `xbox_bt_send_report` (`0x01e52d10`), strictly one `hid_l2cap_send()` per tick
  - `app[0x08b02]`: hooks incoming BT HID `0xA2` output handler -> `xbox_bt_rumble_hook` (`0x01e52ec0`), maps Xbox rumble `Report 0x03` to `b[0x8050+12/13]`

## Credits

- [`jvitkauskas/pi32v2-isa`](https://github.com/jvitkauskas/pi32v2-isa) — open `pi32v2` ISA table and Python assembler/disassembler
- [`atar-axis/xpadneo`](https://github.com/atar-axis/xpadneo) — Xbox One S `045E:02FD` HID descriptor and battery bitmask reference
- [`kagaimiq/jl-misctools`](https://github.com/kagaimiq/jl-misctools) — JieLi JLFS / SFC / CRC16 documentation

## License

MIT — see [LICENSE](LICENSE).
