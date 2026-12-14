"""Build early.json: recall notices the California Board of Pharmacy has posted that FDA's
data does not have yet.

Manufacturers send their recall letters to the California Board of Pharmacy, which posts
them at pharmacy.ca.gov/about/recalls, usually about two weeks before FDA's data feed
(openFDA) has the recall. This reads that public list, downloads each new notice PDF once,
pulls out the NDCs, lot numbers and recall level, and checks every notice against
recalls.json. A notice FDA has posted is marked with FDA's recall number, and the page
stops showing it. Notices are kept for 180 days.

Needs pdftotext (poppler-utils).
Usage: build_early.py   (env EARLY_INDEX_FILE / EARLY_PDF_DIR read local copies, for testing)
"""
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "early.json"
RECALLS = ROOT / "recalls.json"
BASE = "https://www.pharmacy.ca.gov/about/"
INDEX = BASE + "recalls"
UA = "PrescriptionMart-RecallWatch/1.0"
KEEP_DAYS = 180
READER = 4                # bump when the notice reader changes, so saved notices are read again
FDA_WINDOW = 45          # FDA's recall may be posted up to this many days before California's notice date

BOILER = re.compile(r"The Board of Pharmacy has received notice of the following product recall\..*?corrective action is required\.", re.S | re.I)


def get(url, attempts=3):
    last = None
    for i in range(attempts):
        if i:
            time.sleep(5 * i)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last = e
    raise last


def index_rows(page):
    out = []
    for tr in re.findall(r"<tr.*?</tr>", page, flags=re.S):
        tds = re.findall(r"<td.*?</td>", tr, flags=re.S)
        if len(tds) < 2:
            continue
        cell0 = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", tds[0])).split())
        m = re.match(r"(\d{1,2}/\d{1,2}/\d{2})\s+(.*)", cell0)
        href = re.findall(r'href="([^"]+\.pdf)"', tr, flags=re.I)
        if not m or not href:
            continue
        try:
            d = datetime.strptime(m.group(1), "%m/%d/%y").date()
        except ValueError:
            continue
        out.append({
            "id": Path(href[0]).stem,
            "date": d.strftime("%Y%m%d"),
            "firm": m.group(2).strip(),
            "product": " ".join(html.unescape(re.sub(r"<[^>]+>", " ", tds[1])).split()),
            "url": href[0] if href[0].startswith("http") else BASE + href[0].lstrip("/"),
        })
    return out


def pdf_text(data):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "n.pdf"
        p.write_bytes(data)
        try:
            r = subprocess.run(["pdftotext", "-layout", str(p), "-"], capture_output=True, timeout=60)
            return r.stdout.decode("utf-8", "replace")
        except (OSError, subprocess.TimeoutExpired):
            return ""


