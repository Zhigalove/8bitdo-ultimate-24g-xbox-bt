#!/usr/bin/env python3
"""
Build custom Xbox One S Classic BT (XInput) firmware for
8BitDo Ultimate 2.4G Wireless Controller (model 81HA_G, PID 0x3012, stock v2.04).

Profiles:
- 02e0 (default, recommended): Xbox One S Classic BT (045E:02E0, 306-byte descriptor,
  same compact 10-button layout used by 8BitDo Pro 2 / SN30 Pro+). Works natively with
  Windows 10/11 XInput, macOS/iOS GameController, Steam, Android, Linux xpadneo, AND
  older Unity/SDL2 games (such as Moonlighter on macOS) that read raw HID buttons 1..10.
- 02fd (optional): Xbox One S FW 4.8+ (045E:02FD, 334-byte descriptor, sparse 15-button
  layout + Consumer AC Back/Home).

Features:
- Mode X (2.4G dongle / USB XInput): completely untouched.
- Mode D (Bluetooth): full 16-bit calibrated sticks (exact 0x8000 center for raw 511/512,
  full 0x0000..0xFFFF travel, zero added deadzone), 10-bit analog triggers (LT/RT),
  Xbox/Home button (Report 0x02), dual rumble motors (Output Report 0x03), native battery
  status (Report 0x04, sent strictly on connect and on charge-level change — zero skipped
  gameplay frames), configurable BT polling rate (67 / 120 / 150 / 200 / 300 Hz) and
  Bluetooth HCI sniff interval (8 / 10 / 12 / 16 / 24 slots).
- USB 2DC8:3012 protocol and 8BitDo Ultimate Software profiles (back paddles P1/P2,
  macros, curves) remain intact.
- Bootloader (uboot.boot, 0x0000..0x3fff) and root JLFS directory are never modified.

Legal notice:
No proprietary 8BitDo or Zhuhai JieLi binaries are included in this repository.
Provide your own official v2.04 firmware file or pass --download to fetch it directly
from 8BitDo's public update server.
"""
import argparse
import hashlib
import json
import struct
import sys
import urllib.request
from pathlib import Path

EXPECTED_STOCK_SHA256 = 'b0a5275281862d49084d779115d6319bfff597c58359a7382c8e1575761655d3'
STOCK_API_URL = 'http://dl.8bitdo.com:8080/firmware/select'
STOCK_DL_BASE = 'http://dl.8bitdo.com:8080'

XIP_BASE = 0x01E00000
APP_OFF = 0xC0
APP_SZ = 0x49EF8
APP_AREA_SZ = 0x4A348
SFC_KEY = 0x2F1B

# Erased 0xFF tail inside existing v2.04 payload (0x57000) — no size or partition changes
TAIL_DEC_OFF = 0x52AB8
TAIL_END = 0x53000

SDP_DEC_OFF = TAIL_DEC_OFF          # XIP 0x01e52ab8 (561B for 02e0 / 589B for 02fd)
SEND_FN_OFF = 0x52D10               # XIP 0x01e52d10
RUMBLE_FN_OFF = 0x52EC0             # XIP 0x01e52ec0

# Verified addresses in stock 81HA_G v2.04 app.bin (XIP = 0x01e000c0 + app_off)
ADDR_HID_GET_CID   = 0x01E000C0 + 0x08CBC
ADDR_HID_SEND      = 0x01E000C0 + 0x08CDC
ADDR_BAT_PERCENT   = 0x01E000C0 + 0x0E5F0
ADDR_ORIG_021E0    = 0x01E000C0 + 0x021E0
ADDR_GLOBAL_8050   = 0x00008050
ADDR_STATE_RAM     = 0x00001680     # +0 prev_guide, +1 prev_bat(0xFF), +2 bat_cnt
ADDR_RAM_ISR_EXIT  = 0x02000D20


# ---------------------------------------------------------------------------
# JieLi CRC16 & SFC cipher (AC695x / BR23)
# ---------------------------------------------------------------------------
def jl_crc16(data: bytes, init: int = 0) -> int:
    crc = init
    for b in data:
        crc ^= (b << 8)
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if (crc & 0x8000) else (crc << 1) & 0xFFFF
    return crc


def jl_lfsr(data: bytes, key: int) -> bytes:
    out = bytearray(len(data))
    for i, b in enumerate(data):
        out[i] = b ^ (key & 0xFF)
        key = ((key << 1) ^ (0x1021 if key & 0x8000 else 0)) & 0xFFFF
    return bytes(out)


def jl_sfc_crypt(buf: bytes, start_flash_off: int = 0x4000, key: int = SFC_KEY) -> bytes:
    out = bytearray(len(buf))
    for off in range(0, len(buf), 32):
        blk = buf[off:off + 32]
        bkey = key ^ (((start_flash_off + off) - 0x4000) >> 2)
        out[off:off + len(blk)] = jl_lfsr(blk, bkey)
    return bytes(out)


# ---------------------------------------------------------------------------
# Official Xbox One S Classic BT HID Report Descriptors
# ---------------------------------------------------------------------------
# 045E:02E0 (306 bytes) — compact 10-button layout (same as Xbox One S Windows mode & 8BitDo Pro 2)
XBOX_02E0_DESC = bytes.fromhex(
    '05010905a10185010901a10009300931150027ff'
    'ff0000950275108102c00901a100093309341500'
    '27ffff0000950275108102c005010932150026ff'
    '039501750a810215002500750695018103050109'
    '35150026ff039501750a81021500250075069501'
    '810305010939150125083500463b016614007504'
    '9501814275049501150025003500450065008103'
    '05091901290a150025017501950a810215002500'
    '750695018103050109808502a100098515002501'
    '95017501810215002500750795018103c0050f09'
    '218503a102099715002501750495019102150025'
    '0075049501910309701500256475089504910209'
    '50660110550e150026ff0075089501910209a715'
    '0026ff0075089501910265005500097c150026ff'
    '00750895019102c0850405060920150026ff0075'
    '0895018102c0'
)
assert len(XBOX_02E0_DESC) == 306

