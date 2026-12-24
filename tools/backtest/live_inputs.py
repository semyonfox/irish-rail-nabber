import argparse
import zipfile
from datetime import date
from pathlib import Path

from bus_agreement import compare
from bus_history import rebuild
from bus_schedule import extract

VERSIONS = {
    1112: (94, 95), 1113: (95, 96), 1116: (98, 99), 1117: (99, 100),
    1118: (100, 101), 1119: (101, 102), 1120: (102, 103),
    1207: (120, 121), 1208: (121, 122), 1209: (122, 123), 1210: (123, 125),
    1211: (125, 126), 1214: (128, 129), 1215: (129, 130), 1216: (130, 131),
    1217: (131,), 1218: (131, 132),
}
TRAIN = list(VERSIONS)[:7]
DEVELOP = list(VERSIONS)[7:12]
TEST = list(VERSIONS)[12:]


def day(code):
    return date(2026, code // 100, code % 100)


def prepare(version):
    target = Path("cache") / str(version)
    if (target / "verified").exists():
        return
    with zipfile.ZipFile(f"../gtfs/{version}.zip") as z:
        bad = z.testzip()
        if bad:
            raise ValueError(f"{version} failed CRC for {bad}")
    dates = [day(k) for k, versions in VERSIONS.items() if version in versions]
    extract(Path("."), str(version), dates)
    (target / "verified").touch()


def labels(code):
    folder = Path("results") / str(day(code))
    if (folder / "complete").exists():
        return
    for v in VERSIONS[code]:
        prepare(v)
    rebuild(day(code))
    compare(day(code))
    (folder / "complete").touch()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("keys", nargs="+", type=int)
    args = parser.parse_args()
    for key in args.keys:
        if key in VERSIONS:
            labels(key)
        else:
            prepare(key)
