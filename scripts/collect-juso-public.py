"""Collect the public Korean road-address product and reuse release packaging.

The public mode needs no ADSClient, key, cookies or desktop changes. Dates in the public listing are
effective dates; daily TXT names carry the following day's generation date.
"""
import argparse
import calendar
import datetime as dt
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import urllib.parse
import urllib.request
import zipfile

BASE = "https://business.juso.go.kr"
TAG = "address-data-v1"
spec = importlib.util.spec_from_file_location("prepare_juso", Path(__file__).with_name("prepare-juso-release.py"))
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


def listing(year, month):
    body = json.dumps(dict(rtlDtaDtlSn="1", year=str(year), month=f"{month:02d}", expand="Y")).encode()
    request = urllib.request.Request(BASE + "/api/jst/selectAttrbDBDwldList", data=body,
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("Official listing exceeds limit")
    result = json.loads(raw)
    if result.get("status") != 200:
        raise ValueError("Official listing failed")
    result = result["results"]
    products = {(r["RTL_DTA_CRT_CRTR_ENG_NM"], r["APLY_DTA_SE_CD"]) for r in result["possibleDataList"]}
    if not {("ALLRNADR_KOR", "11"), ("JUSUKRDAY", "22")} <= products:
        raise ValueError("Official product contract changed")
    return result


def download(row, daily, folder):
    effective = row["crtrYmd" if daily else "crtrYm"]
    params = dict(regYmd=effective[:4], reqType="JUSUKRDAY" if daily else "ALLRNADR_KOR",
                  stdde=effective, fileName=row["fileNm"], realFileName=row["tmprFileNm"],
                  intFileNo=row.get("fileSn") or "0", intNum=row.get("atflNo") or "0")
    if not daily:
        if row["ctpvClsfCd"] != "00" or row["fileTypeNm"] != "ALLRNADR_KOR":
            raise ValueError("Expected national Korean full product")
        params["ctprvnCd"] = "00"
    target = folder / (effective + "-source.zip")
    limit = prepare.MAX_DAILY if daily else prepare.MAX_FULL
    digest = hashlib.sha256()
    size = 0
    url = BASE + "/api/jst/download?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=300) as response, target.open("xb") as out:
        for block in iter(lambda: response.read(1024 * 1024), b""):
            size += len(block)
            if size > limit:
                raise ValueError("Official archive exceeds limit")
            digest.update(block)
            out.write(block)
    if not size or not zipfile.is_zipfile(target):
        raise ValueError("Official response is not a ZIP")
    return target, {"effective": effective, "request": params, "sha256": digest.hexdigest(), "size": size}


def normalize_daily(source, row, folder):
    effective = row["crtrYmd"]
    generated = (prepare.day(effective) + dt.timedelta(days=1)).strftime("%Y%m%d")
    expected = {f"AlterD.JUSUKR.{generated}.TH_SGCO_RNADR_{side}.TXT": width
                for side, width in (("MST", 24), ("LNBR", 14))}
    target = folder / (effective + "-client.zip")
    count = 0
    receipt = []
    with zipfile.ZipFile(source) as archive, zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as out:
        entries = archive.infolist()
        if len(entries) != 2 or {i.filename for i in entries} != set(expected):
            raise ValueError("Daily archive generation date or pair changed")
        for entry in sorted(entries, key=lambda i: i.filename):
            if entry.file_size > 128 * 1024 * 1024:
                raise ValueError("Daily TXT exceeds limit")
            data = archive.read(entry)  # CRC checked before normalization
            no_data = data.strip(b"\r\n") == b"No Data"
            if no_data:
                data = b""
            for line in data.decode("cp949").splitlines():
                fields = line.split("|")
                width = expected[entry.filename]
                if len(fields) == width + 1 and fields[-1] == "":
                    fields.pop()
                if len(fields) != width:
                    raise ValueError("Unexpected official daily field count")
                count += 1
            name = entry.filename.replace(generated, effective)
            # Stable ZIP metadata makes identical upstream inputs idempotent.
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            out.writestr(info, data)
            receipt.append({"source": entry.filename, "target": name, "noData": no_data})
    if count != int(row["dtaVl"]):
        raise ValueError("Daily row count differs from official listing")
    return target, receipt



class LinkageError(Exception):
    """Only fixed, secret-free diagnostic messages may cross this boundary."""


class NoLinkageRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise LinkageError("Official linkage redirect rejected")


def linkage_batch(key, rows, folder):
    # ADSClient 1.1 / guide pp. 9-12, 16-17. Production publication
    # is intentionally not available until correction retention is resolved.
    expected = {row["crtrYmd"]: row for row in rows}
    if not 1 <= len(rows) <= 10 or len(expected) != len(rows):
        raise LinkageError("Invalid linkage request interval")
    first, last = min(expected), max(expected)
    if (prepare.day(last) - prepare.day(first)).days + 1 != len(rows):
        raise LinkageError("Nonconsecutive linkage request")
    query = urllib.parse.urlencode(dict(app_key=key, cntc_cd="100001",
                                       date_gb="D", retry_in="Y",
                                       req_dt=first, req_dt2=last))
    request = urllib.request.Request("https://update.juso.go.kr/updateInfo.do?" + query,
                                     method="POST", data=b"")
    # Default TLS certificate verification; no ambient proxy or redirects.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoLinkageRedirect())
    accepted = {}
    waiting = False

    def number(value, limit):
        if not value or not value.isascii() or not value.isdecimal() or len(value) > 10:
            raise LinkageError("Invalid linkage numeric field")
        n = int(value)
        if n > limit:
            raise LinkageError("Linkage count or size exceeds limit")
        return n

    try:
        with opener.open(request, timeout=120) as response:
            if response.status != 200:
                raise LinkageError("Linkage HTTP status not successful")
            headers = response.headers
            code = headers.get("err_code")
            # Never log arbitrary response headers, URLs or exception text.
            known = {"P0000", "P1000", "E0001", "E0002", "E0003", "E0004",
                     "E1001", "E1002", "E1004", "E1005", "E1006", "E1007", "E1008", "E1999"}
            if headers.get("approval_yn") != "Y":
                raise LinkageError("Linkage authentication refused: " + (code if code in known else "UNKNOWN"))
            if code != "P0000":
                raise LinkageError("Linkage response not usable: " + (code if code in known else "UNKNOWN"))
            total = number(headers.get("total_count"), 99)
            normal = number(headers.get("normal_count"), 99)
            retry = number(headers.get("retry_count"), 99)
            if total != normal + retry:
                raise LinkageError("Linkage file counts disagree")
            if retry:
                # Do not consume a correction payload or pretend it is a
                # normal daily archive. No future publication is enabled here.
                raise LinkageError("CORRECTION_BLOCKED: correction ordering and retention unresolved")
            if total > len(rows):
                raise LinkageError("Unexpected number of normal files")
            seen = set()
            sequences = set()
            for _ in range(total):
                raw = response.read(100)
                if len(raw) != 100:
                    raise LinkageError("Truncated linkage file header")
                meta = raw.decode("ascii")
                sequence = number(meta[:2], 99)
                date = meta[2:10]
                name = meta[10:60].strip()
                size = number(meta[60:70], prepare.MAX_DAILY)
                result, product, correction, generated = meta[70:75], meta[75:81], meta[81:82], meta[82:90]
                if correction == "Y":
                    raise LinkageError("CORRECTION_BLOCKED: unexpected correction record")
                if (product != "100001" or correction != "N" or date not in expected
                        or date in seen or sequence in sequences):
                    raise LinkageError("Unexpected linkage record identity")
                seen.add(date)
                sequences.add(sequence)
                if result == "E1001" and size == 0:
                    waiting = True
                    continue
                if result != "P0000" or not size:
                    raise LinkageError("Linkage file unavailable or invalid: " + (result if result in known else "UNKNOWN"))
                next_day = (prepare.day(date) + dt.timedelta(days=1)).strftime("%Y%m%d")
                if generated != next_day or name.lower() != f"alterd.jusukr.{generated}.zip":
                    raise LinkageError("Linkage archive naming or generation date differs")
                target = folder / (date + "-linkage.zip")
                digest = hashlib.sha256()
                remaining = size
                with target.open("xb") as out:
                    while remaining:
                        block = response.read(min(1024 * 1024, remaining))
                        if not block:
                            raise LinkageError("Truncated linkage payload")
                        remaining -= len(block)
                        digest.update(block)
                        out.write(block)
                if not zipfile.is_zipfile(target):
                    raise LinkageError("Linkage payload is not ZIP")
                accepted[date] = (target, digest.hexdigest(), generated)
            if response.read(1):
                raise LinkageError("Unexpected trailing linkage bytes")
            if seen != set(expected):
                waiting = True
    except LinkageError:
        raise
    except Exception:
        # urllib HTTPError/URLError and parser errors may include the query.
        raise LinkageError("Linkage transport or response parsing failed") from None
    return accepted, waiting


def stage_linkage(old, names, days, today, out):
    # This path is deliberately disjoint from publish() and public fallback.
    # It can be selected for a normal scheduled run only after the operator
    # has resolved the provider's correction re-receipt/retention contract.
    import os
    key = os.environ.pop("JUSO_UPDATE_APP_KEY", "")
    if not key or key != key.strip():
        raise LinkageError("Existing linkage secret missing or malformed")
    if old is None or not assets_present(old, names):
        raise LinkageError("Linkage staging requires the existing intact publication")
    cursor = prepare.day(latest(old)) + dt.timedelta(days=1)
    rows = []
    while cursor < today and len(rows) < 400:
        row = days.get(cursor.strftime("%Y%m%d"))
        if row is None:
            break
        rows.append(row)
        cursor += dt.timedelta(days=1)
    if not rows:
        report("LINKAGE_WAITING_SOURCE", latest(old), waiting="no new listed consecutive day")
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        root = Path(tmp)
        stage = root / "release"
        stage.mkdir()
        checked = 0
        for start in range(0, len(rows), 10):
            batch = rows[start:start + 10]
            accepted, waiting = linkage_batch(key, batch, root)
            if waiting:
                report("LINKAGE_WAITING_SOURCE", latest(old), waiting="official response incomplete", downloaded=checked)
                return
            for row in batch:
                date = row["crtrYmd"]
                source, digest, generated = accepted[date]
                # Retain existing CRC, CP949, pair, exact No Data, dtaVl,
                # package size/hash checks. Additionally compare canonical
                # package bytes with the corresponding verified public ZIP;
                # matching row counts alone cannot prove source equivalence.
                normal, _ = normalize_daily(source, row, root)
                public, _ = download(row, True, root)
                public_root = root / (date + "-public")
                public_root.mkdir()
                reference, _ = normalize_daily(public, row, public_root)
                candidate = prepare.package(normal, date, "daily", stage)
                reference_asset = prepare.package(reference, date, "daily", public_root)
                if candidate["sha256"] != reference_asset["sha256"] or candidate["size"] != reference_asset["size"]:
                    raise LinkageError("Linkage and public normalized archives differ")
                print(json.dumps(dict(date=date, generated=generated, sourceSha256=digest,
                                      normalizedSha256=candidate["sha256"]), ensure_ascii=False))
                checked += 1
        # No manifest, receipt, Release write or automatic activation. A
        # later success cannot clear the unresolved correction contract.
        report("LINKAGE_STAGED_NOT_PUBLISHED", latest(old), downloaded=checked)


def gh(*args, capture=False):
    return subprocess.run(["gh", *args, "--repo", os.environ["GITHUB_REPOSITORY"]], check=True,
                          stdout=subprocess.PIPE if capture else None, text=True).stdout


def manifest_digest(manifest):
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def latest(manifest):
    return (manifest["daily"] or [manifest["full"]])[-1]["date"]


def chain_assets(manifest):
    # The published chain is a reuse authority only in its existing client format.
    if manifest["schemaVersion"] != 1 or manifest["source"] != "MOIS-JUSO-RNADDRKOR":
        raise ValueError("Unexpected published address manifest contract")
    previous = None
    if len(manifest["daily"]) > 400:
        raise ValueError("Published address chain exceeds supported interval")
    for kind, asset in [("full", manifest["full"]), *[("daily", x) for x in manifest["daily"]]]:
        date = prepare.day(asset["date"])
        digest = asset["sha256"]
        limit = prepare.MAX_FULL if kind == "full" else prepare.MAX_DAILY
        if (len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)
                or asset["name"] != f"{kind}-{asset['date']}-{digest}.zip"
                or type(asset["size"]) is not int or not 0 < asset["size"] <= limit):
            raise ValueError("Invalid published address asset metadata")
        if kind == "full" and date.day != calendar.monthrange(date.year, date.month)[1]:
            raise ValueError("Published full cutoff is not month end")
        if previous is not None and date != previous + dt.timedelta(days=1):
            raise ValueError("Published address chain is not consecutive")
        previous = date
        yield asset


