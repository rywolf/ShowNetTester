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

UI_HTML = None  # the screen (HTML) is defined at the bottom of this file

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


# ----------------------------------------------------------------------------
# RDM controller (RDM carried over Art-Net through a node)
# ----------------------------------------------------------------------------
class RdmController:
    def __init__(self, engine):
        self.eng = engine
        self.lock = threading.RLock()
        self.uid = bytes([0x7F, 0xF0]) + os.urandom(4)      # prototyping manufacturer range
        self.tn = 0
        self.pending = {}
        self.tod = {}            # (ip, universe) -> {"uids": set, "last": t}
        self.devs = {}           # uid hex -> device dict
        self.log = collections.deque(maxlen=400)
        self.log_seq = 0
        self.busy = ""

    # -- logging ------------------------------------------------------------
    def _log(self, direction, ip, universe, msg):
        self.log_seq += 1
        self.log.append({"n": self.log_seq, "t": time.time(), "dir": direction, "ip": ip,
                         "universe": universe, "cc": RDM_CC.get(msg["cc"], "%02X" % msg["cc"]),
                         "pid": "%04X" % msg["pid"], "pidname": RDM_PIDS.get(msg["pid"], ""),
                         "src": uid_str(msg["src"]), "dest": uid_str(msg["dest"]),
                         "tn": msg["tn"], "rtype": msg["rtype"], "pd": msg["pd"].hex(),
                         "ok": msg.get("checksum_ok", True)})

    # -- incoming Art-Net ---------------------------------------------------
    def on_toddata(self, d, ip):
        if len(d) < 28:
            return
        universe = ((d[21] & 0x7F) << 8) | d[23]
        count = d[27]
        block = d[26]
        with self.lock:
            entry = self.tod.setdefault((ip, universe), {"uids": set(), "last": 0, "total": 0})
            if block == 0 and d[22] == 0x00 and entry.get("fresh"):
                entry["uids"] = set()
            entry["fresh"] = False
            for i in range(count):
                u = bytes(d[28 + 6 * i:34 + 6 * i])
                if len(u) == 6:
                    entry["uids"].add(u)
            entry["total"] = (d[24] << 8) | d[25]
            entry["last"] = time.time()
            for u in entry["uids"]:
                h = u.hex()
                if h not in self.devs:
                    self.devs[h] = self._new_dev(u, ip, universe)

    def on_artrdm(self, d, ip):
        if len(d) < 24 + 23:
            return
        universe = ((d[21] & 0x7F) << 8) | d[23]
        msg = parse_rdm(d[24:])
        if not msg:
            return
        mine = msg["src"] == self.uid
        if not mine:
            self._log("rx" if msg["dest"] == self.uid else "seen", ip, universe, msg)
        if msg["cc"] in (0x21, 0x31, 0x11) and msg["dest"] == self.uid:
            with self.lock:
                slot = self.pending.get((msg["src"], msg["tn"]))
            if slot:
                slot["resp"] = msg
                slot["ev"].set()
        elif msg["cc"] in (0x20, 0x30) and self.eng.demo_rig:
            self.eng.demo_rig.on_rdm(universe, msg)

    # -- transactions -------------------------------------------------------
    def transact(self, ip, universe, uid, cc, pid, pd=b"", timeout=1.2, tries=2):
        last = {"ok": False, "status": "timeout", "pd": b""}
        for _ in range(tries):
            with self.lock:
                self.tn = (self.tn + 1) & 0xFF
                tn = self.tn
                slot = {"ev": threading.Event(), "resp": None}
                self.pending[(uid, tn)] = slot
            pkt = build_rdm(uid, self.uid, tn, cc, pid, pd)
            self._log("tx", ip, universe, parse_rdm(pkt[1:]))
            self.eng.send_art(build_artrdm(universe, pkt), ip)
            got = slot["ev"].wait(timeout)
            with self.lock:
                self.pending.pop((uid, tn), None)
            if not got:
                continue
            r = slot["resp"]
            if r["rtype"] == 0x00 or r["rtype"] == 0x03:
                return {"ok": True, "status": "ack", "pd": r["pd"]}
            if r["rtype"] == 0x02:
                code = struct.unpack(">H", r["pd"][:2])[0] if len(r["pd"]) >= 2 else -1
                return {"ok": False, "status": "nack", "pd": r["pd"],
                        "reason": RDM_NACK.get(code, "reason %d" % code)}
            if r["rtype"] == 0x01:
                wait = struct.unpack(">H", r["pd"][:2])[0] / 10.0 if len(r["pd"]) >= 2 else 0.5
                last = {"ok": False, "status": "busy", "pd": b"", "reason": "device asked for more time"}
                time.sleep(min(2.0, wait))
        return last

    def _new_dev(self, uid, ip, universe):
        return {"uid": uid_str(uid), "key": uid.hex(), "ip": ip, "universe": universe, "online": None,
                "label": "", "manufacturer": "", "model": "", "software": "", "info": None,
                "identify": None, "personalities": [], "sensors": [], "pids": [], "last": 0,
                "detail": False}

    def _dev(self, key):
        d = self.devs.get(key)
        if not d:
            raise ValueError("Unknown device")
        return d, uid_bytes(key)

    def _text(self, dev, uid, pid):
        r = self.transact(dev["ip"], dev["universe"], uid, 0x20, pid)
        return r["pd"].split(b"\0")[0].decode("latin-1", "replace") if r["ok"] else ""

    def fetch_basic(self, key):
        dev, uid = self._dev(key)
        r = self.transact(dev["ip"], dev["universe"], uid, 0x20, 0x0060)
        if not r["ok"]:
            dev["online"] = False if r["status"] == "timeout" else dev["online"]
            return dev
        pd = r["pd"]
        if len(pd) >= 19:
            dev["info"] = {"protocol": "%d.%d" % (pd[0], pd[1]),
                           "model_id": "%04X" % struct.unpack(">H", pd[2:4])[0],
                           "category": "%04X" % struct.unpack(">H", pd[4:6])[0],
                           "software_id": "%08X" % struct.unpack(">I", pd[6:10])[0],
                           "footprint": struct.unpack(">H", pd[10:12])[0],
                           "personality": pd[12], "personality_count": pd[13],
                           "address": struct.unpack(">H", pd[14:16])[0],
                           "subdevices": struct.unpack(">H", pd[16:18])[0], "sensors": pd[18]}
        dev["online"] = True
        dev["last"] = time.time()
        dev["label"] = self._text(dev, uid, 0x0082)
        dev["manufacturer"] = self._text(dev, uid, 0x0081)
        dev["model"] = self._text(dev, uid, 0x0080)
        dev["software"] = self._text(dev, uid, 0x00C0)
        r = self.transact(dev["ip"], dev["universe"], uid, 0x20, 0x1000)
        dev["identify"] = bool(r["pd"][0]) if r["ok"] and r["pd"] else None
        return dev

    def fetch_detail(self, key):
        dev, uid = self._dev(key)
        self.fetch_basic(key)
        if not dev["online"] or not dev["info"]:
            return dev
        ip, uni = dev["ip"], dev["universe"]
        r = self.transact(ip, uni, uid, 0x20, 0x0050)
        dev["pids"] = []
        if r["ok"]:
            for i in range(0, len(r["pd"]) - 1, 2):
                p = struct.unpack(">H", r["pd"][i:i + 2])[0]
                dev["pids"].append({"pid": "%04X" % p, "name": RDM_PIDS.get(p, "manufacturer specific" if p >= 0x8000 else "")})
        pers = []
        for n in range(1, min(dev["info"]["personality_count"], 32) + 1):
            r = self.transact(ip, uni, uid, 0x20, 0x00E1, bytes([n]))
            if r["ok"] and len(r["pd"]) >= 3:
                pers.append({"n": n, "footprint": struct.unpack(">H", r["pd"][1:3])[0],
                             "name": r["pd"][3:].split(b"\0")[0].decode("latin-1", "replace")})
            else:
                pers.append({"n": n, "footprint": None, "name": ""})
        dev["personalities"] = pers
        sensors = []
        for n in range(min(dev["info"]["sensors"], 16)):
            s = {"n": n, "name": "Sensor %d" % n, "unit": "", "scale": 1, "value": None,
                 "low": None, "high": None, "rmin": None, "rmax": None}
            r = self.transact(ip, uni, uid, 0x20, 0x0200, bytes([n]))
            if r["ok"] and len(r["pd"]) >= 13:
                pd = r["pd"]
                s["unit"] = RDM_UNITS.get(pd[2], "")
                s["scale"] = RDM_PREFIX.get(pd[3], 1)
                s["rmin"], s["rmax"] = struct.unpack(">hh", pd[4:8])
                s["name"] = pd[13:].split(b"\0")[0].decode("latin-1", "replace") or s["name"]
            r = self.transact(ip, uni, uid, 0x20, 0x0201, bytes([n]))
            if r["ok"] and len(r["pd"]) >= 9:
                s["value"], s["low"], s["high"], _ = struct.unpack(">hhhh", r["pd"][1:9])
            sensors.append(s)
        dev["sensors"] = sensors
        dev["detail"] = True
        return dev

    def set_param(self, key, what, value):
        dev, uid = self._dev(key)
        ip, uni = dev["ip"], dev["universe"]
        if what == "address":
            r = self.transact(ip, uni, uid, 0x30, 0x00F0, struct.pack(">H", clamp(to_int(value), 1, 512)))
        elif what == "label":
            r = self.transact(ip, uni, uid, 0x30, 0x0082, str(value).encode("latin-1", "replace")[:32])
        elif what == "personality":
            r = self.transact(ip, uni, uid, 0x30, 0x00E0, bytes([clamp(to_int(value), 1, 255)]))
        elif what == "identify":
            r = self.transact(ip, uni, uid, 0x30, 0x1000, bytes([1 if value else 0]))
        else:
            raise ValueError("Unknown parameter")
        self.fetch_basic(key)
        return {"ok": r["ok"], "status": r["status"], "reason": r.get("reason", "")}

    def raw(self, key, cc, pid, data_hex):
        dev, uid = self._dev(key)
        pd = bytes.fromhex(re.sub(r"[^0-9a-fA-F]", "", data_hex or ""))
        r = self.transact(dev["ip"], dev["universe"], uid, 0x30 if cc == "set" else 0x20, pid, pd)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in r["pd"])
        return {"ok": r["ok"], "status": r["status"], "reason": r.get("reason", ""),
                "pd": r["pd"].hex(), "text": text}

    # -- discovery ----------------------------------------------------------
    def discover(self, ip, universe, full):
        if self.busy:
            return False
        self.busy = "Starting"
        threading.Thread(target=self._discover, args=(ip, universe, full), daemon=True).start()
        return True

    def _discover(self, ip, universe, full):
        try:
            key = (ip, universe)
            with self.lock:
                entry = self.tod.setdefault(key, {"uids": set(), "last": 0, "total": 0})
                entry["fresh"] = True
                before = time.time()
            if full:
                self.busy = "Node %s is searching universe %d for RDM devices" % (ip, universe)
                self.eng.send_art(build_arttodcontrol(universe, True), ip)
                min_wait, quiet, max_wait = 2.5, 2.0, 14.0
            else:
                self.busy = "Asking node %s for its device list" % ip
                self.eng.send_art(build_arttodrequest(universe), ip)
                min_wait, quiet, max_wait = 0.6, 0.8, 4.0
            t0 = time.time()
            while time.time() - t0 < max_wait:
                time.sleep(0.15)
                el = time.time() - t0
                last = self.tod[key]["last"]
                if el >= min_wait and last >= before and time.time() - last >= quiet:
                    break
            if self.tod[key]["last"] < before:
                self.busy = ""
                self.eng.errors["rdm"] = ("No answer from %s on universe %d. Check that the node "
                                          "has RDM switched on for that port." % (ip, universe))
                return
            self.eng.errors.pop("rdm", None)
            uids = sorted(self.tod[key]["uids"])
            with self.lock:
                for h, dev in self.devs.items():
                    if dev["ip"] == ip and dev["universe"] == universe and uid_bytes(h) not in uids:
                        dev["online"] = False
            for i, u in enumerate(uids):
                self.busy = "Reading device %d of %d" % (i + 1, len(uids))
                with self.lock:
                    if u.hex() not in self.devs:
                        self.devs[u.hex()] = self._new_dev(u, ip, universe)
                    self.devs[u.hex()].update({"ip": ip, "universe": universe})
                self.fetch_basic(u.hex())
        finally:
            self.busy = ""

    def state(self):
        with self.lock:
            devs = sorted(self.devs.values(), key=lambda d: (d["universe"], (d["info"] or {}).get("address", 0), d["uid"]))
            tods = [{"ip": k[0], "universe": k[1], "count": len(v["uids"])} for k, v in self.tod.items()]
            return {"busy": self.busy, "devices": devs, "tods": tods, "log": list(self.log)[-150:],
                    "my_uid": uid_str(self.uid), "error": self.eng.errors.get("rdm", "")}


# ----------------------------------------------------------------------------
# Demo rig: a simulated console, node and three RDM fixtures on this computer
# ----------------------------------------------------------------------------
class DemoRig:
    def __init__(self, engine):
        self.eng = engine
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.cid = uuid.uuid4().bytes
        self.universe = 0
        self.fix = {}
        specs = [("Wash 1 SR", "LumaWash 300", 1, 2), ("Wash 2 SL", "LumaWash 300", 17, 2),
                 ("Truss toner", "PixelBar 12", 33, 1)]
        for i, (label, model, addr, pers) in enumerate(specs):
            uid = bytes([0x7F, 0xF1, 0, 0, 0x10, i + 1])
            self.fix[uid] = {"label": label, "model": model, "address": addr, "pers": pers,
                             "identify": False,
                             "personalities": [("Basic", 8), ("Extended", 16), ("Pixel", 36)]}
        threading.Thread(target=self._run, daemon=True).start()

    def _send(self, pkt, port=ARTNET_PORT):
        try:
            self.sock.sendto(pkt, ("127.0.0.1", port))
        except OSError:
            pass

    def _run(self):
        seq, n = 0, 0
        t0 = time.perf_counter()
        nxt = t0
        while self.eng.running:
            nxt += 1 / 40.0
            d = nxt - time.perf_counter()
            if d > 0:
                time.sleep(d)
            else:
                nxt = time.perf_counter()
            t = time.perf_counter() - t0
            seq = seq % 255 + 1
            n += 1
            sseq = n & 0xFF
            a = bytearray(512)
            for i in range(48):
                a[i] = int(127.5 + 127.5 * math.sin(t * 2.0 - i * 0.35))
            for i in range(8):
                a[100 + i] = 255 if int(t * 2) % 8 == i else 0
            b = bytearray(512)
            for px in range(170):
                ph = t * 0.6 + px * 0.045
                b[px * 3] = int(127.5 + 127.5 * math.sin(ph * 6.283))
                b[px * 3 + 1] = int(127.5 + 127.5 * math.sin(ph * 6.283 + 2.094))
                b[px * 3 + 2] = int(127.5 + 127.5 * math.sin(ph * 6.283 + 4.188))
            c = bytearray(512)
            for i in range(0, 96):
                c[i] = int((t * 20 + i * 8) % 256)
            c[200] = 128 + (1 if int(t * 1.3) % 7 == 0 and (n % 3 == 0) else 0)   # a flickering channel
            s = bytearray(512)
            s[0:12] = bytes([255, 200, 150, 100, 50, 25, 255, 0, 255, 0, 255, 0])
            self._send(build_artdmx(0, seq, a))
            self._send(build_artdmx(1, seq, b))
            self._send(build_sacn(self.cid, "Demo console", 1, sseq, 100, c), SACN_PORT)
            self._send(build_sacn(self.cid, "Demo console", 2, sseq, 100, s), SACN_PORT)
            if n % 100 == 1:
                self._send(build_pollreply("127.0.0.1", "Demo node", "Demo 4-port Art-Net node (simulated)",
                                           [0, 1, 2, 3], 1, bytes([2, 0, 0, 0xDE, 0x30, 1]), rdm=True))
                self._send(build_sacn_discovery(self.cid, "Demo console", [1, 2]), SACN_PORT)
            # 30 fps timecode starting at 01:00:00:00
            fr = int(t * 30) + 108000
            if fr != getattr(self, "_fr", None):
                self._fr = fr
                h, m, sx, f = frames_to_tc(fr, 30, False)
                self._send(build_arttimecode(h, m, sx, f, 3))

    def on_tod(self, op, d):
        if len(d) < 24:
            return
        self._send(build_arttoddata(self.universe, sorted(self.fix.keys())))

    def on_rdm(self, universe, msg):
        fx = self.fix.get(msg["dest"])
        if not fx:
            return
        cc, pid, pd = msg["cc"], msg["pid"], msg["pd"]
        out, nack = b"", None
        if cc == 0x20:
            if pid == 0x0060:
                foot = fx["personalities"][fx["pers"] - 1][1]
                out = (bytes([1, 0]) + struct.pack(">HHI", 0x0300, 0x0101, 0x00010203)
                       + struct.pack(">H", foot) + bytes([fx["pers"], len(fx["personalities"])])
                       + struct.pack(">HH", fx["address"], 0) + bytes([1]))
            elif pid == 0x0082:
                out = fx["label"].encode()
            elif pid == 0x0081:
                out = b"Demo Lighting Co"
            elif pid == 0x0080:
                out = fx["model"].encode()
            elif pid == 0x00C0:
                out = b"v1.2.3 (simulated)"
            elif pid == 0x00F0:
                out = struct.pack(">H", fx["address"])
            elif pid == 0x1000:
                out = bytes([1 if fx["identify"] else 0])
            elif pid == 0x00E0:
                out = bytes([fx["pers"], len(fx["personalities"])])
            elif pid == 0x00E1 and pd and 1 <= pd[0] <= len(fx["personalities"]):
                name, foot = fx["personalities"][pd[0] - 1]
                out = bytes([pd[0]]) + struct.pack(">H", foot) + name.encode()
            elif pid == 0x0050:
                out = b"".join(struct.pack(">H", p) for p in (0x0080, 0x0081, 0x0082, 0x00C0, 0x00E0, 0x00E1, 0x0200, 0x0201))
            elif pid == 0x0200 and pd and pd[0] == 0:
                out = bytes([0, 0x00, 0x01, 0x00]) + struct.pack(">hhhh", -20, 120, 0, 70) + bytes([0]) + b"Head temperature"
            elif pid == 0x0201 and pd and pd[0] == 0:
                temp = 41 + int(3 * math.sin(time.time() / 5.0))
                out = bytes([0]) + struct.pack(">hhhh", temp, 22, 47, 0)
            else:
                nack = 0
        elif cc == 0x30:
            if pid == 0x00F0 and len(pd) == 2:
                fx["address"] = clamp(struct.unpack(">H", pd)[0], 1, 512)
            elif pid == 0x0082:
                fx["label"] = pd.decode("latin-1", "replace")[:32]
            elif pid == 0x1000 and pd:
                fx["identify"] = bool(pd[0])
            elif pid == 0x00E0 and pd and 1 <= pd[0] <= len(fx["personalities"]):
                fx["pers"] = pd[0]
            else:
                nack = 0
        if nack is not None:
            rsp = build_rdm(msg["src"], msg["dest"], msg["tn"], cc + 1, pid, struct.pack(">H", nack), port_id=0x02)
        else:
            rsp = build_rdm(msg["src"], msg["dest"], msg["tn"], cc + 1, pid, out, port_id=0x00)
        time.sleep(0.004)
        self._send(build_artrdm(universe, rsp))


