"""Build recalls.json: FDA's drug recall data, trimmed for in-browser search.

Downloads FDA's full drug enforcement dataset (the data behind FDA's
Enforcement Report and openFDA), keeps recalls posted since 2019, and writes
a compact recalls.json next to the page. Skips the download when FDA has not
published a new export since the last build.

Usage: build_recalls.py [--force]
"""
import io
import json
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "recalls.json"
CHECKED = OUT.with_name("checked.json")
INDEX = "https://api.fda.gov/download.json"
SINCE = "20190101"
UA = "PrescriptionMart-RecallWatch/1.0"


def get(url, attempts=3):
    last = None
    for i in range(attempts):
        if i:
            time.sleep(10 * i)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=180) as r:
                return r.read()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
            print(f"  attempt {i + 1} failed: {e}")
    raise last


def ndc11(s):
    """Dashed 10-digit NDC (4-4-2, 5-3-2, 5-4-1) or 11 digits -> 11 digits."""
    m = re.fullmatch(r"(\d{4,5})-(\d{3,4})-(\d{1,2})", s)
    if m:
        a, b, c = m.groups()
        if len(a) + len(b) + len(c) == 11:
            return a + b + c
        if len(a) + len(b) + len(c) != 10:
            return None
        return a.zfill(5) + b.zfill(4) + c.zfill(2)
    return s if re.fullmatch(r"\d{11}", s) else None


NDC_RE = re.compile(r"(?<![\d-])(\d{4,5}-\d{3,4}-\d{1,2})(?![\d-])|(?<!\d)(\d{11})(?!\d)")


def ndcs(r):
    out = set()
    for n in (r.get("openfda") or {}).get("package_ndc", []) or []:
        x = ndc11(n)
        if x:
            out.add(x)
    for m in NDC_RE.finditer((r.get("product_description") or "") + " " + (r.get("code_info") or "")):
        x = ndc11(m.group(1) or m.group(2))
        if x:
            out.add(x)
    return sorted(out)


def clip(s, n):
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 3] + "..."


def main():
    force = "--force" in sys.argv
    meta = json.loads(get(INDEX))["results"]["drug"]["enforcement"]
    exported = meta["export_date"]
    # Record every successful check, so the page can show when FDA was last checked
    # even in weeks when FDA has nothing new.
    CHECKED.write_text(json.dumps({"checked": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                   "fda_export": exported}) + "\n", encoding="utf-8")
    if OUT.exists() and not force:
        try:
            if json.loads(OUT.read_text(encoding="utf-8")).get("exported") == exported:
                print(f"recalls.json already built from FDA export {exported}, nothing to do")
                return
        except (ValueError, KeyError):
            pass

    rows = []
    for part in meta["partitions"]:
        print("downloading", part["file"])
        with zipfile.ZipFile(io.BytesIO(get(part["file"]))) as z:
            for name in z.namelist():
                for r in json.loads(z.read(name))["results"]:
                    if (r.get("report_date") or "") < SINCE:
                        continue
                    o = r.get("openfda") or {}
                    rows.append([
                        r.get("recall_number", ""),
                        r.get("classification", ""),
                        r.get("status", ""),
                        clip(r.get("recalling_firm"), 120),
                        clip(r.get("product_description"), 700),
                        clip(r.get("reason_for_recall"), 500),
                        clip(r.get("code_info"), 1500),
                        r.get("recall_initiation_date", ""),
                        r.get("report_date", ""),
                        r.get("termination_date", ""),
                        clip(r.get("distribution_pattern"), 300),
                        "|".join(sorted(set(o.get("brand_name", []) or []))),
                        "|".join(sorted(set(o.get("generic_name", []) or []))),
                        "|".join(sorted(set(o.get("route", []) or []))),
                        "|".join(ndcs(r)),
                    ])
    if len(rows) < 1000:
        raise SystemExit(f"only {len(rows)} recalls parsed, refusing to overwrite recalls.json")
    rows.sort(key=lambda x: x[8], reverse=True)
    payload = {
        "exported": exported,
        "built": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "since": SINCE,
        "fields": ["recall_number", "classification", "status", "firm", "product", "reason", "lots",
                   "initiated", "posted", "terminated", "distribution", "brand", "generic", "route", "ndcs"],
        "rows": rows,
    }
    OUT.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"wrote {len(rows)} recalls from FDA export {exported} to {OUT}")


if __name__ == "__main__":
    main()
