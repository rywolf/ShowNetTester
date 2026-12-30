# ShowNet Tester

A software test bench for entertainment lighting networks. It covers the network-side jobs of a handheld DMX and Ethernet tester: Art-Net, sACN, RDM, DMX over USB, timecode and general network checks. It runs on a laptop and shows its screen in your browser.

One Python file, no packages to install.

![ShowNet Tester showing an Art-Net universe as RGB pixels](docs/screenshot.png)

## Run it

You need Python 3.8 or newer. Nothing else.

| System | Start | Try it with no hardware |
|---|---|---|
| Linux, macOS | `./start.sh` | `./start-demo.sh` |
| Windows | double-click `Start ShowNet Tester.bat` | double-click `Start ShowNet Tester Demo.bat` |
| Anything | `python3 shownet_tester.py` | `python3 shownet_tester.py --demo` |

It prints an address (`http://127.0.0.1:8520/`) and opens it in your browser. Leave the terminal open. Ctrl+C stops every output and quits.

The demo runs a simulated console, a 4-port Art-Net node, three RDM fixtures and a timecode source on your own computer, so every screen has something to show.

### First run

- **Windows:** the firewall asks about Python. Allow it on private and public networks, or nothing is received.
- **Linux:** if nothing is received, open the two lighting ports: `sudo ufw allow 6454/udp && sudo ufw allow 5568/udp` (firewalld: `sudo firewall-cmd --add-port=6454/udp --add-port=5568/udp`).

### On site

1. Plug into the lighting network and give the adapter an address in its range.
2. Settings, Network adapter: pick that adapter.
3. DMX, Receive shows every Art-Net universe on the wire and sACN universes 1 to 16. Widen the sACN range in Settings.
4. If the console sends Art-Net by unicast, switch on Settings, Answer Art-Net polls, so the console includes this computer.

## What it does

| Area | Functions |
|---|---|
| DMX receive | Every Art-Net universe and a range of sACN universes as bars, values, RGB or RGBW pixels. Flicker finder marks channels that change and the range they moved through |
| DMX transmit | Art-Net, sACN or USB DMX outputs fed from live faders, a scene, the FX engine, a recording or any received universe. Command line such as `1 thru 12 @ 50%` |
| Gateway | Any received universe can feed any output, so it converts between Art-Net, sACN and USB DMX |
| Scenes, FX, recorder | 12 saved scenes, an FX engine with tap tempo and ready-made checks (channel walk, RGB chase), record a universe and loop it |
| Timing | Packet rate, gaps, jitter, sequence errors, and a warning when two sources send the same universe |
| RDM | Discovery through an Art-Net node, device info, start address, personality, label, identify, sensors, raw GET and SET, and a log of all RDM traffic |
| Ethernet | Protocol detector (Art-Net, sACN, MA-Net, HogNet, CITP, PSN, Dante, PTP, video, LED and laser gear and more), packet list, device list with Art-Net node scan and ping sweep, ping, multicast streams and sACN universe discovery |
| Timecode | LTC in and out through the sound card, Art-Net timecode in and out |

Every output starts switched off, and a red **Stop all outputs** button is on screen whenever anything is sending.

### Video, camera, LED and laser gear

The Protocols page listens for these. "Signature" means the packet itself is checked; "port only" means anything else on that port would look the same.

With a firewall on Linux, open the UDP ports below for the gear you want to see.

