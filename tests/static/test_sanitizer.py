#!/usr/bin/env python3
"""Check the output filter shared by the diagnostic and smoke-test scripts.

Usage: python3 tests/static/test_sanitizer.py

diagnose_bt.sh, diagnostic_build.sh and scripts/hw-smoke.sh each carry a
copy of sanitize_output() so that each can be run on its own. This test
keeps the copies identical and checks what each copy masks.
"""

from pathlib import Path
import re
import subprocess
import unittest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = [REPO / "diagnose_bt.sh", REPO / "diagnostic_build.sh", REPO / "scripts" / "hw-smoke.sh"]


def extract(script):
    match = re.search(r"(?ms)^sanitize_output\(\) \{.*?^\}", script.read_text(encoding="utf-8"))
    if not match:
        raise AssertionError(f"sanitize_output not found in {script}")
    return match.group()


def sanitize(text, user="alice", host="workstation", raw=False, source=SCRIPTS[0]):
    env = {"PATH": "/usr/bin:/bin", "SUDO_USER": user, "AIC_DIAG_RAW": "1" if raw else "0"}
    # Make hostname return a known value.
    script = f'hostname() {{ echo {host}; }}\n{extract(source)}\nsanitize_output'
    return subprocess.run(["bash", "-c", script], input=text, text=True, capture_output=True, env=env, check=True).stdout


