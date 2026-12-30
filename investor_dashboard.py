#!/usr/bin/env python3
"""S&P-500-Investor-Dashboard nach PDF-Spezifikation.
pip install yfinance pandas numpy requests lxml
python investor_dashboard.py [--out=public/investor.html]   (CSV landet daneben)"""
import io, json, os, re, sys, threading, time
import html as H
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd
import requests
import yfinance as yf

UA = {"User-Agent": "Mozilla/5.0"}
JETZT = pd.Timestamp.now(tz="Europe/Berlin")
FARBE = {"G": "#2e9e5b", "Y": "#e0b000", "R": "#d33a3a", "E": "#1f6fd1", None: "#999"}
K, ALERTS, FEHLER, CH, S, AREA = [], [], [], {}, {}, {}
SEK = {"XLK": "Technologie", "XLF": "Finanzen", "XLV": "Gesundheit", "XLY": "Zykl. Konsum",
       "XLP": "Basiskonsum", "XLE": "Energie", "XLI": "Industrie", "XLB": "Rohstoffe",
       "XLU": "Versorger", "XLRE": "Immobilien", "XLC": "Kommunikation"}


def kz(kachel, name, wert, amp=None, info="", quelle="", zeit=""):
    K.append(dict(kachel=kachel, name=name, wert=wert, amp=amp, info=info, quelle=quelle,
                  zeit=zeit, stand=f"{JETZT:%d.%m.%Y}"))


def schritt(f):
    def w():
        S["laeuft"] = f.__name__
        try:
            f()
        except Exception as e:
            FEHLER.append(f"{f.__name__}: {type(e).__name__} {str(e)[:90]}")
    return w


def ser(x):
    return [None if pd.isna(v) else round(float(v), 2) for v in x]


def hist(t, per="max"):
    s = yf.Ticker(t).history(period=per, auto_adjust=True)["Close"].dropna()
    s.index = s.index.tz_localize(None)
    if s.index[-1] < pd.Timestamp.now() - pd.Timedelta(days=6):
        FEHLER.append(f"{t}: Daten veraltet (letzter Wert {s.index[-1]:%d.%m.%Y})")
    return s


def fred(c):
    try:
        return _fred_csv(c)
    except Exception as e0:
        try:  # zweiter Abrufweg: Textdatei der FRED-Datenseite
            r = requests.get(f"https://fred.stlouisfed.org/data/{c}.txt", headers=UA, timeout=(5, 15))
            r.raise_for_status()
            rows = re.findall(r"^(\d{4}-\d{2}-\d{2})\s+(-?\d+\.?\d*)\s*$", r.text, re.M)
            if rows:
                return pd.Series({pd.Timestamp(a): float(b) for a, b in rows}).sort_index()
        except Exception:
            pass
        raise e0


def _fred_csv(c):
    key = os.environ.get("FRED_API_KEY")
    if key:  # optional: offizielle FRED-API, meist zuverlässiger als der CSV-Abruf von GitHub aus
        try:
            r = requests.get("https://api.stlouisfed.org/fred/series/observations", headers=UA, timeout=(5, 20),
                             params=dict(series_id=c, api_key=key, file_type="json"))
            r.raise_for_status()
            s = pd.Series({pd.Timestamp(x["date"]): pd.to_numeric(x["value"], errors="coerce") for x in r.json()["observations"]}).dropna()
            if len(s):
                return s
        except Exception:
            pass
    for i in range(2):
        try:
            r = requests.get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={c}",
                             headers=UA, timeout=(5, 20))
            r.raise_for_status()
            break
        except requests.RequestException:
            if i == 1:
                raise
            time.sleep(2)
    d = pd.read_csv(io.StringIO(r.text), index_col=0, parse_dates=True)
    return pd.to_numeric(d.iloc[:, 0], errors="coerce").dropna()


FR = {}
CODES_BASIS = ["DGS2", "DGS10", "DGS30", "T10Y2Y", "DFII10", "DBAA", "DFF", "DFEDTARU", "DFEDTARL",
         "BAMLH0A0HYM2", "BAMLC0A0CM"]
CODES = CODES_BASIS + ["PCEPILFE", "TRUCPIUS"]  # PCEPILFE/TRUCPIUS nur für die Inflations-Kachel
TRS = {"DGS2": "2 Yr", "DGS10": "10 Yr", "DGS30": "30 Yr"}


def _treasury(art="daily_treasury_yield_curve"):
    y = pd.Timestamp.now().year
    r = requests.get("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                     f"daily-treasury-rates.csv/{y}/all?type={art}"
                     f"&field_tdr_date_value={y}&page&_format=csv", headers=UA, timeout=(5, 20))
    r.raise_for_status()
    return pd.read_csv(io.StringIO(r.text), index_col=0, parse_dates=True).sort_index()


TRC, TRL = {}, threading.Lock()


def treasury(art="daily_treasury_yield_curve"):
    with TRL:
        if art not in TRC:
            try:
                TRC[art] = _treasury(art)
            except Exception as e:
                TRC[art] = e
        if isinstance(TRC[art], Exception):
            raise TRC[art]
        return TRC[art]


def hole(c):
    try:
        return fred(c)
    except Exception as e:
        err = type(e).__name__
    if c in TRS or c == "T10Y2Y":  # Ersatzquelle für Renditen
        try:
            d = treasury()
            s = d["10 Yr"] - d["2 Yr"] if c == "T10Y2Y" else d[TRS[c]]
            FEHLER.append(f"FRED {c}: {err} – Ersatz Treasury.gov")
            return pd.to_numeric(s, errors="coerce").dropna()
        except Exception:
            pass
        try:  # Ersatz 2: Yahoo (Rendite in %); 2J gibt es dort nicht, Kurve dann 10J-5J
            if c == "T10Y2Y":
                s = hist("^TNX", "1y") - hist("^FVX", "1y")
                S["kurve5"] = True
            else:
                s = hist({"DGS10": "^TNX", "DGS30": "^TYX"}[c], "1y")
            FEHLER.append(f"FRED {c}: {err} – Ersatz Yahoo")
            return s.dropna()
        except Exception:
            pass
    try:
        if c in ("DFF", "DFEDTARU", "DFEDTARL"):  # Ersatz: NY Fed (EFFR + Zielkorridor)
            r = requests.get("https://markets.newyorkfed.org/api/rates/unsecured/effr/last/1.json",
                             headers=UA, timeout=(5, 20))
            r.raise_for_status()
            x = r.json()["refRates"][0]
            v = {"DFF": x["percentRate"], "DFEDTARL": x["targetRateFrom"], "DFEDTARU": x["targetRateTo"]}[c]
            FEHLER.append(f"FRED {c}: {err} – Ersatz NY Fed")
            return pd.Series([float(v)])
        if c == "DFII10":  # Ersatz: Realrendite 10J von Treasury.gov
            d = treasury("daily_treasury_real_yield_curve")
            FEHLER.append(f"FRED {c}: {err} – Ersatz Treasury.gov")
            return pd.to_numeric(d["10 YR"], errors="coerce").dropna()
    except Exception:
        pass
    FEHLER.append(f"FRED {c}: {err}")


def ff(n):
    """Wirtschaftskalender (faireconomy.media): pro Lauf nur einmal abrufen (Zwischenspeicher für alle Dashboards),
    bei Ratenlimit (429) warten und erneut versuchen, Fehler 10 Minuten merken."""
    import tempfile
    tmp = Path(tempfile.gettempdir())
    f, m = tmp / f"ff_calendar_{n}.json", tmp / f"ff_calendar_{n}.err"
    if f.exists() and time.time() - f.stat().st_mtime < 3600:
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            pass
    if m.exists() and time.time() - m.stat().st_mtime < 600:
        raise RuntimeError(m.read_text(encoding="utf-8"))
    r = None
    for i in range(3):
        r = requests.get(f"https://nfs.faireconomy.media/ff_calendar_{n}.json", headers=UA, timeout=(5, 15))
        if r.status_code != 429:
            break
        time.sleep(10 * (i + 1))
    try:
        r.raise_for_status()
        d = r.json()
    except Exception:
        m.write_text(f"HTTP {r.status_code} (zwischengespeichert)", encoding="utf-8")
        raise
    f.write_text(json.dumps(d), encoding="utf-8")
    return d


def vorladen(codes=None):
    codes = codes or CODES
    with ThreadPoolExecutor(max_workers=len(codes)) as ex:
        for c, s in zip(codes, ex.map(hole, codes)):
            FR[c] = s


def fr(c):
    return FR.get(c)


def shiller():
    try:
        return (multpl("shiller-pe"), multpl("s-p-500-pe-ratio"), multpl("s-p-500-dividend-yield"),
                "multpl.com (Shiller-Daten)")
    except Exception as e:
        FEHLER.append(f"multpl.com: {type(e).__name__} – Ersatz github.com/datasets/s-and-p-500 (Shiller-Daten)")
    r = requests.get("https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv",
                     headers=UA, timeout=(5, 20))
    r.raise_for_status()
    d = pd.read_csv(io.StringIO(r.text), parse_dates=["Date"], index_col="Date").sort_index()
    cape = d["PE10"].dropna()
    if cape.index[-1] < pd.Timestamp.now() - pd.Timedelta(days=120):
        FEHLER.append(f"Bewertungsdaten veraltet (letzter Wert {cape.index[-1]:%m/%Y})")
    return (cape, (d["SP500"] / d["Earnings"]).dropna(), (d["Dividend"] / d["SP500"] * 100).dropna(),
            "github.com/datasets/s-and-p-500 (Shiller-Daten)")


