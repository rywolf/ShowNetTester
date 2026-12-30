"""End-to-end test of the engine over real UDP, against the simulated rig.

Start the app first with a throwaway data folder, then run this:
    python3 shownet_tester.py --demo --no-browser --data /tmp/shownet_test &
    python3 tests/test_backend.py
"""
import json, time, urllib.request, socket, struct, sys
B="http://127.0.0.1:8520/api/"
op=urllib.request.build_opener(urllib.request.ProxyHandler({}))
def get(p): return json.loads(op.open(B+p,timeout=20).read())
def post(p,b):
    r=urllib.request.Request(B+p,data=json.dumps(b).encode(),headers={"Content-Type":"application/json"})
    try: return json.loads(op.open(r,timeout=30).read())
    except urllib.error.HTTPError as e: return {"HTTPERR":e.code, **json.loads(e.read())}
ok=True
def check(name, cond, extra=""):
    global ok
    print(("PASS " if cond else "FAIL ")+name, extra if not cond else "")
    ok = ok and cond
# --- RX of demo streams
v=get("view?key=artnet:1"); check("view artnet:1", v["found"] and len(v["hex"])==1024 and v["fps"]>=35, v.get("fps"))
t=get("timing?key=sacn:1"); check("timing", t["found"] and 20<t["interval_avg"]<30 and t["seq_err"]==0, (t.get("interval_avg"),t.get("seq_err")))
# --- TX: faders -> Art-Net u10 + sACN u7, then see own output
post("settings",{"show_own":True,"sacn_from":1,"sacn_to":16})
post("faders",{"set":[[1,255],[2,128],[512,7]]})
check("add art", post("tx_output",{"op":"add","proto":"artnet","universe":10,"source":"faders"}).get("ok"))
check("add sacn", post("tx_output",{"op":"add","proto":"sacn","universe":7,"source":"artnet:0","priority":150}).get("ok"))
tx=get("tx"); ids=[o["id"] for o in tx["outputs"]]
for i in ids: post("tx_output",{"op":"update","id":i,"enabled":True})
time.sleep(1.5)
v=get("view?key=artnet:10"); check("own art loopback", v.get("found") and v["hex"][:4]=="ff80" and v["hex"][-2:]=="07" and 35<=v["fps"]<=45, v)
v7=get("view?key=sacn:7"); a0=get("view?key=artnet:0")
check("gateway artnet:0 -> sacn:7", v7.get("found") and v7["sources"][0]["priority"]==150 and v7["sources"][0]["name"]=="ShowNet Tester" and v7["hex"][200:216]==a0["hex"][200:216] or v7.get("found") and v7["hex"][200:206]!="000000", v7.get("sources"))
st=get("status"); check("status tx flags", st["tx"]["artnet"] and st["tx"]["sacn"], st["tx"])
# own filter off again -> stream should go inactive
post("settings",{"show_own":False}); time.sleep(3)
v=get("view?key=artnet:10"); check("own output hidden by default", not v["active"], v.get("active"))
# --- scenes / fx
check("store scene", post("scene",{"op":"store","n":3,"from":"faders","name":"Test look"}).get("ok"))
sc=get("scenes")["scenes"][2]; check("scene stored", sc["used"] and sc["lit"]==3 and sc["name"]=="Test look", sc)
post("faders",{"fill":0}); post("scene",{"op":"recall","n":3}); check("recall", get("tx")["faders"][:4]=="ff80")
fx=post("fx",{"wave":"pwm","start":1,"end":8,"width":13,"bpm":600,"low":0,"high":255,"group":1,"repeat":0})
fr=bytes.fromhex(get("view?key=fx")["hex"]); check("fx walk: one channel lit of 8", sum(1 for x in fr[:8] if x==255)==1 and sum(fr[8:])==0, list(fr[:10]))
fx=post("fx",{"wave":"sine","width":100,"end":24,"bpm":120}); fr=bytes.fromhex(get("view?key=fx")["hex"]); check("fx sine", len(set(fr[:24]))>8)
# --- recorder
check("rec start", post("rec",{"op":"start","key":"artnet:0"})["state"]=="rec"); time.sleep(1.2)
r=post("rec",{"op":"stop"}); check("rec frames", 40<=r["frames"]<=56 and 1.0<r["dur"]<1.5, r)
r=post("rec",{"op":"save","name":"unit test"}); check("rec save", "unit test" in r["files"], r)
r=post("rec",{"op":"load","name":"unit test"}); check("rec load", r["frames"]>=40, r)
r=post("rec",{"op":"play"}); fr=get("view?key=playback")["hex"]; check("rec play", r["state"]=="play" and fr[:96]!="0"*96)
post("rec",{"op":"delete","name":"unit test"}); post("rec",{"op":"stop"})
# --- RDM via demo node
check("rdm discover", post("rdm_discover",{"ip":"127.0.0.1","universe":0,"full":True}).get("ok"))
for _ in range(80):
    time.sleep(0.25); s=get("rdm")
    if not s["busy"] and s["devices"]: break
