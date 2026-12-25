"""
Jalon 3 - Equipe 28 - Generation du jeu de donnees d'irrigation (simulation).

Pourquoi une simulation ? La trace Wokwi du Jalon 2 ne contient que 24 echantillons
avec temperature et humidite de l'air constantes : insuffisant pour entrainer un modele
(il en faut au moins 1 000). On simule donc un bilan hydrique simple d'une parcelle.

Modele physique (simplifie, documente dans le rapport) :
  - meteo journaliere d'ete (Algerie du Nord) : temperature, humidite de l'air,
    luminosite avec cycle jour/nuit, variabilite d'un jour a l'autre et nuages ;
  - evapotranspiration par pas de 10 min :
        ET = k * f(T) * f(lumiere) * f(1 - HR) * sol / (sol + 15)
  - arrosages (irrigation manuelle aleatoire) et pluies rares ;
  - bruit de mesure des capteurs (sol +-1.5 %, T +-0.5 C, HR +-2 %, lumiere +-3 %).

Etiquette (ce que l'IA doit predire) - "besoin d'arrosage" :
  y = 1 si, SANS arrosage, l'humidite du sol passera sous le seuil (30 %)
      dans les 2 heures qui viennent (12 pas de 10 min), en utilisant la meteo reelle a venir.
  => la regle seuil du Jalon 2 (sol <= 30) ne voit le probleme qu'une fois le sol sec ;
     le modele doit ANTICIPER grace a la temperature, l'humidite de l'air et la lumiere.

Sortie : ../donnees/irrigation_dataset.csv  (colonnes : jour, pas, sol, ta, ha, light_pct, y)
Usage  : python generer_donnees.py [--jours 40] [--graine 28]
"""
import argparse, math, os
import numpy as np
import pandas as pd

SEUIL = 30.0          # seuil initial du firmware (%)
HORIZON = 12          # 12 pas de 10 min = 2 h d anticipation
PAS_PAR_JOUR = 144    # 24 h / 10 min


def meteo_jour(rng):
    """Parametres meteo d'une journee."""
    return dict(
        tmin=rng.uniform(14, 24),
        amplitude=rng.uniform(8, 18),        # Tmax = Tmin + amplitude
        hr_moy=rng.uniform(25, 70),
        nuages=rng.choice([0.0, 0.2, 0.5, 0.8], p=[0.55, 0.25, 0.15, 0.05]),
        pluie=rng.random() < 0.06,
    )


def meteo_pas(m, pas, rng):
    """Temperature, humidite de l'air et lumiere a un pas de la journee."""
    h = pas / 6.0                                     # heure 0..24
    cycle = math.sin(math.pi * (h - 6) / 12)          # >0 entre 6 h et 18 h
    ta = m["tmin"] + m["amplitude"] * max(0.0, math.sin(math.pi * (h - 7) / 14)) if 7 <= h <= 21 \
        else m["tmin"] + 0.15 * m["amplitude"]
    ha = m["hr_moy"] + 18 * (1 - max(0.0, cycle)) - 9 - 0.6 * (ta - 25)
    lum = 100 * max(0.0, cycle) * (1 - m["nuages"]) + rng.normal(0, 2)
    return ta, float(np.clip(ha, 10, 98)), float(np.clip(lum, 0, 100))


def evapo(sol, ta, ha, lum):
    """Perte d'humidite du sol (% par pas de 10 min)."""
    f_t = max(0.0, (ta - 8) / 25)
    f_l = 0.15 + 0.85 * lum / 100
    f_h = 0.3 + 0.7 * (1 - ha / 100)
    return 1.1 * f_t * f_l * f_h * sol / (sol + 15)


def simuler(jours, graine):
    rng = np.random.default_rng(graine)
    sol = rng.uniform(40, 60)
    meteo = []                       # vraie meteo de chaque pas (sans bruit)
    sols = []
    for j in range(jours):
        m = meteo_jour(rng)
        for p in range(PAS_PAR_JOUR):
            ta, ha, lum = meteo_pas(m, p, rng)
            meteo.append((j, p, ta, ha, lum))
            sols.append(sol)
            sol -= evapo(sol, ta, ha, lum)
            if m["pluie"] and 60 <= p < 66:
                sol += rng.uniform(2, 5)
            # irrigation du proprietaire : quand le sol est sec, avec un retard aleatoire,
            # ou ponctuellement au hasard -> on couvre toutes les plages d'humidite
            if (sol < rng.uniform(10, 30) and rng.random() < 0.05) or rng.random() < 0.0006:
                sol += rng.uniform(20, 45)
            sol = float(np.clip(sol, 1, 95))
    return meteo, sols


def etiqueter(meteo, sols):
    """y = 1 si le sol, laisse sans eau, tombe sous le seuil dans l'heure."""
    y = []
    n = len(sols)
    for i in range(n):
        s = sols[i]
        besoin = s <= SEUIL
        for k in range(1, HORIZON + 1):
            if besoin or i + k >= n:
                break
            _, _, ta, ha, lum = meteo[i + k - 1]
            s -= evapo(s, ta, ha, lum)
            besoin = s <= SEUIL
        y.append(int(besoin))
    return y


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jours", type=int, default=40)
    ap.add_argument("--graine", type=int, default=28)
    a = ap.parse_args()

    meteo, sols = simuler(a.jours, a.graine)
    y = etiqueter(meteo, sols)
    rng = np.random.default_rng(a.graine + 1)
    lignes = []
    for (j, p, ta, ha, lum), s, yy in zip(meteo, sols, y):
        lignes.append(dict(
            jour=j, pas=p,
            sol=round(float(np.clip(s + rng.normal(0, 1.5), 0, 100)), 2),
            ta=round(ta + rng.normal(0, 0.5), 1),
            ha=round(float(np.clip(ha + rng.normal(0, 2), 0, 100)), 1),
            light_pct=round(float(np.clip(lum + rng.normal(0, 3), 0, 100)), 1),
            y=yy))
    df = pd.DataFrame(lignes)
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "donnees")
    os.makedirs(out, exist_ok=True)
    chemin = os.path.join(out, "irrigation_dataset.csv")
    df.to_csv(chemin, index=False)
    print(f"{len(df)} echantillons -> {chemin}")
    print(f"Part de y=1 (besoin d'arrosage) : {df.y.mean():.1%}")


if __name__ == "__main__":
    main()