def multpl(slug):
    r = requests.get(f"https://www.multpl.com/{slug}/table/by-month", headers=UA, timeout=(5, 15))
    r.raise_for_status()
    d = pd.read_html(io.StringIO(r.text))[0].iloc[:, :2]
    v = d.iloc[:, 1].astype(str).str.replace(r"[^\d.\-]", "", regex=True)
    return pd.Series(pd.to_numeric(v, errors="coerce").values,
                     index=pd.to_datetime(d.iloc[:, 0])).dropna().sort_index()


def stat(s, y):
    w = s[s.index >= s.index[-1] - pd.DateOffset(years=y)]
    return dict(m=w.mean(), md=w.median(), q1=w.quantile(.25), q3=w.quantile(.75),
                pr=(w <= s.iloc[-1]).mean() * 100)


def rsi(s, n=14):
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn)


@schritt
def trend():
    s = hist("^GSPC")
    S["spx"] = s
    c = s.iloc[-1]
    m = {n: s.rolling(n).mean() for n in (50, 100, 200)}
    pr = lambda n: (c / s.iloc[-1 - n] - 1) * 100
    hi, lo, ath = s.iloc[-252:].max(), s.iloc[-252:].min(), s.max()
    dd, d52 = (c / ath - 1) * 100, (c / hi - 1) * 100
    sl20, sl50 = [(m[200].iloc[-1] / m[200].iloc[-1 - n] - 1) * 100 for n in (20, 50)]
    dist = {n: (c / m[n].iloc[-1] - 1) * 100 for n in m}
    if c > m[50].iloc[-1] and c > m[200].iloc[-1] and sl20 > 0 and d52 >= -10:
        a = "G"
    elif c < m[200].iloc[-1] and sl20 < 0:
        a = "R"
    else:
        a = "Y"
    below = 0
    for v in (s < m[200])[::-1]:
        if not v:
            break
        below += 1
    S.update(trend=a, dist200=dist[200], slope20=sl20, dd=dd, below=below, lo52=lo, close=c)
    AREA["Trend"] = a
    q = f"Yahoo ^GSPC, Schluss {s.index[-1]:%d.%m.%Y}"
    kz("Trend", "S&P 500 Schlusskurs", f"{c:,.0f}", a,
       f"Tag {pr(1):+.2f} % · Woche {pr(5):+.2f} % · Monat {pr(21):+.2f} %", q, "1/5/21 Handelstage")
    for n in (50, 100, 200):
        kz("Trend", f"SMA {n}", f"{m[n].iloc[-1]:,.0f}", None, f"Abstand Index {dist[n]:+.1f} %", q, f"{n} Handelstage")
    kz("Trend", "Steigung SMA 200", f"{sl20:+.2f} % / 20 T", None, f"über 50 T: {sl50:+.2f} %", q, "20/50 Handelstage")
    kz("Trend", "52-Wochen-Hoch / -Tief", f"{hi:,.0f} / {lo:,.0f}", None, f"Abstand zum Hoch {d52:+.1f} %", q, "252 Handelstage")
    kz("Trend", "Allzeithoch / Drawdown", f"{ath:,.0f}", None, f"Drawdown {dd:.1f} %", q, "seit Beginn der Reihe")
    kz("Trend", "Tage unter SMA 200 (in Folge)", str(below), None, "", q, "")
    b = (s > m[200]).iloc[-6:]
    if b.iloc[0] != b.iloc[-1]:
        ALERTS.append("200-Tage-Linie " + ("zurückerobert" if b.iloc[-1] else "gebrochen") + " (letzte 5 Tage)")
    for t in (20, 10, 5):
        if dd <= -t:
            ALERTS.append(f"Drawdown-Schwelle {t} % erreicht (aktuell {dd:.1f} %)")
            break
    z = s.iloc[-2520:]
    CH["spx"] = dict(d=[f"{x:%Y-%m-%d}" for x in z.index], c=ser(z), m50=ser(m[50].loc[z.index]),
                     m200=ser(m[200].loc[z.index]))


@schritt
def breite():
    h = requests.get("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", headers=UA, timeout=30).text
    tab = pd.read_html(io.StringIO(h))[0]
    tick = tab["Symbol"].str.replace(".", "-", regex=False).tolist()
    sm = pd.Series(tab["GICS Sector"].values, index=tick)
    teile, t0 = [], time.time()
    for i in range(0, len(tick), 100):
        if time.time() - t0 > 300:
            FEHLER.append(f"Marktbreite: Zeitlimit, nur {i} von {len(tick)} Aktien geladen")
            break
        try:
            teile.append(yf.download(tick[i:i + 100], period="5y", progress=False, auto_adjust=True, timeout=30)["Close"])
        except Exception as e:
            FEHLER.append(f"Marktbreite Block {i}: {type(e).__name__}")
    px = pd.concat(teile, axis=1).dropna(axis=1, how="all")
    m50, m200 = px.rolling(50).mean(), px.rolling(200).mean()
    b50 = (px > m50).sum(axis=1) / m50.notna().sum(axis=1) * 100
    b200 = (px > m200).sum(axis=1) / m200.notna().sum(axis=1) * 100
    ch = px.diff()
    adv, dec = (ch > 0).sum(axis=1), (ch < 0).sum(axis=1)
    ad = (adv - dec).cumsum()
    nh = (px >= px.rolling(252).max()).sum(axis=1)
    nl = (px <= px.rolling(252).min()).sum(axis=1)
    x50, x200 = b50.iloc[-1], b200.iloc[-1]
    c200, c50 = x200 - b200.iloc[-21], x50 - b50.iloc[-6]
    sp = S["spx"].reindex(px.index).ffill()
    i60, a60 = sp.iloc[-1] / sp.iloc[-61] - 1, ad.iloc[-1] - ad.iloc[-61]
    i20 = (sp.iloc[-1] / sp.iloc[-21] - 1) * 100
    a = "G" if x200 >= 70 else "R" if x200 < 40 else "Y"
    div = ""
    if i60 > 0.01 and a60 < 0:
        div = "Divergenz: Index steigt, A/D-Line fällt – enge Rallye (Warnung)"
        a = "Y" if a == "G" else a
        ALERTS.append(div)
    elif i60 < -0.01 and a60 > 0:
        div = "Index fällt, A/D-Line steigt – tendenziell konstruktiv"
    if i20 > 0 and c200 < 0:
        div += " · Index steigt bei sinkender Breite (konzentrierte Rallye)"
    if abs(x200 - b200.iloc[-6]) >= 10:
        ALERTS.append(f"Starke Veränderung der Marktbreite (200T-Anteil {x200 - b200.iloc[-6]:+.0f} PP in 5 Tagen)")
    S.update(b200=x200, b200c20=c200, b50c5=c50)
    AREA["Breite"] = a
    q = f"Yahoo, aktuelle S&P-500-Mitglieder (Wikipedia), Schluss {px.index[-1]:%d.%m.%Y}"
    kz("Breite", "Aktien über SMA 200", f"{x200:.0f} %", a, f"20 T: {c200:+.0f} PP · >70 % breit, <40 % schwach. {div}", q, "200 Handelstage")
    kz("Breite", "Aktien über SMA 50", f"{x50:.0f} %", None, f"5 T: {c50:+.0f} PP", q, "50 Handelstage")
    kz("Breite", "Advance/Decline heute", f"{adv.iloc[-1]} / {dec.iloc[-1]}", None, f"A/D-Linie 60 T: {a60:+.0f}", q, "Tagesschluss")
    kz("Breite", "Neue 52W-Hochs / -Tiefs", f"{nh.iloc[-1]} / {nl.iloc[-1]}", None, f"Netto {nh.iloc[-1] - nl.iloc[-1]:+d}", q, "252 Handelstage")
    kz("Breite", "Aktien mit steigendem SMA 50 / SMA 200",
       f"{(m50.iloc[-1] > m50.iloc[-21]).mean() * 100:.0f} % / {(m200.iloc[-1] > m200.iloc[-21]).mean() * 100:.0f} %", None, "SMA heute vs. vor 20 T", q, "20 Handelstage")
    mo = {}
    for n, d in ((1, 21), (3, 63), (6, 126), (12, 252)):
        r = px.iloc[-1] / px.iloc[-1 - d] - 1
        mo[n] = (r > 0).sum() / r.notna().sum() * 100
    kz("Breite", "Aktien mit positivem Momentum 1/3/6/12 M", " / ".join(f"{mo[n]:.0f} %" for n in mo), None, "", q, "21/63/126/252 Handelstage")
    sec = ((px.iloc[-1] > m200.iloc[-1]).groupby(sm).mean() * 100).dropna().sort_values()
    CH["sek"] = dict(n=list(sec.index), v=[round(v, 1) for v in sec])
    n3 = 756
    CH["breadth"] = dict(d=[f"{x:%Y-%m-%d}" for x in px.index[-n3:]], b50=ser(b50.iloc[-n3:]), b200=ser(b200.iloc[-n3:]))
    a3, s3 = ad.iloc[-n3:], sp.iloc[-n3:]
    CH["ad"] = dict(d=CH["breadth"]["d"], ad=ser(a3 - a3.iloc[0]), spx=ser(s3 / s3.iloc[0] * 100))
    r = px.pct_change().iloc[-60:].corr().to_numpy(copy=True)
    np.fill_diagonal(r, np.nan)
    kz("Risiko", "Ø Korrelation der Aktien", f"{np.nanmean(r):.2f}", None, "hoch = Marktstress / Gleichlauf", q, "60 Handelstage")