# 045E:02FD (334 bytes) — Xbox One S FW 4.8+ sparse 15-button layout
XBOX_02FD_DESC = bytes.fromhex(
    '05010905a10185010901a10009300931150027ff'
    'ff0000950275108102c00901a100093209351500'
    '27ffff0000950275108102c0050209c5150026ff'
    '039501750a810215002500750695018103050209'
    'c4150026ff039501750a81021500250075069501'
    '810305010939150125083500463b016614007504'
    '9501814275049501150025003500450065008103'
    '05091901290f150025017501950f810215002500'
    '750195018103050c0a2402150025019501750181'
    '0215002500750795018103050c09018502a10105'
    '0c0a230215002501950175018102150025007507'
    '95018103c0050f09218503a10209971500250175'
    '0495019102150025007504950191030970150025'
    '647508950491020950660110550e150026ff0075'
    '089501910209a7150026ff007508950191026500'
    '5500097c150026ff00750895019102c005060920'
    '8504150026ff00750895018102c0'
)
assert len(XBOX_02FD_DESC) == 334


def verify_hid_desc(desc: bytes) -> None:
    i = 0
    depth = 0
    while i < len(desc):
        b = desc[i]
        if b == 0xFE:
            i += 3 + desc[i + 1]
            continue
        sz = (b & 3)
        if sz == 3:
            sz = 4
        tag = b >> 2
        if tag == 0x28:
            depth += 1
        elif tag == 0x30:
            depth -= 1
            assert depth >= 0, f'HID End Collection underflow at {i}'
        i += 1 + sz
    assert i == len(desc) and depth == 0, f'HID desc malformed: i={i}/{len(desc)} depth={depth}'


# ---------------------------------------------------------------------------
# SDP Data Element builders + recursive validator
# ---------------------------------------------------------------------------
def sdp_seq(body: bytes) -> bytes:
    if len(body) <= 0xFF:
        return bytes([0x35, len(body)]) + body
    return bytes([0x36]) + struct.pack('>H', len(body)) + body


def sdp_str(s: str) -> bytes:
    b = s.encode('ascii')
    if len(b) <= 0xFF:
        return bytes([0x25, len(b)]) + b
    return bytes([0x26]) + struct.pack('>H', len(b)) + b


def sdp_u8(v: int) -> bytes:
    return bytes([0x08, v & 0xFF])


def sdp_u16(v: int) -> bytes:
    return bytes([0x09]) + struct.pack('>H', v)


def sdp_u32(v: int) -> bytes:
    return bytes([0x0A]) + struct.pack('>I', v)


def sdp_uuid16(v: int) -> bytes:
    return bytes([0x19]) + struct.pack('>H', v)


def sdp_bool(v: bool) -> bytes:
    return bytes([0x28, 1 if v else 0])


def sdp_attr(aid: int, val: bytes) -> bytes:
    return sdp_u16(aid) + val


def build_xbox_hid_sdp(desc: bytes) -> bytes:
    attrs = b''.join([
        sdp_attr(0x0000, sdp_u32(0x00020000)),
        sdp_attr(0x0001, sdp_seq(sdp_uuid16(0x1124))),
        sdp_attr(0x0004, sdp_seq(
            sdp_seq(sdp_uuid16(0x0100) + sdp_u16(0x0011)) +
            sdp_seq(sdp_uuid16(0x0011))
        )),
        sdp_attr(0x0005, sdp_seq(sdp_uuid16(0x1002))),
        sdp_attr(0x0006, sdp_seq(
            sdp_u16(0x656E) + sdp_u16(0x006A) + sdp_u16(0x0100)
        )),
        sdp_attr(0x0009, sdp_seq(
            sdp_seq(sdp_uuid16(0x1124) + sdp_u16(0x0100))
        )),
        sdp_attr(0x000D, sdp_seq(
            sdp_seq(
                sdp_seq(sdp_uuid16(0x0100) + sdp_u16(0x0013)) +
                sdp_seq(sdp_uuid16(0x0011))
            )
        )),
        sdp_attr(0x0100, sdp_str('Xbox Wireless Controller')),
        sdp_attr(0x0101, sdp_str('Gamepad')),
        sdp_attr(0x0102, sdp_str('Microsoft Corporation')),
        sdp_attr(0x0200, sdp_u16(0x0903)),
        sdp_attr(0x0201, sdp_u16(0x0111)),
        sdp_attr(0x0202, sdp_u8(0x08)),
        sdp_attr(0x0203, sdp_u8(0x21)),
        sdp_attr(0x0204, sdp_bool(True)),
        sdp_attr(0x0205, sdp_bool(True)),
        sdp_attr(0x0206, sdp_seq(
            sdp_seq(sdp_u8(0x22) + bytes([0x26]) + struct.pack('>H', len(desc)) + desc)
        )),
        sdp_attr(0x0207, sdp_seq(
            sdp_seq(sdp_u16(0x0409) + sdp_u16(0x0100))
        )),
        sdp_attr(0x0208, sdp_bool(False)),
        sdp_attr(0x0209, sdp_bool(True)),
        sdp_attr(0x020A, sdp_bool(True)),
        sdp_attr(0x020B, sdp_u16(0x0100)),
        sdp_attr(0x020C, sdp_u16(0x0C80)),
        sdp_attr(0x020D, sdp_bool(False)),
        sdp_attr(0x020E, sdp_bool(True)),
    ])
    return sdp_seq(attrs)


