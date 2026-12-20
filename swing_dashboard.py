#!/usr/bin/env python3
"""S&P-500 Long-Only Swing-Trading Dashboard (regelbasiert, keine Handelsempfehlung).
Benötigt investor_dashboard.py im selben Ordner (gemeinsame Datenfunktionen und Design).
python swing_dashboard.py [--out=public/swing.html]   -> swing.html + swing.csv
Einstellungen, offene Positionen und Journal: swing_config.json (optional, siehe Seite)."""
import html as H
import io, json, math, os, re, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import numpy as np
import pandas as pd
import requests
import yfinance as yf
import investor_dashboard as inv

UA, FEHLER, FARBE, S = inv.UA, inv.FEHLER, inv.FARBE, {}
WIKI = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
ETF = {"Information Technology": "XLK", "Financials": "XLF", "Health Care": "XLV", "Consumer Discretionary": "XLY",
       "Consumer Staples": "XLP", "Energy": "XLE", "Industrials": "XLI", "Materials": "XLB", "Utilities": "XLU",
       "Real Estate": "XLRE", "Communication Services": "XLC"}
STATUS = {"G": ("Grün – Long-Kandidaten vollständig zulassen", "Alle A- und B-Kandidaten zugelassen."),
          "Y": ("Gelb – nur hochqualitative A-Setups", "Nur A-Setups zugelassen, B-Kandidaten nur zur Beobachtung."),
          "R": ("Rot – keine neuen Longs", "Keine neuen Longs; bestehende Positionen prüfen. Kandidaten nur zur Beobachtung."),
          "E": ("Einstiegszone – erhöhte Aufmerksamkeit für A-Setups", "A-Setups zugelassen, Aufmerksamkeit erhöht.")}
VOR = "Prüfe Katalysator, Earnings-Termin und Stop selbst; Ausführung manuell."


def esc(x):
    return H.escape(str(x))


def n2(x, d=2):
    return "n/a" if x is None or pd.isna(x) else f"{x:,.{d}f}"


def cp(x):
    return "n/a" if x is None or pd.isna(x) else f'<span class="{"up" if x >= 0 else "dn"}">{x:+.1f} %</span>'


def bg(v, sc):
    return f"background:rgba({'46,158,91' if v >= 0 else '211,58,58'},{min(abs(v) / sc, 1) * .7:.2f})"


def tbl(head, rows):
    h = "<tr>" + "".join(f"<th>{esc(x)}</th>" for x in head) + "</tr>"
    h += "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="box" style="overflow-x:auto"><table class="tbl">{h}</table></div>'


def zeile(n, v, i=""):
    return f'<div class="r"><div class="n">{esc(n)}</div><div class="v">{v}</div><div class="i">{esc(i)}</div></div>'


def config():
    c = {"kapital": 100000, "risiko_pct": 0.75, "positionen": [], "journal": []}
    try:
        c.update(json.loads(Path("swing_config.json").read_text(encoding="utf-8")))
    except FileNotFoundError:
        pass
    except Exception as e:
        FEHLER.append(f"swing_config.json: {type(e).__name__} {str(e)[:80]}")
    return c


@inv.schritt
def laden():
    tab = pd.read_html(io.StringIO(requests.get(WIKI, headers=UA, timeout=30).text))[0]
    tab["Symbol"] = tab["Symbol"].str.replace(".", "-", regex=False)
    S["tab"] = tab.set_index("Symbol")
    tick, teile, t0 = tab["Symbol"].tolist(), [], time.time()
    for i in range(0, len(tick), 100):
        if time.time() - t0 > 330:
            FEHLER.append(f"Kursdaten: Zeitlimit, nur {i} von {len(tick)} Aktien geladen")
            break
        try:
            teile.append(yf.download(tick[i:i + 100], period="2y", progress=False, auto_adjust=True, timeout=30))
        except Exception as e:
            FEHLER.append(f"Kursdaten Block {i}: {type(e).__name__}")
    d = pd.concat(teile, axis=1)
    for k, f in (("C", "Close"), ("H", "High"), ("L", "Low"), ("O", "Open"), ("V", "Volume")):
        S[k] = d[f].dropna(axis=1, how="all")
    tr = np.maximum(S["H"] - S["L"], np.maximum((S["H"] - S["C"].shift()).abs(), (S["L"] - S["C"].shift()).abs()))
    S["ATR"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    S["OBV"] = (np.sign(S["C"].diff()) * S["V"].reindex(columns=S["C"].columns)).fillna(0).cumsum()  # On-Balance-Volume


def fng():
    h = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
         "Accept": "application/json, text/plain, */*", "Origin": "https://edition.cnn.com", "Referer": "https://edition.cnn.com/"}
    r = requests.get("https://production.dataviz.cnn.io/index/fearandgreed/graphdata", headers=h, timeout=(5, 15))
    r.raise_for_status()
    f = r.json()["fear_and_greed"]
    return float(f["score"]), f["rating"]


@inv.schritt
def markt():
    C = S["C"]
    spx = inv.hist("^GSPC")
    S["spx"] = spx
    c = spx.iloc[-1]
    m = {n: spx.rolling(n).mean() for n in (20, 50, 100, 200)}
    pr = lambda n: (c / spx.iloc[-1 - n] - 1) * 100
    hi, lo, ath = spx.iloc[-252:].max(), spx.iloc[-252:].min(), spx.max()
    dd = (c / ath - 1) * 100
    sl = {(n, k): (m[n].iloc[-1] / m[n].iloc[-1 - k] - 1) * 100 for n in (50, 200) for k in (20, 50)}
    dist = {n: (c / m[n].iloc[-1] - 1) * 100 for n in m}
    rows = S.setdefault("mk", [])
    q = f"Yahoo ^GSPC, Schluss {spx.index[-1]:%d.%m.%Y}"
    rows.append(zeile("S&P 500", f"{c:,.0f}", f"Tag {pr(1):+.2f} % · Woche {pr(5):+.2f} % · Monat {pr(21):+.2f} % · Jahr {pr(252):+.2f} % · {q}"))
    rows.append(zeile("SMA 20 / 50 / 100 / 200", " / ".join(f"{m[n].iloc[-1]:,.0f}" for n in m),
                      "Abstand " + " / ".join(f"{dist[n]:+.1f} %" for n in m)))
    rows.append(zeile("52W-Hoch / -Tief / ATH", f"{hi:,.0f} / {lo:,.0f} / {ath:,.0f}", f"Drawdown vom ATH {dd:.1f} %"))
    rows.append(zeile("Steigung SMA 50 / SMA 200", f"{sl[(50, 20)]:+.2f} % / {sl[(200, 20)]:+.2f} %",
                      f"über 20 Tage; über 50 Tage: {sl[(50, 50)]:+.2f} % / {sl[(200, 50)]:+.2f} %"))
    b = {n: (C > C.rolling(n).mean()).sum(axis=1) / C.rolling(n).mean().notna().sum(axis=1) * 100 for n in (20, 50, 200)}
    ch = C.diff()
    adv, dec = (ch > 0).sum(axis=1), (ch < 0).sum(axis=1)
    nh, nl = (C >= C.rolling(252).max()).sum(axis=1), (C <= C.rolling(252).min()).sum(axis=1)
    rows.append(zeile("Aktien über SMA 20 / 50 / 200", " / ".join(f"{b[n].iloc[-1]:.0f} %" for n in b),
                      f"5-Tage-Änderung SMA 50: {b[50].iloc[-1] - b[50].iloc[-6]:+.0f} PP · Quelle: aktuelle S&P-500-Mitglieder (Yahoo)"))
    rows.append(zeile("Advance/Decline heute · A/D-Linie 20 T", f"{adv.iloc[-1]} / {dec.iloc[-1]}", f"A/D-Linie 20 Tage: {(adv - dec).iloc[-20:].sum():+.0f}"))
    rows.append(zeile("Neue 52W-Hochs / -Tiefs", f"{nh.iloc[-1]} / {nl.iloc[-1]}", f"Netto {nh.iloc[-1] - nl.iloc[-1]:+d}"))
    mo = []
    for d in (21, 63, 126, 252):
        r = C.iloc[-1] / C.iloc[-1 - d] - 1
        mo.append(f"{(r > 0).sum() / r.notna().sum() * 100:.0f} %")
    rows.append(zeile("Aktien mit positivem Momentum 1/3/6/12 M", " / ".join(mo)))
    v = inv.hist("^VIX", "2y")
    vix = v.iloc[-1]
    lr = np.log(spx).diff()
    rows.append(zeile("VIX / Ø 3 Monate", f"{vix:.1f} / {v.rolling(63).mean().iloc[-1]:.1f}",
                      "Realisierte Vola 10/20/60 T: " + " / ".join(f"{lr.iloc[-n:].std() * np.sqrt(252) * 100:.1f} %" for n in (10, 20, 60))))
    try:  # Sentiment: nur Kontext, kein Filter
        sc, rt_ = fng()
        txt = "Gier: nicht nachjagen, Positionsgröße prüfen" if sc > 80 else "Angst: Selektivität erhöhen, bevorzugt A-Setups" if sc < 20 else "neutral bis moderat"
        rows.append(zeile("Sentiment: CNN Fear & Greed", f"{sc:.0f} ({rt_})", txt + " – Kontext, kein Filter"))
    except Exception as e:
        FEHLER.append(f"Fear & Greed: {type(e).__name__}")
    try:
        v3 = inv.hist("^VIX3M", "6mo").iloc[-1]
        rows.append(zeile("VIX-Terminstruktur (VIX/VIX3M)", f"{vix / v3:.2f}", ">1 = Backwardation (Stress), <1 = normal (Contango)"))
    except Exception as e:
        FEHLER.append(f"VIX3M: {type(e).__name__}")
    for k, n in (("DGS10", "Rendite 10J"), ("DGS2", "Rendite 2J"), ("DGS30", "Rendite 30J"), ("T10Y2Y", "Zinskurve 10J−2J")):
        s = inv.fr(k)
        if s is not None:
            rows.append(zeile(n, f"{s.iloc[-1]:.2f} %", f"20 T: {(s.iloc[-1] - s.iloc[-21]) * 100:+.0f} bp" if len(s) > 21 else ""))
    hy = inv.fr("BAMLH0A0HYM2")
    if hy is not None:
        hy_chg = hy.iloc[-1] - hy.iloc[-21]
        rows.append(zeile("High-Yield-Spread", f"{hy.iloc[-1]:.2f} PP", f"20 T: {hy_chg:+.2f} PP"))
    else:
        try:
            rt = (inv.hist("HYG", "6mo") / inv.hist("IEF", "6mo")).dropna()
            c20 = (rt.iloc[-1] / rt.iloc[-21] - 1) * 100
            hy_chg = 0.6 if c20 < -2 else 0.2 if c20 < -0.5 else 0.0
            rows.append(zeile("Kredit-Proxy HYG/IEF (HY-Spread)", f"{c20:+.1f} % (20 T)", "fällt = Spreads weiten sich aus"))
            ig = (inv.hist("LQD", "6mo") / inv.hist("IEF", "6mo")).dropna()
            rows.append(zeile("Kredit-Proxy LQD/IEF (IG-Spread)", f"{(ig.iloc[-1] / ig.iloc[-21] - 1) * 100:+.1f} % (20 T)"))
        except Exception:
            hy_chg = 0.0
    b50, b200 = b[50].iloc[-1], b[200].iloc[-1]
    b50c5 = b50 - b[50].iloc[-6]
    above200 = c > m[200].iloc[-1]
    vstab = vix <= v.iloc[-4]
    if not above200 and sl[(200, 20)] < 0 and (b200 < 40 or hy_chg > 0.5):
        code = "R"
    elif dd <= -5 and -3 <= dist[200] <= 5 and b50c5 > 0 and vstab:
        code = "E"
    elif c > m[20].iloc[-1] and c > m[50].iloc[-1] and sl[(200, 20)] > 0 and b50 >= 50 and b50c5 > -5 and vix < 25:
        code = "G"
    else:
        code = "Y"
    why = (f"Index {'über' if c > m[50].iloc[-1] else 'unter'} SMA 50 ({dist[50]:+.1f} %), {'über' if above200 else 'unter'} SMA 200 ({dist[200]:+.1f} %), "
           f"SMA 200 {'steigend' if sl[(200, 20)] > 0 else 'fallend/flach'} · Breite: {b50:.0f} % über SMA 50 ({b50c5:+.0f} PP/5 T), {b200:.0f} % über SMA 200 · "
           f"VIX {vix:.1f} · Kredit {'steigend' if hy_chg > 0.5 else 'stabil'}")
    S.update(status=(code, why), vix=vix, hy_chg=hy_chg, vix5=vix / v.iloc[-6] - 1)
    if code == "R":
        S.setdefault("alerts", []).append("Marktstatus ROT: keine neuen Longs, bestehende Positionen prüfen")
    if S["vix5"] >= 0.3:
        S.setdefault("alerts", []).append(f"VIX stark gestiegen ({S['vix5'] * 100:+.0f} % in 5 Tagen)")
    if hy_chg > 0.5:
        S.setdefault("alerts", []).append("Kredit-Spreads weiten sich deutlich aus")


