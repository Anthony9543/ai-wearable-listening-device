"""Wait for Wearable's Windows listeners and review lock to be released."""
import argparse
import msvcrt
from pathlib import Path
import socket
import time


def address_busy(host, port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return True
    return False


def lock_busy(path):
    try:
        with path.open("r+b") as probe:
            msvcrt.locking(probe.fileno(), msvcrt.LK_NBLCK, 1)
            msvcrt.locking(probe.fileno(), msvcrt.LK_UNLCK, 1)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--intake-host", required=True)
    parser.add_argument("--intake-port", type=int, default=8765)
    parser.add_argument("--dashboard-port", type=int, default=8766)
    parser.add_argument("--timeout", type=float, default=30)
    args = parser.parse_args()
    if not 0 < args.timeout <= 300:
        parser.error("--timeout must be greater than 0 and no more than 300 seconds")
    lock = args.data_dir / "after-dock.lock"
    addresses = (("127.0.0.1", args.dashboard_port), (args.intake_host, args.intake_port))
    deadline = time.monotonic() + args.timeout
    while True:
        busy = [f"{host}:{port}" for host, port in addresses if address_busy(host, port)]
        if lock_busy(lock):
            busy.append(lock.name)
        if not busy:
            print("Wearable startup resources released")
            return
        if time.monotonic() >= deadline:
            raise SystemExit("Shutdown timed out; leave replacement tasks stopped. Still unavailable: " + ", ".join(busy))
        time.sleep(0.25)


if __name__ == "__main__":
    main()
