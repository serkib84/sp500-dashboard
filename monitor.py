#!/usr/bin/env python3
"""Swing-Monitor: prüft während der US-Handelszeit Trigger, Stops und Ziele und sendet Push-Nachrichten über ntfy.sh.
Benötigt swing_state.json (wird vom Swing-Dashboard erzeugt) und die Umgebungsvariable NTFY_TOPIC.
TEST=1 sendet nur eine Testnachricht. Regelbasierte Hinweise, keine Orderausführung."""
import json
import os
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
TEST = os.environ.get("TEST") == "1"


def push(titel, text, prio="high"):
    print(f"{titel} | {text}")
    if not TOPIC:
        print("NTFY_TOPIC fehlt - keine Push-Nachricht gesendet")
        return
    try:
        requests.post(f"https://ntfy.sh/{TOPIC}", data=text.encode("utf-8"), timeout=15,
                      headers={"Title": titel, "Priority": prio, "Tags": "chart_with_upwards_trend"})
    except Exception as e:
        print("ntfy-Fehler:", type(e).__name__)


def offen():
    n = pd.Timestamp.now(tz="America/New_York")
    return n.weekday() < 5 and (9, 30) <= (n.hour, n.minute) < (16, 0)


def letzte_30_min():
    n = pd.Timestamp.now(tz="America/New_York")
    return (n.hour, n.minute) >= (15, 30)


def main():
    if TEST:
        push("Swing-Monitor Test", "Benachrichtigungen funktionieren. Alarme kommen bei Trigger, Stop und Ziel.", "default")
        return
    if not offen():
        print("US-Börse geschlossen")
        return
    try:
        st = json.loads(Path("swing_state.json").read_text(encoding="utf-8"))
    except Exception as e:
        print("keine swing_state.json:", type(e).__name__)
        return
    kand = [k for k in st.get("kandidaten", []) if not k["erreicht"] and k["cls"] in ("A", "B") and st.get("status") != "R"]
    pos = st.get("positionen", [])
    tick = sorted({k["t"] for k in kand} | {p["t"] for p in pos})
    if not tick:
        print("nichts zu überwachen")
        return
    d = yf.download(tick, period="1d", interval="5m", progress=False, auto_adjust=True, timeout=20)["Close"].ffill()
    px = d.iloc[-1]
    heute = pd.Timestamp.now(tz="America/New_York").strftime("%Y-%m-%d")
    sp = Path("alerts_state.json")
    try:
        alt = json.loads(sp.read_text(encoding="utf-8"))
    except Exception:
        alt = {}
    done = set(alt.get(heute, []))
    neu = []

    def melde(key, titel, text, prio="high"):
        if key not in done:
            push(titel, text, prio)
            done.add(key)
            neu.append(key)

    for k in kand:
        p = px.get(k["t"])
        if p is not None and not pd.isna(p) and p >= k["trig"]:
            hinweis = " Ausbruch intraday: Schlusskurs-Bestätigung abwarten." if k["typ"] == "Breakout" else ""
            if letzte_30_min():
                hinweis += " Letzte 30 Minuten: kein Entry (außer EOD-Regel)."
            melde(f"{k['t']}:trigger", f"Trigger {k['t']} ({k['cls']})",
                  f"{k['t']} {p:.2f} über Trigger {k['trig']:.2f} ({k['typ']}). Einstieg {k['entry']:.2f}, Stop {k['stop']:.2f}, "
                  f"Ziele {k['z1']:.2f}/{k['z2']:.2f}.{hinweis} Katalysator und Earnings selbst prüfen.")
    for q in pos:
        p = px.get(q["t"])
        if p is None or pd.isna(p):
            continue
        if p <= q["stop"]:
            melde(f"{q['t']}:stop", f"STOP {q['t']}", f"{q['t']} {p:.2f} unter Stop {q['stop']:.2f}. Position laut Regel schließen.", "urgent")
        elif q.get("z2") and p >= q["z2"]:
            melde(f"{q['t']}:z2", f"Ziel 2 {q['t']}", f"{q['t']} {p:.2f} hat Ziel 2 {q['z2']:.2f} erreicht. Ausstieg prüfen.")
        elif q.get("z1") and p >= q["z1"]:
            melde(f"{q['t']}:z1", f"Ziel 1 {q['t']}", f"{q['t']} {p:.2f} hat Ziel 1 {q['z1']:.2f} erreicht. 50 % Teilgewinn, Rest mit Trailing-Stop.")
    sp.write_text(json.dumps({heute: sorted(done)}), encoding="utf-8")
    print(f"{len(tick)} Titel geprüft, {len(neu)} neue Alarme")


if __name__ == "__main__":
    main()
