"""Copy the existing public address release from an authenticated workstation."""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.request

SOURCE = os.environ["LEGACY_PUBLIC_REPO"]
TARGET = os.environ["GITHUB_REPOSITORY"]
if SOURCE == TARGET or not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", SOURCE):
    raise ValueError("Expected a separate public GitHub repository")
TAG = "address-data-v1"
ASSET = re.compile(r"(full|daily)-([0-9]{8})-([0-9a-f]{64})\.zip")


def gh(*args, capture=False):
    return subprocess.run(["gh", *args], check=True, text=True,
                          stdout=subprocess.PIPE if capture else None).stdout


def release(repo, allow_missing=False):
    pages = json.loads(gh("api", "--paginate", "--slurp",
                          f"repos/{repo}/releases?per_page=100", capture=True))
    matching = [item for page in pages for item in page if item["tag_name"] == TAG]
    if not matching and allow_missing:
        return None
    if len(matching) != 1:
        raise ValueError(f"Expected one {TAG} release in {repo}")
    return json.loads(gh("api", f'repos/{repo}/releases/{matching[0]["id"]}', capture=True))


def public_release():
    url = f"https://api.github.com/repos/{SOURCE}/releases/tags/{TAG}"
    with urllib.request.urlopen(url, timeout=45) as response:
        result = json.load(response)
    if result["draft"]:
        raise ValueError("Source release must be public")
    return result


def download_public(folder, expected):
    for name, (size, digest) in expected.items():
        url = f"https://github.com/{SOURCE}/releases/download/{TAG}/{name}"
        with urllib.request.urlopen(url, timeout=90) as response, (folder / name).open("wb") as out:
            remaining = size
            h = hashlib.sha256()
            while chunk := response.read(min(1024 * 1024, remaining + 1)):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError(f"Source asset exceeded declared length: {name}")
                h.update(chunk)
                out.write(chunk)
            if remaining or h.hexdigest() != digest:
                raise ValueError(f"Source asset checksum mismatch: {name}")


def assets(meta):
    result = {}
    for item in meta["assets"]:
        name, size, digest = item["name"], item["size"], item["digest"]
        match = ASSET.fullmatch(name)
        if not (match or name in {"manifest.json", "source-receipt.json"}):
            raise ValueError(f"Unexpected release asset: {name}")
        if (name in result or not 0 < size <= 2_000_000_000
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest or "")
                or (match and digest[7:] != match[3])):
            raise ValueError(f"Invalid release asset metadata: {name}")
        result[name] = (size, digest[7:])
    return result


def bytes_check(folder, expected):
    if {p.name for p in folder.iterdir()} != expected.keys():
        raise ValueError("Downloaded file inventory differs from source")
    for name, (size, digest) in expected.items():
        p = folder / name
        with p.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if (p.stat().st_size, actual) != (size, digest):
            raise ValueError(f"Downloaded content mismatch: {name}")


def verify_chain(folder, expected):
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    receipt = json.loads((folder / "source-receipt.json").read_text(encoding="utf-8"))
    if (manifest["schemaVersion"], manifest["source"]) != (1, "MOIS-JUSO-RNADDRKOR"):
        raise ValueError("Unexpected manifest schema or source")
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
    if receipt["manifestSha256"] != hashlib.sha256(encoded).hexdigest():
        raise ValueError("Source receipt does not match the manifest")
    previous = None
    for entry in [manifest["full"], *manifest["daily"]]:
        kind = "full" if previous is None else "daily"
        date = dt.datetime.strptime(entry["date"], "%Y%m%d").date()
        if previous is not None and date != previous + dt.timedelta(days=1):
            raise ValueError("Missing or duplicated date in active chain")
        if (entry["name"] != f'{kind}-{entry["date"]}-{entry["sha256"]}.zip'
                or expected[entry["name"]] != (entry["size"], entry["sha256"])):
            raise ValueError("Manifest entry differs from release inventory")
        previous = date
    return previous


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--copy", action="store_true", help="copy to a destination draft after verification")
    parser.add_argument("--publish", action="store_true", help="publish after verifying the destination draft")
    args = parser.parse_args()
    if args.publish and not args.copy:
        parser.error("--publish requires --copy")

    source = public_release()
    if source["draft"]:
        raise ValueError("Source release must be published")
    if gh("repo", "view", TARGET, "--json", "visibility", "--jq", ".visibility",
          capture=True).strip() != "PUBLIC":
        raise ValueError("Target must be the dedicated public data repository")
    expected = assets(source)
    if not {"manifest.json", "source-receipt.json"} <= expected.keys():
        raise ValueError("Missing source manifests")
    with tempfile.TemporaryDirectory(prefix="asterism-address-release-") as tmp:
        old = Path(tmp) / "source"
        old.mkdir()
        download_public(old, expected)
        bytes_check(old, expected)
        through = verify_chain(old, expected)
        if assets(public_release()) != expected:
            raise ValueError("Source release changed during download; retry against the new inventory")
        print(f"Verified {len(expected)} source assets, active chain through {through}.")
        if not args.copy:
            return

        target = release(TARGET, allow_missing=True)
        if target is None:
            gh("release", "create", TAG, "--repo", TARGET, "--target", "main",
               "--draft", "--title", source["name"],
               "--notes", "Official Korean road-address data. See source-receipt.json for provenance.")
            target = release(TARGET)
        current = assets(target)
        if any(expected.get(k) != v for k, v in current.items()):
            raise ValueError("Target contains unexpected or different assets; no files overwritten")
        if current != expected and not target["draft"]:
            raise ValueError("Refusing to modify an incomplete published target")
        names = sorted(expected.keys() - current.keys(), key=lambda n: (n == "manifest.json", n))
        if names:
            gh("release", "upload", TAG, "--repo", TARGET, *(str(old / n) for n in names))
        if assets(release(TARGET)) != expected:
            raise ValueError("Target release metadata differs after copying")
        new = Path(tmp) / "target"
        new.mkdir()
        gh("release", "download", TAG, "--repo", TARGET, "--pattern", "*", "--dir", str(new))
        bytes_check(new, expected)
        verify_chain(new, expected)
        print("All destination assets downloaded again and matched.")
        if args.publish:
            if target["draft"]:
                gh("release", "edit", TAG, "--repo", TARGET, "--draft=false", "--latest=false")
            url = f"https://github.com/{TARGET}/releases/download/{TAG}/manifest.json"
            with urllib.request.urlopen(url, timeout=30) as response:
                payload = response.read(expected["manifest.json"][0] + 1)
            if hashlib.sha256(payload).hexdigest() != expected["manifest.json"][1]:
                raise ValueError("Unauthenticated manifest verification failed")
            print("Published target manifest verified without a GitHub token.")


if __name__ == "__main__":
    main()