class SanitizerTests(unittest.TestCase):
    def test_copies_are_identical(self):
        # Compare with whitespace removed: shfmt formats scripts/hw-smoke.sh
        # (for example "2> /dev/null"), while the other two keep upstream's
        # style. Any change to the commands themselves still fails here.
        def normalized(script):
            return re.sub(r"\s+", "", extract(script))

        first = normalized(SCRIPTS[0])
        for script in SCRIPTS[1:]:
            with self.subTest(script=script.name):
                self.assertEqual(normalized(script), first)

    def assert_sanitized(self, cases):
        # Run every case through every copy, so a copy that diverges in
        # behaviour fails here even if the text comparison above misses it.
        for script in SCRIPTS:
            for raw, expected in cases.items():
                with self.subTest(script=script.name, raw=raw):
                    self.assertEqual(sanitize(raw + "\n", source=script).strip(), expected)

    def test_masks_identifiers(self):
        cases = {
            "BD Address: 02:00:00:00:00:01 ACL MTU": "BD Address: <MAC> ACL MTU",
            "link/ether 02-00-00-aa-bb-cc": "link/ether <MAC>",
            "iface wlx0123456789ab up": "iface wlx<MAC> up",
            "usb 3-1: SerialNumber: ABCDEF012345": "usb 3-1: SerialNumber: <SERIAL>",
            "inet 192.0.2.10/24": "inet <IP>/24",
            "/home/alice/src/aic8800": "/home/<user>/src/aic8800",
            "owner alice on workstation": "owner <user> on <host>",
        }
        self.assert_sanitized(cases)

    def test_masks_space_separated_driver_addresses(self):
        # aic8800_fdrv prints these with "%x %x %x %x %x %x" (rwnx_main.c),
        # so bytes below 0x10 have a single digit. The P2P line is logged at
        # the default level on every load; the P2P address differs from the
        # adapter MAC at most in the first byte.
        cases = {
            "AICWFDBG(LOGERROR)\tp2p dev addr=2 11 22 33 44 55": "AICWFDBG(LOGERROR)\tp2p dev addr=<MAC>",
            "AICWFDBG(LOGERROR)\tp2p dev addr=2 0 4c a 3 ff": "AICWFDBG(LOGERROR)\tp2p dev addr=<MAC>",
            "AICWFDBG(LOGERROR)\tp2p dev addr=02 11 22 33 44 55": "AICWFDBG(LOGERROR)\tp2p dev addr=<MAC>",
            "interface add:2 11 22 33 44 55": "interface add:<MAC>",
            "rwnx_cfg80211_add_iface mac_addr:2 11 22 33 44 55 addr:2 11 22 33 44 56 ":
                "rwnx_cfg80211_add_iface mac_addr:<MAC> addr:<MAC>",
        }
        self.assert_sanitized(cases)

    def test_keeps_versions_and_ids(self):
        for line in (
            "Linux 6.12.113+deb13-amd64",
            "gcc (Debian 14.2.0-19) 14.2.0",
            "firmware 1.2.3.4.5",
            "ID a69c:8d81 bcdDevice=0100",
            "usb 3-1.1: New USB device found",
            "sr 2:0:0:0: [sr0] tag#7 CDB: Read(10) 28 00 00 00 00 00 00 00 01 00",
            "aicbt_patch_table_load bt uart_baud[4]:1000000",
            "AICWFDBG(LOGERROR)\tRead FW mem: 120000",
            # Four-part versions: the driver banner (RWNX_VERS_BANNER) and the
            # firmware version string the driver logs at LOGINFO (every
            # firmware in fw/ carries a "v<a>.<b>.<c>.<d>" string).
            "rwnx v6.4.3.0 - 1a4b0054d2M (master)",
            "AICWFDBG(LOGINFO)\tversion_str=v6.9.1.1",
        ):
            for script in SCRIPTS:
                with self.subTest(script=script.name, line=line):
                    self.assertEqual(sanitize(line + "\n", source=script).strip(), line)

    def test_masks_ip_addresses_in_kernel_log(self):
        # Kernel log formats in which addresses reach dmesg: the netfilter
        # LOG target (UFW and similar), NFS and CIFS. Addresses are from the
        # RFC 5737 documentation ranges.
        cases = {
            "nfs: server 192.0.2.20 not responding, still trying":
                "nfs: server <IP> not responding, still trying",
            "CIFS: VFS: \\\\198.51.100.30 Send error in SessSetup = -13":
                "CIFS: VFS: \\\\<IP> Send error in SessSetup = -13",
        }
        self.assert_sanitized(cases)
        firewall = ("[UFW BLOCK] IN=wlx0123456789ab OUT= MAC=01:00:5e:00:00:fb:02:00:00:aa:bb:cc:08:00 "
                    "SRC=203.0.113.5 DST=192.0.2.10 LEN=73 TOS=0x00 PREC=0x00 TTL=255 ID=0 DF "
                    "PROTO=UDP SPT=5353 DPT=5353 LEN=53")
        for script in SCRIPTS:
            with self.subTest(script=script.name):
                out = sanitize(firewall + "\n", source=script)
                self.assertIn("SRC=<IP> DST=<IP>", out)
                for leaked in ("203.0.113.5", "192.0.2.10", "02:00:00:aa:bb:cc", "0123456789ab"):
                    self.assertNotIn(leaked, out)

    def test_masks_ipv6_addresses(self):
        # Documentation prefix 2001:db8::/32 (RFC 3849); fe80:: is link-local.
        cases = {
            "inet6 2001:db8:85a3::8a2e:370:7334/64 scope global": "inet6 <IPv6>/64 scope global",
            "inet6 fe80::1c2d:3eff:fe4f:5a6b/64 scope link": "inet6 <IPv6>/64 scope link",
            "inet6 2001:0db8:0000:0000:0000:ff00:0042:8329": "inet6 <IPv6>",
            "listening on [2001:db8::1]:443": "listening on [<IPv6>]:443",
            "peer ::ffff:192.0.2.1 connected": "peer <IPv6> connected",
            "gateway fe80::1%wlan0 metric 600": "gateway <IPv6>%wlan0 metric 600",
            # Two addresses separated by one space, and one at the end of a sentence.
            "from 2001:db8::1 2001:db8::2 and fe80::5.": "from <IPv6> <IPv6> and <IPv6>.",
        }
        self.assert_sanitized(cases)
        firewall = ("IN=wlan0 OUT= MAC=02:00:00:aa:bb:cc:02:00:00:dd:ee:ff:86:dd "
                    "SRC=2001:0db8:0000:0000:0000:0000:0000:0005 DST=ff02:0000:0000:0000:0000:0000:0000:00fb "
                    "LEN=73 TC=0 HOPLIMIT=255 FLOWLBL=0 PROTO=UDP SPT=5353 DPT=5353")
        for script in SCRIPTS:
            with self.subTest(script=script.name):
                out = sanitize(firewall + "\n", source=script)
                self.assertIn("SRC=<IPv6> DST=<IPv6>", out)
                self.assertNotIn("2001", out)

    def test_keeps_things_that_only_look_like_ipv6(self):
        for line in (
            "[   12.345678] wlan0: associated",
            "usb 3-1:1.0: ZLP quirk bound",
            "sr 2:0:0:0: [sr0] Attached scsi CD-ROM",
            "RSP: 0018:ffffb2c3c0f3bd10 EFLAGS: 00010246",
            "started at 12:34:56 UTC",
            "std::vector and Cache::add",
        ):
            for script in SCRIPTS:
                with self.subTest(script=script.name, line=line):
                    self.assertEqual(sanitize(line + "\n", source=script).strip(), line)

    def test_raw_mode_disables_masking(self):
        line = "BD Address: 02:00:00:00:00:01"
        self.assertEqual(sanitize(line + "\n", raw=True).strip(), line)


if __name__ == "__main__":
    unittest.main(verbosity=2)