def verify_sdp(data: bytes, off: int = 0) -> int:
    hdr = data[off]
    typ = hdr >> 3
    sz_idx = hdr & 7
    p = off + 1
    if typ == 0:
        assert sz_idx == 0
        return p
    if sz_idx <= 4:
        end = p + (1 << sz_idx)
        assert end <= len(data)
        return end
    if sz_idx == 5:
        ln = data[p]
        p += 1
    elif sz_idx == 6:
        ln = struct.unpack_from('>H', data, p)[0]
        p += 2
    elif sz_idx == 7:
        ln = struct.unpack_from('>I', data, p)[0]
        p += 4
    end = p + ln
    assert end <= len(data), f'SDP overflow at {off}: {end} > {len(data)}'
    if typ in (6, 7):
        q = p
        while q < end:
            q = verify_sdp(data, q)
        assert q == end, f'SDP seq mismatch at {off}: {q} != {end}'
    return end


# ---------------------------------------------------------------------------
# Verified pi32v2 assembler wrapper (uses jvitkauskas/pi32v2-isa)
# ---------------------------------------------------------------------------
def encode_raw_val(field, v):
    if field.kind == 'bit':
        assert v > 0 and (v & (v - 1)) == 0, f'Not a single bit: {hex(v)}'
        return v.bit_length() - 1
    if field.kind == 'modimm':
        raise ValueError(f'Use modimm helper for {v:#x}')
    raw = (v - field.add) // field.scale
    assert raw * field.scale + field.add == v
    return raw


def modimm_encode(v: int) -> int:
    if 0 <= v <= 0xFF:
        return v
    if v == 0x100:
        return 0x0F80
    if v == 0x200:
        return 0x0F00
    raise ValueError(f'Unsupported modimm value: {v:#x}')


class Asm:
    def __init__(self, pi32v2isa, tbl, base: int):
        self.pi32v2isa = pi32v2isa
        self.tbl = tbl
        self.by_id = {i.id: i for i in tbl.insns}
        self.base = base
        self.items = []
        self.labels = {}

    def _raw_vals(self, insn, vals):
        out = {}
        for k, v in vals.items():
            f = insn.fields[k]
            if f.kind in ('gpr', 'gpr_lo', 'rlist4', 'rlist'):
                out[k] = v
            elif f.kind == 'simm':
                bits = sum(w.count(ch) for w in insn.words for ch in set(f.letters))
                raw = (v - f.add) // f.scale
                assert raw * f.scale + f.add == v, f'{insn.id}.{k}: {v} not mult of {f.scale}'
                lo = -(1 << (bits - 1))
                hi = (1 << (bits - 1)) - 1
                assert lo <= raw <= hi, f'{insn.id}.{k}: raw {raw} out of [{lo}, {hi}] ({bits}b)'
                out[k] = raw & ((1 << bits) - 1)
            elif f.kind == 'uimm':
                bits = sum(w.count(ch) for w in insn.words for ch in set(f.letters))
                raw = (v - f.add) // f.scale
                assert raw * f.scale + f.add == v, f'{insn.id}.{k}: {v} not mult of {f.scale}'
                assert 0 <= raw < (1 << bits), f'{insn.id}.{k}: raw {raw} out of u{bits}'
                out[k] = raw
            elif f.kind == 'bit':
                out[k] = encode_raw_val(f, v)
            elif f.kind == 'modimm':
                out[k] = modimm_encode(v)
            else:
                out[k] = v
        return out

    def label(self, name: str):
        self.items.append(('label', name))

    def raw(self, data: bytes):
        self.items.append(('raw', data))

    def op(self, iid: str, **vals):
        self.items.append(('op', (iid, self.by_id[iid], vals)))

    def rel(self, iid: str, field: str, target, **vals):
        self.items.append(('rel', (iid, self.by_id[iid], field, target, vals)))

    def assemble(self) -> bytes:
        pc = self.base
        for kind, payload in self.items:
            if kind == 'label':
                self.labels[payload] = pc
            elif kind == 'raw':
                pc += len(payload)
            else:
                pc += payload[1].nbits // 8

        out = bytearray()
        pc = self.base
        for kind, payload in self.items:
            if kind == 'label':
                continue
            if kind == 'raw':
                out.extend(payload)
                pc += len(payload)
            elif kind == 'op':
                iid, insn, vals = payload
                b = self.pi32v2isa.encode(insn, self._raw_vals(insn, vals))
                assert len(b) == insn.nbits // 8
                dec = self.pi32v2isa.decode(self.tbl, b, 0)
                assert dec is not None and dec[0].id == iid, f'Round-trip mismatch {iid} -> {dec}'
                out.extend(b)
                pc += len(b)
            elif kind == 'rel':
                iid, insn, field, target, vals = payload
                taddr = self.labels[target] if isinstance(target, str) else target
                width = insn.nbits // 8
                v = dict(vals)
                v[field] = taddr - (pc + width)
                b = self.pi32v2isa.encode(insn, self._raw_vals(insn, v))
                assert len(b) == width
                dec = self.pi32v2isa.decode(self.tbl, b, 0)
                assert dec is not None and dec[0].id == iid, f'Round-trip rel mismatch {iid} -> {dec}'
                out.extend(b)
                pc += width
        return bytes(out)

    def disasm(self, code: bytes) -> str:
        out = []
        off = 0
        while off < len(code):
            res = self.pi32v2isa.decode(self.tbl, code, off)
            if res is None:
                out.append(f'  {self.base + off:08x}: {code[off:off+2].hex():12s} <DATA/UNK>')
                off += 2
                continue
            insn, vals, sz = res
            s = self.pi32v2isa.format(insn, vals)
            note = ''
            for fn in ('n', 'm'):
                if fn in insn.fields and insn.fields[fn].kind == 'simm' and ('goto' in s or 'call' in s):
                    f = insn.fields[fn]
                    bits = sum(w.count(ch) for w in insn.words for ch in set(f.letters))
                    raw = vals[fn]
                    if raw & (1 << (bits - 1)):
                        raw -= (1 << bits)
                    disp = raw * f.scale + f.add
                    note = f' ; -> {self.base + off + sz + disp:#010x}'
                    break
            out.append(f'  {self.base + off:08x}: {code[off:off+sz].hex():12s} {s}{note}')
            off += sz
        return '\n'.join(out)