@inv.schritt
def sektoren():
    C = S["C"]
    p = yf.download(list(ETF.values()) + ["SPY"], period="2y", progress=False, auto_adjust=True, timeout=30)["Close"].ffill()
    per = {"1T": 1, "1W": 5, "1M": 21, "3M": 63, "6M": 126, "12M": 252}
    r = pd.DataFrame({k: (p.iloc[-1] / p.iloc[-1 - n] - 1) * 100 for k, n in per.items()}).rename(index={v: k for k, v in ETF.items()})
    spy = r.loc["SPY"]
    r = r.drop("SPY")
    rs = pd.DataFrame({f"RS {k}": r[k] - spy[k] for k in ("1M", "3M", "6M")})
    sec = S["tab"]["GICS Sector"].reindex(C.columns)
    last = C.iloc[-1]
    pa = {n: (last > C.rolling(n).mean().iloc[-1]).groupby(sec).mean() * 100 for n in (20, 50, 200)}
    d1 = C.diff().iloc[-1]
    adr = (d1 > 0).groupby(sec).mean() - (d1 < 0).groupby(sec).mean()
    nhl = ((last >= C.rolling(252).max().iloc[-1]).groupby(sec).sum() - (last <= C.rolling(252).min().iloc[-1]).groupby(sec).sum()) / sec.value_counts()
    rk = lambda s: s.rank(pct=True)
    score = (0.40 * rs.apply(rk).mean(axis=1) + 0.25 * (rk(pa[50]) + rk(pa[200])) / 2 + 0.20 * (rk(adr) + rk(nhl)) / 2) / 0.85 * 100
    df = pd.concat([score.rename("Score"), r[list(per)], rs, pa[20].rename("%>20"), pa[50].rename("%>50"), pa[200].rename("%>200"),
                    adr.rename("A/D"), nhl.rename("NH−NL")], axis=1).sort_values("Score", ascending=False)
    S.update(sek=df, top=list(df.index[:4]), sekperf=r, spyperf=spy)
    for n in df.index:
        if rs.loc[n, "RS 6M"] > rs["RS 6M"].sort_values(ascending=False).iloc[3] and rs["RS 1M"].rank(ascending=False)[n] >= 7:
            S.setdefault("alerts", []).append(f"Sektorrotation: {n} verliert relative Stärke (1M-RS schwach, 6M-RS stark)")
            S.setdefault("rot", []).append(n)


def ps(c, h, l, o, v, a, sec_top):
    """Setup-Erkennung: Gap, Breakout, Pullback, Sektor-Momentum."""
    m20, av = c.rolling(20).mean(), v.rolling(20).mean()
    px, vr = c.iloc[-1], v.iloc[-1] / av.iloc[-1]
    kontr = (h - l).iloc[-6:-1].mean() <= 0.85 * (h - l).iloc[-25:-5].mean()  # Volatilitätskontraktion vor dem Ausbruch
    for k in range(4):
        i = -1 - k
        if o.iloc[i] / c.iloc[i - 1] - 1 >= 0.03 and v.iloc[i] >= 1.5 * av.iloc[i] and px >= l.iloc[i] and px <= h.iloc[i] + a:
            tr = h.iloc[i]
            return dict(typ="News-/Earnings-Gap", trig=tr, entry=max(px, tr + 0.01), struct=l.iloc[i] - 0.1 * a, reached=k > 0 and px > tr,
                        text=f"Gap nach oben ({(o.iloc[i] / c.iloc[i - 1] - 1) * 100:+.1f} %) auf {vr:.1f}-fachem Volumen. Einstieg nach erster Konsolidierung über dem Gap-Tag-Hoch {tr:.2f}; Stop unter dem Gap-Tag-Tief.")
    lvl = h.iloc[-21:-1].max()
    if px > lvl and vr >= 1.5 and px <= lvl + a and kontr:
        return dict(typ="Breakout", trig=lvl, entry=px, struct=l.iloc[-10:].min() - 0.1 * a, reached=True,
                    text=f"Schlusskurs über dem 20-Tage-Hoch {lvl:.2f} bei {vr:.1f}-fachem Volumen. Stop unter der Basis der letzten 10 Tage.")
    if lvl * 0.98 <= px <= lvl and kontr:
        return dict(typ="Breakout", trig=lvl, entry=lvl * 1.001, struct=l.iloc[-10:].min() - 0.1 * a, reached=False,
                    text=f"Kurs knapp unter dem 20-Tage-Hoch {lvl:.2f}. Kauf erst bei Schlusskurs darüber mit mind. 1,5-fachem Volumen.")
    if l.iloc[-5:].min() <= m20.iloc[-1] * 1.01 and px > m20.iloc[-1] * 0.99 and px <= 0.98 * h.iloc[-20:].max() and v.iloc[-5:-1].mean() <= av.iloc[-1]:
        ok = px > h.iloc[-2] and px > m20.iloc[-1]
        return dict(typ="Pullback im Aufwärtstrend", trig=h.iloc[-1], entry=px if ok else h.iloc[-1] + 0.01, struct=l.iloc[-5:].min() - 0.1 * a, reached=ok,
                    text=f"Rücksetzer zum SMA 20 ({m20.iloc[-1]:.2f}) im intakten Trend. Kauf bei Bestätigung über dem Hoch des Vortags; Stop unter dem Pullback-Tief.")
    if sec_top and px > h.iloc[-11:-1].max() and px <= h.iloc[-11:-1].max() + a:
        tr = h.iloc[-11:-1].max()
        return dict(typ="Sektor-Momentum", trig=tr, entry=px, struct=l.iloc[-10:].min() - 0.1 * a, reached=True,
                    text=f"Starker Sektor, Aktie bricht über das 10-Tage-Hoch {tr:.2f} aus. Stop unter dem 10-Tage-Tief.")


