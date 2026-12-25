"""
Jalon 3 - Equipe 28 - Pipeline IA complet (a lancer sur PC ou Google Colab).

Etapes :
  1. Chargement du jeu de donnees (donnees/irrigation_dataset.csv)
  2. Decoupage SANS FUITE par jours entiers : entrainement / validation / test
     (des mesures d'une meme journee ne sont jamais a la fois en train et en test)
  3. Deux references (baselines) : regle seuil du Jalon 2 et regression logistique
  4. Modele avance (Fog/Cloud) : foret aleatoire de 100 arbres
  5. Compression pour l'Edge (elagage) : on cherche sur la VALIDATION la plus petite
     foret dont la perte de F1 reste < 3 points (hypothese H1), puis on mesure sur le TEST
  6. Exports :
       edge/model.h           -> modele Edge en C (micromlgen), a copier dans Wokwi
       edge/test_data.h       -> jeu de test rejoue par l'ESP32 (controle de coherence)
       fog/model_fog.joblib   -> modele du Fog
       cloud/models/          -> registre versionne des modeles (servi par l'API)
       ia/resultats/          -> metriques JSON + tableau + predictions PC

Usage : python entrainer.py      (Colab : !pip install micromlgen  puis  !python entrainer.py)
Features (meme ordre que le firmware) : [sol, ta, ha, light_pct]
"""
import json, os, time, hashlib, datetime
import joblib
import numpy as np
import pandas as pd
from micromlgen import port
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import precision_score, recall_score, f1_score, accuracy_score, confusion_matrix

ICI = os.path.dirname(os.path.abspath(__file__))
RACINE = os.path.join(ICI, "..")
FEATURES = ["sol", "ta", "ha", "light_pct"]
SEUIL = 30.0
GRAINE = 28
NS_EDGE = 300          # echantillons de test rejoues dans Wokwi (Flash limitee)


def chemin(*p):
    c = os.path.join(RACINE, *p)
    os.makedirs(os.path.dirname(c), exist_ok=True)
    return c


def metriques(y, p):
    return dict(precision=round(precision_score(y, p, zero_division=0), 4),
                rappel=round(recall_score(y, p, zero_division=0), 4),
                f1=round(f1_score(y, p, zero_division=0), 4),
                exactitude=round(accuracy_score(y, p), 4),
                matrice_confusion=confusion_matrix(y, p).tolist())


def temps_inference_us(model, X, rep=3):
    """Temps moyen par echantillon sur PC (une prediction a la fois, comme sur l'Edge)."""
    lignes = X[:200]
    t0 = time.perf_counter()
    for _ in range(rep):
        for x in lignes:
            model.predict(x.reshape(1, -1))
    return round((time.perf_counter() - t0) / (rep * len(lignes)) * 1e6, 1)


def taille_ko(fichier):
    return round(os.path.getsize(fichier) / 1024, 1)


def vote_majoritaire(rf, X):
    """Prediction exacte du code C genere (vote majoritaire des arbres, egalite -> 0).
    scikit-learn, lui, moyenne les probabilites : resultats parfois differents."""
    votes = np.sum([e.predict(X) for e in rf.estimators_], axis=0)
    return (votes > len(rf.estimators_) / 2).astype(int)


def noeuds(rf):
    return int(sum(e.tree_.node_count for e in rf.estimators_))