def assemble_patches(pi32v2isa, tbl, profile: str):
    by_id = {i.id: i for i in tbl.insns}
    pop_id = 'pop.pc_rl'
    sp_add_r = 'add.r_sp_i'
    ld_bu_idx = 'ld.bu.idx'
    or_ri = 'or.modimm.rri'
    and_ri = 'and.modimm.rri'
    mul_rri = 'mul.modimm.rri'
    cmp_blt_ri = 'blt.ri'
    cmp_bne_ri = 'bne.ri'
    cmp_beq_rr = 'beq.rr'
    add_i_self = 'add.rri'

    # ---------- 1. xbox_bt_send_report @ SEND_FN_OFF (0x01e52d10) ----------
    # Strictly ONE hid_l2cap_send() per tick:
    # - Disconnected (cid==0): resets prev_guide=0 and prev_bat=0xFF for clean reconnect.
    # - Priority 1: Report 0x02 (3B: A1 02 guide) on Xbox/Home edge change.
    # - Priority 2: Report 0x04 (3B: A1 04 0x88..0x8B) ONLY on connect (prev_bat==0xFF)
    #   or when sampled battery level actually changes (0 skipped gameplay frames otherwise).
    # - Priority 3: Report 0x01 (17B exact for 02e0; 18B exact for 02fd).
    a = Asm(pi32v2isa, tbl, XIP_BASE + SEND_FN_OFF)
    a.op('push.rets_rl', l=7)
    a.op('add.sp_i', n=-24)

    a.op('li.u32', r=4, n=ADDR_GLOBAL_8050 + 1280)
    a.op('ld.w', d=5, b=4, n=0)                 # r5 = raw_btn
    a.op('li.u8', r=0, n=2)
    a.rel('call.l', 'n', ADDR_HID_GET_CID)
    a.op('mov.rr', x=6, y=0)                    # r6 = interrupt_cid (PSM 0x13)
    a.op('li.u32', r=7, n=ADDR_STATE_RAM)       # r7 = 0x1680 (+0 prev_guide, +1 prev_bat, +2 bat_cnt)

    # If disconnected (cid==0), reset prev_guide=0, prev_bat=0xFF, bat_cnt=128 (~2s delay on connect)
    a.rel(cmp_bne_ri, 'n', 'connected', r=6, i=0)
    a.op('li.u8', r=0, n=0)
    a.op('st.b', d=0, b=7, n=0)
    a.op('li.u8', r=0, n=0xFF)
    a.op('st.b', d=0, b=7, n=1)
    a.op('li.u8', r=0, n=128)
    a.op('st.b', d=0, b=7, n=2)
    a.rel('goto.l', 'n', 'exit')

    a.label('connected')

    # --- Priority 1: Report 0x02 (Xbox / Home button) on edge ---
    a.op('lsr.rri', d=0, s=5, n=17)
    a.op(and_ri, r=0, s=0, n=1)                 # r0 = current guide (0/1)
    a.op('ld.bu', d=1, b=7, n=0)                # r1 = prev_guide
    a.rel(cmp_beq_rr, 'n', 'check_bat', r=0, s=1)
    a.op('st.b', d=0, b=7, n=0)                 # prev_guide = r0
    a.op('li.u8', r=1, n=0xA1)
    a.op('st.b.sp.l', n=0, r=1)
    a.op('li.u8', r=1, n=0x02)
    a.op('st.b.sp.l', n=1, r=1)
    a.op('st.b.sp.l', n=2, r=0)
    a.op('mov.rr', x=0, y=6)
    a.op(sp_add_r, r=1, n=0)
    a.op('li.u8', r=2, n=3)
    a.rel('call.l', 'n', ADDR_HID_SEND)
    a.rel('goto.l', 'n', 'exit')

    # --- Priority 2: Report 0x04 (Battery) ~2s after connect, then ONLY on level change ---
    a.label('check_bat')
    a.op('ld.bu', d=0, b=7, n=2)                # bat_cnt (starts at 128 on connect -> wraps in ~2s)
    a.op(add_i_self, d=0, s=0, n=1)
    a.op('st.b', d=0, b=7, n=2)
    a.op('ext.b0.u', d=0, s=0)
    a.rel('bnez', 'n', 'do_rep1', r=0)          # fast path: 255/256 ticks skip straight to Report 0x01!

    a.label('sample_bat')
    a.rel('call.l', 'n', ADDR_BAT_PERCENT)      # r0 = 0..100
    a.op('li.u8', r=1, n=0x88)                  # online(0x80) | rechargeable(0x08) | level 0
    a.rel(cmp_blt_ri, 'n', 'cmp_bat', r=0, i=25)
    a.op('li.u8', r=1, n=0x89)
    a.rel(cmp_blt_ri, 'n', 'cmp_bat', r=0, i=50)
    a.op('li.u8', r=1, n=0x8A)
    a.rel(cmp_blt_ri, 'n', 'cmp_bat', r=0, i=75)
    a.op('li.u8', r=1, n=0x8B)

    a.label('cmp_bat')
    a.op('ld.bu', d=0, b=7, n=1)                # r0 = prev_bat
    a.rel(cmp_beq_rr, 'n', 'do_rep1', r=1, s=0) # unchanged -> send Report 0x01 (0 skipped frames)
    a.op('st.b', d=1, b=7, n=1)
    a.op('li.u8', r=0, n=0xA1)
    a.op('st.b.sp.l', n=0, r=0)
    a.op('li.u8', r=0, n=0x04)
    a.op('st.b.sp.l', n=1, r=0)
    a.op('st.b.sp.l', n=2, r=1)
    a.op('mov.rr', x=0, y=6)
    a.op(sp_add_r, r=1, n=0)
    a.op('li.u8', r=2, n=3)
    a.rel('call.l', 'n', ADDR_HID_SEND)
    a.rel('goto.l', 'n', 'exit')

    # --- Priority 3: Report 0x01 ---
    a.label('do_rep1')
    a.op('li.u8', r=0, n=0xA1)
    a.op('st.b.sp.l', n=0, r=0)
    a.op('li.u8', r=0, n=0x01)
    a.op('st.b.sp.l', n=1, r=0)

    # 4 sticks: exact center 0x8000 for 511/512; (v << 6) | (v >> 4) for full 0x0000..0xFFFF
    a.op(add_i_self, d=3, s=4, n=4)
    a.op(sp_add_r, r=2, n=2)
    a.op('li.u8', r=7, n=0)
    a.label('loop_axis')
    a.op('ld.hu', d=0, b=3, n=0)
    a.rel('beq.ri.l', 'n', 'axis_center', r=0, i=511)
    a.rel('beq.ri.l', 'n', 'axis_center', r=0, i=512)
    a.op('lsl.rri', d=1, s=0, n=6)
    a.op('lsr.rri', d=0, s=0, n=4)
    a.op('or.rr', d=0, s=1)
    a.rel('goto.s', 'n', 'axis_store')
    a.label('axis_center')
    a.op('li.s16', r=0, n=-32768)               # low 16 bits = 0x8000
    a.label('axis_store')
    a.op('st.h', d=0, b=2, n=0)
    a.op(add_i_self, d=3, s=3, n=2)
    a.op(add_i_self, d=2, s=2, n=2)
    a.op(add_i_self, d=7, s=7, n=1)
    a.rel(cmp_blt_ri, 'n', 'loop_axis', r=7, i=4)

    # Analog triggers: 8-bit -> 10-bit ((v << 2) | (v >> 6)); LT=+13 -> sp+10, RT=+12 -> sp+12
    for src_off, dst_off in [(13, 10), (12, 12)]:
        a.op('ld.bu', d=0, b=4, n=src_off)
        a.op('lsl.rri', d=1, s=0, n=2)
        a.op('lsr.rri', d=0, s=0, n=6)
        a.op('or.rr', d=0, s=1)
        a.op('st.h.sp.l', n=dst_off, r=0)

    # Hat switch (sp+14): idx = (raw_btn >> 6) & 0xF
    a.op('lsr.rri', d=0, s=5, n=6)
    a.op(and_ri, r=0, s=0, n=0x0F)
    lut_item_idx = len(a.items)
    a.op('li.u32', r=1, n=0)
    a.op(ld_bu_idx, r=0, s=1, t=0)
    a.op('st.b.sp.l', n=14, r=0)

    if profile == '02e0':
        # Compact 10-button bitmap (045E:02E0):
        # sp+15: A(0x01), B(0x02), X(0x04), Y(0x08), LB(0x10), RB(0x20), View(0x40), Menu(0x80)
        a.op('li.u8', r=0, n=0)
        for i, (src_bit, dst_bit) in enumerate([
            (0x2000, 0x01),  # A
            (0x1000, 0x02),  # B
            (0x0010, 0x04),  # X
            (0x0020, 0x08),  # Y
            (0x0400, 0x10),  # LB
            (0x0800, 0x20),  # RB
            (0x0008, 0x40),  # View / Select
            (0x0001, 0x80),  # Menu / Start
        ]):
            lbl = f'blo_{i}'
            a.rel('beq.and.ri', 'm', lbl, r=5, n=src_bit)
            a.op(or_ri, r=0, s=0, n=dst_bit)
            a.label(lbl)
        a.op('st.b.sp.l', n=15, r=0)

        # sp+16: L3(0x01), R3(0x02)
        a.op('li.u8', r=0, n=0)
        for i, (src_bit, dst_bit) in enumerate([
            (0x0002, 0x01),  # L3
            (0x0004, 0x02),  # R3
        ]):
            lbl = f'bhi_{i}'
            a.rel('beq.and.ri', 'm', lbl, r=5, n=src_bit)
            a.op(or_ri, r=0, s=0, n=dst_bit)
            a.label(lbl)
        a.op('st.b.sp.l', n=16, r=0)
        rep1_len = 17  # exact: A1 + 01 + 15B payload
    else:
        # Sparse 15-button bitmap + AC Back (045E:02FD)
        a.op('li.u8', r=0, n=0)
        for i, (src_bit, dst_bit) in enumerate([
            (0x2000, 0x01),  # A
            (0x1000, 0x02),  # B
            (0x0010, 0x08),  # X
            (0x0020, 0x10),  # Y
            (0x0400, 0x40),  # LB
            (0x0800, 0x80),  # RB
        ]):
            lbl = f'blo_{i}'
            a.rel('beq.and.ri', 'm', lbl, r=5, n=src_bit)
            a.op(or_ri, r=0, s=0, n=dst_bit)
            a.label(lbl)
        a.op('st.b.sp.l', n=15, r=0)

        a.op('li.u8', r=0, n=0)
        for i, (src_bit, dst_bit) in enumerate([
            (0x00001, 0x08),  # Menu / Start
            (0x20000, 0x10),  # Xbox / Home
            (0x00002, 0x20),  # L3
            (0x00004, 0x40),  # R3
        ]):
            lbl = f'bhi_{i}'
            a.rel('beq.and.ri', 'm', lbl, r=5, n=src_bit)
            a.op(or_ri, r=0, s=0, n=dst_bit)
            a.label(lbl)
        a.op('st.b.sp.l', n=16, r=0)

        a.op('lsr.rri', d=0, s=5, n=3)
        a.op(and_ri, r=0, s=0, n=1)
        a.op('st.b.sp.l', n=17, r=0)
        rep1_len = 18  # exact: A1 + 01 + 16B payload

    # Send Report 0x01
    a.op('mov.rr', x=0, y=6)
    a.op(sp_add_r, r=1, n=0)
    a.op('li.u8', r=2, n=rep1_len)
    a.rel('call.l', 'n', ADDR_HID_SEND)

    a.label('exit')
    a.op('add.sp_i', n=24)
    a.op(pop_id, l=7)

    hat_lut = bytes([0, 3, 7, 0, 5, 4, 6, 5, 1, 2, 8, 1, 0, 3, 7, 0])
    a.label('hat_lut')
    a.raw(hat_lut)

    a.assemble()
    lut_addr = a.labels['hat_lut']
    a.items[lut_item_idx] = ('op', ('li.u32', by_id['li.u32'], {'r': 1, 'n': lut_addr}))
    send_code = a.assemble()
    send_asm = a.disasm(send_code[:-16])

    # ---------- 2. xbox_bt_rumble_hook @ RUMBLE_FN_OFF (0x01e52ec0) ----------
    b = Asm(pi32v2isa, tbl, XIP_BASE + RUMBLE_FN_OFF)
    b.rel(cmp_blt_ri, 'n', 'pass', r=5, i=7)
    b.op('ld.bu', d=0, b=4, n=0)
    b.rel(cmp_bne_ri, 'n', 'pass', r=0, i=3)

    b.op('ld.bu', d=1, b=4, n=1)
    b.op('li.u32', r=2, n=ADDR_GLOBAL_8050)

    b.op('li.u8', r=0, n=0)
    b.rel('beq.and.ri', 'm', 'no_l', r=1, n=0x02)
    b.op('ld.bu', d=0, b=4, n=4)
    b.rel(cmp_blt_ri, 'n', 'l_ok', r=0, i=101)
    b.op('li.u8', r=0, n=100)
    b.label('l_ok')
    b.op(mul_rri, r=0, s=0, n=5)
    b.op(add_i_self, d=0, s=0, n=1)
    b.op('lsr.rri', d=0, s=0, n=1)
    b.label('no_l')
    b.op('st.b', d=0, b=2, n=12)

    b.op('li.u8', r=0, n=0)
    b.rel('beq.and.ri', 'm', 'no_r', r=1, n=0x01)
    b.op('ld.bu', d=0, b=4, n=5)
    b.rel(cmp_blt_ri, 'n', 'r_ok', r=0, i=101)
    b.op('li.u8', r=0, n=100)
    b.label('r_ok')
    b.op(mul_rri, r=0, s=0, n=5)
    b.op(add_i_self, d=0, s=0, n=1)
    b.op('lsr.rri', d=0, s=0, n=1)
    b.label('no_r')
    b.op('st.b', d=0, b=2, n=13)

    b.label('pass')
    b.op('mov.rr', x=0, y=4)
    b.op('mov.rr', x=1, y=5)
    b.rel('goto.l', 'n', ADDR_ORIG_021E0)

    rumble_code = b.assemble()
    rumble_asm = b.disasm(rumble_code)

    # ---------- 3. Hooks ----------
    ha = Asm(pi32v2isa, tbl, 0x02001658)
    ha.rel('call.l', 'n', XIP_BASE + SEND_FN_OFF)
    ha.rel('goto.l', 'n', ADDR_RAM_ISR_EXIT)
    hook_ram_send = ha.assemble()
    assert len(hook_ram_send) == 8

    hb = Asm(pi32v2isa, tbl, 0x01E000C0 + 0x08B02)
    hb.rel('call.l', 'n', XIP_BASE + RUMBLE_FN_OFF)
    hook_rumble = hb.assemble()
    assert len(hook_rumble) == 4

    hc = Asm(pi32v2isa, tbl, 0x01E000C0 + 0x0B284)
    hc.op('li.u32', r=0, n=XIP_BASE + SDP_DEC_OFF)
    hook_sdp_ptr = hc.assemble()
    assert len(hook_sdp_ptr) == 6

    return send_code, send_asm, rumble_code, rumble_asm, hook_ram_send, hook_rumble, hook_sdp_ptr


