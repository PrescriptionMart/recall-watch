"""Build updates.json: changes FDA makes to recalls it already posted.

FDA's weekly Enforcement Report marks recalls as "Updated" when lots are added,
the product or reason is reworded, or the class changes, and when a recall posted
as "Not Yet Classified" gets its class. FDA's data feed has no update flag or
history: it only holds each recall as it stands now, and the posted date does
not change. So this compares the new saved copy of FDA's data (recalls.json)
with the previous one (the last committed copy) and writes what changed.

Only fields FDA staff enter are compared (lots, class, product, reason). The
drug names and NDCs openFDA matches automatically shift on their own and are
ignored.

Usage:
  build_updates.py                     compare recalls.json with the last committed copy
  build_updates.py --compare OLD NEW   compare two saved copies (used to seed the history)
"""
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_early import DATE_RE, NDC_RE, lot_like  # noqa: E402  same lot reader as the early notices

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "updates.json"
RECALLS = ROOT / "recalls.json"
KEEP_DAYS = 180
# One FDA export rarely changes more than a handful of recalls. Hundreds at once means
# our own build changed how the text is saved, not FDA, so those are not recorded.
MAX_TEXT_CHANGES = 100
NUM_RE = re.compile(r"[DFZ]-\d{4}-\d{4}")


def alnum(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def key(r):
    """The same id the page gives a recall: its recall number, or for one FDA has not
    numbered yet ("N/A" or blank), the company, start date and start of the product."""
    n = r.get("recall_number") or ""
    if NUM_RE.fullmatch(n):
        return n
    return "pending-" + alnum((r.get("firm") or "") + (r.get("initiated") or "") + (r.get("product") or "")[:30])


def rows(payload):
    f = payload["fields"]
    return [dict(zip(f, x)) for x in payload["rows"]]


def lot_tokens(text):
    t = NDC_RE.sub(" ", DATE_RE.sub(" ", text or ""))
    out = set()
    for tok in re.split(r"[^A-Za-z0-9-]+", t):
        x = lot_like(tok)
        if x:
            out.add(alnum(x))
    return out


def norm(s):
    return re.sub(r"\s+", " ", s or "").strip()


def compare(old, new):
    """What changed between two saved copies. Returns a list of updates dated with the new copy's FDA export date."""
    date = new["exported"].replace("-", "")
    o = {key(r): r for r in rows(old)}
    n = {key(r): r for r in rows(new)}
    found, text = [], []
    for k, b in n.items():
        a = o.get(k)
        if a is None:
            continue
        num = b.get("recall_number") or ""
        if a.get("classification") != b.get("classification"):
            kind = "classified" if a.get("classification") == "Not Yet Classified" else "class"
            found.append({"key": k, "num": num, "date": date, "kind": kind, "from": a.get("classification"), "to": b.get("classification")})
        if norm(a.get("lots")) != norm(b.get("lots")):
            ta, tb = lot_tokens(a.get("lots")), lot_tokens(b.get("lots"))
            text.append({"key": k, "num": num, "date": date, "kind": "lots",
                         "added": sorted(tb - ta), "removed": sorted(ta - tb)})
        for f in ("product", "reason"):
            if norm(a.get(f)) != norm(b.get(f)):
                text.append({"key": k, "num": num, "date": date, "kind": f, "before": norm(a.get(f))[:600]})
    # A recall posted unnumbered ("Not Yet Classified") gets a recall number when FDA classifies it.
    gone = {k: r for k, r in o.items() if k not in n and not NUM_RE.fullmatch(r.get("recall_number") or "")}
    for k, b in n.items():
        if k in o or not gone:
            continue
        for gk, a in gone.items():
            same_event = a.get("event") and a.get("event") == b.get("event")
            same_text = alnum(a.get("firm")) == alnum(b.get("firm")) and alnum(a.get("product"))[:80] == alnum(b.get("product"))[:80]
            if same_event or same_text:
                found.append({"key": k, "num": b.get("recall_number") or "", "date": date, "kind": "classified",
                              "from": a.get("classification") or "Not Yet Classified", "to": b.get("classification"), "was": gk})
                break
    if len(text) > MAX_TEXT_CHANGES:
        print(f"{len(text)} lot/product/reason changes in one export: looks like a change in how the data is saved, not FDA updates; not recording them")
        text = []
    return found + text


def save(updates, baseline=None):
    try:
        cur = json.loads(OUT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cur = {"updates": []}
    seen = {(u["key"], u["kind"], u["date"]) for u in cur.get("updates", [])}
    merged = cur.get("updates", []) + [u for u in updates if (u["key"], u["kind"], u["date"]) not in seen]
    cut = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).strftime("%Y%m%d")
    merged = sorted((u for u in merged if u["date"] >= cut), key=lambda u: (u["date"], u["key"]), reverse=True)
    payload = {
        "checked": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "since": baseline or cur.get("since"),
        "keep_days": KEEP_DAYS,
        "updates": merged,
    }
    OUT.write_text(json.dumps(payload, indent=1) + "\n", encoding="utf-8")
    print(f"updates.json: {len(updates)} new, {len(merged)} kept")


def main():
    if "--compare" in sys.argv:
        i = sys.argv.index("--compare")
        old = json.loads(Path(sys.argv[i + 1]).read_text(encoding="utf-8"))
        new = json.loads(Path(sys.argv[i + 2]).read_text(encoding="utf-8"))
        ups = compare(old, new)
        for u in ups:
            print(" ", u)
        save(ups, baseline=None if OUT.exists() else old["exported"])
        return
    new = json.loads(RECALLS.read_text(encoding="utf-8"))
    try:
        old = json.loads(subprocess.run(["git", "show", "HEAD:recalls.json"], cwd=ROOT, check=True,
                                        capture_output=True, text=True).stdout)
    except (subprocess.CalledProcessError, ValueError) as e:
        print("no previous copy to compare with:", e)
        save([])
        return
    if old.get("exported") == new.get("exported"):
        print(f"FDA export {new['exported']} already compared, nothing new")
        save([])
        return
    ups = compare(old, new)
    for u in ups:
        print(" ", u)
    save(ups)


if __name__ == "__main__":
    main()
