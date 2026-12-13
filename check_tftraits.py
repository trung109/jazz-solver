"""Check set19.json and the solver's numbers against tftraits.com.

Compares every trait's champions and breakpoints, every champion's cost, the Jazz values
and the roll odds. Run after a patch:  python check_tftraits.py
"""
import html
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

import solver

SITE = "https://tftraits.com"
# Same champions, different spelling on the two sites.
ALIASES = {"nunuwillump": "nunu", "kdaakali": "akalikda", "truedamageakali": "akalitruedamage"}


def get(path):
    req = urllib.request.Request(SITE + path, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        page = r.read().decode("utf-8")
    time.sleep(0.4)
    return page[page.find("<main"):page.find("</main>")]


def text(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def key(name):
    k = re.sub(r"[^a-z0-9]", "", html.unescape(name).lower())
    return ALIASES.get(k, k)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ours = json.loads(solver.DATA_FILE.read_text(encoding="utf-8"))
    cost = {key(c["name"]): c["cost"] for c in ours["champs"]}
    slugs = sorted(set(re.findall(r'href="/traits/([a-z0-9-]+)/"', get("/traits/"))))
    site = {}
    for slug in slugs:
        page = get(f"/traits/{slug}/")
        name = text(re.search(r"<h1>(.*?)</h1>", page).group(1))
        tiers = [int(n) for n in re.findall(r'<div class="tier"><span class="units"[^>]*>(\d+)</span>', page)]
        champs = re.findall(r'<a class="card cost-(\d+)"[^>]*>.*?<div class="name">(.*?)</div>',
                            page[page.find("<h2>Champions</h2>"):], flags=re.S)
        site[key(name)] = {"name": name, "tiers": tiers, "champs": [(text(n), int(c)) for c, n in champs], "page": page}

    problems = 0

    def problem(msg):
        nonlocal problems
        problems += 1
        print("MISMATCH", msg)

    for t in ours["traits"]:
        st = site.get(key(t["name"]))
        if not st:
            problem(f"{t['name']}: not on tftraits")
            continue
        if st["tiers"] and min(st["tiers"]) != t["bps"][0]:
            problem(f"{t['name']}: activates at {t['bps'][0]} here, {min(st['tiers'])} on tftraits")
        a, b = {key(m) for m in t["members"]}, {key(n) for n, _ in st["champs"]}
        if a != b:
            problem(f"{t['name']}: only here {sorted(a - b)}, only on tftraits {sorted(b - a)}")
        for n, c in st["champs"]:
            if cost.get(key(n), c) != c:
                problem(f"{n}: costs {cost[key(n)]} here, {c} on tftraits")

    jazz = site["jazz"]["page"]
    for label, col in (("Health Percent", 0), ("Damage Amp", 1)):
        row = re.search(rf"Jazz {label}</span></td>(.*?)</tr>", jazz, flags=re.S)
        vals = [float(v) for v in re.findall(r'data-col="\d units">([\d.]+)%', row.group(1))] if row else []
        mine = [solver.DEFAULT_JAZZ[t][col] for t in ("2", "3", "4")]
        if vals != mine:
            problem(f"Jazz {label}: {mine} here, {vals} on tftraits")

    odds = get("/roll-odds/")
    for row in re.findall(r"<tr>(.*?)</tr>", odds, flags=re.S):
        cells = [text(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, flags=re.S)]
        if cells and cells[0] in solver.DEFAULT_ODDS:
            vals = [int(c.rstrip("%")) for c in cells[1:6]]
            if vals != solver.DEFAULT_ODDS[cells[0]]:
                problem(f"level {cells[0]} odds: {solver.DEFAULT_ODDS[cells[0]]} here, {vals} on tftraits")

    extra = [st["name"] for k, st in site.items() if st["champs"] and k not in {key(t["name"]) for t in ours["traits"]}]
    if extra:
        problem(f"traits on tftraits that set19.json lacks: {extra}")
    print(f"Checked {len(ours['traits'])} traits, {len(ours['champs'])} champions, Jazz values and roll odds: "
          + ("all match." if not problems else f"{problems} mismatches."))


if __name__ == "__main__":
    main()