def plan(t, su, cfg):
    a, h = S["ATR"][t].dropna().iloc[-1], S["H"][t].dropna()
    entry = su["entry"]
    stop = min(su["struct"], entry - 1.5 * a)  # konservativer = weiter entfernter Stop
    dist = entry - stop
    if dist <= 0 or dist > 2.0 * a:
        return None
    res = h.iloc[-121:-1].max()
    potr = 3.0 if entry >= 0.98 * res else (res - entry) / dist
    if potr < 2.0:
        return None
    rp = min(cfg["risiko_pct"], 0.5) if (S.get("vix", 0) > 25 or dist > 1.6 * a) else cfg["risiko_pct"]
    if S.get("status", ("Y",))[0] == "Y":
        rp = rp * 0.5  # Marktstatus Gelb: halbe Positionsgröße
    risk_eur = cfg["kapital"] * rp / 100
    return dict(a=a, stop=stop, dist=dist, sp=dist / entry * 100, sa=dist / a, z1=entry + 1.5 * dist, z2=entry + max(2.0, min(3.0, potr)) * dist,
                potr=potr, rp=rp, risk=risk_eur, shares=int(risk_eur * S["fx"] // dist), days=int(np.clip(round(3 * dist / a), 3, 14)))


def info(t):
    o = dict(earn=None, sur=None, exdiv=None, news=[])
    try:
        tk = yf.Ticker(t)
        try:
            cal = tk.calendar
            ed, xd = cal.get("Earnings Date"), cal.get("Ex-Dividend Date")
            o["earn"] = pd.Timestamp(ed[0]).normalize() if ed else None
            o["exdiv"] = pd.Timestamp(xd).normalize() if xd else None
        except Exception:
            pass
        try:
            e = tk.get_earnings_dates(limit=8)
            o["sur"] = float(e[e["Reported EPS"].notna()]["Surprise(%)"].iloc[0])
        except Exception:
            pass
        try:
            for it in (tk.news or [])[:2]:
                c = it.get("content", it)
                u = (c.get("canonicalUrl") or {}).get("url") or c.get("link") or it.get("link")
                if c.get("title") and u:
                    o["news"].append((c["title"], u))
        except Exception:
            pass
    except Exception:
        pass
    return o


@inv.schritt
def screen():
    C, cfg = S["C"], S["cfg"]
    spx = S["spx"].reindex(C.index).ffill()
    sec = S["tab"]["GICS Sector"].reindex(C.columns)
    m20, m50, m200 = (C.rolling(n).mean().iloc[-1] for n in (20, 50, 200))
    m20b = C.rolling(20).mean().iloc[-6]
    last = C.iloc[-1]
    rt = lambda n: (last / C.iloc[-1 - n] - 1) * 100
    r1, r3, r6 = rt(21), rt(63), rt(126)
    sub = S["tab"]["GICS Sub-Industry"].reindex(C.columns)
    med = r3.groupby(sub).median()
    med = med[sub.value_counts().reindex(med.index) >= 3]
    subpct = sub.map(med.rank(pct=True)).fillna(0.5)  # Stärke der Untergruppe (Sub-Industrie)
    xs = {n: (spx.iloc[-1] / spx.iloc[-1 - n] - 1) * 100 for n in (63, 126)}
    s1, s3, s6 = (sec.map(S["sekperf"][k]) for k in ("1M", "3M", "6M"))
    avgv = S["V"].rolling(20).mean().iloc[-1]
    rsl = C.div(spx, axis=0)
    ext = (last - m20) / S["ATR"].iloc[-1].reindex(C.columns)  # Überdehnung: Abstand zum SMA 20 in ATR
    m121 = (C.iloc[-22] / C.iloc[-253] - 1) * 100  # 12-1-Monats-Momentum
    obvp = S["OBV"].reindex(columns=C.columns)
    obv_ok = ((obvp > obvp.rolling(20).mean()) & (obvp > obvp.shift(20))).iloc[-1]  # Akkumulation: OBV über 20-Tage-Schnitt und steigend
    x121 = (spx.iloc[-22] / spx.iloc[-253] - 1) * 100
    rsi = inv.rsi(C).iloc[-1]
    added = pd.to_datetime(S["tab"]["Date added"], errors="coerce").reindex(C.columns)
    subs = {"Liquidität (≥1 Mio. Aktien oder ≥20 Mio. USD)": (avgv >= 1e6) | (avgv * last >= 2e7),
            "Indexaufnahme > 10 Handelstage": ~(added > pd.Timestamp.now() - pd.Timedelta(days=14)),
            "Kurs > SMA 20": last > m20, "Kurs > SMA 50": last > m50, "Kurs > SMA 200": last > m200,
            "SMA 20 > SMA 50": m20 > m50, "SMA 50 > SMA 200": m50 > m200, "SMA 20 steigend": m20 > m20b,
            "RSI(14) 40–75": rsi.between(40, 75), "Nicht überdehnt (≤ 3 ATR über SMA 20)": ext <= 3.0, "≤ 15 % unter 52W-Hoch": last >= 0.85 * C.rolling(252).max().iloc[-1],
            "1M-Perf. > Sektor": r1 > s1, "3M-Perf. > Sektor": r3 > s3, "3M-Perf. > S&P": r3 > xs[63],
            "6M-Perf. > Sektor": r6 > s6, "6M-Perf. > S&P": r6 > xs[126],
            "RS-Linie steigend/nah 52W-Hoch": (rsl.iloc[-1] >= 0.95 * rsl.rolling(252).max().iloc[-1]) | (rsl.iloc[-1] > rsl.iloc[-21]),
            "Oberes Drittel im Sektor (3M & 6M)": (r3.groupby(sec).rank(pct=True) >= 0.67) & (r6.groupby(sec).rank(pct=True) >= 0.67)}
    frac = sum(v.astype(int) for v in subs.values()) / len(subs)
    S["trichter"] = [("S&P-500-Aktien mit Kursdaten", len(C.columns))] + [(k, int(v.sum())) for k, v in subs.items()] + [("Alle Kriterien erfüllt", int((frac == 1).sum()))]
    hard = subs["Liquidität (≥1 Mio. Aktien oder ≥20 Mio. USD)"] & subs["Indexaufnahme > 10 Handelstage"] & subs["Nicht überdehnt (≤ 3 ATR über SMA 20)"]
    rsr = ((r1 - s1) + (r3 - s3) + (r6 - s6) + (r3 - xs[63]) + (r6 - xs[126]) + (m121 - x121)).rank(pct=True)
    pool = pd.DataFrame({"f": frac, "r": rsr})[hard & (frac >= 0.9)].sort_values(["f", "r"], ascending=False).head(60)
    status = S.get("status", ("Y", ""))[0]
    sc = S["sek"]["Score"]
    kand, ausg = [], 0
    for t in pool.index:
        c, h, l, o, v = (S[k][t].dropna() for k in ("C", "H", "L", "O", "V"))
        st = sec[t] in S["top"]
        su = ps(c, h, l, o, v, S["ATR"][t].dropna().iloc[-1], st)
        pl = plan(t, su, cfg) if su else None
        if pl:
            kand.append(dict(t=t, su=su, pl=pl, f=pool.loc[t, "f"], rr=pool.loc[t, "r"], sec=sec[t], top=st, price=c.iloc[-1], chg=(c.iloc[-1] / c.iloc[-2] - 1) * 100,
                             vr=v.iloc[-1] / v.rolling(20).mean().iloc[-1], rsi=rsi[t], ext=ext[t], m121=m121[t], obv=bool(obv_ok[t]), subp=subpct[t], sub=sub[t], vol=v.iloc[-120:], rsis=inv.rsi(c).iloc[-120:], rss=(c / spx.reindex(c.index)).iloc[-120:], r1=r1[t] - s1[t], r3=r3[t] - s3[t], r6=r6[t] - s6[t], name=S["tab"].loc[t, "Security"],
                             ch=c.iloc[-120:], m20=c.rolling(20).mean().iloc[-120:], m50=c.rolling(50).mean().iloc[-120:], m200=c.rolling(200).mean().iloc[-120:]))
    with ThreadPoolExecutor(max_workers=8) as ex:
        for k, i in zip(kand, ex.map(info, [k["t"] for k in kand])):
            k["i"] = i
    heute = pd.Timestamp.now().normalize()
    out = []
    for k in kand:
        e = k["i"]["earn"]
        if e is not None and 0 <= (e - heute).days <= 14:
            ausg += 1
            continue
        sur = k["i"]["sur"]
        fund = 0.4 if sur is None else 1.0 if sur > 5 else 0.7 if sur > 0 else 0.2
        tech = 0.5 + 0.15 * (k["vr"] >= 1.5 or k["su"]["typ"].startswith("Pullback")) + 0.15 * (45 <= k["rsi"] <= 65) + 0.2 * k["obv"]
        risk = 1 - min(k["pl"]["a"] / k["price"] * 100 / 6, 1)
        k["score"] = 30 * k["rr"] + 12 * sc.get(k["sec"], 50) / 100 + 8 * k["subp"] + 20 * fund + 20 * tech + 10 * risk
        raw = "A" if (k["score"] >= 72 and k["top"] and k["f"] >= 0.94) else "B" if (k["score"] >= 58 and (k["top"] or k["f"] == 1)) else "Beobachtung"
        k["raw"] = raw
        k["cls"] = raw if (status in ("G", "E") or (status == "Y" and raw == "A" and k["su"]["typ"].startswith("Pullback"))) else "Beobachtung"
        k["state"] = "Trigger erreicht" if k["su"]["reached"] else "wartet auf Trigger"
        out.append(k)
    rets = C.pct_change().iloc[-60:]
    sel, zur = [], 0
    for k in sorted(out, key=lambda k: -k["score"]):  # Cluster vermeiden: max. 2 je Sektor, keine Zwillinge (Korrelation > 0,8)
        if len(sel) >= 20:
            break
        if sum(1 for x in sel if x["sec"] == k["sec"]) >= 2 or any(rets[k["t"]].corr(rets[x["t"]]) > 0.8 for x in sel):
            zur += 1
            continue
        sel.append(k)
    S["kand"], S["zurueck"], S["ausg"] = sel, zur, ausg
    for k in S["kand"]:
        if k["cls"] == "A" and k["su"]["reached"]:
            S.setdefault("alerts", []).append(f"Neuer A-Kandidat mit Trigger: {k['t']} ({k['su']['typ']})")


@inv.schritt
def positionen():
    cfg, C, fx = S["cfg"], S["C"], S["fx"]
    spx = S["spx"].reindex(C.index).ffill()
    rows = []
    for p in cfg["positionen"]:
        t = p["ticker"].upper().replace(".", "-")
        if t not in C.columns:
            FEHLER.append(f"Position {t}: nicht im S&P 500 oder keine Kursdaten")
            continue
        c, h, l = C[t].dropna(), S["H"][t].dropna(), S["L"][t].dropna()
        px, e, stp, n = c.iloc[-1], float(p["entry"]), float(p["stop"]), float(p["stueck"])
        z1, z2 = p.get("ziel1"), p.get("ziel2")
        r0 = e - stp
        rn = (px - e) / r0
        days = int((c.index > pd.Timestamp(p["datum"])).sum())
        sec = S["tab"].loc[t, "GICS Sector"]
        a = S["ATR"][t].dropna().iloc[-1]
        w = []
        if px <= stp:
            w.append("Stop ausgelöst – sofort schließen")
        if z2 and px >= z2:
            w.append("Ziel 2 erreicht – Ausstieg")
        elif z1 and px >= z1:
            w.append("Ziel 1 erreicht – 50 % Teilgewinn, Rest mit Trailing-Stop")
        if days >= 20:
            w.append("Haltedauer 20 Tage erreicht – grundsätzlich schließen")
        elif days >= 14:
            w.append("14 Tage: schließen, sofern kein neues Ausbruchssignal")
        elif days >= 5 and rn < 0.5:
            w.append("Zeitstopp: nach 5–10 Tagen kein Fortschritt – reduzieren/schließen prüfen")
        if px < c.rolling(50).mean().iloc[-1]:
            w.append("Kurs unter SMA 50")
        elif px < c.rolling(20).mean().iloc[-1]:
            w.append("Kurs unter SMA 20")
        rl = c / spx.reindex(c.index)
        if rl.iloc[-1] < rl.iloc[-21:-1].min():
            w.append("Relative-Stärke-Linie bricht nach unten")
        if S.get("status", ("Y",))[0] == "R":
            w.append("Marktfilter Rot")
        if sec in S.get("rot", []):
            w.append("Sektor verliert relative Stärke")
        if S.get("hy_chg", 0) > 0.5:
            w.append("Kredit-Spreads weiten sich stark aus")
        if S.get("vix5", 0) >= 0.3:
            w.append("VIX stark gestiegen")
        ns = ""
        if rn >= 1.5:
            ns = f"Trailing-Stop ab {max(l.iloc[-10:].min(), h.iloc[-max(days, 1):].max() - 2 * a):.2f} (10-Tage-Tief / 2 ATR unter Hoch)"
        elif rn >= 1:
            ns = f"Stop auf Einstieg {e:.2f} anheben"
        rows.append(dict(t=t, sec=sec, e=e, stop=stp, z1=z1, z2=z2, n=n, px=px, rn=rn, days=days, w=w, ns=ns, pnl=(px - e) * n / fx,
                         risk=max(0.0, (px - stp) * n) / fx, val=px * n / fx, d1=(px - c.iloc[-2]) * n / fx, d5=(px - c.iloc[-6]) * n / fx, c=c))
    S["pos"] = rows
    if rows:
        k = cfg["kapital"]
        tr = sum(r["risk"] for r in rows) / k * 100
        S["limits"] = [("Offene Positionen", f"{len(rows)} (max. 5)", len(rows) > 5), ("Gesamtrisiko", f"{tr:.2f} % (max. 4 %)", tr > 4),
                       ("Tages-P&L", f"{sum(r['d1'] for r in rows) / k * 100:+.2f} % (Limit −2 %)", sum(r["d1"] for r in rows) / k * 100 <= -2),
                       ("5-Tage-P&L", f"{sum(r['d5'] for r in rows) / k * 100:+.2f} % (Limit −5 %)", sum(r["d5"] for r in rows) / k * 100 <= -5)]
        ex = pd.Series({r["sec"]: 0.0 for r in rows})
        for r in rows:
            ex[r["sec"]] += r["val"] / k * 100
        cnt = pd.Series([r["sec"] for r in rows]).value_counts()
        S["exp"] = [(s, f"{ex[s]:.1f} % ({cnt[s]} Pos.)", cnt[s] > 2) for s in ex.index]
        if len(rows) > 1:
            S["corr"] = pd.DataFrame({r["t"]: r["c"].pct_change() for r in rows}).iloc[-60:].corr()
        ret = spx.pct_change().iloc[-252:]
        S["beta"] = {r["t"]: (r["c"].pct_change().iloc[-252:].cov(ret) / ret.var(), r["c"].pct_change().iloc[-60:].std() * np.sqrt(252) * 100) for r in rows}
        for r in rows:
            if r["w"]:
                S.setdefault("alerts", []).append(f"{r['t']}: {r['w'][0]}")
        for l_, v_, bad in S["limits"]:
            if bad:
                S.setdefault("alerts", []).append(f"Risikolimit verletzt: {l_} {v_}")


@inv.schritt
def kalender():
    heute = pd.Timestamp.now(tz="Europe/Berlin").normalize()
    bis = heute + pd.Timedelta(days=14)
    ev = []
    for n in ("thisweek", "nextweek"):
        try:
            r = requests.get(f"https://nfs.faireconomy.media/ff_calendar_{n}.json", headers=UA, timeout=(5, 15))
            r.raise_for_status()
            for e in r.json():
                if e.get("country") == "USD" and e.get("impact") == "High":
                    z = pd.Timestamp(e["date"])
                    z = (z.tz_localize("America/New_York") if z.tzinfo is None else z).tz_convert("Europe/Berlin")
                    if heute <= z.normalize() <= bis:
                        ev.append((z.tz_localize(None), f"{z:%H:%M} · USD · {e['title']}"))
        except Exception as e:
            FEHLER.append(f"Wirtschaftskalender {n}: {type(e).__name__} {getattr(getattr(e, 'response', None), 'status_code', '')}")
    for nm, d in inv.NOTEN.items():
        if heute.tz_localize(None) <= pd.Timestamp(d) <= bis.tz_localize(None):
            ev.append((pd.Timestamp(d), nm))
    mine = {r["t"] for r in S.get("pos", [])} | {k["t"] for k in S.get("kand", [])[:10]}
    inf = {k["t"]: k["i"]["earn"] for k in S.get("kand", [])}
    rest = [t for t in dict.fromkeys(list(mine) + inv.EARN) if t not in inf]
    with ThreadPoolExecutor(max_workers=8) as ex:
        for t, i in zip(rest, ex.map(info, rest)):
            inf[t] = i["earn"]
    for t, d in inf.items():
        if d is not None and heute.tz_localize(None) <= d <= bis.tz_localize(None):
            ev.append((d, f"Earnings {t}" + (" ★ (Position/Kandidat)" if t in mine else "")))
    S["kal"] = sorted(ev, key=lambda x: x[0])


@inv.schritt
def journal():
    js = S["cfg"]["journal"]
    if not js:
        return
    r = [(float(j["exit"]) - float(j["entry"])) / (float(j["entry"]) - float(j["stop"])) for j in js]
    w, l = [x for x in r if x > 0], [x for x in r if x <= 0]
    cum = np.cumsum(r)
    S["jr"] = [("Trades", str(len(r))), ("Trefferquote", f"{len(w) / len(r) * 100:.0f} %"), ("Ø Gewinn / Ø Verlust (R)", f"{np.mean(w) if w else 0:+.2f} / {np.mean(l) if l else 0:+.2f}"),
               ("Erwartungswert je Trade (R)", f"{np.mean(r):+.2f}"), ("Profitfaktor", f"{sum(w) / abs(sum(l)):.2f}" if l and sum(l) else "n/a"),
               ("Max. Drawdown (R)", f"{(cum - np.maximum.accumulate(cum)).min():.2f}"), ("Regelverstöße", str(sum(1 for j in js if j.get("regelverstoss"))))]


def us_offen():
    n = pd.Timestamp.now(tz="America/New_York")
    return n.weekday() < 5 and (9, 30) <= (n.hour, n.minute) < (16, 0)


def push(titel, text):
    try:
        import monitor
        monitor.push(titel, text, "default")
    except Exception as e:
        FEHLER.append(f"Push: {type(e).__name__}")


def hist_laden():
    h = {}
    try:
        h = json.loads(Path("swing_history.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        pass
    except Exception as e:
        FEHLER.append(f"swing_history.json: {type(e).__name__}")
    h.setdefault("signale", [])
    h.setdefault("tage", {})
    return h


def verfolge(sg):
    """Simuliert ein gespeichertes Signal mit den seither vorliegenden Tageskerzen (Stop vor Ziel, Kosten 0,1 % je Seite)."""
    t = sg["t"]
    if t not in S["C"].columns:
        return None
    O, Hh, L, C = (S[k][t].dropna() for k in ("O", "H", "L", "C"))
    nach = C.index[C.index > pd.Timestamp(sg["datum"])]
    stop, z1, z2 = sg["stop"], sg["z1"], sg["z2"]
    if sg["reached"]:
        ep, start = sg["entry"], 0
    else:
        ep, start = None, 0
        for j, d in enumerate(nach[:5]):
            if Hh[d] >= sg["trig"]:
                ep, start = max(O[d], sg["trig"]), j
                break
        if ep is None:
            return dict(s="verfallen") if len(nach) >= 5 else dict(s="wartet")
    dist = ep - stop
    if dist <= 0:
        return dict(s="ungültig")
    z1hit, n_ = False, 0
    for n_, d in enumerate(nach[start:start + 14], 1):
        if L[d] <= stop:
            ex = min(stop, O[d])
            break
        z1hit = z1hit or Hh[d] >= z1
        if Hh[d] >= z2:
            ex = max(z2, O[d])
            break
    else:
        if len(nach[start:]) < 14:
            return dict(s="läuft")
        ex, n_ = C[nach[start + 13]], 14
    return dict(s="geschlossen", r=round(float((ex - ep) / dist - 0.002 * ep / dist), 2), z1=bool(z1hit), n=n_)


def gstat(rows):
    r = [x["r"] for _, x in rows]
    if not r:
        return None
    w, l_ = [x for x in r if x > 0], [x for x in r if x <= 0]
    return (len(r), len(w) / len(r) * 100, float(np.mean(r)), sum(w) / abs(sum(l_)) if l_ and sum(l_) else None, np.mean([1 if x["z1"] else 0 for _, x in rows]) * 100)


@inv.schritt
def tracker():
    Hs = S["hist"]
    heute = S["C"].index[-1].strftime("%Y-%m-%d")
    code = S.get("status", (None,))[0]
    schreiben = not us_offen()  # Verlauf nur nach Börsenschluss schreiben
    for sg in Hs["signale"]:
        if sg.get("res", {}).get("s") not in ("geschlossen", "verfallen", "ungültig"):
            r = verfolge(sg)
            if r:
                sg["res"] = r
    kand = S.get("kand", [])
    vor = sorted(d for d in Hs["tage"] if d < heute)
    pv = Hs["tage"][vor[-1]] if vor else None
    aend = []
    if pv:
        S["seit"] = vor[-1]
        if pv["markt"] != code:
            aend.append(f"Marktstatus: {pv['markt']} → {code}")
        neu, alt = {k["t"] for k in kand}, set(pv["kand"])
        if neu - alt:
            aend.append("Neue Kandidaten: " + ", ".join(sorted(neu - alt)))
        if alt - neu:
            aend.append("Entfallen: " + ", ".join(sorted(alt - neu)))
        tp, tq = set(S.get("top", [])), set(pv["top"])
        if tp - tq:
            aend.append("Neu im Top-Drittel der Sektoren: " + ", ".join(sorted(tp - tq)))
        if tq - tp:
            aend.append("Aus dem Top-Drittel gefallen: " + ", ".join(sorted(tq - tp)))
    S["aend"] = aend
    if schreiben:
        erster = heute not in Hs["tage"]
        if pv and erster:
            if pv["markt"] != code and code:
                push(f"Swing: Marktstatus {pv['markt']} -> {code}", f"Marktstatus wechselt von {pv['markt']} auf {code}: {STATUS[code][0]}")
            na = [k for k in kand if k["cls"] == "A" and k["t"] not in pv.get("a", [])]
            if na:
                push("Swing: neue A-Kandidaten", "; ".join(f"{k['t']} ({k['su']['typ']}, Einstieg {k['su']['entry']:.2f}, Stop {k['pl']['stop']:.2f})" for k in na))
        have = {sg["id"] for sg in Hs["signale"]}
        for k in kand:
            i = f"{heute}:{k['t']}"
            if i not in have:
                Hs["signale"].append(dict(id=i, datum=heute, t=k["t"], typ=k["su"]["typ"], sektor=k["sec"], cls=k["cls"], score=round(k["score"]), markt=code,
                                          entry=round(float(k["su"]["entry"]), 2), stop=round(float(k["pl"]["stop"]), 2), z1=round(float(k["pl"]["z1"]), 2),
                                          z2=round(float(k["pl"]["z2"]), 2), trig=round(float(k["su"]["trig"]), 2), reached=bool(k["su"]["reached"]), obv=bool(k["obv"])))
        Hs["tage"][heute] = dict(markt=code, top=S.get("top", []), kand=[k["t"] for k in kand], a=[k["t"] for k in kand if k["cls"] == "A"], n_pos=len(S.get("pos", [])))
    lim = (pd.Timestamp(heute) - pd.Timedelta(days=400)).strftime("%Y-%m-%d")
    Hs["signale"] = [sg for sg in Hs["signale"] if sg["datum"] >= lim]
    Hs["tage"] = {d: v for d, v in sorted(Hs["tage"].items())[-120:]}
    ab = [(sg, sg["res"]) for sg in Hs["signale"] if sg.get("res", {}).get("s") == "geschlossen"]
    S["stats"] = [("Alle geschlossenen Signale", gstat(ab))]
    S["stats"] += [(f"Setup: {x}", gstat([a for a in ab if a[0]["typ"] == x])) for x in sorted({a[0]["typ"] for a in ab})]
    S["stats"] += [(f"Klasse: {x}", gstat([a for a in ab if a[0]["cls"] == x])) for x in ("A", "B", "Beobachtung")]
    S["stats"] += [(f"Marktstatus bei Signal: {x}", gstat([a for a in ab if a[0]["markt"] == x])) for x in sorted({a[0]["markt"] for a in ab if a[0]["markt"]})]
    S["stats"] += [("OBV bestätigt: ja", gstat([a for a in ab if a[0].get("obv") is True])), ("OBV bestätigt: nein", gstat([a for a in ab if a[0].get("obv") is False]))]
    S["sig_n"] = (len(Hs["signale"]), len(ab))


@inv.schritt
def backtest():
    """Backtest-Light: Breakout und Pullback mit den Kernregeln über die geladene Historie (grober Plausibilitätstest)."""
    C, Hh, L, O, V = (S[k] for k in ("C", "H", "L", "O", "V"))
    A = S["ATR"].reindex(columns=C.columns)
    sp = S["spx"].reindex(C.index).ffill()
    m20, m50, m200 = (C.rolling(n).mean() for n in (20, 50, 200))
    av = V.rolling(20).mean()
    rsl = C.div(sp, axis=0)
    base = ((C > m20) & (m20 > m50) & (m50 > m200) & (m20 > m20.shift(5)) & (C >= 0.85 * C.rolling(252).max())
            & (C / C.shift(63) - 1).gt(sp / sp.shift(63) - 1, axis=0) & (C / C.shift(126) - 1).gt(sp / sp.shift(126) - 1, axis=0)
            & ((rsl >= 0.95 * rsl.rolling(252).max()) | (rsl > rsl.shift(20))) & ((av >= 1e6) | (av * C >= 2e7))
            & ((C - m20) / A <= 3) & (inv.rsi(C) >= 40) & (inv.rsi(C) <= 75))
    lvl = Hh.rolling(20).max().shift(1)
    brk = base & (C > lvl) & (V >= 1.5 * av) & (C <= lvl + A) & ((Hh - L).rolling(5).mean().shift(1) <= 0.85 * (Hh - L).rolling(20).mean().shift(5))
    pul = base & (L.rolling(5).min() <= m20 * 1.01) & (C <= 0.98 * Hh.rolling(20).max()) & (C > Hh.shift(1)) & (V.shift(1).rolling(4).mean() <= av)
    typen = (("Breakout", brk, L.rolling(10).min() - 0.1 * A), ("Pullback", pul, L.rolling(5).min() - 0.1 * A))
    res = Hh.rolling(120).max().shift(1).to_numpy()
    mkt = (sp > sp.rolling(200).mean()).to_numpy()
    obvp = S["OBV"].reindex(columns=C.columns)
    obvv = ((obvp > obvp.rolling(20).mean()) & (obvp > obvp.shift(20))).to_numpy()
    Cv, Hv, Lv, Ov, Av = (x.to_numpy() for x in (C, Hh, L, O, A))
    n0, N = 253, len(C)

    def sim(mult):
        out = []
        for typ, sg, st in typen:
            ii, jj = np.nonzero(sg.to_numpy()[n0:N - 15])
            stv, last = st.to_numpy(), {}
            for i, j in zip(ii + n0, jj):
                if i - last.get(j, -99) < 14:
                    continue
                e, a = Cv[i, j], Av[i, j]
                stop = min(stv[i, j], e - mult * a)
                dist = e - stop
                if not (dist > 0 and dist <= 2 * a):
                    continue
                pr = 3.0 if e >= 0.98 * res[i, j] else (res[i, j] - e) / dist
                if not pr >= 2.0:
                    continue
                z2 = e + max(2.0, min(3.0, pr)) * dist
                ex = Cv[i + 14, j]
                for k in range(1, 15):
                    if Lv[i + k, j] <= stop:
                        ex = min(stop, Ov[i + k, j])
                        break
                    if Hv[i + k, j] >= z2:
                        ex = max(z2, Ov[i + k, j])
                        break
                last[j] = i
                out.append((i, typ, bool(mkt[i]), bool(obvv[i, j]), (ex - e) / dist - 0.002 * e / dist))
        return pd.DataFrame(out, columns=["i", "typ", "mkt", "obv", "r"]).dropna().astype({"mkt": bool, "obv": bool})

    def st(d):
        if len(d) == 0:
            return None
        r = d["r"]
        w, l_ = r[r > 0], r[r <= 0]
        return (len(d), (r > 0).mean() * 100, float(r.mean()), float(w.sum() / abs(l_.sum())) if len(l_) and l_.sum() else None)

    d = sim(1.5)
    dm = d[d["mkt"]]
    cut = n0 + 0.7 * (N - 15 - n0)
    S["bt"] = [("Alle Signale (ohne Marktfilter)", st(d)), ("Mit Marktfilter (S&P über SMA 200)", st(dm)),
               ("  davon Breakout", st(dm[dm["typ"] == "Breakout"])), ("  davon Pullback", st(dm[dm["typ"] == "Pullback"])),
               ("  mit OBV-Bestätigung", st(dm[dm["obv"]])), ("  ohne OBV-Bestätigung", st(dm[~dm["obv"]])),
               ("In-Sample (erste 70 % der Zeit, mit Marktfilter)", st(dm[dm["i"] < cut])), ("Out-of-Sample (letzte 30 %, mit Marktfilter)", st(dm[dm["i"] >= cut]))]
    for m in (1.25, 2.0):
        x = sim(m)
        S["bt"].append((f"Sensitivität: Stop {m} ATR (mit Marktfilter)", st(x[x["mkt"]])))
    S["bt_info"] = f"{len(C.columns)} Aktien, {N - n0 - 15} Handelstage"


def zl(n, s):
    return [esc(n), "–", "–", "–", "–", "–"] if s is None else [esc(n), str(s[0]), f"{s[1]:.0f} %", f"{s[2]:+.2f}", "n/a" if s[3] is None else f"{s[3]:.2f}", f"{s[4]:.0f} %"]


def render():
    code, why = S.get("status", (None, "Keine Daten"))
    tit, folge = STATUS.get(code, ("Keine Bewertung möglich", ""))
    cfg, b = S["cfg"], []
    b.append(f'<div class="status" style="border-left-color:{FARBE[code]}"><span class="dot" style="background:{FARBE[code]}"></span>{esc(tit)}<small style="display:block;font-weight:400">{esc(why)}</small>'
             f'<small style="display:block;font-weight:400">{esc(folge)}</small></div>')
    b.append("<h2>Hinweise / Warnungen</h2><div class=\"box\"><ul>" + ("".join(f"<li>{esc(a)}</li>" for a in S.get("alerts", [])) or "<li>keine aktiven Hinweise</li>") + "</ul></div>")
    if "aend" in S:
        b.append('<h2>Was hat sich geändert</h2><div class="box"><ul>' + ("".join(f"<li>{esc(a)}</li>" for a in S["aend"]) or "<li>keine Änderungen</li>") + "</ul><small>"
                 + (f"Vergleich mit {S['seit']}" if S.get("seit") else "Erster gespeicherter Lauf – Vergleiche ab dem nächsten Handelstag") + "</small></div>")
    b.append("<h2>1 · Marktregime</h2><div class=\"box\">" + "".join(S.get("mk", [])) + "</div>")
    if "sek" in S:
        df = S["sek"]
        cols = ["1T", "1W", "1M", "3M", "6M", "12M", "RS 1M", "RS 3M", "RS 6M"]
        rows = [[esc(n) + (" ★" if n in S["top"] else ""), f'<b>{r["Score"]:.0f}</b>'] + [f'<span style="{bg(r[c], 5 if c.startswith("RS") else 10)};padding:2px 4px">{r[c]:+.1f}</span>' for c in cols]
                + [f'{r["%>20"]:.0f}/{r["%>50"]:.0f}/{r["%>200"]:.0f}', f'{r["A/D"]:+.2f}', f'{r["NH−NL"]:+.2f}'] for n, r in df.iterrows()]
        b.append("<h2>2 · Sektor-Ranking</h2>" + tbl(["Sektor", "Score"] + cols + ["% >SMA 20/50/200", "A/D", "NH−NL"], rows)
                 + '<div class="box"><small>★ = oberes Drittel (A-Kandidaten nur hier). Score: 40 % relative Stärke 1/3/6 M, 25 % Breite, 20 % A/D und Netto-Hochs; EPS-Revisionen (15 %) liegen nicht vor, Gewichte auf 100 % normiert. Performance in %, RS = Differenz zum S&P 500 in PP.</small></div>')
    if "trichter" in S:
        b.append("<h2>3 · Aktien-Screen</h2><div class=\"box\"><small>Filter-Trichter (Anzahl Aktien, die das Kriterium erfüllen):</small><ul>" + "".join(f"<li>{esc(k)}: <b>{v}</b></li>" for k, v in S["trichter"]) + "</ul></div>")
    kd = S.get("kand", [])
    rows = [[f"<b>{esc(k['t'])}</b>", esc(k["name"]), esc(k["sec"]), f'<span class="cls c{k["cls"][0]}">{esc(k["cls"])}</span>', f"{k['score']:.0f}", esc(k["su"]["typ"]), esc(k["state"]),
             f"{k['su']['entry']:.2f}", f"{k['pl']['stop']:.2f}", f"{k['pl']['z1']:.2f} / {k['pl']['z2']:.2f}", f"{k['pl']['potr']:.1f}", str(k["pl"]["shares"])] for k in kd]
    b.append(tbl(["Ticker", "Name", "Sektor", "Klasse", "Score", "Setup", "Status", "Einstieg", "Stop", "Ziel 1 / 2", "R", "Aktien"], rows) if rows else
             '<div class="box"><i>Keine Kandidaten, die alle Regeln inkl. Chance-Risiko ≥ 2,0 erfüllen.</i></div>')
    b.append(f'<div class="box"><small>{S.get("ausg", 0)} Kandidaten wegen Earnings in den nächsten 14 Tagen (ca. 10 Handelstage) ausgeschlossen, {S.get("zurueck", 0)} wegen Cluster zurückgestellt (max. 2 je Sektor, Korrelation > 0,8). Klasse „Beobachtung“ = Marktfilter oder Sektor erlaubt keinen Einstieg. {esc(VOR)}</small></div>')
    cards, cd = "", []
    for i, k in enumerate(kd[:10]):
        e, pl, su = k["i"], k["pl"], k["su"]
        nxt = f"{e['earn']:%d.%m.%Y}" if e["earn"] is not None else "n/a"
        xd = f"{e['exdiv']:%d.%m.%Y}" if e["exdiv"] is not None else "n/a"
        news = "".join(f'<li><a href="{esc(u)}" target="_blank" rel="noopener">{esc(t)}</a></li>' for t, u in e["news"]) or "<li>keine Schlagzeile verfügbar</li>"
        cards += (f'<div class="box sc"><b>{esc(k["t"])}</b> {esc(k["name"])} · {esc(k["sec"])} <span class="cls c{k["cls"][0]}">{esc(k["cls"])}</span> Score {k["score"]:.0f}'
                  f'<div class="i">Kurs {k["price"]:.2f} ({k["chg"]:+.1f} %) · Volumen {k["vr"]:.1f}× Ø · RSI {k["rsi"]:.0f} · OBV {"bestätigt" if k["obv"] else "nicht bestätigt"} · Abstand SMA 20 {k["ext"]:.1f} ATR · 12−1M {k["m121"]:+.0f} % · Untergruppe {esc(k["sub"])} ({k["subp"] * 100:.0f}. Perz.) · RS vs. Sektor 1/3/6 M: {k["r1"]:+.0f}/{k["r3"]:+.0f}/{k["r6"]:+.0f} PP</div>'
                  f'<p style="margin:6px 0;font-size:.88rem"><b>{esc(su["typ"])}</b> ({esc(k["state"])}): {esc(su["text"])}</p>'
                  f'<div class="kv"><span>Einstieg</span><b>{su["entry"]:.2f}</b><span>Zone</span><b>{su["entry"]:.2f}–{su["entry"] + 0.5 * pl["a"]:.2f}</b>'
                  f'<span>Stop</span><b>{pl["stop"]:.2f} (−{pl["sp"]:.1f} % · {pl["sa"]:.1f} ATR)</b><span>Ziel 1 / 2</span><b>{pl["z1"]:.2f} / {pl["z2"]:.2f}</b>'
                  f'<span>Chance/Risiko</span><b>{pl["potr"]:.1f} R</b><span>Haltedauer</span><b>ca. {pl["days"]} Tage</b>'
                  f'<span>Positionsgröße</span><b>{pl["shares"]} Aktien (Risiko {pl["risk"]:.0f} € = {pl["rp"]} %)</b><span>Earnings / Ex-Div.</span><b>{nxt} / {xd}</b></div>'
                  f'<canvas id="k{i}" height="130"></canvas><canvas id="r{i}" height="45"></canvas><canvas id="s{i}" height="45"></canvas><small>Katalysator prüfen:</small><ul>{news}</ul>'
                  f'<small>Quelle: Yahoo Finance, Berechnung {inv.JETZT:%d.%m.%Y %H:%M}. EPS-Revisionen/Guidance nicht verfügbar.</small></div>')
        cd.append(dict(id=f"k{i}", d=[f"{x:%d.%m.}" for x in k["ch"].index], c=inv.ser(k["ch"]), m20=inv.ser(k["m20"]), m50=inv.ser(k["m50"]), m200=inv.ser(k["m200"]),
                       e=round(su["entry"], 2), s=round(pl["stop"], 2), z1=round(pl["z1"], 2), z2=round(pl["z2"], 2),
                       v=inv.ser(k["vol"] / 1e6), rsi=inv.ser(k["rsis"]), rs=inv.ser(k["rss"] / k["rss"].iloc[0] * 100)))
    b.append("<h2>4 · Setup-Karten</h2>" + (f'<div class="cardg">{cards}</div>' if cards else '<div class="box"><i>Keine Setup-Karten.</i></div>'))
    pos = S.get("pos", [])
    pr = [[f"<b>{esc(r['t'])}</b>", f"{r['e']:.2f}", f"{r['px']:.2f}", f'<span class="{"up" if r["rn"] >= 0 else "dn"}">{r["rn"]:+.2f} R</span>', f"{r['stop']:.2f}",
           f"{r['z1'] or 'n/a'} / {r['z2'] or 'n/a'}", f"{r['days']} / 14–20", f'{r["pnl"]:+.0f} €', esc("; ".join(r["w"]) or "keine Warnung") + (f"<br><small>{esc(r['ns'])}</small>" if r["ns"] else "")] for r in pos]
    b.append("<h2>5 · Trade-Management (offene Positionen)</h2>" + (tbl(["Ticker", "Einstieg", "Kurs", "R", "Stop", "Ziel 1 / 2", "Tage", "P&L", "Warnungen / Stop-Vorschlag"], pr) if pr else
             '<div class="box"><small>Keine offenen Positionen hinterlegt. Trage Positionen in <b>swing_config.json</b> ein (Beispiel unten).</small></div>'))
    rk = ""
    if pos:
        rk += "".join(zeile(a, f'<span class="{"dn" if bad else "up"}">{v}</span>', "Limit verletzt" if bad else "") for a, v, bad in S["limits"])
        rk += "".join(zeile("Sektor-Exposure " + s, v, "mehr als 2 Positionen im Sektor" if bad else "") for s, v, bad in S["exp"])
        rk += "".join(zeile(f"Beta / Vola {t}", f"{bt:.2f} / {vo:.0f} %", "Beta 252 T, Vola 60 T annualisiert") for t, (bt, vo) in S["beta"].items())
        if "corr" in S:
            cm = S["corr"]
            rk += f'<div class="r"><div class="n">Korrelation (60 Tage)</div><div class="i">' + "; ".join(f"{a}/{c}: {cm.loc[a, c]:.2f}{' ⚠' if cm.loc[a, c] > 0.7 else ''}" for i, a in enumerate(cm.index) for c in cm.columns[i + 1:]) + "</div></div>"
    b.append("<h2>6 · Risiko-Panel</h2><div class=\"box\">" + (rk or "<small>Ohne Positionen keine Risikoanzeige. Kapital " + f"{cfg['kapital']:,.0f} €, Risiko pro Trade {cfg['risiko_pct']} % (bei VIX > 25 oder weitem Stop 0,5 %).</small>") + "</div>")
    kal = "".join(f"<li><b>{d:%a %d.%m.}</b> {esc(t)}</li>" for d, t in S.get("kal", [])) or "<li>keine Termine gefunden</li>"
    b.append(f'<h2>7 · Ereigniskalender (10 Handelstage)</h2><div class="box"><ul>{kal}</ul></div>')
    if "jr" in S:
        b.append("<h2>8 · Journal-Auswertung</h2><div class=\"box\">" + "".join(zeile(a, v) for a, v in S["jr"]) + "</div>")
    if "stats" in S:
        sn = S.get("sig_n", (0, 0))
        b.append("<h2>9 · Signal-Tracker (Live-Auswertung)</h2>" + tbl(["Gruppe", "Signale", "Trefferquote", "Ø R (netto)", "Profitfaktor", "Ziel 1 erreicht"], [zl(n, s) for n, s in S["stats"]])
                 + f'<div class="box"><small>Jedes Signal der Kandidatenliste wird nach Börsenschluss gespeichert und danach mit den Tageskerzen simuliert (Einstieg am Trigger, Stop vor Ziel, 14-Tage-Zeitstopp, Kosten 0,1 % je Seite). '
                   f'Gespeichert: {sn[0]} Signale, davon {sn[1]} geschlossen. Aussagekräftig erst ab etwa 30 geschlossenen Signalen.</small></div>')
    if "bt" in S:
        b.append("<h2>10 · Backtest-Light</h2>" + tbl(["Auswertung", "Signale", "Trefferquote", "Ø R (netto)", "Profitfaktor"], [zl(n, s[:4] + (0,))[:5] if s else zl(n, None)[:5] for n, s in S["bt"]])
                 + f'<div class="box"><small>Grober Plausibilitätstest ({esc(S.get("bt_info", ""))}): nur Breakout und Pullback mit den Kernregeln (Trend, relative Stärke zum S&P, Liquidität, nicht überdehnt, Kontraktion bzw. Volumen), Einstieg zum Schlusskurs, '
                   'Kosten 0,1 % je Seite, ein Signal je Aktie und 14 Tage. Schwächen: aktuelle Indexmitglieder (Survivorship-Bias), kein Sektorranking, keine Fundamentaldaten/Earnings-Filter, Signalebene statt Portfolio mit Positionslimits, nur ca. 1 Jahr Daten. Kein Beleg für künftige Erträge.</small></div>')
    b.append('<h2>Konfiguration</h2><div class="box"><small>Datei <b>swing_config.json</b> im Repo (optional). Beispiel:</small><pre style="font-size:.7rem;overflow-x:auto">'
             + esc('{"kapital": 100000, "risiko_pct": 0.75,\n "positionen": [{"ticker": "NVDA", "entry": 180.5, "stop": 172.0, "ziel1": 193.0, "ziel2": 206.0, "stueck": 80, "datum": "2026-12-01"}],\n "journal": [{"ticker": "AAPL", "entry": 200, "stop": 194, "exit": 212, "regelverstoss": false}]}')
             + "</pre></div>")
    b.append("<h2>Fehlende oder verzögerte Daten</h2><div class=\"box\"><ul>" + ("".join(f"<li>{esc(f)}</li>" for f in FEHLER) or "<li>keine</li>") + "</ul></div>")
    b.append('<h2>Nicht enthalten</h2><div class="box"><small>Vollständiger Backtest auf Portfolioebene (benötigt Point-in-Time-Indexdaten; stattdessen Backtest-Light und Signal-Tracker); EPS-Revisionen, Konsens-EPS, Guidance und automatischer Katalysator (keine freie Datenquelle; Schlagzeilen und Gewinnüberraschung nur als Hinweis); '
             'Bid-Ask-Spread; Marktkapitalisierungs-Filter (alle S&P-500-Mitglieder erfüllen ≥ 5 Mrd. USD); Indexgewichte; Kontodrawdown und Trade-Journal mit Screenshots; Makrofaktor-Abhängigkeit; Push-Alarme: Trigger, Stop und Ziel über den Swing-Monitor (ntfy, ca. alle 15 Minuten, nicht in Echtzeit), Statuswechsel und neue A-Kandidaten einmal täglich nach Börsenschluss; '
             'Zeitreihendatenbank. Stop: „konservativer Wert“ wurde als der weiter entfernte Stop (Struktur oder 1,5 ATR) umgesetzt. PDF: Teilen → Drucken.</small></div>')
    css = re.search(r"<style>.*?</style>", inv.TPL, re.S).group(0).replace("</style>", EXTRA + "</style>")
    upd = re.search(r"<script>\(function\(\)\{var b=.*?\}\)\(\);</script>", inv.TPL, re.S).group(0)
    return (f'<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>S&amp;P 500 Swing-Trading</title>'
            f'<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>{css}</head><body>'
            f'<header class="bar"><div class="in"><span class="brand">S&amp;P 500</span><span class="nav">Swing-Trading</span><div class="acts"><a class="lnk" href="heute.html">Heute →</a><a class="lnk" href="index.html">Markt →</a>'
            f'<a class="lnk" href="investor.html">Investor →</a><a class="lnk" href="optionen.html">Optionen →</a><button class="upd" id="upd" type="button">⟳ Update</button></div><span class="stand">Stand {inv.JETZT:%d.%m.%Y %H:%M} · Daten Yahoo Finance (ggf. verzögert) · '
            f'<a href="swing.csv">CSV</a> · Regelbasierte Entscheidungshilfe, keine Anlageberatung</span></div></header><main>{"".join(b)}</main>{upd.replace("__TOKEN__", os.environ.get("DASH_TOKEN", ""))}'
            f'<script>const D={json.dumps(cd)};' + CHART_JS + '</script></body></html>')


CHART_JS = r"""const dk=matchMedia("(prefers-color-scheme: dark)").matches,TX=dk?"#e6e9ec":"#232a31",PU=dk?"#b794ff":"#6001d2";
Chart.defaults.font.family="Helvetica Neue,Helvetica,Arial,sans-serif";Chart.defaults.color=dk?"#9aa4af":"#5b636a";Chart.defaults.borderColor=dk?"#26303a":"#eef1f4";
const L=(l,d,c,w,x)=>Object.assign({label:l,data:d,borderColor:c,borderWidth:w||1.2,pointRadius:0,tension:0},x||{});
const base={responsive:true,interaction:{mode:"index",intersect:false},plugins:{legend:{display:false}}};
D.forEach(k=>{const n=k.d.length,f=v=>Array(n).fill(v),mv=Math.max(...k.v.filter(x=>x!==null)),id=k.id.slice(1);
new Chart(document.getElementById(k.id),{type:"bar",data:{labels:k.d,datasets:[
{label:"Volumen (Mio.)",data:k.v,yAxisID:"v",backgroundColor:dk?"#3a4553":"#dfe3e8",order:5},
L("Kurs",k.c,TX,1.6,{type:"line",order:1}),L("SMA 20",k.m20,PU,1.2,{type:"line"}),L("SMA 50",k.m50,"#ff9500",1.2,{type:"line"}),L("SMA 200",k.m200,"#9aa0a6",1.2,{type:"line"}),
L("Einstieg",f(k.e),"#1f6fd1",1,{borderDash:[4,3],type:"line"}),L("Stop",f(k.s),"#d92d20",1,{borderDash:[4,3],type:"line"}),L("Ziel 1",f(k.z1),"#0d8a4c",1,{borderDash:[4,3],type:"line"}),L("Ziel 2",f(k.z2),"#0d8a4c",1,{borderDash:[2,3],type:"line"})]},
options:Object.assign({},base,{scales:{x:{ticks:{maxTicksLimit:5}},v:{display:false,position:"right",max:mv*4,min:0}}})});
new Chart(document.getElementById("r"+id),{type:"line",data:{labels:k.d,datasets:[L("RSI(14)",k.rsi,PU,1.2),L("70",f(70),"#d92d20",.8,{borderDash:[3,3]}),L("30",f(30),"#0d8a4c",.8,{borderDash:[3,3]})]},options:Object.assign({},base,{scales:{x:{display:false},y:{min:10,max:90,ticks:{stepSize:20}}}})});
new Chart(document.getElementById("s"+id),{type:"line",data:{labels:k.d,datasets:[L("RS-Linie vs. S&P 500",k.rs,TX,1.2)]},options:Object.assign({},base,{scales:{x:{display:false}}})})});"""


EXTRA = (".tbl{border-collapse:collapse;font-size:.78rem;width:100%}.tbl th{color:var(--m);font-weight:600;text-align:left;padding:5px 6px;white-space:nowrap}"
         ".tbl td{padding:6px;border-top:1px solid #f0f2f4;vertical-align:top}.cardg{display:grid;grid-template-columns:repeat(auto-fill,minmax(310px,1fr));gap:10px}"
         ".kv{display:grid;grid-template-columns:auto 1fr;gap:3px 10px;font-size:.82rem;margin:6px 0}.kv span{color:var(--m)}"
         ".cls{border-radius:999px;padding:2px 9px;font-size:.72rem;font-weight:700;background:rgba(120,130,140,.18);color:var(--m)}.cA{background:rgba(13,138,76,.16);color:var(--up)}.cB{background:rgba(224,176,0,.2);color:#b78a00}"
         ".i{color:var(--m);font-size:.8rem}.sc small{display:block}pre{margin:6px 0}")


def main():
    out = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--out=")), "swing.html")
    S["cfg"] = config()
    S["hist"] = hist_laden()

    def arbeit():
        inv.vorladen()
        try:
            S["fx"] = float(inv.hist("EURUSD=X", "1mo").iloc[-1])
        except Exception:
            S["fx"] = 1.08
            FEHLER.append("EUR/USD nicht verfügbar, 1,08 angenommen")
        for f in (laden, markt, sektoren, screen, positionen, kalender, journal, tracker, backtest):
            f()

    th = threading.Thread(target=arbeit, daemon=True)
    th.start()
    th.join(840)
    haengt = th.is_alive()
    if haengt:
        FEHLER.append("Zeitlimit (14 Min.): nicht alle Abschnitte fertig")
    p = Path(out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(render(), encoding="utf-8")
    rows = [dict(Bereich="Kandidat", Ticker=k["t"], Klasse=k["cls"], Score=round(k["score"]), Setup=k["su"]["typ"], Status=k["state"], Einstieg=round(k["su"]["entry"], 2),
                 Stop=round(k["pl"]["stop"], 2), Ziel1=round(k["pl"]["z1"], 2), Ziel2=round(k["pl"]["z2"], 2), R=round(k["pl"]["potr"], 1), Aktien=k["pl"]["shares"]) for k in S.get("kand", [])]
    rows += [dict(Bereich="Position", Ticker=r["t"], Einstieg=r["e"], Stop=r["stop"], Ziel1=r["z1"], Ziel2=r["z2"], R=round(r["rn"], 2), Aktien=r["n"], Status="; ".join(r["w"])) for r in S.get("pos", [])]
    pd.DataFrame(rows).to_csv(p.with_suffix(".csv"), index=False, sep=";", encoding="utf-8-sig")
    st = {"erstellt": f"{inv.JETZT:%Y-%m-%d %H:%M}", "status": S.get("status", (None,))[0],
          "kandidaten": [dict(t=k["t"], typ=k["su"]["typ"], trig=round(float(k["su"]["trig"]), 2), entry=round(float(k["su"]["entry"]), 2),
                              stop=round(float(k["pl"]["stop"]), 2), z1=round(float(k["pl"]["z1"]), 2), z2=round(float(k["pl"]["z2"]), 2),
                              cls=k["cls"], erreicht=bool(k["su"]["reached"])) for k in S.get("kand", [])],
          "positionen": [dict(t=r["t"], stop=float(r["stop"]), z1=r["z1"], z2=r["z2"]) for r in S.get("pos", [])],
          "titel": STATUS.get(S.get("status", (None,))[0], ("",))[0], "text": S.get("status", (None, ""))[1], "alerts": S.get("alerts", []),
          "aenderungen": S.get("aend", []), "seit": S.get("seit"), "kalender": [[f"{d:%Y-%m-%d %H:%M}", x] for d, x in S.get("kal", [])],
          "top": [dict(t=k["t"], cls=k["cls"], typ=k["su"]["typ"], state=k["state"], entry=round(float(k["su"]["entry"]), 2), stop=round(float(k["pl"]["stop"]), 2),
                       z1=round(float(k["pl"]["z1"]), 2), z2=round(float(k["pl"]["z2"]), 2), score=round(k["score"])) for k in S.get("kand", [])[:3]],
          "pos_warn": [dict(t=r["t"], w=r["w"]) for r in S.get("pos", []) if r["w"]]}
    p.with_name("swing_state.json").write_text(json.dumps(st), encoding="utf-8")
    p.with_name("swing_history.json").write_text(json.dumps(S["hist"]), encoding="utf-8")
    print(f"gespeichert: {p.resolve()} ({len(S.get('kand', []))} Kandidaten, {len(FEHLER)} Fehler)")
    for f in FEHLER:
        print("  Fehler:", f)
    if haengt:
        sys.stdout.flush()
        os._exit(0)


if __name__ == "__main__":
    main()
