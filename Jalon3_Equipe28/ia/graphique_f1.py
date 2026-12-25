# -*- coding: utf-8 -*-
"""Graphique de comparaison des modeles (jeu de test, 864 echantillons) - Jalon 3, equipe 28.
Usage : python ia/graphique_f1.py   (lit ia/resultats/metriques.json)"""
import json, os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ICI = os.path.dirname(os.path.abspath(__file__))
m = json.load(open(os.path.join(ICI, "resultats", "metriques.json"), encoding="utf-8"))
modeles = [("Regle seuil J2\n(baseline A)", "baseline_regle_seuil"),
           ("Regression logistique\n(baseline B)", "baseline_regression_logistique"),
           ("Foret 100 arbres\n(Fog)", "fog_foret_100_arbres"),
           ("Foret elaguee 5 arbres\n(Edge, compressee)", "edge_foret_elaguee")]
metr = [("precision", "Precision", "#9ca3af"), ("rappel", "Rappel", "#60a5fa"), ("f1", "F1", "#1d4ed8")]

fig, ax = plt.subplots(figsize=(10, 5))
larg = 0.26
for j, (cle, nom, coul) in enumerate(metr):
    xs = [i + (j - 1) * larg for i in range(len(modeles))]
    vals = [m[k][cle] for _, k in modeles]
    barres = ax.bar(xs, vals, larg, color=coul, label=nom)
    if cle == "f1":
        for b, v in zip(barres, vals):
            ax.text(b.get_x() + b.get_width() / 2, v + 0.005, f"{v:.3f}".replace(".", ","),
                    ha="center", va="bottom", fontsize=9, fontweight="bold")
ax.set_xticks(range(len(modeles)), [n for n, _ in modeles], fontsize=9)
ax.set_ylim(0.7, 1.0)
ax.set_ylabel("Score sur le jeu de test")
ax.set_title(f"Comparaison des modeles - jeu de test (864 echantillons, jours 34 a 39) [M]\n"
             f"Perte de F1 due a la compression Edge : {m['perte_f1_compression_points']} points (seuil H1 : 3 points)",
             fontsize=10, loc="left")
ax.legend(frameon=False, ncol=3, loc="upper left")
ax.spines[["top", "right"]].set_visible(False)
ax.grid(axis="y", color="#e5e7eb", lw=0.8); ax.set_axisbelow(True)
fig.tight_layout()
sortie = os.path.join(ICI, "resultats", "graphique_f1.png")
fig.savefig(sortie, dpi=140)
print("Graphique enregistre :", sortie)
