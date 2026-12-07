"""Render disposable dashboard fixtures at phone, tablet and desktop widths."""
import argparse
from datetime import datetime, timezone
import json
import os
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


def run(root,dest,webkit=False,chrome=None):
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
            browser.close()
    finally:
        server.should_exit=True
        thread.join(10)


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
            stem = dest/f"workspace-{width}-{theme}"
            page.screenshot(path=str(stem)+"-home.png",full_page=width>700,animations="disabled")
            page.get_by_role("button",name="Approve").first.click()
            page.get_by_text("Saved locally.",exact=True).wait_for()
            page.get_by_role("button",name="Dismiss").first.click()
            page.get_by_text("Dismissed.",exact=True).wait_for()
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
                assert page.get_by_role("button",name="Delete last 10 min").is_visible()
                form = page.locator("#display-name-form")
                form.get_by_label("Device display name").fill("Studio wearable")
                form.get_by_role("button",name="Save").click()
                page.locator("#device-pill").get_by_text("Studio wearable").wait_for()
            page.close()
            print("PASS workspace",width,theme,flush=True)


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
    args=parser.parse_args()
    chrome = None if args.webkit else find_chrome()
    if not args.webkit and chrome is None:
        print("SKIP: Chrome not found. Set WEARABLE_CHROME_PATH to a Chrome executable or add chrome to PATH.")
        raise SystemExit(0)
    args.dest.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="wearable-layout-") as directory:
        run(Path(directory),args.dest,args.webkit,chrome=chrome)
