"""Render disposable dashboard fixtures at phone, tablet and desktop widths."""
import argparse
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import shutil
import threading
import time
import tempfile
import wave

from playwright.sync_api import sync_playwright
import uvicorn

from dashboard import create_app
from fake_device import changed, free_port, segment
from protocol import parse_metadata
from storage import Store, speaker_feedback_hash, stable_id


def find_chrome(env=None, which=shutil.which, exists=os.path.isfile):
    env = os.environ if env is None else env
    override = env.get("WEARABLE_CHROME_PATH")
    if override and exists(override):
        return override
    for name in ("chrome", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        path = which(name)
        if path:
            return path
    for prefix in ("C:/Program Files", "C:/Program Files (x86)"):
        path = prefix + "/Google/Chrome/Application/chrome.exe"
        if exists(path):
            return path
    return None


def seed(root):
    store = Store(root)
    for number, flavor in enumerate(("speech-preview","faster-whisper")):
        identifier=f"synthetic-recording-{number}"
        audio, meta = segment(identifier,complete=False,speech=bytes(5*32000))
        at=datetime.fromtimestamp(time.time()+number,timezone.utc).isoformat()
        meta=changed(meta,start_time=at,bookmarks=[1600])
        metadata = parse_metadata(meta)
        store.put(metadata,meta,audio)
        folder=root/"processed"/stable_id(metadata.device_id,identifier)
        folder.mkdir(parents=True)
        spans=[{"speaker":"Anthony" if i%2==0 else "Other 1","speaker_score":.66,
                "start_s":i*.5,"end_s":i*.5+.45,
                "text":"Synthetic fixture. The team agreed to revise the outline and review the next steps."} for i in range(10)]
        with wave.open(str(folder/"audio.wav"),"wb") as handle:
            handle.setparams((1,2,16000,0,"NONE","not compressed"))
            handle.writeframes(audio)
        (folder/"transcript.json").write_text(json.dumps({"wav_file":"audio.wav","utterances":spans,
            "provisional":flavor=="speech-preview"}),encoding="utf-8")
        with store.connect() as db:
            db.execute("UPDATE recordings SET done_revision=revision,result_engine=?,result_path=? WHERE recording_id=?",
                (flavor,(folder/"transcript.json").relative_to(root).as_posix(),identifier))


def reveal_source(page, recording):
    button = page.locator(f'[data-transcript="{recording}"]')
    button.wait_for(state="attached")
    group = page.locator(".conversation").filter(has=button)
    if group.count() and group.get_attribute("open") is None:
        group.locator(":scope > summary").click()
    return button


def run(root,dest,webkit=False,chrome=None,backlog_only=False):
    port=free_port()
    seed(root)
    server=uvicorn.Server(uvicorn.Config(create_app(root,port=port),host="127.0.0.1",port=port,log_level="error"))
    thread=threading.Thread(target=server.run,daemon=True)
    thread.start()
    try:
        deadline=time.monotonic()+10
        while not server.started and time.monotonic()<deadline: time.sleep(.05)
        assert server.started
        with sync_playwright() as pw:
            browser=(pw.webkit.launch() if webkit else pw.chromium.launch(
                executable_path=chrome))
            if backlog_only:
                backlog_screenshots(browser, root, port, dest, baseline=True)
                browser.close()
                return
            sizes=((375,812),) if webkit else ((360,800),(375,812),(430,932),(820,1180),(1280,800),(2560,1440))
            for width,height in sizes:
                page=browser.new_page(viewport={"width":width,"height":height},color_scheme="dark")
                errors=[]
                page.on("pageerror",lambda error:errors.append(str(error)))
                suffix=f"{width}x{height}"+("-webkit" if webkit else "")
                views=("recordings",) if webkit else ("home","recordings","moments","inbox","search","settings")
                for view in views:
                    page.goto(f"http://127.0.0.1:{port}/#{view}")
                    page.locator('#content[aria-busy="false"]').wait_for(state='attached')
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"),(width,view)
                    page.screenshot(path=str(dest/f"{suffix}-{view}.png"),full_page=True)
                page.goto(f"http://127.0.0.1:{port}/#recordings")
                reveal_source(page,"synthetic-recording-1").click()
                dialog=page.locator("#transcript-dialog[open]")
                dialog.wait_for()
                assert dialog.evaluate("(node)=>node.scrollWidth <= node.clientWidth+1")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                if width < 700:
                    assert dialog.get_by_role("button",name="Not me",exact=True).first.bounding_box()["height"]>=44
                if 700<=width<=1100:
                    assert dialog.evaluate("(node)=>node.classList.contains('transcript-pane')")
                page.screenshot(path=str(dest/f"{suffix}-transcript.png"))
                dialog.locator(".transcript-row button[data-time]").first.click()
                audio = dialog.locator("audio")
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    if audio.evaluate("(node) => node.readyState >= 1 && (!node.paused || node.ended)"):
                        break
                    time.sleep(.05)
                else:
                    raise AssertionError(audio.evaluate("(node) => [node.readyState, node.paused, node.error?.code]"))
                dialog.get_by_role("button",name="Close",exact=True).click()
                reveal_source(page,"synthetic-recording-0").click()
                dialog.get_by_text("Speech preview, full transcript pending").wait_for()
                assert dialog.get_by_role("button",name="Not me",exact=True).count()==0
                assert dialog.get_by_role("checkbox",name="Moments I said").count()==0
                assert not errors,errors
                page.close()
                print("PASS viewport",suffix,flush=True)
            check_feedback_hint(browser, root, port)
            if not webkit:
                workspace_screenshots(browser, root, port, dest)
                safe_area_screenshots(browser, root, port, dest)
            backlog_screenshots(browser, root, port, dest, baseline=False)
            check_duo_preference(browser, port)
            browser.close()
    finally:
        server.should_exit=True
        thread.join(10)


def backlog_screenshots(browser, root, port, dest, baseline):
    from dashboard_day_smoke import populate_workspace

    device = populate_workspace(root)
    with Store(root).connect() as db:
        db.executemany("INSERT INTO failures(happened,device_id,code,source) VALUES (?,?,?,?)", (
            (time.time()-600, device, "INVALID_SIGNATURE", "intake-status"),
            (time.time()-500, device, "DEVICE_MISMATCH", "intake-upload"),
            (time.time()-400, device, "UPLOAD_TRANSPORT", "device"),
        ))
    midnight = datetime.now().replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
    with Store(root).connect() as db:
        db.execute("""UPDATE device_status SET payload=json_set(payload,'$.battery_pct',80,
                   '$.battery_sense','connected') WHERE device_id=?""", (device,))
        db.executemany("INSERT OR REPLACE INTO battery_samples VALUES (?,?,?,?,?,?,?,?)",
            [(device,"synthetic-battery",i*60000,int((midnight+9*3600+i*60)*1000),
              3990-i*2,"sd_write" if i%2 else "recording",None,False) for i in range(61)])
    cases = (
        ("duo-closed", 520, 890, (30, 140, 28, 6), "", "right"),
        ("portrait-360", 360, 800, (0, 0, 0, 0), "", "bottom"),
        ("portrait-375", 375, 812, (0, 0, 0, 0), "", "bottom"),
        ("portrait-390", 390, 844, (0, 0, 0, 0), "", "bottom"),
        ("portrait-430", 430, 932, (0, 0, 0, 0), "", "bottom"),
        ("landscape-notched", 844, 390, (0, 47, 21, 47), "", "bottom"),
        ("short-landscape", 745, 320, (18, 55, 24, 0), "?nav=right", "right"),
        ("desktop-override", 1280, 800, (0, 0, 0, 0), "?nav=bottom", "bottom"),
    )
    for name, width, height, insets, query, expected in cases:
        page = browser.new_page(viewport={"width": width, "height": height}, color_scheme="dark")
        css = ":root{" + ";".join(f"--safe-{side}:{amount}px" for side, amount in
                                  zip(("top", "right", "bottom", "left"), insets)) + "}"
        page.route("**/workspace.css", lambda route: route.fulfill(
            response=(response := route.fetch()), body=response.text() + css))
        page.goto(f"http://127.0.0.1:{port}/{query}#home")
        page.locator('#content[aria-busy="false"]').wait_for(state="attached")
        if not baseline:
            chart = page.get_by_role("img", name="Battery voltage by local time")
            chart.wait_for()
            page.locator("#device-pill [aria-label='Estimated battery']").get_by_text("80%", exact=True).wait_for()
            assert chart.bounding_box()["width"]<=page.locator("#content").bounding_box()["width"]
            assert page.locator(".battery-bands span").count()==61
            assert page.get_by_text("percentage points/h", exact=False).is_visible()
            assert page.locator("html").get_attribute("data-phone-nav") == expected, name
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), name
            header = page.locator(".app-bar").bounding_box()
            title = page.locator(".workspace-title").bounding_box()
            refresh = page.locator("#refresh").bounding_box()
            pill = page.locator("#device-pill").bounding_box()
            assert refresh["height"]>=44 and refresh["width"]>=44, (name,refresh)
            assert 0<=header["x"]+header["width"]-refresh["x"]-refresh["width"]<=16, (name,header,refresh)
            assert title["y"]<=refresh["y"]+refresh["height"]/2<=title["y"]+title["height"], (name,title,refresh)
            assert pill["x"]+pill["width"]<=refresh["x"], (name,pill,refresh)
            assert pill["y"]<=refresh["y"]+refresh["height"]/2<=pill["y"]+pill["height"], (name,pill,refresh)
            if width<700:
                assert pill["width"]>=44 and pill["height"]>=44, (name,pill)
            rail = page.locator(".rail")
            buttons = [button.bounding_box() for button in page.locator("#primary-nav a").all()]
            assert len(buttons) == 6 and all(b["height"] >= 44 and b["width"] >= 44 for b in buttons)
            if expected == "right":
                top, right, bottom, _ = insets
                box = rail.bounding_box()
                assert abs(box["x"] + box["width"]/2 - (width - right/2)) < .51, (name, box)
                assert box["y"] >= top and box["y"]+box["height"] <= height-bottom, (name, box)
                content = page.locator("#content").bounding_box()
                assert 0<=box["x"]-content["x"]-content["width"]<=12, (name,content,box)
                rail.evaluate("(node) => node.scrollTop = node.scrollHeight")
                last = page.locator("#primary-nav a").last.bounding_box()
                assert last["height"]>=44 and last["y"]>=box["y"], (name,last,box)
                assert last["y"]+last["height"]<=box["y"]+box["height"]+.1, (name,last,box)
                rail.evaluate("(node) => node.scrollTop = 0")
            else:
                assert len({round(b["y"]) for b in buttons}) == 1, name
        page.screenshot(path=str(dest/f"{name}.png"), animations="disabled")
        if not baseline and name == "duo-closed":
            page.evaluate("document.documentElement.style.setProperty('--safe-right','0px')")
            page.locator('html[data-phone-nav="bottom"]').wait_for(state="attached")
            page.evaluate("document.documentElement.style.removeProperty('--safe-right')")
            page.locator('html[data-phone-nav="right"]').wait_for(state="attached")
            page.goto(f"http://127.0.0.1:{port}/?nav=right#home")
            page.evaluate("document.documentElement.style.setProperty('--safe-right','0px')")
            page.locator('html:not([data-nav-in-strip])').wait_for(state="attached")
            rail = page.locator(".rail").bounding_box()
            content = page.locator("#content").bounding_box()
            assert abs(width-rail["x"]-rail["width"]-8)<.51
            assert 0<=rail["x"]-content["x"]-content["width"]<=12
        if not baseline and name == "desktop-override":
            page.evaluate("window.refreshProbe = true")
            with page.expect_response(lambda response: "/api/status?" in response.url) as status:
                page.get_by_role("button", name="Refresh", exact=True).click()
            assert status.value.ok
            assert page.evaluate("window.refreshProbe") is True
            refresh = page.get_by_role("button", name="Refresh", exact=True)
            page.get_by_text("Updated.", exact=True).wait_for()
            page.evaluate("""() => {
                const fetchStatus = window.fetch;
                window.fetch = (url, ...args) => {
                    if (new URL(url, location.href).pathname !== '/api/status') return fetchStatus(url, ...args);
                    window.fetch = fetchStatus;
                    return new Promise((_, reject) => {
                        window.rejectRefresh = () => reject(new Error('Synthetic network failure'));
                        document.documentElement.dataset.refreshHeld = 'true';
                    });
                };
            }""")
            refresh.click()
            page.locator("html[data-refresh-held]").wait_for(state="attached")
            with page.expect_response(lambda response: "/api/status?" in response.url) as newer_status:
                page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            assert newer_status.value.ok
            page.evaluate("window.rejectRefresh()")
            page.locator("#refresh:enabled").wait_for()
            assert page.get_by_text("Updated.", exact=True).is_visible()
            assert not page.get_by_text("Sync status could not refresh.", exact=True).is_visible()
            page.locator("#device-pill").click()
            drawer = page.get_by_role("dialog", name="Diagnostics")
            selector = drawer.locator("#device")
            selector.select_option(device)
            actions = drawer.get_by_text("Auth recovery", exact=True)
            actions.nth(1).wait_for()
            assert actions.count() == 2
            for action in actions.all():
                action.click()
                assert action.locator("..").get_attribute("open") is not None
        page.close()
        print("PASS backlog", name, flush=True)


