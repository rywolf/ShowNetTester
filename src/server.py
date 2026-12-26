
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


if __name__ == "__main__":
    main()
