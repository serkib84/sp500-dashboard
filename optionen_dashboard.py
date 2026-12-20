#!/usr/bin/env python3
"""Optionen-Dashboard (Phase 1): Vola-Regime, Kandidaten mit Pre-Trade-Check, Portfolio-Risiko, Journal, Paper-Tracker.
Regelbasierte Entscheidungshilfe, keine Anlageberatung. Optionshandel kann zu erheblichen Verlusten führen.
Benötigt investor_dashboard.py. Aufruf: python optionen_dashboard.py [--out=public/optionen.html]
Einstellungen, Positionen und Journal: optionen_config.json (optional)."""
import html as H
import json
import math
import os
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

import investor_dashboard as inv

FEHLER, FARBE, S, CH, TK = inv.FEHLER, inv.FARBE, {}, {}, {}
VOLIDX = {"SPY": "^VIX", "QQQ": "^VXN", "IWM": "^RVX", "AAPL": "^VXAPL", "AMZN": "^VXAZN", "GOOGL": "^VXGOG", "GLD": "^GVZ"}
MATRIX = {("verkaufen", "bullish"): "Bull Put Spread", ("verkaufen", "neutral"): "Iron Condor", ("verkaufen", "bearish"): "Bear Call Spread",
          ("kaufen", "bullish"): "Bull Call Spread", ("kaufen", "neutral"): "Calendar Spread", ("kaufen", "bearish"): "Bear Put Spread"}
VIEW = {"auf": "bullish", "ab": "bearish", "seitwärts": "neutral"}
DEF = dict(kapital=100000, max_verlust_pct=2.0, gesamt_limit_pct=10.0, zins=0.04, dte_ziel=35, delta_short=0.20, breite_pct=3.0, min_oi=100,
           max_spread_pct=10.0, iv_verkaufen=70, iv_kaufen=40, iv_z=0.5, stop_praemie_pct=100, stop_debit_pct=50, gewinn_pct=50, dte_exit=21,
           min_hist=60, delta_ausreisser_pct=20,
           watchlist=["SPY", "QQQ", "IWM", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA"],
           limits=dict(delta_pct=50, gamma_pct=20, theta_pct=0.1, vega_pct=0.1, rho_pct=0.3), positionen=[], journal=[])


def esc(x):
    return H.escape(str(x))


def n0(x, d=0):
    return "n/a" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:,.{d}f}"


def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def npdf(x):
    return math.exp(-x * x / 2) / math.sqrt(2 * math.pi)


def bs(s0, k, t, r, v, cp):
    """Black-Scholes: (Preis, Delta, Gamma, Theta/Tag, Vega/Vola-Punkt, Rho/1 %). cp: 1 Call, -1 Put."""
    if t <= 1e-6 or v <= 1e-4:
        return max(cp * (s0 - k), 0.0), (cp if cp * (s0 - k) > 0 else 0.0), 0.0, 0.0, 0.0, 0.0
    st = v * math.sqrt(t)
    d1 = (math.log(s0 / k) + (r + v * v / 2) * t) / st
    d2 = d1 - st
    e = k * math.exp(-r * t)
    p = cp * (s0 * ncdf(cp * d1) - e * ncdf(cp * d2))
    return (p, cp * ncdf(cp * d1), npdf(d1) / (s0 * st), (-s0 * npdf(d1) * v / (2 * math.sqrt(t)) - cp * r * e * ncdf(cp * d2)) / 365,
            s0 * npdf(d1) * math.sqrt(t) / 100, cp * e * t * ncdf(cp * d2) / 100)


def iv_solve(pr, s0, k, t, r, cp):
    """Implizite Vola aus dem Preis (Bisektion), unabhängig von der oft unbrauchbaren Yahoo-IV."""
    if t <= 1e-6 or pr <= 0:
        return None
    lo, hi = 0.02, 4.0
    if bs(s0, k, t, r, lo, cp)[0] > pr or bs(s0, k, t, r, hi, cp)[0] < pr:
        return None
    for _ in range(50):
        m = (lo + hi) / 2
        lo, hi = (lo, m) if bs(s0, k, t, r, m, cp)[0] > pr else (m, hi)
    return (lo + hi) / 2


def riv(row, cp, spot, t, r):
    v = float(row["impliedVolatility"]) if pd.notna(row["impliedVolatility"]) else 0.0
    return v if v >= 0.05 else iv_solve(mid(row), spot, float(row["strike"]), t, r, cp)


def sp_txt(lg):
    return "keine Quote" if lg["sp"] >= 900 else f"Spread {lg['sp']:.0f} %"


def config():
    c = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v) for k, v in DEF.items()}
    try:
        u = json.loads(Path("optionen_config.json").read_text(encoding="utf-8"))
        lim = {**c["limits"], **u.pop("limits", {})}
        c.update(u)
        c["limits"] = lim
    except FileNotFoundError:
        pass
    except Exception as e:
        FEHLER.append(f"optionen_config.json: {type(e).__name__} {str(e)[:60]}")
    return c


