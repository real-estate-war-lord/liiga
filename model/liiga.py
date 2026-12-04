"""Liiga-malli V2 (GitHub-putki).

Hakee kauden ottelut liiga.fi:n rajapinnasta, sovittaa voimaluvut, laskee
ottelutodennäköisyydet, simuloi loppukauden ja kirjoittaa data/latest.json.

    python3 model/liiga.py                      # hae rajapinnasta
    python3 model/liiga.py --games tiedosto.json --no-stats   # testiajo ilman verkkoa

Ennustekerros on sama kuin alkuperäisessä V2:ssa (kertoimet alla). Voimaluvut
on sovitettu uudelleen: 50 % maalit + 50 % xG, harjaregressio (lambda 40),
edellinen kausi lähtötasona painolla (10/(10+n))^2. Kalibroitu V2:n lukuihin
24.11.2026 (RMSE 0,004 log-yksikköä).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
import time
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
HEL = ZoneInfo("Europe/Helsinki")
SEASON = 2027
API = "https://liiga.fi/api/v2"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"

# ---- V2:n parametrit (sovitettu kausilla 2015–2026). Ne ovat päivittäisen kalibroinnin lähtötaso (priori):
# joka ajossa kotietu, 1X2-kalibrointi ja jatkoaikaosuus sovitetaan uudelleen kuluvalla kaudella kutistaen kohti
# näitä arvoja, ja uudet arvot otetaan käyttöön vain, jos ne olisivat olleet kaudella walk-forward-testissä
# vähintään yhtä hyviä kuin kiinteät V2-arvot (ks. recalibrate()).
V2 = dict(home=1.11, cut_a=-0.484, cut_h=0.500, slope=0.8046, p_ja=0.584, ot_a=-0.142, ot_b=0.8353)
PRIOR_SD = dict(cut_a=0.15, cut_h=0.15, slope=0.15)   # 1X2-kalibroinnin priorin hajonta
HOME_PRIOR_GOALS = 400     # kotiedun priorin vahvuus maaleina
PJA_PRIOR_N = 200          # jatkoaikaosuuden priorin vahvuus tasapeleinä
MIN_CAL_GAMES = 40         # kalibrointia ei tehdä ennen tätä
GOAL_WEIGHT = 0.5          # maalien osuus tavoitteesta, loppu xG
RIDGE = 40.0
P = dict(V2)               # käytössä olevat parametrit; main() päivittää
GK_SHRINK = 19             # maalivahdin pitkän aikavälin tason kutistus
N_SIMS = 20000
CACHE_V = 2                # ottelutilastojen välimuistin versio; nosta, kun compact_stats muuttuu
MODEL = "V2"

sig = lambda x: 1 / (1 + math.exp(-x))


# ---------------------------------------------------------------- haku
def get_json(url: str, tries: int = 3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            if i == tries - 1:
                raise
            time.sleep(2 + 3 * i)


def local_date(iso: str) -> str:
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(HEL).date().isoformat()


def parse_games(raw: list) -> list[dict]:
    out = []
    for x in raw:
        if x.get("serie") not in (None, "RUNKOSARJA"):
            continue
        h, a = x["homeTeam"], x["awayTeam"]
        reg = [p for p in x.get("periods", []) if p["category"] == "NORMAL"]
        ft = x.get("finishedType", "")
        ot = "REG" if "REGULAR" in ft else "OT" if "EXTENDED" in ft else "SO" if "WINNING_SHOT" in ft else ""
        ge = x.get("gamblingEvent") or {}
        odds = None
        if ge.get("homeTeamOdds") and ge.get("tieOdds") and ge.get("awayTeamOdds"):
            odds = [ge["homeTeamOdds"] / 100, ge["tieOdds"] / 100, ge["awayTeamOdds"] / 100]
        en = lambda t: sum("TM" in (e.get("goalTypes") or []) for e in t.get("goalEvents", []))
        out.append(dict(
            id=x["id"], date=local_date(x["start"]), start=x["start"], home=h["teamName"], away=a["teamName"],
            ended=bool(x.get("ended")), started=bool(x.get("started")), ot=ot,
            hg=h.get("goals", 0), ag=a.get("goals", 0),
            hg60=sum(p["homeTeamGoals"] for p in reg), ag60=sum(p["awayTeamGoals"] for p in reg),
            xh=h.get("expectedGoals"), xa=a.get("expectedGoals"),
            pph=h.get("powerplayInstances", 0), ppgh=h.get("powerplayGoals", 0),
            ppa=a.get("powerplayInstances", 0), ppga=a.get("powerplayGoals", 0),
            enh=en(h), ena=en(a), sec=x.get("gameTime", 0), odds=odds,
        ))
    out.sort(key=lambda g: (g["start"], g["home"]))
    return out


# ---------------------------------------------------------------- voimaluvut
def fit(games: list[dict], teams: list[str], w: float = GOAL_WEIGHT, lam: float = RIDGE, iters: int = 80,
        home: float | None = None, est_home: bool = False):
    """Poisson-tyyppinen hyökkäys/puolustus-sovitus tavoitteeseen w*maalit + (1-w)*xG (60 min).

    est_home: kotietu sovitetaan samalla, harjaregressiolla kohti arvoa `home` (priori HOME_PRIOR_GOALS maalia)."""
    home = home or P["home"]
    idx = {t: i for i, t in enumerate(teams)}
    n = len(teams)
    if not games:
        return math.log(2.6), dict.fromkeys(teams, 0.0), dict.fromkeys(teams, 0.0), home
    H = np.array([idx[g["home"]] for g in games])
    A = np.array([idx[g["away"]] for g in games])
    yh = np.array([w * g["hg60"] + (1 - w) * g["xh"] for g in games])
    ya = np.array([w * g["ag60"] + (1 - w) * g["xa"] for g in games])
    att, de = np.zeros(n), np.zeros(n)
    lh0 = lh = math.log(home)
    c = math.log((yh.sum() / home + ya.sum()) / (2 * len(games)))
    for _ in range(iters):
        mh, ma = np.exp(c + lh + att[H] - de[A]), np.exp(c + att[A] - de[H])
        ga = np.bincount(H, yh - mh, n) + np.bincount(A, ya - ma, n) - lam * att
        ha = np.bincount(H, mh, n) + np.bincount(A, ma, n) + lam
        gd = -np.bincount(A, yh - mh, n) - np.bincount(H, ya - ma, n) - lam * de
        hd = np.bincount(A, mh, n) + np.bincount(H, ma, n) + lam
        att += 0.7 * ga / ha
        de += 0.7 * gd / hd
        att -= att.mean()
        de -= de.mean()
        if est_home:
            mh = np.exp(c + lh + att[H] - de[A])
            lh += 0.7 * ((yh - mh).sum() - HOME_PRIOR_GOALS * (lh - lh0)) / (mh.sum() + HOME_PRIOR_GOALS)
        mh, ma = np.exp(c + lh + att[H] - de[A]), np.exp(c + att[A] - de[H])
        c += math.log((yh.sum() + ya.sum()) / (mh.sum() + ma.sum()))
    return float(c), dict(zip(teams, att.tolist())), dict(zip(teams, de.tolist())), math.exp(lh)


def ratings(played: list[dict], teams: list[str], prior: dict, home: float | None = None, est_home: bool = False) -> dict:
    """Kuluvan kauden sovitus + edellinen kausi lähtötasona painolla (10/(10+n))^2."""
    c, att, de, hm = fit(played, teams, home=home, est_home=est_home)
    gp = dict.fromkeys(teams, 0)
    for g in played:
        gp[g["home"]] += 1
        gp[g["away"]] += 1
    k = {t: (10 / (10 + gp[t])) ** 2 for t in teams}
    kbar = sum(k.values()) / len(teams)
    return dict(
        c=(1 - kbar) * c + kbar * prior["c"],
        att={t: (1 - k[t]) * att[t] + k[t] * prior["att"].get(t, 0.0) for t in teams},
        de={t: (1 - k[t]) * de[t] + k[t] * prior["def"].get(t, 0.0) for t in teams},
        prior_weight=kbar, home=hm,
    )


def predict(R: dict, home: str, away: str, Q: dict | None = None) -> dict:
    Q = Q or P
    xh = math.exp(R["c"] + math.log(R.get("home", Q["home"])) + R["att"][home] - R["de"][away])
    xa = math.exp(R["c"] + R["att"][away] - R["de"][home])
    d = xh - xa
    pA = sig(Q["cut_a"] - Q["slope"] * d)
    pH = 1 - sig(Q["cut_h"] - Q["slope"] * d)
    pT = 1 - pA - pH
    q = (1 - Q["p_ja"]) / 2 + Q["p_ja"] * sig(Q["ot_a"] + Q["ot_b"] * d)
    return dict(pH=round(pH, 4), pT=round(pT, 4), pA=round(pA, 4), p_home_final=round(pH + pT * q, 4),
                xg_h=round(xh, 2), xg_a=round(xa, 2), _q=q)


# ---------------------------------------------------------------- ottelukohtaiset tilastot (kokoonpano, maalivahdit)
def compact_stats(stats: dict, detail: dict) -> dict:
    names = {p["id"]: p.get("lastName", "") for k in ("homeTeamPlayers", "awayTeamPlayers") for p in detail.get(k, [])}
    lines = {p["id"]: p.get("line") for k in ("homeTeamPlayers", "awayTeamPlayers") for p in detail.get(k, []) if p.get("role") == "GOALIE"}
    out = {}
    for side in ("homeTeam", "awayTeam"):
        sk, gk, pen = {}, {}, 0
        for per in stats.get(side, []):
            pen += sum(per.get(k) or 0 for k in ("twoMinutePenalties", "fiveMinutePenalties", "tenMinutePenalties", "twentyMinutePenalties"))
            for p in per.get("periodPlayerStats", []):
                s = sk.setdefault(str(p["playerId"]), [0, 0])
                s[0] += p["period"].get("points") or 0
                s[1] += p["period"].get("timeofice") or 0
            for p in per.get("goaliePeriodStats", []):
                s = gk.setdefault(str(p["playerId"]), dict(name=names.get(p["playerId"], ""), line=lines.get(p["playerId"]), toi=0, toi1=0, ga=0, xga=0.0))
                toi = p["period"].get("timeofice") or 0
                s["toi"] += toi
                if per.get("period") == 1:
                    s["toi1"] += toi
                s["ga"] += p["period"].get("goalsAllowed") or 0
                s["xga"] += p.get("expectedGoalsAgainst") or 0.0
        out["h" if side == "homeTeam" else "a"] = dict(
            sk={k: v[0] for k, v in sk.items() if v[1] > 0},
            gk={k: {**v, "xga": round(v["xga"], 2)} for k, v in gk.items() if v["toi"] > 0},
            pen=pen,
        )
    return out


def update_stats_cache(games: list[dict], path: Path, limit: int = 400) -> dict:
    cache = json.loads(path.read_text()) if path.exists() else {}
    if cache.get("_v") != CACHE_V:
        cache = {"_v": CACHE_V}
    todo = [g for g in games if g["ended"] and str(g["id"]) not in cache][:limit]
    for i, g in enumerate(todo):
        try:
            st = get_json(f"{API}/games/stats/{SEASON}/{g['id']}")
            de = get_json(f"{API}/games/{SEASON}/{g['id']}")
            cache[str(g["id"])] = compact_stats(st, de)
        except Exception as e:  # noqa: BLE001
            print(f"  tilastot puuttuvat ottelusta {g['id']}: {e}", file=sys.stderr)
        time.sleep(0.15)
    if todo:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")))
        print(f"  ottelutilastot: {len(todo)} uutta, yhteensä {len(cache)}")
    return cache


def lineup_and_goalies(played: list[dict], cache: dict, gk_bias: float):
    """Kokoonpanon vahvuus = ottelussa pelanneiden kenttäpelaajien pisteet/ottelu (kauden tähänastinen taso) summattuna.

    Jokainen ottelu mitataan samalla, tämänhetkisellä pistetasolla, jotta alkukauden ottelut eivät näytä heikommilta
    vain siksi, että pisteitä ei ollut vielä kertynyt. Maalivahdin luvut lasketaan vain hänen aloittamistaan otteluista.
    """
    pts, gms = {}, {}
    for g in played:
        c = cache.get(str(g["id"]))
        for side in ("h", "a"):
            for p, v in (c[side]["sk"] if c else {}).items():
                pts[p] = pts.get(p, 0) + v
                gms[p] = gms.get(p, 0) + 1
    ppg = {p: (pts[p] + 0.4 * 5) / (gms[p] + 5) for p in gms}  # kutistus kohti sarjan keskitasoa: muutaman ottelun otos ei heiluta
    lin, pen, G, tstarts = {}, {}, {}, {}
    for g in played:
        c = cache.get(str(g["id"]))
        if not c:
            continue
        for side, team, opp in (("h", g["home"], "a"), ("a", g["away"], "h")):
            s = c[side]
            lin.setdefault(team, []).append(sum(ppg.get(p, 0) for p in s["sk"]))
            pp = pen.setdefault(team, [0, 0, 0])
            pp[0] += s["pen"]
            pp[1] += c[opp]["pen"]
            pp[2] += 1
            if not s["gk"]:
                continue
            first = [kv for kv in s["gk"].items() if kv[1].get("line") == 1]
            pid, v = first[0] if len(first) == 1 else max(s["gk"].items(), key=lambda kv: (kv[1]["toi1"], kv[1]["toi"]))
            tstarts[team] = tstarts.get(team, 0) + 1
            r = G.setdefault((team, pid), dict(team=team, name=v["name"], starts=0, ga=0.0, xga=0.0, pulled=0.0, last="", w=0.0))
            r["starts"] += 1
            r["ga"] += v["ga"]
            r["xga"] += v["xga"]
            r["w"] += v["toi"] / 3600
            r["last"] = g["date"]
            if len(s["gk"]) > 1 and v["toi"] < 3300:
                r["pulled"] += 1
    goalies = []
    if G:  # sarjan keskitaso aloittajien omasta peliajasta, jolloin ylijäämien summa on nolla
        gk_bias = sum(r["xga"] - r["ga"] for r in G.values()) / max(sum(r["w"] for r in G.values()), 1)
    for (team, _), r in G.items():
        gsax = r["xga"] - r["ga"] - gk_bias * r["w"]
        pg = gsax / r["starts"]
        goalies.append(dict(team=team, starts=r["starts"], ga=r["ga"], xga=round(r["xga"], 1), pulled=r["pulled"], last=r["last"],
                            gsax=round(gsax, 2), gsax_pg=round(pg, 2), name=r["name"],
                            q=round(pg * r["starts"] / (r["starts"] + GK_SHRINK), 4),
                            team_starts=tstarts[team], share=round(r["starts"] / tstarts[team], 3)))
    return lin, pen, goalies, gk_bias


# ---------------------------------------------------------------- joukkuetaulukko
def team_table(played: list[dict], teams: list[str]) -> dict:
    T = {t: dict(team=t, gp=0, pts=0, w=0, otw=0, otl=0, l=0, gf=0.0, ga=0.0, xgf=0.0, xga=0.0, ppg=0, ppi=0,
                 _oppg=0, _oppi=0, en_for=0, en_against=0, _form=[], _xs=[]) for t in teams}
    for g in played:
        for me, op, gf, ga, xf, xa, ppg, ppi, oppg, oppi, enf, ena in (
            (g["home"], g["away"], g["hg"], g["ag"], g["xh"], g["xa"], g["ppgh"], g["pph"], g["ppga"], g["ppa"], g["enh"], g["ena"]),
            (g["away"], g["home"], g["ag"], g["hg"], g["xa"], g["xh"], g["ppga"], g["ppa"], g["ppgh"], g["pph"], g["ena"], g["enh"]),
        ):
            t = T[me]
            t["gp"] += 1
            t["gf"] += gf
            t["ga"] += ga
            t["xgf"] += xf
            t["xga"] += xa
            t["ppg"] += ppg
            t["ppi"] += ppi
            t["_oppg"] += oppg
            t["_oppi"] += oppi
            t["en_for"] += enf
            t["en_against"] += ena
            win, reg = gf > ga, g["ot"] == "REG"
            t["pts"] += 3 if win and reg else 2 if win else 0 if reg else 1
            t["w" if win and reg else "otw" if win else "l" if reg else "otl"] += 1
            t["_form"].append("V" if win else "H")
            t["_xs"].append((xf, xa))
    for t in T.values():
        gp = max(t["gp"], 1)
        t["xg_share"] = round(t["xgf"] / max(t["xgf"] + t["xga"], 1e-9), 4)
        t["g_share"] = round(t["gf"] / max(t["gf"] + t["ga"], 1e-9), 4)
        t["pp"] = round(t["ppg"] / max(t["ppi"], 1), 4)
        t["pk"] = round(1 - t["_oppg"] / max(t["_oppi"], 1), 4)
        t["pen_pg"] = round(t["_oppi"] / gp, 2)
        t["pend_pg"] = round(t["ppi"] / gp, 2)
        t["form"] = "".join(t["_form"][-5:])
        xs = t["_xs"]
        t["xg_roll"] = [round(sum(a for a, _ in xs[max(0, i - 4):i + 1]) / max(sum(a + b for a, b in xs[max(0, i - 4):i + 1]), 1e-9), 3)
                        for i in range(len(xs))]
        t["xgf"], t["xga"] = round(t["xgf"], 1), round(t["xga"], 1)
    order = sorted(T.values(), key=lambda t: (-t["pts"], -(t["gf"] - t["ga"]), -t["gf"], t["team"]))
    for i, t in enumerate(order):
        t["pos"] = i + 1
    return T


# ---------------------------------------------------------------- kausisimulaatio
def simulate(T: dict, upcoming: list[dict], teams: list[str], seed: int) -> list[dict]:
    rng = np.random.default_rng(seed)
    idx = {t: i for i, t in enumerate(teams)}
    n = len(teams)
    pts = np.tile(np.array([T[t]["pts"] for t in teams], dtype=float), (N_SIMS, 1))
    for g in upcoming:
        u = rng.random(N_SIMS)
        v = rng.random(N_SIMS)
        hw = u < g["pH"]
        aw = u >= g["pH"] + g["pT"]
        tie = ~hw & ~aw
        hot = tie & (v < g["_q"])
        aot = tie & ~hot
        pts[:, idx[g["home"]]] += 3 * hw + 2 * hot + 1 * aot
        pts[:, idx[g["away"]]] += 3 * aw + 2 * aot + 1 * hot
    rank = (-(pts + rng.random(pts.shape) * 0.5)).argsort(axis=1).argsort(axis=1) + 1
    out = []
    for t in teams:
        i = idx[t]
        r, p = rank[:, i], pts[:, i]
        out.append(dict(team=t, pts_now=float(T[t]["pts"]), gp=float(T[t]["gp"]), exp_pts=round(float(p.mean()), 3),
                        p10=float(np.percentile(p, 10)), p90=float(np.percentile(p, 90)), exp_rank=round(float(r.mean()), 3),
                        p_first=round(float((r == 1).mean()), 4), p_top4=round(float((r <= 4).mean()), 4),
                        p_top12=round(float((r <= 12).mean()), 4),
                        p_releg_series=round(float(((r > 12) & (r < n)).mean()), 4), p_last=round(float((r == n).mean()), 4),
                        rank_dist=[round(float((r == k).mean()), 4) for k in range(1, n + 1)]))
    out.sort(key=lambda s: -s["exp_pts"])
    return out


# ---------------------------------------------------------------- huomiot
def pct(x: float) -> str:
    return f"{round(x * 100)} %"


def build_alerts(upcoming, T, sim, goalies, today: str) -> list[dict]:
    al = []
    horizon = (dt.date.fromisoformat(today) + dt.timedelta(days=2)).isoformat()
    for g in upcoming:
        if not g.get("mkt") or g["date"] > horizon:
            continue
        cand = [(g["pH"] - g["mkt"][0], 0, g["home"]), (g["pA"] - g["mkt"][2], 2, g["away"])]
        d, j, team = max(cand, key=lambda c: abs(c[0]))
        if abs(d) < 0.04:
            continue
        pm = (g["pH"], g["pT"], g["pA"])[j]
        ev = g["ev"][j]
        al.append(dict(id=f"mkt-{g['date']}-{g['home']}", lv="crit" if abs(d) >= 0.07 else "warn", cat="Malli vs. markkina",
                       title=f"{g['home']}–{g['away']}: malli ja markkina eri mieltä",
                       num=f"{d * 100:+.0f} pp", numL=f"{team} voittaa 60 min",
                       text=f"Malli antaa lopputulokselle \"{team} voittaa 60 min\" {pct(pm)}, markkina (marginaali poistettu) {pct(g['mkt'][j])}. "
                            f"Kerroin {g['odds'][j]:.2f}, odotusarvo {ev * 100:+.0f} %. Tarkista kokoonpanot ja maalivahdit ennen tulkintaa.",
                       date=g["date"]))
    for t in sorted(T.values(), key=lambda t: t["team"]):
        if t.get("last_lin_dev") is not None and t["last_lin_dev"] <= -0.6:
            al.append(dict(id=f"lin-{t['team']}", lv="warn", cat="Kokoonpano",
                           title=f"{t['team']}: viime ottelun kokoonpano selvästi normaalia heikompi",
                           num=f"{t['last_lin_dev']:+.1f}", numL="pistevahvuus vs. kauden ka.",
                           text="Pisteitä tekeviä pelaajia puuttui. Kokoonpano on mallin ainoa ottelukohtainen lisätekijä, joka parantaa ennusteita testeissä. "
                                "Jos poissaolot jatkuvat, joukkueen todennäköisyydet ovat liian korkeat."))
    for t in sorted(T.values(), key=lambda t: t["team"]):
        d = t["g_share"] - t["xg_share"]
        if abs(d) >= 0.07 and t["gp"] >= 10:
            over = d > 0
            al.append(dict(id=f"pdo-{t['team']}", lv="warn", cat="Tuuri vs. taso",
                           title=f"{t['team']}: maalit {'yli' if over else 'ali'} xG-tason", num=f"{d * 100:+.0f} pp",
                           numL="maaliosuus − xG-osuus",
                           text=f"Maaliosuus {pct(t['g_share'])} mutta xG-osuus {pct(t['xg_share'])}. Viimeistely- ja torjuntaylijäämä ei historiallisesti pysy (r ≈ 0,1), "
                                f"joten {'tuloskunto todennäköisesti heikkenee' if over else 'tulokset todennäköisesti paranevat'}."))
    for g in sorted(goalies, key=lambda g: g["name"]):
        if g["starts"] >= 10 and abs(g["gsax_pg"]) >= 0.8:
            good = g["gsax_pg"] > 0
            al.append(dict(id=f"gk-{g['name']}-{g['team']}", lv="info", cat="Maalivahdit",
                           title=f"{g['name']} ({g['team']}): poikkeuksellisen {'hyvä' if good else 'heikko'} torjuntavire",
                           num=f"{g['gsax_pg']:+.2f}", numL="maalia/ottelu vs. xG",
                           text=f"{g['starts']} aloitusta, torjuntaylijäämä {g['gsax']:+.1f} maalia sarjan keskitasoon verrattuna. Maalivahdin vire ei testeissä "
                                "ennustanut tulevia tuloksia joukkueen tason yli, joten tämä on seurattava ilmiö eikä mallitekijä."))
    for s in sorted(sim, key=lambda s: s["team"]):
        if 0.35 <= s["p_top12"] <= 0.65:
            al.append(dict(id=f"race-{s['team']}", lv="info", cat="Sarjatilanne", title=f"{s['team']}: pudotuspelipaikka vaakalaudalla",
                           num=pct(s["p_top12"]), numL="pudotuspelit",
                           text=f"Odotetut pisteet {round(s['exp_pts'])}. Joukkue on simulaatiossa sijoilla 12–13 rajan tuntumassa."))
    order = {"crit": 0, "warn": 1, "info": 2}
    al.sort(key=lambda a: order[a["lv"]])
    return al


# ---------------------------------------------------------------- valintaloki
def update_picks(picks: list[dict], games: list[dict], up_by_key: dict, now: dt.datetime) -> list[dict]:
    """Ennakkorekisteröinti: päivän otteluista kirjataan paras odotusarvo ennen alkua. Ratkenneet kuitataan 60 min tuloksella."""
    by_id = {p["id"]: p for p in picks}
    today = now.astimezone(HEL).date().isoformat()
    slug = lambda s: s.replace("ä", "a").replace("ö", "o").replace("Ä", "A").replace("Ö", "O").replace("-", "")
    for g in games:
        pid = f"{g['date']}-{slug(g['home'])}-{slug(g['away'])}"
        key = (g["date"], g["home"], g["away"])
        if g["date"] == today and not g["started"] and pid not in by_id and key in up_by_key:
            u = up_by_key[key]
            p = dict(id=pid, date=g["date"], home=g["home"], away=g["away"], model=MODEL, registered=now.astimezone(HEL).strftime("%Y-%m-%dT%H:%M%z"),
                     pick=None, pickLabel=None, odds=None, p_model=None, p_market=None, ev=None, result=None, score=None)
            if u.get("ev"):
                j = max(range(3), key=lambda i: u["ev"][i])
                if u["ev"][j] > 0:
                    p.update(pick="1X2"[j], pickLabel=f"{[g['home'], 'Tasapeli', g['away']][j]} ({'1X2'[j]})", odds=u["odds"][j],
                             p_model=round((u["pH"], u["pT"], u["pA"])[j], 3), p_market=round(u["mkt"][j], 3), ev=round(u["ev"][j], 3))
            picks.append(p)
            by_id[pid] = p
        if g["ended"] and pid in by_id and by_id[pid].get("score") is None:
            p = by_id[pid]
            tail = "" if g["ot"] == "REG" else f" {'ja' if g['ot'] == 'OT' else 'vl'} (60 min {g['hg60']}–{g['ag60']})"
            p["score"] = f"{g['hg']}–{g['ag']}{tail}"
            if p.get("pick"):
                res = "1" if g["hg60"] > g["ag60"] else "2" if g["hg60"] < g["ag60"] else "X"
                p["result"] = "win" if p["pick"] == res else "loss"
    picks.sort(key=lambda p: (p["date"], p["home"]))
    return picks


# ---------------------------------------------------------------- päivittäinen kalibrointi
def _ol_probs(th, d):
    ca, ch, sl = th
    pA = 1 / (1 + np.exp(-(ca - sl * d)))
    pH = 1 - 1 / (1 + np.exp(-(ch - sl * d)))
    return np.clip(np.c_[pH, 1 - pA - pH, pA], 1e-9, 1)


def fit_ol(d: np.ndarray, y: np.ndarray) -> dict:
    """1X2-kalibroinnin (raja-arvot ja kulmakerroin) MAP-sovitus: kuluvan kauden ottelut + normaalipriori V2:n arvoissa."""
    th0 = np.array([V2["cut_a"], V2["cut_h"], V2["slope"]])
    sd = np.array([PRIOR_SD["cut_a"], PRIOR_SD["cut_h"], PRIOR_SD["slope"]])
    f = lambda th: -np.log(_ol_probs(th, d)[np.arange(len(y)), y]).sum() + 0.5 * (((th - th0) / sd) ** 2).sum()
    th, e = th0.copy(), 1e-4
    for _ in range(30):  # Newton numeerisilla derivaatoilla (3 parametria)
        g = np.array([(f(th + e * np.eye(3)[i]) - f(th - e * np.eye(3)[i])) / (2 * e) for i in range(3)])
        Hm = np.array([[(f(th + e * (np.eye(3)[i] + np.eye(3)[j])) - f(th + e * (np.eye(3)[i] - np.eye(3)[j]))
                         - f(th - e * (np.eye(3)[i] - np.eye(3)[j])) + f(th - e * (np.eye(3)[i] + np.eye(3)[j]))) / (4 * e * e)
                        for j in range(3)] for i in range(3)])
        step = np.linalg.solve(Hm + 1e-6 * np.eye(3), g)
        t, f0 = 1.0, f(th)
        while f(th - t * step) > f0 and t > 1e-4:
            t /= 2
        th = th - t * step
        if np.abs(t * step).max() < 1e-6:
            break
    return dict(cut_a=float(th[0]), cut_h=float(th[1]), slope=float(th[2]))


def fit_pja(games: list[dict]) -> float:
    ties = [g for g in games if g["ot"] in ("OT", "SO")]
    return (sum(g["ot"] == "OT" for g in ties) + PJA_PRIOR_N * V2["p_ja"]) / (len(ties) + PJA_PRIOR_N)


def skellam0(lh: float, la: float) -> float:
    ph, pa, s = math.exp(-lh), math.exp(-la), 0.0
    for k in range(15):
        s += ph * pa
        ph *= lh / (k + 1)
        pa *= la / (k + 1)
    return s


def recalibrate(played: list[dict], teams: list[str], prior: dict) -> dict:
    """Sovittaa kotiedun, 1X2-kalibroinnin ja jatkoaikaosuuden kuluvalla kaudella ja testaa ne walk-forward.

    Jokaiselle ottelupäivälle: voimaluvut ja parametrit sovitetaan vain sitä edeltävillä otteluilla, ennustetaan päivän
    ottelut ja verrataan kiinteisiin V2-parametreihin samoissa otteluissa. Päivän parametrit sovitetaan kaikilla otteluilla."""
    dates = sorted({g["date"] for g in played})
    hist_d, hist_y = [], []           # kalibroinnin aineisto: walk-forward maaliero-odotus ja 60 min tulos
    ll_fix, ll_day, xg_rows = [], [], []
    for day in dates:
        before = [g for g in played if g["date"] < day]
        today_g = [g for g in played if g["date"] == day]
        Rf = ratings(before, teams, prior, home=V2["home"])
        Rd = ratings(before, teams, prior, home=V2["home"], est_home=len(before) >= MIN_CAL_GAMES)
        Qd = dict(V2)
        if len(hist_y) >= MIN_CAL_GAMES:
            Qd.update(fit_ol(np.array(hist_d), np.array(hist_y)), p_ja=fit_pja(before))
        for g in today_g:
            y = 0 if g["hg60"] > g["ag60"] else 2 if g["hg60"] < g["ag60"] else 1
            pf, pd_ = predict(Rf, g["home"], g["away"], V2), predict(Rd, g["home"], g["away"], Qd)
            xg_rows.append((pd_["xg_h"], pd_["xg_a"], y))
            if len(before) >= MIN_CAL_GAMES:
                ll_fix.append(-math.log(max((pf["pH"], pf["pT"], pf["pA"])[y], 1e-9)))
                ll_day.append(-math.log(max((pd_["pH"], pd_["pT"], pd_["pA"])[y], 1e-9)))
            hist_d.append(pd_["xg_h"] - pd_["xg_a"])
            hist_y.append(y)
    R_all = ratings(played, teams, prior, home=V2["home"], est_home=True)
    new = dict(V2, home=R_all["home"], p_ja=fit_pja(played), **fit_ol(np.array(hist_d), np.array(hist_y)))
    n = len(ll_fix)
    diff = np.array(ll_day) - np.array(ll_fix)
    se = float(diff.std(ddof=1) / math.sqrt(n)) if n > 2 else None
    adopt = bool(n >= 20 and diff.mean() <= 0)
    return dict(new=new, adopt=adopt, n_test=n, ll_fixed=round(float(np.mean(ll_fix)), 4) if n else None,
                ll_daily=round(float(np.mean(ll_day)), 4) if n else None, diff=round(float(diff.mean()), 4) if n else None,
                ci=[round(float(diff.mean()) - 1.96 * se, 4), round(float(diff.mean()) + 1.96 * se, 4)] if se else None,
                tie_exp=round(float(np.mean([skellam0(a, b) for a, b, _ in xg_rows])), 4) if xg_rows else None)


def season_phen(prev_phen: dict, played: list[dict], tie_exp: float | None) -> dict:
    """Päivittää ilmiöiden kuluvan kauden rivit (kotietu, tasapelit, jatkoaika). Aiempien kausien rivit pysyvät."""
    ph = json.loads(json.dumps(prev_phen or {}))
    n = len(played)
    if not n:
        return ph
    hw = sum(g["hg"] > g["ag"] for g in played) / n
    hpts = sum((3 if g["ot"] == "REG" else 2) if g["hg"] > g["ag"] else (0 if g["ot"] == "REG" else 1) for g in played)
    apts = sum((3 if g["ot"] == "REG" else 2) if g["ag"] > g["hg"] else (0 if g["ot"] == "REG" else 1) for g in played)
    row = dict(season=SEASON, n=n, home_win=round(hw, 4), home_pts_share=round(hpts / max(hpts + apts, 1), 4),
               goal_diff=round(sum(g["hg"] - g["ag"] for g in played) / n, 4), goals_pg=round(sum(g["hg"] + g["ag"] for g in played) / n, 4))
    home = ph.setdefault("home", {}).setdefault("by_season", [])
    ph["home"]["by_season"] = [r for r in home if r.get("season") != SEASON] + [row]
    tie = dict(season=SEASON, obs=round(sum(g["hg60"] == g["ag60"] for g in played) / n, 4), exp=tie_exp)
    ties = ph.setdefault("ties", {}).setdefault("by_season", [])
    ph["ties"]["by_season"] = [r for r in ties if r.get("season") != SEASON] + [tie]
    tg = [g for g in played if g["ot"] in ("OT", "SO")]
    ph.setdefault("ot", {})["season"] = dict(n=len(tg), share_ot=round(sum(g["ot"] == "OT" for g in tg) / max(len(tg), 1), 4),
                                             home_win=round(sum(g["hg"] > g["ag"] for g in tg) / max(len(tg), 1), 4))
    return ph


# ---------------------------------------------------------------- pääohjelma
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", help="lue ottelut tiedostosta rajapinnan sijaan")
    ap.add_argument("--no-stats", action="store_true", help="älä hae ottelukohtaisia tilastoja")
    ap.add_argument("--now", help="ISO-aika testiajoon")
    a = ap.parse_args()
    now = dt.datetime.fromisoformat(a.now).astimezone(HEL) if a.now else dt.datetime.now(HEL)
    today = now.date().isoformat()

    raw = json.loads(Path(a.games).read_text()) if a.games else get_json(f"{API}/games?tournament=runkosarja&season={SEASON}")
    games = parse_games(raw)
    played = [g for g in games if g["ended"] and g["xh"] is not None]
    todo = [g for g in games if not g["ended"]]
    if len(played) < 20:
        raise SystemExit(f"Vain {len(played)} pelattua ottelua – ei päivitetä.")
    teams = sorted({g["home"] for g in games} | {g["away"] for g in games})
    prior = json.loads((ROOT / "model" / "prior_2026.json").read_text())
    out_path = ROOT / "data" / "latest.json"
    prev = json.loads(out_path.read_text())
    D = dict(prev)  # monikautiset tutkimusosiot (evaluation, calibration, factors, live.params) säilyvät ennallaan

    # päivittäinen kalibrointi: uudet parametrit käyttöön vain, jos ne olivat kaudella walk-forward vähintään yhtä hyviä
    rc = recalibrate(played, teams, prior)
    P.clear()
    P.update(rc["new"] if rc["adopt"] else V2)
    R = ratings(played, teams, prior, home=V2["home"], est_home=rc["adopt"])
    P["home"] = R["home"]
    hist_path = ROOT / "data" / "params_history.json"
    hist = json.loads(hist_path.read_text()) if hist_path.exists() else []
    entry = dict(asof=played[-1]["date"], n=len(played), adopted=rc["adopt"], used={k: round(v, 4) for k, v in P.items()},
                 fitted={k: round(v, 4) for k, v in rc["new"].items()}, n_test=rc["n_test"], ll_fixed=rc["ll_fixed"],
                 ll_daily=rc["ll_daily"], diff=rc["diff"], ci=rc["ci"])
    hist = [h for h in hist if h["asof"] != entry["asof"]] + [entry]
    hist_path.write_text(json.dumps(hist, ensure_ascii=False, indent=1) + "\n")
    D["phen"] = season_phen(prev.get("phen"), played, rc["tie_exp"])
    T = team_table(played, teams)

    # tulevat ottelut
    upcoming = []
    for g in todo:
        u = dict(date=g["date"], home=g["home"], away=g["away"], **predict(R, g["home"], g["away"]), today=g["date"] == today)
        if g["odds"]:
            inv = [1 / o for o in g["odds"]]
            s = sum(inv)
            p = (u["pH"], u["pT"], u["pA"])
            u.update(odds=g["odds"], mkt=[round(x / s, 4) for x in inv], ev=[round(p[i] * g["odds"][i] - 1, 4) for i in range(3)], margin=round(s - 1, 4))
        upcoming.append(u)

    # pelatut: ennuste on aina tehty ennen ottelua (aiempi tiedosto, muuten sovitus sitä edeltävillä otteluilla)
    old = {(p["date"], p["home"], p["away"]): p for p in prev.get("played", [])}
    old_up = {(u["date"], u["home"], u["away"]): u for u in prev.get("upcoming", [])}
    out_played, refit = [], {}
    for g in played:
        key = (g["date"], g["home"], g["away"])
        src = old.get(key) or old_up.get(key)
        if src is None:
            if g["date"] not in refit:
                refit[g["date"]] = ratings([x for x in played if x["date"] < g["date"]], teams, prior)
            src = predict(refit[g["date"]], g["home"], g["away"])
        res = "H" if g["hg60"] > g["ag60"] else "A" if g["hg60"] < g["ag60"] else "T"
        out_played.append(dict(date=g["date"], home=g["home"], away=g["away"], hg=g["hg"], ag=g["ag"], ot=g["ot"], res=res,
                               pH=round(src["pH"], 3), pT=round(src["pT"], 3), pA=round(src["pA"], 3)))
    ll = [-math.log(max({"H": p["pH"], "T": p["pT"], "A": p["pA"]}[p["res"]], 1e-9)) for p in out_played]
    acc = [max("HTA", key=lambda k: {"H": p["pH"], "T": p["pT"], "A": p["pA"]}[k]) == p["res"] for p in out_played]

    # kokoonpanot ja maalivahdit
    gk_bias = prev.get("gk_bias", 0.12)
    cache_path = ROOT / "data" / "cache" / f"gamestats_{SEASON}.json"
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    if not a.no_stats:
        try:
            cache = update_stats_cache(games, cache_path)
        except Exception as e:  # noqa: BLE001
            print(f"Ottelutilastojen haku epäonnistui, käytetään välimuistia: {e}", file=sys.stderr)
    if cache.get("_v") != CACHE_V:
        cache = {}
    covered = sum(str(g["id"]) in cache for g in played)
    prev_T = {t["team"]: t for t in prev.get("teams", [])}
    if covered >= 0.9 * len(played):
        lin, pen, goalies, gk_bias = lineup_and_goalies(played, cache, gk_bias)
        for t in teams:
            v = lin.get(t, [])
            T[t]["lin_avg"] = round(sum(v) / len(v), 2) if v else None
            T[t]["last_lin_dev"] = round(v[-1] - sum(v) / len(v), 2) if v else None
            if t in pen and pen[t][2]:
                T[t]["pen_pg"] = round(pen[t][0] / pen[t][2], 2)
                T[t]["pend_pg"] = round(pen[t][1] / pen[t][2], 2)
        D["stats_asof"] = played[-1]["date"]
    else:  # ei vielä välimuistia: pidetään edellisen ajon arvot ja merkitään päiväys
        goalies = prev.get("goalies", [])
        for t in teams:
            T[t]["lin_avg"] = prev_T.get(t, {}).get("lin_avg")
            T[t]["last_lin_dev"] = prev_T.get(t, {}).get("last_lin_dev")
        D["stats_asof"] = prev.get("stats_asof", prev.get("asof"))

    sim = simulate(T, upcoming, teams, seed=int(played[-1]["date"].replace("-", "")) + len(played))
    S = {s["team"]: s for s in sim}
    team_rows = []
    for t in teams:
        r = {k: v for k, v in T[t].items() if not k.startswith("_")}
        r.update(exp_pts=round(S[t]["exp_pts"], 1), p_top12=S[t]["p_top12"], att=round(R["att"][t], 4))
        r["def"] = round(R["de"][t], 4)
        team_rows.append(r)

    # live: päivän ottelut lähtötilanteineen
    live = dict(prev.get("live", {}))
    lg = []
    for g in games:
        if g["date"] != today:
            continue
        p = predict(R, g["home"], g["away"])
        key = (g["date"], g["home"], g["away"])
        pre = old_up.get(key, p) if g["started"] else p
        lg.append(dict(h=g["home"], a=g["away"], lh=pre["xg_h"], la=pre["xg_a"], pre=[pre["pH"], pre["pT"], pre["pA"]],
                       sec=min(g["sec"], 3600) if g["started"] else 0, hg=g["hg"] if g["started"] else 0, ag=g["ag"] if g["started"] else 0,
                       pen=None, odds=g["odds"], xg=[g["xh"] or 0, g["xa"] or 0] if g["started"] else [0, 0]))
    live["games"] = [x for x in lg]
    wd = ["ma", "ti", "ke", "to", "pe", "la", "su"][now.weekday()]
    live["asof"] = f"{wd} {now.day}.{now.month}. klo {now:%H.%M}"

    picks_path = ROOT / "data" / "picks.json"
    picks = json.loads(picks_path.read_text()) if picks_path.exists() else []
    picks = update_picks(picks, games, {(u["date"], u["home"], u["away"]): u for u in upcoming}, now)
    picks_path.write_text(json.dumps(picks, ensure_ascii=False, indent=1) + "\n")

    alerts = build_alerts(upcoming, {t["team"]: t for t in team_rows}, sim, goalies, today)
    D.update(
        asof=played[-1]["date"], built=now.strftime("%Y-%m-%dT%H:%M%z"), n_left=len(upcoming), n_sims=N_SIMS,
        alerts=alerts, upcoming=[{k: v for k, v in u.items() if not k.startswith("_")} for u in upcoming], sim=sim,
        teams=team_rows, goalies=goalies, played=out_played,
        season_track=dict(logloss=round(sum(ll) / len(ll), 4), n=len(ll), acc=round(sum(acc) / len(acc), 4)),
        home_mult=round(P["home"], 3), coefs=dict(prev.get("coefs", {}), gd=round(P["slope"], 4)),
        ot_model=dict(p_ja=round(P["p_ja"], 3), coef=[P["ot_a"], P["ot_b"]]),
        recal=dict(v2={k: v for k, v in V2.items()}, used={k: round(v, 4) for k, v in P.items()}, fitted=entry["fitted"],
                   adopted=rc["adopt"], n_test=rc["n_test"], ll_fixed=rc["ll_fixed"], ll_daily=rc["ll_daily"], diff=rc["diff"], ci=rc["ci"],
                   history=[dict(asof=h["asof"], home=h["used"]["home"], slope=h["used"]["slope"], p_ja=h["used"]["p_ja"], adopted=h["adopted"]) for h in hist[-60:]]),
        gk_bias=round(gk_bias, 3), prior_weight_now=round(R["prior_weight"], 3), live=live, picks=picks,
    )
    out_path.write_text(json.dumps(D, ensure_ascii=False, separators=(",", ":")))
    print(f"data/latest.json: tulokset {D['asof']} asti, {len(out_played)} pelattu, {len(upcoming)} jäljellä, "
          f"{len(alerts)} huomiota, {len(picks)} lokiriviä, tilastot {covered}/{len(played)} ottelusta")


if __name__ == "__main__":
    main()
