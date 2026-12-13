"""Build trait_stats.json, unlocks.json, collab_groups.json and emblems.json from tftraits.com.

trait_stats.json:   what every trait gives at each tier (tier text plus the site's number tables).
unlocks.json:       how to unlock each unlock champion in set19.json.
collab_groups.json: the champion groups that can be Collab in a game (one group per game, plus Sona).
emblems.json:       which emblems a Spatula or a Frying Pan makes (and with which component),
                    plus the Tactician's items made from two of them.
roles.json:         every champion's role and attack range, and whether it plays frontline or backline.

Run after a patch:  python fetch_tftraits.py
Only one part:      python fetch_tftraits.py emblems   (or: roles)
"""
import datetime
import html
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
SITE = "https://tftraits.com"
# Same champion or trait, different spelling on the two sites.
ALIASES = {"nunuwillump": "nunu", "kdaakali": "akalikda", "truedamageakali": "akalitruedamage"}


def get(path):
    req = urllib.request.Request(SITE + path, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        page = r.read().decode("utf-8")
    time.sleep(0.4)
    return page[page.find("<main"):page.find("</main>")]


def text(s):
    s = re.sub(r'<img[^>]*\balt="([^"]+)"[^>]*>', r" \1 ", s)   # stat icons carry the stat name
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    s = re.sub(r"\s+", " ", s).strip()
    return re.sub(r"\s+([,.;:)])", r"\1", s)


def key(name):
    k = re.sub(r"[^a-z0-9]", "", html.unescape(name).lower())
    return ALIASES.get(k, k)


def parse_trait(page):
    desc = re.search(r'<p class="desc">(.*?)</p>', page, flags=re.S)
    tiers = [{"units": int(n), "text": text(body)}
             for n, body in re.findall(r'<div class="tier"><span class="units"[^>]*>(\d+)</span>(.*?)</div>', page, flags=re.S)]
    tables = []
    for block in page.split('class="data-table-block"')[1:]:
        block = block[:block.find("</table>")]
        title = re.search(r"<h3>(.*?)</h3>", block, flags=re.S)
        note = re.search(r'<p class="data-table-note">(.*?)</p>', block, flags=re.S)
        rows = [[text(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, flags=re.S)]
                for row in re.findall(r"<tr>(.*?)</tr>", block, flags=re.S)]
        if rows:
            tables.append({"title": text(title.group(1)) if title else "", "note": text(note.group(1)) if note else "",
                           "columns": rows[0], "rows": rows[1:]})
    # The tier text drops some stat names (they're icons on the site), so also attach the
    # labelled numbers from tables whose columns are unit counts ("2 units", "4 units", ...).
    by_units = {}
    for tb in tables:
        cols = [re.fullmatch(r"(\d+) units?", c) for c in tb["columns"]]
        for row in tb["rows"]:
            for col, value in zip(cols, row):
                if col:
                    by_units.setdefault(int(col.group(1)), {})[row[0]] = value
    for tier in tiers:
        tier["stats"] = by_units.get(tier["units"], {})
    return {"description": text(desc.group(1)) if desc else "", "tiers": tiers, "tables": tables}


BASES = ("Spatula", "Frying Pan")
TACTICIAN = ("tacticians-crown", "tacticians-cape", "tacticians-shield")


def recipe(page):
    sec = re.search(r'<div class="recipe">(.*?)</div>', page, flags=re.S)
    parts = re.findall(r'<span class="recipe">(.*?)</span>', sec.group(1), flags=re.S) if sec else []
    return [text(re.sub(r"<img[^>]*>", "", p)) for p in parts]   # the icon's alt repeats the name


def fetch_emblems(ours, today):
    trait_names = {key(t["name"]): t["name"] for t in ours["traits"]}
    emblems, unknown = {}, []
    for slug in sorted(set(re.findall(r'href="/items/([a-z0-9-]+-emblem)/"', get("/items/")))):
        page = get(f"/items/{slug}/")
        item = text(re.search(r"<h1>(.*?)</h1>", page).group(1))
        trait = trait_names.get(key(item.removesuffix(" Emblem")))
        if not trait:
            unknown.append(item)
            continue
        parts = recipe(page)
        base = next((b for b in BASES if b in parts), None)
        emblems[trait] = {"item": item, "base": base,
                          "component": next((x for x in parts if x != base), None) if base else None,
                          "url": f"{SITE}/items/{slug}/"}
    tactician = {}
    for slug in TACTICIAN:
        page = get(f"/items/{slug}/")
        effect = re.search(r'<h2>Effect</h2>\s*<p class="desc">(.*?)</p>', page, flags=re.S)
        tactician[text(re.search(r"<h1>(.*?)</h1>", page).group(1))] = {
            "recipe": recipe(page), "effect": text(effect.group(1)) if effect else "", "url": f"{SITE}/items/{slug}/"}
    (HERE / "emblems.json").write_text(json.dumps(
        {"source": f"{SITE}/items/", "fetched": today,
         "note": "base: what the emblem is made from (Spatula or Frying Pan) plus component; base null = can't be crafted.",
         "emblems": emblems, "tactician": tactician}, ensure_ascii=False, indent=1), encoding="utf-8")
    by_base = {b: sorted(t for t, e in emblems.items() if e["base"] == b) for b in BASES}
    print(f"emblems.json: {len(emblems)} emblems; " + "; ".join(f"{b}: {', '.join(ts)}" for b, ts in by_base.items())
          + f"; can't craft: {', '.join(sorted(t for t, e in emblems.items() if not e['base']))}"
          + (f"; unknown {unknown}" if unknown else ""))
    print("Tactician's items: " + "; ".join(f"{n} = {' + '.join(v['recipe'])}" for n, v in tactician.items()))


FRONT_ROLES = ("Tank", "Fighter", "Reaper")
BACK_ROLES = ("Carry", "Caster")


def line_of(role, rng):
    """Frontline or backline: by role, and by attack range for Specialists (who can be either)."""
    kind = role.split()[-1] if role else ""
    if kind in FRONT_ROLES:
        return "front"
    if kind in BACK_ROLES:
        return "back"
    return None if rng is None else "front" if rng <= 2 else "back"


def fetch_roles(ours, today):
    champ_names = {key(c["name"]): c for c in ours["champs"]}
    links = dict((key(n), s) for s, n in re.findall(
        r'href="/champions/([a-z0-9-]+)/".*?<div class="name">(.*?)</div>', get("/champions/"), flags=re.S))
    roles, missing = {}, []
    for k, c in champ_names.items():
        slug = links.get(k)
        if not slug:
            missing.append(c["name"])
            continue
        page = text(get(f"/champions/{slug}/"))
        role = re.search(r"\d+-cost · ((?:AD|AP|Hyb(?:rid)?) [A-Za-z]+)", page)   # Gnar is "Hyb Specialist"
        rng = re.search(r"\bRange (\d+)", page)
        role, rng = (role.group(1) if role else None), (int(rng.group(1)) if rng else None)
        roles[c["name"]] = {"role": role, "range": rng, "line": line_of(role, rng)}
    (HERE / "roles.json").write_text(json.dumps(
        {"source": f"{SITE}/roles/", "fetched": today,
         "note": "line: front = Tank, Fighter or Reaper; back = Carry or Caster; Specialists by range (2 or less = front). "
                 "Edit line by hand if you disagree; a refetch overwrites it.",
         "champions": roles}, ensure_ascii=False, indent=1), encoding="utf-8")
    count = {ln: sum(r["line"] == ln for r in roles.values()) for ln in ("front", "back", None)}
    print(f"roles.json: {len(roles)} champions, {count['front']} frontline, {count['back']} backline"
          + (f", unknown line for {[n for n, r in roles.items() if not r['line']]}" if count[None] else "")
          + (f", no page for {missing}" if missing else ""))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ours = json.loads((HERE / "set19.json").read_text(encoding="utf-8"))
    today = datetime.date.today().isoformat()
    only = sys.argv[1:2]
    if not only or only == ["emblems"]:
        fetch_emblems(ours, today)
    if not only or only == ["roles"]:
        fetch_roles(ours, today)
    if only:
        return

    trait_names = {key(t["name"]): t["name"] for t in ours["traits"]}
    champ_names = {key(c["name"]): c for c in ours["champs"]}
    slugs = sorted(set(re.findall(r'href="/traits/([a-z0-9-]+)/"', get("/traits/"))))
    stats, collab, unknown = {}, {}, set()
    for slug in slugs:
        page = get(f"/traits/{slug}/")
        site_name = text(re.search(r"<h1>(.*?)</h1>", page).group(1))
        name = trait_names.get(key(site_name))
        if not name:
            continue   # site-only pseudo traits with no champions (Mystical Instrument, Rising Star, ...)
        stats[name] = {"siteName": site_name, "url": f"{SITE}/traits/{slug}/", **parse_trait(page)}
        if name == "Collab":
            i = page.find("Collab champions by game")
            for row in re.findall(r"<tr>(.*?)</tr>", page[i:page.find("</table>", i)], flags=re.S)[1:]:
                group = text(re.search(r"<td[^>]*>(.*?)</td>", row, flags=re.S).group(1))
                names = [text(n) for n in re.findall(r'<span class="loot-name">(.*?)</span>', row, flags=re.S)]
                unknown.update(n for n in names if key(n) not in champ_names)
                collab[group] = [champ_names[key(n)]["name"] for n in names if key(n) in champ_names]
    missing = [t for t in trait_names.values() if t not in stats]
    links = dict((key(n), s) for s, n in re.findall(
        r'href="/champions/([a-z0-9-]+)/".*?<div class="name">(.*?)</div>', get("/champions/"), flags=re.S))
    unlocks, no_page = {}, []
    for k, c in champ_names.items():
        if not c["unlock"]:
            continue
        slug = links.get(k)
        if not slug:
            no_page.append(c["name"])
            continue
        page = get(f"/champions/{slug}/")
        sec = re.search(r'<section class="panel" id="unlock">.*?</h2>(.*?)</section>', page, flags=re.S)
        steps = [text(p) for p in re.findall(r"<(?:p|li)>(.*?)</(?:p|li)>", sec.group(1), flags=re.S)] if sec else []
        if sec and not steps:
            steps = [text(sec.group(1))]
        unlocks[c["name"]] = {"cost": c["cost"], "steps": steps, "condition": " → ".join(steps) or None,
                              "url": f"{SITE}/champions/{slug}/"}

    (HERE / "trait_stats.json").write_text(json.dumps(
        {"source": f"{SITE}/traits/", "fetched": today, "traits": stats}, ensure_ascii=False, indent=1), encoding="utf-8")
    (HERE / "unlocks.json").write_text(json.dumps(
        {"source": f"{SITE}/champions/", "fetched": today, "champions": unlocks}, ensure_ascii=False, indent=1), encoding="utf-8")
    (HERE / "collab_groups.json").write_text(json.dumps(
        {"source": f"{SITE}/traits/collab/", "fetched": today,
         "note": "Each game one group is Collab, plus Sona. Collab activates at 3 and 5.",
         "groups": collab}, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"trait_stats.json: {len(stats)} traits" + (f", missing {missing}" if missing else ""))
    print(f"collab_groups.json: {len(collab)} groups" + (f", unknown names {sorted(unknown)}" if unknown else ""))
    no_cond = [n for n, u in unlocks.items() if not u["condition"]]
    print(f"unlocks.json: {len(unlocks)} unlock champions"
          + (f", no page for {no_page}" if no_page else "") + (f", no condition shown for {no_cond}" if no_cond else ""))


if __name__ == "__main__":
    main()