# ----------------------------------------------------------------------------
# The engine
# ----------------------------------------------------------------------------
class Engine:
    def __init__(self, data_dir, demo=False, iface=None):
        self.lock = threading.RLock()
        self.data_dir = data_dir
        os.makedirs(os.path.join(data_dir, "recordings"), exist_ok=True)
        self.demo = demo
        self.demo_rig = None
        self.running = True
        self.errors = {}
        self.settings = dict(DEFAULT_SETTINGS)
        self.outputs = []
        self.next_out_id = 1
        self.fx = {"bpm": 120, "start": 1, "end": 24, "group": 1, "repeat": 0, "wave": "sine",
                   "width": 100, "dir": "fwd", "low": 0, "high": 255, "invert": False}
        self.fx_t0 = time.perf_counter()
        self.tc_tx = {"running": False, "type": 3, "mult": 1, "start": "01:00:00:00", "dest": "", "cur": 108000,
                      "frame0": 108000, "t0": 0.0, "last_sent": None, "sent": 0}
        self._load_settings()
        if len(self.settings.get("cid", "")) != 32:
            self.settings["cid"] = uuid.uuid4().hex
        self.cid = bytes.fromhex(self.settings["cid"])
        self.interfaces = list_interfaces()
        self.local_ips = {f["ip"] for f in self.interfaces}
        self.iface = None
        self._pick_iface(iface or ("127.0.0.1" if demo else self.settings.get("iface_ip")))
        self.streams = {}
        self.faders = bytearray(512)
        self.scenes = self._load_scenes()
        self.own_art = {}
        self.rec = {"state": "idle", "key": "", "frames": [], "times": [], "t0": 0.0, "dur": 0.0,
                    "play_t0": 0.0, "name": ""}
        self.nodes = {}
        self.devices = {}
        self.det = collections.OrderedDict()
        self._det_entry("Art-Net", "UDP 6454")
        self._det_entry("sACN", "UDP 5568, multicast 239.255.x.x")
        self.packets = collections.deque(maxlen=600)
        self.pkt_seq = 0
        self.counters = {"rx_packets": 0, "rx_bytes": 0, "tx_packets": 0, "tx_bytes": 0}
        self.rate_hist = collections.deque(maxlen=90)
        self.rate_now = {"rx_pps": 0, "rx_kbps": 0.0, "tx_pps": 0, "tx_kbps": 0.0}
        self.sacn_sources = {}
        self.mgroups = []
        self.tc_rx = {"h": 0, "m": 0, "s": 0, "f": 0, "type": None, "ip": "", "count": 0, "last": 0.0,
                      "times": collections.deque(maxlen=120), "jumps": 0, "prev": None}
        self.ping = {"running": False, "dest": "", "size": 32, "interval": 1.0, "sent": 0, "recv": 0,
                     "history": collections.deque(maxlen=400), "min": None, "max": None, "sum": 0.0,
                     "note": ""}
        self.sweep = {"running": False, "done": 0, "total": 0, "found": 0, "note": ""}
        self.last_poll_sent = 0.0
        self.own_tc = b""
        self.rdm = RdmController(self)
        self.usb = UsbDmx(self)
        self.sel = None
        self.sel_ops = []
        self.mc_socks = []
        self.art_rx_ok = True
        self._open_art()
        self.sacn_tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._config_sacn_tx()
        for target in (self._rx_loop, self._tx_loop, self._stats_loop, self._tc_loop):
            threading.Thread(target=target, daemon=True).start()
        if demo:
            self.demo_rig = DemoRig(self)

    # -- persistence --------------------------------------------------------
    def _path(self, name):
        return os.path.join(self.data_dir, name)

    def _load_settings(self):
        try:
            with open(self._path("settings.json"), "r", encoding="utf-8") as f:
                saved = json.load(f)
        except Exception:
            return
        for k in DEFAULT_SETTINGS:
            if k in saved.get("settings", {}):
                self.settings[k] = saved["settings"][k]
        for o in saved.get("outputs", []):
            try:
                o = self._clean_output(o)
                o["enabled"] = False                     # never transmit straight after start-up
                o["id"] = self.next_out_id
                self.next_out_id += 1
                self.outputs.append(o)
            except Exception:
                pass
        if isinstance(saved.get("fx"), dict):
            self._set_fx(saved["fx"])
        tc = saved.get("tc_tx") or {}
        self.tc_tx["type"] = clamp(to_int(tc.get("type", 3), 3), 0, 3)
        self.tc_tx["mult"] = clamp(to_int(tc.get("mult", 1), 1), 1, 4)
        self.tc_tx["start"] = str(tc.get("start", "01:00:00:00"))
        self.tc_tx["dest"] = str(tc.get("dest", ""))
        self._tc_rewind()

    def save(self):
        with self.lock:
            blob = {"settings": self.settings,
                    "outputs": [{k: v for k, v in o.items() if k not in ("seq", "sent")} for o in self.outputs],
                    "fx": self.fx,
                    "tc_tx": {k: self.tc_tx[k] for k in ("type", "mult", "start", "dest")}}
        try:
            tmp = self._path("settings.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(blob, f, indent=1)
            os.replace(tmp, self._path("settings.json"))
        except Exception as e:
            self.errors["save"] = "Could not save settings: %s" % e

    def _load_scenes(self):
        scenes = [{"name": "Scene %d" % (i + 1), "data": None} for i in range(12)]
        try:
            with open(self._path("scenes.json"), "r", encoding="utf-8") as f:
                saved = json.load(f)
            for i, s in enumerate(saved[:12]):
                scenes[i]["name"] = str(s.get("name") or scenes[i]["name"])[:40]
                if s.get("hex"):
                    b = bytes.fromhex(s["hex"])
                    scenes[i]["data"] = (b + bytes(512))[:512]
        except Exception:
            pass
        return scenes

    def _save_scenes(self):
        try:
            with open(self._path("scenes.json"), "w", encoding="utf-8") as f:
                json.dump([{"name": s["name"], "hex": s["data"].hex() if s["data"] else ""} for s in self.scenes], f)
        except Exception as e:
            self.errors["save"] = "Could not save scenes: %s" % e

    # -- sockets ------------------------------------------------------------
    def _pick_iface(self, ip):
        chosen = None
        for f in self.interfaces:
            if f["ip"] == ip:
                chosen = f
        if chosen is None:
            chosen = self.interfaces[0]
        self.iface = chosen
        self.settings["iface_ip"] = chosen["ip"]

    @staticmethod
    def _udp(port, reuse=True, addr=""):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if reuse:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if not IS_WIN and hasattr(socket, "SO_REUSEPORT"):
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        except OSError:
            pass
        s.bind((addr, port))
        s.setblocking(False)
        return s

    def _open_art(self):
        shared = not port_free(ARTNET_PORT)
        try:
            self.art_sock = self._udp(ARTNET_PORT)
            self.art_rx_ok = True
            if shared:
                self.errors["artnet"] = ("Another program on this computer is also using the Art-Net port. "
                                         "Broadcast Art-Net reaches both programs, but Art-Net sent straight "
                                         "to this computer's address reaches only one of them. Close the other "
                                         "program for a complete picture.")
        except OSError as e:
            self.art_sock = self._udp(0, reuse=False)
            self.art_rx_ok = False
            self.errors["artnet"] = ("Art-Net port 6454 is held by another program on this computer, "
                                     "so Art-Net cannot be received here (%s). Close the other program "
                                     "and restart." % e)

    def _config_sacn_tx(self):
        try:
            self.sacn_tx.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.iface["ip"]))
            self.sacn_tx.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 8)
            self.sacn_tx.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
        except OSError as e:
            self.errors["sacn_tx"] = "sACN output set-up problem: %s" % e

    def _mc_socket(self, port):
        # The system's own mDNS service normally holds 5353, and mDNS is made to be shared: every
        # socket gets a copy of multicast.  Bound to the group, this one cannot take unicast from it.
        # (Windows cannot bind to a group.)
        s = self._udp(port, addr=MDNS_GROUP if port == MDNS_PORT and not IS_WIN else "")
        if not IS_WIN and not IS_MAC:
            try:
                s.setsockopt(socket.IPPROTO_IP, 49, 0)       # IP_MULTICAST_ALL off: only joined groups
            except OSError:
                pass
        return s

    def _join(self, sock, group):
        mreq = socket.inet_aton(group) + socket.inet_aton(self.iface["ip"])
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)

    def _rebuild_listeners(self):
        """(Re)create every listening socket except Art-Net.  Runs on the receive thread."""
        for s in self.mc_socks:
            try:
                self.sel.unregister(s)
            except Exception:
                pass
            try:
                s.close()
            except Exception:
                pass
        self.mc_socks = []
        self.mgroups = []
        problems = []

        def listen(kind, meta, port, groups):
            if kind == "det" and port != MDNS_PORT and not port_free(port):
                self.det[meta]["note"] = ("port %d is in use by another program on this computer, "
                                          "so it is left alone" % port)
                return
            try:
                sock = self._mc_socket(port)
            except OSError as e:
                if kind == "det":
                    self.det[meta]["note"] = "cannot listen on port %d (%s)" % (port, e.strerror or e)
                else:
                    problems.append("%s port %d (%s)" % (meta or "sACN", port, e.strerror or e))
                return
            cur = sock
            socks = [cur]
            for g in groups:
                try:
                    self._join(cur, g)
                except OSError:
                    try:                                   # per-socket group limit reached: new socket
                        cur = self._mc_socket(port)
                        socks.append(cur)
                        self._join(cur, g)
                    except OSError as e:
                        problems.append("join %s (%s)" % (g, e.strerror or e))
                        continue
                self.mgroups.append({"group": g, "port": port, "proto": meta or "sACN"})
            for sk in socks:
                self.sel.register(sk, selectors.EVENT_READ, (kind, meta, port))
                self.mc_socks.append(sk)

        lo = clamp(to_int(self.settings["sacn_from"], 1), 1, 63999)
        hi = clamp(to_int(self.settings["sacn_to"], 16), lo, min(63999, lo + 511))
        self.settings["sacn_from"], self.settings["sacn_to"] = lo, hi
        if not port_free(SACN_PORT):
            self.errors["sacn_shared"] = ("Another program on this computer is also listening for sACN. "
                                          "Multicast sACN reaches both; sACN sent straight to this computer's "
                                          "address reaches only one of them.")
        else:
            self.errors.pop("sacn_shared", None)
        listen("sacn", None, SACN_PORT, [sacn_group(u) for u in range(lo, hi + 1)]
               + [sacn_group(SACN_DISCOVERY_UNIVERSE)])
        entries = list(DETECT)
        for p in self.settings.get("watch_ports") or []:
            p = to_int(p)
            if 1 <= p <= 65535:
                entries.append(("UDP %d" % p, [p], [], "your watch list"))
        covered = {}
        for name, ports, groups, note in entries:
            self._det_entry(name, note)["note"] = note
            for port in ports:
                if port in (ARTNET_PORT, SACN_PORT):
                    continue
                if port < 1024 and not IS_WIN and hasattr(os, "geteuid") and os.geteuid() != 0:
                    self.det[name]["note"] = "needs administrator rights on this system"
                    continue
                if port in covered:
                    self.det[name]["note"] = "already covered by %s" % covered[port]
                    continue
                covered[port] = name
                listen("det", name, port, groups)
        if not any(meta == "mDNS" for _, meta, _ in (k.data for k in self.sel.get_map().values())):
            for v in VENDOR_NAMES:                         # say so, or "not detected" would mislead
                self.det[v]["note"] += "; mDNS cannot be read here, so AMX only"
            for v in ["NDI"] + list(MDNS_SERVICES):
                self.det[v]["note"] = "cannot be seen: mDNS cannot be read on this computer"
        if problems:
            self.errors["listen"] = "Could not listen for: " + "; ".join(problems[:6])
        else:
            self.errors.pop("listen", None)

    def _rx_loop(self):
        self.sel = selectors.DefaultSelector()
        self.sel.register(self.art_sock, selectors.EVENT_READ, ("art", None, ARTNET_PORT))
        self._rebuild_listeners()
        while self.running:
            if self.sel_ops:
                ops, self.sel_ops = self.sel_ops, []
                for op in ops:
                    try:
                        op()
                    except Exception as e:
                        self.errors["listen"] = "Listener problem: %s" % e
            try:
                events = self.sel.select(0.2)
            except Exception:
                time.sleep(0.05)
                continue
            for key, _ in events:
                kind, meta, port = key.data
                sock = key.fileobj
                for _i in range(64):
                    try:
                        data, addr = sock.recvfrom(2048)
                    except (BlockingIOError, InterruptedError):
                        break
                    except OSError:
                        break
                    try:
                        self.counters["rx_packets"] += 1
                        self.counters["rx_bytes"] += len(data)
                        if kind == "art":
                            self._on_artnet(data, addr)
                        elif kind == "sacn":
                            self._on_sacn(data, addr)
                        else:
                            self._on_other(meta, port, data, addr)
                    except Exception as e:                 # never let one bad packet stop the receiver
                        self.errors["rx"] = "Problem reading a packet from %s: %r" % (addr[0], e)

    # -- bookkeeping --------------------------------------------------------
    def _det_entry(self, name, note=""):
        if name not in self.det:
            self.det[name] = {"name": name, "note": note, "packets": 0, "bytes": 0, "last": 0.0,
                              "sources": {}, "pps": 0, "kbps": 0.0, "_p": 0, "_b": 0}
        return self.det[name]

    def _hit(self, name, ip, n):
        d = self.det.get(name) or self._det_entry(name)
        now = time.time()
        d["packets"] += 1
        d["bytes"] += n
        d["last"] = now
        d["sources"][ip] = now
        dev = self.devices.get(ip)
        if dev is None:
            dev = self.devices[ip] = {"ip": ip, "mac": "", "name": "", "protos": {}, "last": now,
                                      "ping": None, "detail": ""}
        dev["last"] = now
        dev["protos"][name] = now
        return dev

    def _log_packet(self, proto, addr, dport, n, info=""):
        self.pkt_seq += 1
        self.packets.append((self.pkt_seq, time.time(), proto, addr[0], addr[1], dport, n, info))

    def _stream(self, proto, uni):
        st = self.streams.get((proto, uni))
        if st is None:
            with self.lock:
                st = self.streams.setdefault((proto, uni), Stream(proto, uni))
        return st

    def _after_stream(self, st):
        rec = self.rec
        if rec["state"] == "rec" and rec["key"] == st.key and len(rec["frames"]) < 120000:
            rec["times"].append(time.perf_counter() - rec["t0"])
            rec["frames"].append(st.data)

    # -- receive handlers ---------------------------------------------------
    def _on_artnet(self, d, addr):
        ip = addr[0]
        if len(d) < 10 or d[:8] != ARTNET_ID:
            self._log_packet("UDP 6454", addr, ARTNET_PORT, len(d), "not Art-Net")
            return
        op = d[8] | (d[9] << 8)
        if op == OP_DMX:
            if len(d) < 18:
                return
            uni = d[14] | ((d[15] & 0x7F) << 8)
            if ip in self.local_ips and not self.settings["show_own"]:
                own = self.own_art.get(uni)
                if own and d in own:
                    return
            ln = (d[16] << 8) | d[17]
            st = self._stream("artnet", uni)
            st.update(d[18:18 + ln], ip, d[12])
            self._after_stream(st)
            self._hit("Art-Net", ip, len(d))
            self._log_packet("Art-Net", addr, ARTNET_PORT, len(d), "ArtDmx universe %d" % uni)
            return
        dev = self._hit("Art-Net", ip, len(d))
        self._log_packet("Art-Net", addr, ARTNET_PORT, len(d), OP_NAMES.get(op, "OpCode 0x%04X" % op))
        if op == OP_POLLREPLY:
            r = parse_pollreply(d)
            r["seen_from"] = ip
            r["last"] = time.time()
            self.nodes[(ip, r["bind_index"])] = r
            dev["name"] = r["short"] or r["long"] or dev["name"]
            if r["mac"]:
                dev["mac"] = r["mac"]
            dev["detail"] = r["long"]
        elif op == OP_POLL:
            if ip in self.local_ips and time.time() - self.last_poll_sent < 1.0:
                return
            dev["detail"] = dev["detail"] or "Art-Net controller (sends ArtPoll)"
            if self.settings["poll_reply"]:
                self._send_pollreplies(ip)
        elif op == OP_TIMECODE and len(d) >= 19:
            if ip in self.local_ips and d == self.own_tc and not self.settings["show_own"]:
                return
            rx = self.tc_rx
            now = time.perf_counter()
            cur = (d[17], d[16], d[15], d[14])
            typ = d[18] & 0x03
            t = TC_TYPES[typ]
            n = tc_to_frames(cur[0], cur[1], cur[2], cur[3], t["fps"], t["df"])
            if rx["prev"] is not None and n != rx["prev"] + 1 and time.time() - rx["last"] < 1.0:
                rx["jumps"] += 1
            rx["prev"] = n
            rx.update({"h": cur[0], "m": cur[1], "s": cur[2], "f": cur[3], "type": typ, "ip": ip,
                       "last": time.time()})
            rx["count"] += 1
            rx["times"].append(now)
        elif op == OP_TODDATA:
            self.rdm.on_toddata(d, ip)
        elif op == OP_RDM:
            self.rdm.on_artrdm(d, ip)
        elif op in (OP_TODREQ, OP_TODCTRL) and self.demo_rig:
            self.demo_rig.on_tod(op, d)

    def _on_sacn(self, d, addr):
        ip = addr[0]
        if len(d) < 44 or d[4:16] != SACN_ID:
            self._log_packet("UDP 5568", addr, SACN_PORT, len(d), "not sACN")
            return
        cid = d[22:38]
        if cid == self.cid and not self.settings["show_own"]:
            return
        root = struct.unpack(">I", d[18:22])[0]
        name = d[44:108].split(b"\0")[0].decode("utf-8", "replace") if len(d) >= 108 else ""
        dev = self._hit("sACN", ip, len(d))
        if name and not dev["name"]:
            dev["name"] = name
        if root == 4 and len(d) >= 126:
            uni = struct.unpack(">H", d[113:115])[0]
            count = struct.unpack(">H", d[123:125])[0]
            opts = d[112]
            self._log_packet("sACN", addr, SACN_PORT, len(d), "universe %d, priority %d" % (uni, d[108]))
            st = self._stream("sacn", uni)
            if d[125] != 0x00:
                st.alt_sc += 1
                return
            st.update(d[126:126 + max(0, count - 1)], ip, d[111], name, d[108], cid.hex())
            if opts & 0x40:
                st.sources[ip]["last"] = 0
            self._after_stream(st)
            src = self.sacn_sources.setdefault(cid.hex(), {"cid": cid.hex(), "name": name, "ip": ip,
                                                          "universes": set(), "listed": set(), "last": 0})
            src.update({"name": name, "ip": ip, "last": time.time()})
            src["universes"].add(uni)
        elif root == 8 and len(d) >= 120 and struct.unpack(">I", d[40:44])[0] == 2:
            self._log_packet("sACN", addr, SACN_PORT, len(d), "universe discovery")
            src = self.sacn_sources.setdefault(cid.hex(), {"cid": cid.hex(), "name": name, "ip": ip,
                                                          "universes": set(), "listed": set(), "last": 0})
            src.update({"name": name, "ip": ip, "last": time.time()})
            if d[118] == 0:
                src["listed"] = set()
            for i in range(120, len(d) - 1, 2):
                src["listed"].add(struct.unpack(">H", d[i:i + 2])[0])
        else:
            self._log_packet("sACN", addr, SACN_PORT, len(d), "root vector %d" % root)

    def _on_other(self, name, port, d, addr):
        ip = addr[0]
        info = ""
        if name == "OSC":
            if not (d[:1] == b"/" or d[:7] == b"#bundle"):
                self._log_packet("UDP %d" % port, addr, port, len(d), "")
                return
            info = d.split(b"\0")[0][:60].decode("latin-1", "replace")
        elif name in SIGNATURES:
            info = SIGNATURES[name](d, port)
            if info is None:
                self._log_packet("UDP %d" % port, addr, port, len(d), "not " + name)
                return
            if name == "AMX beacon":
                self._vendor_hits(info.encode("latin-1", "replace"), ip, len(d))
        elif name == "mDNS":
            if len(d) > 12 and d[2] & 0x80:              # answers only: a query just names what it looks for
                found = self._vendor_hits(d, ip, len(d))
                if found:
                    info = found + " announcement"
                low = d.lower()
                for svc, types in MDNS_SERVICES.items():
                    kind = next((k for t, k in types if t in low), None)
                    if kind:
                        self._hit(svc, ip, len(d))
                        info = "%s %s announcement" % (svc, kind)
            if b"_ndi" in d:
                self._hit("NDI", ip, len(d))
                info = "NDI announcement"
            if b"_netaudio" in d:
                self._hit("Dante", ip, len(d))
                info = "Dante announcement"
        self._hit(name, ip, len(d))
        self._log_packet(name, addr, port, len(d), info)

    def _vendor_hits(self, d, ip, n):
        found = [v for v, rx in VENDOR_NAMES.items() if rx.search(d)]
        for v in found:
            self._hit(v, ip, n)
        return ", ".join(found)

    def on_usb_dmx(self, levels):
        st = self._stream("dmx", 0)
        st.update(levels[:512], "USB", None)
        self._after_stream(st)

    # -- sending ------------------------------------------------------------
    def _count_tx(self, n):
        self.counters["tx_packets"] += 1
        self.counters["tx_bytes"] += n

    def send_art(self, pkt, dest):
        try:
            self.art_sock.sendto(pkt, (dest or self.iface["bcast"], ARTNET_PORT))
            self._count_tx(len(pkt))
            self.errors.pop("tx", None)
            return True
        except OSError as e:
            self.errors["tx"] = "Could not send Art-Net to %s: %s" % (dest or self.iface["bcast"], e.strerror or e)
            return False

    def send_sacn(self, pkt, universe, dest):
        try:
            self.sacn_tx.sendto(pkt, (dest or sacn_group(universe), SACN_PORT))
            self._count_tx(len(pkt))
            self.errors.pop("tx_sacn", None)
            return True
        except OSError as e:
            self.errors["tx_sacn"] = "Could not send sACN universe %d: %s" % (universe, e.strerror or e)
            return False

    def _send_pollreplies(self, to_ip):
        lo = clamp(to_int(self.settings["art_sub_from"]), 0, 32767)
        hi = clamp(to_int(self.settings["art_sub_to"]), lo, min(32767, lo + 63))
        groups = collections.OrderedDict()
        for u in range(lo, hi + 1):
            groups.setdefault(u >> 4, []).append(u)
        bind = 1
        for unis in groups.values():
            for i in range(0, len(unis), 4):
                pkt = build_pollreply(self.iface["ip"], "ShowNet Tester", "ShowNet Tester (monitoring)",
                                      unis[i:i + 4], bind)
                self.send_art(pkt, to_ip)
                bind += 1

    def artpoll(self):
        self.last_poll_sent = time.time()
        self.send_art(build_artpoll(), self.iface["bcast"])
        if self.iface["bcast"] != "255.255.255.255" and not self.iface["ip"].startswith("127."):
            self.send_art(build_artpoll(), "255.255.255.255")

    # -- data sources for the transmitter ------------------------------------
    def source_frame(self, src):
        if src == "faders":
            return bytes(self.faders)
        if src == "zero":
            return bytes(512)
        if src == "full":
            return b"\xff" * 512
        if src == "fx":
            return self._fx_frame(time.perf_counter() - self.fx_t0)
        if src == "playback":
            return self._playback_frame()
        if src == "dmxin":
            src = "dmx:0"
        if src.startswith("scene:"):
            i = to_int(src[6:], 1) - 1
            if 0 <= i < len(self.scenes) and self.scenes[i]["data"]:
                return self.scenes[i]["data"]
            return bytes(512)
        if ":" in src:
            proto, uni = src.split(":", 1)
            st = self.streams.get((proto, to_int(uni)))
            if st and st.active():
                return st.data
        return bytes(512)

    def _fx_frame(self, t):
        p = self.fx
        a = clamp(p["start"], 1, 512)
        b = clamp(p["end"], a, 512)
        g = max(1, p["group"])
        ngroups = (b - a + g) // g
        steps = p["repeat"] if p["repeat"] > 0 else ngroups
        beat = t * p["bpm"] / 60.0
        w = clamp(p["width"], 1, 100) / 100.0
        lo, hi = p["low"], p["high"]
        wave = p["wave"]
        back = p["dir"] == "rev"
        out = bytearray(512)
        tick = int(beat)
        for gi in range(ngroups):
            off = (gi % steps) / steps
            ph = (beat / steps + off) % 1.0 if back else (beat / steps - off) % 1.0
            if wave == "random":
                x = ((tick * 73856093) ^ ((gi % steps) * 19349663)) & 0xFFFFFFFF
                x = (x * 2654435761) & 0xFFFFFFFF
                v = ((x >> 8) & 0xFFFF) / 65535.0
            elif ph < w:
                x = ph / w
                if wave == "sine":
                    v = 0.5 - 0.5 * math.cos(2 * math.pi * x)
                elif wave == "saw":
                    v = x
                elif wave == "triangle":
                    v = 1.0 - abs(2 * x - 1)
                else:
                    v = 1.0
            else:
                v = 0.0
            if p["invert"]:
                v = 1.0 - v
            val = int(round(lo + (hi - lo) * v))
            s = a - 1 + gi * g
            for c in range(s, min(s + g, b)):
                out[c] = val
        return bytes(out)

    def _playback_frame(self):
        rec = self.rec
        if rec["state"] != "play" or not rec["frames"]:
            return bytes(512)
        dur = max(rec["dur"], 0.001)
        pos = (time.perf_counter() - rec["play_t0"]) % dur
        i = bisect.bisect_right(rec["times"], pos) - 1
        return rec["frames"][max(0, i)]

    def _tx_loop(self):
        nxt = time.perf_counter()
        while self.running:
            rate = clamp(to_int(self.settings.get("net_rate"), 40), 1, 60)
            nxt += 1.0 / rate
            delay = nxt - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            else:
                nxt = time.perf_counter()
            try:
                self._tx_tick()
            except Exception as e:
                self.errors["tx"] = "Transmitter problem: %r" % e

    def _tx_tick(self):
        jobs = []
        with self.lock:
            cache = {}
            for o in self.outputs:
                if not o["enabled"]:
                    continue
                src = o["source"]
                fr = cache.get(src)
                if fr is None:
                    fr = cache[src] = self.source_frame(src)
                if o["merge"] and src != "faders":
                    fd = self.faders
                    fr = bytes(x if x > y else y for x, y in zip(fr, fd))
                jobs.append((o, fr))
        usb_on = False
        for o, fr in jobs:
            if o["proto"] == "artnet":
                o["seq"] = o["seq"] % 255 + 1
                pkt = build_artdmx(o["universe"], o["seq"], fr)
                q = self.own_art.get(o["universe"])
                if q is None:
                    q = self.own_art[o["universe"]] = collections.deque(maxlen=6)
                q.append(pkt)
                if self.send_art(pkt, o["dest"]):
                    o["sent"] += 1
            elif o["proto"] == "sacn":
                o["seq"] = (o["seq"] + 1) & 0xFF
                pkt = build_sacn(self.cid, self.settings["source_name"], o["universe"], o["seq"], o["priority"], fr)
                if self.send_sacn(pkt, o["universe"], o["dest"]):
                    o["sent"] += 1
            elif o["proto"] == "usb":
                self.usb.frame = fr
                usb_on = True
                o["sent"] = self.usb.sent
        self.usb.sending = usb_on

    def _sacn_terminate(self, o):
        for _ in range(3):
            o["seq"] = (o["seq"] + 1) & 0xFF
            self.send_sacn(build_sacn(self.cid, self.settings["source_name"], o["universe"], o["seq"],
                                      o["priority"], bytes(512), terminate=True), o["universe"], o["dest"])

    # -- once-a-second housekeeping -----------------------------------------
    def _stats_loop(self):
        prev = dict(self.counters)
        tick = 0
        while self.running:
            time.sleep(1.0)
            tick += 1
            c = dict(self.counters)
            self.rate_now = {"rx_pps": c["rx_packets"] - prev["rx_packets"],
                             "rx_kbps": (c["rx_bytes"] - prev["rx_bytes"]) * 8 / 1000.0,
                             "tx_pps": c["tx_packets"] - prev["tx_packets"],
                             "tx_kbps": (c["tx_bytes"] - prev["tx_bytes"]) * 8 / 1000.0}
            self.rate_hist.append((self.rate_now["rx_kbps"], self.rate_now["tx_kbps"]))
            prev = c
            for d in list(self.det.values()):
                d["pps"] = d["packets"] - d["_p"]
                d["kbps"] = (d["bytes"] - d["_b"]) * 8 / 1000.0
                d["_p"], d["_b"] = d["packets"], d["bytes"]
            try:
                if self.settings.get("auto_poll") and tick % 4 == 0:
                    self.artpoll()
                if tick % 10 == 0:
                    unis = [o["universe"] for o in list(self.outputs) if o["enabled"] and o["proto"] == "sacn"]
                    if unis:
                        self.send_sacn(build_sacn_discovery(self.cid, self.settings["source_name"], unis),
                                       SACN_DISCOVERY_UNIVERSE, "")
            except Exception:
                pass

    # -- Art-Net timecode generator -----------------------------------------
    def _tc_rewind(self):
        # Above 30 fps the wire still counts 24/25/30: each timecode frame spans `mult` picture frames,
        # so the start time is typed at the picture rate and rounded down to a whole timecode frame.
        t = TC_TYPES[self.tc_tx["type"]]
        mult = self.tc_tx["mult"]
        h, m, s, f = parse_tc(self.tc_tx["start"])
        f = clamp(f, 0, t["fps"] * mult - 1) // mult
        n = tc_to_frames(clamp(h, 0, 23), clamp(m, 0, 59), clamp(s, 0, 59), f, t["fps"], t["df"])
        self.tc_tx.update({"cur": n, "frame0": n, "t0": time.perf_counter(), "last_sent": None})

    def _tc_loop(self):
        while self.running:
            tx = self.tc_tx
            if not tx["running"]:
                time.sleep(0.03)
                continue
            t = TC_TYPES[tx["type"]]
            n = tx["frame0"] + int((time.perf_counter() - tx["t0"]) * t["real"])
            if n != tx["last_sent"]:
                h, m, s, f = frames_to_tc(n, t["fps"], t["df"])
                self.own_tc = build_arttimecode(h, m, s, f, tx["type"])
                self.send_art(self.own_tc, tx["dest"])
                tx["last_sent"] = n
                tx["cur"] = n
                tx["sent"] += 1
            nxt = tx["t0"] + (n - tx["frame0"] + 1) / t["real"]
            time.sleep(clamp(nxt - time.perf_counter(), 0.0005, 0.05))

    # -- ping / sweep -------------------------------------------------------
    @staticmethod
    def ping_once(dest, size=32, timeout_ms=1000):
        size = clamp(to_int(size, 32), 1, 1024)
        if IS_WIN:
            args = ["ping", "-n", "1", "-w", str(timeout_ms), "-l", str(size), dest]
        elif IS_MAC:
            args = ["ping", "-c", "1", "-t", str(max(1, timeout_ms // 1000)), "-s", str(size), dest]
        else:
            args = ["ping", "-c", "1", "-W", str(max(1, timeout_ms // 1000)), "-s", str(size), dest]
        rc, out = run_cmd(args, timeout=timeout_ms / 1000.0 + 2.5)
        if rc == -1 and not out:
            return None, "The system 'ping' command is not available."
        m = re.search(r"[=<]\s*([\d.,]+)\s*ms", out)
        if m and ("ttl" in out.lower() or rc == 0):
            try:
                return float(m.group(1).replace(",", ".")), ""
            except ValueError:
                return 0.0, ""
        return None, ""

    def _ping_loop(self, dest):
        p = self.ping
        while p["running"] and p["dest"] == dest and self.running:
            t0 = time.perf_counter()
            ms, note = self.ping_once(dest, p["size"])
            if not (p["running"] and p["dest"] == dest):
                break
            p["sent"] += 1
            p["note"] = note
            if ms is not None:
                p["recv"] += 1
                p["min"] = ms if p["min"] is None else min(p["min"], ms)
                p["max"] = ms if p["max"] is None else max(p["max"], ms)
                p["sum"] += ms
            p["history"].append({"n": p["sent"], "ms": ms, "t": time.time()})
            if note:
                p["running"] = False
                break
            time.sleep(max(0.0, p["interval"] - (time.perf_counter() - t0)))

    def _sweep(self):
        sw = self.sweep
        try:
            net = ipaddress.IPv4Network("%s/%s" % (self.iface["ip"], self.iface["mask"]), strict=False)
            if net.num_addresses > 1024:
                net = ipaddress.IPv4Network("%s/22" % self.iface["ip"], strict=False)
                sw["note"] = "Large network: scanning only %s" % net
            hosts = [str(h) for h in net.hosts()]
            sw.update({"total": len(hosts), "done": 0, "found": 0})

            def one(ip):
                ms, note = self.ping_once(ip, 32, 600)
                sw["done"] += 1
                if note:
                    sw["note"] = note
                if ms is not None:
                    sw["found"] += 1
                    dev = self.devices.get(ip)
                    if dev is None:
                        dev = self.devices[ip] = {"ip": ip, "mac": "", "name": "", "protos": {},
                                                  "last": time.time(), "ping": ms, "detail": ""}
                    dev["ping"] = ms
                    dev["last"] = time.time()

            with concurrent.futures.ThreadPoolExecutor(max_workers=48) as ex:
                list(ex.map(one, hosts))
            self._read_arp()
        finally:
            sw["running"] = False

    def _read_arp(self):
        rc, out = run_cmd(["arp", "-a"])
        if not out and not IS_WIN:
            rc, out = run_cmd(["ip", "neigh"])
        for line in out.splitlines():
            m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3}).*?((?:[0-9a-fA-F]{1,2}[:-]){5}[0-9a-fA-F]{1,2})", line)
            if not m:
                continue
            mac = ":".join(x.zfill(2) for x in re.split("[:-]", m.group(2).lower()))
            if mac in ("ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00") or mac.startswith("01:00:5e"):
                continue
            dev = self.devices.get(m.group(1))
            if dev and not dev["mac"]:
                dev["mac"] = mac

    # -- output list helpers --------------------------------------------------
    def _clean_output(self, o):
        proto = o.get("proto") if o.get("proto") in ("artnet", "sacn", "usb") else "artnet"
        uni = to_int(o.get("universe"), 0 if proto == "artnet" else 1)
        uni = clamp(uni, 0, 32767) if proto == "artnet" else clamp(uni, 1, 63999)
        dest = str(o.get("dest") or "").strip()
        if dest:
            dest = need_ip(dest)
        src = str(o.get("source") or "faders")
        if not re.match(r"^(faders|zero|full|fx|playback|dmxin|scene:\d{1,2}|artnet:\d{1,5}|sacn:\d{1,5})$", src):
            src = "faders"
        return {"id": to_int(o.get("id"), 0), "enabled": bool(o.get("enabled")), "proto": proto,
                "universe": uni, "dest": dest, "priority": clamp(to_int(o.get("priority"), 100), 0, 200),
                "source": src, "merge": bool(o.get("merge")), "seq": 0, "sent": 0}

    def _set_fx(self, body):
        p = self.fx
        for k, lo, hi in (("bpm", 1, 3000), ("start", 1, 512), ("end", 1, 512), ("group", 1, 512),
                          ("repeat", 0, 512), ("width", 1, 100), ("low", 0, 255), ("high", 0, 255)):
            if k in body:
                p[k] = clamp(to_int(body[k], p[k]), lo, hi)
        if body.get("wave") in ("sine", "saw", "triangle", "pwm", "random"):
            p["wave"] = body["wave"]
        if body.get("dir") in ("fwd", "rev"):
            p["dir"] = body["dir"]
        if "invert" in body:
            p["invert"] = bool(body["invert"])
        if p["end"] < p["start"]:
            p["end"] = p["start"]

    def shutdown(self):
        """Stop cleanly: tell sACN receivers our streams have ended, close the USB port."""
        try:
            for o in self.outputs:
                if o["enabled"] and o["proto"] == "sacn":
                    o["enabled"] = False
                    self._sacn_terminate(o)
                o["enabled"] = False
            self.usb.close()
            self.save()
        finally:
            self.running = False


# ----------------------------------------------------------------------------
# API used by the browser screen
# ----------------------------------------------------------------------------
class Api:
    def __init__(self, engine, lan=False):
        self.e = engine
        self.lan = lan
        self.quit = threading.Event()

    # ---- status -----------------------------------------------------------
    def get_status(self, q):
        e = self.e
        now = time.time()
        live = [s for s in list(e.streams.values()) if s.active(now)]
        return {"app": APP_NAME, "version": VERSION, "demo": e.demo, "iface": e.iface, "lan": self.lan,
                "tx": {"artnet": any(o["enabled"] and o["proto"] == "artnet" for o in list(e.outputs)),
                       "sacn": any(o["enabled"] and o["proto"] == "sacn" for o in list(e.outputs)),
                       "dmx": bool(e.usb.sending and e.usb.ser),
                       "tc": e.tc_tx["running"]},
                "rx": {"artnet": sum(1 for s in live if s.proto == "artnet"),
                       "sacn": sum(1 for s in live if s.proto == "sacn"),
                       "dmx": sum(1 for s in live if s.proto == "dmx")},
                "errors": list(e.errors.values()), "rates": e.rate_now, "art_rx_ok": e.art_rx_ok,
                "usb": e.usb.status()}

    # ---- DMX receive ------------------------------------------------------
    def get_rx(self, q):
        order = {"dmx": 0, "artnet": 1, "sacn": 2}
        sts = sorted(list(self.e.streams.values()), key=lambda s: (order.get(s.proto, 9), s.uni))
        return {"streams": [s.summary() for s in sts]}

    def post_rx_clear(self, b):
        e = self.e
        with e.lock:
            now = time.time()
            for k in list(e.streams.keys()):
                if not b.get("inactive") or not e.streams[k].active(now):
                    del e.streams[k]
        return {"ok": True}

    def get_view(self, q):
        e = self.e
        key = q.get("key", "")
        st = None
        if ":" in key:
            proto, uni = key.split(":", 1)
            st = e.streams.get((proto, to_int(uni)))
        if st is None:
            if re.match(r"^(faders|fx|playback|zero|full|scene:\d+)$", key):
                return {"key": key, "found": True, "active": True, "hex": e.source_frame(key).hex(),
                        "slots": 512, "fps": None, "sources": [], "label": "", "flicker": None}
            m = re.match(r"^out:(\d+)$", key)
            if m:
                for o in e.outputs:
                    if o["id"] == int(m.group(1)):
                        fr = e.source_frame(o["source"])
                        if o["merge"] and o["source"] != "faders":
                            fr = bytes(max(x, y) for x, y in zip(fr, e.faders))
                        return {"key": key, "found": True, "active": o["enabled"], "hex": fr.hex(),
                                "slots": 512, "fps": None, "sources": [], "label": "", "flicker": None}
            return {"key": key, "found": False}
        st.watch_until = time.time() + 3.0
        r = st.summary()
        r.update({"found": True, "hex": st.data.hex(), "flicker": None})
        if st.fl_cnt is not None:
            r["flicker"] = {"min": bytes(st.fl_min).hex(), "max": bytes(st.fl_max).hex(),
                            "cnt": bytes(min(255, c) for c in st.fl_cnt).hex()}
        return r

    def post_flicker_reset(self, b):
        key = str(b.get("key", ""))
        if ":" in key:
            proto, uni = key.split(":", 1)
            st = self.e.streams.get((proto, to_int(uni)))
            if st:
                st.fl_min = st.fl_max = st.fl_cnt = None
        return {"ok": True}

    def get_timing(self, q):
        key = q.get("key", "")
        if ":" in key:
            proto, uni = key.split(":", 1)
            st = self.e.streams.get((proto, to_int(uni)))
            if st:
                r = st.timing()
                r["found"] = True
                return r
        return {"found": False}

    def post_timing_reset(self, b):
        for st in list(self.e.streams.values()):
            st.reset_stats()
        return {"ok": True}

    # ---- DMX transmit -----------------------------------------------------
    def _sources(self):
        e = self.e
        out = [{"id": "faders", "name": "Live faders"}, {"id": "zero", "name": "All zero"},
               {"id": "full", "name": "All full"}, {"id": "fx", "name": "FX engine"}]
        for i, s in enumerate(e.scenes):
            if s["data"]:
                out.append({"id": "scene:%d" % (i + 1), "name": "Scene %d: %s" % (i + 1, s["name"])})
        if e.rec["frames"]:
            out.append({"id": "playback", "name": "Recording playback"})
        out.append({"id": "dmxin", "name": "DMX in (USB interface)"})
        for st in sorted(list(e.streams.values()), key=lambda s: (s.proto, s.uni)):
            if st.proto == "artnet":
                out.append({"id": st.key, "name": "Art-Net in, universe %d" % st.uni})
            elif st.proto == "sacn":
                out.append({"id": st.key, "name": "sACN in, universe %d" % st.uni})
        return out

    def get_tx(self, q):
        e = self.e
        with e.lock:
            return {"outputs": [dict(o) for o in e.outputs], "faders": bytes(e.faders).hex(),
                    "rate": e.settings["net_rate"], "sources": self._sources(),
                    "bcast": e.iface["bcast"], "usb": e.usb.status()}

    def post_tx_output(self, b):
        e = self.e
        op = b.get("op")
        ended = None
        with e.lock:
            if op == "add":
                if len(e.outputs) >= 64:
                    raise ValueError("That is the limit: 64 outputs")
                o = e._clean_output(b)
                o["id"] = e.next_out_id
                e.next_out_id += 1
                o["enabled"] = False
                e.outputs.append(o)
            else:
                cur = next((o for o in e.outputs if o["id"] == to_int(b.get("id"), -1)), None)
                if cur is None:
                    raise ValueError("That output no longer exists")
                if op == "delete":
                    e.outputs.remove(cur)
                    if cur["enabled"] and cur["proto"] == "sacn":
                        ended = cur
                else:
                    merged = dict(cur)
                    merged.update({k: v for k, v in b.items() if k in
                                   ("enabled", "proto", "universe", "dest", "priority", "source", "merge")})
                    new = e._clean_output(merged)
                    if cur["enabled"] and cur["proto"] == "sacn" and (
                            not new["enabled"] or new["universe"] != cur["universe"] or new["proto"] != "sacn"):
                        ended = dict(cur)
                    if new["proto"] == "usb" and new["enabled"] and not e.usb.ser:
                        raise ValueError("Open a USB DMX interface in Settings first")
                    for k in ("enabled", "proto", "universe", "dest", "priority", "source", "merge"):
                        cur[k] = new[k]
        if ended:
            e._sacn_terminate(ended)
        e.save()
        return {"ok": True}

    def post_tx_all(self, b):
        e = self.e
        on = bool(b.get("enabled"))
        ended = []
        with e.lock:
            for o in e.outputs:
                if o["proto"] == "usb" and on and not e.usb.ser:
                    continue
                if o["enabled"] and not on and o["proto"] == "sacn":
                    ended.append(dict(o))
                o["enabled"] = on
        for o in ended:
            e._sacn_terminate(o)
        return {"ok": True}

    def post_faders(self, b):
        e = self.e
        with e.lock:
            if "hex" in b:
                data = bytes.fromhex(b["hex"])
                e.faders[:] = (data + bytes(512))[:512]
            if "fill" in b:
                e.faders[:] = bytes([clamp(to_int(b["fill"]), 0, 255)]) * 512
            for ch, val in b.get("set", []):
                ch = to_int(ch)
                if 1 <= ch <= 512:
                    e.faders[ch - 1] = clamp(to_int(val), 0, 255)
        return {"ok": True}

    # ---- scenes -----------------------------------------------------------
    def get_scenes(self, q):
        return {"scenes": [{"n": i + 1, "name": s["name"], "used": bool(s["data"]),
                            "lit": sum(1 for v in s["data"] if v) if s["data"] else 0,
                            "hex": s["data"].hex() if s["data"] else ""}
                           for i, s in enumerate(self.e.scenes)]}

    def post_scene(self, b):
        e = self.e
        i = to_int(b.get("n"), 0) - 1
        if not 0 <= i < len(e.scenes):
            raise ValueError("No such scene")
        op = b.get("op")
        with e.lock:
            s = e.scenes[i]
            if op == "store":
                s["data"] = e.source_frame(str(b.get("from") or "faders"))
            elif op == "recall":
                if not s["data"]:
                    raise ValueError("That scene is empty")
                e.faders[:] = s["data"]
            elif op == "clear":
                s["data"] = None
            if b.get("name") is not None:
                s["name"] = str(b["name"])[:40] or ("Scene %d" % (i + 1))
        e._save_scenes()
        return {"ok": True}

    # ---- FX ---------------------------------------------------------------
    def get_fx(self, q):
        return dict(self.e.fx)

    def post_fx(self, b):
        self.e._set_fx(b)
        if b.get("restart"):
            self.e.fx_t0 = time.perf_counter()
        self.e.save()
        return dict(self.e.fx)

    # ---- recorder ---------------------------------------------------------
    def _rec_files(self):
        d = os.path.join(self.e.data_dir, "recordings")
        try:
            return sorted(f[:-7] for f in os.listdir(d) if f.endswith(".dmxrec"))
        except OSError:
            return []

    def get_rec(self, q):
        r = self.e.rec
        pos = 0.0
        if r["state"] == "play" and r["dur"]:
            pos = (time.perf_counter() - r["play_t0"]) % r["dur"]
        elif r["state"] == "rec":
            pos = time.perf_counter() - r["t0"]
        return {"state": r["state"], "key": r["key"], "frames": len(r["frames"]), "dur": r["dur"],
                "pos": pos, "name": r["name"], "files": self._rec_files()}

    def post_rec(self, b):
        e = self.e
        r = e.rec
        op = b.get("op")
        if op == "start":
            key = str(b.get("key", ""))
            if not re.match(r"^(artnet|sacn|dmx):\d+$", key):
                raise ValueError("Pick a universe to record first")
            r.update({"frames": [], "times": [], "key": key, "t0": time.perf_counter(), "dur": 0.0,
                      "name": "", "state": "rec"})
        elif op == "stop":
            if r["state"] == "rec":
                r["dur"] = (r["times"][-1] + 0.025) if r["times"] else 0.0
            r["state"] = "idle"
        elif op == "play":
            if not r["frames"]:
                raise ValueError("Nothing recorded yet")
            if r["state"] == "rec":
                r["dur"] = (r["times"][-1] + 0.025) if r["times"] else 0.0
            r["play_t0"] = time.perf_counter()
            r["state"] = "play"
        elif op in ("save", "load", "delete"):
            name = re.sub(r"[^A-Za-z0-9 _-]", "", str(b.get("name", ""))).strip()[:40]
            if not name:
                raise ValueError("Give the recording a name (letters, numbers, spaces)")
            path = os.path.join(e.data_dir, "recordings", name + ".dmxrec")
            if op == "save":
                if not r["frames"] or r["state"] == "rec":
                    raise ValueError("Stop a recording first, then save it")
                with gzip.open(path, "wb") as f:
                    f.write(b"SNTREC1\n" + json.dumps({"key": r["key"], "dur": r["dur"]}).encode() + b"\n")
                    f.write(struct.pack("<I", len(r["frames"])))
                    for t, fr in zip(r["times"], r["frames"]):
                        f.write(struct.pack("<d", t) + fr)
                r["name"] = name
            elif op == "load":
                with gzip.open(path, "rb") as f:
                    if f.readline() != b"SNTREC1\n":
                        raise ValueError("Not a ShowNet recording")
                    meta = json.loads(f.readline().decode())
                    n = struct.unpack("<I", f.read(4))[0]
                    times, frames = [], []
                    for _ in range(min(n, 120000)):
                        chunk = f.read(520)
                        if len(chunk) < 520:
                            break
                        times.append(struct.unpack("<d", chunk[:8])[0])
                        frames.append(chunk[8:])
                r.update({"state": "idle", "frames": frames, "times": times, "key": meta.get("key", ""),
                          "dur": float(meta.get("dur", 0.0)), "name": name})
            else:
                try:
                    os.remove(path)
                except OSError:
                    pass
        return self.get_rec({})

    # ---- RDM --------------------------------------------------------------
    def get_rdm(self, q):
        s = self.e.rdm.state()
        nodes = []
        for (ip, bind), n in sorted(list(self.e.nodes.items())):
            outs = [p["universe"] for p in n["ports"] if p["dir"] == "out"]
            nodes.append({"ip": ip, "name": n["short"] or n["long"], "universes": outs, "rdm": n["rdm"]})
        s["nodes"] = nodes
        return s

    def post_rdm_discover(self, b):
        ip = need_ip(b.get("ip"))
        uni = clamp(to_int(b.get("universe"), 0), 0, 32767)
        if not self.e.rdm.discover(ip, uni, bool(b.get("full"))):
            raise ValueError("A search is already running")
        return {"ok": True}

    def post_rdm_detail(self, b):
        return self.e.rdm.fetch_detail(str(b.get("key", "")))

    def post_rdm_set(self, b):
        return self.e.rdm.set_param(str(b.get("key", "")), b.get("what"), b.get("value"))

    def post_rdm_raw(self, b):
        return self.e.rdm.raw(str(b.get("key", "")), b.get("cc"), to_int(b.get("pid"), 0) & 0xFFFF,
                              str(b.get("data", "")))

    def post_rdm_clear(self, b):
        r = self.e.rdm
        with r.lock:
            if b.get("log"):
                r.log.clear()
            else:
                r.devs.clear()
                r.tod.clear()
        return {"ok": True}

    # ---- Ethernet ---------------------------------------------------------
    def get_net(self, q):
        e = self.e
        return {"iface": e.iface, "interfaces": e.interfaces, "hostname": socket.gethostname(),
                "counters": e.counters, "rates": e.rate_now, "hist": list(e.rate_hist),
                "art_rx_ok": e.art_rx_ok, "groups": len(e.mgroups)}

    def get_detector(self, q):
        now = time.time()
        out = []
        for d in list(self.e.det.values()):
            state = "active" if now - d["last"] < 3.0 else ("seen" if d["packets"] else "none")
            srcs = sorted(list(d["sources"].items()), key=lambda kv: -kv[1])[:8]
            out.append({"name": d["name"], "note": d["note"], "state": state, "packets": d["packets"],
                        "pps": d["pps"], "kbps": round(d["kbps"], 1),
                        "age": round(now - d["last"], 1) if d["packets"] else None,
                        "sources": [ip for ip, _ in srcs], "source_count": len(d["sources"])})
        return {"protocols": out}

    def get_packets(self, q):
        since = to_int(q.get("since"), 0)
        rows = [p for p in list(self.e.packets) if p[0] > since][-200:]
        return {"seq": self.e.pkt_seq, "packets": rows}

    def get_devices(self, q):
        e = self.e
        now = time.time()
        devs = []
        for d in list(e.devices.values()):
            devs.append({"ip": d["ip"], "mac": d["mac"], "name": d["name"], "detail": d["detail"],
                         "ping": d["ping"], "age": round(now - d["last"], 1),
                         "protos": sorted(list(d["protos"].keys())), "local": d["ip"] in e.local_ips})
        devs.sort(key=lambda d: tuple(int(x) for x in d["ip"].split(".")) if d["ip"].count(".") == 3 else (999,))
        nodes = []
        for (ip, bind), n in sorted(list(e.nodes.items())):
            m = dict(n)
            m["age"] = round(now - n["last"], 1)
            nodes.append(m)
        return {"devices": devs, "nodes": nodes, "sweep": dict(e.sweep), "auto_poll": e.settings["auto_poll"]}

    def post_artpoll(self, b):
        self.e.artpoll()
        return {"ok": True}

    def post_sweep(self, b):
        e = self.e
        if e.sweep["running"]:
            raise ValueError("A scan is already running")
        e.sweep.update({"running": True, "done": 0, "total": 0, "found": 0, "note": ""})
        threading.Thread(target=e._sweep, daemon=True).start()
        return {"ok": True}

    def post_devices_clear(self, b):
        self.e.devices.clear()
        self.e.nodes.clear()
        return {"ok": True}

    def get_ping(self, q):
        p = self.e.ping
        return {"running": p["running"], "dest": p["dest"], "size": p["size"], "interval": p["interval"],
                "sent": p["sent"], "recv": p["recv"], "min": p["min"], "max": p["max"],
                "avg": (p["sum"] / p["recv"]) if p["recv"] else None, "note": p["note"],
                "history": list(p["history"])[-120:]}

    def post_ping(self, b):
        e = self.e
        p = e.ping
        op = b.get("op")
        if op == "start":
            dest = need_ip(b.get("dest"))
            p.update({"running": False})
            time.sleep(0.02)
            p["history"].clear()
            p.update({"dest": dest, "size": clamp(to_int(b.get("size"), 32), 1, 1024),
                      "interval": clamp(float(b.get("interval") or 1.0), 0.2, 60.0),
                      "sent": 0, "recv": 0, "min": None, "max": None, "sum": 0.0, "note": "", "running": True})
            threading.Thread(target=e._ping_loop, args=(dest,), daemon=True).start()
        elif op == "stop":
            p["running"] = False
        return self.get_ping({})

    def get_multicast(self, q):
        e = self.e
        now = time.time()
        groups = []
        for st in sorted(list(e.streams.values()), key=lambda s: s.uni):
            if st.proto == "sacn":
                s = st.summary()
                groups.append({"group": sacn_group(st.uni), "universe": st.uni, "active": s["active"],
                               "fps": s["fps"], "sources": s["sources"], "multi": s["multi"]})
        srcs = []
        for s in list(e.sacn_sources.values()):
            srcs.append({"name": s["name"], "ip": s["ip"], "cid": s["cid"], "age": round(now - s["last"], 1),
                         "sending": sorted(list(s["universes"]))[:64], "listed": sorted(list(s["listed"]))[:128]})
        return {"groups": groups, "sources": srcs, "joined": e.mgroups,
                "range": [e.settings["sacn_from"], e.settings["sacn_to"]]}

    # ---- timecode ---------------------------------------------------------
    def get_tc(self, q):
        e = self.e
        rx, tx = e.tc_rx, e.tc_tx
        now = time.time()
        pc = time.perf_counter()
        fps = sum(1 for t in list(rx["times"]) if pc - t <= 1.0)
        t = TC_TYPES[tx["type"]]
        mult = tx["mult"]
        n, sub = tx["cur"], 0
        if tx["running"]:
            el = max(0.0, (pc - tx["t0"]) * t["real"])
            n = tx["frame0"] + int(el)
            sub = min(mult - 1, int((el - int(el)) * mult))
        h, m, s, f = frames_to_tc(n, t["fps"], t["df"])
        f = f * mult + sub
        # Receive side: show picture frames above 30 by splitting each timecode frame in time.
        rmult = clamp(to_int(q.get("rxmult"), 1), 1, 4)
        rsub = 0
        if rmult > 1 and rx["type"] is not None and now - rx["last"] < 0.5:
            rsub = clamp(int((now - rx["last"]) * TC_TYPES[rx["type"]]["real"] * rmult), 0, rmult - 1)
        return {"rx": {"tc": "%02d:%02d:%02d:%02d" % (rx["h"], rx["m"], rx["s"], rx["f"] * rmult + rsub),
                       "type": TC_TYPES[rx["type"]]["name"] if rx["type"] is not None else "",
                       "ip": rx["ip"], "age": round(now - rx["last"], 2) if rx["count"] else None,
                       "fps": fps, "count": rx["count"], "jumps": rx["jumps"]},
                "tx": {"running": tx["running"], "type": tx["type"], "mult": mult, "start": tx["start"], "dest": tx["dest"],
                       "tc": "%02d:%02d:%02d%s%02d" % (h, m, s, ";" if t["df"] else ":", f), "sent": tx["sent"]},
                "types": TC_TYPES, "bcast": e.iface["bcast"]}

    def post_tc(self, b):
        e = self.e
        tx = e.tc_tx
        op = b.get("op")
        if op == "config":
            was = tx["running"]
            tx["running"] = False
            if "type" in b:
                tx["type"] = clamp(to_int(b["type"], 3), 0, 3)
            if "mult" in b:
                tx["mult"] = clamp(to_int(b["mult"], 1), 1, 4)
            if "start" in b or "mult" in b or "type" in b:
                # keep the start time on a whole timecode frame at the chosen picture rate
                h, m, s, f = parse_tc(b.get("start", tx["start"]))
                top = TC_TYPES[tx["type"]]["fps"] * tx["mult"] - 1
                f = (clamp(f, 0, top) // tx["mult"]) * tx["mult"]
                tx["start"] = "%02d:%02d:%02d:%02d" % (clamp(h, 0, 23), clamp(m, 0, 59), clamp(s, 0, 59), clamp(f, 0, 119))
            if "dest" in b:
                d = str(b["dest"] or "").strip()
                tx["dest"] = need_ip(d) if d else ""
            e._tc_rewind()
            tx["running"] = was
            e.save()
        elif op == "play":
            tx.update({"frame0": tx["cur"], "t0": time.perf_counter(), "last_sent": None, "running": True})
        elif op == "pause":
            tx["running"] = False
        elif op == "rewind":
            was = tx["running"]
            tx["running"] = False
            e._tc_rewind()
            tx["running"] = was
        elif op == "rx_reset":
            e.tc_rx.update({"count": 0, "jumps": 0, "prev": None})
        return self.get_tc({})

    # ---- settings / USB ---------------------------------------------------
    def get_settings(self, q):
        e = self.e
        return {"settings": e.settings, "interfaces": e.interfaces, "data_dir": e.data_dir,
                "usb": e.usb.status(), "usb_ports": e.usb.ports(), "version": VERSION,
                "python": platform.python_version(), "system": platform.system()}

    def post_settings(self, b):
        e = self.e
        s = e.settings
        relisten = False
        if b.get("refresh_interfaces"):
            e.interfaces = list_interfaces()
            e.local_ips = {f["ip"] for f in e.interfaces}
        if "iface_ip" in b and b["iface_ip"] != s["iface_ip"]:
            e._pick_iface(str(b["iface_ip"]))
            e._config_sacn_tx()
            relisten = True
        for k, lo, hi in (("net_rate", 1, 60), ("usb_rate", 1, 44), ("art_sub_from", 0, 32767),
                          ("art_sub_to", 0, 32767)):
            if k in b:
                s[k] = clamp(to_int(b[k], s[k]), lo, hi)
        for k in ("sacn_from", "sacn_to"):
            if k in b and to_int(b[k], s[k]) != s[k]:
                s[k] = clamp(to_int(b[k], s[k]), 1, 63999)
                relisten = True
        for k in ("poll_reply", "show_own", "auto_poll"):
            if k in b:
                s[k] = bool(b[k])
        if "source_name" in b:
            s["source_name"] = str(b["source_name"])[:60] or APP_NAME
        if "watch_ports" in b:
            ports = [to_int(p) for p in re.split(r"[,\s]+", str(b["watch_ports"])) if p]
            ports = sorted({p for p in ports if 1 <= p <= 65535})[:16]
            if ports != s["watch_ports"]:
                s["watch_ports"] = ports
                relisten = True
        if relisten:
            e.sel_ops.append(e._rebuild_listeners)
        e.save()
        return self.get_settings({})

    def post_usb(self, b):
        e = self.e
        if b.get("op") == "open":
            e.usb.open(str(b.get("port", "")), "open" if b.get("driver") == "open" else "pro",
                       "in" if b.get("mode") == "in" else "out")
        else:
            e.usb.close()
        return {"usb": e.usb.status(), "usb_ports": e.usb.ports()}

    def post_quit(self, b):
        self.quit.set()
        return {"ok": True}


# ----------------------------------------------------------------------------
# HTTP server
# ----------------------------------------------------------------------------
def load_ui():
    if UI_HTML is not None:
        return UI_HTML.encode("utf-8")
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "ui.html"), "rb") as f:
        return f.read()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ShowNetTester"
    api = None

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body, separators=(",", ":"), default=list).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        """Only answer requests addressed to this computer (blocks DNS-rebinding tricks)."""
        host = (self.headers.get("Host") or "").strip().lower()
        name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
        allowed = {"localhost", "127.0.0.1"}
        if self.api.lan:
            allowed |= set(self.api.e.local_ips) | {socket.gethostname().lower()}
        return name in allowed

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "Forbidden"})
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self._send(200, load_ui(), "text/html; charset=utf-8")
        if u.path.startswith("/api/"):
            fn = getattr(self.api, "get_" + u.path[5:].replace("/", "_"), None)
            if fn:
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                try:
                    return self._send(200, fn(q))
                except Exception as e:
                    return self._send(400, {"error": str(e)})
        self._send(404, {"error": "Not found"})

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"error": "Forbidden"})
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc.lower() != (self.headers.get("Host") or "").lower():
            return self._send(403, {"error": "Cross-site request refused"})
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send(415, {"error": "JSON only"})
        u = urlparse(self.path)
        fn = getattr(self.api, "post_" + u.path[5:].replace("/", "_"), None) if u.path.startswith("/api/") else None
        if not fn:
            return self._send(404, {"error": "Not found"})
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 1 << 20)
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            if not isinstance(body, dict):
                raise ValueError("Bad request")
            self._send(200, fn(body))
        except Exception as e:
            self._send(400, {"error": str(e) or e.__class__.__name__})