def workspace_screenshots(browser, root, port, dest):
    from dashboard_day_smoke import populate_workspace

    device = populate_workspace(root)
    for width, height in ((390,844),(1440,1000)):
        for theme in ("dark","light"):
            page = browser.new_page(viewport={"width":width,"height":height},color_scheme=theme)
            page.add_init_script(f"localStorage.setItem('wearable-theme', '{theme}')")
            page.goto(f"http://127.0.0.1:{port}/#home")
            page.locator(f'#device option[value="{device}"]').wait_for(state="attached")
            page.locator("#device-pill").click()
            page.locator("#device").select_option(device)
            page.get_by_role("dialog",name="Diagnostics").get_by_role("button",name="Close").click()
            page.locator(".brief-lead").wait_for()
            page.get_by_text("Send the draft checklist").wait_for()
            page.get_by_role("link", name="Review inbox, 2 pending", exact=True).wait_for()
            if width == 390:
                page.locator('button[data-day-delta="-1"]').first.click()
                page.get_by_text("No items need approval for this day.").wait_for()
                page.get_by_role("link", name="Review inbox, 2 pending", exact=True).wait_for()
                page.goto(f"http://127.0.0.1:{port}/#search")
                page.get_by_role("link", name="Review inbox, 2 pending", exact=True).wait_for()
                page.goto(f"http://127.0.0.1:{port}/#home")
                page.locator('button[data-day-delta="1"]').first.click()
                page.get_by_text("Send the draft checklist").wait_for()
            stem = dest/f"workspace-{width}-{theme}"
            page.screenshot(path=str(stem)+"-home.png",full_page=width>700,animations="disabled")
            page.get_by_role("button",name="Approve").first.click()
            page.get_by_text("Saved locally.",exact=True).wait_for()
            page.get_by_role("link", name="Review inbox, 1 pending", exact=True).wait_for()
            page.get_by_role("button",name="Dismiss").first.click()
            page.get_by_text("Dismissed.",exact=True).wait_for()
            page.get_by_role("link", name="Review inbox", exact=True).wait_for()
            # Restore the disposable pending cards for the next screenshot.
            populate_workspace(root)
            page.goto(f"http://127.0.0.1:{port}/#recordings")
            page.locator(".conversation > summary").first.wait_for()
            page.screenshot(path=str(stem)+"-recordings.png",full_page=width>700,animations="disabled")
            page.locator("#device-pill").click()
            page.get_by_role("dialog",name="Diagnostics").wait_for()
            page.screenshot(path=str(stem)+"-diagnostics.png",animations="disabled")
            page.get_by_role("dialog",name="Diagnostics").get_by_role("button",name="Close").click()
            if width == 390:
                page.get_by_role("button", name="Raw segments", exact=True).click()
                page.locator(".source-row").first.wait_for()
                page.locator("[data-speed]").first.select_option("1.25")
                page.get_by_text("Source chunks",exact=True).first.click()
                page.get_by_role("button",name="Chunk 1 · 0:00").first.wait_for()
                page.get_by_role("button", name="All", exact=True).click()
                page.reload()
                assert page.get_by_role("button",name="All",exact=True).get_attribute("aria-pressed") == "true"
                assert page.get_by_role("button",name="Raw segments",exact=True).get_attribute("aria-pressed") == "true"
                assert page.locator("[data-speed]").first.input_value() == "1.25"
                page.goto(f"http://127.0.0.1:{port}/#settings")
                page.get_by_role("heading",name="Privacy & retention").wait_for()
                assert page.locator("#theme").input_value() == theme
                owner=page.locator("#owner-name-form")
                owner.get_by_label("Your display name").fill("Taylor")
                owner.get_by_role("button",name="Save").click()
                page.goto(f"http://127.0.0.1:{port}/#home")
                page.get_by_role("heading",name=re.compile(r"Good (morning|afternoon|evening), Taylor")).wait_for()
                page.goto(f"http://127.0.0.1:{port}/#settings")
                page.get_by_role("heading",name="Interface").wait_for()
                assert page.get_by_role("button",name="Delete last 10 min").is_visible()
                form = page.locator("#display-name-form")
                form.get_by_label("Device display name").fill("Studio wearable")
                form.get_by_role("button",name="Save").click()
                page.locator("#device-pill").get_by_text("Studio wearable").wait_for()
            page.close()
            print("PASS workspace",width,theme,flush=True)


