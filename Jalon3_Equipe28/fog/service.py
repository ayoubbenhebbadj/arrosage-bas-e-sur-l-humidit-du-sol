"""
Jalon 3 - Equipe 28 - FOG : service d'inference + tampon hors ligne + synchro Cloud.

Ce que fait le service :
  1. s'abonne a m2i2a/equipe28/edge/capteurs sur le Mosquitto local (identifiants fog28)
  2. applique le modele du Fog (foret de 100 arbres) -> y_fog + probabilite
  3. publie m2i2a/equipe28/fog/resultats {"seq", "y", "proba", "lat_fog_ms"}
     (l'ESP32 s'en sert pour mesurer la latence aller-retour)
  4. stocke chaque mesure dans SQLite (fog/donnees/fog.db) = TAMPON en cas de coupure
  5. envoie au Cloud par lots (POST /api/mesures) ; si le Cloud est injoignable,
     les mesures restent dans le tampon et partent a la reprise
  6. recupere le seuil du Cloud (GET /api/seuil) et le pousse a l'ESP32 en MQTT retained
  7. verifie la version du modele (GET /api/modele/version) et le recharge si nouvelle

Variables d'environnement : MQTT_HOST, MQTT_PORT, MQTT_USER, MQTT_PASSWORD,
                            CLOUD_URL (ex. http://cloud:8000), API_KEY
"""
import io, json, logging, os, sqlite3, threading, time

import joblib
import numpy as np
import paho.mqtt.client as mqtt
import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s [FOG] %(message)s")
log = logging.getLogger()

ICI = os.path.dirname(os.path.abspath(__file__))
PREFIXE = "m2i2a/equipe28"
T_CAPTEURS = f"{PREFIXE}/edge/capteurs"
T_RESULTATS = f"{PREFIXE}/fog/resultats"
T_SEUIL = f"{PREFIXE}/edge/commande/seuil"
FEATURES = ["sol", "ta", "ha", "light_pct"]

MQTT_HOST = os.environ.get("MQTT_HOST", "localhost")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
CLOUD_URL = os.environ.get("CLOUD_URL", "http://localhost:8000").rstrip("/")
ENTETES = {"X-API-Key": os.environ.get("API_KEY", "")}
LOT = 50                 # mesures par envoi au Cloud
PERIODE_SYNCHRO = 5      # s
PERIODE_CLOUD = 30       # s : verification seuil + version du modele

# ---------------------------------------------------------------- modele
etat = {"modele": joblib.load(os.path.join(ICI, "model_fog.joblib")), "version": "locale", "seuil": None}
verrou_modele = threading.Lock()

# ---------------------------------------------------------------- tampon SQLite
os.makedirs(os.path.join(ICI, "donnees"), exist_ok=True)
db = sqlite3.connect(os.path.join(ICI, "donnees", "fog.db"), check_same_thread=False)
db.execute("CREATE TABLE IF NOT EXISTS tampon(id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT, envoye INTEGER DEFAULT 0)")
db.commit()
verrou_db = threading.Lock()


def inferer(d):
    x = np.array([[float(d[c]) for c in FEATURES]], dtype=np.float32)
    with verrou_modele:
        proba = float(etat["modele"].predict_proba(x)[0][1])
    return int(proba >= 0.5), proba


def on_connect(cli, userdata, flags, reason_code, properties):
    if reason_code == 0:
        log.info("Connecte au broker %s:%s", MQTT_HOST, MQTT_PORT)
        cli.subscribe(T_CAPTEURS, qos=1)
    else:
        log.error("Connexion MQTT refusee : %s", reason_code)


