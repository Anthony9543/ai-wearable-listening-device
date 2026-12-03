"""Run the bench intake with request logging under the firewall-allowed Python."""
import argparse
from pathlib import Path
import site
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "outputs"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--site-packages", type=Path, default=root / "work/.venv/Lib/site-packages")
    parser.add_argument("--data-dir", type=Path, default=root / "work/wearable-data")
    parser.add_argument("--private-dir", type=Path, default=root / "work/wearable-private")
    # TODO: Remove alongside the intake CLI compatibility flag (target 2027-01-15).
    parser.add_argument("--allow-legacy-signed-upload", action="store_true")
    args = parser.parse_args()
    site.addsitedir(str(args.site_packages.resolve()))
    from intake import create_app, load_keys
    from uvicorn import run

    private = args.private_dir
    app = create_app(args.data_dir, load_keys(private / "hmac-keys.json"),
                     allow_legacy_signed_upload=args.allow_legacy_signed_upload)
    run(app, host=args.host, port=args.port, proxy_headers=False, access_log=True,
        ssl_certfile=str(private / "server-cert.pem"), ssl_keyfile=str(private / "server-key.pem"))


if __name__ == "__main__":
    main()
