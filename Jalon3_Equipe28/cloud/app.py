"""
Jalon 3 - Equipe 28 - CLOUD : API REST (FastAPI) + base SQLite + registre des modeles.

Routes (contrat du Jalon 2) :
  POST /api/mesures          recoit une mesure ou un lot de mesures (envoye par le Fog)
  GET  /api/mesures          dernieres mesures stockees
  GET  /api/modele/latest    telecharge le dernier modele (en-tete X-Model-Version)
  GET  /api/modele/version   version et metadonnees du dernier modele
  GET  /api/seuil            seuil d'arrosage courant
  PUT  /api/seuil            change le seuil (5 a 80) -> le Fog le pousse a l'ESP32 par MQTT
  GET  /api/supervision      surveillance du modele : accord Edge/Fog, derive des donnees,
                             recommandation de re-entrainement
  GET  /api/sante            test de vie (sans cle)

Securite : chaque route /api/* exige l'en-tete X-API-Key (variable d'environnement API_KEY).
Lancement : uvicorn app:app --host 0.0.0.0 --port 8000
"""
import json, os, sqlite3, threading, time
from typing import List, Union

from fastapi import Body, FastAPI, Header, HTTPException, Depends
from fastapi.responses import FileResponse

ICI = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("CLOUD_DB", os.path.join(ICI, "donnees", "cloud.db"))
MODELES = os.path.join(ICI, "models")
API_KEY = os.environ.get("API_KEY", "")
ACCORD_MIN = 0.90      # critere de re-entrainement : accord Edge/Fog < 90 %
DERIVE_MAX = 1.0       # ... ou une variable derive de plus d'1 ecart-type

os.makedirs(os.path.dirname(DB), exist_ok=True)
verrou = threading.Lock()
db = sqlite3.connect(DB, check_same_thread=False)
db.execute("""CREATE TABLE IF NOT EXISTS mesures(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recu_le REAL, node TEXT, seq INTEGER, ts INTEGER,
    sol REAL, ta REAL, ha REAL, light_pct REAL,
    vanne INTEGER, mode TEXT, ia_edge INTEGER, y_fog INTEGER, proba_fog REAL,
    payload TEXT)""")
db.execute("CREATE TABLE IF NOT EXISTS config(cle TEXT PRIMARY KEY, valeur TEXT)")
db.execute("INSERT OR IGNORE INTO config VALUES('seuil', '30')")
db.commit()

app = FastAPI(title="Equipe 28 - Cloud irrigation AIoT", version="J3")


def verifier_cle(x_api_key: str = Header(default="")):
    if not API_KEY:
        raise HTTPException(500, "API_KEY non definie cote serveur")
    if x_api_key != API_KEY:
        raise HTTPException(401, "Cle API invalide")


def registre():
    try:
        return json.load(open(os.path.join(MODELES, "registre.json")))
    except FileNotFoundError:
        return []


@app.get("/api/sante")
def sante():
    return {"ok": True, "heure": time.time()}


@app.post("/api/mesures", dependencies=[Depends(verifier_cle)])
def recevoir(m: Union[List[dict], dict] = Body(...)):
    lot = m if isinstance(m, list) else [m]
    with verrou:
        for d in lot:
            db.execute("""INSERT INTO mesures(recu_le,node,seq,ts,sol,ta,ha,light_pct,vanne,mode,
                          ia_edge,y_fog,proba_fog,payload) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (time.time(), d.get("node"), d.get("seq"), d.get("ts"), d.get("sol"), d.get("ta"),
                        d.get("ha"), d.get("light_pct"), d.get("vanne"), d.get("mode"), d.get("ia"),
                        d.get("y_fog"), d.get("proba_fog"), json.dumps(d)))
        db.commit()
    return {"ok": True, "recus": len(lot)}


@app.get("/api/mesures", dependencies=[Depends(verifier_cle)])
def lister(limit: int = 50):
    with verrou:
        cur = db.execute("SELECT payload FROM mesures ORDER BY id DESC LIMIT ?", (limit,))
        lignes = [json.loads(r[0]) for r in cur.fetchall()]
        total = db.execute("SELECT COUNT(*) FROM mesures").fetchone()[0]
    return {"total": total, "mesures": lignes}


@app.get("/api/modele/version", dependencies=[Depends(verifier_cle)])
def version():
    r = registre()
    if not r:
        raise HTTPException(404, "Aucun modele dans le registre")
    return r[-1]


@app.get("/api/modele/latest", dependencies=[Depends(verifier_cle)])
def modele():
    r = registre()
    if not r:
        raise HTTPException(404, "Aucun modele dans le registre")
    return FileResponse(os.path.join(MODELES, r[-1]["fichier"]),
                        headers={"X-Model-Version": r[-1]["version"]},
                        filename="model_fog_latest.joblib")


@app.get("/api/seuil", dependencies=[Depends(verifier_cle)])
def lire_seuil():
    with verrou:
        v = db.execute("SELECT valeur FROM config WHERE cle='seuil'").fetchone()[0]
    return {"seuil": float(v)}


@app.put("/api/seuil", dependencies=[Depends(verifier_cle)])
def changer_seuil(m: dict = Body(...)):
    s = m.get("seuil")
    if not isinstance(s, (int, float)) or not 5 <= s <= 80:
        raise HTTPException(422, "seuil doit etre un nombre entre 5 et 80")
    with verrou:
        db.execute("UPDATE config SET valeur=? WHERE cle='seuil'", (str(s),))
        db.commit()
    return {"seuil": float(s)}


@app.get("/api/supervision", dependencies=[Depends(verifier_cle)])
def supervision(fenetre: int = 500):
    """Surveillance de la qualite des predictions (sans etiquette terrain disponible) :
    - accord entre le petit modele Edge et le gros modele Fog ;
    - derive : ecart des moyennes recentes aux moyennes d'entrainement, en ecarts-types."""
    with verrou:
        rows = db.execute("""SELECT sol,ta,ha,light_pct,ia_edge,y_fog FROM mesures
                             ORDER BY id DESC LIMIT ?""", (fenetre,)).fetchall()
    if not rows:
        return {"n": 0, "message": "pas encore de mesures"}
    paires = [(r[4], r[5]) for r in rows if r[4] is not None and r[5] is not None]
    accord = round(sum(a == b for a, b in paires) / len(paires), 3) if paires else None
    derive = {}
    reg = registre()
    if reg and "stats_train" in reg[-1]:
        for i, c in enumerate(["sol", "ta", "ha", "light_pct"]):
            vals = [r[i] for r in rows if r[i] is not None]
            moy, et = reg[-1]["stats_train"][c]
            if vals and et:
                derive[c] = round(abs(sum(vals) / len(vals) - moy) / et, 2)
    raisons = []
    if accord is not None and accord < ACCORD_MIN:
        raisons.append(f"accord Edge/Fog {accord} < {ACCORD_MIN}")
    raisons += [f"derive {c} = {z} ecart-type" for c, z in derive.items() if z > DERIVE_MAX]
    return {"n": len(rows), "accord_edge_fog": accord, "derive_ecarts_types": derive,
            "reentrainement_recommande": bool(raisons), "raisons": raisons,
            "modele": reg[-1]["version"] if reg else None}
