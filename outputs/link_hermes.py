"""Install the loopback Wearable link in the local Hermes chief dashboard."""
import argparse
from pathlib import Path

DEFAULT = Path(r"D:\AI Ecosystem\Hermes\plugins\personal-workbench\dashboard\dist")
START = "    return h('div',null,\n"
FOLLOWING = "      h('p',{className:'wb-muted'},'One record across chat and dashboard."
OLD = START + FOLLOWING
NEW = START + """      !approvalsOnly&&h('p',null,h('a',{className:'wb-pill',href:'http://127.0.0.1:8766/',target:'_blank',rel:'noopener noreferrer'},'Wearable dashboard ↗')),
""" + FOLLOWING


def install(path):
    raw = path.read_bytes()
    source = raw.decode("utf-8")
    newline = "\r\n" if "\r\n" in source else "\n"
    source = source.replace("\r\n", "\n")
    if NEW in source:
        return
    if source.count(OLD) != 1:
        raise SystemExit("Chief dashboard layout changed. Review the link patch before applying it.")
    temporary = path.with_suffix(".js.wearable-tmp")
    temporary.write_bytes(source.replace(OLD, NEW).replace("\n", newline).encode("utf-8"))
    temporary.replace(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=DEFAULT)
    dist = parser.parse_args().dist
    for asset in ("index.js", "chief.js"):
        install(dist / asset)