@schritt
def bewertung():
    cape, pe, dy, quelle = shiller()
    S["ey"] = 100 / pe.iloc[-1]
    q = f"{quelle}, Monatswert {cape.index[-1]:%m/%Y}"
    kz("Bewertung", "Forward-P/E, P/S, P/B, EV/EBITDA", "n/a", None, "keine freie, verlässliche Quelle für Konsensschätzungen/Fundamentaldaten", "–", "–")
    for name, s, teuer in (("Shiller-CAPE", cape, True), ("Trailing-P/E", pe, True), ("Dividendenrendite", dy, False)):
        x = s.iloc[-1]
        st = {y: stat(s, y) for y in (10, 20, 30)}
        p = st[20]["pr"]
        a = ("G" if p <= 25 else "R" if p >= 75 else "Y") if teuer else ("G" if p >= 75 else "R" if p <= 25 else "Y")
        u = "x" if teuer else " %"
        z = (x - s.iloc[-120:].mean()) / s.iloc[-120:].std()
        kz("Bewertung", name, f"{x:.1f}{u}", a,
           f"20J: Ø {st[20]['m']:.1f} · Median {st[20]['md']:.1f} · Q25 {st[20]['q1']:.1f} / Q75 {st[20]['q3']:.1f} · "
           f"Perzentil 10/20/30J: {st[10]['pr']:.0f}/{p:.0f}/{st[30]['pr']:.0f} · Z-Score vs. 10J {z:+.1f}", q, "10/20/30 Jahre")
        if name == "Shiller-CAPE":
            S["cape_pr"] = p
            AREA["Bewertung"] = a
            w = s.iloc[-360:]
            CH["cape"] = dict(d=[f"{x:%Y-%m}" for x in w.index], v=ser(w), m=round(st[20]["m"], 1),
                              q1=round(st[20]["q1"], 1), q3=round(st[20]["q3"], 1))
    kz("Bewertung", "Trailing Earnings Yield", f"{S['ey']:.2f} %", None, "Kehrwert des Trailing-P/E (Forward nicht verfügbar)", q, "letzte 12 Monate")


@schritt
def zinsen():
    d = {k: fr(v) for k, v in dict(y2="DGS2", y10="DGS10", y30="DGS30", kurve="T10Y2Y", real="DFII10",
                                   baa="DBAA", ff="DFF", hi="DFEDTARU", lo="DFEDTARL").items()}
    L = lambda k: None if d[k] is None else d[k].iloc[-1]
    q = "FRED (St. Louis Fed), Tageswerte"
    ey, y10, baa = S.get("ey"), L("y10"), L("baa")
    if ey is not None and y10 is not None:
        sp = ey - y10
        S["sp"] = sp
        a = "R" if sp < 0 else "Y" if sp < 1 else "G"
        AREA["Fundament & Zinsen"] = a
        kz("Fundament & Zinsen", "Earnings Yield − 10J-Treasury (zentral)", f"{sp:+.2f} PP", a,
           f"Trailing-EY {ey:.2f} % − {y10:.2f} %. Gelb <1 PP; Rot hier schon bei negativem Spread (EPS-Revisionen fehlen)", q + " + multpl", "aktuell")
        if sp < 0:
            ALERTS.append("Earnings-Yield-Spread zur 10J-Rendite negativ")
    if ey is not None and baa is not None:
        kz("Fundament & Zinsen", "Earnings Yield − Baa-Rendite", f"{ey - baa:+.2f} PP", None, f"Baa-Rendite {baa:.2f} %", q, "aktuell")
    for k, n in (("y2", "Rendite 2J"), ("y10", "Rendite 10J"), ("y30", "Rendite 30J"), ("kurve", "Zinskurve 10J−5J (Ersatz)" if S.get("kurve5") else "Zinskurve 10J−2J"), ("real", "Realzins 10J (TIPS)")):
        if d[k] is not None:
            kz("Fundament & Zinsen", n, f"{L(k):.2f} %", None, f"20 T: {(d[k].iloc[-1] - d[k].iloc[-21]) * 100:+.0f} bp", q, "20 Handelstage")
    if d["hi"] is not None and d["lo"] is not None and d["y2"] is not None and d["ff"] is not None:
        kz("Fundament & Zinsen", "Fed-Funds-Zielkorridor", f"{L('lo'):.2f}–{L('hi'):.2f} %", None,
           f"2J-Rendite − Leitzins {L('y2') - L('ff'):+.2f} PP (<0: Markt erwartet Senkungen)", q, "aktuell")
    kz("Fundament & Zinsen", "Konsens-EPS, EPS-Revisionen, Surprise-Quote, Umsatz/Margen", "n/a", None, "keine freie, verlässliche Quelle", "–", "–")


@schritt
def risiko():
    s = S["spx"]
    v = hist("^VIX", "2y")
    x, v3 = v.iloc[-1], v.rolling(63).mean().iloc[-1]
    S["vix_chg5"] = x / v.iloc[-6] - 1
    if S["vix_chg5"] >= 0.3:
        ALERTS.append(f"VIX stark gestiegen ({S['vix_chg5'] * 100:+.0f} % in 5 Tagen)")
    hy, ig = fr("BAMLH0A0HYM2"), fr("BAMLC0A0CM")
    chg = hy.iloc[-1] - hy.iloc[-21] if hy is not None else 0
    if hy is None:  # Ersatz: HYG/IEF fällt, wenn sich Kreditspreads ausweiten
        try:
            rt = (hist("HYG", "6mo") / hist("IEF", "6mo")).dropna()
            c20 = (rt.iloc[-1] / rt.iloc[-21] - 1) * 100
            chg = 0.6 if c20 < -2 else 0.2 if c20 < -0.5 else 0.0
            kz("Risiko", "Kredit-Proxy HYG/IEF (FRED-Spread nicht erreichbar)", f"{c20:+.1f} % (20 T)",
               "R" if c20 < -2 else "Y" if c20 < -0.5 else "G", "fällt = Kreditspreads weiten sich aus", "Yahoo HYG/IEF", "20 Handelstage")
        except Exception:
            pass
    S["hy_chg"] = chg
    a = "R" if x >= 30 or chg > 0.5 else "G" if x < 20 and chg <= 0.1 else "Y"
    AREA["Risiko"] = a
    q = f"Yahoo ^VIX, Schluss {v.index[-1]:%d.%m.%Y}"
    kz("Risiko", "VIX / Ø 3 Monate", f"{x:.1f} / {v3:.1f}", a, "<20 ruhig, >30 Panik", q, "63 Handelstage")
    lr = np.log(s).diff()
    kz("Risiko", "Realisierte Volatilität 10/20/60 T", " / ".join(f"{lr.iloc[-n:].std() * np.sqrt(252) * 100:.1f} %" for n in (10, 20, 60)), None, "annualisiert", "Yahoo ^GSPC", "10/20/60 Handelstage")
    kz("Risiko", "Drawdown (ATH) / Abstand 52W-Tief", f"{S['dd']:.1f} %", None, f"Abstand zum 52W-Tief {(S['close'] / S['lo52'] - 1) * 100:+.1f} %", "Yahoo ^GSPC", "252 Handelstage")
    kz("Risiko", "RSI(14) S&P 500", f"{rsi(s).iloc[-1]:.0f}", None, "kein eigenständiges Signal", "Yahoo ^GSPC", "14 Handelstage")
    if hy is not None:
        kz("Risiko", "Kredit-Spread High Yield / Invest. Grade", f"{hy.iloc[-1]:.2f} / {'n/a' if ig is None else format(ig.iloc[-1], '.2f')} PP", a,
           f"HY 20 T: {chg:+.2f} PP", "FRED BAMLH0A0HYM2 / BAMLC0A0CM", "20 Handelstage")
    kz("Risiko", "Put/Call-Ratio, Beta zu Dollar/Öl/Zinsen", "n/a", None, "keine freie, verlässliche Quelle", "–", "–")