def check_duo_preference(browser, port):
    page = browser.new_page(viewport={"width":390,"height":844})
    base = f"http://127.0.0.1:{port}/"
    page.goto(base+"#settings")
    page.locator('html[data-phone-nav="bottom"]').wait_for()
    page.locator("html").evaluate("(node) => node.style.setProperty('--safe-right','140px')")
    page.locator('html[data-phone-nav="right"]').wait_for()
    page.locator("html").evaluate("(node) => node.style.removeProperty('--safe-right')")
    page.locator('html[data-phone-nav="bottom"]').wait_for()
    page.locator("#phone-navigation").select_option("bottom")
    page.locator("html").evaluate("(node) => node.style.setProperty('--safe-right','140px')")
    assert page.locator("html").get_attribute("data-phone-nav") == "bottom"
    page.locator("#phone-navigation").select_option("auto")
    page.locator('html[data-phone-nav="right"]').wait_for()
    page.locator("#phone-navigation").select_option("right")
    page.goto(base+"#home")
    page.reload()
    page.locator('html[data-phone-nav="right"]').wait_for()
    page.goto(base+"?nav=bottom#home")
    page.locator('html[data-phone-nav="bottom"]').wait_for()
    page.close()
    print("PASS late Duo inset and saved navigation override",flush=True)


