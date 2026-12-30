#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ShowNet Tester
==============
A software test bench for entertainment lighting networks: Art-Net, sACN,
RDM (over Art-Net), DMX over a USB interface, timecode and general network
checks.  Runs on a laptop, opens its screen in your browser.

    python shownet_tester.py            start, open the browser
    python shownet_tester.py --demo     start with a simulated rig (no hardware)
    python shownet_tester.py --lan      also allow other devices on the network
                                        (phone/tablet) to open the screen

Needs Python 3.8 or newer.  No packages required.  Optional: "pyserial"
(pip install pyserial) to use a USB DMX interface.
"""
import argparse
import bisect
import collections
import concurrent.futures
import gzip
import ipaddress
import json
import math
import os
import platform
import re
import selectors
import socket
import struct
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

try:
    import serial                      # type: ignore
    import serial.tools.list_ports     # type: ignore
    HAVE_SERIAL = True
except Exception:                      # pyserial is optional
    HAVE_SERIAL = False

APP_NAME = "ShowNet Tester"
VERSION = "1.1"
IS_WIN = platform.system() == "Windows"
IS_MAC = platform.system() == "Darwin"
NO_WINDOW = 0x08000000 if IS_WIN else 0

UI_HTML = None  # @@UI@@  (filled in by the build step; otherwise read from ui.html)

# ----------------------------------------------------------------------------
# Protocol constants
# ----------------------------------------------------------------------------
ARTNET_PORT = 6454
SACN_PORT = 5568
ARTNET_ID = b"Art-Net\x00"
OP_POLL, OP_POLLREPLY, OP_DMX, OP_SYNC = 0x2000, 0x2100, 0x5000, 0x5200
OP_TODREQ, OP_TODDATA, OP_TODCTRL, OP_RDM = 0x8000, 0x8100, 0x8200, 0x8300
OP_TIMECODE = 0x9700
OP_NAMES = {OP_POLL: "ArtPoll", OP_POLLREPLY: "ArtPollReply", OP_DMX: "ArtDmx",
            OP_SYNC: "ArtSync", OP_TODREQ: "ArtTodRequest", OP_TODDATA: "ArtTodData",
            OP_TODCTRL: "ArtTodControl", OP_RDM: "ArtRdm", OP_TIMECODE: "ArtTimeCode",
            0x6000: "ArtAddress", 0x7000: "ArtInput", 0xF800: "ArtIpProg",
            0xF900: "ArtIpProgReply", 0x9900: "ArtTrigger", 0x5100: "ArtNzs"}
MDNS_PORT, MDNS_GROUP = 5353, "224.0.0.251"
SACN_ID = b"ASC-E1.17\x00\x00\x00"
SACN_DISCOVERY_UNIVERSE = 64214

TC_TYPES = [  # Art-Net timecode types
    {"id": 0, "name": "Film 24", "fps": 24, "real": 24.0, "df": False},
    {"id": 1, "name": "EBU 25", "fps": 25, "real": 25.0, "df": False},
    {"id": 2, "name": "29.97 drop-frame", "fps": 30, "real": 30000 / 1001.0, "df": True},
    {"id": 3, "name": "SMPTE 30", "fps": 30, "real": 30.0, "df": False},
]

# Passive protocol detector: what to listen for.  (name, ports, multicast groups, note)
DETECT = [
    ("MA-Net3", [30020], ["236.4.1.%d" % i for i in range(0, 9)],
     "grandMA3 sessions 1-2 on the default multicast base"),
    ("MA-Net2", [30000, 30001, 30002], [], "matched by port only"),
    ("HogNet", [6600], ["239.25.200.0", "239.25.200.4", "239.25.200.10"], ""),
    ("d3Net (disguise)", [5670], [], "matched by port only"),
    ("CITP", [4809], ["224.0.0.180"], "media server / visualizer discovery"),
    ("PSN (PosiStageNet)", [56565], ["236.10.10.10"], ""),
    ("KiNET", [6038], [], "matched by port only"),
    ("Dante", [8700, 8702, 8708], ["224.0.0.230", "224.0.0.231", "224.0.0.232", "224.0.0.233"],
     "control and monitoring traffic"),
    # Video, projection and LED.  Names with no port are recognized inside another entry's packets.
    ("Barco", [], [], "a device whose mDNS or AMX announcement says Barco"),
    ("Christie", [], [], "a device whose mDNS or AMX announcement says Christie"),
    ("Christie Spyder", [11116, 11118], ["239.192.25.25"],
     "commands by their header, status events by port only"),
    ("PJLink", [4352], [], "projector search and status notices, any brand"),
    ("Epson ESC/VP.net", [3629], [], "projector search; the sender can be the control computer"),
    ("Sony projector", [53862], [], "SDAP announcement about every 30 s, if switched on in the projector"),
    ("NovaStar LED", [3800], [], "controller search; the sender is usually the control computer"),
    ("WATCHOUT 7", [3011, 3012], ["239.2.2.2"], "node discovery, matched by port only"),
    ("PIXERA", [28018, 21565, 30242], ["224.0.2.20", "224.0.2.21", "224.0.0.242"],
     "client, multi-user and Hub discovery, matched by port only"),
    ("Blackmagic", [], [], "ATEM, HyperDeck, Videohub and other Blackmagic gear, by its mDNS announcement"),
    ("NDI", [], [], "seen in mDNS announcements"),
    ("OMT", [], [], "Open Media Transport sources, by their mDNS announcement"),
    ("NMOS", [], [], "ST 2110 and other IP media gear, by its mDNS announcement"),
    ("SAP stream list", [9875], ["224.2.127.254", "239.255.255.255"],
     "announcements naming multicast video or audio streams"),
    ("Sony PTZ camera setup", [52380], [], "search and replies of Sony's camera IP setting tool"),
    ("ONVIF camera", [3702], ["239.255.255.250"], "camera announcements, and software searching for cameras"),
    ("Q-SYS", [2467, 2468, 2469, 2470], ["224.0.23.175"],
     "discovery by Q-SYS video, audio and control gear, matched by port only"),
    ("AMX beacon", [9131], ["239.255.250.250"], "projectors and other AV gear announcing make and model"),
    # Laser
    ("Pangolin BEYOND", [16062], [], "remote commands on the usual port, matched by port only"),
    ("Pangolin FB4 (unconfirmed)", [9022], [],
     "port from one user report, not from Pangolin; matched by port only"),
    ("IDN laser (ILDA)", [7255], [], "ILDA Digital Network"),
    ("Ether Dream laser", [7654], [], "status broadcast, matched by port and packet length"),
    ("PTP clock", [319, 320], ["224.0.1.129"], "Dante / AES67 / ST 2110 clocking"),
    ("mDNS", [5353], ["224.0.0.251"], "NDI, Dante and others announce here"),
]

# Brands recognized by name inside mDNS answers and AMX beacons.
VENDOR_NAMES = {                       # "barcode" and "Christie's laptop" are not the brands
    "Barco": re.compile(rb"(?<![a-z])barco(?!de)", re.I),
    "Christie": re.compile(rb"(?<![a-z])christie(?!'?s)", re.I),
}
# Service types looked for in mDNS answers, written as they appear in the packet (lower case).
MDNS_SERVICES = {
    "Blackmagic": [(b"_switcher_ctrl", "ATEM"), (b"_videohub", "Videohub"),       # an ATEM also lists
                   (b"_hyperdeck_ctrl", "HyperDeck"), (b"_blackmagic", "device")],  # _hyperdeck_ctrl
    "OMT": [(b"\x04_omt\x04_tcp", "source")],
    "NMOS": [(b"_nmos-node", "node"), (b"_nmos-regist", "registry"), (b"_nmos-query", "query service")],
}
PJLINK_NOTICES = {b"SRCH": "search for projectors", b"ACKN": "projector answering a search",
                  b"LKUP": "projector connected", b"ERST": "error status", b"POWR": "power status",
                  b"INPT": "input changed"}
IDN_COMMANDS = {0x08: "ping request", 0x09: "ping response", 0x0C: "client group request",
                0x0D: "client group response", 0x10: "scan request", 0x11: "scan response",
                0x12: "service map request", 0x13: "service map response",
                0x20: "service parameters request", 0x21: "service parameters response",
                0x22: "unit parameters request", 0x23: "unit parameters response",
                0x28: "link parameters request", 0x29: "link parameters response",
                0x40: "laser data", 0x41: "laser data, acknowledge asked", 0x44: "close",
                0x45: "close, acknowledge asked", 0x46: "abort", 0x47: "acknowledge"}


def _text(b):
    return "".join(c if c.isprintable() else " " for c in b.decode("latin-1")).strip()


def _sig_spyder(d, port):
    if port == 11118:
        return "status event"
    return "command " + _text(d[10:50]) if d[:10] == b"spyder\0\0\0\0" else None


def _sig_pjlink(d, port):
    return PJLINK_NOTICES.get(d[2:6]) if d[:2] == b"%2" else None


def _sig_epson(d, port):
    if len(d) < 16 or d[:10] != b"ESC/VP.net":
        return None
    return {1: "HELLO (search)", 2: "PASSWORD", 3: "CONNECT"}.get(d[11], "type %d" % d[11])


def _sig_sony(d, port):
    # "DA", version 1, category 0x0A (projector), community (4), product name (12), serial (4), ...
    return _text(d[8:20].split(b"\0")[0]) if len(d) >= 24 and d[:4] == b"DA\x01\x0a" else None


def _sig_novastar(d, port):
    return {b"rqProMI:": "search for controllers", b"rpProMI:": "controller answering"}.get(d[:8])


def _sig_amx(d, port):
    if d[:4] != b"AMXB":
        return None
    f = {k.lower(): v for k, v in re.findall(rb"<-?([\w-]+)=([^>]*)>", d)}
    return _text(b" ".join(f[k] for k in (b"make", b"model") if k in f))[:60]


def _sig_idn(d, port):
    return IDN_COMMANDS.get(d[0]) if len(d) >= 4 else None


def _sig_etherdream(d, port):
    return "DAC status" if len(d) == 36 else None


def _sig_sap(d, port):
    if len(d) < 8 or d[0] >> 5 != 1:
        return None
    if d[0] & 0x03:
        return "encrypted or compressed announcement"
    sdp = d[(20 if d[0] & 0x10 else 8) + 4 * d[1]:]
    i = sdp.find(b"v=0")
    if i < 0:                                               # a deletion may carry only the "o=" line
        return "stream removed" if d[0] & 0x04 else None
    name = re.search(rb"^s=([^\r\n]*)", sdp[i:], re.M)
    kinds = sorted({k.decode() for k in re.findall(rb"^m=(\w+)", sdp[i:], re.M)})
    what = "stream removed" if d[0] & 0x04 else "/".join(kinds) or "stream"
    return (what + ": " + _text(name.group(1) if name else b""))[:80]


def _sig_sonyptz(d, port):
    if d[:1] != b"\x02":
        return None
    return {b"ENQ": "search for cameras", b"MAC": "camera details or new settings",
            b"ACK": "settings accepted", b"NAK": "settings refused"}.get(d[1:4])


def _sig_onvif(d, port):
    if b"onvif.org" not in d and b"NetworkVideoTransmitter" not in d:
        return None
    for tag, what in ((b"ProbeMatches", "camera answering"), (b"Hello", "camera joined"),
                      (b"Bye", "camera left"), (b"Probe", "search for cameras")):
        if re.search(rb"<(\w+:)?" + tag + rb"[\s>]", d):
            return what
    return "discovery"


# Where a protocol has a recognizable packet, the port alone is not enough: each function
# returns a short description, or None when the packet is something else on the same port.
SIGNATURES = {
    "Christie Spyder": _sig_spyder, "PJLink": _sig_pjlink, "Epson ESC/VP.net": _sig_epson,
    "Sony projector": _sig_sony, "NovaStar LED": _sig_novastar, "AMX beacon": _sig_amx,
    "SAP stream list": _sig_sap, "Sony PTZ camera setup": _sig_sonyptz, "ONVIF camera": _sig_onvif,
    "IDN laser (ILDA)": _sig_idn, "Ether Dream laser": _sig_etherdream,
}

RDM_PIDS = {
    0x0001: "DISC_UNIQUE_BRANCH", 0x0002: "DISC_MUTE", 0x0003: "DISC_UN_MUTE",
    0x0010: "PROXIED_DEVICES", 0x0015: "COMMS_STATUS", 0x0020: "QUEUED_MESSAGE",
    0x0030: "STATUS_MESSAGES", 0x0050: "SUPPORTED_PARAMETERS", 0x0051: "PARAMETER_DESCRIPTION",
    0x0060: "DEVICE_INFO", 0x0070: "PRODUCT_DETAIL_ID_LIST", 0x0080: "DEVICE_MODEL_DESCRIPTION",
    0x0081: "MANUFACTURER_LABEL", 0x0082: "DEVICE_LABEL", 0x0090: "FACTORY_DEFAULTS",
    0x00C0: "SOFTWARE_VERSION_LABEL", 0x00C1: "BOOT_SOFTWARE_VERSION_ID",
    0x00E0: "DMX_PERSONALITY", 0x00E1: "DMX_PERSONALITY_DESCRIPTION", 0x00F0: "DMX_START_ADDRESS",
    0x0120: "SLOT_INFO", 0x0121: "SLOT_DESCRIPTION", 0x0122: "DEFAULT_SLOT_VALUE",
    0x0200: "SENSOR_DEFINITION", 0x0201: "SENSOR_VALUE", 0x0202: "RECORD_SENSORS",
    0x0400: "DEVICE_HOURS", 0x0401: "LAMP_HOURS", 0x0402: "LAMP_STRIKES", 0x0403: "LAMP_STATE",
    0x0404: "LAMP_ON_MODE", 0x0405: "DEVICE_POWER_CYCLES", 0x0500: "DISPLAY_INVERT",
    0x0501: "DISPLAY_LEVEL", 0x0600: "PAN_INVERT", 0x0601: "TILT_INVERT", 0x0602: "PAN_TILT_SWAP",
    0x0603: "REAL_TIME_CLOCK", 0x1000: "IDENTIFY_DEVICE", 0x1001: "RESET_DEVICE",
    0x1010: "POWER_STATE", 0x1020: "PERFORM_SELFTEST", 0x1030: "CAPTURE_PRESET",
    0x1031: "PRESET_PLAYBACK",
}
RDM_CC = {0x10: "DISC", 0x11: "DISC_RESP", 0x20: "GET", 0x21: "GET_RESP", 0x30: "SET", 0x31: "SET_RESP"}
RDM_NACK = {0: "unknown PID", 1: "format error", 2: "hardware fault", 3: "proxy reject",
            4: "write protected", 5: "unsupported command class", 6: "data out of range",
            7: "buffer full", 8: "packet size unsupported", 9: "sub-device out of range",
            10: "proxy buffer full"}
RDM_UNITS = {0x00: "", 0x01: "°C", 0x02: "V DC", 0x03: "V AC pk", 0x04: "V AC rms", 0x05: "A DC",
             0x06: "A pk", 0x07: "A rms", 0x08: "Hz", 0x09: "Ω", 0x0A: "W", 0x0B: "kg",
             0x0C: "m", 0x0D: "m²", 0x0E: "m³", 0x0F: "kg/m³", 0x10: "m/s", 0x11: "m/s²",
             0x12: "N", 0x13: "J", 0x14: "Pa", 0x15: "s", 0x16: "°", 0x17: "sr", 0x18: "cd",
             0x19: "lm", 0x1A: "lx", 0x1B: "IRE", 0x1C: "byte"}
RDM_PREFIX = {0x00: 1, 0x01: 1e-1, 0x02: 1e-2, 0x03: 1e-3, 0x04: 1e-6, 0x05: 1e-9,
              0x11: 1e1, 0x12: 1e2, 0x13: 1e3, 0x14: 1e6, 0x15: 1e9}

DEFAULT_SETTINGS = {
    "iface_ip": "",
    "net_rate": 40,
    "sacn_from": 1,
    "sacn_to": 16,
    "poll_reply": False,
    "art_sub_from": 0,
    "art_sub_to": 3,
    "show_own": False,
    "auto_poll": False,
    "source_name": APP_NAME,
    "watch_ports": [],
    "usb_rate": 40,
    "cid": "",
}


def clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def to_int(v, default=0):
    try:
        if isinstance(v, str) and v.lower().startswith("0x"):
            return int(v, 16)
        return int(v)
    except Exception:
        return default


def port_free(port):
    """True when no other program on this computer is bound to this UDP port."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def need_ip(text):
    """Return a clean dotted IPv4 address or raise a readable error."""
    t = str(text or "").strip()
    try:
        return str(ipaddress.IPv4Address(t))
    except Exception:
        raise ValueError("That is not an IP address: %s" % (t[:40] or "(empty)"))