def pce_dbnomics():
    r = requests.get("https://api.db.nomics.world/v22/series/BEA/NIPA-T20804/DPCCRG-M", params={"observations": "1", "format": "json"}, headers=UA, timeout=(5, 20))
    r.raise_for_status()
    d = r.json()["series"]["docs"][0]
    s = pd.Series(pd.to_numeric(d["value"], errors="coerce"), index=pd.to_datetime(d["period"])).dropna().sort_index()
    if s.index[-1] < pd.Timestamp.now() - pd.Timedelta(days=150):
        raise ValueError(f"DBnomics-Daten veraltet (letzter Wert {s.index[-1]:%m/%Y})")
    return s


def hicp_de():
    """Kern-HVPI Deutschland (ohne Energie, Nahrungsmittel, Alkohol, Tabak), Jahresrate in %."""
    try:
        r = requests.get("https://data-api.ecb.europa.eu/service/data/ICP/M.DE.N.XEF000.4.ANR", headers=UA, timeout=(5, 20),
                         params={"format": "csvdata", "startPeriod": "2024-01"})
        r.raise_for_status()
        d = pd.read_csv(io.StringIO(r.text))
        return pd.Series(pd.to_numeric(d["OBS_VALUE"], errors="coerce").values, index=pd.to_datetime(d["TIME_PERIOD"])).dropna().sort_index(), "EZB Data Portal (ICP.M.DE.N.XEF000.4.ANR)"
    except Exception as e:
        FEHLER.append(f"Kern-HVPI EZB: {type(e).__name__} – Ersatz FRED")
    s = fred("00XEFDDEM086NEST")
    return ((s / s.shift(12) - 1) * 100).dropna(), "FRED 00XEFDDEM086NEST (Index, Jahresrate berechnet)"


@schritt
def inflation():
    cut = pd.Timestamp.now().normalize() - pd.DateOffset(years=2)
    pce_i, tru, (hic, hq) = fr("PCEPILFE"), fr("TRUCPIUS"), hicp_de()
    if pce_i is None:
        try:
            pce_i = pce_dbnomics()
            FEHLER.append("Core PCE: FRED nicht erreichbar – Ersatz DBnomics (BEA)")
        except Exception as e:
            FEHLER.append(f"Core PCE Ersatz DBnomics: {type(e).__name__} {str(e)[:60]}")
    pce = ((pce_i / pce_i.shift(12) - 1) * 100).dropna() if pce_i is not None else None
    ser_ = {"pce": pce, "tru": tru, "hicp": hic}
    ser_ = {k: v for k, v in ser_.items() if v is not None and len(v)}
    if not ser_:
        raise RuntimeError("keine Inflationsdaten")
    amp = lambda x: "G" if x < 2.5 else "R" if x > 3.5 else "Y"
    ziel = "Ziel 2 % (Grün unter 2,5 %, Rot über 3,5 %)"
    ampeln, werte = [], {}
    if "pce" in ser_:
        v = float(pce.iloc[-1])
        werte["pce"] = v
        ampeln.append(amp(v))
        kz("Inflation", "Core PCE USA (Jahresrate)", f"{v:.2f} %", amp(v), f"Berichtsmonat {pce.index[-1]:%m/%Y} · 3 Monate zuvor {pce.iloc[-4]:.2f} % · Fed-{ziel}", "FRED PCEPILFE (BEA), Jahresrate berechnet", "12 Monate")
    if "tru" in ser_:
        v = float(tru.iloc[-1])
        vor = tru[tru.index <= tru.index[-1] - pd.Timedelta(days=30)]
        werte["tru"] = v
        ampeln.append(amp(v))
        kz("Inflation", "Truflation USA (Jahresrate, täglich)", f"{v:.2f} %", amp(v), f"Stand {tru.index[-1]:%d.%m.%Y}" + (f" · vor 30 Tagen {vor.iloc[-1]:.2f} %" if len(vor) else "") + " · Echtzeit-Preisindex eines privaten Anbieters, nicht amtlich",
           "FRED TRUCPIUS (Truflation)", "täglich")
    if "hicp" in ser_:
        v = float(hic.iloc[-1])
        ampeln.append(amp(v))
        kz("Inflation", "Kern-HVPI Deutschland (Jahresrate)", f"{v:.2f} %", amp(v), f"Berichtsmonat {hic.index[-1]:%m/%Y} · 3 Monate zuvor {hic.iloc[-4]:.2f} % · EZB-{ziel}", hq, "12 Monate")
    if "pce" in werte and "tru" in werte:
        kz("Inflation", "Truflation minus Core PCE", f"{werte['tru'] - werte['pce']:+.2f} PP", None, "Truflation unter Core PCE deutet auf nachlassenden, darüber auf anziehenden Preisdruck hin (Aussagekraft nicht belegt)", "berechnet", "aktuell")
    ff = fr("DFF")
    if ff is not None and "pce" in werte:
        kz("Inflation", "Realer US-Leitzins (Fed Funds − Core PCE)", f"{float(ff.iloc[-1]) - werte['pce']:+.2f} PP", None, f"Leitzins {float(ff.iloc[-1]):.2f} %; positiv = restriktive Geldpolitik", "FRED/NY Fed + berechnet", "aktuell")
    AREA["Inflation"] = "R" if "R" in ampeln else "G" if ampeln and all(a == "G" for a in ampeln) else "Y"
    for k in ("pce", "hicp"):  # Monatswerte in die Mitte des Berichtsmonats legen
        if k in ser_:
            ser_[k] = ser_[k].copy()
            ser_[k].index = ser_[k].index + pd.Timedelta(days=14)
    ser_ = {k: v[v.index >= cut] for k, v in ser_.items()}
    idx = sorted(set().union(*[set(v.index) for v in ser_.values()]))
    CH["infl"] = dict(d=[f"{x:%Y-%m-%d}" for x in idx], **{k: ser(v.reindex(idx)) for k, v in ser_.items()})


@schritt
def momentum():
    s = S["spx"]
    c = s.iloc[-1]
    r = {n: (c / s.iloc[-1 - d] - 1) * 100 for n, d in ((1, 21), (3, 63), (6, 126), (12, 252))}
    m121 = (s.iloc[-22] / s.iloc[-253] - 1) * 100
    roll = (s / s.shift(252) - 1).dropna() * 100
    pr = (roll.iloc[-7560:] <= roll.iloc[-1]).mean() * 100
    a = "G" if r[3] > 0 and r[6] > 0 and r[12] > 0 else "R" if r[6] < 0 and r[12] < 0 else "Y"
    AREA["Momentum"] = a
    q = f"Yahoo ^GSPC, Schluss {s.index[-1]:%d.%m.%Y}"
    kz("Momentum", "S&P 500 Performance 1/3/6/12 M", " / ".join(f"{r[n]:+.1f} %" for n in r), a,
       "Trendfolge: Grün = 3, 6 und 12 Monate positiv; Rot = 6 und 12 Monate negativ", q, "21/63/126/252 Handelstage")
    kz("Momentum", "12−1-Monats-Momentum", f"{m121:+.1f} %", None, "Rendite der letzten 12 Monate ohne den letzten Monat (klassischer Momentum-Faktor)", q, "t−252 bis t−21")
    kz("Momentum", "Perzentil der 12-Monats-Rendite", f"{pr:.0f}. Perzentil", None, "Einordnung gegenüber den letzten ca. 30 Jahren", q, "7.560 Handelstage")
    p = yf.download(["MTUM", "SPY"], period="2y", progress=False, auto_adjust=True, timeout=30)["Close"].ffill()
    rel = {n: ((p["MTUM"].iloc[-1] / p["MTUM"].iloc[-1 - d]) / (p["SPY"].iloc[-1] / p["SPY"].iloc[-1 - d]) - 1) * 100 for n, d in ((1, 21), (3, 63), (6, 126), (12, 252))}
    kz("Momentum", "Momentum-Faktor (MTUM) vs. S&P 500 (SPY)", f"{rel[3]:+.1f} PP (3M)", None,
       f"1M {rel[1]:+.1f} · 6M {rel[6]:+.1f} · 12M {rel[12]:+.1f} PP; positiv = Momentum-Aktien führen", f"Yahoo ETFs, Schluss {p.index[-1]:%d.%m.%Y}", "21/63/126/252 Handelstage")


