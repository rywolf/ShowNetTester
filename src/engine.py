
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