# ---------- reading a notice ----------
NDC_RE = re.compile(r"(?<![\dA-Za-z-])(\d{4,5})\s?-\s?(\d{3,4})\s?-\s?(\d{1,2})(?![\dA-Za-z-])")
NDC2_RE = re.compile(r"\bNDC[^\n\d]{0,12}(\d{4,5})-(\d{3,4})(?![\d-])", re.I)
DATE_RE = re.compile(r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b|\b\d{1,2}[/.-]\d{4}\b|\b\d{4}[/.-]\d{1,2}(?:[/.-]\d{1,2})?\b")
PHONE_RE = re.compile(r"\(?\b\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b|\b1[\s.-]\d{3}[\s.-]\d{3}[\s.-]\d{4}\b")
URLMAIL_RE = re.compile(r"\S+@\S+|https?://\S+|www\.\S+", re.I)
MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
UNIT_RE = re.compile(r"^\d+(?:\.\d+)?(?:mg|mcg|ml|g|gm|kg|l|iu|units?|meq|mmol|ct|count|%|x)$", re.I)
LOT_HEAD = re.compile(r"\b(?:lot|batch)(?:\s*(?:numbers?|nos?\.?|no\.?'?s|#|\(s\)|codes?))?\b\.?", re.I)
LOT_LABEL = re.compile(r"\b(?:lot|batch)\s*(?:numbers?|nos?\.?|no\.?'?s\.?|#|\(s\)|codes?)?\s*(?:\(s\))?\s*[:#.]?\s*(.+)", re.I)


def pad_ndc(a, b, c=None):
    if len(a) > 5 or len(b) > 4 or (c and len(c) > 2):
        return None
    if c and len(a) + len(b) + len(c) == 11:
        return a + b + c
    x = a.zfill(5) + b.zfill(4)
    return x + c.zfill(2) if c else x


def find_ndcs(text):
    out = []
    flat = re.sub(r"-\s*\n\s*", "-", text)          # "16571-" at a line end, "401-10" below it
    for src in (text, flat):
        for m in NDC_RE.finditer(src):
            x = pad_ndc(*m.groups())
            if x and x not in out:
                out.append(x)
        for m in NDC2_RE.finditer(src):
            x = pad_ndc(m.group(1), m.group(2))
            if x and x not in out and not any(n.startswith(x) for n in out):
                out.append(x)
    return out


def lot_like(tok):
    t = tok.strip(".,;:*()[]'\"")
    t = re.sub(r"^(?:lot|batch)[#:.]?", "", t, flags=re.I)
    if not (3 <= len(t) <= 20) or not re.search(r"\d", t):
        return ""
    if re.fullmatch(r"(?:19|20)\d\d", t) or UNIT_RE.match(t) or DATE_RE.fullmatch(t):
        return ""
    if re.fullmatch(r"\d{4,5}-\d{3,4}(?:-\d{1,2})?", t) or re.fullmatch(r"\d{11}", t):
        return ""   # an NDC
    if re.search(r"[a-z]{4,}", t):
        return ""   # an ordinary word such as "9-month", not a lot code
    if re.search(r"[°%’'/]|ndc", t, re.I) or t.endswith("-") or t.startswith("-"):
        return ""   # 25°C, 60%RH, 30's, mg/5, NDC fragments
    if re.fullmatch(r"\d+(?:st|nd|rd|th|s)", t, re.I) or re.fullmatch(r"\d{1,3}-\d{1,3}", t):
        return ""   # 20th, 1-1
    if re.fullmatch(r"\d{1,2}-?" + MONTH + r"-?\d{2,4}|\d{4}-?" + MONTH + r"-?(?:\d{1,2})?|" + MONTH + r"-?\d{2,4}", t, re.I):
        return ""   # 27AUG2026, 2027-APR, SEP2026
    return t


def find_lots(text):
    lots = []

    def add(t):
        t = lot_like(t)
        if t and t.upper() not in (x.upper() for x in lots):
            lots.append(t)

    lines = text.splitlines()
    # "LOT NUMBER: 26MFL", "Batch No's. GY825029, GY825030 and GY825031"
    for ln in lines:
        m = LOT_LABEL.search(ln)
        if not m or re.search(r"\blot(?:s)? (?:of|were|was|is|are|listed|below|above|number(?:s)? (?:listed|below|above))\b", ln, re.I):
            continue
        val = re.split(r"\b(?:exp\w*|expir\w*|use by)\b|\s{3,}", m.group(1), flags=re.I)[0]
        for t in re.split(r"[,;&]|\band\b|\s+", val):
            if re.fullmatch(MONTH, t.strip(".,"), re.I):
                break
            add(t)
    # Tables: a header row with a "Lot" column; read the cell under it on the following rows.
    for i, ln in enumerate(lines):
        heads = [m.start() for m in LOT_HEAD.finditer(ln)]
        if not heads or len(re.findall(r"\S\s{2,}\S", ln)) < 1:
            continue
        for c in heads:
            for nxt in lines[i + 1:i + 60]:
                if len(nxt.strip()) > 70 and not re.search(r"\s{3,}", nxt.strip()):
                    break                                   # back to prose
                for m in re.finditer(r"\S+", nxt):
                    if c - 8 <= m.start() <= c + 12 or m.start() <= c <= m.end():
                        add(m.group(0))
    return lots


def text_tokens(text):
    """Every lot-like token in the notice, so a lot printed in a layout the table reader
    misses still matches. Dates, phone numbers, NDCs, links and strengths are removed first."""
    t = URLMAIL_RE.sub(" ", text)
    t = PHONE_RE.sub(" ", t)
    t = NDC_RE.sub(" ", t)
    t = DATE_RE.sub(" ", t)
    out = []
    for tok in re.split(r"[^A-Za-z0-9-]+", t):
        tok = tok.strip("-")
        if not re.search(r"\d", tok) or len(tok) < 4 or len(tok) > 20:
            continue
        if UNIT_RE.match(tok) or re.fullmatch(r"(?:19|20)\d\d", tok):
            continue
        if re.fullmatch(r"\d+", tok) and len(tok) < 5:
            continue   # short plain numbers (counts, strengths, street numbers) are too common to trust
        k = re.sub(r"[^A-Z0-9]", "", tok.upper())
        if k not in out:
            out.append(k)
    return out[:600]


LEVEL_RE = re.compile(r"\b(?:to|at) the ((?:retail(?:er)?|consumer|patient|user|end[- ]user|hospital(?:\s*/\s*clinic)?|clinic|wholesale(?:r)?|distributor|pharmacy|institutional|healthcare facility|physician)(?:\s*(?:/|and|or)\s*(?:retail|consumer|patient|user|hospital|clinic|pharmacy|wholesale|distributor|institutional))?)\s*level", re.I)
WHY_RE = re.compile(r"due to|because|out of an abundance|as a precaution|precautionary|complaint|contamina|discolor|impurit|nitros|fail|out[- ]of[- ]specification|\boos\b|particulate|mislabel|incorrect|potency|sterility|leak|crack|defect|mix-?up", re.I)


def prose(text):
    keep = [ln.strip() for ln in text.splitlines() if ln.strip() and not re.search(r"\S\s{4,}\S", ln.strip())]
    return re.sub(r"\s+", " ", " ".join(keep)).strip()


def summary(text):
    sents = re.split(r"(?<=[.!?])\s+(?=[A-Z])", prose(text))
    pick = [s for s in sents if WHY_RE.search(s) and 20 < len(s) < 400]
    s = (pick or [x for x in sents if 20 < len(x) < 400] or [""])[0]
    return s if len(s) <= 320 else s[:317].rsplit(" ", 1)[0] + "..."


def read_notice(n, text):
    body = BOILER.sub(" ", text)
    m = LEVEL_RE.search(prose(body))
    level = ""
    if m:
        level = re.sub(r"\s+", " ", m.group(1)).strip().lower()
        level = level.replace("retailer", "retail").replace("wholesaler", "wholesale")
        level = level[0].upper() + level[1:] + " level"
    n.update({
        "ndcs": find_ndcs(body),
        "lots": find_lots(body),
        "tokens": text_tokens(body),
        "level": level,
        "summary": summary(body),
        "hay": re.sub(r"\s+", " ", URLMAIL_RE.sub(" ", body)).strip().lower()[:3000],   # so the drug names in the letter are searchable
        "read": bool(body.strip()),
        "v": READER,
    })
    return n


# ---------- has FDA posted it? ----------
WORD_STOP = set("""usp tablets tablet capsules capsule injection injectable solution oral suspension cream ointment
inhalation ophthalmic extended delayed release mg ml mcg for and the of with in hydrochloride hcl sodium potassium
inc llc ltd usa us corp corporation company co pharmaceuticals pharmaceutical pharma laboratories labs limited
holdings health healthcare medical products product private various specific lots certain bottle bottles count
vial vials carton cartons unit dose single multi tablets, injection, solution,""".split())


def words(s, n=3):
    return [w for w in re.findall(r"[a-z]{4,}", (s or "").lower()) if w not in WORD_STOP][:n]


def close(a, b):
    """Same lot apart from one typo (25280LL1C0 / 25280L1C0), or one is the other with a letter suffix (12251163 / 12251163A)."""
    if len(b) < 6 or abs(len(a) - len(b)) > 1:
        return False
    if a.startswith(b) or b.startswith(a):
        return True
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    s, l = (a, b) if len(a) < len(b) else (b, a)
    return any(l[:k] + l[k + 1:] == s for k in range(len(l)))


def fda_match(n, rows, f):
    """FDA recall numbers that cover this notice, or [] if FDA has not posted it.
    With lot numbers: FDA recalls of the same product (same NDC, or same company and drug name),
    posted at most a year before the notice, that together list every one of the notice's lots. Without lots: the
    same product posted within 45 days of the notice. A notice naming several products counts as
    posted only when FDA has posted every one of its NDCs."""
    i = {k: f.index(k) for k in ("recall_number", "firm", "product", "lots", "posted")}
    named, other = f.index("ndcs"), (f.index("ndcs_fda") if "ndcs_fda" in f else None)
    day = datetime.strptime(n["date"], "%Y%m%d")
    near = (day - timedelta(days=FDA_WINDOW)).strftime("%Y%m%d")
    year = (day - timedelta(days=365)).strftime("%Y%m%d")
    fw, pw = words(n["firm"], 1), words(n["product"], 2)
    prods9 = {x[:9] for x in n.get("ndcs", [])}
    def lk(x):   # compare lots with O/0 and I/1 treated alike (letters often typed as digits)
        return re.sub(r"[^A-Z0-9]", "", x.upper()).replace("O", "0").replace("I", "1")
    lots = {lk(x) for x in n.get("lots", [])}
    lots = {x for x in lots if len(x) >= 4}
    found, covered, lots_seen = [], set(), set()
    for r in rows:
        if r[i["posted"]] < (year if lots else near):
            continue
        rn = set(filter(None, (r[named] or "").split("|"))) | (set(filter(None, (r[other] or "").split("|"))) if other is not None else set())
        r9 = {x[:9] for x in rn}
        firm_l, prod_l = r[i["firm"]].lower(), r[i["product"]].lower()
        same_ndc = bool(prods9 & r9)
        same_name = bool(pw) and pw[0] in prod_l and (not fw or fw[0] in firm_l or fw[0] in prod_l)
        if not (same_ndc or same_name):
            continue
        if lots:
            fda_lots = set(lk(t) for t in re.split(r"[\s,;:/()]+", r[i["lots"]] or ""))
            if not lots & fda_lots:
                continue
            lots_seen |= lots & fda_lots
        elif r[i["posted"]] < near:
            continue
        found.append(r[i["recall_number"]] or "pending")
        covered |= prods9 & r9
    if found and lots and lots_seen != lots:
        # FDA sometimes files a notice's lots under several recalls. Look for each remaining lot in any
        # FDA recall from the same company or of the same product, allowing a one-character typo in long lots.
        same_co, same_prod = {}, {}          # lot -> FDA recall numbers
        for r in rows:
            if r[i["posted"]] < year:
                continue
            toks = set(lk(t) for t in re.split(r"[\s,;:/()]+", r[i["lots"]] or "") if len(t) >= 4)
            for t in toks:
                if pw and pw[0] in r[i["product"]].lower():
                    same_prod.setdefault(t, set()).add(r[i["recall_number"]] or "pending")
                if fw and fw[0] in r[i["firm"]].lower():
                    same_co.setdefault(t, set()).add(r[i["recall_number"]] or "pending")
        for x in lots - lots_seen:
            # Exact lot from the same company or product. A near-miss counts only for lots with letters in
            # them and only for the same product: in plain-number lots one digit off is a different lot.
            hit = same_co.get(x) or same_prod.get(x)
            if not hit:
                for y, nums in same_prod.items():
                    if (re.search(r"[A-Z]", x) and len(x) >= 6 and close(x, y)) or \
                            (len(y) == len(x) + 1 and y.startswith(x) and y[-1].isalpha()):   # 12251163 / 12251163A
                        hit = nums
                        break
            if hit:
                lots_seen.add(x)
                found.extend(hit)
    if lots and lots_seen != lots:
        return []      # FDA has some of the notice's lots, not all: often a recall expanded to new lots
    if found and len(prods9) > 1 and covered != prods9:
        # One notice can become several FDA recalls, one per product. Count an NDC as posted if FDA
        # posted any recall naming it within 45 days of the notice.
        for r in rows:
            if r[i["posted"]] >= near:
                rn = set(filter(None, (r[named] or "").split("|"))) | (set(filter(None, (r[other] or "").split("|"))) if other is not None else set())
                covered |= prods9 & {x[:9] for x in rn}
        if covered != prods9:
            return []      # FDA has posted some of the notice's products, not all
    return sorted(set(found))


def main():
    now = datetime.now(timezone.utc)
    old = {}
    if OUT.exists():
        try:
            old = {x["id"]: x for x in json.loads(OUT.read_text()).get("notices", [])}
        except (ValueError, KeyError):
            old = {}
    if os.environ.get("EARLY_INDEX_FILE"):
        page = Path(os.environ["EARLY_INDEX_FILE"]).read_text(encoding="utf-8", errors="replace")
    else:
        page = get(INDEX).decode("utf-8", "replace")
    listed = index_rows(page)
    if len(listed) < 20:
        sys.exit(f"California's recall list looks wrong ({len(listed)} rows); leaving early.json as it was")
    cutoff = (date.today() - timedelta(days=KEEP_DAYS)).strftime("%Y%m%d")
    d = json.loads(RECALLS.read_text())
    fields, rows = d["fields"], d["rows"]
    notices, fetched, failed = [], 0, 0
    for n in listed:
        if n["date"] < cutoff or n["date"] > (date.today() + timedelta(days=3)).strftime("%Y%m%d"):
            continue
        prev = old.get(n["id"])
        reuse = prev and prev.get("read") is not None and prev.get("url") == n["url"] and prev.get("v") == READER
        if reuse and prev.get("slim") and not fda_match({**prev, **n}, rows, fields):
            reuse = False      # saved without its text because FDA had posted it; read it again
        if reuse:
            n = {**prev, **n}
        else:
            try:
                if os.environ.get("EARLY_PDF_DIR"):
                    data = (Path(os.environ["EARLY_PDF_DIR"]) / Path(n["url"]).name).read_bytes()
                else:
                    data = get(n["url"])
                    time.sleep(0.5)
                n = read_notice(n, pdf_text(data))
                fetched += 1
            except (OSError, urllib.error.URLError) as e:
                print(f"  could not read {n['url']}: {e}")
                failed += 1
                n.update({"ndcs": [], "lots": [], "tokens": [], "level": "", "summary": "", "read": None})
        n["fda"] = fda_match(n, rows, fields)
        if n["fda"]:
            # The page no longer shows it, so keep only what is needed to recognize it next time.
            n.pop("tokens", None)
            n.pop("hay", None)
            n["slim"] = True
        else:
            n.pop("slim", None)
        notices.append(n)
    notices.sort(key=lambda x: (x["date"], x["id"]), reverse=True)
    waiting = [x for x in notices if not x["fda"]]
    out = {
        "checked": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": INDEX,
        "keep_days": KEEP_DAYS,
        "notices": notices,
    }
    OUT.write_text(json.dumps(out, separators=(",", ":"), ensure_ascii=False))
    print(f"California notices: {len(notices)} in the last {KEEP_DAYS} days, {len(notices) - len(waiting)} now in FDA's data, "
          f"{len(waiting)} not yet; read {fetched} new PDFs, {failed} failed")


if __name__ == "__main__":
    main()