@schritt
def sektoren():
    tk = list(SEK) + ["SPY", "RSP", "IVE", "IVW", "IWM", "VXUS"]
    p = yf.download(tk, period="5y", progress=False, auto_adjust=True, timeout=30)["Close"].ffill()
    per = {"1T": 1, "1W": 5, "1M": 21, "3M": 63, "6M": 126, "12M": 252}
    r = pd.DataFrame({k: (p.iloc[-1] / p.iloc[-1 - n] - 1) * 100 for k, n in per.items()})
    rows = [[n] + [round(r.loc[t, k], 1) for k in per] + [round(r.loc[t, "1M"] - r.loc["SPY", "1M"], 1),
            round(r.loc[t, "3M"] - r.loc["SPY", "3M"], 1)] for t, n in SEK.items()]
    CH["sektor"] = dict(cols=list(per) + ["RS 1M", "RS 3M"], rows=rows)
    q = f"Yahoo ETFs, Schluss {p.index[-1]:%d.%m.%Y}"
    for n, a, b in (("Equal vs. Cap Weight (RSP − SPY)", "RSP", "SPY"), ("Value vs. Growth (IVE − IVW)", "IVE", "IVW"),
                    ("Large vs. Small Cap (SPY − IWM)", "SPY", "IWM"), ("US vs. International (SPY − VXUS)", "SPY", "VXUS")):
        kz("Sektoren & Stil", n, f"{r.loc[a, '3M'] - r.loc[b, '3M']:+.1f} PP (3M)", None,
           f"1M {r.loc[a, '1M'] - r.loc[b, '1M']:+.1f} · 12M {r.loc[a, '12M'] - r.loc[b, '12M']:+.1f} PP", q, "21/63/252 Handelstage")
    c = p[["RSP", "SPY"]].iloc[-756:]
    CH["ew"] = dict(d=[f"{x:%Y-%m-%d}" for x in c.index], ew=ser(c.RSP / c.RSP.iloc[0] * 100), cw=ser(c.SPY / c.SPY.iloc[0] * 100))
    kz("Sektoren & Stil", "Top-10-Positionen / Konzentration", "n/a", None, "keine freie, verlässliche Quelle für Indexgewichte", "–", "–")


WT = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
WOCHE = {"S&P 500": "^GSPC", "Nasdaq": "^IXIC", "Russell 2000": "^RUT", "DAX": "^GDAXI", "Euro Stoxx 50": "^STOXX50E",
         "Gold": "GC=F", "Silber": "SI=F", "Kupfer": "HG=F", "Öl": "CL=F", "VIX": "^VIX", "Dollar": "DX-Y.NYB", "10J": "^TNX"}
SG = ["NVDA", "MSFT", "AAPL", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "JPM", "V"]
NOTEN = {"Fed-Zinsentscheid": "2026-12-09", "EZB-Zinsentscheid": "2026-12-17"}  # ab 2027 neue Termine eintragen
EARN = ["NVDA", "MSFT", "AAPL", "AMZN", "GOOGL", "META", "AVGO", "TSLA", "JPM", "V", "WMT", "COST", "HD", "ORCL", "CRM",
        "ADBE", "NFLX", "AMD", "MU", "MRVL", "SNOW", "CRWD", "PANW", "DELL", "DG", "KR", "LULU", "TGT", "NKE", "DIS",
        "UBER", "SHOP", "WDAY", "ZS", "HPE", "MDB"]
FEEDS = {"CNBC": "https://www.cnbc.com/id/100003114/device/rss/rss.html",
         "Yahoo Finance": "https://finance.yahoo.com/news/rssindex",
         "MarketWatch": "https://feeds.content.dowjones.io/public/rss/mw_topstories"}


def de(x, nd=1):
    if pd.isna(x):
        return "n/a"
    return f"{x:,.{nd}f}".replace(",", "§").replace(".", ",").replace("§", ".")


def pc(p):
    return "n/a" if pd.isna(p) else f"{'+' if p >= 0 else '−'}{de(abs(p))} %"


