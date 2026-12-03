"""Plan, back up, apply or revert local Workbench edits. A rebuild replaces dist."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile

MARKER = "# Wearable Phase 1c notification bridge"
HANDLER = """
# Wearable Phase 1c notification bridge
@router.get('/wearable-alerts')
async def wearable_alerts(request: Request):
    from urllib.request import ProxyHandler, build_opener
    if request.headers.get('host') not in ('127.0.0.1:9123', 'localhost:9123'):
        raise HTTPException(403, 'Wearable alerts are PC-local.')
    if request.client is None or request.client.host not in ('127.0.0.1', '::1'):
        raise HTTPException(403, 'Wearable alerts are PC-local.')

    def read_local():
        try:
            with build_opener(ProxyHandler({})).open('http://127.0.0.1:8766/api/health-alerts', timeout=2) as reply:
                return json.loads(reply.read(20000)).get('alerts', [])
        except (OSError, ValueError):
            return []
    return {'alerts': await asyncio.to_thread(read_local)}
"""

def transformed(original, transform):
    text = original.decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    text = text.replace("\r\n", "\n")
    return transform(text).replace("\n",newline).encode()


def anchor(text, value):
    if text.count(value) != 1:
        raise SystemExit("Patch anchor absent or ambiguous: " + value)


def chief(text):
    if "wearable-alerts" not in text:
        statement = "    const load=()=>api('/chief')"
        anchor(text,statement)
        addon = """    const [wearableAlerts,setWearableAlerts]=R.useState([]);
    R.useEffect(()=>{
      if(!['127.0.0.1','localhost'].includes(location.hostname))return;
      const poll=()=>api('/wearable-alerts').then(x=>setWearableAlerts(x.alerts||[])).catch(()=>{});
      poll();const timer=setInterval(poll,60000);return()=>clearInterval(timer);
    },[]);
"""
        text = text.replace(statement, addon+statement)
        link = "      !approvalsOnly&&h('p',null,h('a',{className:'wb-pill',href:'http://127.0.0.1:8766/'"
        if text.count(link)!=1:
            raise SystemExit("Install the Wearable link before applying the review patch")
        alerts = """      !approvalsOnly&&wearableAlerts.length>0&&h('aside',{role:'status',className:'wb-card'},
        h('h2',null,'Wearable health'),...wearableAlerts.map(a=>h('p',{key:a.device+':'+a.code},a.device+' · '+(({NO_SYNC_24H:'No sync in 24 hours',SD_NEARLY_FULL:'SD nearly full',LOW_BATTERY:'Battery low'})[a.code]||a.code)))),