def safe_area_screenshots(browser, root, port, dest):
    from dashboard_day_smoke import populate_workspace

    populate_workspace(root)
    width,height=520,890
    insets={"top":30,"right":140,"bottom":28,"left":6}

    def safe(locator):
        box=locator.bounding_box()
        assert box and box["width"]>=44 and box["height"]>=44, box
        assert box["x"]>=insets["left"] and box["y"]>=insets["top"], box
        assert box["x"]+box["width"]<=width-insets["right"]+.1, box
        assert box["y"]+box["height"]<=height-insets["bottom"]+.1, box
        return box

    for mode in ("right","bottom"):
        page=browser.new_page(viewport={"width":width,"height":height},color_scheme="dark",reduced_motion="reduce")
        css=":root{"+ ";".join(f"--safe-{side}:{amount}px" for side,amount in insets.items())+"}"
        page.route("**/workspace.css",lambda route: route.fulfill(
            response=(response:=route.fetch()),body=response.text()+css))
        # Right mode must detect the simulated inset automatically. Force
        # bottom mode with the same inset to test its full safe-width layout.
        query="" if mode=="right" else "?nav=bottom"
        base=f"http://127.0.0.1:{port}/{query}"
        page.goto(base+"#home")
        page.locator(".brief-lead").wait_for()
        assert page.locator("html").get_attribute("data-phone-nav")==mode
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        buttons=page.locator("#primary-nav a").all()
        nav=[button.bounding_box() if mode=="right" else safe(button) for button in buttons]
        if mode=="right":
            for box in nav:
                assert box["width"]>=44 and box["height"]>=44
                assert abs(box["x"]+box["width"]/2-(width-insets["right"]/2))<.51
                assert insets["top"]<=box["y"]<=height-insets["bottom"]-box["height"]
            assert len({round(box["x"]) for box in nav})==1
            assert len({round(box["y"]) for box in nav})==6
            assert height-insets["bottom"]-12 <= nav[-1]["y"]+nav[-1]["height"]
            assert page.locator("#primary-nav a").first.evaluate("(node)=>getComputedStyle(node).borderRadius") == "50%"
            assert not page.locator("#primary-nav .rail-label").first.is_visible()
            assert page.locator("#inbox-nav-count").evaluate("(node)=>getComputedStyle(node).fontSize") == "0px"
        else:
            assert max(box["width"] for box in nav)-min(box["width"] for box in nav)<1
            assert len({round(box["y"]) for box in nav})==1
        page.get_by_role("link",name="Review inbox, 2 pending",exact=True).wait_for()
        page.screenshot(path=str(dest/f"safe-{mode}-home.png"))
        page.locator("#device-pill").click()
        drawer=page.get_by_role("dialog",name="Diagnostics")
        close=drawer.get_by_role("button",name="Close",exact=True)
        safe(close)
        header=drawer.locator(".drawer-title").bounding_box()
        first=drawer.locator(".drawer-controls").bounding_box()
        assert first["y"]>=header["y"]+header["height"], (first,header)
        assert drawer.get_by_text("Battery telemetry pending",exact=True).count()==1
        assert drawer.get_by_text("Battery ADC",exact=True).count()==0
        page.screenshot(path=str(dest/f"safe-{mode}-diagnostics.png"))
        drawer.locator(".diagnostic-scroll").evaluate("(node) => node.scrollTop = node.scrollHeight")
        assert drawer.locator(".drawer-title").bounding_box()["y"]==header["y"]
        page.mouse.click(width-8,height//2)
        assert not drawer.is_visible()
        page.locator("#device-pill").click()
        page.keyboard.press("Escape")
        assert not drawer.is_visible()
        page.locator("#device-pill").click()
        title=drawer.get_by_role("heading",name="Diagnostics")
        title.dispatch_event("pointerdown",{"pointerType":"touch","pointerId":2,"clientX":70,"clientY":60,"bubbles":True})
        title.dispatch_event("pointerup",{"pointerType":"touch","pointerId":2,"clientX":72,"clientY":135,"bubbles":True})
        assert not drawer.is_visible()
        page.goto(base+"#recordings")
        page.locator(".conversation > summary").first.wait_for()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=str(dest/f"safe-{mode}-recordings.png"))
        reveal_source(page,"appointment").click()
        safe(page.locator("#transcript-dialog").get_by_role("button",name="Close",exact=True))
        page.keyboard.press("Escape")
        page.locator("#confirm").evaluate("(dialog) => dialog.showModal()")
        safe(page.locator("#confirm").get_by_role("button",name="Cancel",exact=True))
        safe(page.locator("#confirm").get_by_role("button",name="Delete",exact=True))
        page.keyboard.press("Escape")
        if mode=="bottom":
            def more_results(route):
                result=route.fetch()
                route.fulfill(response=result,json={**result.json(),"has_more":True})
            page.route("**/api/conversations/**",more_results)
            page.reload()
            page.get_by_role("button",name="Next",exact=True).click()
            page.get_by_text("Page 2",exact=True).wait_for()
            page.locator('[data-nav="search"]').click()
            page.locator('[data-nav="recordings"]').click()
            page.get_by_text("Page 1",exact=True).wait_for()
        page.close()
        print(f"PASS safe-area {mode} with 140 px right inset",flush=True)