def release_state():
    # Distinguish absence from access failures. Never treat HTTP/auth failure as no release.
    releases = json.loads(gh("release", "list", "--limit", "100", "--json", "tagName,isDraft", capture=True))
    release = next((r for r in releases if r["tagName"] == TAG), None)
    if release is None:
        return None, None, None, {}
    assets = json.loads(gh("release", "view", TAG, "--json", "assets", capture=True))["assets"]
    names = {a["name"]: a["size"] for a in assets}
    if release["isDraft"]:
        return release, None, None, names
    with tempfile.TemporaryDirectory() as tmp:
        gh("release", "download", TAG, "--pattern", "manifest.json", "--dir", tmp)
        old = json.loads((Path(tmp) / "manifest.json").read_text(encoding="utf-8"))
        for asset in chain_assets(old):
            if asset["name"] in names and names[asset["name"]] != asset["size"]:
                raise ValueError("Existing immutable asset size differs")
        receipt = None
        if "source-receipt.json" in names:
            gh("release", "download", TAG, "--pattern", "source-receipt.json", "--dir", tmp)
            try:
                receipt = json.loads((Path(tmp) / "source-receipt.json").read_text(encoding="utf-8"))
            except (ValueError, UnicodeError):
                # An unbound/legacy receipt is not proof for a fast exit.
                pass
    return release, old, receipt, names


