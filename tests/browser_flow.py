"""Drives the screen in Chrome with Playwright against the simulated rig and saves screenshots to /tmp.

Needs: pip install playwright, a Chrome at /usr/bin/google-chrome, and the app running with --demo on port 8520.
"""
import asyncio
from playwright.async_api import async_playwright
async def main():
    async with async_playwright() as p:
        b=await p.chromium.launch(executable_path="/usr/bin/google-chrome",args=["--no-sandbox","--no-proxy-server","--use-fake-ui-for-media-stream","--use-fake-device-for-media-stream","--autoplay-policy=no-user-gesture-required"])
        pg=await b.new_page(viewport={"width":1440,"height":1000})
        errs=[]
        pg.on("console",lambda m: errs.append(m.text) if m.type=="error" else None)
        pg.on("pageerror",lambda e: errs.append("PAGEERR "+str(e)))
        pg.on("dialog",lambda d: asyncio.ensure_future(d.accept("Front wash")))
        await pg.goto("http://127.0.0.1:8520/#dmx/receive"); await pg.wait_for_timeout(1500)
        # RGB view of Art-Net 1 + flicker finder on sACN 1
        await pg.click('.stream[data-key="artnet:1"]'); await pg.click('#vMode button[data-v="rgb"]'); await pg.wait_for_timeout(700)
        await pg.screenshot(path="/tmp/f_rgb.png")
        await pg.click('.stream[data-key="sacn:1"]'); await pg.click('#vMode button[data-v="grid"]'); await pg.click('#vFlick'); await pg.wait_for_timeout(2500)
        await pg.screenshot(path="/tmp/f_grid.png")
        await pg.click('#vStore'); await pg.wait_for_timeout(300)
        # transmit
        await pg.click('#subtabs button[data-tab="transmit"]'); await pg.wait_for_timeout(600)
        await pg.click('#txAdd'); await pg.wait_for_timeout(700); await pg.click('#txAdd'); await pg.wait_for_timeout(900)
        rows=await pg.query_selector_all('#txRows tr'); print("rows",len(rows))
        await pg.select_option('#txRows tr:nth-child(2) select[data-f="proto"]','sacn'); await pg.wait_for_timeout(900)
        await pg.fill('#txRows tr:nth-child(2) input[data-f="universe"]','5'); await pg.press('#txRows tr:nth-child(2) input[data-f="universe"]','Tab'); await pg.wait_for_timeout(900)
        await pg.select_option('#txRows tr:nth-child(2) select[data-f="source"]','artnet:0'); await pg.wait_for_timeout(900)
        await pg.fill('#cmd','1 thru 12 @ 50%'); await pg.press('#cmd','Enter')
        await pg.fill('#cmd','3+7 @ full'); await pg.press('#cmd','Enter')
        await pg.fill('#fxStart','13'); await pg.fill('#fxCount','3'); await pg.click('#fxApply')
        # drag fader 24
        f=await pg.query_selector('.fader[data-ch="24"] .track'); bb=await f.bounding_box()
        await pg.mouse.move(bb["x"]+bb["width"]/2, bb["y"]+bb["height"]-5); await pg.mouse.down(); await pg.mouse.move(bb["x"]+bb["width"]/2, bb["y"]+bb["height"]*0.25, steps=6); await pg.mouse.up()
        await pg.click('#txAllOn'); await pg.wait_for_timeout(1800)
        await pg.screenshot(path="/tmp/f_tx.png")
        print("fader vals", await pg.evaluate("[S.faders[0],S.faders[2],S.faders[12],S.faders[13],S.faders[23]]"))
        print("bad dest ->"); await pg.fill('#txRows tr:nth-child(1) input[data-f="dest"]','nope'); await pg.press('#txRows tr:nth-child(1) input[data-f="dest"]','Tab'); await pg.wait_for_timeout(500); print(" toast:", await pg.inner_text('#toast'))
        # scenes
        await pg.click('#subtabs button[data-tab="scenes"]'); await pg.wait_for_timeout(1500)
        await pg.click('.scene[data-n="2"] button[data-act="store"]'); await pg.wait_for_timeout(500)
        await pg.click('.scene[data-n="2"] button[data-act="rename"]'); await pg.wait_for_timeout(1500)
        await pg.screenshot(path="/tmp/f_scenes.png")
        # fx
        await pg.click('#subtabs button[data-tab="fx"]'); await pg.wait_for_timeout(800); await pg.click('button[data-p="wave"]'); await pg.wait_for_timeout(900)
        await pg.screenshot(path="/tmp/f_fx.png")
        await pg.click('#subtabs button[data-tab="timing"]'); await pg.wait_for_timeout(1500); await pg.screenshot(path="/tmp/f_timing.png")
        # rdm
        await pg.click('#rail button[data-sec="rdm"]'); await pg.wait_for_timeout(1800)
        print("rdm ip", await pg.input_value('#rdIp'))
        await pg.click('#rdFull'); await pg.wait_for_timeout(6500)
        await pg.click('#rdRows tr:nth-child(1) td:nth-child(2)'); await pg.wait_for_timeout(2500)
        await pg.fill('#dvAddr','200'); await pg.click('button[data-set="address"]'); await pg.wait_for_timeout(2000)
        await pg.fill('#dvPid','0200'); await pg.fill('#dvData','00'); await pg.click('#dvSend'); await pg.wait_for_timeout(800)
        await pg.screenshot(path="/tmp/f_rdm.png", full_page=True)
        print("rdm raw:", await pg.inner_text('#dvOut'))
        # ethernet
        for t in ["protocols","devices","multicast","packets"]:
            await pg.click('#rail button[data-sec="eth"]'); await pg.click('#subtabs button[data-tab="%s"]'%t); await pg.wait_for_timeout(2300); await pg.screenshot(path="/tmp/f_eth_%s.png"%t)
        # timecode: play LTC, start reader (fake mic), art-net tx
        await pg.click('#rail button[data-sec="tc"]'); await pg.wait_for_timeout(600)
        await pg.select_option('#ltRate','29.97df'); await pg.click('#ltPlay'); await pg.click('#atPlay'); await pg.click('#lrGo'); await pg.wait_for_timeout(2500)
        await pg.screenshot(path="/tmp/f_tc.png")
        print("ltc out:", await pg.inner_text('#ltTc'), "| ltc in info:", (await pg.inner_text('#lrInfo')).replace("\n"," / "), "| art out:", await pg.inner_text('#atTc'), "| art in:", await pg.inner_text('#arTc'))
        await pg.click('#ltPause'); await pg.wait_for_timeout(400); a=await pg.inner_text('#ltTc'); await pg.wait_for_timeout(500); print("paused stays:", a==await pg.inner_text('#ltTc'))
        await pg.click('#stopAll'); await pg.wait_for_timeout(1500)
        print("lamps after stop:", await pg.evaluate("[...document.querySelectorAll('.lamp.live')].map(x=>x.textContent)"))
        await pg.click('#rail button[data-sec="set"]'); await pg.wait_for_timeout(900); await pg.screenshot(path="/tmp/f_set.png")
        await pg.fill('#stSf','1'); await pg.fill('input[data-k="sacn_to"]','40'); await pg.press('input[data-k="sacn_to"]','Tab'); await pg.wait_for_timeout(1500)
        # narrow layout
        await pg.set_viewport_size({"width":420,"height":860}); await pg.goto("http://127.0.0.1:8520/#dmx/receive"); await pg.reload(); await pg.wait_for_timeout(1500); await pg.screenshot(path="/tmp/f_mobile.png")
        print("ERRORS:", errs)
        await b.close()
asyncio.run(main())
