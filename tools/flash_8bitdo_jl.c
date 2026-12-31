/*
 * Safe IOKit HID flasher for 8BitDo JieLi Bootloader (2DC8:3208, Ultimate 2.4g 81HA_G).
 *
 * Exact protocol extracted from official 8BitDo Firmware Updater 2.5.2 (SHIDBootPro2):
 *   64-byte HID Output/Input reports (no Report ID in descriptor; byte 0 = 0x05 magic):
 *     [0]     = 0x05
 *     [1..2]  = uint16 LE cmd
 *     [3..4]  = uint16 LE cmd_param
 *     [5..6]  = uint16 LE payload_len (<= 46)
 *     [7..8]  = uint16 LE crc16_modbus(payload)  (for 0x3012 / 0x3013 / 0x6008)
 *     [9..12] = uint32 LE total_len
 *     [13..16]= uint32 LE offset
 *     [17..]  = payload
 *
 * Usage:
 *   ./flash_8bitdo_jl --probe
 *   ./flash_8bitdo_jl --flash /path/to/firmware.dat
 */
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/hid/IOHIDManager.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define VID_8BITDO 0x2DC8
#define PID_BOOT   0x3208
#define PKT_SIZE   64
#define MAX_CHUNK  46

static uint8_t g_resp[PKT_SIZE];
static volatile int g_got_resp = 0;

static uint16_t crc16_modbus(const uint8_t *data, size_t len) {
    uint16_t crc = 0xFFFF;
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int b = 0; b < 8; b++) {
            if (crc & 1)
                crc = (crc >> 1) ^ 0xA001;
            else
                crc >>= 1;
        }
    }
    return crc;
}

static void on_input(void *ctx, IOReturn res, void *sender,
                     IOHIDReportType type, uint32_t reportID,
                     uint8_t *report, CFIndex len) {
    (void)ctx; (void)res; (void)sender; (void)type; (void)reportID;
    memset(g_resp, 0, sizeof(g_resp));
    if (len > PKT_SIZE) len = PKT_SIZE;
    memcpy(g_resp, report, (size_t)len);
    g_got_resp = 1;
}

static void put_u16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v & 0xFF);
    p[1] = (uint8_t)((v >> 8) & 0xFF);
}

static void put_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFF);
    p[1] = (uint8_t)((v >> 8) & 0xFF);
    p[2] = (uint8_t)((v >> 16) & 0xFF);
    p[3] = (uint8_t)((v >> 24) & 0xFF);
}

static uint16_t get_u16(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}

static uint32_t get_u32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static int send_cmd(IOHIDDeviceRef dev, uint16_t cmd, uint16_t param,
                    uint32_t offset, uint32_t total_len,
                    const uint8_t *payload, uint16_t plen,
                    int timeout_ms) {
    if (plen > MAX_CHUNK) {
        fprintf(stderr, "payload too large: %u\n", plen);
        return -1;
    }
    uint8_t buf[PKT_SIZE];
    memset(buf, 0, sizeof(buf));
    buf[0] = 0x05;
    put_u16(buf + 1, cmd);
    put_u16(buf + 3, param);
    put_u16(buf + 5, plen);
    uint16_t crc = crc16_modbus(payload ? payload : (const uint8_t *)"", plen);
    put_u16(buf + 7, crc);
    put_u32(buf + 9, total_len);
    put_u32(buf + 13, offset);
    if (payload && plen > 0) {
        memcpy(buf + 17, payload, plen);
    }

    g_got_resp = 0;
    size_t send_len = (size_t)plen + 17;
    if (send_len < 64) send_len = 64; /* descriptor declares 64-byte Output report */
    IOReturn r = IOHIDDeviceSetReport(dev, kIOHIDReportTypeOutput, 0, buf, (CFIndex)send_len);
    if (r != kIOReturnSuccess) {
        fprintf(stderr, "SetReport(cmd=0x%x) failed: 0x%x\n", cmd, r);
        return -1;
    }

    int elapsed = 0;
    while (!g_got_resp && elapsed < timeout_ms) {
        CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0.002, false);
        elapsed += 2;
    }
    if (!g_got_resp) {
        fprintf(stderr, "Timeout waiting for resp to cmd=0x%x (offset=0x%x)\n", cmd, offset);
        return -2;
    }
    return 0;
}