def run_cmd(args, timeout=4.0):
    """Run a system command (never through a shell) and return its text output."""
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
        out = p.stdout or b""
        for enc in ("utf-8", "cp437", "latin-1"):
            try:
                return p.returncode, out.decode(enc)
            except Exception:
                continue
        return p.returncode, ""
    except Exception:
        return -1, ""


# ----------------------------------------------------------------------------
# Network interfaces
# ----------------------------------------------------------------------------
def list_interfaces():
    """Best-effort list of IPv4 interfaces: [{name, ip, mask, bcast}] without extra packages."""
    found = []

    def add(name, ip, mask):
        try:
            net = ipaddress.IPv4Network("%s/%s" % (ip, mask), strict=False)
        except Exception:
            return
        if any(f["ip"] == ip for f in found):
            return
        found.append({"name": name.strip() or "interface", "ip": ip,
                      "mask": str(net.netmask), "prefix": net.prefixlen,
                      "bcast": str(net.broadcast_address), "network": str(net.network_address)})

    ipre = r"(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})"
    if IS_WIN:
        rc, out = run_cmd(["ipconfig"])
        name, pending = "", None
        for line in out.splitlines():
            if line and not line[0].isspace() and line.rstrip().endswith(":"):
                name, pending = line.rstrip().rstrip(":"), None
                name = re.sub(r"^(Ethernet adapter|Wireless LAN adapter|Unknown adapter)\s+", "", name)
                continue
            m = re.search(ipre, line)
            if not m:
                continue
            if "IPv4" in line or "IP Address" in line or "Autoconfiguration" in line:
                pending = m.group(1)
            elif pending and re.match(r"255\.|254\.|252\.|248\.|240\.|224\.|192\.|128\.", m.group(1)):
                add(name, pending, m.group(1))
                pending = None
    elif IS_MAC:
        rc, out = run_cmd(["ifconfig"])
        name = ""
        for line in out.splitlines():
            if line and not line[0].isspace():
                name = line.split(":")[0]
            m = re.search(r"inet " + ipre + r" netmask (0x[0-9a-fA-F]+)", line)
            if m:
                mask = str(ipaddress.IPv4Address(int(m.group(2), 16)))
                add(name, m.group(1), mask)
    else:
        rc, out = run_cmd(["ip", "-o", "-4", "addr", "show"])
        for line in out.splitlines():
            m = re.search(r"^\d+:\s+(\S+)\s+inet " + ipre + r"/(\d+)", line)
            if m:
                add(m.group(1), m.group(2), str(ipaddress.IPv4Network("0.0.0.0/" + m.group(3)).netmask))
    # Fallbacks: hostname lookup and the default-route trick, assuming /24.
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not ip.startswith("127."):
                add("network", ip, "255.255.255.0")
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        if not ip.startswith("127.") and ip != "0.0.0.0":
            add("default route", ip, "255.255.255.0")
    except Exception:
        pass
    add("loopback (this computer only)", "127.0.0.1", "255.0.0.0")
    # Real adapters first, link-local and loopback last.
    # (Adapters in the usual lighting ranges, 2.x.x.x and 10.x.x.x, are offered first.)
    found.sort(key=lambda f: (f["ip"].startswith("127."), f["ip"].startswith("169.254."),
                              not f["ip"].startswith(("2.", "10.")), f["ip"]))
    return found


