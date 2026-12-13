"""Find TFT Set 19 Jazz boards with OR-Tools CP-SAT.

Jazz: "For each active trait (except uniques), your team gains bonus Health and Damage Amp."
The bonus per trait grows with the Jazz tier (2 / 3 / 4), so the default goal is the total
Jazz bonus: active non-unique traits x the per-trait value of the Jazz tier reached.
Boards can also be weighed against how often each champion shows up in the shop at your level.
"""
from __future__ import annotations

import json
import math
import time
from collections import Counter, defaultdict
from pathlib import Path

from ortools.sat.python import cp_model

DATA_FILE = Path(__file__).with_name("set19.json")

# Set 19 shop odds, % for costs 1-5, from https://tftraits.com/roll-odds/ (editable on the page).
DEFAULT_ODDS = {
    "7": [16, 30, 43, 10, 1],
    "8": [15, 20, 32, 30, 3],
    "9": [10, 17, 25, 33, 15],
    "10": [5, 10, 20, 40, 25],
}
# [Health %, Damage Amp %] per active trait at each Jazz tier, from https://tftraits.com/traits/jazz/
# (SeeMeta shows the same numbers). Editable on the page.
DEFAULT_JAZZ = {"2": [1.0, 1.0], "3": [1.5, 1.5], "4": [2.0, 1.75]}
# How much shop odds count against the score. "off" still breaks ties by shop odds.
WEIGHTS = {"off": 0.0, "low": 0.25, "med": 0.5, "high": 1.0}
# Bonus per active team-wide trait (team_traits.json), in fractions of one trait.
TEAM_BIAS = {"off": 0.0, "small": 0.1, "med": 0.25}
# Score lost per frontline or backline unit below the minimum, in fractions of one trait.
# "strong" costs more than any trait, so it acts as a requirement whenever one can be met.
BALANCE = {"off": 0.0, "light": 0.5, "strong": 3.0}
TIE_WEIGHT = 0.001
SCALE = 10_000          # CP-SAT needs integer coefficients
ITEM_SLOTS = 3
SHOP_SLOTS = 5
TWO_SLOT = {"Baron Nashor"}
BASES = ("Spatula", "Frying Pan")
MAX_SPARE = 3


def _load():
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    members = Counter(t for c in data["champs"] for t in c["traits"])
    # Collab looks unique (only Sona has it on paper), but each game a group of champions
    # becomes Collab too, so it's a real trait; the page says which champions are Collab.
    data["countable"] = [t["name"] for t in data["traits"] if members[t["name"]] > 1 or t["name"] == "Collab"]
    data["odds"] = DEFAULT_ODDS
    data["jazz"] = DEFAULT_JAZZ
    # Built by fetch_tftraits.py; only shown on the page, never used for scoring.
    data["traitStats"] = _optional("trait_stats.json", "traits")
    data["unlocks"] = _optional("unlocks.json", "champions")
    data["collabGroups"] = _optional("collab_groups.json", "groups")
    # Hand-kept list of traits that buff the whole team; nudges the score when the page asks.
    data["teamTraits"] = {t: q for t, q in _optional("team_traits.json", "traits").items()
                          if t in data["countable"]}
    # Which emblems a spare Spatula or Frying Pan makes, and the Tactician's items two of them make.
    recipes = _optional("emblems.json", "emblems")
    data["craft"] = {b: {t: {"item": e["item"], "component": e["component"]}
                         for t, e in sorted(recipes.items()) if e["base"] == b and t in data["countable"]}
                     for b in BASES}
    # Frontline / backline per champion (roles.json, from each champion's role and range).
    data["roles"] = _optional("roles.json", "champions")
    data["uncraftable"] = sorted(t for t, e in recipes.items() if not e["base"])
    data["tactician"] = {n: {"recipe": v["recipe"], "effect": v["effect"]}
                         for n, v in _optional("emblems.json", "tactician").items()}
    return data


def _optional(name, field):
    path = DATA_FILE.with_name(name)
    return json.loads(path.read_text(encoding="utf-8")).get(field, {}) if path.exists() else {}


DATA = _load()
BPS = {t["name"]: t["bps"] for t in DATA["traits"]}
COUNTABLE = DATA["countable"]
COUNTABLE_SET = set(COUNTABLE)
JAZZ_TIERS = BPS["Jazz"]
# Champions per shop tier that are in the shop from the start (7-costs share the 5-cost tier).
BASE_PER_TIER = Counter(min(c["cost"], 5) for c in DATA["champs"] if not c["unlock"])


