"""Run the bench intake with request logging under the firewall-allowed Python."""
from pathlib import Path
import site
import sys

root = Path(__file__).resolve().parents[1]
site.addsitedir(str(root / "work/.venv/Lib/site-packages"))
sys.path.insert(0, str(root / "outputs"))

from intake import create_app, load_keys
from uvicorn import run

if __name__ == "__main__":
    private = root / "work/wearable-private"
    app = create_app(root / "work/wearable-data", load_keys(private / "hmac-keys.json"))
    run(app, host="192.168.50.215", port=8765, proxy_headers=False, access_log=True,
        ssl_certfile=str(private / "server-cert.pem"), ssl_keyfile=str(private / "server-key.pem"))