check("rdm 3 devices", len(s["devices"])==3 and all(d["online"] for d in s["devices"]), [(d["uid"],d["online"]) for d in s["devices"]])
d0=s["devices"][0]; check("rdm basic", d0["label"]=="Wash 1 SR" and d0["manufacturer"]=="Demo Lighting Co" and d0["info"]["address"]==1 and d0["info"]["footprint"]==16, d0)
det=post("rdm_detail",{"key":d0["key"]}); check("rdm detail", len(det["personalities"])==3 and det["personalities"][1]["name"]=="Extended" and det["sensors"][0]["name"]=="Head temperature" and 30<det["sensors"][0]["value"]<50 and len(det["pids"])==8, det)
r=post("rdm_set",{"key":d0["key"],"what":"address","value":101}); s=get("rdm"); check("rdm set address", r["ok"] and [d for d in s["devices"] if d["key"]==d0["key"]][0]["info"]["address"]==101, r)
r=post("rdm_set",{"key":d0["key"],"what":"identify","value":True}); s=get("rdm"); check("rdm identify", r["ok"] and [d for d in s["devices"] if d["key"]==d0["key"]][0]["identify"] is True)
r=post("rdm_set",{"key":d0["key"],"what":"label","value":"FOH wash"}); check("rdm label", r["ok"])
r=post("rdm_raw",{"key":d0["key"],"cc":"get","pid":"0x0082","data":""}); check("rdm raw get", r["ok"] and r["text"]=="FOH wash", r)
r=post("rdm_raw",{"key":d0["key"],"cc":"get","pid":"0x0403","data":""}); check("rdm nack", r["status"]=="nack" and r["reason"]=="unknown PID", r)
check("rdm log", len(s["log"])>20 and any(l["dir"]=="rx" for l in s["log"]) and all(l["ok"] for l in s["log"]))
# --- timecode TX -> RX (demo also sends TC so just check tx counts and string)
post("tc",{"op":"config","type":2,"start":"00:59:59:20","dest":"127.0.0.1"}); post("tc",{"op":"play"}); time.sleep(1.0)
t=post("tc",{"op":"pause"}); check("tc tx DF rolls past hour skipping frames", t["tx"]["sent"]>=28 and t["tx"]["tc"].startswith("01:00:00;"), t["tx"])
# --- ethernet
d=get("detector"); check("detector", d["protocols"][0]["state"]=="active")
p=get("packets?since=0"); check("packets", len(p["packets"])>50 and p["packets"][-1][2] in ("Art-Net","sACN"))
# video, LED and laser detectors: packets built from the published formats, then look-alikes on the same ports
tx=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); tx.setsockopt(socket.IPPROTO_IP,socket.IP_MULTICAST_IF,socket.inet_aton("127.0.0.1"))
def send(port,data,ip="127.0.0.1"): tx.sendto(data,("224.0.0.251",5353) if port=="m" else (ip,port))   # "m": mDNS
def dets(): time.sleep(0.5); return {x["name"]:x for x in get("detector")["protocols"]}
amx=lambda make: b"AMXB<-UUID=001122334455><-SDKClass=VideoProjector><-Make="+make+b"><-Model=X1>"
mdns=lambda flags,name: b"\0\0"+flags+b"\0\0\0\1\0\0\0\0"+bytes([len(name)])+name+b"\5local\0"
new=["Barco","Christie","Christie Spyder","PJLink","Epson ESC/VP.net","Sony projector","NovaStar LED","WATCHOUT 7","AMX beacon","PIXERA","Blackmagic","NDI","OMT","NMOS","SAP stream list","Sony PTZ camera setup","ONVIF camera","Q-SYS","Pangolin BEYOND","Pangolin FB4 (unconfirmed)","IDN laser (ILDA)","Ether Dream laser"]
d0=dets(); check("video/laser entries listed, quiet at start", all(n in d0 and d0[n]["packets"]==0 for n in new), [n for n in new if n not in d0 or d0[n]["packets"]])
check("video/laser ports all open", not [n for n in new if "in use" in d0[n]["note"] or "cannot listen" in d0[n]["note"]], [(n,d0[n]["note"]) for n in new])
for port,junk in [(11116,b"hello"),(4352,b"%1POWR ?\r"),(3629,b"ESC/VP21"+bytes(8)),(53862,b"DA\x01\x0b"+bytes(46)),(3800,b"hello"),(9131,b"hello"),(7255,b"\xff\0\0\0"),(7654,bytes(35)),("m",mdns(b"\x84\0",b"barcode-printer")),("m",mdns(b"\x84\0",b"Christies-MacBook")),("m",mdns(b"\0\0",b"barco")),("m",mdns(b"\0\0",b"_blackmagic")),("m",mdns(b"\x84\0",b"_http")),(9875,b"hello world"),(9875,b"\x20\0\0\1\x7f\0\0\1junk"),(52380,b"\2hello"),(3702,b"<d:Probe><d:Types>wsdp:Device</d:Types></d:Probe>")]: send(port,junk)
d1=dets(); check("look-alikes are not counted", all(d1[n]["packets"]==0 for n in new), [(n,d1[n]["packets"]) for n in new if d1[n]["packets"]])
for port,pkt in [(9131,amx(b"Barco")),(9131,amx(b"Christie")),(11116,b"spyder\0\0\0\0rsc 0 1 r"),(4352,b"%2SRCH\r"),(3629,b"ESC/VP.net\x10\x01"+bytes(4)),(53862,b"DA\x01\x0aSONY"+b"VPL-FHZ85".ljust(12,b"\0")+bytes(30)),(3800,b"rqProMI:"),(3011,b"x"),(16062,b"x"),(9022,b"x"),(7255,b"\x10\0\0\0"),(7654,bytes(36))]: send(port,pkt)
send(11118,b"x","239.192.25.25"); send(3012,b"x","239.2.2.2")
sap=lambda media: b"\x20\0\0\1\x7f\0\0\1application/sdp\0v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=Cam 1\r\nm="+media+b" 5004 RTP/AVP 96\r\n"
svc=lambda t,p=b"_tcp": b"\0\0\x84\0\0\0\0\1\0\0\0\0"+bytes([len(t)])+t+bytes([len(p)])+p+b"\5local\0"
for m in (svc(b"_blackmagic"),svc(b"_switcher_ctrl",b"_udp"),svc(b"_hyperdeck_ctrl"),svc(b"_ndi"),svc(b"_omt"),svc(b"_nmos-node")): send("m",m)
send(28018,b"x","224.0.2.20"); send(21565,b"x","224.0.2.21"); send(30242,b"x","224.0.0.242")
for p in range(2467,2471): send(p,b"x","224.0.23.175")
send(9875,sap(b"video"),"224.2.127.254"); send(9875,sap(b"audio"),"239.255.255.255")
send(52380,b"\2ENQ:network\xff\3"); send(3702,b'<s:Envelope xmlns:dn="http://www.onvif.org/ver10/network/wsdl"><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe>',"239.255.255.250")
d2=dets(); want=dict.fromkeys(new,1); want.update({"Christie Spyder":2,"WATCHOUT 7":2,"AMX beacon":2,"PIXERA":3,"Q-SYS":4,"SAP stream list":2,"Blackmagic":3})
check("video/laser packets recognized, multicast too", all(d2[n]["packets"]==want[n] for n in new), [(n,d2[n]["packets"]) for n in new if d2[n]["packets"]!=want[n]])
send("m",mdns(b"\x84\0",b"Barco-F80")); send("m",mdns(b"\x84\0",b"christie-m4k")); d3=dets()
check("brand in mDNS answer", d3["Barco"]["packets"]==2 and d3["Christie"]["packets"]==2)
send(53862,b"DA\x01\x0aSONY"+b"VPL-FHZ85".ljust(12,b"\0")+bytes(30)); send(9131,amx(b"Barco")); send(9875,sap(b"video")); send("m",svc(b"_switcher_ctrl",b"_udp")); time.sleep(0.2)   # read soon: the list returns the newest 200
info=[r[7] for r in get("packets?since=0")["packets"]]; check("packet list names the projector", "VPL-FHZ85" in info and "Barco X1" in info)
check("packet list names the stream and the ATEM", "video: Cam 1" in info and "Blackmagic ATEM announcement" in info)
n=get("net"); check("net", n["groups"]>=17 and n["counters"]["rx_packets"]>100, n["groups"])
r=post("ping",{"op":"start","dest":"127.0.0.1","interval":0.2}); time.sleep(1.2); r=post("ping",{"op":"stop"}); print("ping:", r["sent"], r["recv"], r["note"])
r=post("ping",{"op":"start","dest":"127.0.0.1; rm -rf /"}); check("ping rejects junk", "error" in r, r)
# --- security checks
import http.client
c=http.client.HTTPConnection("127.0.0.1",8520); c.request("GET","/api/status",headers={"Host":"evil.example.com"}); check("host check", c.getresponse().status==403)
c=http.client.HTTPConnection("127.0.0.1",8520); c.request("POST","/api/tx_all",body='{"enabled":true}',headers={"Content-Type":"application/json","Origin":"http://evil.example.com"}); check("origin check", c.getresponse().status==403)
c=http.client.HTTPConnection("127.0.0.1",8520); c.request("POST","/api/tx_all",body='{"enabled":true}',headers={"Content-Type":"text/plain"}); check("content-type check", c.getresponse().status==415)
post("tx_all",{"enabled":False})
print("errors:", get("status")["errors"])
print("ALL PASS" if ok else "SOME FAILED")