def hist_laden():
    h = {}
    try:
        h = json.loads(Path("optionen_history.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        pass
    except Exception as e:
        FEHLER.append(f"optionen_history.json: {type(e).__name__}")
    h.setdefault("iv", {})
    h.setdefault("paper", [])
    h.setdefault("pc", {})
    return h


def us_offen():
    n = pd.Timestamp.now(tz="America/New_York")
    return n.weekday() < 5 and (9, 30) <= (n.hour, n.minute) < (16, 0)


def tk(t):
    if t not in TK:
        TK[t] = yf.Ticker(t)
    return TK[t]


def dte(exp):
    return (pd.Timestamp(exp) - S["heute"]).days


def kette(t, exp):
    if (t, exp) not in CH:
        c = tk(t).option_chain(exp)
        CH[(t, exp)] = (c.calls, c.puts)
    return CH[(t, exp)]


def mid(r):
    b, a = float(r["bid"]), float(r["ask"])
    return (a + b) / 2 if a > 0 and b >= 0 and a >= b else float(r["lastPrice"])


def spr(r):
    m = mid(r)
    return (float(r["ask"]) - float(r["bid"])) / m * 100 if m > 0 and float(r["ask"]) > 0 else 999.0


def atm_iv(c, p, spot, t):
    v = []
    for df, cp in ((c, 1), (p, -1)):
        d = df[(df["strike"] - spot).abs() <= spot * 0.1]
        if len(d):
            x = riv(d.loc[(d["strike"] - spot).abs().idxmin()], cp, spot, t, S["cfg"]["zins"])
            if x:
                v.append(x)
    return float(np.mean(v)) if v else None


def iv30(t, spot):
    ex = [e for e in tk(t).options if 5 <= dte(e) <= 120]
    lo, hi = [e for e in ex if dte(e) <= 30], [e for e in ex if dte(e) > 30]
    pts = []
    for e in ([lo[-1]] if lo else []) + ([hi[0]] if hi else []):
        c, p = kette(t, e)
        v = atm_iv(c, p, spot, dte(e) / 365)
        if v:
            pts.append((dte(e) / 365, v))
    if not pts:
        return None
    if len(pts) == 1:
        return pts[0][1]
    (t1, v1), (t2, v2) = pts
    t0 = 30 / 365
    return math.sqrt((v1 ** 2 * t1 * (t2 - t0) + v2 ** 2 * t2 * (t0 - t1)) / (t2 - t1) / t0)


def kenn(ivs, rv20, cfg):
    x = ivs.dropna().iloc[-252:]
    if len(x) < 20:
        return None
    rv = rv20.reindex(x.index, method="ffill")
    vs = ((x ** 2 / rv ** 2 - 1) * 100).replace([np.inf, -np.inf], np.nan).dropna()
    if len(vs) < 10:
        return None
    iv = float(x.iloc[-1])
    return dict(n=len(x), iv=iv, pct=float((x < iv).mean() * 100), rank=float((iv - x.min()) / (x.max() - x.min()) * 100) if x.max() > x.min() else 50.0,
                z=float((iv - x.mean()) / x.std()) if x.std() > 0 else 0.0, vrp=float(vs.iloc[-1]),
                vz=float((vs.iloc[-1] - vs.mean()) / vs.std()) if vs.std() > 0 else 0.0, x=x, rv=rv, vs=vs,
                p40=float(np.percentile(x, cfg["iv_kaufen"])), p70=float(np.percentile(x, cfg["iv_verkaufen"])))


def bewerte(k, earn, cfg):
    """Entscheidungsreihenfolge laut Spezifikation: Percentile -> Rank/Percentile-Widerspruch (IV-Z) -> VRP -> VRP-Z."""
    p, r, z, vrp, vz = k["pct"], k["rank"], k["z"], k["vrp"], k["vz"]
    reg = "verkaufen" if p > cfg["iv_verkaufen"] else "kaufen" if p < cfg["iv_kaufen"] else "neutral"
    regel = f"IV-Percentile {p:.0f} -> {reg}"
    if abs(p - r) > 25:
        reg = "verkaufen" if z >= cfg["iv_z"] else "kaufen" if z <= -cfg["iv_z"] else "neutral"
        regel = f"Rank {r:.0f} widerspricht Percentile {p:.0f} -> IV-Z {z:+.1f} entscheidet: {reg}"
    if reg == "verkaufen" and vrp <= 0:
        reg, regel = "neutral", regel + " | VRP <= 0 -> nicht verkaufen"
    regel += f" | VRP {vrp:+.0f} % ({'bezahlt' if vrp > 0 else 'unbezahlt'}) | VRP-Z {vz:+.1f} ({'ungewöhnlich reich' if vz > 1.5 else 'Stress' if vz < -1 else 'normal'})"
    if earn is not None and 0 <= earn <= cfg["dte_ziel"]:
        regel += f" | Earnings in {earn} T (in der Laufzeit)"
    rot = (earn is not None and 0 <= earn <= cfg["dte_ziel"]) or vz < -1.0
    amp = "R" if rot else "G" if (reg == "kaufen" or (reg == "verkaufen" and vrp > 0)) else "Y"
    return reg, amp, regel


@inv.schritt
def markt():
    cfg = S["cfg"]
    spx = inv.hist("^GSPC", "2y")
    lr = np.log(spx).diff()
    rv20 = lr.rolling(20).std() * math.sqrt(252)
    vx = {n: inv.hist(n, "2y") for n in ("^VIX", "^VIX9D", "^VIX3M", "^VIX6M", "^VVIX", "^SKEW")}
    k = kenn(vx["^VIX"] / 100, rv20, cfg)
    sma50, sma200 = spx.rolling(50).mean().iloc[-1], spx.rolling(200).mean().iloc[-1]
    trend = "auf" if spx.iloc[-1] > sma50 > sma200 else "ab" if spx.iloc[-1] < sma50 < sma200 else "seitwärts"
    reg, amp, regel = bewerte(k, None, cfg)
    ratio = vx["^VIX"].iloc[-1] / vx["^VIX3M"].iloc[-1]
    if ratio > 1:
        amp, regel = "R", regel + f" | Term Structure invertiert (VIX/VIX3M {ratio:.2f}): Stress, kein neues Short-Premium"
    strat = MATRIX.get((reg, VIEW[trend]), "kein Trade im neutralen Regime")
    rows = [("VIX / VIX9D / VIX3M / VIX6M", " / ".join(f"{vx[n].iloc[-1]:.1f}" for n in ("^VIX", "^VIX9D", "^VIX3M", "^VIX6M")), f"VIX/VIX3M {ratio:.2f} ({'Backwardation = Stress' if ratio > 1 else 'Contango = normal'})"),
            ("VVIX / SKEW", f"{vx['^VVIX'].iloc[-1]:.0f} / {vx['^SKEW'].iloc[-1]:.0f}", "VVIX: Unruhe der Volatilität; SKEW > 140 = erhöhte Crash-Absicherung"),
            ("VIX-Percentile / Rank / Z (1 Jahr)", f"{k['pct']:.0f} / {k['rank']:.0f} / {k['z']:+.1f}", f"Regime: {reg}"),
            ("S&P-VRP (VIX² vs. RV20²)", f"{k['vrp']:+.0f} % (Z {k['vz']:+.1f})", f"RV20 {rv20.iloc[-1] * 100:.1f} % gegen VIX {vx['^VIX'].iloc[-1]:.1f}"),
            ("S&P-Trend", trend, f"S&P {spx.iloc[-1]:,.0f} · SMA 50 {sma50:,.0f} · SMA 200 {sma200:,.0f}"),
            ("Strategie-Zuordnung (Index)", strat, regel)]
    S["mk"], S["idx"] = rows, dict(reg=reg, amp=amp, regel=regel, strat=strat, k=k, trend=trend, ratio=float(ratio))
    S["vixh"] = dict(d=[f"{x:%Y-%m-%d}" for x in k["x"].index], iv=inv.ser(k["x"] * 100), p40=round(k["p40"] * 100, 1), p70=round(k["p70"] * 100, 1))


def analyse(t):
    cfg, h = S["cfg"], S["hist"]
    try:
        px = inv.hist(t, "2y")
    except Exception as e:
        FEHLER.append(f"{t}: Kurse {type(e).__name__}")
        return None
    spot = float(px.iloc[-1])
    rv20 = np.log(px).diff().rolling(20).std() * math.sqrt(252)
    sma50, sma200 = px.rolling(50).mean().iloc[-1], px.rolling(200).mean().iloc[-1]
    trend = "auf" if spot > sma50 > sma200 else "ab" if spot < sma50 < sma200 else "seitwärts"
    ivc = None
    try:
        ivc = iv30(t, spot)
    except Exception as e:
        FEHLER.append(f"{t}: Optionskette {type(e).__name__}")
    if ivc is not None and ivc < 0.05:
        ivc = None
    heute = px.index[-1].strftime("%Y-%m-%d")
    own = h["iv"].setdefault(t, {})
    for kk in [kk for kk, vv in own.items() if vv < 0.05]:
        del own[kk]
    pc, pcp = None, None
    try:
        pc = pcr(t)
    except Exception:
        pass
    if pc:
        ph = h["pc"].setdefault(t, {})
        if S["schreiben"]:
            ph[heute] = round(pc[0], 3)
        if len(ph) >= 20:
            pcp = float((np.array(list(ph.values())) < pc[0]).mean() * 100)
    if ivc and S["schreiben"]:
        own[heute] = round(ivc, 4)
    ivs, quelle = None, "eigene Historie"
    if t in VOLIDX:
        try:
            ivs, quelle = inv.hist(VOLIDX[t], "2y") / 100, f"{VOLIDX[t]} (CBOE-Volatilitätsindex)"
        except Exception:
            ivs = None
    if ivs is None:
        d = dict(own)
        if ivc:
            d[heute] = ivc
        ivs = pd.Series({pd.Timestamp(a): b for a, b in d.items()}, dtype=float).sort_index() if d else pd.Series(dtype=float)
    k = kenn(ivs, rv20, cfg) if len(ivs) else None
    earn = xd = None
    try:
        cal = tk(t).calendar
        ed, xdd = cal.get("Earnings Date"), cal.get("Ex-Dividend Date")
        earn = (pd.Timestamp(ed[0]).normalize() - S["heute"]).days if ed else None
        xd = pd.Timestamp(xdd).normalize() if xdd else None
    except Exception:
        pass
    a = dict(pc=pc, pcp=pcp, t=t, spot=spot, trend=trend, px=px, ivc=ivc, quelle=quelle, k=k, earn=earn, xd=xd, rv20=float(rv20.iloc[-1]), rv60=float((np.log(px).diff().rolling(60).std() * math.sqrt(252)).iloc[-1]),
             view=VIEW[trend], sig=ivc or (k["iv"] if k else 0.25))
    if k:
        a["reg"], a["amp"], a["regel"] = bewerte(k, earn, cfg)
        a["zuverl"] = k["n"] >= cfg["min_hist"]
    else:
        a["reg"], a["amp"], a["regel"], a["zuverl"] = "neutral", "Y", f"IV-Historie fehlt (wächst täglich, {len(own)} Tage gespeichert; ab {cfg['min_hist']} Tagen verlässlich)", False
    return a


def pcr(t):
    """Put/Call-Ratio aus der Optionskette (Open Interest und Volumen, Verfälle 5-60 Tage)."""
    po = co = pv = cv = 0.0
    for e in [e for e in tk(t).options if 5 <= dte(e) <= 60][:3]:
        c, p = kette(t, e)
        po, co = po + float(p["openInterest"].fillna(0).sum()), co + float(c["openInterest"].fillna(0).sum())
        pv, cv = pv + float(p["volume"].fillna(0).sum()), cv + float(c["volume"].fillna(0).sum())
    return (po / co, pv / cv if cv > 0 else None) if co > 0 else None


def pc_txt(a):
    pc, p = a.get("pc"), a.get("pcp")
    if not pc:
        return "Put/Call: keine Daten"
    s = f"Put/Call OI {pc[0]:.2f}" + (f", Volumen {pc[1]:.2f}" if pc[1] is not None else "")
    if p is None:
        return s + " (Einordnung ab 20 gespeicherten Tagen; Kontext, kein Signal)"
    return s + f" · Perzentil {p:.0f} der eigenen Historie: " + ("viel Absicherung (kontraindikativ eher bullisch)" if p > 80 else "wenig Absicherung (Vorsicht)" if p < 20 else "normal") + " · Kontext, kein Signal"


def near(df, k):
    return df.loc[(df["strike"] - k).abs().idxmin()]


def by_delta(df, cp, t, spot, r, target):
    best = None
    for _, row in df.iterrows():
        v = riv(row, cp, spot, t, r)
        if not v:
            continue
        d = abs(bs(spot, float(row["strike"]), t, r, v, cp)[1])
        if best is None or abs(d - target) < best[0]:
            best = (abs(d - target), row)
    return best[1]


def payoff(legs, st, r):
    tot = 0.0
    for lg in legs:
        v = max(lg["cp"] * (st - lg["K"]), 0.0) if lg["Tl"] <= 0 else bs(st, lg["K"], lg["Tl"], r, lg["iv"], lg["cp"])[0]
        tot += lg["q"] * (v - lg["px"])
    return tot


def mkleg(cp, row, q, exp, tl=0.0, iv=0.25):
    oi = row.get("openInterest", 0)
    return dict(cp=cp, K=float(row["strike"]), q=q, px=mid(row), iv=float(iv), Tl=tl, exp=exp, oi=float(oi) if pd.notna(oi) else 0.0, sp=spr(row),
                qt=float(row["bid"]) > 0 and float(row["ask"]) > 0)


def plan(a):
    cfg, r, fx = S["cfg"], S["cfg"]["zins"], S["fx"]
    t, spot = a["t"], a["spot"]
    strat = MATRIX.get((a["reg"], a["view"]))
    if not strat:
        return None
    ex = [e for e in tk(t).options if 14 <= dte(e) <= 70]
    if not ex:
        return None
    e1 = min(ex, key=lambda e: abs(dte(e) - cfg["dte_ziel"]))
    c1, p1 = kette(t, e1)
    tt, w = dte(e1) / 365, spot * cfg["breite_pct"] / 100

    def ML(cp, row, q, exp, tl=0.0):
        return mkleg(cp, row, q, exp, tl, riv(row, cp, spot, dte(exp) / 365, r) or a["sig"])

    ds, legs = cfg["delta_short"], []
    if strat in ("Bull Put Spread", "Iron Condor"):
        s_ = by_delta(p1, -1, tt, spot, r, ds)
        legs += [ML(-1, s_, -1, e1), ML(-1, near(p1[p1["strike"] < s_["strike"]], s_["strike"] - w), 1, e1)]
    if strat in ("Bear Call Spread", "Iron Condor"):
        s_ = by_delta(c1, 1, tt, spot, r, ds)
        legs += [ML(1, s_, -1, e1), ML(1, near(c1[c1["strike"] > s_["strike"]], s_["strike"] + w), 1, e1)]
    if strat == "Bull Call Spread":
        l_ = by_delta(c1, 1, tt, spot, r, 0.55)
        legs = [ML(1, l_, 1, e1), ML(1, near(c1[c1["strike"] > l_["strike"]], l_["strike"] + w), -1, e1)]
    if strat == "Bear Put Spread":
        l_ = by_delta(p1, -1, tt, spot, r, 0.55)
        legs = [ML(-1, l_, 1, e1), ML(-1, near(p1[p1["strike"] < l_["strike"]], l_["strike"] - w), -1, e1)]
    if strat == "Calendar Spread":
        k0 = near(c1, spot)
        far = [e for e in tk(t).options if dte(e) >= dte(e1) + 25]
        if not far:
            return None
        c2, _ = kette(t, far[0])
        legs = [ML(1, k0, -1, e1), ML(1, c2[c2["strike"] == k0["strike"]].iloc[0], 1, far[0], (dte(far[0]) - dte(e1)) / 365)]
    grid = np.linspace(0.6 * spot, 1.4 * spot, 161)
    pnl = np.array([payoff(legs, x, r) for x in grid])
    sg = a["sig"]
    mu = math.log(spot) - 0.5 * sg * sg * tt
    wt = np.exp(-(np.log(grid) - mu) ** 2 / (2 * sg * sg * tt)) / grid
    wt /= wt.sum()
    pop, ev = float(wt[pnl > 0].sum()), float((wt * pnl).sum())
    maxp, maxl = float(pnl.max()), float(-pnl.min())
    if not (maxp > 0 and maxl > 0 and math.isfinite(maxp + maxl)):
        raise ValueError("unplausibler Payoff (Datenqualität: IV/Quotes prüfen)")
    credit = -sum(lg["q"] * lg["px"] for lg in legs)
    be = [round(float(grid[i]), 2) for i in np.nonzero(np.diff(np.sign(pnl)))[0]]
    em = spot * sg * math.sqrt(tt)
    loss_eur = maxl * 100 / fx
    n = int(cfg["kapital"] * cfg["max_verlust_pct"] / 100 // loss_eur) if loss_eur > 0 else 0
    gesamt = S.get("risk_eur", 0.0) + n * loss_eur
    shorts = [lg for lg in legs if lg["q"] < 0 and lg["Tl"] <= 0]
    px = a["px"]
    lo, hi = float(px.iloc[-20:].min()), float(px.iloc[-20:].max())
    credit_strat = credit > 0
    earn_txt = "keine bekannt" if a["earn"] is None else f"in {a['earn']} Tagen"
    wall = None
    cc, pp = c1[(c1["strike"] > spot * 0.88) & (c1["strike"] < spot * 1.12)], p1[(p1["strike"] > spot * 0.88) & (p1["strike"] < spot * 1.12)]
    stk = sorted(set(cc["strike"]) | set(pp["strike"]))
    oic, oip = dict(zip(cc["strike"], cc["openInterest"].fillna(0))), dict(zip(pp["strike"], pp["openInterest"].fillna(0)))
    if oic and oip:
        wall = f"größte Call-Mauer {max(oic, key=oic.get):.0f} (OI {max(oic.values()):,.0f}), größte Put-Mauer {max(oip, key=oip.get):.0f} (OI {max(oip.values()):,.0f})"
    chk = [(a["view"] == "neutral" or (a["view"] == "bullish") == (a["trend"] == "auf"),
            f"Trend {a['trend']} passt zur Meinung {a['view']}; 20-Tage-Spanne {lo:.2f}–{hi:.2f}"
            + ("; Short-Strikes außerhalb der Spanne" if shorts and all(lg["K"] < lo or lg["K"] > hi for lg in shorts) else "")),
           (a["earn"] is None or not 0 <= a["earn"] <= dte(e1), f"Earnings: {earn_txt} · Laufzeit {dte(e1)} Tage"
            + (f" · Ex-Dividende {a['xd']:%d.%m.}" if a["xd"] is not None else "")),
           ((a["reg"] == "verkaufen") == credit_strat and a["reg"] != "neutral", f"Regime {a['reg']} (Percentile {a['k']['pct']:.0f}, Rank {a['k']['rank']:.0f}) – {'Credit' if credit_strat else 'Debit'}-Strategie"),
           ((all(abs(lg["K"] - spot) >= em for lg in shorts)) if credit_strat and shorts else all(abs(b - spot) <= em for b in be),
            f"Erwartete Bewegung ±{em:.2f} ({em / spot * 100:.1f} %): " + ("Short-Strikes außerhalb" if credit_strat else "Breakeven innerhalb")),
           (all(lg["qt"] for lg in legs) and all(lg["oi"] >= cfg["min_oi"] and lg["sp"] <= cfg["max_spread_pct"] for lg in legs),
            ("Keine Live-Quotes (bid/ask = 0, Börse vermutlich geschlossen): Preise = letzter Handel, Spread nicht prüfbar. " if not all(lg["qt"] for lg in legs) else "")
            + "Open Interest/Spread je Leg: " + ", ".join(f"{lg['K']:.0f}{'C' if lg['cp'] == 1 else 'P'}: OI {lg['oi']:,.0f}, {sp_txt(lg)}" for lg in legs) + (f" · {wall}" if wall else "") + (f" · Put/Call OI {a['pc'][0]:.2f}" if a.get("pc") else ""))]
    tick = [f"{'SELL' if lg['q'] < 0 else 'BUY'} {n or 1}x {t} {pd.Timestamp(lg['exp']):%d%b%y}".upper() + f" {lg['K']:g} {'CALL' if lg['cp'] == 1 else 'PUT'} @ {lg['px']:.2f}" for lg in legs]
    return dict(delayed=not all(lg["qt"] for lg in legs), strat=strat, legs=legs, credit=credit, maxp=maxp, maxl=maxl, pop=pop, ev=ev, be=be, em=em, n=n, loss_eur=loss_eur, exp=e1, dte=dte(e1), chk=chk,
                ok=gesamt <= cfg["kapital"] * cfg["gesamt_limit_pct"] / 100, gesamt=gesamt, ticket="\n".join(tick) + "\nLimit-Order, Ausführung manuell", w=round(w, 2),
                pf=dict(x=[round(float(v), 2) for v in grid[::2]], y=[round(float(v) * 100 / fx) for v in pnl[::2]], d=[round(float(v), 3) for v in (wt / wt.max())[::2]]),
                oi=dict(k=[float(s_) for s_ in stk], c=[float(oic.get(s_, 0)) for s_ in stk], p=[float(oip.get(s_, 0)) for s_ in stk], spot=round(spot, 2)))


@inv.schritt
def positionen():
    cfg, fx = S["cfg"], S["fx"]
    pos, tot = [], dict(delta=0.0, gamma=0.0, theta=0.0, vega=0.0, rho=0.0, deltaeur=0.0)
    S["pos"], S["tot"], S["risk_eur"] = pos, tot, 0.0
    for p in cfg["positionen"]:
        t = p["ticker"].upper()
        px = inv.hist(t, "2y")
        spot = float(px.iloc[-1])
        g = dict(delta=0.0, gamma=0.0, theta=0.0, vega=0.0, rho=0.0)
        legs, pnl, praemie = [], 0.0, 0.0
        for lg in p["legs"]:
            cp = 1 if lg["typ"].lower().startswith("c") else -1
            c, pu = kette(t, lg["verfall"])
            row = (c if cp == 1 else pu)
            row = row[row["strike"] == float(lg["strike"])]
            if row.empty:
                FEHLER.append(f"{t}: Kontrakt {lg['strike']} {lg['verfall']} nicht in der Kette")
                continue
            row = row.iloc[0]
            q, ent, T = float(lg["menge"]), float(lg["preis"]), max(dte(lg["verfall"]), 0) / 365
            v = riv(row, cp, spot, T, cfg["zins"]) or 0.25
            _, d_, g_, th, ve, rh = bs(spot, float(lg["strike"]), T, cfg["zins"], v, cp)
            for k_, x in zip(("delta", "gamma", "theta", "vega", "rho"), (d_, g_, th, ve, rh)):
                g[k_] += q * 100 * x
            pnl += q * 100 * (mid(row) - ent) / fx
            praemie += -q * 100 * ent / fx
            legs.append(dict(cp=cp, K=float(lg["strike"]), q=q, px=ent, iv=v, Tl=0.0, exp=lg["verfall"], now=mid(row)))
        if not legs:
            continue
        emin = min(l_["exp"] for l_ in legs)
        for l_ in legs:
            l_["Tl"] = max(dte(l_["exp"]) - dte(emin), 0) / 365
        grid = np.linspace(0.3 * spot, 2.0 * spot, 300)
        worst = float(min(sum(payoff(legs, x, cfg["zins"]) * 100 for _ in [0]) for x in grid)) / fx
        wc = -min(0.0, worst)
        stp = cfg["stop_praemie_pct"] / 100 * praemie if praemie > 0 else -cfg["stop_debit_pct"] / 100 * abs(praemie)
        status = ("STOP" if pnl <= (-abs(stp)) else "Gewinnziel" if (praemie > 0 and pnl >= cfg["gewinn_pct"] / 100 * praemie) else f"{dte(emin)} DTE" if dte(emin) <= cfg["dte_exit"] else "OK")
        gd = g["delta"] * spot / fx
        pos.append(dict(t=t, strat=p.get("strategie", "?"), exp=emin, g=g, pnl=pnl, praemie=praemie, wc=wc, stop=stp, status=status, dte=dte(emin), spot=spot, legs=legs, deltaeur=gd))
        for k_ in g:
            tot[k_] += g[k_]
        tot["deltaeur"] += gd
    kp = cfg["kapital"]
    S["risk_eur"] = sum(p["wc"] for p in pos)
    S["tot_eur"] = dict(theta=tot["theta"] / fx, vega=tot["vega"] / fx, rho=tot["rho"] / fx, gamma=sum(p["g"]["gamma"] * p["spot"] ** 2 * 0.01 / fx for p in pos))
    sc = []
    for ds_ in (-0.10, -0.05, 0.0, 0.05, 0.10):
        zl = []
        for dv in (-0.05, 0.0, 0.05):
            tv = 0.0
            for p in pos:
                for l_ in p["legs"]:
                    T = max(dte(l_["exp"]), 0) / 365
                    tv += l_["q"] * 100 * (bs(p["spot"] * (1 + ds_), l_["K"], T, cfg["zins"], max(l_["iv"] + dv, 0.01), l_["cp"])[0] - bs(p["spot"], l_["K"], T, cfg["zins"], l_["iv"], l_["cp"])[0]) / fx
            zl.append(tv)
        sc.append(zl)
    S["scen"] = sc
    al = S.setdefault("alerts", [])
    for p in pos:
        if p["status"] == "STOP":
            al.append(f"Stopp erreicht: {p['t']} {p['strat']} (P&L {p['pnl']:+.0f} €)")
        if p["wc"] > kp * cfg["max_verlust_pct"] / 100:
            al.append(f"Limit verletzt: {p['t']} Worst-Case {p['wc']:.0f} € > {cfg['max_verlust_pct']} % des Kapitals")
        if abs(p["deltaeur"]) > kp * cfg["delta_ausreisser_pct"] / 100:
            al.append(f"Delta-Ausreißer: {p['t']} ({p['deltaeur']:+.0f} € Delta-Exposure)")
    if S["risk_eur"] > kp * cfg["gesamt_limit_pct"] / 100:
        al.append(f"Limit verletzt: Gesamtrisiko {S['risk_eur'] / kp * 100:.1f} % > {cfg['gesamt_limit_pct']} %")
    lim = cfg["limits"]
    for nm, val, lm in (("Delta", abs(tot["deltaeur"]), kp * lim["delta_pct"] / 100), ("Gamma", abs(S["tot_eur"]["gamma"]), kp * lim["gamma_pct"] / 100),
                        ("Vega", abs(S["tot_eur"]["vega"]), kp * lim["vega_pct"] / 100), ("Rho", abs(S["tot_eur"]["rho"]), kp * lim["rho_pct"] / 100)):
        if val > lm:
            al.append(f"Limit verletzt: Gesamt-{nm} {val:,.0f} € > Limit {lm:,.0f} €")


@inv.schritt
def kandidaten():
    cfg = S["cfg"]
    with ThreadPoolExecutor(max_workers=4) as ex:
        res = [a for a in ex.map(analyse, cfg["watchlist"]) if a]
    for a in res:
        try:
            a["plan"] = plan(a)
        except Exception as e:
            a["plan"] = None
            a["plan_fehler"] = f"Plan nicht möglich: {e}"
            FEHLER.append(f"{a['t']}: Trade-Plan {type(e).__name__} {str(e)[:50]}")
    res.sort(key=lambda a: ({"G": 0, "Y": 1, "R": 2}[a["amp"]], -(a["k"]["pct"] if a["k"] else 0)))
    S["cand"] = res
    sp_ = next((a for a in res if a["t"] == "SPY" and a.get("pc")), None)
    if sp_:
        S.setdefault("mk", []).append(("Put/Call-Ratio SPY-Optionen (OI / Volumen)", f"{sp_['pc'][0]:.2f} / " + ("n/a" if sp_["pc"][1] is None else f"{sp_['pc'][1]:.2f}"), pc_txt(sp_)))
    for a in res:
        if a["earn"] is not None and 0 <= a["earn"] <= 5:
            S.setdefault("alerts", []).append(f"Earnings in ≤ 5 Tagen: {a['t']} ({a['earn']} T)")


@inv.schritt
def paper():
    """Paper-Tracker: speichert Vorschläge (grüne Kandidaten) und bewertet sie täglich neu (Forward-Test statt Backtest)."""
    cfg, h = S["cfg"], S["hist"]
    heute = S["heute"].strftime("%Y-%m-%d")
    for tr in h["paper"]:
        if tr.get("res"):
            continue
        try:
            dl = dte(tr["exp"])
            now = 0.0
            for lg in tr["legs"]:
                c, p = kette(tr["t"], tr["exp"])
                row = (c if lg["cp"] == 1 else p)
                row = row[row["strike"] == lg["K"]]
                if row.empty:
                    raise KeyError("Kontrakt")
                now += lg["q"] * (mid(row.iloc[0]) - lg["px"])
            gp = now / tr["maxp"] * 100 if tr["maxp"] else 0
            cr = tr["credit"]
            stop = -abs(cfg["stop_praemie_pct"] / 100 * cr) if cr > 0 else -cfg["stop_debit_pct"] / 100 * abs(cr)
            grund = "Stop" if now <= stop else "Gewinnziel" if (cr > 0 and gp >= cfg["gewinn_pct"]) or (cr <= 0 and gp >= cfg["gewinn_pct"]) else "DTE-Exit" if dl <= cfg["dte_exit"] else None
            if grund:
                tr["res"] = dict(pnl=round(now * 100 / S["fx"], 2), r=round(now / tr["maxl"], 2) if tr["maxl"] else 0, grund=grund, datum=heute)
            else:
                tr["last"] = dict(pnl=round(now * 100 / S["fx"], 2), pct=round(gp), dte=dl)
        except Exception:
            if dte(tr["exp"]) < -1:
                tr["res"] = dict(pnl=0.0, r=0.0, grund="abgelaufen (nicht bewertbar)", datum=heute)
    if S["schreiben"]:
        have = {tr["id"] for tr in h["paper"]}
        for a in [a for a in S.get("cand", []) if a["amp"] == "G" and a.get("plan")][:3]:
            p = a["plan"]
            i = f"{heute}:{a['t']}:{p['strat']}"
            if i not in have:
                h["paper"].append(dict(id=i, datum=heute, t=a["t"], strat=p["strat"], exp=p["exp"], credit=round(p["credit"], 2), maxp=round(p["maxp"], 2), maxl=round(p["maxl"], 2),
                                       legs=[dict(cp=lg["cp"], K=lg["K"], q=lg["q"], px=round(lg["px"], 2)) for lg in p["legs"]]))
    h["paper"] = h["paper"][-300:]
    ab = [t_ for t_ in h["paper"] if t_.get("res")]
    S["paper"] = []
    for s_ in sorted({t_["strat"] for t_ in ab}):
        x = [t_["res"]["pnl"] for t_ in ab if t_["strat"] == s_]
        S["paper"].append((s_, x))
    S["paper_n"] = (len(h["paper"]), len(ab))


def jstat(x):
    if not x:
        return None
    w, v = [a for a in x if a > 0], [a for a in x if a <= 0]
    cum = np.cumsum(x)
    dd = float((cum - np.maximum.accumulate(np.r_[0, cum])[1:]).min())
    return dict(n=len(x), hit=len(w) / len(x) * 100, aw=float(np.mean(w)) if w else 0.0, av=float(np.mean(v)) if v else 0.0,
                pay=(float(np.mean(w)) / abs(float(np.mean(v)))) if w and v and np.mean(v) else None, dd=dd, pdd=(float(sum(x)) / abs(dd)) if dd < 0 else None, pnl=float(sum(x)))


@inv.schritt
def journal():
    js = sorted(S["cfg"]["journal"], key=lambda j: j.get("datum_aus", ""))
    S["jn"] = js
    if not js:
        return
    S["jstats"] = [(s_, jstat([j["pnl"] for j in js if j.get("strategie") == s_])) for s_ in sorted({j.get("strategie", "?") for j in js})]
    cum = np.cumsum([j["pnl"] for j in js])
    S["eq"] = dict(d=[j.get("datum_aus", str(i)) for i, j in enumerate(js)], c=[round(float(v), 2) for v in cum], dd=[round(float(v), 2) for v in cum - np.maximum.accumulate(np.r_[0, cum])[1:]])
    bk = [(0, 20), (20, 40), (40, 60), (60, 80), (80, 101)]
    S["ivr"] = [(f"{a}–{min(b, 100)}", [j["pnl"] for j in js if j.get("ivr") is not None and a <= j["ivr"] < b]) for a, b in bk]
    S["gex"] = [(g, [j["pnl"] for j in js if j.get("gex") == g]) for g in ("positiv", "negativ")]


def dot(c):
    return f'<span class="dot" style="background:{FARBE.get(c, FARBE[None])}"></span>'


def tbl(head, rows, cls=""):
    h = "<tr>" + "".join(f"<th>{esc(x)}</th>" for x in head) + "</tr>" + "".join(r if isinstance(r, str) else "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="box" style="overflow-x:auto"><table class="tbl {cls}">{h}</table></div>'


def bar(val, lim, txt):
    p = min(abs(val) / lim * 100, 100) if lim else 0
    c = FARBE["R"] if abs(val) > lim else FARBE["Y"] if abs(val) > 0.7 * lim else FARBE["G"]
    return f'<div class="r"><div class="n">{esc(txt[0])}</div><div class="v">{esc(txt[1])}</div><div class="i"><div class="lb"><div class="lbf" style="width:{p:.0f}%;background:{c}"></div></div>{esc(txt[2])}</div></div>'


def zl(n, s):
    return [esc(n)] + (["–"] * 7 if s is None else [str(s["n"]), f"{s['hit']:.0f} %", f"{s['aw']:+,.0f}", f"{s['av']:+,.0f}", "n/a" if s["pay"] is None else f"{s['pay']:.2f}", f"{s['dd']:,.0f}", "n/a" if s["pdd"] is None else f"{s['pdd']:.2f}"])


def render():
    cfg, kp = S["cfg"], S["cfg"]["kapital"]
    idx = S.get("idx", {"amp": None, "reg": "?", "regel": "", "strat": "", "trend": "?"})
    cand, pos, tot = S.get("cand", []), S.get("pos", []), S.get("tot", {})
    te = S.get("tot_eur", dict(theta=0, vega=0, rho=0, gamma=0))
    risk = S.get("risk_eur", 0.0)
    al = "".join(f"<li>{esc(a)}</li>" for a in S.get("alerts", [])) or "<li>keine Alarme</li>"
    # --- 0 Übersicht ---
    wl = [[f"<b>{esc(a['t'])}</b>", f"{a['spot']:,.2f}", "–" if not a["k"] else f"{a['k']['pct']:.0f}", "–" if not a["k"] else f"{a['k']['vrp']:+.0f} %",
           "–" if a["earn"] is None else f"{a['earn']} T", esc(a["reg"]), dot(a["amp"])] for a in cand[:10]]
    kpi = "".join(f'<div class="box" style="margin:0"><small>{esc(a)}</small><div style="font-size:1.25rem;font-weight:700">{esc(b)}</div></div>' for a, b in (
        ("Netto-Delta (Aktien)", f"{tot.get('delta', 0):+,.0f}"), ("Theta/Tag", f"{te['theta']:+,.0f} €"), ("Vega (je Vola-Punkt)", f"{te['vega']:+,.0f} €"),
        ("Worst-Case-Risiko", f"{risk / kp * 100:.1f} % Kapital"), ("Offene Positionen", str(len(pos)))))
    lim = [bar(risk, kp * cfg["gesamt_limit_pct"] / 100, ("Gesamtrisiko", f"{risk / kp * 100:.1f} %", f"Limit {cfg['gesamt_limit_pct']} %"))]
    for t_ in sorted({p["t"] for p in pos}):
        v = sum(p["wc"] for p in pos if p["t"] == t_)
        lim.append(bar(v, kp * cfg["max_verlust_pct"] / 100 * 2, (f"je Basiswert: {t_}", f"{v / kp * 100:.1f} %", f"Limit {cfg['max_verlust_pct'] * 2:.0f} %")))
    for s_ in sorted({p["strat"] for p in pos}):
        v = sum(p["wc"] for p in pos if p["strat"] == s_)
        lim.append(bar(v, kp * cfg["gesamt_limit_pct"] / 100 / 2, (f"je Strategie: {s_}", f"{v / kp * 100:.1f} %", f"Limit {cfg['gesamt_limit_pct'] / 2:.0f} %")))
    t0 = (f'<h2>Alarme</h2><div class="box"><ul>{al}</ul></div><div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;margin-bottom:12px">{kpi}</div>'
          f'<h2>Vola-Regime S&amp;P 500</h2><div class="status" style="border-left-color:{FARBE.get(idx["amp"], FARBE[None])}">{dot(idx["amp"])}Regime: {esc(idx["reg"])} · Index-Strategie: {esc(idx["strat"])}'
          f'<small style="display:block;font-weight:400">{esc(idx["regel"])}</small></div>'
          f'<h2>Watchlist (grün = handelbar)</h2>' + tbl(["Ticker", "Kurs", "IV Pctl", "VRP", "Earnings", "Regime", ""], wl)
          + '<h2>Equity-Kurve und Drawdown</h2><div class="box"><canvas id="eq0" height="90"></canvas></div>'
          + '<h2>Heutige To-dos</h2><div class="box"><ul style="list-style:none;padding-left:0"><li>☐ Alarme prüfen (' + str(len(S.get("alerts", []))) + ')</li><li>☐ Kandidaten ansehen ('
          + str(sum(1 for a in cand if a["amp"] == "G")) + ' grün)</li><li>☐ Journal pflegen</li></ul></div><h2>Auslastung der Limits</h2><div class="box">' + "".join(lim) + "</div>")
    # --- 1 Markt & Regime ---
    f_ = ('<div class="box"><label>Regime <select id="f1"><option value="">alle</option><option>verkaufen</option><option>kaufen</option><option>neutral</option></select></label> '
          '<label><input type="checkbox" id="f2"> Earnings ausblenden</label> <label><input type="checkbox" id="f3"> VRP &gt; 0</label> <input id="f4" placeholder="Suche" size="8"></div>')
    rows = []
    for a in cand:
        k = a["k"]
        rows.append(f'<tr class="cand" data-t="{esc(a["t"])}" data-reg="{esc(a["reg"])}" data-earn="{1 if a["earn"] is not None and 0 <= a["earn"] <= cfg["dte_ziel"] else 0}" data-vrp="{1 if k and k["vrp"] > 0 else 0}" onclick="sel(\'{esc(a["t"])}\')" style="cursor:pointer">'
                    + "".join(f"<td>{c}</td>" for c in [f"<b>{esc(a['t'])}</b>", f"{a['spot']:,.2f}", esc(a["trend"]), "–" if not k else f"{k['pct']:.0f}", "–" if not k else f"{k['rank']:.0f}", "–" if not k else f"{k['z']:+.1f}",
                                                         "–" if not k else f"{k['vrp']:+.0f} %", "–" if not k else f"{k['vz']:+.1f}", "–" if a["earn"] is None else f"in {a['earn']} T", "–" if not a.get("pc") else f"{a['pc'][0]:.2f}", esc(a["reg"]), dot(a["amp"])]) + "</tr>")
    det = "".join(f'<div class="det" id="det-{esc(a["t"])}" hidden><div class="box"><b>{esc(a["t"])}</b> · IV {n0((a["ivc"] or 0) * 100, 1)} % (Kette, 30 Tage) · RV20 {a["rv20"] * 100:.1f} % · RV60 {a["rv60"] * 100:.1f} % · Quelle IV-Historie: {esc(a["quelle"])} · {esc(pc_txt(a))}'
                  f'{"" if a["zuverl"] else " · <b>vorläufig: weniger als " + str(cfg["min_hist"]) + " Tage Historie</b>"}<div class="i" style="margin-top:4px">Regel: {esc(a["regel"])}</div></div>'
                  f'<div class="box"><canvas id="iv-{esc(a["t"])}" height="90"></canvas></div><div class="box"><canvas id="vr-{esc(a["t"])}" height="90"></canvas></div>'
                  f'<div class="box"><canvas id="rd-{esc(a["t"])}" height="110"></canvas><small>Kennzahlenprofil (5 Achsen, 0–100): reine Darstellung, kein belegtes Signal. Entscheidend bleibt die Regel oben.</small></div></div>' for a in cand)
    t1 = ("<h2>Vola-Regime S&amp;P 500 (VIX-Familie)</h2><div class=\"box\">" + "".join(f'<div class="r"><div class="n">{esc(a)}</div><div class="v">{esc(b)}</div><div class="i">{esc(c)}</div></div>' for a, b, c in S.get("mk", []))
          + '</div><div class="box"><canvas id="vix1" height="90"></canvas></div><h2>Watchlist</h2>' + f_
          + tbl(["Ticker", "Kurs", "Trend", "IV Pctl", "IV Rank", "IV-Z", "VRP", "VRP-Z", "Earnings", "P/C (OI)", "Regime", ""], rows)
          + '<div class="box"><small>Ampel grün: IV-Percentile &gt; 70 und VRP &gt; 0 (verkaufen) bzw. &lt; 40 (kaufen). Rot: Earnings in der Laufzeit oder VRP-Z &lt; −1,0. Bei Widerspruch Rank/Percentile entscheidet der IV-Z. '
            'Klick auf eine Zeile zeigt Detail und Trade-Plan.</small></div>' + det)
    # --- 2 Kandidaten & Pre-Trade ---
    opts = "".join(f'<option>{esc(a["t"])}</option>' for a in cand)
    plans = ""
    for a in cand:
        p = a.get("plan")
        if not p:
            plans += f'<div class="pln" id="pln-{esc(a["t"])}" hidden><div class="box"><b>{esc(a["t"])}</b>: kein Trade-Vorschlag (Regime {esc(a["reg"])}, Meinung {esc(a["view"])}). {esc(a.get("plan_fehler", ""))} {esc(a["regel"])}</div></div>'
            continue
        legs = "".join(f'<div class="r"><div class="n">{"SELL" if lg["q"] < 0 else "BUY"} {pd.Timestamp(lg["exp"]):%d.%m.%y} {lg["K"]:g} {"Call" if lg["cp"] == 1 else "Put"}</div><div class="v">{lg["px"]:.2f}</div><div class="i">IV {lg["iv"] * 100:.0f} % · OI {lg["oi"]:,.0f} · {sp_txt(lg)}</div></div>' for lg in p["legs"])
        wn = '<small style="display:block"><b>Preise = letzter Handelskurs (keine Live-Quotes): vor einer Order mit der aktuellen Kette prüfen.</b></small>' if p["delayed"] else ""
        chk = "".join(f"<li>{'✅' if ok else '⚠️'} {esc(tx)}</li>" for ok, tx in p["chk"])
        plans += (f'<div class="pln" id="pln-{esc(a["t"])}" hidden><div class="status" style="border-left-color:{FARBE[a["amp"]]}">{dot(a["amp"])}<b>{esc(a["t"])}</b>: {esc(p["strat"])} · Meinung {esc(a["view"])} · Regime {esc(a["reg"])}'
                  f'<small style="display:block;font-weight:400">Begründung: {esc(a["regel"])}</small>{wn}</div><div class="box">{legs}</div>'
                  f'<div class="box"><b>Risiko &amp; Größe</b><div class="r"><div class="n">Prämie (netto, je Aktie)</div><div class="v">{p["credit"]:+.2f}</div><div class="i">{"Credit" if p["credit"] > 0 else "Debit"}</div></div>'
                  f'<div class="r"><div class="n">Max. Gewinn / Max. Verlust (je Kontrakt)</div><div class="v">{p["maxp"] * 100:,.0f} / {p["maxl"] * 100:,.0f} $</div><div class="i">Chance-Risiko {p["maxp"] / max(p["maxl"], 1e-9):.2f} · Breakeven {", ".join(f"{b:g}" for b in p["be"])}</div></div>'
                  f'<div class="r"><div class="n">Gewinnwahrscheinlichkeit / Erwartungswert</div><div class="v">{p["pop"] * 100:.0f} % / {p["ev"] * 100:+,.0f} $</div><div class="i">Näherung: lognormal mit ATM-IV, vor Kosten</div></div>'
                  f'<div class="r"><div class="n">Kontrakte (aus {cfg["max_verlust_pct"]} %-Limit)</div><div class="v">{p["n"]}</div><div class="i">Max. Verlust je Kontrakt {p["loss_eur"]:,.0f} €</div></div>'
                  f'<div class="r"><div class="n">Portfolio nachher</div><div class="v">{"OK" if p["ok"] else "Limit verletzt"}</div><div class="i">Gesamt-Worst-Case {p["gesamt"] / kp * 100:.1f} % (Limit {cfg["gesamt_limit_pct"]} %)</div></div></div>'
                  f'<div class="box"><b>Pre-Trade-Checkliste</b><ul style="list-style:none;padding-left:0">{chk}</ul></div>'
                  f'<div class="box"><canvas id="pf-{esc(a["t"])}" height="110"></canvas><small>Payoff bei Verfall (je Kontrakt, €) und Wahrscheinlichkeitsdichte (lognormal, ATM-IV {a["sig"] * 100:.0f} %). Erwartete Bewegung ±{p["em"]:.2f}.</small></div>'
                  f'<div class="box"><canvas id="oi-{esc(a["t"])}" height="90"></canvas><small>Open-Interest-Mauern (Verfall {p["exp"]}).</small></div>'
                  f'<div class="box"><button class="upd" onclick="navigator.clipboard.writeText(this.dataset.t).then(()=>{{this.textContent=\'✓ kopiert\'}})" data-t="{esc(p["ticket"])}" type="button">Order vorbereiten (Text kopieren)</button><pre style="font-size:.72rem;white-space:pre-wrap">{esc(p["ticket"])}</pre></div></div>')
    t2 = f'<h2>Kandidat &amp; Pre-Trade-Check</h2><div class="box"><label>Basiswert <select id="sel" onchange="sel(this.value)">{opts}</select></label></div>{plans}'
    # --- 3 Portfolio-Risiko ---
    lm = cfg["limits"]
    gr = "".join(bar(v, kp * l_ / 100, (nm, f"{v:+,.0f} €", f"Limit ±{kp * l_ / 100:,.0f} €")) for nm, v, l_ in (
        (f"Delta (Exposure; Netto-Delta {tot.get('delta', 0):+,.0f} Aktien)", tot.get("deltaeur", 0.0), lm["delta_pct"]), ("Gamma (je 1 % Kursbewegung)", te["gamma"], lm["gamma_pct"]), ("Theta (je Tag)", te["theta"], lm["theta_pct"]), ("Vega (je Vola-Punkt)", te["vega"], lm["vega_pct"]), ("Rho (je 1 % Zins)", te["rho"], lm["rho_pct"])))
    sc = S.get("scen", [])
    sm = tbl(["Kurs \\ IV", "−5 Pkt", "±0", "+5 Pkt"], [[f"{p:+d} %"] + [f'<span class="{"up" if v >= 0 else "dn"}">{v:+,.0f} €</span>' for v in r_] for p, r_ in zip((-10, -5, 0, 5, 10), sc)]) if sc else ""
    prow = [[f"<b>{esc(p['t'])}</b>", esc(p["strat"]), esc(p["exp"]), f"{p['g']['delta']:+.0f}", f"{p['g']['theta'] / S['fx']:+.1f} €", f"{p['pnl']:+,.0f} € ({(p['pnl'] / abs(p['praemie']) * 100) if p['praemie'] else 0:+.0f} %)",
             f"{abs(p['stop']):,.0f} €", f'<span class="{"dn" if p["status"] == "STOP" else ""}"><b>{esc(p["status"])}</b></span>'] for p in pos]
    t3 = ("<h2>Griechen gesamt (Wert, Limit, Balken)</h2><div class=\"box\">" + (gr if pos else "<small>Keine Positionen in optionen_config.json.</small>") + "</div>"
          "<h2>Szenario-Matrix (Gesamtportfolio, sofort)</h2>" + (sm or '<div class="box"><small>Ohne Positionen keine Szenarien.</small></div>')
          + "<h2>Positionen</h2>" + (tbl(["Basiswert", "Strategie", "Verfall", "Delta", "Theta", "P&L (% Prämie)", "Stopp (Prämie)", "Status"], prow) if prow else "")
          + '<div class="box"><small>Positionen und Limits stehen in <b>optionen_config.json</b> (Beispiel unten). Worst-Case je Position aus dem Payoff bei Verfall; Griechen per Black-Scholes mit der IV aus der Optionskette (Näherung, europäische Bewertung).</small></div>')
    # --- 4 Journal ---
    js = S.get("jn", [])
    jr = [zl(n, s) for n, s in S.get("jstats", [])]
    ivr = [[esc(n), str(len(x)), f"{sum(x):+,.0f} €"] for n, x in S.get("ivr", [])]
    gex = [[esc(n), str(len(x)), f"{sum(x):+,.0f} €"] for n, x in S.get("gex", [])]
    ppr = []
    for n, x in S.get("paper", []):
        s_ = jstat(x)
        ppr.append(zl(n, s_))
    hint = []
    for n, s in S.get("jstats", []):
        if s and s["n"] >= 10 and s["pnl"] / s["n"] < 0:
            hint.append(f"Wöchentlich: {n} hat negative Erwartung ({s['pnl'] / s['n']:+,.0f} € je Trade) – pausieren")
    t4 = ("<h2>Journal &amp; Performance</h2>" + (tbl(["Strategie", "Trades", "Trefferquote", "Ø Gewinn", "Ø Verlust", "Payoff", "Max. Drawdown", "P&L/DD"], jr) if jr else '<div class="box"><small>Noch keine Trades im Journal (optionen_config.json, Abschnitt journal).</small></div>')
          + '<div class="box"><canvas id="eq4" height="100"></canvas></div><h2>P&amp;L nach IV-Rank-Bereich (IVR)</h2>' + (tbl(["IVR", "Trades", "P&L"], ivr) if js else "")
          + "<h2>P&amp;L nach GEX-Regime</h2>" + (tbl(["GEX", "Trades", "P&L"], gex) if js else "") + '<div class="box"><small>GEX wird nicht automatisch berechnet (keine freie Datenquelle); trage es im Journal manuell ein.</small></div>'
          + "<h2>Paper-Tracker (automatischer Forward-Test)</h2>" + (tbl(["Strategie", "Trades", "Trefferquote", "Ø Gewinn", "Ø Verlust", "Payoff", "Max. Drawdown", "P&L/DD"], ppr) if ppr else "")
          + f'<div class="box"><small>Jeder grüne Kandidat (max. 3 je Tag) wird nach Börsenschluss gespeichert und täglich mit den Mittelkursen der Optionskette neu bewertet, mit Gewinnziel {cfg["gewinn_pct"]} %, Stopp, {cfg["dte_exit"]} DTE-Exit. '
            f'Gespeichert: {S.get("paper_n", (0, 0))[0]}, davon abgeschlossen: {S.get("paper_n", (0, 0))[1]}. Aussagekräftig erst ab etwa 30 abgeschlossenen Trades je Strategie. Die Bewertung nutzt Mittelkurse ohne Slippage und Gebühren.</small></div>'
          + ('<div class="box"><ul>' + "".join(f"<li>{esc(x)}</li>" for x in hint) + "</ul></div>" if hint else "")
          + '<div class="box"><small>Monatlich: Drawdown prüfen und Schwellen anpassen (Parameter in optionen_config.json). Ein Backtest ist mit freien Daten nicht möglich (keine historischen Optionspreise).</small></div>')
    nav = '<div class="tabs">' + "".join(f'<button type="button" class="upd" id="b{i}" onclick="tab({i})">{n}</button>' for i, n in enumerate(("0 Übersicht", "1 Markt &amp; Regime", "2 Kandidaten", "3 Portfolio-Risiko", "4 Journal"))) + "</div>"
    bodies = "".join(f'<section class="tab" id="tab{i}" hidden>{x}</section>' for i, x in enumerate((t0, t1, t2, t3, t4)))
    fe = "".join(f"<li>{esc(f)}</li>" for f in FEHLER) or "<li>keine</li>"
    foot = (f'<h2>Konfiguration</h2><div class="box"><small>Datei <b>optionen_config.json</b> (optional). Alle Schwellen sind Parameter: kapital, max_verlust_pct, gesamt_limit_pct, iv_verkaufen, iv_kaufen, iv_z, dte_ziel, delta_short, breite_pct, '
            'min_oi, max_spread_pct, stop_praemie_pct, gewinn_pct, dte_exit, watchlist, limits. Beispiel:</small><pre style="font-size:.7rem;overflow-x:auto">'
            + esc('{"kapital": 100000, "max_verlust_pct": 2.0, "watchlist": ["SPY", "AAPL"],\n "positionen": [{"ticker": "AAPL", "strategie": "Bull Put Spread", "legs": [\n   {"typ": "put", "strike": 200, "verfall": "2027-01-15", "menge": -1, "preis": 2.35},\n   {"typ": "put", "strike": 195, "verfall": "2027-01-15", "menge": 1, "preis": 1.40}]}],\n'
                   ' "journal": [{"strategie": "Bull Put Spread", "ticker": "MSFT", "pnl": 85, "risiko": 400, "haltedauer": 18, "ivr": 72, "gex": "positiv", "regeln": true, "datum_aus": "2026-12-10", "notiz": "ruhig"}]}')
            + '</pre></div><h2>Fehlende oder verzögerte Daten</h2><div class="box"><ul>' + fe + '</ul></div><h2>Nicht enthalten</h2><div class="box"><small>Backtest (keine historischen Optionspreise frei verfügbar; stattdessen Paper-Tracker); '
            'automatische GEX-Berechnung; IV-Historie je Aktie nur über CBOE-Volatilitätsindizes (SPY, QQQ, IWM, AAPL, AMZN, GOOGL) oder die eigene tägliche Speicherung (verlässlich ab 60 Tagen); Strangles, PMCC, ZEBRA, Collar und Earnings-Trading; '
            'Rho/Gamma-Limits sind grobe Parameter. Yahoo-Optionsdaten können verzögert oder lückenhaft sein, die IV ist teils ungenau. Hinweis zum Broker: Prüfe, ob SPY/QQQ-Optionen für dich handelbar sind (EU-Vorgaben) und wie Termingeschäfte besteuert werden. '
            'Optionshandel kann zu erheblichen Verlusten führen, dies ist keine Anlageberatung.</small></div>')
    css = re.search(r"<style>.*?</style>", inv.TPL, re.S).group(0).replace("</style>", EXTRA + "</style>")
    upd = re.search(r"<script>\(function\(\)\{var b=.*?\}\)\(\);</script>", inv.TPL, re.S).group(0).replace("__TOKEN__", os.environ.get("DASH_TOKEN", ""))
    data = dict(vix=S.get("vixh"), eq=S.get("eq"), t={})
    for a in cand:
        k = a["k"]
        d = {}
        if k:
            x, rv = k["x"], k["rv"]
            r5 = [k["pct"], k["rank"], (max(-3, min(3, k["z"])) + 3) / 6 * 100, (max(-50, min(100, k["vrp"])) + 50) / 150 * 100, (max(-3, min(3, k["vz"])) + 3) / 6 * 100]
            d["h"] = dict(d=[f"{i:%Y-%m-%d}" for i in x.index], iv=inv.ser(x * 100), rv=inv.ser(rv * 100), p40=round(k["p40"] * 100, 1), p70=round(k["p70"] * 100, 1), r=[round(v, 1) for v in r5])
        if a.get("plan"):
            d["p"] = dict(pf=a["plan"]["pf"], oi=a["plan"]["oi"])
        data["t"][a["t"]] = d
    return (f'<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Optionen-Dashboard</title>'
            f'<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>{css}</head><body><header class="bar"><div class="in"><span class="brand">S&amp;P 500</span><span class="nav">Optionen</span>'
            f'<div class="acts"><a class="lnk" href="heute.html">Heute →</a><a class="lnk" href="index.html">Markt →</a><a class="lnk" href="investor.html">Investor →</a><a class="lnk" href="swing.html">Swing →</a>'
            f'<button class="upd" id="upd" type="button">⟳ Update</button></div><span class="stand">Stand {inv.JETZT:%d.%m.%Y %H:%M} · Yahoo Finance (ggf. verzögert) · <a href="optionen.csv">CSV</a> · '
            f'Regelbasierte Entscheidungshilfe, keine Anlageberatung. Optionshandel kann zu erheblichen Verlusten führen.</span></div></header><main>{nav}{bodies}{foot}</main>{upd}'
            f'<script>const D={json.dumps(data)};' + JS + '</script></body></html>')


EXTRA = (".tbl{border-collapse:collapse;font-size:.78rem;width:100%}.tbl th{color:var(--m);font-weight:600;text-align:left;padding:5px 6px;white-space:nowrap}.tbl td{padding:6px;border-top:1px solid var(--b2)}"
         ".tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:6px}.tabs .upd.on{background:var(--pill)}.lb{background:var(--b2);border-radius:6px;height:8px;overflow:hidden;margin-bottom:3px}.lbf{height:8px}"
         ".i{color:var(--m);font-size:.8rem}select,input{background:var(--card);color:var(--t);border:1px solid var(--b);border-radius:6px;padding:4px}pre{margin:6px 0}label{font-size:.85rem;margin-right:8px}")
JS = r"""const dk=matchMedia("(prefers-color-scheme: dark)").matches,TX=dk?"#e6e9ec":"#232a31",PU=dk?"#b794ff":"#6001d2";
Chart.defaults.font.family="Helvetica Neue,Helvetica,Arial,sans-serif";Chart.defaults.color=dk?"#9aa4af":"#5b636a";Chart.defaults.borderColor=dk?"#26303a":"#eef1f4";
const L=(l,d,c,w,x)=>Object.assign({label:l,data:d,borderColor:c,borderWidth:w||1.3,pointRadius:0,tension:0},x||{});
const base={responsive:true,interaction:{mode:"index",intersect:false},plugins:{legend:{display:true,labels:{boxWidth:10}}}};
const done={};function mk(id,cfg){const e=document.getElementById(id);if(e&&!done[id]){done[id]=1;new Chart(e,cfg)}}
function tab(n){document.querySelectorAll(".tab").forEach((x,i)=>x.hidden=i!=n);document.querySelectorAll(".tabs button").forEach((x,i)=>x.classList.toggle("on",i==n));
if(n==0&&D.eq)mk("eq0",eqc());if(n==1&&D.vix)mk("vix1",{type:"line",data:{labels:D.vix.d,datasets:[L("VIX",D.vix.iv,PU,1.6),L("Percentile 40",Array(D.vix.d.length).fill(D.vix.p40),"#0d8a4c",1,{borderDash:[4,3]}),L("Percentile 70",Array(D.vix.d.length).fill(D.vix.p70),"#d92d20",1,{borderDash:[4,3]})]},options:Object.assign({},base,{scales:{x:{ticks:{maxTicksLimit:6}}}})});
if(n==4&&D.eq)mk("eq4",eqc());}
function eqc(){return{type:"line",data:{labels:D.eq.d,datasets:[L("Kumulierte P&L (€)",D.eq.c,PU,1.8),L("Drawdown (€)",D.eq.dd,"#d92d20",1.2,{fill:true,backgroundColor:"#d92d2022"})]},options:Object.assign({},base,{scales:{x:{ticks:{maxTicksLimit:6}}}})}}
function sel(t){document.querySelectorAll(".det").forEach(x=>x.hidden=x.id!=="det-"+t);document.querySelectorAll(".pln").forEach(x=>x.hidden=x.id!=="pln-"+t);
const s=document.getElementById("sel");if(s)s.value=t;const d=D.t[t]||{};
if(d.h){const h=d.h,n=h.d.length,f=v=>Array(n).fill(v);
mk("iv-"+t,{type:"line",data:{labels:h.d,datasets:[L("Implizite Vola (%)",h.iv,PU,1.6),L("Percentile 40",f(h.p40),"#0d8a4c",1,{borderDash:[4,3]}),L("Percentile 70",f(h.p70),"#d92d20",1,{borderDash:[4,3]})]},options:Object.assign({},base,{scales:{x:{ticks:{maxTicksLimit:6}}}})});
mk("vr-"+t,{type:"line",data:{labels:h.d,datasets:[L("Implizit (%)",h.iv,PU,1.5),L("Realisiert RV20 (%)",h.rv,"#ff9500",1.5)]},options:Object.assign({},base,{scales:{x:{ticks:{maxTicksLimit:6}}}})});
mk("rd-"+t,{type:"radar",data:{labels:["IV Pctl","IV Rank","IV-Z","VRP","VRP-Z"],datasets:[{label:t,data:h.r,borderColor:PU,backgroundColor:PU+"33"}]},options:{scales:{r:{min:0,max:100,ticks:{display:false}}},plugins:{legend:{display:false}}}})}
if(d.p){const p=d.p;mk("pf-"+t,{type:"line",data:{labels:p.pf.x,datasets:[L("P&L bei Verfall (€/Kontrakt)",p.pf.y,TX,1.8,{yAxisID:"y"}),L("Wahrscheinlichkeitsdichte",p.pf.d,"#9aa0a6",1,{yAxisID:"d",fill:true,backgroundColor:"#9aa0a622"})]},options:Object.assign({},base,{scales:{x:{ticks:{maxTicksLimit:7}},d:{display:false,min:0,max:4}}})});
mk("oi-"+t,{type:"bar",data:{labels:p.oi.k,datasets:[{label:"Call-OI",data:p.oi.c,backgroundColor:"#0d8a4c88"},{label:"Put-OI",data:p.oi.p,backgroundColor:"#d92d2088"}]},options:Object.assign({},base,{scales:{x:{ticks:{maxTicksLimit:8}}}})})}}
function flt(){const r=document.getElementById("f1").value,e=document.getElementById("f2").checked,v=document.getElementById("f3").checked,q=document.getElementById("f4").value.toUpperCase();
document.querySelectorAll("tr.cand").forEach(x=>{x.hidden=(r&&x.dataset.reg!==r)||(e&&x.dataset.earn==="1")||(v&&x.dataset.vrp!=="1")||(q&&!x.dataset.t.includes(q))})}
["f1","f2","f3","f4"].forEach(i=>{const e=document.getElementById(i);if(e)e.oninput=flt});
tab(0);const f0=Object.keys(D.t)[0];if(f0)sel(f0);"""


def main():
    out = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--out=")), "optionen.html")
    S["cfg"], S["hist"] = config(), hist_laden()
    S["heute"], S["schreiben"] = pd.Timestamp.now().normalize(), not us_offen()

    def arbeit():
        try:
            S["fx"] = float(inv.hist("EURUSD=X", "1mo").iloc[-1])
        except Exception:
            S["fx"] = 1.08
            FEHLER.append("EUR/USD nicht verfügbar, 1,08 angenommen")
        for f in (markt, positionen, kandidaten, paper, journal):
            f()

    th = threading.Thread(target=arbeit, daemon=True)
    th.start()
    th.join(600)
    haengt = th.is_alive()
    if haengt:
        FEHLER.append("Zeitlimit (10 Min.): nicht alle Abschnitte fertig")
    p = Path(out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(render(), encoding="utf-8")
    pd.DataFrame([dict(Ticker=a["t"], Kurs=round(a["spot"], 2), Trend=a["trend"], IV_Pctl=None if not a["k"] else round(a["k"]["pct"]), IV_Rank=None if not a["k"] else round(a["k"]["rank"]),
                       IV_Z=None if not a["k"] else round(a["k"]["z"], 2), VRP=None if not a["k"] else round(a["k"]["vrp"]), VRP_Z=None if not a["k"] else round(a["k"]["vz"], 2),
                       Earnings_Tage=a["earn"], PC_OI=None if not a.get("pc") else round(a["pc"][0], 2), Regime=a["reg"], Ampel=a["amp"], Strategie=(a.get("plan") or {}).get("strat")) for a in S.get("cand", [])]).to_csv(p.with_suffix(".csv"), index=False, sep=";", encoding="utf-8-sig")
    idx = S.get("idx", {})
    amp = idx.get("amp")
    p.with_name("optionen_state.json").write_text(json.dumps({"erstellt": f"{inv.JETZT:%Y-%m-%d %H:%M}", "code": amp, "titel": f"Vola-Regime {idx.get('reg', '?')}", "text": f"{idx.get('strat', '')} · {idx.get('regel', '')[:120]}",
                                                              "alerts": S.get("alerts", []), "gruen": [a["t"] for a in S.get("cand", []) if a["amp"] == "G"]}), encoding="utf-8")
    p.with_name("optionen_history.json").write_text(json.dumps(S["hist"]), encoding="utf-8")
    print(f"gespeichert: {p.resolve()} ({len(S.get('cand', []))} Basiswerte, {len(FEHLER)} Fehler)")
    for f in FEHLER:
        print("  Fehler:", f)
    if haengt:
        sys.stdout.flush()
        os._exit(0)


if __name__ == "__main__":
    main()
