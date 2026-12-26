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
| Ethernet | Protocol detector (Art-Net, sACN, MA-Net, HogNet, CITP, PSN, Dante, PTP and more), packet list, device list with Art-Net node scan and ping sweep, ping, multicast streams and sACN universe discovery |
| Timecode | LTC in and out through the sound card, Art-Net timecode in and out |

Every output starts switched off, and a red **Stop all outputs** button is on screen whenever anything is sending.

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

- **One lighting program per computer for unicast.** If a media server, a console onPC or another Art-Net tool runs on the same computer, data sent straight to this computer's address reaches only one of them. The app warns when it sees the port is shared, and it never takes over a detector port another program holds.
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

- **Tested:** Art-Net and sACN send and receive over real UDP on Linux, including multicast across a wide universe range; the RDM flow against the simulated node; the LTC encoder and decoder at every frame rate; every screen in Chrome.
- **Not yet proven:** real nodes, consoles and RDM fixtures; a USB DMX interface; LTC through a real sound card; Windows and macOS (their system-specific parts were checked against sample output only).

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