def on_message(cli, userdata, msg):
    t0 = time.perf_counter()
    try:
        d = json.loads(msg.payload)
        y, p = inferer(d)
    except Exception as e:                      # message mal forme : on l'ignore
        log.warning("Message ignore (%s) : %s", e, msg.payload[:80])
        return
    lat = round((time.perf_counter() - t0) * 1000, 2)
    cli.publish(T_RESULTATS, json.dumps({"seq": d.get("seq"), "y": y, "proba": round(p, 3),
                                         "lat_fog_ms": lat}), qos=0)
    d.update(y_fog=y, proba_fog=round(p, 3), lat_fog_ms=lat, recu_fog=time.time())
    with verrou_db:
        db.execute("INSERT INTO tampon(payload) VALUES(?)", (json.dumps(d),))
        db.commit()
    log.info("seq=%s sol=%.1f ia_edge=%s y_fog=%d (p=%.2f) %.2f ms",
             d.get("seq"), float(d["sol"]), d.get("ia", "-"), y, p, lat)


def synchro_cloud():
    """Vide le tampon vers le Cloud ; en cas d'echec, reessaie plus tard (rien n'est perdu)."""
    hors_ligne = False
    while True:
        time.sleep(PERIODE_SYNCHRO)
        with verrou_db:
            rows = db.execute("SELECT id, payload FROM tampon WHERE envoye=0 ORDER BY id LIMIT ?", (LOT,)).fetchall()
            en_attente = db.execute("SELECT COUNT(*) FROM tampon WHERE envoye=0").fetchone()[0]
        if not rows:
            continue
        try:
            r = requests.post(f"{CLOUD_URL}/api/mesures", json=[json.loads(p) for _, p in rows],
                              headers=ENTETES, timeout=5)
            r.raise_for_status()
            with verrou_db:
                db.executemany("UPDATE tampon SET envoye=1 WHERE id=?", [(i,) for i, _ in rows])
                db.commit()
            if hors_ligne:
                log.info("Cloud de nouveau joignable : reprise de l'envoi du tampon")
            hors_ligne = False
            log.info("Synchro Cloud : %d mesures envoyees (%d restaient en attente)", len(rows), en_attente)
        except Exception as e:
            if not hors_ligne:
                code = getattr(getattr(e, "response", None), "status_code", "")
                log.warning("Cloud injoignable (%s %s) : les mesures restent dans le tampon local",
                            type(e).__name__, code)
            hors_ligne = True


def suivi_cloud(cli):
    """Seuil et version du modele pilotes par le Cloud."""
    while True:
        try:
            s = requests.get(f"{CLOUD_URL}/api/seuil", headers=ENTETES, timeout=5).json()["seuil"]
            if s != etat["seuil"]:
                cli.publish(T_SEUIL, json.dumps({"seuil": s}), qos=1, retain=True)
                log.info("Nouveau seuil %.1f publie (retained) vers l'ESP32", s)
                etat["seuil"] = s
            v = requests.get(f"{CLOUD_URL}/api/modele/version", headers=ENTETES, timeout=5).json()["version"]
            if v != etat["version"]:
                r = requests.get(f"{CLOUD_URL}/api/modele/latest", headers=ENTETES, timeout=20)
                r.raise_for_status()
                nouveau = joblib.load(io.BytesIO(r.content))
                with verrou_modele:
                    etat["modele"], etat["version"] = nouveau, v
                log.info("Modele %s telecharge depuis le Cloud et recharge", v)
        except Exception as e:
            log.warning("Suivi Cloud impossible (%s) : on garde seuil et modele actuels", type(e).__name__)
        time.sleep(PERIODE_CLOUD)


def main():
    cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="equipe28-fog")
    cli.username_pw_set(os.environ.get("MQTT_USER", "fog28"), os.environ["MQTT_PASSWORD"])
    cli.on_connect, cli.on_message = on_connect, on_message
    cli.reconnect_delay_set(1, 30)              # reconnexion automatique si le broker tombe
    while True:
        try:
            cli.connect(MQTT_HOST, MQTT_PORT, keepalive=30)
            break
        except OSError as e:
            log.warning("Broker indisponible (%s), nouvel essai dans 3 s", e)
            time.sleep(3)
    threading.Thread(target=synchro_cloud, daemon=True).start()
    threading.Thread(target=suivi_cloud, args=(cli,), daemon=True).start()
    cli.loop_forever(retry_first_connection=True)


if __name__ == "__main__":
    main()