def ki(prompt):
    """Optional: Claude-API (Secret ANTHROPIC_API_KEY). Ohne Schlüssel -> None (regelbasierter Text)."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    try:
        r = requests.post("https://api.anthropic.com/v1/messages", timeout=(10, 150),
                          headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                          json={"model": "claude-sonnet-5-5", "max_tokens": 1500,
                                "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}],
                                "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        return "".join(b.get("text", "") for b in r.json()["content"] if b.get("type") == "text").strip() or None
    except Exception as e:
        FEHLER.append(f"KI-Text: {type(e).__name__}")


def schlagzeilen(n=8):
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    items = []
    for q, u in FEEDS.items():
        try:
            r = requests.get(u, headers=UA, timeout=(5, 15))
            r.raise_for_status()
            for it in ET.fromstring(r.content).iter("item"):
                try:
                    z = pd.Timestamp(parsedate_to_datetime(it.findtext("pubDate"))).tz_convert("UTC")
                except Exception:
                    z = pd.Timestamp(0, tz="UTC")
                items.append((z, (it.findtext("title") or "").strip(), (it.findtext("link") or "").strip(), q))
        except Exception as e:
            FEHLER.append(f"RSS {q}: {type(e).__name__}")
    seen, out = set(), []
    for z, t, l, q in sorted(items, key=lambda x: x[0], reverse=True):
        if t and l and t.lower() not in seen:
            seen.add(t.lower())
            out.append((t, l, q))
        if len(out) == n:
            break
    return out


FEEDS_DE = {"Tagesschau": "https://www.tagesschau.de/wirtschaft/index~rss2.xml",
            "Handelsblatt": "https://www.handelsblatt.com/contentexport/feed/finanzen",
            "t-online": "https://www.t-online.de/finanzen/feed.rss",
            "n-tv": "https://www.n-tv.de/wirtschaft/rss",
            "Spiegel": "https://www.spiegel.de/wirtschaft/index.rss",
            "FAZ": "https://www.faz.net/rss/aktuell/finanzen/"}
US_RE = re.compile(r"\b(Wall Street|Dow Jones|Dow|Nasdaq|S&P(?: ?500)?|US-Börsen?|US-Aktien|US-Märkte|US-Markt|New Yorker Börse|Börse in New York|Federal Reserve|Fed|US-Notenbank|US-Zentralbank|Powell|"
                   r"US-Zinsen?|US-Inflation|US-Arbeitsmarkt|US-Konjunktur|US-Zölle|Zölle|Trump|Nvidia|Apple|Microsoft|Amazon|Tesla|Alphabet|Google|Meta|Broadcom|Oracle)\b")


def news_de(n=8, tage=3):
    """Deutschsprachige Schlagzeilen zur US-Börse: mehrere RSS-Feeds, gefiltert nach US-Schlagwörtern (US_RE), neueste zuerst."""
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime

    def holen(kv):
        q, u = kv
        out = []
        try:
            r = requests.get(u, headers=UA, timeout=(5, 12))
            r.raise_for_status()
            for it in ET.fromstring(r.content).iter("item"):
                t = (it.findtext("title") or "").strip()
                l = (it.findtext("link") or "").strip()
                d = re.sub(r"<[^>]+>", " ", it.findtext("description") or "")
                try:
                    z = pd.Timestamp(parsedate_to_datetime(it.findtext("pubDate"))).tz_convert("UTC")
                except Exception:
                    z = pd.Timestamp.now(tz="UTC")
                if t and l and US_RE.search(t + " " + d):
                    out.append((z, t, l, q))
        except Exception as e:
            FEHLER.append(f"RSS {q}: {type(e).__name__} {getattr(getattr(e, 'response', None), 'status_code', '')}")
        return out

    with ThreadPoolExecutor(max_workers=len(FEEDS_DE)) as ex:
        items = [x for lst in ex.map(holen, FEEDS_DE.items()) for x in lst]
    grenze = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=tage)
    seen, res = set(), []
    for z, t, l, q in sorted(items, key=lambda x: x[0], reverse=True):
        if z >= grenze and t.lower() not in seen:
            seen.add(t.lower())
            res.append((t, l, q))
        if len(res) == n:
            break
    return res


def block(text, quelle, extra="", links=(), lang="englisch"):
    h = f'<p style="margin:4px 0;font-size:.92rem;line-height:1.5">{H.escape(text)}</p>{extra}'
    if links:
        h += f"<small>Schlagzeilen ({lang}, als Kontext):</small><ul>" + "".join(
            f'<li><a href="{H.escape(l, quote=True)}" target="_blank" rel="noopener">{H.escape(t)}</a> ({H.escape(q)})</li>'
            for t, l, q in links) + "</ul>"
    return h + f"<small>{H.escape(quelle)}</small>"


@schritt
def rueckblick():
    tk = list(WOCHE.values()) + list(SEK) + SG
    df = yf.download(tk, period="1mo", progress=False, auto_adjust=True, timeout=30)["Close"].ffill()
    d = df.index[-1]
    basis = df[df.index < d.normalize() - pd.Timedelta(days=d.weekday())].iloc[-1]
    last = df.iloc[-1]
    w = (last / basis - 1) * 100
    g = w["^GSPC"]
    ton = ("Die Aktienmärkte haben in dieser Woche kräftig zugelegt." if g >= 3 else
           "Die Aktienmärkte zeigten sich in dieser Woche freundlich." if g >= 1 else
           "An den Aktienmärkten ging es in dieser Woche per Saldo seitwärts." if g > -1 else
           "Die Aktienmärkte standen in dieser Woche unter Druck." if g > -3 else
           "An den Aktienmärkten kam es in dieser Woche zu deutlichen Verlusten.")
    rr = w["^RUT"] - g
    breite_ = (" Die Nebenwerte schlugen den Gesamtmarkt – ein Zeichen breiter Beteiligung." if rr > 0.5 else
               " Die Nebenwerte blieben hinter dem Gesamtmarkt zurück." if rr < -1 else "")
    sw, sg = w[list(SEK)].sort_values(), w[SG].sort_values()
    bp = (last["^TNX"] - basis["^TNX"]) * 100
    text = (f"{ton} In den USA schloss der S&P 500 bei {de(last['^GSPC'], 0)} Punkten ({pc(g)}), der Nasdaq Composite bei "
            f"{de(last['^IXIC'], 0)} ({pc(w['^IXIC'])}) und der Russell 2000 bei {de(last['^RUT'], 0)} ({pc(w['^RUT'])}).{breite_} "
            f"In Europa ging der DAX bei {de(last['^GDAXI'], 0)} Punkten aus dem Handel ({pc(w['^GDAXI'])}), der Euro Stoxx 50 "
            f"bei {de(last['^STOXX50E'], 0)} ({pc(w['^STOXX50E'])}). "
            f"Stärkster S&P-Sektor war {SEK[sw.index[-1]]} ({pc(sw.iloc[-1])}), am schwächsten {SEK[sw.index[0]]} ({pc(sw.iloc[0])}); "
            f"unter den Schwergewichten führte {sg.index[-1]} ({pc(sg.iloc[-1])}), Schlusslicht war {sg.index[0]} ({pc(sg.iloc[0])}). "
            f"Die Rendite 10-jähriger US-Staatsanleihen liegt bei {de(last['^TNX'], 2)} % ({de(bp, 0)} Basispunkte), der VIX bei "
            f"{de(last['^VIX'])} ({pc(w['^VIX'])}), der US-Dollar-Index {pc(w['DX-Y.NYB'])}. "
            f"Bei den Rohstoffen notierte Gold {pc(w['GC=F'])} bei {de(last['GC=F'], 0)} US-Dollar, Silber {pc(w['SI=F'])} bei "
            f"{de(last['SI=F'], 2)}, Kupfer {pc(w['HG=F'])} und WTI-Öl {pc(w['CL=F'])} bei {de(last['CL=F'], 1)} US-Dollar.")
    sl = news_de(8)
    lang = "deutsch" if sl else "englisch"
    sl = sl or schlagzeilen()
    q = f"Veränderungen ggü. Vorwochenschluss; Yahoo Finance, Schluss {d:%d.%m.%Y}"
    ai = ki("Schreibe auf Deutsch einen Börsenwochenrückblick (ein Absatz, ca. 220 Wörter, sachlicher Zeitungsstil) für einen "
            "langfristigen S&P-500-Investor. Nenne Auslöser der Bewegungen nur, wenn du sie per Websuche belegen kannst; erfinde "
            "nichts. Marktdaten der Woche: " + text + " Schlagzeilen: " + " | ".join(t for t, _, _ in sl))
    if ai:
        text, q = ai, q + " · Text: Claude mit Websuche, Fakten bitte prüfen"
    else:
        q += " · Text automatisch aus Marktdaten erzeugt (ohne Nachrichtenanalyse)"
    S["wr"] = block(text, q, links=sl, lang=lang)


@schritt
def ausblick():
    heute = pd.Timestamp.now(tz="Europe/Berlin").normalize()
    wd = heute.weekday()
    von = heute + pd.Timedelta(days=7 - wd) if wd >= 4 else heute + pd.Timedelta(days=1)
    bis = von + pd.Timedelta(days=4 - von.weekday())
    ev, ok, nf = [], 0, False
    for n in ("thisweek", "nextweek"):
        try:
            ev += ff(n)
            ok += 1
        except Exception as e:
            nf = nf or n == "nextweek"
            FEHLER.append(f"Wirtschaftskalender {n}: {type(e).__name__} {getattr(getattr(e, 'response', None), 'status_code', '')}")
    tage, hoch = {}, []
    for e in ev:
        c, imp = e.get("country"), e.get("impact")
        if not ((c == "USD" and imp in ("High", "Medium")) or (c in ("EUR", "CNY") and imp == "High")):
            continue
        z = pd.Timestamp(e["date"])
        z = (z.tz_localize("America/New_York") if z.tzinfo is None else z).tz_convert("Europe/Berlin")
        if not von <= z.normalize() <= bis:
            continue
        zusatz = ", ".join(x for x in (f"Prognose {e['forecast']}" if e.get("forecast") else "",
                                       f"zuvor {e['previous']}" if e.get("previous") else "") if x)
        tage.setdefault(z.normalize(), []).append((z, f"{z:%H:%M} · {c} · {e['title']}" + (f" ({zusatz})" if zusatz else "")))
        if imp == "High":
            hoch.append(e["title"])

    def holen(k):
        try:
            ed = yf.Ticker(k).calendar.get("Earnings Date")
            return k, pd.Timestamp(ed[0]).normalize() if ed else None
        except Exception:
            return k, None

    bericht = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for k, d in ex.map(holen, EARN):
            if d is not None and von.tz_localize(None) <= d <= bis.tz_localize(None):
                bericht.setdefault(d, []).append(k)
    ln = ""
    for d in sorted(tage):
        ln += f"<b>{WT[d.weekday()]} {d:%d.%m.}</b><ul>" + "".join(f"<li>{H.escape(t)}</li>" for _, t in sorted(tage[d])) + "</ul>"
    if bericht:
        ln += "<b>Quartalszahlen (Auswahl großer Unternehmen)</b><ul>" + "".join(
            f"<li>{WT[d.weekday()]} {d:%d.%m.}: {', '.join(v)}</li>" for d, v in sorted(bericht.items())) + "</ul>"
    nt = [f"{n} am {pd.Timestamp(d):%d.%m.} (in {(pd.Timestamp(d) - heute.tz_localize(None)).days} Tagen)" for n, d in NOTEN.items()
          if pd.Timestamp(d) >= heute.tz_localize(None)]
    top = ", ".join(dict.fromkeys(hoch[:4])) or "keine"
    text = (f"Ausblick {von:%d.%m.}–{bis:%d.%m.}: {len(hoch)} Termine mit hoher Marktrelevanz, darunter {top}. "
            + (("Nächste Notenbank-Termine: " + "; ".join(nt) + ". ") if nt else "")
            + "Zinsen, Inflations- und Arbeitsmarktdaten bleiben die wichtigsten Treiber für Bewertungen und Renditen.")
    q = "Wirtschaftskalender: faireconomy.media (nur USD/EUR/CNY mit hoher bzw. USD mittlerer Relevanz, Zeiten in MEZ); Quartalszahlen: Yahoo; Notenbank-Termine manuell hinterlegt"
    plain = " ".join(f"{WT[d.weekday()]} {t}" for d in sorted(tage) for _, t in sorted(tage[d])) + " Earnings: " + str(
        {f"{d:%d.%m.}": v for d, v in bericht.items()})
    ai = ki("Schreibe auf Deutsch einen Wochenausblick (ein Absatz, ca. 250 Wörter, sachlicher Zeitungsstil) für einen langfristigen "
            "S&P-500-Investor. Nutze die folgenden Termine, ergänze Erwartungen (Konsens, Zinswahrscheinlichkeiten) nur, wenn du sie "
            "per Websuche belegen kannst; erfinde nichts. Termine: " + plain + " " + text)
    if ai:
        text, q = ai, q + " · Text: Claude mit Websuche, Fakten bitte prüfen"
    if ok:
        S["wa"] = block(text, q, extra=ln or ("<small>Der Kalender der nächsten Woche ist bei der Quelle noch nicht veröffentlicht (Fehler 404), meist ab Sonntag verfügbar. In Feiertagswochen gibt es zudem wenige Termine.</small>" if nf else "<small>Keine passenden Termine im Zeitraum gefunden.</small>"))


def gesamt():
    t, dist, b, bc = S.get("trend"), S.get("dist200"), S.get("b200"), S.get("b200c20", 0)
    sp, cp, dd = S.get("sp"), S.get("cape_pr"), S.get("dd", 0)
    if t is None:
        return None, "Keine Bewertung möglich", "Trend-Daten fehlen."
    teile = [f"Index {'über' if dist > 0 else 'unter'} 200-Tage-Linie ({dist:+.1f} %)"]
    if b is not None:
        teile.append(f"Breite {'stabil/steigend' if bc >= -5 else 'fallend'} ({b:.0f} % über SMA 200)")
    if sp is not None:
        teile.append(f"Earnings Yield {'positiv' if sp > 0 else 'negativ'} ggü. 10J-Rendite ({sp:+.2f} PP)")
    txt = " · ".join(teile)
    hy = S.get("hy_chg", 0)
    if t == "R" and ((b is not None and b < 40) or hy > 0.5):
        code, tit = "R", "Defensive Marktlage"
    elif (dd <= -5 and -3 <= dist <= 5 and S.get("slope20", 0) >= 0 and S.get("b50c5", 0) >= 0
          and hy < 0.3 and (cp is None or cp < 75)):
        code, tit = "E", "Mögliche Einstiegszone"
    elif t == "G" and b is not None and b >= 50 and bc >= -5 and (sp is None or sp > 0) and (cp is None or cp < 90):
        code, tit = "G", "Konstruktive Marktlage"
    else:
        code, tit = "Y", "Vorsichtig optimistisch / abwarten"
    kz("Risiko", "Einstiegslogik / Gesamtampel", tit, code, "regelbasiert (Priorität: Rot → Einstieg → Grün → Gelb), keine Handelsempfehlung", "berechnet", "aktuell")
    return code, tit, txt


def render(code, tit, txt):
    dot = lambda a: f'<span class="dot" style="background:{FARBE[a]}"></span>'
    secs = ""
    for k, title, ids in (("Trend", "1 · Marktregime & Trend", ["c_spx"]), ("Breite", "2 · Marktbreite", ["c_breite", "c_ad", "c_sek"]),
                          ("Bewertung", "3 · Bewertung", ["c_cape"]), ("Fundament & Zinsen", "4 · Fundament & Zinsen", []), ("Inflation", "5 · Inflation", ["c_infl"]),
                          ("Risiko", "6 · Risiko & Einstieg", []), ("Momentum", "7 · Momentum", []), ("Sektoren & Stil", "8 · Sektoren & Stilrotation", ["c_ew"])):
        rows = "".join(
            f'<div class="r"><div class="n">{H.escape(m["name"])}<small>{H.escape(m["quelle"])} · {H.escape(m["zeit"])} · Stand {m["stand"]}</small></div>'
            f'<div class="v">{dot(m["amp"]) if m["amp"] else ""}{H.escape(str(m["wert"]))}</div><div class="i">{H.escape(m["info"])}</div></div>'
            for m in K if m["kachel"] == k)
        rng = '<div class="rng">' + "".join(f'<button data-y="{y}">{y}J</button>' for y in (1, 3, 5, 10)) + "</div>" if k == "Trend" else ""
        heat = heatmap() if k == "Sektoren & Stil" else ""
        cv = "".join(f'<div class="box"><canvas id="{i}" height="{170 if i == "c_sek" else 110}"></canvas></div>' for i in ids)
        secs += f'<h2>{dot(AREA.get(k))}{title}</h2><div class="box">{rows or "<i>keine Daten</i>"}</div>{rng}{cv}{heat}'
    for k, titel in (("wr", "9 · Die Woche im Überblick"), ("wa", "10 · Die Woche im Ausblick")):
        if k in S:
            secs += f'<h2>{titel}</h2><div class="box">{S[k]}</div>'
    al = "".join(f"<li>{H.escape(a)}</li>" for a in ALERTS) or "<li>keine aktiven Hinweise</li>"
    fe = "".join(f"<li>{H.escape(f)}</li>" for f in FEHLER)
    nicht = ("Forward-P/E, P/S, P/B, EV/EBITDA, Konsens-EPS, EPS-Revisionen, Surprise-Quote, Umsatz/Margen, Put/Call, "
             "Beta zu Dollar/Öl/Zinsen, Top-10-Konzentration, Unterstützungszonen, Point-in-Time-Historie, Push-Benachrichtigungen, "
             "Detailseiten je Kachel (keine freie, verlässliche Datenquelle bzw. außerhalb dieses Umfangs).")
    return (TPL.replace("__STAND__", f"{JETZT:%d.%m.%Y %H:%M}").replace("__SC__", FARBE[code]).replace("__TOKEN__", os.environ.get("DASH_TOKEN", ""))
            .replace("__STATUS__", H.escape(f"S&P 500: {tit} – {txt}")).replace("__ALERTS__", al)
            .replace("__SECS__", secs).replace("__FEHLER__", fe or "<li>keine</li>").replace("__NICHT__", nicht)
            .replace("__DATA__", json.dumps(CH)))


def heatmap():
    if "sektor" not in CH:
        return ""
    d = CH["sektor"]
    bg = lambda v, sc: f"rgba({'46,158,91' if v >= 0 else '211,58,58'},{min(abs(v) / sc, 1) * .7:.2f})"
    h = "<tr><th></th>" + "".join(f"<th>{c}</th>" for c in d["cols"]) + "</tr>"
    for r in d["rows"]:
        h += f"<tr><td>{r[0]}</td>" + "".join(
            f'<td style="background:{bg(v, 5 if i >= 6 else 10)}">{v:+.1f}</td>' for i, v in enumerate(r[1:], 1)) + "</tr>"
    return f'<div class="box" style="overflow-x:auto"><table class="hm">{h}</table><small>Performance in %, RS = Differenz zum S&amp;P 500 (SPY) in PP</small></div>'


TPL = """<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>S&amp;P 500 Investor-Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
:root{--p:#6001d2;--t:#232a31;--m:#5b636a;--b:#e0e4e9;--up:#0d8a4c;--dn:#d92d20;--bg:#fff;--card:#fff;--pill:#f0e8ff;--b2:#f0f2f4;--st:#fafbfc;color-scheme:light dark}
@media(prefers-color-scheme:dark){:root{--p:#b794ff;--t:#e6e9ec;--m:#9aa4af;--b:#2a3340;--up:#3ddc84;--dn:#ff6b6b;--bg:#0e1217;--card:#161c23;--pill:#2b2145;--b2:#222a33;--st:#12171d}}
*{box-sizing:border-box}
body{margin:0;font-family:"Helvetica Neue",Helvetica,Arial,sans-serif;color:var(--t);background:var(--bg);-webkit-text-size-adjust:100%}
.bar{border-bottom:1px solid var(--b);background:var(--card);position:sticky;top:0;z-index:5}
.bar .in,main{max-width:1000px;margin:0 auto;padding:0 16px}
.bar .in{display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px;padding-top:8px;padding-bottom:6px;min-height:48px}
.acts{margin-left:auto;display:flex;gap:8px;align-items:center;flex-wrap:wrap;justify-content:flex-end}
.lnk{background:var(--pill);color:var(--p);font-weight:700;font-size:.8rem;border-radius:999px;padding:6px 12px;white-space:nowrap}
.upd{border:1px solid var(--p);background:var(--card);color:var(--p);border-radius:999px;padding:5px 12px;font-weight:700;font-size:.8rem;white-space:nowrap;cursor:pointer}
.upd:disabled{opacity:.6}
.brand{font-weight:800;font-size:1.15rem;color:var(--p);letter-spacing:-.3px}
.nav{font-weight:600;font-size:.9rem;color:var(--m)}
.stand{flex-basis:100%;font-size:.7rem;color:var(--m)}
@media(max-width:560px){.nav{display:none}}
main{padding-top:14px;padding-bottom:30px}
a{color:var(--p);text-decoration:none}
.up{color:var(--up);font-weight:600}.dn{color:var(--dn);font-weight:600}
.box{background:var(--card);border:1px solid var(--b);border-radius:10px;padding:8px 14px;margin-bottom:12px}
.dot{display:inline-block;width:11px;height:11px;border-radius:50%;margin-right:7px;vertical-align:middle}
small{color:var(--m);font-size:.72rem}
h2{font-size:1.2rem;font-weight:700;margin:24px 0 8px}
.sub{color:var(--m);font-size:.8rem;margin:0 0 12px}
.status{border:1px solid var(--b);border-left:6px solid;border-radius:8px;padding:12px 14px;background:var(--st);font-size:1rem;font-weight:600}
.r{display:grid;grid-template-columns:1fr auto;gap:2px 10px;padding:9px 0;border-bottom:1px solid var(--b2)}.r:last-child{border:0}
.n{font-weight:600;font-size:.92rem}.n small,.box>small{display:block}
.v{font-weight:700;text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}.i{grid-column:1/3;color:var(--m);font-size:.82rem}
.rng{margin:0 0 8px}.rng button{margin:0 6px 0 0;padding:5px 14px;border:1px solid var(--b);border-radius:999px;background:var(--card);color:var(--t);font-weight:600;font-size:.8rem}
.rng button.on{background:var(--pill);color:var(--p);border-color:var(--p)}
.hm{border-collapse:collapse;font-size:.8rem;width:100%}.hm td,.hm th{padding:5px 7px;text-align:right}.hm td:first-child{text-align:left}.hm th{color:var(--m);font-weight:600}
ul{margin:4px 0;padding-left:18px;font-size:.85rem}
@media print{.rng,.bar{display:none}}
</style></head><body>
<header class="bar"><div class="in"><span class="brand">S&amp;P 500</span><span class="nav">Investor-Dashboard</span><div class="acts"><a class="lnk" href="heute.html">Heute →</a><a class="lnk" href="index.html">Markt →</a><a class="lnk" href="swing.html">Swing →</a><a class="lnk" href="optionen.html">Optionen →</a><button class="upd" id="upd" type="button">⟳ Update</button></div><span class="stand">Stand __STAND__</span></div></header>
<main>
<div class="sub"><a href="investor.csv">CSV-Export</a> · PDF: Teilen → Drucken · Entscheidungshilfe, keine Anlageberatung</div>
<div class="status" style="border-left-color:__SC__">__STATUS__</div>
<h2>Hinweise / Warnungen</h2><div class="box"><ul>__ALERTS__</ul></div>
__SECS__
<h2>Fehlende oder verzögerte Daten</h2><div class="box"><ul>__FEHLER__</ul></div>
<h2>Nicht enthalten</h2><div class="box"><small>__NICHT__ Marktbreite basiert auf den heutigen Indexmitgliedern (Survivorship-Bias).</small></div>
</main>
<script>(function(){var b=document.getElementById('upd');if(!b)return;
var o=location.hostname.split('.')[0],r=location.pathname.split('/')[1];
var E='__TOKEN__',h=location.hash.match(/[#&]t=([A-Za-z0-9_]+)/);if(h){try{localStorage.setItem('ghtok',h[1])}catch(e){}}
function api(t){return fetch('https://api.github.com/repos/'+o+'/'+r+'/actions/workflows/dashboard.yml/dispatches',{method:'POST',headers:{'Authorization':'Bearer '+t,'Accept':'application/vnd.github+json','X-GitHub-Api-Version':'2022-11-28'},body:JSON.stringify({ref:'main'})});}
b.onclick=async function(){var t=E||null;if(!t){try{t=localStorage.getItem('ghtok')}catch(e){}}
if(!t){t=prompt('GitHub-Token (Actions: Read and write) einfügen. Er wird nur in diesem Browser gespeichert. Leer lassen = GitHub-Seite öffnen.');
if(!t){window.open('https://github.com/'+o+'/'+r+'/actions/workflows/dashboard.yml','_blank');return}
t=t.trim();try{localStorage.setItem('ghtok',t)}catch(e){}}
b.disabled=true;b.textContent='…';
try{var x=await api(t);
if(x.status==204){b.textContent='✓ gestartet';alert('Aktualisierung gestartet. Dauert ca. 2–6 Minuten, danach Seite neu laden.')}
else{if(x.status==401||x.status==403||x.status==404){try{localStorage.removeItem('ghtok')}catch(e){}}
b.textContent='Fehler '+x.status;alert('Start fehlgeschlagen (HTTP '+x.status+'). Token prüfen und erneut versuchen.')}
}catch(e){b.textContent='Fehler';alert('Netzwerkfehler')}
setTimeout(function(){b.disabled=false;b.textContent='⟳ Update'},8000)}})();</script>
<script>const D=__DATA__;
Chart.defaults.font.family='Helvetica Neue,Helvetica,Arial,sans-serif';const dk=matchMedia('(prefers-color-scheme: dark)').matches;Chart.defaults.color=dk?'#9aa4af':'#5b636a';Chart.defaults.borderColor=dk?'#26303a':'#eef1f4';
const paint=a=>{const f=a.find(v=>v!==null),c=a[a.length-1]>=f?'#0d8a4c':'#d92d20';return{borderColor:c,backgroundColor:c+'14',fill:true}};
const cs=(id,type,data,opt)=>{const e=document.getElementById(id);if(!e)return;return new Chart(e,{type,data,options:Object.assign({responsive:true,interaction:{mode:'index',intersect:false},elements:{point:{radius:0}},scales:{x:{ticks:{maxTicksLimit:7}}}},opt||{})})};
const L=(l,d,c,x)=>Object.assign({label:l,data:d,borderColor:c,borderWidth:1.5,tension:0},x||{});
if(D.spx){const n=D.spx.d.length;const ch=cs('c_spx','line',{labels:D.spx.d,datasets:[Object.assign(L('S&P 500',D.spx.c,(dk?'#e6e9ec':'#222')),paint(D.spx.c)),L('50T',D.spx.m50,(dk?'#b794ff':'#6001d2')),L('200T',D.spx.m200,'#ff9500')]});
document.querySelectorAll('[data-y]').forEach(b=>b.onclick=()=>{const k=Math.min(n,252*b.dataset.y),s=a=>a.slice(n-k);ch.data.labels=s(D.spx.d);ch.data.datasets[0].data=s(D.spx.c);ch.data.datasets[1].data=s(D.spx.m50);ch.data.datasets[2].data=s(D.spx.m200);Object.assign(ch.data.datasets[0],paint(ch.data.datasets[0].data));document.querySelectorAll('[data-y]').forEach(x=>x.classList.toggle('on',x===b));ch.update()});document.querySelector('[data-y="10"]').classList.add('on')}
if(D.breadth)cs('c_breite','line',{labels:D.breadth.d,datasets:[L('% über SMA 50',D.breadth.b50,(dk?'#b794ff':'#6001d2')),L('% über SMA 200',D.breadth.b200,'#ff9500')]},{plugins:{title:{display:true,text:'Anteil der S&P-500-Aktien über SMA 50/200 (3 Jahre)'}}});
if(D.ad)cs('c_ad','line',{labels:D.ad.d,datasets:[L('S&P 500 (rebased)',D.ad.spx,(dk?'#e6e9ec':'#222'),{yAxisID:'y'}),L('A/D-Line (kumuliert)',D.ad.ad,'#d33a3a',{yAxisID:'y1'})]},{scales:{x:{ticks:{maxTicksLimit:7}},y:{position:'left'},y1:{position:'right',grid:{drawOnChartArea:false}}},plugins:{title:{display:true,text:'S&P 500 vs. Advance/Decline-Line'}}});
if(D.sek)cs('c_sek','bar',{labels:D.sek.n,datasets:[{label:'% über SMA 200',data:D.sek.v,backgroundColor:(dk?'#b794ff':'#6001d2')}]},{indexAxis:'y',scales:{x:{min:0,max:100}},plugins:{title:{display:true,text:'Sektor-Breite (% über SMA 200)'}}});
if(D.cape){const c=D.cape,n=c.d.length,f=v=>Array(n).fill(v);cs('c_cape','line',{labels:c.d,datasets:[L('Shiller-CAPE',c.v,(dk?'#e6e9ec':'#222')),L('Ø 20J',f(c.m),(dk?'#b794ff':'#6001d2'),{borderDash:[5,4]}),L('Q25',f(c.q1),'#2e9e5b',{borderDash:[2,3]}),L('Q75',f(c.q3),'#d33a3a',{borderDash:[2,3]})]},{plugins:{title:{display:true,text:'CAPE mit 20J-Mittel und Perzentilbändern (30 Jahre)'}}})}
if(D.ew)cs('c_ew','line',{labels:D.ew.d,datasets:[L('Equal Weight (RSP)',D.ew.ew,'#2e9e5b'),L('Cap Weight (SPY)',D.ew.cw,(dk?'#e6e9ec':'#222'))]},{plugins:{title:{display:true,text:'Gleichgewichtet vs. marktkapitalisierungsgewichtet (rebased)'}}});
if(D.infl){const n=D.infl.d.length;cs('c_infl','line',{labels:D.infl.d,datasets:[L('Core PCE USA (% J/J)',D.infl.pce,(dk?'#b794ff':'#6001d2'),2,{spanGaps:true,pointRadius:3}),L('Truflation USA (% J/J, täglich)',D.infl.tru,'#ff9500',1.4),L('Kern-HVPI Deutschland (% J/J)',D.infl.hicp,(dk?'#3ddc84':'#0d8a4c'),2,{spanGaps:true,pointRadius:3}),L('Ziel 2 %',Array(n).fill(2),'#9aa0a6',1,{borderDash:[4,3]})]},{plugins:{title:{display:true,text:'Inflation: Core PCE, Truflation und Kern-HVPI (2 Jahre, Monatswerte in Monatsmitte)'}},scales:{x:{ticks:{maxTicksLimit:8}}}})}
</script></body></html>"""


def main():
    out = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--out=")), "investor.html")
    def arbeit():
        vorladen()
        for f in (trend, bewertung, zinsen, inflation, risiko, momentum, sektoren, rueckblick, ausblick, breite):  # Breite zuletzt (langsamster Teil)
            f()

    th = threading.Thread(target=arbeit, daemon=True)
    th.start()
    th.join(600)  # nach 10 Minuten wird mit dem bis dahin Berechneten abgeschlossen
    haengt = th.is_alive()
    if haengt:
        FEHLER.append(f"Zeitlimit (10 Min.): Schritt '{S.get('laeuft')}' war noch nicht fertig, spätere Abschnitte fehlen")
    code, tit, txt = gesamt()
    p = Path(out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(render(code, tit, txt), encoding="utf-8")
    p.with_name("investor_state.json").write_text(json.dumps({"erstellt": f"{JETZT:%Y-%m-%d %H:%M}", "code": code, "titel": tit, "text": txt, "alerts": ALERTS, "areas": AREA}), encoding="utf-8")
    pd.DataFrame(K).rename(columns=dict(kachel="Bereich", name="Kennzahl", wert="Wert", amp="Ampel", info="Interpretation",
                                        quelle="Quelle", zeit="Berechnungszeitraum", stand="Aktualisiert")
                           ).to_csv(p.with_suffix(".csv"), index=False, sep=";", encoding="utf-8-sig")
    print(f"gespeichert: {p.resolve()} ({len(K)} Kennzahlen, {len(FEHLER)} Fehler)")
    for f in FEHLER:
        print("  Fehler:", f)
    if haengt:
        sys.stdout.flush()
        os._exit(0)  # hängende Download-Threads beenden


if __name__ == "__main__":
    main()