def main():
    ap = argparse.ArgumentParser(description=APP_NAME + " " + VERSION)
    ap.add_argument("--port", type=int, default=8520, help="port for the control screen (default 8520)")
    ap.add_argument("--lan", action="store_true",
                    help="let other devices on the network open the control screen (no password!)")
    ap.add_argument("--demo", action="store_true", help="run with a simulated rig, no hardware needed")
    ap.add_argument("--iface", default=None, help="IP address of the network adapter to use")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser automatically")
    ap.add_argument("--data", default=None, help="folder for settings, scenes and recordings")
    args = ap.parse_args()

    here = os.path.dirname(os.path.abspath(__file__))
    data_dir = args.data or os.path.join(here, "shownet_data")
    try:
        os.makedirs(data_dir, exist_ok=True)
        open(os.path.join(data_dir, ".write_test"), "w").close()
        os.remove(os.path.join(data_dir, ".write_test"))
    except OSError:
        data_dir = os.path.join(os.path.expanduser("~"), "shownet_data")
        os.makedirs(data_dir, exist_ok=True)

    engine = Engine(data_dir, demo=args.demo, iface=args.iface)
    api = Api(engine, lan=args.lan)
    Handler.api = api
    httpd = None
    for port in range(args.port, args.port + 12):
        try:
            httpd = ThreadingHTTPServer(("0.0.0.0" if args.lan else "127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if httpd is None:
        print("Could not open a port for the control screen. Try --port 9000")
        sys.exit(1)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d/" % httpd.server_address[1]
    print("")
    print("  %s %s%s" % (APP_NAME, VERSION, "   [DEMO RIG]" if args.demo else ""))
    print("  Control screen:  %s" % url)
    if args.lan:
        print("  From a phone or tablet on the same network:  http://%s:%d/" % (engine.iface["ip"], httpd.server_address[1]))
        print("  Anyone on this network can open it. Use --lan only on a network you trust.")
    print("  Network adapter: %s (%s)" % (engine.iface["ip"], engine.iface["name"]))
    for msg in engine.errors.values():
        print("  ! " + msg)
    print("  Leave this window open. Press Ctrl+C here to quit.")
    print("")
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        while not api.quit.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    print("  Stopping outputs and closing.")
    engine.shutdown()
    time.sleep(0.2)


# ----------------------------------------------------------------------------
# The control screen (one HTML page, served to your browser)
# ----------------------------------------------------------------------------
UI_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ShowNet Tester</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns=%27http://www.w3.org/2000/svg%27 viewBox=%270 0 16 16%27%3E%3Crect width=%2716%27 height=%2716%27 fill=%27%23000%27/%3E%3Crect x=%272%27 y=%279%27 width=%273%27 height=%275%27 fill=%27%23a6ff3d%27/%3E%3Crect x=%276.5%27 y=%275%27 width=%273%27 height=%279%27 fill=%27%2322e3ff%27/%3E%3Crect x=%2711%27 y=%272%27 width=%273%27 height=%2712%27 fill=%27%23ff4fd8%27/%3E%3C/svg%3E">
<style>
:root{
  --bg:#000; --panel:#090c11; --raise:#111722; --line:#232c3b; --line2:#34405a;
  --text:#eaf2ff; --dim:#8695ad; --art:#22e3ff; --sacn:#ff4fd8; --dmx:#ffb224; --ok:#a6ff3d; --bad:#ff5263;
  --ui:"Bahnschrift","DIN Alternate","Roboto Condensed","Segoe UI",system-ui,sans-serif;
  --mono:"Cascadia Mono","Consolas","SF Mono","Menlo",ui-monospace,monospace;
}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--text);font-family:var(--ui);font-size:15px;line-height:1.35}
button,input,select{font:inherit;color:inherit}
button{background:var(--raise);border:1px solid var(--line2);border-radius:3px;padding:6px 12px;cursor:pointer;white-space:nowrap}
button:hover{border-color:var(--text)}
button:focus-visible,input:focus-visible,select:focus-visible,.fader:focus-visible,[tabindex]:focus-visible{outline:2px solid var(--ok);outline-offset:1px}
button.primary{background:var(--ok);color:#000;border-color:var(--ok);font-weight:600}
button.danger{background:var(--bad);color:#000;border-color:var(--bad);font-weight:600}
button.ghost{background:transparent}
button.on{background:var(--ok);color:#000;border-color:var(--ok);font-weight:600}
button:disabled{opacity:.4;cursor:default}
input,select{background:#000;border:1px solid var(--line2);border-radius:3px;padding:6px 8px;min-width:0}
input[type=number]{width:86px;font-family:var(--mono)}
input[type=checkbox]{width:17px;height:17px;accent-color:var(--ok);vertical-align:-3px}
input[type=color]{padding:0;width:46px;height:34px}
label{color:var(--dim)} label input,label select{margin-left:6px;color:var(--text)}
h1,h2,h3{font-weight:600;margin:0}
h2{font-size:19px;margin-bottom:10px} h3{font-size:15px;margin:18px 0 8px;color:var(--dim)}
p{margin:0 0 10px;max-width:74ch} .dim{color:var(--dim)} .mono{font-family:var(--mono)}
.num{font-family:var(--mono);text-align:right}
a{color:var(--art)}

#top{display:flex;align-items:center;gap:14px;padding:8px 14px;border-bottom:1px solid var(--line);position:sticky;top:0;background:#000;z-index:5;flex-wrap:wrap}
#brand{font-size:20px;font-weight:700;letter-spacing:.2px;margin-right:6px}
#brand span{color:var(--ok)}
.lamps{display:flex;gap:6px;flex-wrap:wrap}
.lamp{display:flex;align-items:center;gap:6px;padding:3px 9px;border:1px solid var(--line);border-radius:3px;color:var(--dim);font-size:13px}
.lamp i{width:9px;height:9px;border-radius:50%;background:#2a3140;display:inline-block}
.lamp.live{color:var(--text);border-color:var(--c)} .lamp.live i{background:var(--c);box-shadow:0 0 9px var(--c)}
#netinfo{margin-left:auto;font-family:var(--mono);font-size:13px;color:var(--dim);text-align:right}
#netinfo b{color:var(--text);font-weight:400}
#stopAll{display:none} #stopAll.show{display:block}
#demoBadge{display:none;background:var(--dmx);color:#000;font-weight:700;padding:2px 8px;border-radius:3px;font-size:13px}
#banner{display:none;background:#2a0b10;border-bottom:1px solid var(--bad);padding:8px 14px;color:#ffd0d5}
#banner div+div{margin-top:4px}

#shell{display:grid;grid-template-columns:168px 1fr;min-height:calc(100vh - 52px)}
#rail{border-right:1px solid var(--line);padding:10px 0;display:flex;flex-direction:column}
#rail button{border:0;border-left:3px solid transparent;border-radius:0;background:transparent;text-align:left;padding:11px 16px;font-size:17px;color:var(--dim)}
#rail button:hover{color:var(--text)}
#rail button.sel{color:var(--text);border-left-color:var(--ok);background:var(--panel)}
#content{padding:0 18px 40px;min-width:0}
#subtabs{display:flex;gap:2px;border-bottom:1px solid var(--line);margin:0 -18px 16px;padding:0 18px;overflow-x:auto}
#subtabs button{border:0;border-bottom:3px solid transparent;border-radius:0;background:transparent;padding:11px 14px;color:var(--dim)}
#subtabs button.sel{color:var(--text);border-bottom-color:var(--ok)}
#subtabs:empty{display:none;margin-bottom:0}
#subtabs:empty + #main{padding-top:16px}

.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.tools{margin-bottom:10px}
.split{display:grid;grid-template-columns:330px 1fr;gap:18px;align-items:start}
.box{border:1px solid var(--line);background:var(--panel);border-radius:4px;padding:14px}
.box + .box{margin-top:14px}
.cols2>.box{margin-top:0}
.seg{display:inline-flex;border:1px solid var(--line2);border-radius:3px;overflow:hidden}
.seg button{border:0;border-radius:0;background:transparent;padding:6px 11px;color:var(--dim)}
.seg button.sel{background:var(--text);color:#000;font-weight:600}
.empty{color:var(--dim);padding:18px 4px;max-width:62ch}
table{border-collapse:collapse;width:100%}
th{font-weight:400;color:var(--dim);text-align:left;padding:6px 10px;border-bottom:1px solid var(--line2);white-space:nowrap}
td{padding:6px 10px;border-bottom:1px solid var(--line);vertical-align:middle}
th.num{text-align:right}
tr.pick{cursor:pointer} tr.pick:hover td{background:var(--raise)} tr.sel td{background:#141c2b}
.scroll{overflow:auto;max-width:100%}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:#2a3140;margin-right:7px}
.dot.live{background:var(--ok);box-shadow:0 0 8px var(--ok)} .dot.was{background:var(--dmx)} .dot.bad{background:var(--bad)}
.tag{display:inline-block;padding:1px 7px;border-radius:3px;font-size:12.5px;border:1px solid var(--line2);margin:1px 3px 1px 0}
.tag.warn{border-color:var(--bad);color:var(--bad)}
.c-artnet{color:var(--art)} .c-sacn{color:var(--sacn)} .c-dmx{color:var(--dmx)}

.stream{display:block;width:100%;text-align:left;border:1px solid var(--line);border-left:4px solid var(--c);background:var(--panel);padding:9px 11px;margin-bottom:6px;border-radius:3px}
.stream.sel{border-color:var(--c);background:#101724}
.stream.off{opacity:.55}
.stream .t{display:flex;justify-content:space-between;font-size:17px}
.stream .t b{font-weight:600}
.stream .s{color:var(--dim);font-size:13px;white-space:normal}
canvas{display:block;width:100%;background:#000;border:1px solid var(--line);border-radius:3px}
#readout{font-family:var(--mono);height:22px;color:var(--dim);margin-top:6px}

.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}
.tile{border:1px solid var(--line);background:var(--panel);padding:10px 12px;border-radius:3px}
.tile .v{font-family:var(--mono);font-size:24px} .tile .k{color:var(--dim);font-size:13px}
.tile.warn .v{color:var(--bad)}

.faders{display:grid;grid-template-columns:repeat(24,minmax(28px,1fr));gap:4px;user-select:none}
.fader{display:flex;flex-direction:column;align-items:center;gap:3px;touch-action:none;cursor:ns-resize}
.fader .track{position:relative;width:100%;height:170px;background:#000;border:1px solid var(--line2);border-radius:3px;overflow:hidden}
.fader .fill{position:absolute;left:0;right:0;bottom:0;background:var(--ok)}
.fader .val{font-family:var(--mono);font-size:12px}
.fader .ch{font-family:var(--mono);font-size:12px;color:var(--dim)}

.scenes{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:10px}
.scene{border:1px solid var(--line);background:var(--panel);border-radius:4px;padding:10px}
.scene.used{border-color:var(--line2)}
.scene .nm{font-size:17px;margin-bottom:6px;display:flex;justify-content:space-between;gap:8px}
.scene canvas{height:22px;margin-bottom:8px}

.form{display:grid;grid-template-columns:max-content 1fr;gap:9px 14px;align-items:center;max-width:640px}
.form > label{margin:0}
.bigtc{font-family:var(--mono);font-size:clamp(34px,5.1vw,84px);line-height:1;letter-spacing:1px;margin:6px 0 10px;white-space:nowrap}
.bigtc.live{color:var(--ok);text-shadow:0 0 22px rgba(166,255,61,.45)}
.bigtc.stale{color:#3a4353}
.cols2{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px}.cols2>*{min-width:0}
#toast{position:fixed;bottom:18px;left:50%;transform:translateX(-50%);background:var(--text);color:#000;padding:9px 16px;border-radius:4px;display:none;z-index:20;max-width:80vw;font-weight:600}
#toast.bad{background:var(--bad)}
.kv{display:grid;grid-template-columns:max-content 1fr;gap:4px 16px} .kv dt{color:var(--dim)} .kv dd{margin:0;font-family:var(--mono)}
.log td{font-family:var(--mono);font-size:13px;padding:3px 8px;white-space:nowrap}
.log .tx td{color:var(--art)} .log .rx td{color:var(--ok)}
.pinghist{display:flex;align-items:flex-end;gap:1px;height:70px;border:1px solid var(--line);padding:3px;background:#000}
.pinghist i{flex:1;background:var(--ok);min-width:2px} .pinghist i.lost{background:var(--bad);height:100%}
td label{white-space:nowrap}
@media (max-width:900px){
  .bigtc{font-size:clamp(34px,11vw,84px)}
  #shell{grid-template-columns:1fr} #rail{flex-direction:row;overflow-x:auto;border-right:0;border-bottom:1px solid var(--line);padding:0}
  #rail button{border-left:0;border-bottom:3px solid transparent;padding:10px 14px} #rail button.sel{border-bottom-color:var(--ok)}
  .split,.cols2{grid-template-columns:1fr} .faders{grid-template-columns:repeat(12,1fr)}
}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
</style>
</head>
<body>
<div id="top">
  <div id="brand">ShowNet <span>Tester</span></div>
  <span id="demoBadge" title="Started with --demo: a simulated console, node and fixtures on this computer">Demo rig</span>
  <div class="lamps" id="lamps"></div>
  <button id="stopAll" class="danger" title="Switch every output off">Stop all outputs</button>
  <div id="netinfo"></div>
</div>
<div id="banner"></div>
<div id="shell">
  <nav id="rail" aria-label="Sections"></nav>
  <div id="content">
    <div id="subtabs" role="tablist"></div>
    <div id="main"></div>
  </div>
</div>
<div id="toast" role="status"></div>

<script>
'use strict';
/* ---------- helpers ---------- */
const $=(s,r=document)=>r.querySelector(s), $$=(s,r=document)=>[...r.querySelectorAll(s)];
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const clamp=(v,a,b)=>v<a?a:v>b?b:v;
const hex2bytes=h=>{const a=new Uint8Array(h.length>>1);for(let i=0;i<a.length;i++)a[i]=parseInt(h.substr(i*2,2),16);return a;};
const fmt1=v=>v==null?'-':(Math.round(v*10)/10).toFixed(1);
const css=n=>getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const COL={artnet:'--art',sacn:'--sacn',dmx:'--dmx'};
const colorFor=key=>css(COL[String(key).split(':')[0]]||'--ok');
async function api(path,body){
  const o=body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)};
  const r=await fetch('/api/'+path,o);
  const j=await r.json().catch(()=>({error:'Unreadable reply'}));
  if(!r.ok) throw new Error(j.error||('Error '+r.status));
  return j;
}
let toastT=0;
function toast(msg,bad){const t=$('#toast');t.textContent=msg;t.className=bad?'bad':'';t.style.display='block';clearTimeout(toastT);toastT=setTimeout(()=>t.style.display='none',bad?5200:2200);}
async function act(path,body,okMsg){try{const r=await api(path,body);if(okMsg)toast(okMsg);return r;}catch(e){toast(e.message,true);return null;}}
function streamName(k){const [p,u]=String(k).split(':');return p==='artnet'?'Art-Net '+u:p==='sacn'?'sACN '+u:p==='dmx'?'DMX in (USB)':k;}
function streamOpts(streams,sel){return streams.map(s=>`<option value="${esc(s.key)}"${s.key===sel?' selected':''}>${esc(streamName(s.key))}${s.active?'':' (stopped)'}</option>`).join('');}
function age(a){return a==null?'':a<3?'now':a<90?Math.round(a)+' s ago':a<5400?Math.round(a/60)+' min ago':Math.round(a/3600)+' h ago';}
function busyInside(root){const a=document.activeElement;return a&&root.contains(a)&&/^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName);}

const S={sec:'dmx',tab:{dmx:'receive',eth:'status'},viewKey:'',mode:'bars',fmt:'dec',flick:false,streams:[],status:null,
         faders:new Uint8Array(512),faderPage:0,pending:new Map(),dragging:false,txView:'faders',rdmSel:'',pktSince:0,pktFrozen:false};

/* ---------- DMX canvas ---------- */
function drawDmx(cv,data,o){
  o=o||{};const mode=o.mode||'bars',col=o.color||css('--ok'),amber=css('--dmx');
  const dpr=window.devicePixelRatio||1,W=Math.max(320,cv.clientWidth|0);
  let L;
  if(mode==='bars'){const cols=W>=720?128:64;L={mode,cols,rows:512/cols,cw:W/cols,chh:86,per:1};}
  else if(mode==='grid'){const cols=W>=840?32:W>=420?16:8;L={mode,cols,rows:512/cols,cw:W/cols,chh:22,per:1};}
  else{const per=mode==='rgbw'?4:3,n=Math.floor(512/per),cols=W>=1000?34:W>=560?17:10;L={mode,cols,rows:Math.ceil(n/cols),cw:W/cols,chh:Math.min(30,W/cols),per,n};}
  const H=Math.ceil(L.rows*L.chh)+2;
  if(cv.width!==Math.round(W*dpr)||cv.height!==Math.round(H*dpr)){cv.width=Math.round(W*dpr);cv.height=Math.round(H*dpr);cv.style.height=H+'px';}
  cv._L=L;
  const g=cv.getContext('2d');g.setTransform(dpr,0,0,dpr,0,0);g.clearRect(0,0,W,H);
  const fl=o.flick;
  if(mode==='bars'){
    const bh=L.chh-18;g.font='10px '+css('--mono');g.textBaseline='top';
    for(let r=0;r<L.rows;r++){
      const y0=r*L.chh;g.fillStyle='#0d1118';g.fillRect(0,y0,W,bh);
      for(let c=0;c<L.cols;c++){
        const i=r*L.cols+c,v=data[i],x=c*L.cw;
        const ch=fl&&fl.cnt[i]>0;
        if(ch){g.fillStyle='rgba(255,178,36,.28)';const a=fl.min[i]/255*bh,b=fl.max[i]/255*bh;g.fillRect(x,y0+bh-b,Math.max(1,L.cw-1),Math.max(2,b-a));}
        if(v){g.fillStyle=ch?amber:col;const h=v/255*bh;g.fillRect(x,y0+bh-h,Math.max(1,L.cw-1),h);}
        if(c%16===0){g.fillStyle='#5d6a80';g.fillText(String(i+1),x+1,y0+bh+3);g.fillStyle='#1b2230';g.fillRect(x,y0,1,bh);}
      }
    }
  }else if(mode==='grid'){
    g.font='11px '+css('--mono');g.textAlign='center';g.textBaseline='middle';
    const f=o.fmt||'dec';
    for(let i=0;i<512;i++){
      const c=i%L.cols,r=(i/L.cols)|0,x=c*L.cw,y=r*L.chh,v=data[i];
      g.globalAlpha=v/255;g.fillStyle=col;g.fillRect(x+1,y+1,L.cw-2,L.chh-2);g.globalAlpha=1;
      if(fl&&fl.cnt[i]>0){g.strokeStyle=amber;g.lineWidth=2;g.strokeRect(x+1.5,y+1.5,L.cw-3,L.chh-3);}
      const t=f==='hex'?v.toString(16).toUpperCase().padStart(2,'0'):f==='pct'?String(Math.round(v/2.55)):String(v);
      g.fillStyle=v>150?'#000':v?'#fff':'#3d4758';g.fillText(t,x+L.cw/2,y+L.chh/2+1);
    }
    g.textAlign='left';
  }else{
    const s=Math.min(L.cw,L.chh)-2;
    for(let p=0;p<L.n;p++){
      const c=p%L.cols,r=(p/L.cols)|0,b=p*L.per;
      let R=data[b],G=data[b+1],B=data[b+2];
      if(L.per===4){const w=data[b+3];R=Math.min(255,R+w);G=Math.min(255,G+w);B=Math.min(255,B+w);}
      g.fillStyle='#0d1118';g.fillRect(c*L.cw+1,r*L.chh+1,s,s);
      g.fillStyle=`rgb(${R},${G},${B})`;g.fillRect(c*L.cw+1,r*L.chh+1,s,s);
    }
  }
}
function dmxHit(cv,ev){
  const L=cv._L;if(!L)return -1;const r=cv.getBoundingClientRect(),x=ev.clientX-r.left,y=ev.clientY-r.top;
  const c=Math.floor(x/L.cw),row=Math.floor(y/L.chh);if(c<0||c>=L.cols||row<0||row>=L.rows)return -1;
  const i=(row*L.cols+c)*L.per;return i<512?i:-1;
}
function drawStrip(cv,data,col){
  const W=256,H=22;cv.width=W;cv.height=H;const g=cv.getContext('2d');g.clearRect(0,0,W,H);
  for(let x=0;x<W;x++){const v=Math.max(data[x*2],data[x*2+1]);if(v){g.globalAlpha=.25+.75*v/255;g.fillStyle=col;g.fillRect(x,0,1,H);}}
  g.globalAlpha=1;
}

/* ---------- tabs ---------- */
const SECTIONS=[['dmx','DMX'],['rdm','RDM'],['eth','Ethernet'],['tc','Timecode'],['hw','Hardware tests'],['set','Settings']];
const SUBS={dmx:[['receive','Receive'],['transmit','Transmit'],['scenes','Scenes'],['fx','FX engine'],['timing','Timing'],['recorder','Recorder']],
            eth:[['status','Status'],['protocols','Protocols'],['packets','Packets'],['devices','Devices'],['ping','Ping'],['multicast','Multicast']]};
const T={};   // tab definitions: {every, build(root), tick(), leave()}

/* ===== DMX: receive ===== */
T['dmx/receive']={every:200,n:0,
build(root){
  root.innerHTML=`<div class="split">
   <div><div class="row tools"><button id="rxCI">Clear stopped</button><button id="rxCA">Clear all</button></div><div id="rxList"></div></div>
   <div><div class="row tools">
     <div class="seg" id="vMode">${[['bars','Bars'],['grid','Values'],['rgb','RGB'],['rgbw','RGBW']].map(m=>`<button data-v="${m[0]}">${m[1]}</button>`).join('')}</div>
     <div class="seg" id="vFmt">${[['dec','0-255'],['pct','%'],['hex','Hex']].map(m=>`<button data-v="${m[0]}">${m[1]}</button>`).join('')}</div>
     <button id="vFlick" title="Marks every channel whose level changes, with the range it moved through">Flicker finder</button>
     <button id="vFlickR">Reset</button>
     <span style="flex:1"></span>
     <select id="vScene" aria-label="Scene to store into"></select><button id="vStore">Store to scene</button>
   </div>
   <div id="vHead" class="row" style="margin-bottom:8px"></div>
   <canvas id="dmxCv" height="360"></canvas><div id="readout"></div><div id="flickList" class="dim"></div></div></div>`;
  const cv=$('#dmxCv');
  const seg=(id,key)=>{const el=$(id);const mark=()=>$$('button',el).forEach(b=>b.classList.toggle('sel',b.dataset.v===S[key]));mark();el.onclick=e=>{if(e.target.dataset.v){S[key]=e.target.dataset.v;mark();this.draw();}};};
  seg('#vMode','mode');seg('#vFmt','fmt');
  $('#vFlick').classList.toggle('on',S.flick);
  $('#vFlick').onclick=()=>{S.flick=!S.flick;$('#vFlick').classList.toggle('on',S.flick);this.draw();};
  $('#vFlickR').onclick=()=>act('flicker_reset',{key:S.viewKey},'Flicker finder reset');
  $('#rxCI').onclick=()=>act('rx_clear',{inactive:true});
  $('#rxCA').onclick=()=>act('rx_clear',{});
  $('#vScene').innerHTML=Array.from({length:12},(_,i)=>`<option value="${i+1}">Scene ${i+1}</option>`).join('');
  $('#vStore').onclick=()=>{if(S.viewKey)act('scene',{op:'store',n:+$('#vScene').value,from:S.viewKey},'Stored '+streamName(S.viewKey)+' to scene '+$('#vScene').value);};
  $('#rxList').onclick=e=>{const b=e.target.closest('.stream');if(b){S.viewKey=b.dataset.key;this.list();this.tick();}};
  cv.onmousemove=e=>{const i=dmxHit(cv,e);const d=this.data;if(i<0||!d){$('#readout').textContent='';return;}
    const L=cv._L;let t;
    if(L.per>1)t=`Pixel ${i/L.per+1}, channels ${i+1}-${i+L.per}: `+Array.from(d.slice(i,i+L.per)).join(' / ');
    else t=`Channel ${i+1}: ${d[i]}  (${Math.round(d[i]/2.55)}%, hex ${d[i].toString(16).toUpperCase().padStart(2,'0')})`;
    $('#readout').textContent=t;};
  cv.onmouseleave=()=>$('#readout').textContent='';
  this.onResize=()=>this.draw();window.addEventListener('resize',this.onResize);
},
leave(){window.removeEventListener('resize',this.onResize);},
list(){
  const el=$('#rxList');if(!el)return;
  if(!S.streams.length){el.innerHTML=`<div class="empty">Nothing received yet. Listening for Art-Net on every universe and for sACN universes ${esc(S.sacnRange||'1-16')}. Change the sACN range in Settings.</div>`;return;}
  el.innerHTML=S.streams.map(s=>{
    const src=s.sources.filter(x=>x.age<2.5||!s.active).map(x=>esc(x.name?x.name+' ('+x.ip+')':x.ip)).join(', ');
    return `<button class="stream${s.key===S.viewKey?' sel':''}${s.active?'':' off'}" data-key="${esc(s.key)}" style="--c:var(${COL[s.proto]})">
      <div class="t"><b>${esc(streamName(s.key))}</b><span class="mono">${s.active?s.fps+' fps':'stopped'}</span></div>
      <div class="s">${esc(s.label)}, ${s.packets.toLocaleString()} packets${s.active?'':', last '+age(s.age)}</div>
      <div class="s">${src}</div>
      ${s.multi?'<span class="tag warn">More than one source</span>':''}${s.seq_err?`<span class="tag warn">${s.seq_err} out of sequence</span>`:''}</button>`;}).join('');
},
draw(){
  const cv=$('#dmxCv');if(!cv||!this.data)return;
  drawDmx(cv,this.data,{mode:S.mode,fmt:S.fmt,color:colorFor(S.viewKey),flick:S.flick?this.flick:null});
  const fl=$('#flickList');
  if(S.flick){
    const f=this.flick,ch=[];if(f)for(let i=0;i<512;i++)if(f.cnt[i])ch.push(`${i+1} (${f.min[i]}-${f.max[i]}, ${f.cnt[i]>=255?'255+':f.cnt[i]} changes)`);
    fl.textContent=ch.length?('Changing channels: '+ch.slice(0,40).join(', ')+(ch.length>40?` and ${ch.length-40} more`:'')):'Flicker finder is watching. No channel has changed since the last reset.';
  }else fl.textContent='';
},
async tick(){
  if(this.n++%3===0){const r=await api('rx');S.streams=r.streams;if(!S.viewKey&&r.streams.length)S.viewKey=(r.streams.find(s=>s.active)||r.streams[0]).key;this.list();}
  const h=$('#vHead');
  if(!S.viewKey){this.data=null;if(h)h.innerHTML='';return;}
  const v=await api('view?key='+encodeURIComponent(S.viewKey));
  if(!h)return;
  if(!v.found){h.innerHTML='<span class="dim">This universe is no longer in the list.</span>';return;}
  this.data=hex2bytes(v.hex);
  this.flick=v.flicker?{cnt:hex2bytes(v.flicker.cnt),min:hex2bytes(v.flicker.min),max:hex2bytes(v.flicker.max)}:null;
  h.innerHTML=`<h2 style="margin:0" class="c-${esc(v.proto)}">${esc(streamName(v.key))}</h2><span class="dim">${v.active?v.fps+' packets a second':'stopped '+age(v.age)}, ${v.slots} channels</span>`;
  this.draw();
}};

/* ===== DMX: transmit ===== */
function parseCmd(str){
  const s=str.toLowerCase().replace(/\s+/g,' ').trim();const at=s.indexOf('@');
  if(at<0)throw new Error('Use the form: 1 thru 12 @ 50%');
  const selS=s.slice(0,at).trim();let lv=s.slice(at+1).trim(),val;
  if(/^(full|fl|f)$/.test(lv))val=255;else if(/^(out|off|zero)$/.test(lv))val=0;
  else if(/^\d+(\.\d+)?\s*%$/.test(lv))val=Math.round(parseFloat(lv)*2.55);
  else if(/^\d+$/.test(lv))val=+lv;else throw new Error('Level not understood: '+lv);
  val=clamp(val,0,255);const chans=new Set();
  if(!selS){for(let i=1;i<=512;i++)chans.add(i);}
  else for(const part of selS.split('+')){
    const m=part.trim().match(/^(\d+)\s*(?:thru|through|t|-|>)\s*(\d+)$/)||part.trim().match(/^(\d+)$/);
    if(!m)throw new Error('Channel selection not understood: '+part);
    const a=+m[1],b=m[2]?+m[2]:a;for(let i=Math.min(a,b);i<=Math.max(a,b);i++)if(i>=1&&i<=512)chans.add(i);
  }
  if(!chans.size)throw new Error('No channels between 1 and 512 selected');
  return [...chans].map(c=>[c,val]);
}
function queueFader(ch,v){S.faders[ch-1]=v;S.pending.set(ch,v);}
setInterval(()=>{if(S.pending.size){const set=[...S.pending.entries()];S.pending.clear();api('faders',{set}).catch(()=>{});}},40);

T['dmx/transmit']={every:500,sig:'',
build(root){
  root.innerHTML=`<div class="box"><div class="row" style="justify-content:space-between;margin-bottom:8px"><h2 style="margin:0">Outputs</h2>
     <div class="row"><button id="txAdd" class="primary">Add output</button><button id="txAllOn">Switch all on</button><button id="txAllOff">Switch all off</button></div></div>
     <p class="dim">Every output starts switched off. Nothing is sent until you switch an output on.</p>
     <div class="scroll"><table><thead><tr><th>Sending</th><th>Protocol</th><th>Universe</th><th>Send to</th><th>Priority</th><th>Data source</th><th>Merge</th><th class="num">Packets sent</th><th></th></tr></thead><tbody id="txRows"></tbody></table></div>
     <div id="txEmpty" class="empty" style="display:none">No outputs yet. Add one to send Art-Net, sACN or USB DMX. The data source can be the live faders, a scene, the FX engine, or any universe being received, which makes this a protocol converter.</div></div>
   <div class="box"><div class="row" style="justify-content:space-between;margin-bottom:10px"><h2 style="margin:0">Live faders</h2>
     <div class="row"><button id="fZero">All to zero</button><button id="fFull">All to full</button></div></div>
     <div class="row tools"><input id="cmd" style="flex:1;min-width:220px;font-family:var(--mono)" placeholder="1 thru 12 @ 50%      1+5+9 @ full      @ 0" aria-label="Command line">
       <button id="cmdGo">Set levels</button></div>
     <p class="dim">Levels are 0 to 255 unless you add a % sign. Leave the channels out to set all 512.</p>
     <div class="row tools"><button id="pgPrev" aria-label="Previous 24 channels">&lt;</button><span id="pgLabel" class="mono"></span><button id="pgNext" aria-label="Next 24 channels">&gt;</button>
       <span style="flex:1"></span>
       <label>Fixture test from channel<input id="fxStart" type="number" min="1" max="512" value="1"></label>
       <select id="fxKind" aria-label="Fixture type"><option value="3">RGB</option><option value="4">RGBW</option></select>
       <label>x<input id="fxCount" type="number" min="1" max="170" value="1" style="width:66px"></label>
       <input id="fxColor" type="color" value="#ff0000" aria-label="Color"><button id="fxApply">Set color</button></div>
     <div class="faders" id="faders"></div></div>
   <div class="box"><div class="row" style="margin-bottom:8px"><h2 style="margin:0">Preview</h2><span id="pvName" class="dim"></span><button id="pvFaders" class="ghost">Show live faders</button></div><canvas id="txCv"></canvas></div>`;
  $('#txAdd').onclick=async()=>{await act('tx_output',{op:'add',proto:'artnet',universe:0,source:'faders'});this.sig='';this.tick();};
  $('#txAllOn').onclick=async()=>{await act('tx_all',{enabled:true});this.sig='';this.tick();};
  $('#txAllOff').onclick=async()=>{await act('tx_all',{enabled:false});this.sig='';this.tick();};
  $('#fZero').onclick=()=>{S.faders.fill(0);act('faders',{fill:0});this.faders();};
  $('#fFull').onclick=()=>{S.faders.fill(255);act('faders',{fill:255});this.faders();};
  const go=()=>{try{const set=parseCmd($('#cmd').value);set.forEach(([c,v])=>S.faders[c-1]=v);act('faders',{set});this.faders();$('#cmd').select();}catch(e){toast(e.message,true);}};
  $('#cmdGo').onclick=go;$('#cmd').onkeydown=e=>{if(e.key==='Enter')go();};
  $('#pgNext').onclick=()=>{S.faderPage=(S.faderPage+1)%22;this.mkFaders();};
  $('#pgPrev').onclick=()=>{S.faderPage=(S.faderPage+21)%22;this.mkFaders();};
  $('#fxApply').onclick=()=>{const st=+$('#fxStart').value||1,k=+$('#fxKind').value,n=clamp(+$('#fxCount').value||1,1,170),c=$('#fxColor').value;
    const rgb=[1,3,5].map(i=>parseInt(c.substr(i,2),16));const set=[];
    for(let i=0;i<n;i++){const b=st+i*k;rgb.forEach((v,j)=>{if(b+j<=512)set.push([b+j,v]);});if(k===4&&b+3<=512)set.push([b+3,0]);}
    set.forEach(([ch,v])=>S.faders[ch-1]=v);act('faders',{set});this.faders();};
  $('#pvFaders').onclick=()=>{S.txView='faders';};
  const rows=$('#txRows');
  rows.onchange=async e=>{const tr=e.target.closest('tr'),f=e.target.dataset.f;if(!tr||!f)return;
    const v=e.target.type==='checkbox'?e.target.checked:e.target.value;
    await act('tx_output',{op:'update',id:+tr.dataset.id,[f]:v});this.sig='';this.tick();};
  rows.onclick=async e=>{const tr=e.target.closest('tr'),a=e.target.dataset.act;if(!tr||!a)return;const id=+tr.dataset.id;
    if(a==='toggle')await act('tx_output',{op:'update',id,enabled:!e.target.classList.contains('on')});
    if(a==='delete')await act('tx_output',{op:'delete',id});
    if(a==='view'){S.txView='out:'+id;return;}
    this.sig='';this.tick();};
  this.mkFaders();
},
mkFaders(){
  const el=$('#faders'),base=S.faderPage*24;$('#pgLabel').textContent=`Channels ${base+1} to ${Math.min(512,base+24)}`;
  el.innerHTML='';
  for(let i=0;i<24;i++){const ch=base+i+1;if(ch>512)break;
    const d=document.createElement('div');d.className='fader';d.tabIndex=0;d.dataset.ch=ch;d.setAttribute('role','slider');d.setAttribute('aria-label','Channel '+ch);
    d.innerHTML=`<span class="val"></span><div class="track"><div class="fill"></div></div><span class="ch">${ch}</span>`;
    const set=e=>{const r=$('.track',d).getBoundingClientRect();const v=clamp(Math.round((r.bottom-e.clientY)/r.height*255),0,255);queueFader(ch,v);this.paint(d);};
    d.onpointerdown=e=>{d.setPointerCapture(e.pointerId);S.dragging=true;set(e);};
    d.onpointermove=e=>{if(e.buttons&&d.hasPointerCapture(e.pointerId))set(e);};
    d.onpointerup=d.onpointercancel=()=>{S.dragging=false;};
    d.onkeydown=e=>{const step={ArrowUp:1,ArrowDown:-1,PageUp:16,PageDown:-16}[e.key];let v=S.faders[ch-1];
      if(step)v=clamp(v+step,0,255);else if(e.key==='Home')v=255;else if(e.key==='End')v=0;else return;e.preventDefault();queueFader(ch,v);this.paint(d);};
    el.appendChild(d);}
  this.faders();
},
paint(d){const v=S.faders[d.dataset.ch-1];$('.fill',d).style.height=(v/2.55)+'%';$('.val',d).textContent=v;d.setAttribute('aria-valuenow',v);},
faders(){$$('#faders .fader').forEach(d=>this.paint(d));},
async tick(){
  const r=await api('tx');const rows=$('#txRows');if(!rows)return;
  if(!S.dragging&&!S.pending.size){S.faders=hex2bytes(r.faders);this.faders();}
  const sig=JSON.stringify([r.outputs.map(o=>[o.id,o.enabled,o.proto,o.universe,o.dest,o.priority,o.source,o.merge]),r.sources,r.usb.open]);
  if(sig!==this.sig&&!busyInside(rows)){
    this.sig=sig;$('#txEmpty').style.display=r.outputs.length?'none':'block';
    rows.innerHTML=r.outputs.map(o=>{
      const srcs=r.sources.some(s=>s.id===o.source)?r.sources:r.sources.concat([{id:o.source,name:streamName(o.source)+' (not seen yet)'}]);
      return `<tr data-id="${o.id}"><td><button data-act="toggle" class="${o.enabled?'on':''}" aria-pressed="${o.enabled}">${o.enabled?'On':'Off'}</button></td>
      <td><select data-f="proto" aria-label="Protocol">${[['artnet','Art-Net'],['sacn','sACN'],['usb','USB DMX']].map(p=>`<option value="${p[0]}"${p[0]===o.proto?' selected':''}>${p[1]}</option>`).join('')}</select></td>
      <td>${o.proto==='usb'?'<span class="dim">-</span>':`<input data-f="universe" type="number" min="${o.proto==='sacn'?1:0}" max="${o.proto==='sacn'?63999:32767}" value="${o.universe}" aria-label="Universe">`}</td>
      <td>${o.proto==='usb'?`<span class="dim">${r.usb.open?esc(r.usb.port):'no interface open'}</span>`:`<input data-f="dest" value="${esc(o.dest)}" placeholder="${o.proto==='sacn'?'multicast':'broadcast '+esc(r.bcast)}" style="width:176px" aria-label="Destination IP address">`}</td>
      <td>${o.proto==='sacn'?`<input data-f="priority" type="number" min="0" max="200" value="${o.priority}" style="width:70px" aria-label="Priority">`:'<span class="dim">-</span>'}</td>
      <td><select data-f="source" aria-label="Data source">${srcs.map(s=>`<option value="${esc(s.id)}"${s.id===o.source?' selected':''}>${esc(s.name)}</option>`).join('')}</select></td>
      <td><label title="Highest level wins between the data source and the live faders"><input type="checkbox" data-f="merge"${o.merge?' checked':''}${o.source==='faders'?' disabled':''}> with faders</label></td>
      <td class="num" data-sent></td><td><div class="row" style="flex-wrap:nowrap"><button data-act="view">Preview</button><button data-act="delete">Remove</button></div></td></tr>`;}).join('');
  }
  r.outputs.forEach(o=>{const c=$(`#txRows tr[data-id="${o.id}"] [data-sent]`);if(c)c.textContent=o.sent.toLocaleString();});
  if(S.txView!=='faders'&&!r.outputs.some(o=>'out:'+o.id===S.txView))S.txView='faders';
  $('#pvName').textContent=S.txView==='faders'?'Live faders':'Output '+(r.outputs.findIndex(o=>'out:'+o.id===S.txView)+1);
  $('#pvFaders').style.display=S.txView==='faders'?'none':'';
  let data=S.faders;if(S.txView!=='faders'){const v=await api('view?key='+encodeURIComponent(S.txView));if(v.found)data=hex2bytes(v.hex);}
  const cv=$('#txCv');if(cv)drawDmx(cv,data,{mode:'bars'});
}};

/* ===== DMX: scenes ===== */
T['dmx/scenes']={every:1000,sig:'',
build(root){
  root.innerHTML=`<div class="row tools"><label>Store from<select id="scFrom"></select></label><span class="dim">Scenes are saved on this computer and survive a restart.</span></div><div class="scenes" id="scGrid"></div>`;
  $('#scGrid').onclick=async e=>{const c=e.target.closest('.scene'),a=e.target.dataset.act;if(!c||!a)return;const n=+c.dataset.n;
    if(a==='store')await act('scene',{op:'store',n,from:$('#scFrom').value},'Stored to scene '+n);
    if(a==='recall')await act('scene',{op:'recall',n},'Scene '+n+' is on the live faders');
    if(a==='clear')await act('scene',{op:'clear',n});
    if(a==='rename'){const nm=prompt('Name for scene '+n,c.dataset.name);if(nm!==null)await act('scene',{op:'rename',n,name:nm});}
    this.sig='';this.tick();};
},
async tick(){
  const [r,rx]=await Promise.all([api('scenes'),api('rx')]);const grid=$('#scGrid');if(!grid)return;
  const from=$('#scFrom');const fsig=JSON.stringify(rx.streams.map(s=>s.key));
  if(from.dataset.sig!==fsig&&document.activeElement!==from){const cur=from.value||'faders';from.dataset.sig=fsig;
    from.innerHTML=`<option value="faders">Live faders</option><option value="fx">FX engine (as it is now)</option>`+streamOpts(rx.streams,cur);from.value=cur;if(!from.value)from.value='faders';}
  const sig=JSON.stringify(r.scenes);if(sig===this.sig)return;this.sig=sig;
  grid.innerHTML=r.scenes.map(s=>`<div class="scene${s.used?' used':''}" data-n="${s.n}" data-name="${esc(s.name)}">
     <div class="nm"><span>${esc(s.name)}</span><span class="dim">${s.used?s.lit+' channels up':'empty'}</span></div><canvas></canvas>
     <div class="row"><button data-act="store">Store</button><button data-act="recall"${s.used?'':' disabled'}>Recall</button><button data-act="rename" class="ghost">Rename</button><button data-act="clear" class="ghost"${s.used?'':' disabled'}>Clear</button></div></div>`).join('');
  r.scenes.forEach((s,i)=>drawStrip($$('#scGrid canvas')[i],s.used?hex2bytes(s.hex):new Uint8Array(512),css('--ok')));
}};

/* ===== DMX: FX ===== */
T['dmx/fx']={every:100,taps:[],loaded:false,
build(root){
  this.loaded=false;
  root.innerHTML=`<div class="cols2"><div class="box"><h2>FX engine</h2>
   <p class="dim">The effect runs whenever an output uses FX engine as its data source.</p>
   <div class="form" id="fxForm">
    <label for="fx_wave">Waveform</label><select id="fx_wave" data-k="wave"><option value="sine">Sine</option><option value="saw">Saw</option><option value="triangle">Triangle</option><option value="pwm">Square (PWM)</option><option value="random">Random</option></select>
    <label for="fx_bpm">Speed, steps a minute</label><div class="row"><input id="fx_bpm" data-k="bpm" type="number" min="1" max="3000"><button id="fxTap">Tap</button></div>
    <label for="fx_start">First channel</label><input id="fx_start" data-k="start" type="number" min="1" max="512">
    <label for="fx_end">Last channel</label><input id="fx_end" data-k="end" type="number" min="1" max="512">
    <label for="fx_group">Channels per step</label><input id="fx_group" data-k="group" type="number" min="1" max="512">
    <label for="fx_repeat">Repeat every, steps (0 = whole range)</label><input id="fx_repeat" data-k="repeat" type="number" min="0" max="512">
    <label for="fx_width">Waveform width, %</label><input id="fx_width" data-k="width" type="number" min="1" max="100">
    <label for="fx_dir">Direction</label><select id="fx_dir" data-k="dir"><option value="fwd">Forward</option><option value="rev">Reverse</option></select>
    <label for="fx_low">Low level</label><input id="fx_low" data-k="low" type="number" min="0" max="255">
    <label for="fx_high">High level</label><input id="fx_high" data-k="high" type="number" min="0" max="255">
    <label for="fx_invert">Invert</label><input id="fx_invert" data-k="invert" type="checkbox">
   </div></div>
   <div class="box"><h2>Ready-made checks</h2>
    <div class="row"><button data-p="walk">Channel walk, one at a time</button><button data-p="flash">Flash the whole range</button><button data-p="wave">Rolling sine wave</button><button data-p="rgb">RGB pixel chase</button><button data-p="rand">Random levels</button></div>
    <h3>Live output of the effect</h3><canvas id="fxCv"></canvas></div></div>`;
  const send=async b=>{const r=await act('fx',b);if(r)this.fill(r);};
  $('#fxForm').onchange=e=>{const k=e.target.dataset.k;if(k)send({[k]:e.target.type==='checkbox'?e.target.checked:e.target.value});};
  $('#fxTap').onclick=()=>{const now=performance.now();this.taps=this.taps.filter(t=>now-t<3000);this.taps.push(now);
    if(this.taps.length>=2){const d=(this.taps[this.taps.length-1]-this.taps[0])/(this.taps.length-1);send({bpm:Math.round(60000/d),restart:true});}};
  root.onclick=e=>{const p=e.target.dataset.p;if(!p)return;const st=+$('#fx_start').value,en=+$('#fx_end').value,n=en-st+1;
    const P={walk:{wave:'pwm',group:1,repeat:0,width:Math.max(1,Math.floor(100/n)),bpm:120,low:0,high:255,invert:false,dir:'fwd'},
             flash:{wave:'pwm',group:Math.max(1,n),repeat:2,width:50,bpm:120,low:0,high:255,invert:false},
             wave:{wave:'sine',group:1,repeat:0,width:100,bpm:240,low:0,high:255,invert:false},
             rgb:{wave:'pwm',group:1,repeat:3,width:34,bpm:60,low:0,high:255,invert:false},
             rand:{wave:'random',group:1,repeat:0,width:100,bpm:240,low:0,high:255,invert:false}}[p];
    send(Object.assign({restart:true},P));};
},
fill(r){$$('#fxForm [data-k]').forEach(i=>{if(document.activeElement===i)return;if(i.type==='checkbox')i.checked=!!r[i.dataset.k];else i.value=r[i.dataset.k];});},
async tick(){
  if(!this.loaded){this.fill(await api('fx'));this.loaded=true;}
  const v=await api('view?key=fx');const cv=$('#fxCv');if(cv)drawDmx(cv,hex2bytes(v.hex),{mode:'bars'});
}};

/* ===== DMX: timing ===== */
T['dmx/timing']={every:500,
build(root){
  root.innerHTML=`<div class="row tools"><label>Universe<select id="tmSel"></select></label><button id="tmReset">Reset statistics</button></div>
   <div id="tmBody"></div><h3>Time between packets, most recent 240</h3><canvas id="tmCv" style="height:180px"></canvas>
   <p class="dim" style="margin-top:12px">This measures packets as they arrive at this computer. Break and mark-after-break lengths of a DMX cable signal need test hardware on the wire; see Hardware tests.</p>`;
  $('#tmSel').onchange=e=>{S.viewKey=e.target.value;this.tick();};
  $('#tmReset').onclick=()=>act('timing_reset',{},'Statistics reset');
},
async tick(){
  const rx=await api('rx');S.streams=rx.streams;const sel=$('#tmSel');if(!sel)return;
  if(!S.viewKey&&rx.streams.length)S.viewKey=rx.streams[0].key;
  const sig=JSON.stringify(rx.streams.map(s=>[s.key,s.active]));
  if(sel.dataset.sig!==sig&&document.activeElement!==sel){sel.dataset.sig=sig;sel.innerHTML=streamOpts(rx.streams,S.viewKey);}
  const body=$('#tmBody');
  if(!S.viewKey){body.innerHTML='<div class="empty">Nothing is being received yet, so there is nothing to time.</div>';return;}
  const t=await api('timing?key='+encodeURIComponent(S.viewKey));if(!t.found){body.innerHTML='<div class="empty">That universe is no longer in the list.</div>';return;}
  const tile=(k,v,warn)=>`<div class="tile${warn?' warn':''}"><div class="v">${v}</div><div class="k">${k}</div></div>`;
  const live=t.sources.filter(s=>s.age<2.5).length;
  body.innerHTML=`<div class="tiles">${tile('packets a second',t.active?t.fps:'0',!t.active)}${tile('average gap, ms',fmt1(t.interval_avg))}${tile('shortest gap, ms',fmt1(t.interval_min))}
    ${tile('longest gap, ms',fmt1(t.interval_max),t.interval_avg&&t.interval_max>t.interval_avg*2.5)}${tile('jitter, ms',fmt1(t.jitter))}${tile('channels in packet',t.slots)}
    ${tile('out of sequence',t.seq_err,t.seq_err>0)}${tile('sources sending now',live,live>1)}${tile('packets counted',t.packets.toLocaleString())}${t.alt_start_codes?tile('non-dimmer start codes',t.alt_start_codes):''}</div>`;
  const cv=$('#tmCv'),dpr=window.devicePixelRatio||1,W=cv.clientWidth,H=180;cv.width=W*dpr;cv.height=H*dpr;const g=cv.getContext('2d');g.setTransform(dpr,0,0,dpr,0,0);
  const d=t.intervals;if(!d.length)return;const top=Math.max(50,Math.max(...d)*1.15);
  g.font='11px '+css('--mono');g.fillStyle='#5d6a80';g.strokeStyle='#1b2230';
  for(let ms=0;ms<=top;ms+=top>200?100:top>100?50:10){const y=H-4-ms/top*(H-14);g.beginPath();g.moveTo(34,y);g.lineTo(W,y);g.stroke();g.fillText(ms+'',2,y+4);}
  g.fillStyle=colorFor(S.viewKey);const bw=(W-36)/240;
  d.forEach((v,i)=>{const h=v/top*(H-14);g.fillRect(36+i*bw,H-4-h,Math.max(1,bw-1),h);});
}};

/* ===== DMX: recorder ===== */
T['dmx/recorder']={every:400,
build(root){
  root.innerHTML=`<div class="box"><h2>Recorder</h2><p class="dim">Record one incoming universe, then play it back in a loop. To send the playback out, give an output the data source Recording playback.</p>
   <div class="row tools"><label>Universe<select id="rcSel"></select></label><button id="rcRec" class="danger">Record</button><button id="rcStop">Stop</button><button id="rcPlay" class="primary">Play in a loop</button></div>
   <div class="tiles" id="rcTiles"></div>
   <h3>Saved recordings</h3><div class="row tools"><input id="rcName" placeholder="Name for this recording" aria-label="Recording name"><button id="rcSave">Save</button></div><div id="rcFiles"></div></div>`;
  $('#rcRec').onclick=()=>act('rec',{op:'start',key:$('#rcSel').value});
  $('#rcStop').onclick=()=>act('rec',{op:'stop'});
  $('#rcPlay').onclick=()=>act('rec',{op:'play'});
  $('#rcSave').onclick=()=>act('rec',{op:'save',name:$('#rcName').value},'Saved');
  $('#rcFiles').onclick=e=>{const n=e.target.dataset.n,a=e.target.dataset.act;if(!a)return;
    if(a==='load')act('rec',{op:'load',name:n},'Loaded '+n);if(a==='del'&&confirm('Delete the recording '+n+'?'))act('rec',{op:'delete',name:n});};
},
async tick(){
  const [r,rx]=await Promise.all([api('rec'),api('rx')]);const sel=$('#rcSel');if(!sel)return;
  const sig=JSON.stringify(rx.streams.map(s=>[s.key,s.active]));
  if(sel.dataset.sig!==sig&&document.activeElement!==sel){const cur=sel.value||S.viewKey;sel.dataset.sig=sig;sel.innerHTML=streamOpts(rx.streams,cur)||'<option value="">nothing received yet</option>';}
  const st={idle:'Stopped',rec:'Recording '+streamName(r.key),play:'Playing'}[r.state];
  const tile=(k,v)=>`<div class="tile"><div class="v">${esc(v)}</div><div class="k">${k}</div></div>`;
  $('#rcTiles').innerHTML=tile('state',st)+tile('frames held',r.frames.toLocaleString())+tile('length, seconds',fmt1(r.state==='rec'?r.pos:r.dur))+(r.state==='play'?tile('playback position, s',fmt1(r.pos)):'')+(r.name?tile('loaded recording',r.name):'');
  $('#rcFiles').innerHTML=r.files.length?'<table>'+r.files.map(f=>`<tr><td>${esc(f)}</td><td style="text-align:right"><button data-act="load" data-n="${esc(f)}">Load</button> <button class="ghost" data-act="del" data-n="${esc(f)}">Delete</button></td></tr>`).join('')+'</table>':'<div class="empty">No saved recordings yet.</div>';
}};

/* ===== RDM ===== */
T['rdm/']={every:700,sig:'',logN:0,
build(root){
  this.sig='';this.logN=0;
  root.innerHTML=`<div class="box"><h2>RDM through an Art-Net node</h2>
    <p class="dim">RDM travels through an Art-Net node that has RDM switched on for the port. Pick the node and the universe of that port.</p>
    <div class="row"><label>Node<select id="rdNode"></select></label><label>IP address<input id="rdIp" placeholder="2.0.0.10" style="width:150px"></label>
     <label>Universe<input id="rdUni" type="number" min="0" max="32767" value="0"></label>
     <button id="rdFull" class="primary">Search for devices</button><button id="rdList">Read the node's list</button><button id="rdScan" class="ghost">Look for nodes</button><button id="rdClear" class="ghost">Clear</button></div>
    <div id="rdBusy" class="dim" style="margin-top:8px;min-height:20px"></div></div>
   <div class="split" style="grid-template-columns:minmax(0,1.3fr) minmax(0,1fr);margin-top:14px">
    <div class="box"><h2>Devices</h2><div class="scroll"><table><thead><tr><th></th><th>UID</th><th>Label</th><th>Model</th><th class="num">Address</th><th class="num">Channels</th><th></th></tr></thead><tbody id="rdRows"></tbody></table></div><div id="rdEmpty" class="empty"></div></div>
    <div class="box" id="rdDev"><div class="empty">Pick a device to see and change its settings.</div></div></div>
   <div class="box" style="margin-top:14px"><div class="row" style="justify-content:space-between"><h2 style="margin:0">RDM traffic</h2><button id="rdLogClear" class="ghost">Clear log</button></div>
    <p class="dim">Every RDM message this computer sends, receives or overhears on Art-Net, newest first.</p>
    <div class="scroll" style="max-height:300px"><table class="log"><thead><tr><th>Time</th><th></th><th>From</th><th>To</th><th>Command</th><th>Parameter</th><th>Data</th></tr></thead><tbody id="rdLog"></tbody></table></div></div>`;
  $('#rdNode').onchange=e=>{const [ip,u]=e.target.value.split('|');if(ip){$('#rdIp').value=ip;$('#rdUni').value=u;}};
  const go=full=>act('rdm_discover',{ip:$('#rdIp').value,universe:+$('#rdUni').value,full});
  $('#rdFull').onclick=()=>go(true);$('#rdList').onclick=()=>go(false);
  $('#rdScan').onclick=()=>act('artpoll',{},'Asked every Art-Net node to answer');
  $('#rdClear').onclick=async()=>{await act('rdm_clear',{});S.rdmSel='';$('#rdDev').innerHTML='<div class="empty">Pick a device to see and change its settings.</div>';this.sig='';};
  $('#rdLogClear').onclick=async()=>{await act('rdm_clear',{log:true});$('#rdLog').innerHTML='';};
  $('#rdRows').onclick=async e=>{const tr=e.target.closest('tr');if(!tr)return;const key=tr.dataset.key;
    if(e.target.dataset.act==='ident'){await act('rdm_set',{key,what:'identify',value:!e.target.classList.contains('on')});this.sig='';return;}
    S.rdmSel=key;this.sig='';this.detail(key);};
  api('artpoll',{}).catch(()=>{});
},
async detail(key){
  const box=$('#rdDev');box.innerHTML='<div class="empty">Reading the device.</div>';
  const d=await act('rdm_detail',{key});if(!d||!$('#rdDev'))return;if(S.rdmSel!==key)return;
  if(!d.info){box.innerHTML='<div class="empty">The device did not answer. Check the node, the universe and the cable, then try again.</div>';return;}
  const i=d.info;
  box.innerHTML=`<div class="row" style="justify-content:space-between"><h2 style="margin:0">${esc(d.label||d.model||d.uid)}</h2><div class="row"><button id="dvId" class="${d.identify?'on':''}">${d.identify?'Identifying':'Identify'}</button><button id="dvRef" class="ghost">Read again</button></div></div>
   <dl class="kv" style="margin:12px 0"><dt>UID</dt><dd>${esc(d.uid)}</dd><dt>Manufacturer</dt><dd>${esc(d.manufacturer)}</dd><dt>Model</dt><dd>${esc(d.model)} (${esc(i.model_id)})</dd>
    <dt>Software</dt><dd>${esc(d.software)}</dd><dt>Channels used</dt><dd>${i.footprint}</dd><dt>Sub-devices</dt><dd>${i.subdevices}</dd><dt>RDM version</dt><dd>${esc(i.protocol)}</dd><dt>Reached through</dt><dd>${esc(d.ip)}, universe ${d.universe}</dd></dl>
   <div class="form"><label for="dvAddr">DMX start address</label><div class="row"><input id="dvAddr" type="number" min="1" max="512" value="${i.address}"><button data-set="address">Set address</button></div>
    <label for="dvPers">Personality</label><div class="row"><select id="dvPers">${d.personalities.map(p=>`<option value="${p.n}"${p.n===i.personality?' selected':''}>${p.n}: ${esc(p.name||'(no name)')}${p.footprint!=null?', '+p.footprint+' ch':''}</option>`).join('')||`<option value="${i.personality}">${i.personality}</option>`}</select><button data-set="personality">Set personality</button></div>
    <label for="dvLabel">Device label</label><div class="row"><input id="dvLabel" maxlength="32" value="${esc(d.label)}"><button data-set="label">Set label</button></div></div>
   ${d.sensors.length?`<h3>Sensors</h3><table><thead><tr><th>Sensor</th><th class="num">Now</th><th class="num">Lowest</th><th class="num">Highest</th><th class="num">Range</th></tr></thead><tbody>${d.sensors.map(s=>{const f=v=>v==null?'-':(Math.round(v*s.scale*100)/100)+' '+esc(s.unit);return `<tr><td>${esc(s.name)}</td><td class="num">${f(s.value)}</td><td class="num">${f(s.low)}</td><td class="num">${f(s.high)}</td><td class="num">${f(s.rmin)} to ${f(s.rmax)}</td></tr>`;}).join('')}</tbody></table>`:''}
   <h3>Any other parameter</h3><div class="row"><select id="dvCc" aria-label="Command"><option value="get">GET</option><option value="set">SET</option></select>
     <input id="dvPid" placeholder="PID, hex e.g. 0400" style="width:150px" class="mono" list="dvPids" aria-label="Parameter ID"><datalist id="dvPids">${d.pids.map(p=>`<option value="${esc(p.pid)}">${esc(p.name)}</option>`).join('')}</datalist>
     <input id="dvData" placeholder="data bytes, hex" style="width:160px" class="mono" aria-label="Data bytes"><button id="dvSend">Send</button></div><div id="dvOut" class="mono" style="margin-top:8px;word-break:break-all"></div>
   ${d.pids.length?`<h3>Parameters this device says it supports</h3><div>${d.pids.map(p=>`<span class="tag mono" title="${esc(p.name)}">${esc(p.pid)} ${esc(p.name)}</span>`).join('')}</div>`:''}`;
  $('#dvId').onclick=async()=>{await act('rdm_set',{key,what:'identify',value:!d.identify});this.detail(key);this.sig='';};
  $('#dvRef').onclick=()=>this.detail(key);
  box.onclick=async e=>{const w=e.target.dataset.set;if(!w)return;const val={address:$('#dvAddr').value,personality:$('#dvPers').value,label:$('#dvLabel').value}[w];
    const r=await act('rdm_set',{key,what:w,value:val});if(r){toast(r.ok?'Device updated':'The device refused: '+(r.reason||r.status),!r.ok);this.detail(key);this.sig='';}};
  $('#dvSend').onclick=async()=>{const r=await act('rdm_raw',{key,cc:$('#dvCc').value,pid:'0x'+$('#dvPid').value.replace(/^0x/i,''),data:$('#dvData').value});
    if(r)$('#dvOut').textContent=r.ok?('Answer: '+(r.pd||'(no data)')+(r.text?'   "'+r.text+'"':'')):('No luck: '+(r.reason||r.status));};
},
async tick(){
  const r=await api('rdm');const rows=$('#rdRows');if(!rows)return;
  $('#rdBusy').textContent=r.busy||r.error||'';$('#rdBusy').style.color=r.error&&!r.busy?css('--bad'):'';
  $('#rdFull').disabled=$('#rdList').disabled=!!r.busy;
  const nsel=$('#rdNode'),nsig=JSON.stringify(r.nodes);
  if(nsel.dataset.sig!==nsig&&document.activeElement!==nsel){nsel.dataset.sig=nsig;const opts=[];
    r.nodes.forEach(n=>n.universes.forEach(u=>opts.push(`<option value="${esc(n.ip)}|${u}">${esc(n.name||n.ip)}, universe ${u}${n.rdm?'':' (says no RDM)'}</option>`)));
    nsel.innerHTML='<option value="">'+(opts.length?'choose a node port':'no nodes found yet')+'</option>'+opts.join('');
    if(!$('#rdIp').value&&r.nodes.length){$('#rdIp').value=r.nodes[0].ip;if(r.nodes[0].universes.length)$('#rdUni').value=r.nodes[0].universes[0];}}
  const sig=JSON.stringify([r.devices,S.rdmSel]);
  if(sig!==this.sig){this.sig=sig;
    rows.innerHTML=r.devices.map(d=>`<tr class="pick${d.key===S.rdmSel?' sel':''}" data-key="${esc(d.key)}"><td><span class="dot ${d.online?'live':d.online===false?'bad':''}" title="${d.online?'answering':d.online===false?'not answering':'not read yet'}"></span></td>
      <td class="mono">${esc(d.uid)}</td><td>${esc(d.label)}</td><td>${esc(d.model)}<div class="dim">${esc(d.manufacturer)}</div></td><td class="num">${d.info?d.info.address:''}</td><td class="num">${d.info?d.info.footprint:''}</td>
      <td><button data-act="ident" class="${d.identify?'on':''}">${d.identify?'Identifying':'Identify'}</button></td></tr>`).join('');
    $('#rdEmpty').textContent=r.devices.length?'':'No devices yet. Choose a node port above and search.';}
  const log=$('#rdLog');const fresh=r.log.filter(l=>l.n>this.logN);
  if(fresh.length){this.logN=r.log[r.log.length-1].n;
    const dir={tx:'sent',rx:'answer',seen:'overheard'};
    log.insertAdjacentHTML('afterbegin',fresh.reverse().map(l=>`<tr class="${esc(l.dir)}"><td>${new Date(l.t*1000).toLocaleTimeString()}</td><td>${dir[l.dir]||''}</td><td>${esc(l.src)}</td><td>${esc(l.dest)}</td>
      <td>${esc(l.cc)}${l.rtype===2&&/RESP/.test(l.cc)?' NACK':''}</td><td>${esc(l.pid)} ${esc(l.pidname)}</td><td>${esc(l.pd)}${l.ok?'':' <span class="c-dmx">bad checksum</span>'}</td></tr>`).join(''));
    while(log.children.length>300)log.lastChild.remove();}
}};

/* ===== Ethernet ===== */
T['eth/status']={every:1000,
build(root){root.innerHTML=`<div class="tiles" id="nsTiles"></div><h3>Traffic this app can see, last 90 seconds (kilobits a second)</h3><canvas id="nsCv" style="height:150px"></canvas>
  <h3>Network adapters on this computer</h3><div class="scroll"><table><thead><tr><th></th><th>Adapter</th><th>IP address</th><th>Subnet mask</th><th>Broadcast address</th></tr></thead><tbody id="nsIf"></tbody></table></div>
  <p class="dim" style="margin-top:12px">Change the adapter in Settings. Link speed, duplex and dropped-frame counters belong to the adapter's driver; your operating system's adapter status shows them.</p>`;},
async tick(){
  const n=await api('net');const t=$('#nsTiles');if(!t)return;
  const tile=(k,v)=>`<div class="tile"><div class="v">${esc(v)}</div><div class="k">${k}</div></div>`;
  t.innerHTML=tile('this computer',n.iface.ip)+tile('subnet mask',n.iface.mask)+tile('receiving, kbit/s',fmt1(n.rates.rx_kbps))+tile('receiving, packets/s',n.rates.rx_pps)
    +tile('sending, kbit/s',fmt1(n.rates.tx_kbps))+tile('sending, packets/s',n.rates.tx_pps)+tile('packets received',n.counters.rx_packets.toLocaleString())+tile('packets sent',n.counters.tx_packets.toLocaleString())+tile('multicast groups joined',n.groups);
  $('#nsIf').innerHTML=n.interfaces.map(f=>`<tr><td><span class="dot ${f.ip===n.iface.ip?'live':''}"></span></td><td>${esc(f.name)}</td><td class="mono">${esc(f.ip)}</td><td class="mono">${esc(f.mask)}</td><td class="mono">${esc(f.bcast)}</td></tr>`).join('');
  const cv=$('#nsCv'),dpr=window.devicePixelRatio||1,W=cv.clientWidth,H=150;cv.width=W*dpr;cv.height=H*dpr;const g=cv.getContext('2d');g.setTransform(dpr,0,0,dpr,0,0);
  const h=n.hist;const top=Math.max(10,...h.map(x=>Math.max(x[0],x[1])))*1.15;
  g.font='11px '+css('--mono');g.fillStyle='#5d6a80';g.fillText(Math.round(top)+'',2,12);g.fillText('0',2,H-4);
  [[0,css('--ok')],[1,css('--art')]].forEach(([k,c])=>{g.strokeStyle=c;g.lineWidth=2;g.beginPath();h.forEach((x,i)=>{const px=40+i*(W-44)/89,py=H-4-x[k]/top*(H-16);i?g.lineTo(px,py):g.moveTo(px,py);});g.stroke();});
  g.fillStyle=css('--ok');g.fillText('receiving',W-150,12);g.fillStyle=css('--art');g.fillText('sending',W-70,12);
}};
T['eth/protocols']={every:1000,
build(root){root.innerHTML=`<div class="scroll"><table><thead><tr><th>Protocol</th><th>State</th><th class="num">Packets/s</th><th class="num">kbit/s</th><th class="num">Packets</th><th>Coming from</th><th>How it is recognized</th></tr></thead><tbody id="pdRows"></tbody></table></div>
  <p class="dim" style="margin-top:12px">This listens on each protocol's usual port and multicast group. It sees broadcast traffic, multicast it has joined and anything sent to this computer. It cannot see traffic between two other devices on a switch; that needs a mirrored switch port and a packet capture tool. Much video and laser control is such traffic: Barco and Christie projector commands, Barco Event Master, Blackmagic ATEM, HyperDeck and Videohub control, LED processor web control and laser data sent straight to an FB4 will not show here, so "not detected" does not mean the device is absent. OSC has no fixed port, and its usual ports often belong to programs on this computer, so add the OSC port you care about under Extra UDP ports to watch in Settings.</p>`;},
async tick(){const r=await api('detector');const el=$('#pdRows');if(!el)return;
  el.innerHTML=r.protocols.map(p=>`<tr><td style="font-size:17px">${esc(p.name)}</td><td><span class="dot ${p.state==='active'?'live':p.state==='seen'?'was':''}"></span>${p.state==='active'?'active':p.state==='seen'?'was active, last '+age(p.age):'not detected'}</td>
    <td class="num">${p.state==='active'?p.pps:''}</td><td class="num">${p.state==='active'?p.kbps:''}</td><td class="num">${p.packets?p.packets.toLocaleString():''}</td>
    <td class="mono">${esc(p.sources.join(', '))}${p.source_count>p.sources.length?' +'+(p.source_count-p.sources.length):''}</td><td class="dim">${esc(p.note)}</td></tr>`).join('');}};
T['eth/packets']={every:400,
build(root){S.pktSince=0;root.innerHTML=`<div class="row tools"><button id="pkFreeze">Freeze</button><button id="pkClear">Clear</button><label>Show only<input id="pkFilter" placeholder="protocol, address or text" style="width:240px"></label></div>
  <div class="scroll" style="max-height:70vh"><table class="log"><thead><tr><th>Time</th><th>Protocol</th><th>From</th><th>To port</th><th class="num">Bytes</th><th>Contents</th></tr></thead><tbody id="pkRows"></tbody></table></div>`;
  $('#pkFreeze').onclick=e=>{S.pktFrozen=!S.pktFrozen;e.target.classList.toggle('on',S.pktFrozen);e.target.textContent=S.pktFrozen?'Frozen':'Freeze';};
  $('#pkFreeze').classList.toggle('on',S.pktFrozen);
  $('#pkClear').onclick=()=>{$('#pkRows').innerHTML='';};},
async tick(){
  if(S.pktFrozen)return;const r=await api('packets?since='+S.pktSince);const el=$('#pkRows');if(!el)return;S.pktSince=r.seq;
  const f=$('#pkFilter').value.toLowerCase();
  const rows=r.packets.filter(p=>!f||(p[2]+' '+p[3]+' '+p[7]).toLowerCase().includes(f)).slice(-120).reverse();
  if(rows.length){el.insertAdjacentHTML('afterbegin',rows.map(p=>{const d=new Date(p[1]*1000);
    return `<tr><td>${d.toLocaleTimeString()}.${String(d.getMilliseconds()).padStart(3,'0')}</td><td>${esc(p[2])}</td><td>${esc(p[3])}:${p[4]}</td><td>${p[5]}</td><td class="num">${p[6]}</td><td>${esc(p[7])}</td></tr>`;}).join(''));
    while(el.children.length>400)el.lastChild.remove();}
}};
T['eth/devices']={every:1500,
build(root){root.innerHTML=`<div class="row tools"><button id="dvPoll" class="primary">Find Art-Net nodes</button><button id="dvSweep">Ping every address on this network</button><label><input type="checkbox" id="dvAuto"> keep asking Art-Net nodes every 4 seconds</label><button id="dvClear" class="ghost">Clear</button><span id="dvProg" class="dim"></span></div>
  <h3>Art-Net nodes</h3><div class="scroll"><table><thead><tr><th>Name</th><th>IP address</th><th>MAC address</th><th>Ports</th><th>Firmware</th><th>RDM</th><th>Status report</th><th>Seen</th></tr></thead><tbody id="dvNodes"></tbody></table></div>
  <h3>Everything seen on the network</h3><div class="scroll"><table><thead><tr><th>IP address</th><th>MAC address</th><th>Name</th><th>Talking</th><th class="num">Ping, ms</th><th>Seen</th></tr></thead><tbody id="dvAll"></tbody></table></div>
  <p class="dim" style="margin-top:12px">Devices show up when they send something this computer can hear, or when they answer a ping. A quiet device on a managed switch can stay invisible.</p>`;
  $('#dvPoll').onclick=()=>act('artpoll',{},'Asked every Art-Net node to answer');
  $('#dvSweep').onclick=()=>act('sweep',{});
  $('#dvAuto').onchange=e=>act('settings',{auto_poll:e.target.checked});
  $('#dvClear').onclick=()=>act('devices_clear',{});
  api('artpoll',{}).catch(()=>{});},
async tick(){const r=await api('devices');const el=$('#dvNodes');if(!el)return;
  if(document.activeElement!==$('#dvAuto'))$('#dvAuto').checked=r.auto_poll;
  const sw=r.sweep;$('#dvProg').textContent=sw.running?`Pinging ${sw.done} of ${sw.total}, ${sw.found} answered`:(sw.note||(sw.total?`${sw.found} of ${sw.total} addresses answered a ping`:''));
  $('#dvSweep').disabled=sw.running;
  el.innerHTML=r.nodes.map(n=>`<tr><td style="font-size:17px">${esc(n.short||n.long)}<div class="dim" style="font-size:13px">${esc(n.long)}</div></td><td class="mono">${esc(n.seen_from)}</td><td class="mono">${esc(n.mac)}</td>
    <td>${n.ports.map(p=>`<span class="tag">${p.dir==='out'?'out':'in'} ${p.universe}</span>`).join('')}</td><td class="mono">${esc(n.firmware)}</td><td>${n.rdm?'yes':'no'}</td><td class="dim">${esc(n.report)}</td><td>${age(n.age)}</td></tr>`).join('')
    ||'<tr><td colspan="8" class="empty">No Art-Net node has answered yet.</td></tr>';
  $('#dvAll').innerHTML=r.devices.map(d=>`<tr><td class="mono">${esc(d.ip)}${d.local?' <span class="dim">(this computer)</span>':''}</td><td class="mono">${esc(d.mac)}</td><td>${esc(d.name)}<div class="dim">${esc(d.detail)}</div></td>
    <td>${d.protos.map(p=>`<span class="tag">${esc(p)}</span>`).join('')}</td><td class="num">${d.ping==null?'':fmt1(d.ping)}</td><td>${age(d.age)}</td></tr>`).join('')
    ||'<tr><td colspan="6" class="empty">Nothing seen yet.</td></tr>';}};
T['eth/ping']={every:500,
build(root){root.innerHTML=`<div class="box"><div class="row"><label>IP address<input id="pgDest" placeholder="2.0.0.10" style="width:170px"></label><label>Size, bytes<input id="pgSize" type="number" min="1" max="1024" value="32"></label>
   <label>Every, seconds<input id="pgInt" type="number" min="0.2" max="60" step="0.1" value="1"></label><button id="pgRun" class="primary">Start ping</button><button id="pgStop">Stop</button></div></div>
   <div class="tiles" id="pgTiles" style="margin:14px 0"></div><div class="pinghist" id="pgHist"></div>
   <p class="dim" style="margin-top:12px">Uses the ping built into your operating system, so the shortest interval is 0.2 seconds. This computer always answers pings from other devices unless its firewall blocks them.</p>`;
  $('#pgRun').onclick=()=>act('ping',{op:'start',dest:$('#pgDest').value,size:+$('#pgSize').value,interval:+$('#pgInt').value});
  $('#pgStop').onclick=()=>act('ping',{op:'stop'});
  $('#pgDest').onkeydown=e=>{if(e.key==='Enter')$('#pgRun').click();};},
async tick(){const p=await api('ping');const t=$('#pgTiles');if(!t)return;
  if(p.dest&&!$('#pgDest').value&&document.activeElement!==$('#pgDest'))$('#pgDest').value=p.dest;
  const lost=p.sent-p.recv;const tile=(k,v,w)=>`<div class="tile${w?' warn':''}"><div class="v">${esc(v)}</div><div class="k">${k}</div></div>`;
  t.innerHTML=tile('state',p.running?'pinging '+p.dest:'stopped')+tile('sent',p.sent)+tile('answered',p.recv)+tile('lost',lost+(p.sent?' ('+Math.round(lost/p.sent*100)+'%)':''),lost>0)
    +tile('fastest, ms',fmt1(p.min))+tile('average, ms',fmt1(p.avg))+tile('slowest, ms',fmt1(p.max))+(p.note?tile('problem',p.note,true):'');
  const top=Math.max(1,...p.history.map(h=>h.ms||0));
  $('#pgHist').innerHTML=p.history.map(h=>h.ms==null?'<i class="lost" title="no answer"></i>':`<i style="height:${Math.max(4,h.ms/top*100)}%" title="${h.ms} ms"></i>`).join('');}};
T['eth/multicast']={every:1000,
build(root){root.innerHTML=`<h3 style="margin-top:0">sACN universes arriving</h3><div class="scroll"><table><thead><tr><th>Group address</th><th class="num">Universe</th><th>State</th><th class="num">Packets/s</th><th>Sources</th></tr></thead><tbody id="mcG"></tbody></table></div>
  <h3>sACN sources and the universes they announce</h3><div class="scroll"><table><thead><tr><th>Source name</th><th>IP address</th><th>Sending now</th><th>Announced (universe discovery)</th><th>Seen</th></tr></thead><tbody id="mcS"></tbody></table></div>
  <h3>Groups this computer has joined</h3><div id="mcJ" class="dim"></div>
  <p class="dim" style="margin-top:12px">Joining a group makes the network switch forward that stream here (IGMP). Universes outside the joined range only appear if the switch floods multicast. Change the range in Settings.</p>`;},
async tick(){const r=await api('multicast');const g=$('#mcG');if(!g)return;S.sacnRange=r.range[0]+'-'+r.range[1];
  g.innerHTML=r.groups.map(x=>`<tr><td class="mono">${esc(x.group)}</td><td class="num">${x.universe}</td><td><span class="dot ${x.active?'live':'was'}"></span>${x.active?'active':'stopped'}${x.multi?' <span class="tag warn">more than one source</span>':''}</td><td class="num">${x.active?x.fps:''}</td>
    <td>${x.sources.map(s=>`${esc(s.name||'')} <span class="mono">${esc(s.ip)}</span> <span class="dim">priority ${s.priority}</span>`).join('<br>')}</td></tr>`).join('')||'<tr><td colspan="5" class="empty">No sACN is arriving.</td></tr>';
  $('#mcS').innerHTML=r.sources.map(s=>`<tr><td>${esc(s.name)}</td><td class="mono">${esc(s.ip)}</td><td class="mono">${esc(s.sending.join(', '))}</td><td class="mono">${esc(s.listed.join(', '))}</td><td>${age(s.age)}</td></tr>`).join('')||'<tr><td colspan="5" class="empty">No sACN source has been heard.</td></tr>';
  const by={};r.joined.forEach(j=>{(by[j.proto]=by[j.proto]||[]).push(j.group);});
  $('#mcJ').innerHTML=Object.keys(by).map(k=>`<div><b style="color:var(--text)">${esc(k)}</b> <span class="mono">${by[k].length>6?esc(by[k][0])+' to '+esc(by[k][by[k].length-1])+' ('+by[k].length+' groups)':esc(by[k].join(', '))}</span></div>`).join('');}};

/* ===== Timecode ===== */
/*LTC-CORE-BEGIN*/
const LTC_SYNC=[0,0,1,1,1,1,1,1,1,1,1,1,1,1,0,1];
const LTC_RATES=[{id:'24',name:'24',fps:24,real:24,df:false},{id:'23.976',name:'23.976',fps:24,real:24000/1001,df:false},{id:'25',name:'25',fps:25,real:25,df:false},
  {id:'29.97',name:'29.97',fps:30,real:30000/1001,df:false},{id:'29.97df',name:'29.97 drop-frame',fps:30,real:30000/1001,df:true},{id:'30',name:'30',fps:30,real:30,df:false},{id:'30df',name:'30 drop-frame',fps:30,real:30,df:true},
  {id:'47.952',name:'47.952',fps:24,real:24000/1001,df:false,mult:2},{id:'48',name:'48',fps:24,real:24,df:false,mult:2},{id:'50',name:'50',fps:25,real:25,df:false,mult:2},
  {id:'59.94',name:'59.94',fps:30,real:30000/1001,df:false,mult:2},{id:'59.94df',name:'59.94 drop-frame',fps:30,real:30000/1001,df:true,mult:2},{id:'60',name:'60',fps:30,real:30,df:false,mult:2},
  {id:'72',name:'72',fps:24,real:24,df:false,mult:3},{id:'96',name:'96',fps:24,real:24,df:false,mult:4},{id:'100',name:'100',fps:25,real:25,df:false,mult:4},
  {id:'119.88',name:'119.88',fps:30,real:30000/1001,df:false,mult:4},{id:'119.88df',name:'119.88 drop-frame',fps:30,real:30000/1001,df:true,mult:4},{id:'120',name:'120',fps:30,real:30,df:false,mult:4}];
LTC_RATES.forEach(r=>{r.mult=r.mult||1;});
/* Picture-rate display: timecode frame f, sub-frame k of mult -> frame number f*mult+k. */
function hiTc(baseFrames,sub,rate){const t=framesToTc(baseFrames,rate.fps,rate.df);t[3]=t[3]*rate.mult+Math.min(rate.mult-1,Math.max(0,sub));return t;}
function tcToFrames(h,m,s,f,fps,df){let t=fps*(3600*h+60*m+s)+f;if(df){const mins=60*h+m;t-=2*(mins-Math.floor(mins/10));}return t;}
function framesToTc(n,fps,df){n=Math.floor(n);if(df){const d=Math.floor(n/17982),mm=n%17982;n+=18*d+(mm>=2?2*Math.floor((mm-2)/1798):0);}
  return [Math.floor(n/(fps*3600))%24,Math.floor(n/(fps*60))%60,Math.floor(n/fps)%60,n%fps];}
function tcString(t,df){const p=x=>String(x).padStart(2,'0');return p(t[0])+':'+p(t[1])+':'+p(t[2])+(df?';':':')+p(t[3]);}
function ltcBits(h,m,s,f,df,is25,user){
  const b=new Uint8Array(80),put=(pos,val,n)=>{for(let i=0;i<n;i++)b[pos+i]=(val>>i)&1;};
  put(0,f%10,4);put(8,Math.floor(f/10),2);b[10]=df?1:0;put(16,s%10,4);put(24,Math.floor(s/10),3);
  put(32,m%10,4);put(40,Math.floor(m/10),3);put(48,h%10,4);put(56,Math.floor(h/10),2);
  if(user)for(let i=0;i<8;i++)put(4+8*i,user[i]&15,4);
  for(let i=0;i<16;i++)b[64+i]=LTC_SYNC[i];
  let ones=0;for(let i=0;i<80;i++)ones+=b[i];if(ones&1)b[is25?59:27]=1;
  return b;
}
/* Render frame number N (counted from the start of the run) into audio samples. state.level carries the wave polarity across frames. */
function ltcRender(bits,N,spf,state,gain){
  const a=Math.round(N*spf),e=Math.round((N+1)*spf),out=new Float32Array(e-a),half=spf/160,lv=new Float32Array(160);
  let L=state.level;
  for(let i=0;i<80;i++){L=-L;lv[2*i]=L;if(bits[i])L=-L;lv[2*i+1]=L;}
  state.level=L;
  for(let n=a;n<e;n++){let k=Math.floor((n-N*spf)/half);if(k<0)k=0;if(k>159)k=159;out[n-a]=lv[k]*gain;}
  return out;
}
function LtcDecoder(sampleRate,onFrame){
  let last=0,since=0,period=sampleRate/2160,half=false,env=0.01,total=0,lastSync=0;
  const reg=new Uint8Array(80);let fill=0;
  function bit(v){
    reg.copyWithin(0,1);reg[79]=v;if(fill<80)fill++;
    if(fill<80)return;
    for(let i=0;i<16;i++)if(reg[64+i]!==LTC_SYNC[i])return;
    const g=(pos,n)=>{let x=0;for(let i=0;i<n;i++)x|=reg[pos+i]<<i;return x;};
    const fr={f:g(0,4)+10*g(8,2),s:g(16,4)+10*g(24,3),m:g(32,4)+10*g(40,3),h:g(48,4)+10*g(56,2),df:!!reg[10],user:[]};
    for(let i=0;i<8;i++)fr.user.push(g(4+8*i,4));
    fr.samples=lastSync?total-lastSync:0;fr.fps=fr.samples?sampleRate/fr.samples:0;lastSync=total;fill=0;
    if(fr.f<30&&fr.s<60&&fr.m<60&&fr.h<24)onFrame(fr);
  }
  function edge(n){
    if(n>period*1.7||n<period*0.25){period=clamp(n,sampleRate/2600,sampleRate/1700);half=false;fill=0;return;}
    if(n<period*0.75){if(half){bit(1);half=false;}else half=true;period=period*0.96+n*2*0.04;}
    else{half=false;bit(0);period=period*0.96+n*0.04;}
  }
  this.level=()=>env;
  this.feed=function(x){
    for(let i=0;i<x.length;i++){
      const v=x[i],a=v<0?-v:v;env=a>env?a:env*0.9995;const thr=env*0.25;
      since++;total++;
      const sg=v>thr?1:v<-thr?-1:last;
      if(sg!==last){if(last!==0)edge(since);since=0;last=sg;}
    }
  };
}
/*LTC-CORE-END*/
const LTC={ctx:null,srcs:[],playing:false,rate:LTC_RATES[5],frame:108000,startStr:'01:00:00:00',gain:0.5,timer:0,
  rx:{on:false,last:null,good:0,jumps:0,prev:null,t:0,fps:0,dec:null,stream:null,node:null}};
function ltcCtx(){if(!LTC.ctx)LTC.ctx=new (window.AudioContext||window.webkitAudioContext)();if(LTC.ctx.state==='suspended')LTC.ctx.resume();return LTC.ctx;}
function ltcPlay(){
  const ctx=ltcCtx();if(LTC.playing)return;LTC.playing=true;
  const r=LTC.rate,spf=ctx.sampleRate/r.real,st={level:1};let N=0;const f0=LTC.frame;let when=ctx.currentTime+0.12;LTC.t0=when;LTC.f0=f0;
  const pump=()=>{if(!LTC.playing)return;
    while(when<ctx.currentTime+0.5){const CH=10,parts=[];let len=0;
      for(let i=0;i<CH;i++){const tc=framesToTc(f0+N,r.fps,r.df);const s=ltcRender(ltcBits(tc[0],tc[1],tc[2],tc[3],r.df,r.fps===25),N,spf,st,LTC.gain);parts.push(s);len+=s.length;N++;}
      const buf=ctx.createBuffer(1,len,ctx.sampleRate),ch=buf.getChannelData(0);let o=0;parts.forEach(p=>{ch.set(p,o);o+=p.length;});
      const src=ctx.createBufferSource();src.buffer=buf;src.connect(ctx.destination);src.start(when);when+=len/ctx.sampleRate;
      LTC.srcs.push(src);src.onended=()=>{const i=LTC.srcs.indexOf(src);if(i>=0)LTC.srcs.splice(i,1);};}
    LTC.timer=setTimeout(pump,100);};
  pump();
}
function ltcNow(){if(!LTC.playing)return LTC.frame;const el=Math.max(0,LTC.ctx.currentTime-LTC.t0);return LTC.f0+Math.floor(el*LTC.rate.real);}
function ltcSub(){if(!LTC.playing)return 0;const x=Math.max(0,LTC.ctx.currentTime-LTC.t0)*LTC.rate.real;return Math.floor((x-Math.floor(x))*LTC.rate.mult);}
function ltcPause(){if(!LTC.playing)return;LTC.frame=ltcNow();LTC.playing=false;clearTimeout(LTC.timer);LTC.srcs.splice(0).forEach(s=>{try{s.onended=null;s.stop();}catch(e){}});}
function ltcRewind(){const was=LTC.playing;ltcPause();const p=LTC.startStr.split(/[:;.]/).map(x=>parseInt(x,10)||0);while(p.length<4)p.unshift(0);
  LTC.frame=tcToFrames(clamp(p[0],0,23),clamp(p[1],0,59),clamp(p[2],0,59),Math.floor(clamp(p[3],0,LTC.rate.fps*LTC.rate.mult-1)/LTC.rate.mult),LTC.rate.fps,LTC.rate.df);
  LTC.startStr=tcString(hiTc(LTC.frame,0,LTC.rate),LTC.rate.df);const box=$('#ltStart');if(box)box.value=LTC.startStr;if(was)ltcPlay();}
async function ltcRxStart(deviceId){
  const rx=LTC.rx;if(rx.on)return;
  if(!navigator.mediaDevices||!navigator.mediaDevices.getUserMedia)throw new Error('This browser will not give this page an audio input. Open the screen on the computer running the app, at http://127.0.0.1');
  const audio={echoCancellation:false,noiseSuppression:false,autoGainControl:false};if(deviceId)audio.deviceId={exact:deviceId};
  rx.stream=await navigator.mediaDevices.getUserMedia({audio});
  const ctx=ltcCtx();rx.src=ctx.createMediaStreamSource(rx.stream);rx.node=ctx.createScriptProcessor(2048,1,1);
  rx.dec=new LtcDecoder(ctx.sampleRate,fr=>{
    if(fr.fps>20&&fr.fps<32){rx.fps=rx.fps?rx.fps*0.9+fr.fps*0.1:fr.fps;rx.guess=rx.fps<24.5?24:rx.fps<27?25:30;}
    const n=rx.guess?tcToFrames(fr.h,fr.m,fr.s,fr.f,rx.guess,fr.df):null;
    if(n!=null&&rx.prev!=null&&n!==rx.prev+1)rx.jumps++;else rx.good++;
    rx.prev=n;rx.last=fr;rx.t=performance.now();
  });
  rx.node.onaudioprocess=e=>rx.dec.feed(e.inputBuffer.getChannelData(0));
  const mute=ctx.createGain();mute.gain.value=0;rx.src.connect(rx.node);rx.node.connect(mute);mute.connect(ctx.destination);
  rx.on=true;rx.good=0;rx.jumps=0;rx.prev=null;rx.guess=0;rx.fps=0;
}
function ltcRxStop(){const rx=LTC.rx;if(!rx.on)return;rx.on=false;try{rx.node.disconnect();rx.src.disconnect();}catch(e){}if(rx.stream)rx.stream.getTracks().forEach(t=>t.stop());rx.last=null;}

T['tc/']={every:120,n:0,cfg:false,
build(root){
  this.cfg=false;
  const MULTS=[[1,'as sent, up to 30'],[2,'2x: 48, 50, 59.94, 60'],[3,'3x: 72'],[4,'4x: 96, 100, 119.88, 120']].map(m=>`<option value="${m[0]}">${m[1]}</option>`).join('');
  root.innerHTML=`<div class="cols2">
   <div class="box"><h2>LTC in, from an audio input</h2><div id="lrTc" class="bigtc stale">--:--:--:--</div><div id="lrInfo" class="dim" style="min-height:42px"></div>
     <div class="row"><select id="lrDev" aria-label="Audio input"><option value="">default audio input</option></select><button id="lrGo" class="primary">Start listening</button><button id="lrStop">Stop</button><label>Picture rate<select id="lrMult">${MULTS}</select></label></div></div>
   <div class="box"><h2>LTC out, to the audio output</h2><div id="ltTc" class="bigtc stale">01:00:00:00</div>
     <div class="row"><label>Frame rate<select id="ltRate"><optgroup label="Up to 30">${LTC_RATES.filter(r=>r.mult===1).map(r=>`<option value="${r.id}">${r.name}</option>`).join('')}</optgroup><optgroup label="Above 30">${LTC_RATES.filter(r=>r.mult>1).map(r=>`<option value="${r.id}">${r.name} (LTC runs at ${r.real===r.fps?r.fps:(r.real).toFixed(r.fps===24?3:2)})</option>`).join('')}</optgroup></select></label><label>Start at<input id="ltStart" class="mono" value="01:00:00:00" style="width:130px"></label>
       <label>Level<input id="ltGain" type="range" min="5" max="100" value="50" style="width:110px;padding:0"></label></div>
     <div class="row" style="margin-top:10px"><button id="ltPlay" class="primary">Play</button><button id="ltPause">Pause</button><button id="ltRew">Rewind</button></div>
     <p class="dim" style="margin-top:10px">Comes out of this computer's default audio output. Feed it from the headphone socket into the timecode input, and turn system sounds off first.</p></div>
   <div class="box"><h2>Art-Net timecode in</h2><div id="arTc" class="bigtc stale">--:--:--:--</div><div id="arInfo" class="dim" style="min-height:42px"></div><div class="row"><button id="arReset" class="ghost">Reset counters</button><label>Picture rate<select id="arMult">${MULTS}</select></label></div></div>
   <div class="box"><h2>Art-Net timecode out</h2><div id="atTc" class="bigtc stale">01:00:00:00</div>
     <div class="row"><label>Format<select id="atType"></select></label><label>Start at<input id="atStart" class="mono" style="width:130px"></label><label>Send to<input id="atDest" placeholder="broadcast" style="width:150px"></label></div>
     <div class="row" style="margin-top:10px"><button id="atPlay" class="primary">Play</button><button id="atPause">Pause</button><button id="atRew">Rewind</button></div></div></div>
   <p class="dim" style="margin-top:14px;max-width:92ch">Above 30 frames a second, timecode on the wire still counts at 24, 25, 29.97 or 30, and each timecode frame covers 2, 3 or 4 picture frames. That is how SMPTE timecode works at these rates, so consoles and media servers lock to it as usual. The readouts here show the picture-rate frame count (00 to 59 at 60), and Start at is typed at the picture rate.</p>`;
  $('#lrMult').value=LTC.rx.mult||1;$('#arMult').value=S.arMult||1;
  $('#lrMult').onchange=e=>{LTC.rx.mult=+e.target.value;};$('#arMult').onchange=e=>{S.arMult=+e.target.value;};
  $('#ltRate').value=LTC.rate.id;$('#ltStart').value=LTC.startStr;$('#ltGain').value=LTC.gain*100;
  $('#ltRate').onchange=e=>{LTC.rate=LTC_RATES.find(r=>r.id===e.target.value);ltcRewind();};
  $('#ltStart').onchange=e=>{LTC.startStr=e.target.value;ltcRewind();};
  $('#ltGain').oninput=e=>{LTC.gain=e.target.value/100;};
  $('#ltPlay').onclick=()=>{try{ltcPlay();}catch(e){toast(e.message,true);}};$('#ltPause').onclick=ltcPause;$('#ltRew').onclick=ltcRewind;
  $('#lrGo').onclick=async()=>{try{await ltcRxStart($('#lrDev').value);const devs=await navigator.mediaDevices.enumerateDevices();const cur=$('#lrDev').value;
      $('#lrDev').innerHTML='<option value="">default audio input</option>'+devs.filter(d=>d.kind==='audioinput'&&d.deviceId!=='default').map(d=>`<option value="${esc(d.deviceId)}">${esc(d.label||'audio input')}</option>`).join('');$('#lrDev').value=cur;}
    catch(e){toast(e.name==='NotAllowedError'?'The browser was not allowed to use an audio input. Allow the microphone for this page and try again.':e.message,true);}};
  $('#lrStop').onclick=ltcRxStop;
  $('#lrDev').onchange=async e=>{if(LTC.rx.on){ltcRxStop();try{await ltcRxStart(e.target.value);}catch(err){toast(err.message,true);}}};
  const cfg=async()=>{const [type,mult]=$('#atType').value.split('|').map(Number);const r=await act('tc',{op:'config',type,mult,start:$('#atStart').value,dest:$('#atDest').value});if(r)$('#atStart').value=r.tx.start;};
  $('#atType').onchange=cfg;$('#atStart').onchange=cfg;$('#atDest').onchange=cfg;
  $('#atPlay').onclick=()=>act('tc',{op:'play'});$('#atPause').onclick=()=>act('tc',{op:'pause'});$('#atRew').onclick=()=>act('tc',{op:'rewind'});
  $('#arReset').onclick=()=>act('tc',{op:'rx_reset'});
},
async tick(){
  const lt=$('#ltTc');if(!lt)return;
  lt.textContent=tcString(hiTc(ltcNow(),ltcSub(),LTC.rate),LTC.rate.df);lt.className='bigtc '+(LTC.playing?'live':'stale');
  const rx=LTC.rx,lr=$('#lrTc');
  const rm=rx.mult||1;
  if(rx.on&&rx.last&&performance.now()-rx.t<400){
    const sub=rx.fps?clamp(Math.floor((performance.now()-rx.t)*rx.fps/1000*rm),0,rm-1):0;
    lr.textContent=tcString([rx.last.h,rx.last.m,rx.last.s,rx.last.f*rm+sub],rx.last.df);lr.className='bigtc live';
    const ub=rx.last.user.slice().reverse().map(x=>x.toString(16).toUpperCase()).join('');
    $('#lrInfo').innerHTML=`${(rx.fps*rm).toFixed(2)} frames a second${rm>1?' (LTC arriving at '+rx.fps.toFixed(2)+')':''}${rx.last.df?', drop-frame':''}, user bits ${esc(ub)}<br>${rx.good.toLocaleString()} good frames, ${rx.jumps} jumps`;}
  else{lr.className='bigtc stale';$('#lrInfo').textContent=rx.on?(rx.dec&&rx.dec.level()>0.02?'Audio is arriving but it does not decode as timecode.':'Listening. No signal on this input yet.'):'Not listening.';}
  if(this.n++%3)return;
  const am=S.arMult||1;const r=await api('tc?rxmult='+am);if(!$('#arTc'))return;
  const ar=$('#arTc'),live=r.rx.age!=null&&r.rx.age<0.5;ar.textContent=r.rx.count?r.rx.tc:'--:--:--:--';ar.className='bigtc '+(live?'live':'stale');
  $('#arInfo').innerHTML=r.rx.count?`${esc(r.rx.type)} from <span class="mono">${esc(r.rx.ip)}</span>, ${live?(r.rx.fps*am)+' frames a second'+(am>1?' (arriving at '+r.rx.fps+')':''):'stopped '+age(r.rx.age)}<br>${r.rx.count.toLocaleString()} frames, ${r.rx.jumps} jumps`:'No Art-Net timecode has arrived.';
  const at=$('#atTc');at.textContent=r.tx.tc;at.className='bigtc '+(r.tx.running?'live':'stale');
  if(!this.cfg){this.cfg=true;
    const combos=[[0,2],[1,2],[2,2],[3,2],[0,3],[0,4],[1,4],[2,4],[3,4]];
    const hi=(t,m)=>(t.df?(29.97*m).toFixed(2)+' drop-frame':String(t.fps*m))+' (sent as '+t.name+')';
    $('#atType').innerHTML='<optgroup label="Up to 30">'+r.types.map(t=>`<option value="${t.id}|1">${esc(t.name)}</option>`).join('')+'</optgroup><optgroup label="Above 30">'
      +combos.map(c=>`<option value="${c[0]}|${c[1]}">${esc(hi(r.types[c[0]],c[1]))}</option>`).join('')+'</optgroup>';
    $('#atType').value=r.tx.type+'|'+r.tx.mult;$('#atStart').value=r.tx.start;$('#atDest').value=r.tx.dest;$('#atDest').placeholder='broadcast '+r.bcast;}
}};

/* ===== Hardware tests ===== */
T['hw/']={every:0,
build(root){root.innerHTML=`<div style="max-width:860px"><h2>What needs test hardware on the cable</h2>
  <p>A laptop sees network packets, not voltages or wires. These jobs from a handheld tester cannot be done in software, so this app does not pretend to do them.</p>
  <table><thead><tr><th>Test</th><th>Why software cannot do it</th><th>What to use</th></tr></thead><tbody>
  <tr><td>5-pin XLR cable test (pin to pin, bandwidth)</td><td>Needs both ends of the cable on a test circuit.</td><td>A DMX cable tester, or a handheld tester with DMX in and out ports.</td></tr>
  <tr><td>PoE test (voltage on each pair, 802.3af / at class)</td><td>A network card never exposes the power pairs.</td><td>An inline PoE tester.</td></tr>
  <tr><td>DMX scope, break and mark-after-break lengths</td><td>USB DMX interfaces hand over finished frames with no timing.</td><td>An oscilloscope or a tester with a DMX scope. The Timing page here covers packet timing on the network.</td></tr>
  <tr><td>Link speed, duplex, dropped frames, LLDP switch port name</td><td>These live in the network card driver and switch; this app runs above them.</td><td>Your operating system's adapter status, the switch's own page, or a packet capture tool for LLDP.</td></tr>
  <tr><td>Seeing traffic between two other devices</td><td>A switch only delivers broadcast, joined multicast and your own traffic.</td><td>A mirrored switch port with a packet capture tool.</td></tr>
  <tr><td>Firmware upload to fixtures over DMX</td><td>Vendor specific.</td><td>The manufacturer's uploader.</td></tr></tbody></table>
  <h3>What the USB DMX option adds</h3><p>With an Enttec DMX USB Pro compatible interface this app can send a universe down a real DMX line and read one coming in, which also makes it an Ethernet to DMX gateway in both directions. Set it up in Settings.</p></div>`;},
tick(){}};

/* ===== Settings ===== */
T['set/']={every:0,
build(root){root.innerHTML='<div class="empty">Loading.</div>';this.load();},
async load(r){
  r=r||await api('settings');if(cur!==this)return;const root=$('#main');const s=r.settings,u=r.usb;S.sacnRange=s.sacn_from+'-'+s.sacn_to;
  root.innerHTML=`<div class="cols2"><div class="box"><h2>Network</h2><div class="form">
     <label for="stIf">Network adapter</label><div class="row"><select id="stIf">${r.interfaces.map(f=>`<option value="${esc(f.ip)}"${f.ip===s.iface_ip?' selected':''}>${esc(f.ip)}  /${f.prefix}  ${esc(f.name)}</option>`).join('')}</select><button id="stIfR" class="ghost">Look again</button></div>
     <label for="stRate">Send rate, packets a second</label><input id="stRate" data-k="net_rate" type="number" min="1" max="60" value="${s.net_rate}">
     <label for="stSf">Listen for sACN universes</label><div class="row"><input id="stSf" data-k="sacn_from" type="number" min="1" max="63999" value="${s.sacn_from}"><span class="dim">to</span><input data-k="sacn_to" type="number" min="1" max="63999" value="${s.sacn_to}" aria-label="Last sACN universe"></div>
     <label for="stName">Name shown to sACN receivers</label><input id="stName" data-k="source_name" value="${esc(s.source_name)}">
     <label for="stOwn">Show this app's own output in Receive</label><input id="stOwn" data-k="show_own" type="checkbox"${s.show_own?' checked':''}>
     <label for="stPr">Answer Art-Net polls</label><input id="stPr" data-k="poll_reply" type="checkbox"${s.poll_reply?' checked':''}>
     <label for="stAf">Art-Net universes to ask for</label><div class="row"><input id="stAf" data-k="art_sub_from" type="number" min="0" max="32767" value="${s.art_sub_from}"><span class="dim">to</span><input data-k="art_sub_to" type="number" min="0" max="32767" value="${s.art_sub_to}" aria-label="Last Art-Net universe"></div>
     <label for="stWp">Extra UDP ports to watch</label><input id="stWp" data-k="watch_ports" value="${esc((s.watch_ports||[]).join(', '))}" placeholder="for example 7000, 8010">
    </div><p class="dim" style="margin-top:12px">Consoles that send Art-Net by unicast only send to nodes that answer their polls. Switch on Answer Art-Net polls and this app announces itself as a node for the universes above, so the console includes it.</p></div>
   <div><div class="box"><h2>USB DMX interface</h2>${u.have_serial?`
     <div class="form"><label for="usPort">Port</label><div class="row"><select id="usPort">${r.usb_ports.map(p=>`<option value="${esc(p.port)}"${p.port===u.port?' selected':''}>${esc(p.port)}  ${esc(p.desc)}</option>`).join('')||'<option value="">no serial ports found</option>'}</select><button id="usR" class="ghost">Look again</button></div>
      <label for="usDrv">Type</label><select id="usDrv"><option value="pro"${u.driver==='pro'?' selected':''}>Enttec DMX USB Pro compatible</option><option value="open"${u.driver==='open'?' selected':''}>Open DMX / FTDI cable (send only)</option></select>
      <label for="usMode">Direction</label><select id="usMode"><option value="out"${u.mode==='out'?' selected':''}>Send DMX</option><option value="in"${u.mode==='in'?' selected':''}>Receive DMX</option></select>
      <label for="usRate">DMX frames a second</label><input id="usRate" data-k="usb_rate" type="number" min="1" max="44" value="${s.usb_rate}"></div>
     <div class="row" style="margin-top:12px"><button id="usOpen" class="primary">${u.open?'Reopen':'Open interface'}</button><button id="usClose"${u.open?'':' disabled'}>Close</button><span><span class="dot ${u.open?'live':u.error?'bad':''}"></span>${u.open?'open on '+esc(u.port)+(u.mode==='in'?', receiving':', ready to send'):esc(u.error||'closed')}</span></div>
     <p class="dim" style="margin-top:12px">To send, open the interface here and add a USB DMX output on the Transmit page. Received DMX appears on the Receive page as DMX in.</p>`
     :`<p>USB DMX needs one extra Python package. Close this app, run <span class="mono">pip install pyserial</span> in a command prompt, and start it again.</p>`}</div>
   <div class="box"><h2>About</h2><dl class="kv"><dt>Version</dt><dd>${esc(r.version)}</dd><dt>Python</dt><dd>${esc(r.python)} on ${esc(r.system)}</dd><dt>Settings and recordings</dt><dd style="word-break:break-all">${esc(r.data_dir)}</dd></dl>
     <div class="row" style="margin-top:12px"><button id="stQuit" class="danger">Stop outputs and quit the app</button></div></div></div></div>`;
  const send=async b=>{const x=await act('settings',b,'Saved');if(x)this.load(x);};
  root.onchange=e=>{const k=e.target.dataset.k;if(k)send({[k]:e.target.type==='checkbox'?e.target.checked:e.target.value});};
  $('#stIf').onchange=e=>send({iface_ip:e.target.value});
  $('#stIfR').onclick=()=>send({refresh_interfaces:true});
  $('#stQuit').onclick=async()=>{if(confirm('Stop every output and close ShowNet Tester?')){await act('quit',{});document.body.innerHTML='<div class="empty" style="padding:40px">ShowNet Tester has stopped. You can close this tab.</div>';}};
  if(u.have_serial){$('#usR').onclick=()=>this.load();
    $('#usOpen').onclick=async()=>{const x=await act('usb',{op:'open',port:$('#usPort').value,driver:$('#usDrv').value,mode:$('#usMode').value});if(x){if(x.usb.error)toast(x.usb.error,true);this.load();}};
    $('#usClose').onclick=async()=>{await act('usb',{op:'close'});this.load();};}
},
tick(){}};

/* ---------- shell ---------- */
let cur=null,timer=0,gen=0;
function tabKey(){return S.sec+'/'+(SUBS[S.sec]?S.tab[S.sec]:'');}
function show(){
  gen++;clearTimeout(timer);if(cur&&cur.leave)cur.leave();
  $('#rail').innerHTML=SECTIONS.map(s=>`<button data-sec="${s[0]}" class="${s[0]===S.sec?'sel':''}"${s[0]===S.sec?' aria-current="page"':''}>${s[1]}</button>`).join('');
  $('#subtabs').innerHTML=(SUBS[S.sec]||[]).map(t=>`<button role="tab" data-tab="${t[0]}" class="${t[0]===S.tab[S.sec]?'sel':''}" aria-selected="${t[0]===S.tab[S.sec]}">${t[1]}</button>`).join('');
  cur=T[tabKey()];const root=$('#main');root.onclick=root.onchange=null;root.innerHTML='';cur.build(root);
  try{history.replaceState(null,'','#'+tabKey());}catch(e){}
  loop(gen);
}
async function loop(g){
  if(g!==gen)return;
  try{await cur.tick();}catch(e){}
  if(g===gen&&cur.every)timer=setTimeout(()=>loop(g),cur.every);
}
$('#rail').onclick=e=>{const s=e.target.dataset.sec;if(s){S.sec=s;show();}};
$('#subtabs').onclick=e=>{const t=e.target.dataset.tab;if(t){S.tab[S.sec]=t;show();}};
$('#stopAll').onclick=async()=>{await act('tx_all',{enabled:false});await act('tc',{op:'pause'});ltcPause();toast('Every output is off');if(T['dmx/transmit'])T['dmx/transmit'].sig='';};

async function statusTick(){
  try{
    const s=await api('status');S.status=s;
    $('#demoBadge').style.display=s.demo?'inline-block':'none';
    const lamp=(name,on,c,extra)=>`<span class="lamp${on?' live':''}" style="--c:var(${c})"><i></i>${name}${extra?' '+extra:''}</span>`;
    $('#lamps').innerHTML=lamp('Art-Net in',s.rx.artnet>0,'--art',s.rx.artnet||'')+lamp('sACN in',s.rx.sacn>0,'--sacn',s.rx.sacn||'')+lamp('DMX in',s.rx.dmx>0,'--dmx')
      +lamp('Art-Net out',s.tx.artnet,'--art')+lamp('sACN out',s.tx.sacn,'--sacn')+lamp('DMX out',s.tx.dmx,'--dmx')+lamp('Timecode out',s.tx.tc||LTC.playing,'--ok');
    $('#stopAll').classList.toggle('show',s.tx.artnet||s.tx.sacn||s.tx.dmx||s.tx.tc||LTC.playing);
    $('#netinfo').innerHTML=`<b>${esc(s.iface.ip)}</b> /${s.iface.prefix}<br>in ${fmt1(s.rates.rx_kbps)}, out ${fmt1(s.rates.tx_kbps)} kbit/s`;
    const b=$('#banner');b.style.display=s.errors.length?'block':'none';b.innerHTML=s.errors.map(e=>`<div>${esc(e)}</div>`).join('');
  }catch(e){const b=$('#banner');b.style.display='block';b.textContent='ShowNet Tester is not answering. If you closed its window, start it again and reload this page.';}
  setTimeout(statusTick,1000);
}
(function start(){
  const h=location.hash.slice(1).split('/');if(h[0]&&SECTIONS.some(s=>s[0]===h[0])){S.sec=h[0];if(SUBS[h[0]]&&SUBS[h[0]].some(t=>t[0]===h[1]))S.tab[h[0]]=h[1];}
  show();statusTick();api('settings').then(r=>{S.sacnRange=r.settings.sacn_from+'-'+r.settings.sacn_to;}).catch(()=>{});
})();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    main()
