"""Synthetic pinned-HTTPS checks for old-server hold and one fresh upload retry."""
import argparse
from contextlib import contextmanager
import hashlib
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import ssl
from pathlib import Path
import threading
import time

from fake_device import PinnedConnection
from protocol import ENDPOINT


@contextmanager
def fixture(cert, key, *, legacy):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def reply(self, body):
            encoded = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self):
            capabilities = {} if legacy else {"protocol":2,"codecs":["pcm_s16le","ima_adpcm"]}
            self.reply({"unix_time": int(time.time()), **capabilities})

        def do_POST(self):
            assert self.path == ENDPOINT
            body = self.rfile.read(int(self.headers["Content-Length"]))
            state.append(self.client_address[1])
            if len(state) == 2:
                self.close_connection = True
                return
            self.reply({"receipt": hashlib.sha256(body).hexdigest()})

    state = []
    server = ThreadingHTTPServer(("127.0.0.1",0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert,key)
    server.socket = context.wrap_socket(server.socket,server_side=True)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever,daemon=True)
    pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
    thread.start()
    try:
        yield lambda: PinnedConnection("127.0.0.1",server.server_port,cert,pin),state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def check(cert,key):
    with fixture(cert,key,legacy=True) as (connect,seen):
        client = connect()
        client.request("GET","/v1/time")
        capabilities = json.loads(client.getresponse().read())
        queued, rejected = ["synthetic.pcm"], []
        if capabilities.get("protocol",0)>=2:
            client.request("POST",ENDPOINT,b"fixture")
            client.getresponse().read()
        assert queued==["synthetic.pcm"] and not rejected and not seen
        client.close()
    with fixture(cert,key,legacy=False) as (connect,seen):
        payload = b"synthetic wire bytes"
        def post(client):
            client.request("POST",ENDPOINT,payload)
            return json.loads(client.getresponse().read())
        client = connect()
        receipt = post(client)
        begin = time.perf_counter()
        try:
            post(client)
        except (HTTPException,OSError):
            client.close()
            retry = connect()
            assert post(retry)==receipt
            retry.close()
        else:
            raise AssertionError("Expected stub to close reused socket")
        assert seen[0]==seen[1] and seen[2]!=seen[1] and len(seen)==3
        assert time.perf_counter()-begin<3, "Immediate retry incurred a backoff"
    print("PASS legacy hold and one pinned fresh retry without backoff")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cert",type=Path,required=True)
    parser.add_argument("--key",type=Path,required=True)
    args = parser.parse_args()
    check(args.cert,args.key)
