"""Paced synthetic 10-minute speech recording and one-thread preview resource measurement."""
import argparse
from contextlib import closing
import ctypes as ct
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

from fastapi.testclient import TestClient
from dashboard import create_app
from fake_device import Device, PinnedConnection, TEST_KEY, changed, expect, free_port, segment, wait_ready
from ima_adpcm import BLOCK, audioop
from protocol import ENDPOINT, sha256, control_signature
from device_control import STATUS
from phase1b_test import status
from speech_drain_smoke import serve_fixture, stop_fixture_process
from speech_filter import analyze
from worker import load_model, lower_worker_priority


def resident():
    fields = [("cb", ct.c_uint32), ("faults", ct.c_uint32)]
    fields += [(name, ct.c_size_t) for name in ("peak","working","pagedPeak","paged","nonpagedPeak","nonpaged","page","pagePeak")]
    class Counters(ct.Structure):
        _fields_ = fields
    stats = Counters(ct.sizeof(Counters))
    kernel = ct.windll.kernel32
    kernel.GetCurrentProcess.restype = ct.c_void_p
    f = ct.windll.psapi.GetProcessMemoryInfo
    f.argtypes = (ct.c_void_p, ct.POINTER(Counters), ct.c_uint32)
    assert f(kernel.GetCurrentProcess(),ct.byref(stats),stats.cb)
    return stats.working


def encode(data):
    output = bytearray()
    index = 0
    for offset in range(0,len(data),640):
        fragment = data[offset:offset+640]
        predictor = int.from_bytes(fragment[:2],"little",signed=True)
        output += BLOCK.pack(predictor,index,0,len(fragment)//2)
        padding = b"\0\0" if len(fragment)%4==0 else b""
        payload, (_,index) = audioop.lin2adpcm(fragment[2:]+padding,2,(predictor,index))
        if padding: payload = payload[:-1]+bytes([payload[-1]&240])
        output += payload
    return bytes(output)


def run(root,cert,key,model_path,pcm):
    lower_worker_priority()
    baseline = resident()
    preview = load_model(model_path,1,"cpu")
    loaded = resident()
    start = time.monotonic()
    results = analyze(preview,pcm,50)
    duration = time.monotonic()-start
    assert results[5]=="speech" and results[6]!="[]"
    print(f"model bytes={(model_path/'model.bin').stat().st_size}; resident increase={(loaded-baseline)/2**20:.1f} MiB; "
          f"warm working set={(resident()-baseline)/2**20:.1f} MiB; 60 s speech={duration:.2f} s, RTF={duration/60:.3f}",flush=True)
    del preview
    encoded = encode(pcm)
    pin = hashlib.sha256(__import__("ssl").PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
    port = free_port()
    device = Device(f"https://127.0.0.1:{port}",TEST_KEY,cert,pin)
    keys = root/"fixture-keys.json"
    keys.write_text(json.dumps({"fake-xiao":TEST_KEY.hex()}))
    data=root/"data"
    with serve_fixture(root,port,["--tls-cert",str(cert),"--tls-key",str(key),"--hmac","--hmac-keys",str(keys)]) as intake:
        wait_ready(device,intake)
        with (root/"worker.log").open("w") as log:
            process = subprocess.Popen([sys.executable,"-B",str(Path(__file__).with_name("worker.py")),
                "--data-dir",str(data),"--model-dir",str(model_path),"--settle-seconds","0"],
                stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
            socket = PinnedConnection("127.0.0.1",port,cert,pin)
            try:
                def report():
                    raw=json.dumps(status(0,device_id="fake-xiao",uploading=True,queue_count=20)).encode()
                    expect(device.request("POST",STATUS,raw,{"Content-Type":"application/json",
                        "X-Wearable-Signature":control_signature(TEST_KEY,STATUS,raw)}),200)
                report()
                for seq in range(10):
                    _,meta = segment("mic-synthetic-preview",seq,speech=encoded)
                    meta = changed(meta,codec="ima_adpcm",sha256=sha256(encoded),segment_seconds=60,
                                   recording_end_seq=9,speech_score=70)
                    body,headers = device.multipart(encoded,meta)
                    socket.putrequest("POST",ENDPOINT)
                    for name,value in {**headers,"Content-Length":len(body)}.items(): socket.putheader(name,str(value))
                    socket.endheaders()
                    started=time.monotonic()
                    for offset in range(0,len(body),10240):
                        socket.send(body[offset:offset+10240])
                        time.sleep(max(0,started+min(offset+10240,len(body))/102400-time.monotonic()))
                    response=socket.getresponse()
                    expect((response.status,json.loads(response.read())),200)
                sealed=time.monotonic()
                report()
                with TestClient(create_app(data),base_url="http://127.0.0.1:8766") as dashboard:
                    last_report=sealed
                    while time.monotonic()-sealed<180:
                        if time.monotonic()-last_report>45:
                            report()
                            last_report=time.monotonic()
                        row=dashboard.get("/api/overview").json()["recordings"][0]
                        if row["state"]=="speech-preview" and row["speech"]=="words":
                            print(f"visible preview {time.monotonic()-sealed:.2f} s after final receipt at 100 KiB/s",flush=True)
                            break
                        time.sleep(.1)
                    else: raise AssertionError("Preview never appeared")
            finally:
                socket.close()
                stop_fixture_process(process)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    for name in ("certificate","key","model","pcm"):
        p.add_argument("--"+name,type=Path,required=True)
    args=p.parse_args()
    phrase=args.pcm.read_bytes()
    length=16000*2*60
    pcm=(phrase*((length+len(phrase)-1)//len(phrase)))[:length]
    with tempfile.TemporaryDirectory(prefix="wearable-preview-bench-") as folder:
        run(Path(folder),args.certificate,args.key,args.model,pcm)