def assets_present(manifest, names):
    return all(names.get(asset["name"]) == asset["size"] for asset in chain_assets(manifest))


def reusable(old, receipt, names, full_row, rows, cutoff, through):
    # The listing is only a change detector, not a content hash. Compare the
    # whole official row conservatively (including dtaVl and revision fields).
    return (old is not None and isinstance(receipt, dict)
            and receipt.get("manifestSha256") == manifest_digest(old)
            and old["full"]["date"] == cutoff and latest(old) == through
            and assets_present(old, names)
            and receipt.get("listing") == {"full": full_row, "daily": rows})


def publish(folder):
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    receipt = json.loads((folder / "source-receipt.json").read_text(encoding="utf-8"))
    # Recheck at the publication boundary, retaining the hard regression guard.
    release, old, old_receipt, names = release_state()
    assets = list(chain_assets(manifest))
    if old is not None:
        if manifest["full"]["date"] < old["full"]["date"] or latest(manifest) < latest(old):
            raise ValueError("Refusing to publish an older address chain")
    if release is None:
        gh("release", "create", TAG, "--draft", "--target", "main", "--title", "Official Korean address data",
           "--notes", "Public MOIS Korean road-address data. Immutable SHA-256 named ZIPs; manifest published last. See source-receipt.json for provenance.")
    for asset in assets:
        if asset["name"] in names:
            if names[asset["name"]] != asset["size"]:
                raise ValueError("Existing immutable asset size differs")
        else:
            gh("release", "upload", TAG, str(folder / asset["name"]))
    if old_receipt != receipt:
        gh("release", "upload", TAG, str(folder / "source-receipt.json"), "--clobber")
    changed = old != manifest
    if changed:
        # Existing GitHub clobber is not an atomic remote replacement.
        # Errors remain visible; no old ZIP or local client DB is deleted.
        gh("release", "upload", TAG, str(folder / "manifest.json"), "--clobber")
    if release is None or release["isDraft"]:
        gh("release", "edit", TAG, "--draft=false", "--latest=false")
    print("Published address chain; manifest uploaded last." if changed else
          "Public address chain unchanged; no ZIP replacement or manifest upload.")
    return changed