static void hexdump(const char *tag, const uint8_t *p, size_t n) {
    printf("%s:", tag);
    for (size_t i = 0; i < n; i++) {
        if (i % 16 == 0) printf("\n  %02zx:", i);
        printf(" %02x", p[i]);
    }
    printf("\n");
}

static IOHIDDeviceRef open_boot(IOHIDManagerRef *out_mgr) {
    IOHIDManagerRef mgr = IOHIDManagerCreate(kCFAllocatorDefault, kIOHIDOptionsTypeNone);
    CFMutableDictionaryRef match = CFDictionaryCreateMutable(
        kCFAllocatorDefault, 2, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    int vid = VID_8BITDO, pid = PID_BOOT;
    CFNumberRef vref = CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &vid);
    CFNumberRef pref = CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &pid);
    CFDictionarySetValue(match, CFSTR(kIOHIDVendorIDKey), vref);
    CFDictionarySetValue(match, CFSTR(kIOHIDProductIDKey), pref);
    CFRelease(vref); CFRelease(pref);
    IOHIDManagerSetDeviceMatching(mgr, match);
    CFRelease(match);

    IOReturn r = IOHIDManagerOpen(mgr, kIOHIDOptionsTypeNone);
    if (r != kIOReturnSuccess) {
        fprintf(stderr, "IOHIDManagerOpen failed: 0x%x\n", r);
        CFRelease(mgr);
        return NULL;
    }
    CFSetRef devs = IOHIDManagerCopyDevices(mgr);
    if (!devs || CFSetGetCount(devs) == 0) {
        fprintf(stderr, "No 2DC8:3208 device found\n");
        if (devs) CFRelease(devs);
        CFRelease(mgr);
        return NULL;
    }
    CFIndex cnt = CFSetGetCount(devs);
    const void **arr = calloc((size_t)cnt, sizeof(void *));
    CFSetGetValues(devs, arr);
    IOHIDDeviceRef dev = (IOHIDDeviceRef)arr[0];
    CFRetain(dev);
    free(arr);
    CFRelease(devs);

    static uint8_t inbuf[PKT_SIZE];
    IOHIDDeviceRegisterInputReportCallback(dev, inbuf, sizeof(inbuf), on_input, NULL);
    IOHIDDeviceScheduleWithRunLoop(dev, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
    *out_mgr = mgr;
    return dev;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "Usage: %s --probe | --flash <file.dat> [--no-reboot]\n", argv[0]);
        return 1;
    }
    int do_probe = strcmp(argv[1], "--probe") == 0;
    int do_crc = strcmp(argv[1], "--crc") == 0 && argc >= 3;
    int do_commit = strcmp(argv[1], "--commit") == 0;
    int do_reboot = strcmp(argv[1], "--reboot") == 0;
    int do_verify = strcmp(argv[1], "--verify") == 0 && argc >= 3;
    int do_flash = strcmp(argv[1], "--flash") == 0 && argc >= 3;
    int no_reboot = (argc >= 4 && strcmp(argv[3], "--no-reboot") == 0);
    if (!do_probe && !do_crc && !do_commit && !do_reboot && !do_verify && !do_flash) {
        fprintf(stderr, "Usage: %s --probe | --crc <hex> | --commit | --reboot | --verify <file.dat> | --flash <file.dat> [--no-reboot]\n", argv[0]);
        return 1;
    }

    IOHIDManagerRef mgr = NULL;
    IOHIDDeviceRef dev = open_boot(&mgr);
    if (!dev) return 2;

    printf("Opened 8BitDo Boot (2DC8:3208)\n");

    /* Try read-only C1 (updateJL info) */
    if (send_cmd(dev, 0xC1, 0, 0, 0, NULL, 0, 2000) == 0) {
        hexdump("C1 resp", g_resp, 48);
        uint32_t off = get_u32(g_resp + 0x12);
        uint32_t unit = get_u32(g_resp + 0x1e);
        printf("Parsed C1: offset=0x%x (%u), erase_unit=0x%x (%u)\n", off, off, unit, unit);
    } else {
        fprintf(stderr, "C1 probe failed\n");
        return 3;
    }

    if (do_probe) {
        if (send_cmd(dev, 0xC0, 0, 0, 0x2c, NULL, 0, 2000) == 0) {
            hexdump("C0 resp", g_resp, 48);
        }
        return 0;
    }

    if (do_crc) {
        uint32_t addr = (uint32_t)strtoul(argv[2], NULL, 0);
        uint8_t cpay[12];
        put_u32(cpay + 0, addr);
        put_u32(cpay + 4, 256);
        put_u32(cpay + 8, 0);
        if (send_cmd(dev, 0xC3, 0, 0, 12, cpay, 12, 3000) == 0) {
            printf("C3 @ 0x%x -> dev_crc=0x%04x (raw %02x %02x)\n",
                   addr, get_u16(g_resp + 0x12), g_resp[0x12], g_resp[0x13]);
        }
        return 0;
    }

    if (do_commit) {
        if (send_cmd(dev, 0xC2, 0, 0, 0, NULL, 0, 5000) == 0) {
            hexdump("C2 resp", g_resp, 32);
        }
        return 0;
    }

    if (do_reboot) {
        printf("Sending reboot (cmd=0x07, resetGamepad)...\n");
        send_cmd(dev, 0x07, 0, 0, 0, NULL, 0, 1500);
        return 0;
    }

    /* Load firmware .dat */
    FILE *fp = fopen(argv[2], "rb");
    if (!fp) { perror("fopen"); return 4; }
    fseek(fp, 0, SEEK_END);
    long fsz = ftell(fp);
    fseek(fp, 0, SEEK_SET);
    uint8_t *fbuf = malloc((size_t)fsz);
    if (!fbuf || fread(fbuf, 1, (size_t)fsz, fp) != (size_t)fsz) {
        fprintf(stderr, "read failed\n");
        fclose(fp);
        return 4;
    }
    fclose(fp);

    if (fsz < 28) { fprintf(stderr, "file too small\n"); return 4; }
    uint32_t hdr_ver  = get_u32(fbuf + 0);
    uint32_t hdr_addr = get_u32(fbuf + 4);
    uint32_t hdr_len  = get_u32(fbuf + 8);
    uint32_t hdr_pid  = get_u32(fbuf + 12);
    printf("Firmware: %s (%ld bytes)\n  ver=%u addr=0x%x len=0x%x pid=0x%x\n",
           argv[2], fsz, hdr_ver, hdr_addr, hdr_len, hdr_pid);
    if (hdr_pid != 0x3012 || hdr_len != (uint32_t)(fsz - 28)) {
        fprintf(stderr, "Header sanity check failed!\n");
        return 5;
    }

    const uint8_t *payload = fbuf + 28;
    uint32_t boot_off = get_u32(g_resp + 0x12);
    uint32_t erase_unit = get_u32(g_resp + 0x1e);
    if (boot_off == 0 || erase_unit == 0 || boot_off >= hdr_len) {
        fprintf(stderr, "Unexpected C1 params: boot_off=0x%x erase_unit=0x%x\n", boot_off, erase_unit);
        return 5;
    }
    uint32_t write_len = hdr_len - boot_off;
    uint32_t blocks = (write_len + erase_unit - 1) / erase_unit;
    printf("Flashing range [0x%x .. 0x%x) (%u bytes, %u erase units of 0x%x)\n",
           boot_off, hdr_len, write_len, blocks, erase_unit);

    /* Step 1: Erase (skipped in --verify) */
    if (!do_verify) {
        for (uint32_t i = 0; i < blocks; i++) {
            uint32_t addr = i * erase_unit;
            /* SHIDBootPro2 passes total_len = erase_unit (0x1000) for cmd=0x04! */
            if (send_cmd(dev, 0x04, 0, addr, erase_unit, NULL, 0, 5000) != 0) {
                fprintf(stderr, "Erase failed at 0x%x\n", addr);
                return 6;
            }
            if (i == 0) hexdump("04 resp[0]", g_resp, 24);
            if ((i + 1) % 16 == 0 || i + 1 == blocks) {
                printf("\rErased %u/%u blocks", i + 1, blocks);
                fflush(stdout);
            }
        }
        printf("\nErase complete.\n");

        /* Step 2: Write in 46-byte chunks */
        uint32_t pos = 0;
        uint32_t last_pct = 999;
        while (pos < write_len) {
            uint16_t chunk = (write_len - pos > MAX_CHUNK) ? MAX_CHUNK : (uint16_t)(write_len - pos);
            if (send_cmd(dev, 0x03, 0, pos, write_len, payload + boot_off + pos, chunk, 3000) != 0) {
                fprintf(stderr, "\nWrite failed at pos=0x%x\n", pos);
                return 7;
            }
            if (pos == 0) hexdump("03 resp[0]", g_resp, 24);
            pos += chunk;
            uint32_t pct = (pos * 100) / write_len;
            if (pct != last_pct && (pct % 5 == 0 || pos == write_len)) {
                printf("\rWriting %u%% (0x%x/0x%x)", pct, pos, write_len);
                fflush(stdout);
                last_pct = pct;
            }
        }
        printf("\nWrite complete.\n");
        /* Commit buffered head 4K (cmd=0xC2, writeSave_Head_4K in SHIDBootPro2!) */
        if (send_cmd(dev, 0xC2, 0, 0, 0, NULL, 0, 5000) != 0) {
            fprintf(stderr, "Commit (0xC2) failed!\n");
            return 7;
        }
        hexdump("C2 resp", g_resp, 24);
    }

    /* Step 3: Verify CRC via 0xC3 (256-byte chunks; bootloader adds boot_off internally!) */
    uint32_t crc_total = write_len / 256;
    uint32_t bad = 0;
    for (uint32_t i = 0; i < crc_total; i++) {
        uint32_t rel_addr = i * 256;
        uint8_t cpay[12];
        put_u32(cpay + 0, rel_addr);
        put_u32(cpay + 4, 256);
        put_u32(cpay + 8, 0);
        if (send_cmd(dev, 0xC3, 0, 0, 12, cpay, 12, 3000) != 0) {
            fprintf(stderr, "\nCRC cmd failed at 0x%x\n", rel_addr);
            return 8;
        }
        if (do_verify && i == 0) hexdump("C3 resp[0]", g_resp, 32);
        uint16_t dev_crc = get_u16(g_resp + 0x12);
        uint16_t exp_crc = crc16_modbus(payload + boot_off + rel_addr, 256);
        if (dev_crc != exp_crc) {
            fprintf(stderr, "\nCRC MISMATCH @rel=0x%x (dat=0x%x): dev=0x%04x exp=0x%04x\n",
                    rel_addr, boot_off + rel_addr, dev_crc, exp_crc);
            bad++;
            if (bad >= 5) return 8;
        }
        if ((i + 1) % 128 == 0 || i + 1 == crc_total) {
            printf("\rVerifying CRC %u/%u blocks", i + 1, crc_total);
            fflush(stdout);
        }
    }
    printf("\nCRC verify complete: %u mismatches.\n", bad);
    if (bad != 0) return 8;

    if (!do_verify && !no_reboot) {
        /* Step 4: Finish / reboot (0x07, resetGamepad) */
        printf("Sending reboot (cmd=0x07)...\n");
        send_cmd(dev, 0x07, 0, 0, 0, NULL, 0, 1000);
    }
    free(fbuf);
    CFRelease(dev);
    CFRelease(mgr);
    printf("DONE!\n");
    return 0;
}