def main():
    df = pd.read_csv(chemin("donnees", "irrigation_dataset.csv"))
    jours = df.jour.max() + 1
    j_train, j_val = int(jours * 0.70), int(jours * 0.85)
    tr, va, te = df[df.jour < j_train], df[(df.jour >= j_train) & (df.jour < j_val)], df[df.jour >= j_val]
    Xtr, ytr = tr[FEATURES].values.astype(np.float32), tr.y.values
    Xva, yva = va[FEATURES].values.astype(np.float32), va.y.values
    Xte, yte = te[FEATURES].values.astype(np.float32), te.y.values
    print(f"Decoupage par jours : train {len(tr)} | val {len(va)} | test {len(te)} echantillons")

    res = {"donnees": dict(total=len(df), train=len(tr), validation=len(va), test=len(te),
                           part_y1=round(float(df.y.mean()), 3),
                           decoupage=f"jours 0-{j_train-1} / {j_train}-{j_val-1} / {j_val}-{jours-1}")}

    # --- 1. Baseline A : regle seuil du firmware Jalon 2 --------------------------
    p_regle = (Xte[:, 0] <= SEUIL).astype(int)
    res["baseline_regle_seuil"] = metriques(yte, p_regle)

    # --- 2. Baseline B : regression logistique ------------------------------------
    logreg = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000))
    logreg.fit(Xtr, ytr)
    res["baseline_regression_logistique"] = metriques(yte, logreg.predict(Xte))

    # --- 3. Modele avance : foret aleatoire (Fog / Cloud) --------------------------
    rf = RandomForestClassifier(n_estimators=100, min_samples_leaf=5, random_state=GRAINE, n_jobs=-1)
    rf.fit(Xtr, ytr)
    rf.set_params(n_jobs=1)   # 1 seul thread a l'inference : plus rapide pour 1 echantillon a la fois
    f_fog = chemin("fog", "model_fog.joblib")
    joblib.dump(rf, f_fog, compress=3)
    res["fog_foret_100_arbres"] = metriques(yte, rf.predict(Xte)) | dict(
        taille_ko=taille_ko(f_fog), noeuds=noeuds(rf), inference_pc_us=temps_inference_us(rf, Xte))

    # --- 4. Compression Edge : elagage choisi sur la validation --------------------
    f1_ref_val = f1_score(yva, rf.predict(Xva))
    candidats = []
    for n in (3, 5, 8, 10, 15):
        for d in (3, 4, 5, 6, 8):
            m = RandomForestClassifier(n_estimators=n, max_depth=d, min_samples_leaf=5, random_state=GRAINE).fit(Xtr, ytr)
            candidats.append((noeuds(m), n, d, f1_score(yva, vote_majoritaire(m, Xva)), m))
    candidats.sort(key=lambda c: c[0])
    choix = next((c for c in candidats if f1_ref_val - c[3] < 0.03), max(candidats, key=lambda c: c[3]))
    _, n_e, d_e, f1_val_e, edge = choix
    print(f"Edge retenu : {n_e} arbres, profondeur {d_e} (F1 val {f1_val_e:.3f} vs {f1_ref_val:.3f})")

    code_c = port(edge, classname="ModeleIrrigation")
    f_h = chemin("edge", "model.h")
    with open(f_h, "w") as f:
        f.write("// Genere par ia/entrainer.py - NE PAS MODIFIER A LA MAIN\n")
        f.write(f"// Foret aleatoire elaguee : {n_e} arbres, profondeur max {d_e}\n")
        f.write("// Entree : float x[4] = {sol, ta, ha, light_pct} ; sortie : 1 = besoin d'arrosage\n")
        f.write(code_c)
    p_edge = vote_majoritaire(edge, Xte)   # = ce que calcule l'ESP32
    joblib.dump(edge, chemin("ia", "modeles", "model_edge.joblib"))
    res["edge_foret_elaguee"] = metriques(yte, p_edge) | dict(
        arbres=n_e, profondeur=d_e, noeuds=noeuds(edge), taille_model_h_ko=taille_ko(f_h),
        inference_pc_us=temps_inference_us(edge, Xte))
    res["perte_f1_compression_points"] = round(
        (res["fog_foret_100_arbres"]["f1"] - res["edge_foret_elaguee"]["f1"]) * 100, 2)

    # --- 5. Jeu de test pour l'ESP32 + predictions PC (controle de coherence) -----
    rng = np.random.default_rng(GRAINE)
    idx = np.sort(rng.choice(len(Xte), size=min(NS_EDGE, len(Xte)), replace=False))
    Xs, ys, ps = Xte[idx], yte[idx], p_edge[idx]
    with open(chemin("edge", "test_data.h"), "w") as f:
        f.write("// Genere par ia/entrainer.py : echantillons du jeu de TEST (jamais vus a l'entrainement)\n")
        f.write("#pragma once\n#include <Arduino.h>   // PROGMEM, memcpy_P, pgm_read_byte\n")
        f.write(f"#define NS {len(idx)}\n#define NF {len(FEATURES)}\n")
        f.write("const float X_TEST[NS][NF] PROGMEM = {\n")
        f.write(",\n".join("  {" + ", ".join(f"{v:.2f}f" for v in x) + "}" for x in Xs))
        f.write("\n};\nconst uint8_t Y_TEST[NS] PROGMEM = {" + ",".join(map(str, ys)) + "};\n")
        f.write("// Predictions du MEME modele sur PC : l'ESP32 doit retrouver exactement les memes\n")
        f.write("const uint8_t P_PC[NS] PROGMEM = {" + ",".join(map(str, ps)) + "};\n")
    res["edge_sous_ensemble_rejoue"] = metriques(ys, ps) | dict(n=int(len(idx)))

    # --- 6. Registre des modeles cote Cloud --------------------------------------
    version = datetime.datetime.now().strftime("v%Y%m%d-%H%M")
    f_cloud = chemin("cloud", "models", f"model_fog_{version}.joblib")
    joblib.dump(rf, f_cloud, compress=3)
    joblib.dump(rf, chemin("cloud", "models", "model_fog_latest.joblib"), compress=3)
    registre_f = chemin("cloud", "models", "registre.json")
    registre = json.load(open(registre_f)) if os.path.exists(registre_f) else []
    registre.append(dict(version=version, fichier=os.path.basename(f_cloud),
                         sha256=hashlib.sha256(open(f_cloud, "rb").read()).hexdigest()[:16],
                         f1_test=res["fog_foret_100_arbres"]["f1"], features=FEATURES,
                         # statistiques d'entrainement : reference pour detecter une derive
                         stats_train={c: [round(float(tr[c].mean()), 3), round(float(tr[c].std()), 3)]
                                      for c in FEATURES},
                         date=datetime.datetime.now().isoformat(timespec="seconds")))
    json.dump(registre, open(registre_f, "w"), indent=2)
    res["version_modele"] = version

    # --- 7. Sauvegarde des resultats ----------------------------------------------
    json.dump(res, open(chemin("ia", "resultats", "metriques.json"), "w"), indent=2, ensure_ascii=False)
    lignes = []
    for nom, cle in [("Regle seuil J2 (baseline)", "baseline_regle_seuil"),
                     ("Regression logistique (baseline)", "baseline_regression_logistique"),
                     ("Foret 100 arbres - Fog/Cloud", "fog_foret_100_arbres"),
                     ("Foret elaguee - Edge", "edge_foret_elaguee")]:
        m = res[cle]
        lignes.append(f"| {nom} | {m['precision']:.3f} | {m['rappel']:.3f} | {m['f1']:.3f} | {m['exactitude']:.3f} |")
    tableau = ("| Modele | Precision | Rappel | F1 | Exactitude |\n|---|---|---|---|---|\n" + "\n".join(lignes))
    open(chemin("ia", "resultats", "tableau_resultats.md"), "w").write(tableau + "\n")
    print("\n" + tableau)
    print(f"\nPerte de F1 due a la compression : {res['perte_f1_compression_points']} points (H1 : < 3)")
    print(f"Taille : Fog {res['fog_foret_100_arbres']['taille_ko']} Ko (joblib) | "
          f"Edge {res['edge_foret_elaguee']['taille_model_h_ko']} Ko (model.h source)")


if __name__ == "__main__":
    main()