def shop_chance(cost: int, odds_row: list[float]) -> float:
    """Chance that one shop of five slots shows this particular champion."""
    tier = min(cost, 5)
    p = max(odds_row[tier - 1], 0) / 100 / BASE_PER_TIER[tier]
    return max(1 - (1 - p) ** SHOP_SLOTS, 1e-6)


def default_lines(board: int) -> tuple[int, int]:
    """Minimum frontline and backline for a board size: 4 and 3 at nine units."""
    return round(board * 4 / 9), round(board / 3)


def jazz_tier(n: int) -> int:
    reached = [b for b in JAZZ_TIERS if b <= n]
    return reached[-1] if reached else 0


def _params(req: dict) -> dict:
    level = int(req.get("level", 9))
    crowns = max(0, min(int(req.get("crown") or 0), 5))   # Tactician's Crowns: +1 unit each
    odds = (req.get("odds") or {}).get(str(level)) or DEFAULT_ODDS[str(level)]
    jazz = {k: [float(v) for v in (req.get("jazzValues") or {}).get(k, d)] for k, d in DEFAULT_JAZZ.items()}
    weight = WEIGHTS.get(req.get("weight", "med"), 0.5)
    p = {
        "level": level,
        "crown": crowns,
        "board": level + crowns,
        "minJazz": int(req.get("minJazz", 2)),
        "goal": "traits" if req.get("goal") == "traits" else "jazz",
        "w": weight or TIE_WEIGHT,
        "team": TEAM_BIAS.get(req.get("teamBias", "small"), 0.1),
        "emblems": {t: int(k) for t, k in (req.get("emblems") or {}).items()
                    if t in COUNTABLE_SET and int(k) > 0},
        "jazz": jazz,
        "top": max(1, min(int(req.get("top", 10)), 25)),
        # Spare Spatulas and Frying Pans: the solver picks the emblem each one becomes, or with
        # "combine" may put two together into a Tactician's item for +1 unit.
        "spare": {"Spatula": max(0, min(int(req.get("spatula") or 0), MAX_SPARE)),
                  "Frying Pan": max(0, min(int(req.get("pan") or 0), MAX_SPARE))},
    }
    p["combine"] = bool(req.get("combine")) and sum(p["spare"].values()) >= 2
    p["balance"] = BALANCE.get(req.get("balance", "light"), 0.5)
    auto_front, auto_back = default_lines(p["board"])
    p["minFront"] = auto_front if req.get("minFront") in (None, "") else max(0, int(req["minFront"]))
    p["minBack"] = auto_back if req.get("minBack") in (None, "") else max(0, int(req["minBack"]))
    picks = req.get("picks") or {}
    collab = set(req.get("collab") or [])   # this game's Collab champions (Sona always is)
    info = {}
    for c in DATA["champs"]:
        ct = [t for t in c["traits"] if t in COUNTABLE_SET and t != "Collab"]
        if "Collab" in c["traits"] or c["name"] in collab:
            ct.append("Collab")
        info[c["name"]] = {
            **c,
            "ct": ct,
            "slots": 2 if c["name"] in TWO_SLOT else 1,
            "chance": shop_chance(c["cost"], odds),
            "line": DATA["roles"].get(c["name"], {}).get("line"),
        }
    p["locked"] = [info[n] for n, s in picks.items() if s == "in" and n in info]
    # Champions with no countable trait never add a trait, so they only go in when marked In.
    p["pool"] = [c for c in info.values()
                 if c["name"] not in picks and c["ct"] and (req.get("unlocks") or not c["unlock"])]
    p["free"] = p["board"] - sum(c["slots"] for c in p["locked"])
    if p["free"] < 0:
        p["error"] = f"Your must-include champions need {p['board'] - p['free']} slots, but the board has {p['board']}."
    elif len(p["pool"]) < p["free"]:
        p["error"] = f"Only {len(p['pool'])} champions are allowed for {p['free']} open slots. Allow more champions."
    return p


