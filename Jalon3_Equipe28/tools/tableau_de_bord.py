# -*- coding: utf-8 -*-
"""Tableau de bord Matplotlib du Cloud - Jalon 3, equipe 28 (exigence E6).

Lit les mesures stockees par le Cloud (API REST ou base SQLite) et produit
une image a 4 panneaux :
  1. humidite du sol et seuil d'arrosage ;
  2. temperature et humidite de l'air ;
  3. decisions de l'Edge (TinyML) et du Fog (foret 100 arbres) ;
  4. temps d'inference du Fog par mesure.

Usage :
  python tools/tableau_de_bord.py                 # via l'API (cle lue dans .env)
  python tools/tableau_de_bord.py --db cloud/donnees/cloud.db
  python tools/tableau_de_bord.py --n 300 --sortie captures/tableau_de_bord.png
"""
import argparse
import json
import os
import sqlite3
import urllib.request

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ICI = os.path.dirname(os.path.abspath(__file__))
RACINE = os.path.join(ICI, "..")


def lire_cle():
    cle = os.environ.get("API_KEY")
    if cle:
        return cle
    with open(os.path.join(RACINE, ".env"), encoding="utf-8") as f:
        for ligne in f:
            if ligne.startswith("API_KEY="):
                return ligne.split("=", 1)[1].strip()
    raise SystemExit("API_KEY introuvable (variable d'environnement ou fichier .env)")


def depuis_api(url, n):
    req = urllib.request.Request(f"{url}/api/mesures?limit={n}",
                                 headers={"X-API-Key": lire_cle()})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = json.load(r)
    seuil_req = urllib.request.Request(f"{url}/api/seuil", headers={"X-API-Key": lire_cle()})
    with urllib.request.urlopen(seuil_req, timeout=10) as r:
        seuil = json.load(r)["seuil"]
    return list(reversed(data["mesures"])), data["total"], seuil


def depuis_db(chemin, n):
    db = sqlite3.connect(f"file:{chemin}?mode=ro", uri=True)
    lignes = db.execute("SELECT payload FROM mesures ORDER BY id DESC LIMIT ?", (n,)).fetchall()
    total = db.execute("SELECT COUNT(*) FROM mesures").fetchone()[0]
    seuil = float(db.execute("SELECT valeur FROM config WHERE cle='seuil'").fetchone()[0])
    return [json.loads(l[0]) for l in reversed(lignes)], total, seuil


def tracer(mesures, total, seuil, sortie):
    x = list(range(1, len(mesures) + 1))
    col = lambda k: [m.get(k) for m in mesures]
    bleu, orange, gris = "#2a6fdb", "#e07b00", "#6b7280"

    fig, ax = plt.subplots(4, 1, figsize=(11, 10), sharex=True,
                           gridspec_kw={"height_ratios": [3, 2, 1.4, 2]})
    fig.suptitle(f"Equipe 28 - Irrigation AIoT : {len(mesures)} dernieres mesures "
                 f"recues par le Cloud (total en base : {total})", fontsize=12, x=0.01, ha="left")

    ax[0].plot(x, col("sol"), color=bleu, lw=1.4, label="Humidite du sol (%)")
    ax[0].axhline(seuil, color=orange, lw=1.2, ls="--", label=f"Seuil d'arrosage ({seuil:g} %)")
    ax[0].set_ylabel("Sol (%)")
    ax[0].legend(loc="upper right", frameon=False, fontsize=9)

    ax[1].plot(x, col("ta"), color=orange, lw=1.2, label="Temperature de l'air (degC)")
    ax[1].plot(x, col("ha"), color=bleu, lw=1.2, label="Humidite de l'air (%)")
    ax[1].set_ylabel("Air")
    ax[1].legend(loc="upper right", frameon=False, fontsize=9)

    ia = [v if v is not None else float("nan") for v in col("ia")]
    fog = col("y_fog")
    ax[2].step(x, [v + 0.04 if v == v else v for v in ia], where="mid", color=bleu, lw=1.4,
               label="Decision Edge (TinyML)")
    ax[2].step(x, [v - 0.04 if v is not None else float("nan") for v in fog], where="mid",
               color=orange, lw=1.4, label="Decision Fog (foret 100 arbres)")
    ax[2].set_yticks([0, 1], ["0 : attendre", "1 : arroser"])
    ax[2].set_ylim(-0.3, 1.3)
    ax[2].legend(loc="center right", frameon=False, fontsize=9)
    paires = [(a, b) for a, b in zip(ia, fog) if a == a and b is not None]
    if paires:
        accord = sum(a == b for a, b in paires) / len(paires)
        ax[2].set_title(f"Accord Edge / Fog : {accord:.0%} sur {len(paires)} mesures",
                        fontsize=9, loc="left", color=gris)

    lat = [v if v is not None else float("nan") for v in col("lat_fog_ms")]
    ax[3].bar(x, lat, color=gris, width=1.0)
    ax[3].set_ylabel("Inference Fog (ms)")
    ax[3].set_xlabel("Mesures, dans l'ordre de reception par le Cloud")

    for a in ax:
        a.spines[["top", "right"]].set_visible(False)
        a.grid(axis="y", color="#e5e7eb", lw=0.8)
    fig.tight_layout()
    fig.savefig(sortie, dpi=130)
    print("Tableau de bord enregistre :", sortie)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--api", default="http://localhost:8000")
    p.add_argument("--db", help="lire directement la base SQLite du Cloud")
    p.add_argument("--n", type=int, default=300)
    p.add_argument("--sortie", default=os.path.join(RACINE, "captures", "tableau_de_bord.png"))
    a = p.parse_args()
    mesures, total, seuil = depuis_db(a.db, a.n) if a.db else depuis_api(a.api, a.n)
    tracer(mesures, total, seuil, a.sortie)