| Entry | Listens on | Recognized by | Source |
|---|---|---|---|
| Barco, Christie | mDNS (5353) and AMX beacons (9131) | the brand name in the announcement. Barco Pulse projectors announce themselves with Avahi and Christie Conductor finds projectors with Bonjour, but neither document gives the exact name, so a device that leaves the brand out is missed | [Barco](https://www.barco.com/manuals/R5916611/din3lcplb2ab.html), [Christie](https://www.christiedigital.com/globalassets/resources/public/020-103241-07-Christie-LIT-MAN-USR-Christie-Conductor.pdf) |
| Christie Spyder | UDP 11116; UDP 11118 on 239.192.25.25 | signature; port only for 11118 | [Christie](https://www.manualslib.com/manual/2088615/Christie-Spyder-X80.html?page=8); 11118 from the open-source [SpyderClientLibrary](https://github.com/dsmithson/SpyderClientLibrary) |
| PJLink | UDP 4352 | signature | [PJLink class 2](https://pjlink.jbmia.or.jp/english/data_cl2/PJLink_5-1.pdf) |
| Epson ESC/VP.net | UDP 3629 | signature | [Epson protocol document](https://support.atlona.com/hc/en-us/article_attachments/360074216753) |
| Sony projector | UDP 53862 | signature | [Sony SDAP](https://www.manualsdir.com/manuals/444858/sony-vpl-vw100.html?page=10) |
| NovaStar LED | UDP 3800 | signature | [NovaStar control protocol](https://www.ezledvisual.com/storage/file/20240926/1727345680305657.pdf) |
| WATCHOUT 7 | UDP 3011, 3012 on 239.2.2.2 | port only | [Dataton](https://docs.dataton.com/guide/watchout/network-setup/firewall-configuration.html) |
| PIXERA | UDP 28018, 21565, 30242 on 224.0.2.20, 224.0.2.21, 224.0.0.242 | port only | [AV Stumpfl](https://help.pixera.one/en_US/project-management/1014364-pixera-network-usage) |
| Blackmagic | mDNS (5353) | service names `_blackmagic`, `_switcher_ctrl` (ATEM), `_hyperdeck_ctrl`, `_videohub` | not published by Blackmagic; used by several open-source tools, and `_switcher_ctrl` was [recorded from a real ATEM](https://github.com/ioBroker/ioBroker.discovery) |
| NDI | mDNS (5353) | service name | [NDI](https://docs.ndi.video/all/getting-started/white-paper/ndi-related-network-ports) |
| OMT | mDNS (5353) | service name | [Open Media Transport](https://github.com/openmediatransport/libomtnet) |
| NMOS | mDNS (5353) | service names | [AMWA IS-04](https://specs.amwa.tv/is-04/v1.3/docs/Discovery.html) |
| SAP stream list | UDP 9875 on 224.2.127.254, 239.255.255.255 | signature; the packet list shows video or audio and the stream name | [RFC 2974](https://www.rfc-editor.org/rfc/rfc2974) |
| Sony PTZ camera setup | UDP 52380 | signature | [Sony](https://sony.net/Products/CameraSystem/CA/BRC_X400_SRG_X400/Technical_Document/E042100211.pdf) |
| ONVIF camera | UDP 3702 on 239.255.255.250 | signature | [ONVIF](https://www.onvif.org/specs/core/ONVIF-Core-Specification-v242.pdf) |
| Q-SYS | UDP 2467 to 2470 on 224.0.23.175 | port only | [Q-SYS](https://help.qsys.com/q-sys_10.4/content/Networking/Multicast_Traffic.htm) |
| AMX beacon | UDP 9131 on 239.255.250.250 | signature | [Optoma](https://www.manualslib.com/manual/550957/Optoma-Eh501.html?page=80), [Global Cache](https://www.globalcache.com/files/releases/flex-16/API-Flex_TCP_1.6.pdf) |
| Pangolin BEYOND | UDP 16062 | port only | [Pangolin](https://wiki.pangolin.com/doku.php?id=beyond%3Apackage-sender) |
| Pangolin FB4 (unconfirmed) | UDP 9022 | port only | one [user report](https://forums.pangolin.com/threads/changing-default-port-number-from-9022.29233/). Pangolin calls the protocol proprietary and does not publish it |
| IDN laser (ILDA) | UDP 7255 | port and command byte | [ILDA](https://www.ilda.com/resources/StandardsDocs/IDN-Hello-2022-03-27-draft.pdf) |
| Ether Dream laser | UDP 7654 | port and packet length | [protocol source](https://docs.rs/crate/ether-dream/0.2.5/source/src/protocol.rs) |

An FB4 run from a lighting console in Art-Net mode shows up as Art-Net. Barco and Christie projector commands, Barco Event Master, ATEM, HyperDeck and Videohub control, SRT, RTMP and the NDI and ST 2110 pictures themselves are not detected: they run straight between devices, or on multicast groups chosen for each show.

### Timecode above 30 fps

Rates from 47.952 to 120 are available. LTC and Art-Net timecode cannot carry a frame number above 29, so above 30 the wire still counts at 24, 25, 29.97 or 30 and each timecode frame covers 2, 3 or 4 picture frames. That is how SMPTE timecode works at those rates, so receivers lock as usual. The readouts show the picture-rate frame count (00 to 59 at 60).

## What it cannot do

A laptop sees packets, not voltages or wires. These need test hardware on the cable:

- 5-pin XLR cable test
- PoE test
- DMX scope, break and mark-after-break lengths
- Link speed, duplex, dropped frames, LLDP switch port names
- Traffic between two other devices on a switch (needs a mirrored port and a capture tool)

## Good to know

- **One lighting program per computer for unicast.** If a media server, a console onPC or another Art-Net tool runs on the same computer, data sent straight to this computer's address reaches only one of them. The app warns when it sees the port is shared, and it never takes over a detector port another program holds. The one port it shares is mDNS (5353), which is designed for that.
- **USB DMX** (Enttec DMX USB Pro compatible, or an Open DMX cable for send only) needs `pyserial`. Windows: `pip install pyserial`. Debian or Ubuntu: `sudo apt install python3-serial`, then `sudo usermod -aG dialout $USER` and log back in.
- **Phone or tablet as the screen:** start with `--lan` and open the address it prints. There is no password, so only do this on a network you trust.
- **No screen on the box** (server, Raspberry Pi, SSH): `./start.sh --lan --no-browser`. LTC through the sound card needs the screen opened on the box itself.
- **Linux:** do not run it with sudo. The only cost is the PTP clock detector, which needs ports below 1024.
- Settings, scenes and recordings are kept in a `shownet_data` folder next to the app.

## Options

```
--demo         simulated rig, no hardware needed
--lan          let other devices on the network open the screen (no password)
--iface IP     IP address of the network adapter to use
--port N       port for the screen (default 8520)
--no-browser   do not open a browser
--data DIR     folder for settings, scenes and recordings
```

## Status

Version 1.1. Honest state of testing:

- **Tested:** Art-Net and sACN send and receive over real UDP on Linux, including multicast across a wide universe range; the RDM flow against the simulated node; the LTC encoder and decoder at every frame rate; every screen in Chrome; the video, camera, LED and laser detectors against packets built from the documents above.
- **Not yet proven:** real nodes, consoles and RDM fixtures; real projectors, video gear, cameras, LED processors and laser gear; a USB DMX interface; LTC through a real sound card; Windows and macOS (their system-specific parts were checked against sample output only).

Bug reports from real rigs are the most useful thing you can send.

## Working on it

The app ships as one file, `shownet_tester.py`, which is built from the parts in `src/`:

```
src/core.py      protocol constants, packet builders and parsers, USB DMX
src/engine.py    receive and transmit engine, RDM controller, simulated rig
src/server.py    the API the screen talks to, HTTP server, command line
src/ui.html      the screen (HTML, CSS and JavaScript in one page)
```

Edit those, then rebuild:

```
python3 build.py
```

Tests:

```
node tests/test_ltc.js                                   # timecode encoder and decoder

python3 shownet_tester.py --demo --no-browser --data /tmp/shownet_test &
python3 tests/test_backend.py                            # engine, over real UDP, against the simulated rig
```

`tests/browser_flow.py` drives the screen in Chrome with Playwright and saves screenshots.