# ----------------------------------------------------------------------------
# Timecode helpers
# ----------------------------------------------------------------------------
def tc_to_frames(h, m, s, f, fps, df):
    total = fps * (3600 * h + 60 * m + s) + f
    if df:
        mins = 60 * h + m
        total -= 2 * (mins - mins // 10)
    return total


def frames_to_tc(n, fps, df):
    n = int(n)
    if df:
        d, mm = divmod(n, 17982)
        n += 18 * d + (2 * ((mm - 2) // 1798) if mm >= 2 else 0)
    f = n % fps
    s = (n // fps) % 60
    m = (n // (fps * 60)) % 60
    h = (n // (fps * 3600)) % 24
    return h, m, s, f


def parse_tc(text):
    parts = [to_int(p) for p in re.split(r"[:;.]", str(text).strip()) if p != ""]
    while len(parts) < 4:
        parts.insert(0, 0)
    return parts[-4], parts[-3], parts[-2], parts[-1]


# ----------------------------------------------------------------------------
# Packet builders / parsers
# ----------------------------------------------------------------------------
def art_header(op):
    return ARTNET_ID + struct.pack("<H", op) + b"\x00\x0e"


def build_artdmx(universe, seq, data):
    n = len(data)
    if n % 2:
        data = bytes(data) + b"\x00"
        n += 1
    return (art_header(OP_DMX) + bytes([seq & 0xFF, 0, universe & 0xFF, (universe >> 8) & 0x7F])
            + struct.pack(">H", n) + bytes(data))


def build_artpoll():
    return art_header(OP_POLL) + bytes([0x00, 0x00])


def build_arttimecode(h, m, s, f, tc_type):
    return art_header(OP_TIMECODE) + bytes([0, 0, f, s, m, h, tc_type])


def build_arttodrequest(universe):
    return (art_header(OP_TODREQ) + bytes(2) + bytes(7)
            + bytes([(universe >> 8) & 0x7F, 0x00, 1, universe & 0xFF]))


def build_arttodcontrol(universe, flush=True):
    return (art_header(OP_TODCTRL) + bytes(2) + bytes(7)
            + bytes([(universe >> 8) & 0x7F, 0x01 if flush else 0x00, universe & 0xFF]))


def build_artrdm(universe, rdm_packet):
    """rdm_packet is the full RDM message including the 0xCC start code (which Art-Net omits)."""
    return (art_header(OP_RDM) + bytes([0x01, 0x00]) + bytes(7)
            + bytes([(universe >> 8) & 0x7F, 0x00, universe & 0xFF]) + bytes(rdm_packet[1:]))


def build_arttoddata(universe, uids, port=1):
    out = bytearray(art_header(OP_TODDATA))
    out += bytes([0x01, port]) + bytes(6) + bytes([1, (universe >> 8) & 0x7F, 0x00, universe & 0xFF])
    out += struct.pack(">H", len(uids)) + bytes([0, len(uids)])
    for u in uids:
        out += u
    return bytes(out)


def build_pollreply(ip, short, long_name, universes, bind_index=1, mac=b"\0" * 6, rdm=False,
                    report="#0001 [0000] OK"):
    """One ArtPollReply advertising up to 4 output universes that share a net/sub-net."""
    b = bytearray(239)
    b[0:8] = ARTNET_ID
    b[8:10] = struct.pack("<H", OP_POLLREPLY)
    b[10:14] = socket.inet_aton(ip)
    b[14:16] = struct.pack("<H", ARTNET_PORT)
    b[16:18] = bytes([0, 1])
    first = universes[0] if universes else 0
    b[18] = (first >> 8) & 0x7F
    b[19] = (first >> 4) & 0x0F
    b[20:22] = bytes([0x00, 0xFF])
    b[23] = 0xD2 if rdm else 0xD0
    b[24:26] = bytes([0xF0, 0x7F])
    b[26:26 + 17] = short.encode("ascii", "replace")[:17].ljust(17, b"\0")
    b[44:44 + 63] = long_name.encode("ascii", "replace")[:63].ljust(63, b"\0")
    rep = report.encode("ascii", "replace")[:63]
    b[108:108 + len(rep)] = rep
    n = min(4, len(universes))
    b[172:174] = bytes([0, n])
    for i in range(n):
        b[174 + i] = 0x80          # port can output DMX from Art-Net
        b[182 + i] = 0x80          # data is being transmitted
        b[190 + i] = universes[i] & 0x0F
    b[200] = 0x00
    b[201:207] = mac
    b[207:211] = socket.inet_aton(ip)
    b[211] = bind_index
    b[212] = 0x08
    return bytes(b)


def parse_pollreply(d):
    def cstr(a, n):
        return d[a:a + n].split(b"\0")[0].decode("latin-1", "replace").strip() if len(d) >= a + 1 else ""
    r = {"ip": socket.inet_ntoa(d[10:14]) if len(d) >= 14 else "",
         "firmware": "%d.%d" % (d[16], d[17]) if len(d) >= 18 else "",
         "net": d[18] if len(d) > 18 else 0, "sub": d[19] if len(d) > 19 else 0,
         "oem": "%02X%02X" % (d[20], d[21]) if len(d) > 21 else "",
         "esta": "%02X%02X" % (d[25], d[24]) if len(d) > 25 else "",
         "short": cstr(26, 18), "long": cstr(44, 64), "report": cstr(108, 64),
         "ports": [], "mac": "", "bind_index": d[211] if len(d) > 211 else 0,
         "rdm": bool(len(d) > 23 and d[23] & 0x02),
         "style": d[200] if len(d) > 200 else 0}
    nports = min(4, d[173]) if len(d) > 173 else 0
    for i in range(nports):
        if len(d) < 194:
            break
        ptype = d[174 + i]
        base = (r["net"] << 8) | (r["sub"] << 4)
        if ptype & 0x80:
            r["ports"].append({"dir": "out", "universe": base | (d[190 + i] & 0x0F),
                               "active": bool(d[182 + i] & 0x80)})
        if ptype & 0x40:
            r["ports"].append({"dir": "in", "universe": base | (d[186 + i] & 0x0F),
                               "active": bool(d[178 + i] & 0x80)})
    if len(d) >= 207:
        mac = d[201:207]
        if any(mac):
            r["mac"] = ":".join("%02x" % x for x in mac)
    return r


def build_sacn(cid, name, universe, seq, priority, data, terminate=False):
    n = len(data)
    total = 126 + n
    p = bytearray(total)
    p[0:4] = b"\x00\x10\x00\x00"
    p[4:16] = SACN_ID
    p[16:18] = struct.pack(">H", 0x7000 | (total - 16))
    p[18:22] = struct.pack(">I", 4)
    p[22:38] = cid
    p[38:40] = struct.pack(">H", 0x7000 | (total - 38))
    p[40:44] = struct.pack(">I", 2)
    p[44:108] = name.encode("utf-8", "replace")[:63].ljust(64, b"\0")
    p[108] = clamp(priority, 0, 200)
    p[111] = seq & 0xFF
    p[112] = 0x40 if terminate else 0x00
    p[113:115] = struct.pack(">H", universe)
    p[115:117] = struct.pack(">H", 0x7000 | (total - 115))
    p[117] = 0x02
    p[118] = 0xA1
    p[121:123] = b"\x00\x01"
    p[123:125] = struct.pack(">H", n + 1)
    p[125] = 0x00
    p[126:] = data
    return bytes(p)


def build_sacn_discovery(cid, name, universes):
    universes = sorted(universes)[:512]
    total = 120 + 2 * len(universes)
    p = bytearray(total)
    p[0:4] = b"\x00\x10\x00\x00"
    p[4:16] = SACN_ID
    p[16:18] = struct.pack(">H", 0x7000 | (total - 16))
    p[18:22] = struct.pack(">I", 8)
    p[22:38] = cid
    p[38:40] = struct.pack(">H", 0x7000 | (total - 38))
    p[40:44] = struct.pack(">I", 2)
    p[44:108] = name.encode("utf-8", "replace")[:63].ljust(64, b"\0")
    p[112:114] = struct.pack(">H", 0x7000 | (total - 112))
    p[114:118] = struct.pack(">I", 1)
    for i, u in enumerate(universes):
        p[120 + 2 * i:122 + 2 * i] = struct.pack(">H", u)
    return bytes(p)


def sacn_group(universe):
    return "239.255.%d.%d" % ((universe >> 8) & 0xFF, universe & 0xFF)


def uid_str(u):
    return "%02X%02X:%02X%02X%02X%02X" % tuple(u)


def uid_bytes(s):
    h = re.sub(r"[^0-9a-fA-F]", "", s)
    return bytes.fromhex(h.rjust(12, "0")[:12])


def build_rdm(dest, src, tn, cc, pid, pd=b"", sub=0, port_id=1):
    body = (bytes([0xCC, 0x01, 24 + len(pd)]) + dest + src
            + bytes([tn & 0xFF, port_id, 0, (sub >> 8) & 0xFF, sub & 0xFF, cc,
                     (pid >> 8) & 0xFF, pid & 0xFF, len(pd)]) + bytes(pd))
    return body + struct.pack(">H", sum(body) & 0xFFFF)


def parse_rdm(body):
    """Parse an RDM message as carried in ArtRdm (starts at the 0x01 sub-start code)."""
    if len(body) < 23 or body[0] != 0x01:
        return None
    pdl = body[22]
    r = {"dest": bytes(body[2:8]), "src": bytes(body[8:14]), "tn": body[14], "rtype": body[15],
         "count": body[16], "sub": (body[17] << 8) | body[18], "cc": body[19],
         "pid": (body[20] << 8) | body[21], "pd": bytes(body[23:23 + pdl])}
    want = (0xCC + sum(body[:23 + pdl])) & 0xFFFF
    got = struct.unpack(">H", body[23 + pdl:25 + pdl])[0] if len(body) >= 25 + pdl else None
    r["checksum_ok"] = (got == want)
    return r


# ----------------------------------------------------------------------------
# A received universe
# ----------------------------------------------------------------------------
class Stream:
    def __init__(self, proto, uni):
        self.proto, self.uni = proto, uni
        self.data = bytes(512)
        self.slots = 0
        self.packets = 0
        self.alt_sc = 0
        self.last = 0.0
        self.last_pc = None
        self.times = collections.deque(maxlen=600)
        self.intervals = collections.deque(maxlen=240)
        self.imin = None
        self.imax = None
        self.isum = 0.0
        self.isq = 0.0
        self.icount = 0
        self.sources = {}
        self.seq_err = 0
        self.watch_until = 0.0
        self.fl_min = None
        self.fl_max = None
        self.fl_cnt = None

    @property
    def key(self):
        return "%s:%d" % (self.proto, self.uni)

    def update(self, payload, ip, seq, name="", priority=None, cid=""):
        now = time.time()
        pc = time.perf_counter()
        src = self.sources.get(ip)
        if src is None:
            src = self.sources[ip] = {"ip": ip, "name": name, "priority": priority, "cid": cid,
                                      "packets": 0, "last": now, "seq": None}
        else:
            if seq is not None and src["seq"] is not None:
                if self.proto == "artnet":
                    exp = src["seq"] + 1 if src["seq"] < 255 else 1
                    bad = seq != 0 and src["seq"] != 0 and seq != exp
                else:
                    bad = seq != ((src["seq"] + 1) & 0xFF)
                if bad and now - src["last"] < 2.0:
                    self.seq_err += 1
        src["seq"] = seq
        src["packets"] += 1
        src["last"] = now
        if name:
            src["name"] = name
        if priority is not None:
            src["priority"] = priority
        if self.last_pc is not None and now - self.last < 2.5:
            dt = (pc - self.last_pc) * 1000.0
            self.intervals.append(dt)
            self.imin = dt if self.imin is None else min(self.imin, dt)
            self.imax = dt if self.imax is None else max(self.imax, dt)
            self.isum += dt
            self.isq += dt * dt
            self.icount += 1
        self.last_pc = pc
        self.times.append(pc)
        self.last = now
        self.packets += 1
        self.slots = len(payload)
        new = bytes(payload) + bytes(512 - len(payload)) if len(payload) < 512 else bytes(payload[:512])
        if now < self.watch_until and new != self.data:
            if self.fl_min is None:
                self.fl_min, self.fl_max = bytearray(self.data), bytearray(self.data)
                self.fl_cnt = [0] * 512
            old, mn, mx, cnt = self.data, self.fl_min, self.fl_max, self.fl_cnt
            for i in range(512):
                v = new[i]
                if v != old[i]:
                    cnt[i] += 1
                    if v < mn[i]:
                        mn[i] = v
                    if v > mx[i]:
                        mx[i] = v
        self.data = new

    def fps(self):
        pc = time.perf_counter()
        n = 0
        for t in reversed(list(self.times)):
            if pc - t > 1.0:
                break
            n += 1
        return n

    def active(self, now=None):
        return ((now or time.time()) - self.last) < 2.5

    def label(self):
        if self.proto == "artnet":
            return "%d.%d.%d" % ((self.uni >> 8) & 0x7F, (self.uni >> 4) & 0xF, self.uni & 0xF)
        if self.proto == "sacn":
            return sacn_group(self.uni)
        return "USB interface"

    def summary(self):
        now = time.time()
        srcs = [{"ip": s["ip"], "name": s["name"], "priority": s["priority"], "packets": s["packets"],
                 "age": round(now - s["last"], 1)} for s in list(self.sources.values())]
        live = sum(1 for s in srcs if s["age"] < 2.5)
        return {"key": self.key, "proto": self.proto, "uni": self.uni, "label": self.label(),
                "active": self.active(now), "packets": self.packets, "fps": self.fps(),
                "age": round(now - self.last, 1), "sources": srcs, "multi": live > 1,
                "slots": self.slots, "seq_err": self.seq_err}

    def timing(self):
        s = self.summary()
        n = self.icount
        avg = self.isum / n if n else None
        jit = math.sqrt(max(0.0, self.isq / n - avg * avg)) if n else None
        s.update({"interval_min": self.imin, "interval_max": self.imax, "interval_avg": avg,
                  "jitter": jit, "intervals": [round(x, 2) for x in list(self.intervals)],
                  "alt_start_codes": self.alt_sc})
        return s

    def reset_stats(self):
        self.intervals.clear()
        self.imin = self.imax = None
        self.isum = self.isq = 0.0
        self.icount = 0
        self.seq_err = 0


# ----------------------------------------------------------------------------
# USB DMX (optional, needs pyserial)
# ----------------------------------------------------------------------------
class UsbDmx:
    """Enttec DMX USB Pro compatible widgets (send + receive) and Open DMX / FTDI cables (send)."""

    def __init__(self, engine):
        self.eng = engine
        self.ser = None
        self.port = ""
        self.driver = "pro"
        self.mode = "out"
        self.frame = bytes(512)
        self.sending = False
        self.error = ""
        self.sent = 0
        self.thread = None
        self.stop_flag = False

    def ports(self):
        if not HAVE_SERIAL:
            return []
        try:
            return [{"port": p.device, "desc": p.description or "", "maker": p.manufacturer or ""}
                    for p in serial.tools.list_ports.comports()]
        except Exception:
            return []

    def open(self, port, driver, mode):
        self.close()
        if not HAVE_SERIAL:
            self.error = "pyserial is not installed. Run: pip install pyserial"
            return False
        try:
            if driver == "open":
                self.ser = serial.Serial(port, baudrate=250000, bytesize=8, parity="N", stopbits=2,
                                         timeout=0.2, write_timeout=0.5)
                mode = "out"
            else:
                self.ser = serial.Serial(port, baudrate=57600, timeout=0.2, write_timeout=0.5)
                if mode == "in":
                    self.ser.write(b"\x7e\x08\x01\x00\x00\xe7")   # receive, report every packet
        except Exception as e:
            self.ser = None
            self.error = "Could not open %s: %s" % (port, e)
            return False
        self.port, self.driver, self.mode, self.error = port, driver, mode, ""
        self.stop_flag = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return True

    def close(self):
        self.stop_flag = True
        t = self.thread
        if t and t is not threading.current_thread():
            t.join(timeout=1.0)
        try:
            if self.ser:
                self.ser.close()
        except Exception:
            pass
        self.ser, self.thread, self.sending = None, None, False

    def _run(self):
        try:
            if self.mode == "in":
                self._read_loop()
            else:
                self._write_loop()
        except Exception as e:
            self.error = "USB DMX stopped: %s" % e
        try:
            if self.ser:
                self.ser.close()
        except Exception:
            pass
        self.ser = None
        self.sending = False

    def _write_loop(self):
        nxt = time.perf_counter()
        while not self.stop_flag:
            rate = clamp(to_int(self.eng.settings.get("usb_rate"), 40), 1, 44)
            nxt += 1.0 / rate
            d = nxt - time.perf_counter()
            if d > 0:
                time.sleep(d)
            else:
                nxt = time.perf_counter()
            if not self.sending:
                continue
            frame = self.frame
            if self.driver == "open":
                self.ser.break_condition = True
                time.sleep(0.0002)
                self.ser.break_condition = False
                time.sleep(0.00002)
                self.ser.write(b"\x00" + frame)
                self.ser.flush()
            else:
                self.ser.write(b"\x7e\x06" + struct.pack("<H", 513) + b"\x00" + frame + b"\xe7")
            self.sent += 1

    def _read_loop(self):
        buf = bytearray()
        while not self.stop_flag:
            chunk = self.ser.read(600)
            if not chunk:
                continue
            buf += chunk
            while True:
                i = buf.find(b"\x7e")
                if i < 0:
                    buf.clear()
                    break
                if i:
                    del buf[:i]
                if len(buf) < 5:
                    break
                label, ln = buf[1], buf[2] | (buf[3] << 8)
                if ln > 600:
                    del buf[:1]
                    continue
                if len(buf) < 5 + ln:
                    break
                body, end = bytes(buf[4:4 + ln]), buf[4 + ln]
                del buf[:5 + ln]
                if end != 0xE7:
                    continue
                if label == 5 and ln >= 2 and body[1] == 0x00:
                    self.eng.on_usb_dmx(body[2:])

    def status(self):
        return {"have_serial": HAVE_SERIAL, "open": self.ser is not None, "port": self.port,
                "driver": self.driver, "mode": self.mode, "error": self.error, "sent": self.sent,
                "sending": self.sending}