"""
        text = text.replace(link,alerts+link)
    original = "const [tab, setTab] = R.useState('Status'),"
    replacement = "const [tab, setTab] = R.useState(new URLSearchParams(location.search).get('wearable')==='approvals'?'Approvals':'Status'),"
    if "X-Wearable-Hermes" not in text:
        old = "then(x=>{setData(x);setError('');})"
        if text.count(old)!=1:
            raise SystemExit("Chief approval loader anchor absent or ambiguous")
        new = """then(x=>{setData(x);setError('');
      if(['127.0.0.1','localhost'].includes(location.hostname)){
        const items=(x.approvals||[]).filter(a=>['pending','held'].includes(a.state)).slice(0,20)
          .map(a=>({id:String(a.id).slice(0,80),title:String(a.title||a.id).slice(0,250),state:a.state}));
        fetch('http://127.0.0.1:8766/api/hermes/pending',{method:'POST',headers:{'Content-Type':'application/json','X-Wearable-Hermes':'1'},body:JSON.stringify({items}),credentials:'omit'}).catch(()=>{});
      }})"""
        text = text.replace(old,new)
    if "window.__HERMES_PLUGINS__.register" in text and replacement not in text:
        if text.count(original)!=1:
            raise SystemExit("Workbench tab anchor absent or ambiguous")
    if any(text.count(marker)!=1 for marker in ("const [wearableAlerts,setWearableAlerts]", "X-Wearable-Hermes")):
        raise SystemExit("Workbench review patch is incomplete or duplicated")
    return text.replace(original,replacement)


def backend(text):
    if MARKER in text:
        anchor(text,MARKER)
        if HANDLER.strip() not in text:
            raise SystemExit("Existing backend review patch differs from the known source")
        return text
    anchor(text, "router = APIRouter(dependencies=[Depends(profile_guard)])")
    return text+"\n"+HANDLER


def checksum(raw):
    return hashlib.sha256(raw).hexdigest()


def replace(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as file:
        file.write(content)
        name=file.name
    try:
        os.replace(name,path)
    finally:
        Path(name).unlink(missing_ok=True)


def install(root, dry_run=False, revert=False):
    transforms = {"plugin_api.py":backend,"dist/index.js":chief,"dist/chief.js":chief}
    paths = {name:root/name for name in transforms}
    for path in paths.values():
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
            raise SystemExit("Unexpected patch target: "+str(path))
    original = {name:path.read_bytes() for name,path in paths.items()}
    backup = root / ".wearable-review-backup"
    manifest_path = backup / "manifest.json"
    if backup.exists() and (backup.is_symlink() or not backup.resolve().is_relative_to(root)):
        raise SystemExit("Unexpected backup directory")
    if revert:
        if not manifest_path.is_file():
            raise SystemExit("No verified pre-patch backup. No files changed.")
        manifest = json.loads(manifest_path.read_text())
        desired = {name:(backup/name).read_bytes() for name in paths}
        for name in paths:
            if checksum(desired[name]) != manifest[name]["original"]:
                raise SystemExit("Backup verification failed: "+name)
            if checksum(original[name]) not in manifest[name].values():
                raise SystemExit("Target changed after patch. Refusing to replace "+name)
    else:
        desired = {name:transformed(raw,transforms[name]) for name,raw in original.items()}
        compile(desired["plugin_api.py"],str(paths["plugin_api.py"]),"exec")
        if all(original[name]==desired[name] for name in paths):
            print("Already patched. "+("Verified backup files are present." if manifest_path.is_file() else
                                      "No pre-patch backup exists for this older install."))
            return
        if any(original[name]==desired[name] for name in paths):
            raise SystemExit("Targets are partially patched. Resolve the mixed version before applying.")
        if backup.exists():
            if not manifest_path.is_file():
                raise SystemExit("Incomplete prior backup. Review it first.")
            manifest = json.loads(manifest_path.read_text())
            for name in paths:
                if checksum(original[name]) != manifest[name]["original"] or checksum(desired[name]) != manifest[name]["patched"]:
                    raise SystemExit("Backup belongs to a different source version: "+name)
                if checksum((backup/name).read_bytes()) != manifest[name]["original"]:
                    raise SystemExit("Existing backup is invalid: "+name)
    for name in paths:
        print(("Would " if dry_run else "")+("restore " if revert else "patch ")+str(paths[name]))
    if dry_run:
        return
    if not revert and not backup.exists():
        backup.mkdir()
        manifest = {}
        for name,raw in original.items():
            destination = backup / name
            destination.parent.mkdir(parents=True,exist_ok=True)
            destination.write_bytes(raw)
            manifest[name]={"original":checksum(raw),"patched":checksum(desired[name])}
        manifest_path.write_text(json.dumps(manifest,indent=2),encoding="utf-8")
    applied = []
    try:
        for name,path in paths.items():
            if path.read_bytes() != original[name]:
                raise RuntimeError("Target changed during operation: "+name)
            if original[name] != desired[name]:
                replace(path,desired[name])
                applied.append(name)
    except Exception:
        for name in reversed(applied):
            if paths[name].read_bytes() == desired[name]:
                replace(paths[name],original[name])
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,required=True,help="Explicit Workbench dashboard folder")
    parser.add_argument("--dry-run",action="store_true",help="Validate every target without writing")
    parser.add_argument("--revert",action="store_true",help="Restore the original files from the verified backup")
    args = parser.parse_args()
    install(args.root.resolve(),args.dry_run,args.revert)