def report(status, through=None, missing=None, waiting=None, downloaded=0, reused=0):
    print(json.dumps(dict(status=status, through=through, firstMissing=missing,
                          waiting=waiting, downloaded=downloaded, reused=reused),
                     ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new release staging directory")
    parser.add_argument("--publish", action="store_true", help="publish to the data repository configured by GitHub Actions")
    parser.add_argument("--refresh", action="store_true", help="recheck official archive bytes even if listing is unchanged")
    parser.add_argument("--linkage-stage", action="store_true", help="receive and stage official linkage data without publication")
    args = parser.parse_args()
    if args.linkage_stage and args.publish:
        raise LinkageError("Linkage staging cannot publish")
    if args.out.exists():
        raise ValueError("Use a new staging directory")
    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=9)).date()
    _, old, old_receipt, names = release_state() if args.publish or args.linkage_stage else (None, None, None, {})
    if old is not None and prepare.day(latest(old)) >= today:
        raise ValueError("Published address date is outside the supported interval")

    # Reuse the same monthly listing within this run, including at year boundaries.
    listings = {}
    def month_listing(year, month):
        key = (year, month)
        if key not in listings:
            listings[key] = listing(year, month)
        return listings[key]

    current = month_listing(today.year, today.month)
    available = {}
    def collect_full(result):
        for row in result["allMonthFileList"]:
            if row["isExist"] != "Y":
                continue
            ym = row["crtrYm"]
            if len(ym) != 6 or not ym.isascii() or not ym.isdigit():
                raise ValueError("Invalid official full month")
            dt.date(int(ym[:4]), int(ym[4:]), 1)
            previous = available.setdefault(ym, row)
            if previous != row:
                raise ValueError("Conflicting official full listings")
    collect_full(current)
    if not available:
        collect_full(month_listing(today.year - 1, 12))
    if old is not None and (not available or max(available) < old["full"]["date"][:6]):
        old_cutoff = prepare.day(old["full"]["date"])
        collect_full(month_listing(old_cutoff.year, old_cutoff.month))
    if not available:
        if old is not None and not assets_present(old, names):
            raise ValueError("Published address assets missing; cannot reconstruct without official full")
        report("WAITING_SOURCE", latest(old) if old else None, waiting="official full not available")
        return
    full_row = available[max(available)]
    ym = full_row["crtrYm"]
    year, month = int(ym[:4]), int(ym[4:])
    cutoff = dt.date(year, month, calendar.monthrange(year, month)[1])
    if cutoff >= today or (today - cutoff).days > 400:
        raise ValueError("Full snapshot is outside the supported client interval")
    days = {}
    cursor = cutoff + dt.timedelta(days=1)
    while cursor <= today:
        result = month_listing(cursor.year, cursor.month)
        for row in result["dayFileList"]:
            date = prepare.day(row["crtrYmd"])
            if row["isExist"] == "Y" and cutoff < date < today:
                previous = days.setdefault(row["crtrYmd"], row)
                if previous != row:
                    raise ValueError("Conflicting official daily listings")
        cursor = (cursor.replace(day=28) + dt.timedelta(days=4)).replace(day=1)

    if args.linkage_stage:
        stage_linkage(old, names, days, today, args.out)
        return

    # A missing date ends the candidate prefix, not the whole run.
    # Official zero-change days still need their actual ZIP and normal checks.
    rows = []
    cursor = cutoff + dt.timedelta(days=1)
    while cursor < today:
        date = cursor.strftime("%Y%m%d")
        if date not in days:
            break
        rows.append(days[date])
        cursor += dt.timedelta(days=1)
    cutoff_text = cutoff.strftime("%Y%m%d")
    through = (cursor - dt.timedelta(days=1)).strftime("%Y%m%d")
    missing = cursor.strftime("%Y%m%d") if cursor < today else None
    waiting = ("WAITING_GAP" if any(date > missing for date in days) else "WAITING_SOURCE") if missing else None
    if old is not None and (cutoff_text < old["full"]["date"] or through < latest(old)):
        if not assets_present(old, names):
            raise ValueError("Published address assets missing; candidate would regress")
        report(waiting or "WAITING_SOURCE", latest(old), missing, waiting or "candidate would regress")
        return
    if args.publish and not args.refresh and reusable(old, old_receipt, names, full_row, rows, cutoff_text, through):
        report(waiting or "UP_TO_DATE", through, missing, waiting, reused=1 + len(rows))
        return

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.out.parent) as tmp:
        root = Path(tmp)
        stage = root / "release"
        stage.mkdir()
        full_path, full_receipt = download(full_row, False, root)
        full = prepare.package(full_path, cutoff_text, "full", stage)
        daily, receipts = [], []
        for row in rows:
            date = row["crtrYmd"]
            source, receipt = download(row, True, root)
            normalized, receipt["entries"] = normalize_daily(source, row, root)
            daily.append(prepare.package(normalized, date, "daily", stage))
            receipts.append(receipt)
        manifest = dict(schemaVersion=1, source="MOIS-JUSO-RNADDRKOR", full=full, daily=daily)
        list(chain_assets(manifest))
        receipt = dict(source=BASE + "/jst/jstAddressDownload?menu=1", full=full_receipt, daily=receipts,
                       manifestSha256=manifest_digest(manifest), listing={"full": full_row, "daily": rows})
        for name, value in (("manifest.json", manifest), ("source-receipt.json", receipt)):
            (stage / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        stage.rename(args.out)
    print(f"Prepared national full {cutoff_text} and {len(daily)} consecutive daily ZIPs.")
    if args.publish:
        changed = publish(args.out)
        report("UPDATED" if changed else waiting or "UP_TO_DATE", through, missing, waiting,
               downloaded=1 + len(rows))
    else:
        report("PREPARED", through, missing, waiting, downloaded=1 + len(rows))


if __name__ == "__main__":
    try:
        main()
    except LinkageError as error:
        report("FAILED", waiting=str(error))
        raise SystemExit(1) from None
    except Exception:
        report("FAILED")
        if "--linkage-stage" in __import__("sys").argv:
            raise SystemExit("Linkage staging failed; diagnostics suppressed") from None
        raise
