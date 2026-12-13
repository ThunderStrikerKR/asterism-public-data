"""Publish official public-holiday display data; never log credentials or URLs."""
import datetime as dt
import json
import os
from pathlib import Path
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

PATH = Path("data/holidays.json")
URL = "https://apis.data.go.kr/B090041/openapi/service/SpcdeInfoService/getRestDeInfo"

def month(key, year, month):
    params = urllib.parse.urlencode({"serviceKey": key, "solYear": str(year),
        "solMonth": f"{month:02d}", "numOfRows": "100", "pageNo": "1"})
    for attempt in range(2):
        try:
            with urllib.request.urlopen(URL + "?" + params, timeout=20) as response:
                raw = response.read(1_000_001)
            break
        except urllib.error.HTTPError as exc:
            # Status only: HTTP errors may contain a URL with the secret.
            print(f"{year}-{month:02d}: HTTP {exc.code}")
            if attempt or exc.code not in (500, 502, 503, 504):
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            if isinstance(reason, ssl.SSLError):
                category, retry = "TLS", False
            elif isinstance(reason, socket.gaierror):
                category, retry = "DNS", reason.errno == socket.EAI_AGAIN
            elif isinstance(reason, TimeoutError):
                category, retry = "timeout", True
            elif isinstance(reason, ConnectionError):
                category, retry = "connection", True
            else:
                category, retry = "other network error", False
            print(f"{year}-{month:02d}: {category}")
            if attempt or not retry:
                raise
        time.sleep(1)
    if len(raw) > 1_000_000:
        raise ValueError("oversize response")
    root = ET.fromstring(raw)
    code = root.findtext("./header/resultCode") or root.findtext("./cmmMsgHeader/returnReasonCode")
    if code not in ("00", "0"):
        # Do not log response bodies or unrecognized values.
        known = {"01", "02", "03", "04", "05", "10", "11", "12", "20", "21", "22", "30", "31", "32", "33", "99"}
        print(f"{year}-{month:02d}: API result {code if code in known else 'unknown'}")
        raise ValueError("API rejected request")
    items = root.findall("./body/items/item")
    if int(root.findtext("./body/totalCount", "-1")) != len(items):
        raise ValueError("incomplete response")
    days = {}
    for item in items:
        day = dt.datetime.strptime(item.findtext("locdate", ""), "%Y%m%d").date()
        name = item.findtext("dateName", "").strip()
        flag = item.findtext("isHoliday", "")
        if day.year != year or day.month != month or not name or flag not in ("Y", "N"):
            raise ValueError("invalid record")
        if flag == "Y":
            days.setdefault(day.isoformat(), set()).add(name)
    return {day: " / ".join(sorted(names)) for day, names in days.items()}

def main():
    key = os.environ.get("KASI_SERVICE_KEY", "").strip()
    if not key:
        raise ValueError("missing secret")
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).year
    data = json.loads(PATH.read_text(encoding="utf-8"))
    if data.get("schemaVersion") != 1 or data.get("source") != "KASI" or not isinstance(data.get("years"), dict):
        raise ValueError("invalid existing data")
    # Commit only complete annual sets. If the next year's official data
    # has not yet been published, keep the previous version of that year.
    for year in (now, now + 1):
        result = {}
        for number in range(1, 13):
            result.update(month(key, year, number))
        if f"{year}-01-01" not in result or f"{year}-12-25" not in result:
            if year == now:
                raise ValueError("current year not available")
            print(f"{year}: official full-year data not available; preserved")
            continue
        data["years"][str(year)] = result
        print(f"{year}: {len(result)} holiday dates")
    PATH.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # urllib exceptions can include the query URL. Never print the
        # exception message, response payload, or a traceback.
        print("Holiday refresh failed:", type(exc).__name__)
        raise SystemExit(1) from None
