"""Build set19.json from the saved TFTactics "Set 19 Update" page (index.html).

Usage: python parse_set.py [index.html] [set19.json]
"""
import html
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).parent


def text(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def parse(page):
    traits_part = page[page.find('id="Traits"'):page.find('id="Champions"')]
    champs_part = page[page.find('id="Champions"'):]

    traits = []
    unlock = {}
    for block in traits_part.split('<div class="set-trait">')[1:]:
        name = text(re.search(r'<h4 class="trait-name">(.*?)</h4>', block).group(1))
        bps = [int(n) for n in re.findall(r'<span class="trait-bonus-count">(\d+)</span>', block)]
        members = []
        for m in re.finditer(r'<a class="characters-item c(\d+) s19" href="/champions/[^/]+/">(.*?)</a>', block):
            champ = html.unescape(re.search(r'alt="([^"]+)"', m.group(2)).group(1))
            members.append(champ)
            unlock[champ] = "character-unlock" in m.group(2)
        traits.append({"name": name, "bps": bps, "members": members})

    champs = []
    for block in champs_part.split('<div class="set-champion">')[1:]:
        name = text(re.search(r'<h4 class="champion-name">(.*?)</h4>', block).group(1))
        cost = int(re.search(r'<div class="champion-cost-value">(\d+)</div>', block).group(1))
        line = text(re.search(r'<h5 class="champion-count">(.*?)</h5>', block).group(1))
        names = [t.strip() for t in re.split(r"\s+[^\w&\s\-]\s+", line)]
        champs.append({
            "name": name,
            "cost": cost,
            "traits": [t for t in names if t and t != "-"],
            "unlock": unlock.get(name, False),
        })
    return {"traits": traits, "champs": champs}


def main():
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "index.html"
    dst = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / "set19.json"
    data = parse(src.read_text(encoding="utf-8", errors="replace"))

    # The trait lists and the champion cards must agree.
    for t in data["traits"]:
        for champ in t["members"]:
            card = next((c for c in data["champs"] if c["name"] == champ), None)
            if card is None or t["name"] not in card["traits"]:
                print(f"warning: {champ} listed under {t['name']} but its card disagrees")

    dst.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(data['champs'])} champions, {len(data['traits'])} traits -> {dst}")


if __name__ == "__main__":
    main()
