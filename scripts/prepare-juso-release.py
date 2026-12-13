"""Prepare immutable public road-address release assets from official archives.

Developer-side only; the desktop program does not request a source folder.
No network, secrets, or release publication in this preparation step.
Source: https://business.juso.go.kr/jst/jstAddressDownload?menu=1
collect-juso-public.py supplies public archives, normalizing daily generation
filenames and the official No Data marker before calling this module.
The supplying process must establish the actual full cutoff date and provenance.
A correction must be resolved upstream in official application order, never
silently treated as a normal daily file. Do not pass unresolved corrections.
"""
import argparse
import datetime as dt
import hashlib
import json
import pathlib
import re
import shutil
import tempfile
import zipfile

FULL = re.compile(r"(jibun_)?rnaddrkor_([a-z0-9_-]+)\.txt")
DAILY = re.compile(r"alterd\.jusukr\.(\d{8})\.th_sgco_rnadr_(mst|lnbr)\.txt")
MAX_FULL = 2_000_000_000
MAX_DAILY = 128 * 1024 * 1024


def day(value):
    if not re.fullmatch(r"\d{8}", value):
        raise ValueError("Expected official YYYYMMDD cutoff date")
    return dt.datetime.strptime(value, "%Y%m%d").date()


def inspect_archive(path, kind, cutoff):
    pairs = {}
    total = 0
    limit = 8_000_000_000 if kind == "full" else 256 * 1024 * 1024
    with zipfile.ZipFile(path) as archive:
        seen = set()
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            name = re.split(r"[/\\]", entry.filename)[-1].lower()
            match = (FULL if kind == "full" else DAILY).fullmatch(name)
            if not match:
                continue
            if name in seen:
                raise ValueError("Duplicate official TXT entry")
            seen.add(name)
            total += entry.file_size
            if total > limit:
                raise ValueError("Official ZIP exceeds client extraction limit")
            if kind == "full":
                region, side = match[2], "lot" if match[1] else "road"
                if region == "mod":
                    raise ValueError("Monthly change file is not a full snapshot")
            else:
                region, side = match[1], "road" if match[2] == "mst" else "lot"
                if region != cutoff:
                    raise ValueError("Daily TXT date differs from official cutoff")
            if kind == "full" and side == "road" and entry.file_size == 0:
                raise ValueError("Empty full road-address file")
            pairs.setdefault(region, set()).add(side)
            # Reading only the selected official entries checks CRC without
            # extracting arbitrary paths or publishing unrelated files.
            with archive.open(entry) as stream:
                while stream.read(1024 * 1024):
                    pass
    if any(sides != {"road", "lot"} for sides in pairs.values()):
        raise ValueError("Missing paired road-address/related-lot TXT")
    if kind == "full" and len(pairs) < 16:
        raise ValueError("Full national snapshot incomplete")
    if kind == "daily" and set(pairs) != {cutoff}:
        raise ValueError("Expected one complete official daily pair")


def package(source, cutoff, kind, out):
    size = source.stat().st_size
    if not 0 < size <= (MAX_FULL if kind == "full" else MAX_DAILY):
        raise ValueError("Archive exceeds client download limit")
    inspect_archive(source, kind, cutoff)
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    hash_text = digest.hexdigest()
    name = f"{kind}-{cutoff}-{hash_text}.zip"
    # Repack selected TXT only, without altering their official bytes, would
    # change the asset digest. Preserve the original public product archive.
    # Refuse unrelated content before an archive is made available for upload.
    with zipfile.ZipFile(source) as archive:
        for entry in archive.infolist():
            if entry.is_dir():
                continue
            basename = re.split(r"[/\\]", entry.filename)[-1].lower()
            if not (FULL if kind == "full" else DAILY).fullmatch(basename):
                raise ValueError("Archive contains material outside the public Korean address product")
    shutil.copyfile(source, out / name)
    return {"date": cutoff, "name": name, "sha256": hash_text, "size": size}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", type=pathlib.Path, required=True)
    parser.add_argument("--full-date", required=True, help="official snapshot cutoff, not download date")
    parser.add_argument("--daily", action="append", default=[], metavar="YYYYMMDD=ZIP")
    parser.add_argument("--out", type=pathlib.Path, required=True, help="new staging directory")
    args = parser.parse_args()
    previous = day(args.full_date)
    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=9)).date()
    if previous > today or len(args.daily) > 400:
        raise ValueError("Invalid snapshot interval")
    if args.out.exists():
        raise ValueError("Use a new staging directory")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.out.parent) as tmp:
        stage = pathlib.Path(tmp) / "release"
        stage.mkdir()
        full = package(args.full, args.full_date, "full", stage)
        daily = []
        for spec in sorted(args.daily):
            cutoff, separator, path = spec.partition("=")
            if not separator or not path:
                raise ValueError("Invalid daily archive argument")
            current = day(cutoff)
            if current != previous + dt.timedelta(days=1) or current > today:
                raise ValueError("Missing, duplicate or future official daily archive")
            daily.append(package(pathlib.Path(path), cutoff, "daily", stage))
            previous = current
        manifest = {"schemaVersion": 1, "source": "MOIS-JUSO-RNADDRKOR", "full": full, "daily": daily}
        (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        stage.rename(args.out)
    print(f"Prepared {1 + len(daily)} address asset(s); through {previous:%Y%m%d}. Not uploaded.")


if __name__ == "__main__":
    main()