def _search(p, top_k, goal, jazz_lo, jazz_hi, should_stop, force=None):
    """Best boards, best first. Returns None if a newer request arrived.

    force: ("craft", trait) makes at least one of that emblem from a spare Spatula or Pan,
    ("tact", item) at least one of that Tactician's item, ("keep",) uses none of them.
    """
    locked, pool = p["locked"], p["pool"]
    m = cp_model.CpModel()
    x = {c["name"]: m.new_bool_var(c["name"]) for c in pool}

    # Spare Spatulas / Frying Pans: craft[t] emblems of trait t, tact[item] Tactician's items.
    craft, tact, uses = {}, {}, {b: [] for b in BASES}
    if p["combine"]:
        for name, info in DATA["tactician"].items():
            need = Counter(info["recipe"])
            hi = min(p["spare"].get(b, 0) // k for b, k in need.items())
            if hi:
                tact[name] = m.new_int_var(0, hi, f"make_{name}")
                for b, k in need.items():
                    uses[b].append(k * tact[name])
    for b in BASES:
        if p["spare"][b]:
            for t in DATA["craft"][b]:
                craft[t] = m.new_int_var(0, p["spare"][b], f"craft_{t}")
                uses[b].append(craft[t])
    for b, terms in uses.items():
        if terms:
            m.add(sum(terms) <= p["spare"][b])
    if force and force[0] == "craft":
        m.add(craft[force[1]] >= 1)
    elif force and force[0] == "tact":
        m.add(tact[force[1]] >= 1)
    elif force:
        for v in [*craft.values(), *tact.values()]:
            m.add(v == 0)
    extra = sum(tact.values())   # +1 unit per Tactician's item
    if x:
        m.add(sum(x.values()) == p["free"] + extra)

    # Champions with identical countable traits are interchangeable: always take the
    # easiest to find first, so each board is found once (the others are listed as swaps).
    groups = defaultdict(list)
    for c in pool:
        groups[tuple(sorted(c["ct"]))].append(c)
    for g in groups.values():
        g.sort(key=lambda c: (-c["chance"], c["cost"], c["name"]))
        for a, b in zip(g, g[1:]):
            m.add(x[b["name"]] <= x[a["name"]])

    counts = {}
    for t in COUNTABLE:
        n = m.new_int_var(0, 60, f"count_{t}")
        fixed = p["emblems"].get(t, 0) + sum(t in c["ct"] for c in locked)
        m.add(n == fixed + craft.get(t, 0) + sum(x[c["name"]] for c in pool if t in c["ct"]))
        counts[t] = n
    active = {}
    for t in COUNTABLE:
        a = m.new_bool_var(f"active_{t}")
        m.add(counts[t] >= BPS[t][0]).only_enforce_if(a)
        active[t] = a
    traits = m.new_int_var(0, len(COUNTABLE), "traits")
    m.add(traits == sum(active.values()))

    jc = counts["Jazz"]
    if jazz_lo > 0:
        m.add(jc >= jazz_lo)
    if jazz_hi is not None:
        m.add(jc <= jazz_hi)

    # Emblem holders: a champion can't use an emblem for a trait it already has,
    # holds at most one of each emblem and one Crown, and has three item slots (a Crown takes one).
    items = defaultdict(list)

    def holder(c, label):
        v = m.new_bool_var(f"{label}_{c['name']}")
        if c["name"] in x:
            m.add_implication(v, x[c["name"]])
        items[c["name"]].append(v)
        return v

    for t in sorted(p["emblems"]):
        m.add(sum(holder(c, t) for c in locked + pool if t not in c["ct"])
              == p["emblems"].get(t, 0) + craft.get(t, 0))
    # Emblems only crafted here just need enough champions without the trait. Per-champion
    # holders for all 16 craftable traits made solves twice as slow for the same boards; item
    # slots can't run out with a handful of spares spread over 7+ champions.
    for t in sorted(set(craft) - set(p["emblems"])):
        m.add(craft[t] <= sum(t not in c["ct"] for c in locked)
              + sum(x[c["name"]] for c in pool if t not in c["ct"]))
    if p["crown"] or tact:   # Crowns you hold plus any Tactician's item made here
        m.add(sum(holder(c, "crown") for c in locked + pool) == p["crown"] + extra)
    for vs in items.values():
        if len(vs) > ITEM_SLOTS:
            m.add(sum(vs) <= ITEM_SLOTS)

    if goal == "jazz":
        # Score in "Jazz 2 traits": a trait at Jazz 4 is worth (2 + 1.75) / (1 + 1) of one at Jazz 2.
        base = sum(p["jazz"]["2"]) or 1
        on, terms = [], []
        for tier in JAZZ_TIERS:
            b = m.new_bool_var(f"jazz_{tier}")
            m.add(jc >= tier).only_enforce_if(b)
            v = m.new_int_var(0, len(COUNTABLE), f"value_{tier}")
            m.add(v <= traits)
            m.add(v <= len(COUNTABLE) * b)
            on.append(b)
            terms.append(round(SCALE * sum(p["jazz"][str(tier)]) / base) * v)
        m.add(sum(on) <= 1)
        score = sum(terms)
    else:
        score = SCALE * traits
    if p["team"]:   # small nudge toward traits that buff the whole team
        score += round(SCALE * p["team"]) * sum(active[t] for t in DATA["teamTraits"])
    if p["balance"]:   # score lost per frontline / backline unit below the minimum
        for ln, need in (("front", p["minFront"]), ("back", p["minBack"])):
            if need:
                short = m.new_int_var(0, need, f"short_{ln}")
                m.add(short >= need - sum(c["line"] == ln for c in locked)
                      - sum(x[c["name"]] for c in pool if c["line"] == ln))
                score -= round(SCALE * p["balance"]) * short
    # A spare item is only spent when it helps (-1 is far below any trait or shop-odds term).
    m.maximize(score + sum(round(SCALE * p["w"] * math.log(c["chance"])) * x[c["name"]] for c in pool)
               - sum(craft.values()) - extra)

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 8
    solver.parameters.max_time_in_seconds = 10
    boards = []
    for _ in range(top_k):
        if should_stop():
            return None
        status = solver.solve(m)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            break
        chosen = [c for c in pool if solver.value(x[c["name"]])]
        made = {"craft": {t: solver.value(v) for t, v in craft.items() if solver.value(v)},
                "tact": {n: solver.value(v) for n, v in tact.items() if solver.value(v)}}
        board = describe(p, chosen, groups, status == cp_model.OPTIMAL, made)
        board["score"] = round(solver.objective_value / SCALE, 4)
        boards.append(board)
        if not chosen:
            break
        m.add(sum(x[c["name"]] for c in chosen) <= len(chosen) - 1)   # find a different board next
    return boards


def solve(req: dict, should_stop=lambda: False) -> dict:
    t0 = time.perf_counter()
    p = _params(req)
    if "error" in p:
        return {"error": p["error"]}
    boards = _search(p, p["top"], p["goal"], p["minJazz"], None, should_stop)
    if boards is None:
        return {"stale": True}
    if not boards:
        return {"error": "No board fits these settings. Try a lower Jazz tier or allow more champions."}

    # Best board at exactly each Jazz tier, for the Jazz 2 vs 3 vs 4 comparison.
    compare = []
    for i, tier in enumerate(JAZZ_TIERS):
        hi = JAZZ_TIERS[i + 1] - 1 if i + 1 < len(JAZZ_TIERS) else None
        best = _search(p, 1, p["goal"], tier, hi, should_stop)   # same ranking as the boards
        if best is None:
            return {"stale": True}
        compare.append({"tier": tier, "board": best[0] if best else None})

    crafts = _rank_crafts(p, should_stop)
    if crafts is None:
        return {"stale": True}
    return {"boards": boards, "compare": compare, "crafts": crafts, "board": p["board"],
            "proven": boards[0]["proven"], "ms": round((time.perf_counter() - t0) * 1000)}


def _rank_crafts(p, should_stop):
    """Best board for each thing a spare Spatula / Frying Pan can become, best first.

    One solve per option, with that option forced in, plus one that keeps them all unused.
    """
    if not any(p["spare"].values()):
        return []
    options = [("craft", t, b) for b in BASES if p["spare"][b] for t in DATA["craft"][b]]
    if p["combine"]:
        options += [("tact", n, None) for n, v in DATA["tactician"].items()
                    if all(p["spare"][b] >= k for b, k in Counter(v["recipe"]).items())]
    rows = []
    for kind, name, base in options + [("keep", None, None)]:
        best = _search(p, 1, p["goal"], p["minJazz"], None, should_stop,
                       force=(kind, name) if name else (kind,))
        if best is None:
            return None
        row = {"kind": kind, "name": name, "base": base, "board": best[0] if best else None}
        if kind == "craft":
            row.update(DATA["craft"][base][name])
        elif kind == "tact":
            row["recipe"] = DATA["tactician"][name]["recipe"]
        rows.append(row)
    rows.sort(key=lambda r: -(r["board"]["score"] if r["board"] else -1e9))
    return rows


def describe(p, chosen, groups, proven, made=None):
    made = made or {"craft": {}, "tact": {}}
    emblems = Counter(p["emblems"]) + Counter(made["craft"])   # emblems held + crafted
    locked = p["locked"]
    units = locked + chosen
    counts = Counter(emblems)
    for u in units:
        counts.update(u["ct"])
    active = [{"t": t, "n": counts[t], "emb": emblems.get(t, 0)}
              for t in COUNTABLE if counts[t] >= BPS[t][0]]
    near = [{"t": t, "n": counts[t], "need": BPS[t][0]}
            for t in COUNTABLE if 0 < counts[t] < BPS[t][0]]
    tier = jazz_tier(counts["Jazz"])
    hp, amp = (p["jazz"][str(tier)] if tier else (0, 0))
    names = {u["name"] for u in units}
    swaps = []
    for c in chosen:
        alt = [o["name"] for o in groups[tuple(sorted(c["ct"]))] if o["name"] not in names]
        if alt:
            swaps.append({"from": c["name"], "to": alt})
    locked_names = {c["name"] for c in locked}
    units = sorted(units, key=lambda u: (u["cost"], u["name"]))
    return {
        "traits": len(active),
        "jazz": counts["Jazz"],
        "tier": tier,
        "hp": round(hp * len(active), 2),
        "amp": round(amp * len(active), 2),
        "gold": sum(u["cost"] for u in units),
        "shop": sum(u["chance"] for u in units) / len(units),
        "proven": proven,
        "units": [{"name": u["name"], "cost": u["cost"], "unlock": u["unlock"], "line": u["line"],
                   "chance": u["chance"], "locked": u["name"] in locked_names} for u in units],
        "active": active,
        "team": [a["t"] for a in active if a["t"] in DATA["teamTraits"]],
        "near": near,
        "unique": sorted({t for u in units for t in u["traits"] if t not in COUNTABLE_SET}),
        "emblemsNotOn": {t: [u["name"] for u in units if t in u["ct"]] for t in emblems},
        "swaps": swaps,
        "size": sum(u["slots"] for u in units),
        "front": sum(u["line"] == "front" for u in units),
        "back": sum(u["line"] == "back" for u in units),
        "minFront": p["minFront"],
        "minBack": p["minBack"],
        "made": _made(p, units, counts, made),
    }


def _made(p, units, counts, made):
    """What to make from the spare Spatulas / Frying Pans, with other emblems that keep the
    same trait count on these units (Jazz can't be crafted, so the Jazz tier never moves)."""
    def value(cnt):
        return sum(cnt[t] >= BPS[t][0] for t in COUNTABLE)

    def holders(t, cnt):   # champions that could hold one more emblem of t
        return sum(t not in u["ct"] for u in units) - (cnt[t] - sum(t in u["ct"] for u in units))

    out, base_value = [], value(counts)
    for t, k in made["craft"].items():
        b = next(b for b in BASES if t in DATA["craft"][b])
        alts = []
        for t2 in DATA["craft"][b]:
            if t2 == t:
                continue
            cnt = counts.copy()
            cnt[t] -= 1
            cnt[t2] += 1
            if holders(t2, cnt) >= 0 and value(cnt) >= base_value:
                alts.append(t2)
        out.append({"kind": "emblem", "base": b, "trait": t, "count": k, "item": DATA["craft"][b][t]["item"],
                    "component": DATA["craft"][b][t]["component"], "alts": alts})
    for name, k in made["tact"].items():
        out.append({"kind": "tact", "item": name, "count": k, "recipe": DATA["tactician"][name]["recipe"]})
    used = Counter()
    for t, k in made["craft"].items():
        used[next(b for b in BASES if t in DATA["craft"][b])] += k
    for name, k in made["tact"].items():
        for b in DATA["tactician"][name]["recipe"]:
            used[b] += k
    return {"items": out, "left": {b: p["spare"][b] - used[b] for b in BASES if p["spare"][b] - used[b] > 0}}


if __name__ == "__main__":
    import sys
    req = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
    req.setdefault("emblems", {"Juggernaut": 1, "Bodyguard": 1, "Jazz": 1})
    out = solve(req)
    if "error" in out:
        sys.exit(out["error"])
    print(f"{out['ms']} ms, best board proven optimal: {out['proven']}")
    for b in out["boards"]:
        print(f"{b['traits']} traits | Jazz {b['jazz']} | +{b['hp']}% HP +{b['amp']}% amp | {b['gold']}g | "
              f"shop {b['shop']:.1%} | " + ", ".join(u["name"] for u in b["units"]))
    print("Jazz tier comparison:")
    for row in out["compare"]:
        b = row["board"]
        print(f"  Jazz {row['tier']}: " + (f"{b['traits']} traits, +{b['hp']}% HP, +{b['amp']}% amp | "
                                          + ", ".join(u["name"] for u in b["units"]) if b else "not reachable"))
