#!/usr/bin/env python3
"""Heute-Seite: fasst die drei Dashboards auf einer Seite zusammen.
Liest index_state.json, investor_state.json und swing_state.json im Ausgabeordner und schreibt heute.html.
python heute.py [--dir=public]"""
import html as H
import json
import os
import re
import sys
from pathlib import Path

import pandas as pd

import investor_dashboard as inv

D = Path(next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--dir=")), "public"))


def laden(name):
    try:
        return json.loads((D / name).read_text(encoding="utf-8"))
    except Exception:
        return None


def e(x):
    return H.escape(str(x))


def dot(c):
    return f'<span class="dot" style="background:{inv.FARBE.get(c, inv.FARBE[None])}"></span>'


def karte(titel, link, st, zeile):
    if not st:
        return f'<div class="box"><b>{e(titel)}</b><div class="i">keine Daten (noch kein Lauf)</div></div>'
    return (f'<div class="box"><b>{dot(st.get("code"))}<a href="{link}">{e(titel)} →</a></b><div style="margin:4px 0">{e(zeile)}</div>'
            f'<small>Stand {e(st.get("erstellt", ""))}</small></div>')


def main():
    ix, iv, sw, op = laden("index_state.json"), laden("investor_state.json"), laden("swing_state.json"), laden("optionen_state.json")
    jetzt = pd.Timestamp.now(tz="Europe/Berlin")
    b = []
    b.append('<h2>Ampeln</h2>')
    b.append(karte("Markt-Dashboard", "index.html", ix, (ix or {}).get("text", "")))
    b.append(karte("Investor-Dashboard", "investor.html", iv, f'{(iv or {}).get("titel", "")} – {(iv or {}).get("text", "")}'))
    sws = dict(sw or {})
    sws["code"] = sws.get("status")
    b.append(karte("Swing-Dashboard", "swing.html", sws, f'{sws.get("titel", "")} – {sws.get("text", "")}'))
    b.append(karte("Optionen-Dashboard", "optionen.html", op, f'{(op or {}).get("titel", "")} – {(op or {}).get("text", "")}'))
    al = [("Optionen", a) for a in (op or {}).get("alerts", [])] + [("Swing", a) for a in (sw or {}).get("alerts", [])] + [("Investor", a) for a in (iv or {}).get("alerts", [])]
    b.append('<h2>Aktive Hinweise</h2><div class="box"><ul>' + ("".join(f"<li><b>{e(q)}:</b> {e(a)}</li>" for q, a in al) or "<li>keine aktiven Hinweise</li>") + "</ul></div>")
    if sw:
        aend = sw.get("aenderungen", [])
        b.append("<h2>Was hat sich geändert</h2><div class=\"box\"><ul>" + ("".join(f"<li>{e(a)}</li>" for a in aend) or "<li>keine Änderungen</li>") + "</ul>"
                 + (f'<small>Vergleich mit {e(sw["seit"])}</small>' if sw.get("seit") else "<small>Vergleich ab dem nächsten Handelstag</small>") + "</div>")
        top = sw.get("top", [])
        rows = "".join(f'<tr><td><b>{e(t["t"])}</b></td><td>{e(t["cls"])}</td><td>{e(t["typ"])}</td><td>{e(t["state"])}</td><td>{t["entry"]:.2f}</td><td>{t["stop"]:.2f}</td>'
                       f'<td>{t["z1"]:.2f} / {t["z2"]:.2f}</td></tr>' for t in top)
        b.append("<h2>Top-Kandidaten (Swing)</h2>" + (f'<div class="box" style="overflow-x:auto"><table class="tbl"><tr><th>Ticker</th><th>Klasse</th><th>Setup</th><th>Status</th><th>Einstieg</th><th>Stop</th><th>Ziele</th></tr>{rows}</table>'
                 '</div>' if rows else '<div class="box"><i>Keine Kandidaten.</i></div>'))
        pw = sw.get("pos_warn", [])
        if pw:
            b.append("<h2>Positionen mit Warnung</h2><div class=\"box\"><ul>" + "".join(f"<li><b>{e(p['t'])}:</b> {e('; '.join(p['w']))}</li>" for p in pw) + "</ul></div>")
        ev = []
        for z, t in sw.get("kalender", []):
            try:
                d = pd.Timestamp(z)
            except Exception:
                continue
            if jetzt.tz_localize(None) - pd.Timedelta(hours=1) <= d <= jetzt.tz_localize(None) + pd.Timedelta(hours=48):
                ev.append(f"<li><b>{d:%a %d.%m. %H:%M}</b> {e(t)}</li>")
        b.append("<h2>Termine der nächsten 48 Stunden</h2><div class=\"box\"><ul>" + ("".join(ev) or "<li>keine Termine</li>") + "</ul></div>")
    css = re.search(r"<style>.*?</style>", inv.TPL, re.S).group(0).replace(
        "</style>", ".tbl{border-collapse:collapse;font-size:.78rem;width:100%}.tbl th{color:var(--m);font-weight:600;text-align:left;padding:5px 6px}.tbl td{padding:6px;border-top:1px solid var(--b2)}.i{color:var(--m);font-size:.85rem}</style>")
    upd = re.search(r"<script>\(function\(\)\{var b=.*?\}\)\(\);</script>", inv.TPL, re.S).group(0).replace("__TOKEN__", os.environ.get("DASH_TOKEN", ""))
    seite = (f'<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>S&amp;P 500 Heute</title>{css}'
             f'<meta http-equiv="refresh" content="900"></head><body><header class="bar"><div class="in"><span class="brand">S&amp;P 500</span><span class="nav">Heute wichtig</span>'
             f'<div class="acts"><a class="lnk" href="index.html">Markt →</a><a class="lnk" href="investor.html">Investor →</a><a class="lnk" href="swing.html">Swing →</a><a class="lnk" href="optionen.html">Optionen →</a>'
             f'<button class="upd" id="upd" type="button">⟳ Update</button></div><span class="stand">Stand {jetzt:%d.%m.%Y %H:%M} · Zusammenfassung der drei Dashboards · '
             f'keine Anlageberatung</span></div></header><main>{"".join(b)}</main>{upd}</body></html>')
    (D / "heute.html").write_text(seite, encoding="utf-8")
    print(f"gespeichert: {(D / 'heute.html').resolve()}")


if __name__ == "__main__":
    main()