def check_feedback_hint(browser, root, port):
    store = Store(root)
    pcm, raw = segment("synthetic-confirmation", complete=False)
    metadata = parse_metadata(raw)
    store.put(metadata, raw, pcm)
    with store.connect() as db:
        current = db.execute("SELECT result_path FROM recordings WHERE recording_id='synthetic-recording-1'").fetchone()[0]
    path = root / current
    artifact = json.loads(path.read_text(encoding="utf-8"))
    artifact["speaker_feedback_hash"] = speaker_feedback_hash(())
    artifact["speaker_feedback_sampled_at"] = 1
    path.write_text(json.dumps(artifact), encoding="utf-8")
    page = browser.new_page()
    page.goto(f"http://127.0.0.1:{port}/#recordings")
    button = reveal_source(page,"synthetic-recording-1")
    dialog = page.locator("#transcript-dialog[open]")
    hint = dialog.get_by_text("Speaker confirmations changed. Re-run this recording for updated automatic labels.")
    button.click()
    dialog.wait_for()
    assert hint.count() == 0
    dialog.get_by_role("button", name="Close", exact=True).click()
    span = artifact["utterances"][0]
    with store.connect() as db:
        db.execute("""UPDATE recordings SET done_revision=revision,result_engine='faster-whisper',result_path=?
                      WHERE recording_id='synthetic-confirmation'""", (current,))
        db.execute("INSERT INTO recording_annotations VALUES (?,?,?)",
                   (metadata.device_id, metadata.recording_id, json.dumps({
                       "anthony_passages": [span], "speaker_feedback_changed_at": 2,
                   })))
    button.click()
    hint.wait_for()
    page.close()
    print("PASS speaker feedback hint appears after a newer confirmation", flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("dest",type=Path)
    parser.add_argument("--webkit",action="store_true")
    parser.add_argument("--backlog-baseline", action="store_true")
    args=parser.parse_args()
    chrome = None if args.webkit else find_chrome()
    if not args.webkit and chrome is None:
        print("SKIP: Chrome not found. Set WEARABLE_CHROME_PATH to a Chrome executable or add chrome to PATH.")
        raise SystemExit(0)
    args.dest.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="wearable-layout-") as directory:
        run(Path(directory),args.dest,args.webkit,chrome=chrome,backlog_only=args.backlog_baseline)