def download_stock_v204(dest: Path) -> Path:
    print('Querying 8BitDo firmware API for Ultimate 2.4G (Type 43) v2.04...')
    req = urllib.request.Request(
        STOCK_API_URL,
        headers={'Type': '43', 'Beta': '0', 'User-Agent': '8BitDo-Firmware-Patcher'},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        meta = json.loads(resp.read().decode('utf-8'))
    target = None
    for entry in meta.get('list', []):
        if str(entry.get('version', '')) == '2.04':
            target = entry
            break
    if not target:
        raise RuntimeError('Official v2.04 entry not found in 8BitDo API response')
    url = STOCK_DL_BASE + target['filePathName']
    print(f'Downloading {url} -> {dest}')
    with urllib.request.urlopen(url, timeout=30) as resp:
        data = resp.read()
    dest.write_bytes(data)
    return dest


def main():
    parser = argparse.ArgumentParser(
        description='Patch official 8BitDo Ultimate 2.4G (81HA_G) v2.04 firmware to add Xbox One S Classic BT in D mode.'
    )
    parser.add_argument('--input', '-i', type=Path, default=Path('ultimate_24g_v2.04.dat'),
                        help='Path to official stock v2.04 .dat file')
    parser.add_argument('--output', '-o', type=Path, default=Path('ultimate_24g_v2.04_xbox_bt.dat'),
                        help='Output path for patched .dat file')
    parser.add_argument('--download', action='store_true',
                        help='Download official v2.04 stock firmware from dl.8bitdo.com into --input')
    parser.add_argument('--pi32v2-dir', type=Path, default=Path('pi32v2-isa'),
                        help='Path to jvitkauskas/pi32v2-isa checkout')
    parser.add_argument('--profile', choices=['02e0', '02fd'], default='02e0',
                        help='Xbox BT profile: 02e0 (compact 10-btn, max compatibility incl. Unity/macOS, default) or 02fd (FW 4.8+ sparse 15-btn)')
    parser.add_argument('--bt-rate', type=int, choices=[67, 120, 150, 200, 300], default=300,
                        help='Bluetooth HID timer tick rate in Hz (stock=67/div9, 120/div5, 150/div4, 200/div3, 300/div2; default: 300)')
    parser.add_argument('--bt-sniff', type=int, choices=[8, 10, 12, 16, 24], default=10,
                        help='Bluetooth HCI sniff interval in 0.625ms slots (stock=24/15ms, 16/10ms, 12/7.5ms, 10/6.25ms, 8/5ms; default: 10)')
    parser.add_argument('--disasm', action='store_true',
                        help='Print full disassembly of generated patch functions')
    args = parser.parse_args()

    if args.download:
        download_stock_v204(args.input)

    if not args.input.is_file():
        sys.exit(f'Stock firmware not found: {args.input}\nPass --download or --input /path/to/ultimate_24g_v2.04.dat')

    raw_full = args.input.read_bytes()
    actual_sha = hashlib.sha256(raw_full).hexdigest()
    if actual_sha != EXPECTED_STOCK_SHA256:
        sys.exit(
            f'SHA-256 mismatch for {args.input}!\n'
            f'  Expected (stock 81HA_G v2.04): {EXPECTED_STOCK_SHA256}\n'
            f'  Actual:                        {actual_sha}\n'
            f'Refusing to patch an unknown firmware version.'
        )

    if not (args.pi32v2_dir / 'pi32v2isa').is_dir() and not (args.pi32v2_dir / 'pi32v2isa.py').is_file():
        sys.exit(
            f'pi32v2-isa not found at {args.pi32v2_dir}.\n'
            f'Clone it first: git clone https://github.com/jvitkauskas/pi32v2-isa'
        )
    sys.path.insert(0, str(args.pi32v2_dir))
    import pi32v2isa  # noqa: E402

    desc = XBOX_02E0_DESC if args.profile == '02e0' else XBOX_02FD_DESC
    bt_pid = 0x02E0 if args.profile == '02e0' else 0x02FD

    verify_hid_desc(desc)
    sdp = build_xbox_hid_sdp(desc)
    assert verify_sdp(sdp, 0) == len(sdp)
    assert SDP_DEC_OFF + len(sdp) <= SEND_FN_OFF

    tbl = pi32v2isa.load()
    send_code, send_asm, rumble_code, rumble_asm, hook_ram_send, hook_rumble, hook_sdp_ptr = assemble_patches(
        pi32v2isa, tbl, args.profile
    )
    assert SEND_FN_OFF + len(send_code) <= RUMBLE_FN_OFF, (
        f'send_code overlaps RUMBLE_FN_OFF ({hex(SEND_FN_OFF + len(send_code))} > {hex(RUMBLE_FN_OFF)})'
    )
    assert RUMBLE_FN_OFF + len(rumble_code) <= TAIL_END

    print(f'Verified stock v2.04 SHA-256: {actual_sha}')
    print(f'BT profile:          045E:{bt_pid:04X} ({len(desc)}B HID descriptor)')
    print(f'BT HID SDP record:   {len(sdp)} bytes ({hex(SDP_DEC_OFF)}..{hex(SDP_DEC_OFF + len(sdp))})')
    print(f'xbox_bt_send_report: {len(send_code)} bytes ({hex(SEND_FN_OFF)}..{hex(SEND_FN_OFF + len(send_code))})')
    print(f'xbox_bt_rumble_hook: {len(rumble_code)} bytes ({hex(RUMBLE_FN_OFF)}..{hex(RUMBLE_FN_OFF + len(rumble_code))})')
    print(f'Tail free remaining: {TAIL_END - (RUMBLE_FN_OFF + len(rumble_code))} bytes')

    if args.disasm:
        print('\n--- Disassembly: xbox_bt_send_report ---\n' + send_asm)
        print('\n--- Disassembly: xbox_bt_rumble_hook ---\n' + rumble_asm)
        print('\n--- Disassembly: hooks ---')
        print('  RAM 0x02001658:\n' + Asm(pi32v2isa, tbl, 0x02001658).disasm(hook_ram_send))
        print('  app+0x08b02:\n' + Asm(pi32v2isa, tbl, 0x01E000C0 + 0x08B02).disasm(hook_rumble))
        print('  app+0x0b284:\n' + Asm(pi32v2isa, tbl, 0x01E000C0 + 0x0B284).disasm(hook_sdp_ptr))

    hdr = raw_full[:28]
    payload = bytearray(raw_full[28:])
    assert len(payload) == 0x57000
    dec = bytearray(jl_sfc_crypt(bytes(payload[0x4000:]), 0x4000, SFC_KEY))

    assert dec[APP_OFF + 0x18E4C:APP_OFF + 0x18E4C + 24] == b'8BitDo Ultimate wireless'
    assert dec[APP_OFF + 0x47E62:APP_OFF + 0x47E64] == b'\x2d\xc8'
    assert dec[APP_OFF + 0x47E68:APP_OFF + 0x47E6A] == b'\x30\x12'
    assert dec[APP_OFF + 0x47E6E:APP_OFF + 0x47E70] == b'\x01\x00'
    assert dec[APP_OFF + 0x0B284:APP_OFF + 0x0B28A] == bytes.fromhex('c0ffec4ae201')
    assert dec[APP_OFF + 0x08B02:APP_OFF + 0x08B06] == bytes.fromhex('bfea6dcb')
    assert dec[APP_OFF + 0x0A678:APP_OFF + 0x0A67C] == bytes.fromhex('42384338')
    assert dec[APP_OFF + 0x44888:APP_OFF + 0x4488A] == bytes.fromhex('4129')
    assert dec[APP_OFF + 0x451C8:APP_OFF + 0x451CC] == bytes.fromhex('c0eb0a60')
    assert all(b == 0xFF for b in payload[0x4000 + TAIL_DEC_OFF:0x4000 + TAIL_END])

    # Apply BT polling rate & HCI sniff interval patches
    rate_cfg = {
        67:  (bytes.fromhex('4129'), bytes.fromhex('c0eb0a60')),  # 600/9 = 66.7Hz (15.0ms, stock)
        120: (bytes.fromhex('4125'), bytes.fromhex('c0eb0860')),  # 600/5 = 120Hz  (8.33ms)
        150: (bytes.fromhex('4124'), bytes.fromhex('c0eb0760')),  # 600/4 = 150Hz  (6.67ms)
        200: (bytes.fromhex('4123'), bytes.fromhex('c0eb0760')),  # 600/3 = 200Hz  (5.00ms)
        300: (bytes.fromhex('4122'), bytes.fromhex('c0eb0760')),  # 600/2 = 300Hz  (3.33ms)
    }
    div_insn, macro_insn = rate_cfg[args.bt_rate]
    dec[APP_OFF + 0x44888:APP_OFF + 0x4488A] = div_insn
    dec[APP_OFF + 0x451C8:APP_OFF + 0x451CC] = macro_insn
    print(f'BT polling rate:     {args.bt_rate} Hz (RAM 0x00d14={div_insn.hex()}, 0x01654={macro_insn.hex()})')

    sniff_insn = bytes([0x42, 0x20 + args.bt_sniff, 0x43, 0x20 + args.bt_sniff])
    dec[APP_OFF + 0x0A678:APP_OFF + 0x0A67C] = sniff_insn
    print(f'BT HCI sniff:        {args.bt_sniff} slots ({args.bt_sniff * 0.625:.2f} ms, app+0x0a678={sniff_insn.hex()})')

    # Apply Xbox BT patches
    dec[APP_OFF + 0x18E4C:APP_OFF + 0x18E4C + 24] = b'Xbox Wireless Controller'
    dec[APP_OFF + 0x47E62:APP_OFF + 0x47E64] = struct.pack('>H', 0x045E)
    dec[APP_OFF + 0x47E68:APP_OFF + 0x47E6A] = struct.pack('>H', bt_pid)
    dec[APP_OFF + 0x47E6E:APP_OFF + 0x47E70] = struct.pack('>H', 0x0903)
    dec[APP_OFF + 0x0B284:APP_OFF + 0x0B28A] = hook_sdp_ptr
    dec[APP_OFF + 0x451CC:APP_OFF + 0x451CC + 8] = hook_ram_send
    dec[APP_OFF + 0x43B74 + 0x1680:APP_OFF + 0x43B74 + 0x1684] = bytes([0x00, 0xFF, 128, 0x00])
    dec[APP_OFF + 0x08B02:APP_OFF + 0x08B02 + 4] = hook_rumble
    dec[SDP_DEC_OFF:SDP_DEC_OFF + len(sdp)] = sdp
    dec[SEND_FN_OFF:SEND_FN_OFF + len(send_code)] = send_code
    dec[RUMBLE_FN_OFF:RUMBLE_FN_OFF + len(rumble_code)] = rumble_code

    # Recompute JLFS CRCs
    new_app_dcrc = jl_crc16(bytes(dec[APP_OFF:APP_OFF + APP_SZ]))
    struct.pack_into('<H', dec, 0x22, new_app_dcrc)
    new_app_hcrc = jl_crc16(bytes(dec[0x22:0x40]))
    struct.pack_into('<H', dec, 0x20, new_app_hcrc)

    new_head_dcrc = jl_crc16(bytes(dec[0x20:APP_AREA_SZ]))
    struct.pack_into('<H', dec, 0x02, new_head_dcrc)
    new_head_hcrc = jl_crc16(bytes(dec[0x02:0x20]))
    struct.pack_into('<H', dec, 0x00, new_head_hcrc)

    new_enc = jl_sfc_crypt(bytes(dec), 0x4000, SFC_KEY)
    out_payload = bytearray(payload)
    out_payload[0x4000:] = new_enc
    out_full = hdr + bytes(out_payload)
    assert len(out_full) == len(raw_full)
    assert out_full[:28 + 0x4000] == raw_full[:28 + 0x4000]

    # Round-trip verification
    rt = jl_sfc_crypt(bytes(out_payload[0x4000:]), 0x4000, SFC_KEY)
    assert rt == bytes(dec)
    assert jl_crc16(rt[0x02:0x20]) == struct.unpack_from('<H', rt, 0x00)[0]
    assert jl_crc16(rt[0x20:APP_AREA_SZ]) == struct.unpack_from('<H', rt, 0x02)[0]
    assert jl_crc16(rt[0x22:0x40]) == struct.unpack_from('<H', rt, 0x20)[0]
    assert jl_crc16(rt[APP_OFF:APP_OFF + APP_SZ]) == struct.unpack_from('<H', rt, 0x22)[0]
    assert jl_crc16(rt[0x42:0x60]) == struct.unpack_from('<H', rt, 0x40)[0]
    assert jl_crc16(rt[0x49FB8:0x49FB8 + 0x390]) == struct.unpack_from('<H', rt, 0x42)[0]

    args.output.write_bytes(out_full)
    out_sha = hashlib.sha256(out_full).hexdigest()
    print(f'\nWrote {args.output} ({len(out_full)} bytes)')
    print(f'  SHA-256:       {out_sha}')
    print(f'  app.bin CRC:   dcrc={new_app_dcrc:#06x} hcrc={new_app_hcrc:#06x}')
    print(f'  app_area CRC:  dcrc={new_head_dcrc:#06x} hcrc={new_head_hcrc:#06x}')
    print('  All checks (SHA-256, HID desc, SDP, CRCs, bootloader invariance, SFC round-trip) PASSED.')


if __name__ == '__main__':
    main()
