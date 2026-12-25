"""
Jalon 3 - Equipe 28 - Noeud Edge emule en Python (Annexe F.4, option E).

Il ne remplace PAS l'ESP32 Wokwi : il sert aux tests que Wokwi ne permet pas
(securite, charge, coupures, nombreuses repetitions).

Modes :
  python emulateur_edge.py rejeu    --n 200            rejoue le jeu de donnees en JSON "firmware"
  python emulateur_edge.py latence  --n 100            100 allers-retours Edge -> Fog -> Edge :
                                                       moyenne et ecart-type (CSV dans ia/resultats)
  python emulateur_edge.py securite                    preuves E5 : connexion anonyme refusee,
                                                       mauvais mot de passe refuse, ACL appliquee

Variables : MQTT_HOST (defaut localhost), MQTT_PASSWORD_EDGE, MQTT_PASSWORD_FOG (mode securite)
"""
import argparse, csv, json, os, statistics, sys, threading, time

import paho.mqtt.client as mqtt

ICI = os.path.dirname(os.path.abspath(__file__))
P = "m2i2a/equipe28"
HOST = os.environ.get("MQTT_HOST", "localhost")
PORT = int(os.environ.get("MQTT_PORT", "1883"))


def lire_env():
    """Lit ../.env si les variables ne sont pas deja definies."""
    f = os.path.join(ICI, "..", ".env")
    if os.path.exists(f):
        for ligne in open(f):
            if "=" in ligne and not ligne.lstrip().startswith("#"):
                k, v = ligne.strip().split("=", 1)
                os.environ.setdefault(k, v)


def client(nom, user=None, mdp=None):
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"equipe28-{nom}-{os.getpid()}")
    if user:
        c.username_pw_set(user, mdp)
    return c


def connecter(c, attente=5):
    resultat = {}
    ok = threading.Event()
    c.on_connect = lambda cl, u, f, rc, p: (resultat.update(rc=rc), ok.set())
    c.connect(HOST, PORT, 30)
    c.loop_start()
    ok.wait(attente)
    return resultat.get("rc")


def lignes_dataset():
    with open(os.path.join(ICI, "..", "donnees", "irrigation_dataset.csv")) as f:
        yield from csv.DictReader(f)


def message(i, r):
    return {"node": "edge28-emu", "ts": int(time.time() * 1000) % 10**9, "seq": i,
            "sol": float(r["sol"]), "ta": float(r["ta"]), "ha": float(r["ha"]),
            "light_pct": float(r["light_pct"]), "vanne": int(float(r["sol"]) <= 30),
            "per_ms": 2000, "mode": "emule", "dht_ok": True}


def rejeu(n, periode):
    c = client("edge", "edge28", os.environ["MQTT_PASSWORD_EDGE"])
    rc = connecter(c)
    print("Connexion edge28 :", rc)
    for i, r in enumerate(lignes_dataset(), 1):
        if i > n:
            break
        c.publish(f"{P}/edge/capteurs", json.dumps(message(i, r)), qos=1).wait_for_publish(5)
        print(f"seq={i} publie")
        time.sleep(periode)
    c.loop_stop()


def latence(n):
    c = client("edge", "edge28", os.environ["MQTT_PASSWORD_EDGE"])
    recu, t_envoi, mesures = threading.Event(), {}, []

    def on_msg(cl, u, m):
        d = json.loads(m.payload)
        if d.get("seq") in t_envoi:
            mesures.append(((time.perf_counter() - t_envoi[d["seq"]]) * 1000, d.get("lat_fog_ms")))
            recu.set()

    c.on_message = on_msg
    connecter(c)
    c.subscribe(f"{P}/fog/resultats", qos=0)
    time.sleep(0.5)
    lignes = lignes_dataset()
    for i in range(1, n + 1):
        recu.clear()
        t_envoi[i + 10**6] = time.perf_counter()
        c.publish(f"{P}/edge/capteurs", json.dumps(message(i + 10**6, next(lignes))), qos=1)
        if not recu.wait(3):
            print(f"seq={i} : pas de reponse du Fog (perdu)")
    c.loop_stop()
    if not mesures:
        sys.exit("Aucune reponse : le service Fog tourne-t-il ?")
    rtt = [m[0] for m in mesures]
    out = os.path.join(ICI, "..", "ia", "resultats", "latence_edge_fog.csv")
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rtt_ms", "inference_fog_ms"])
        w.writerows([(round(a, 2), b) for a, b in mesures])
    print(f"Latence aller-retour Edge->Fog->Edge sur {len(rtt)}/{n} essais : "
          f"moyenne {statistics.mean(rtt):.1f} ms, ecart-type {statistics.pstdev(rtt):.1f} ms, "
          f"min {min(rtt):.1f}, max {max(rtt):.1f}  [M] -> {out}")


def securite():
    print("=== Preuves de securite MQTT (exigence E5) ===")
    rc = connecter(client("anonyme"))
    print(f"1. Connexion anonyme            -> {rc}  (attendu : refusee / Not authorized)")
    rc = connecter(client("intrus", "edge28", "mauvais-mot-de-passe"))
    print(f"2. Mauvais mot de passe         -> {rc}  (attendu : refusee)")

    fog = client("fog", "fog28", os.environ["MQTT_PASSWORD_FOG"])
    vus = []
    # on ignore les messages "retained" deja presents (ex. seuil publie par le Fog)
    fog.on_message = lambda cl, u, m: None if m.retain else vus.append((m.topic, m.payload.decode()))
    print(f"3. Connexion fog28              -> {connecter(fog)}  (attendu : Success)")
    fog.subscribe(f"{P}/#")
    time.sleep(0.5)
    edge = client("edge", "edge28", os.environ["MQTT_PASSWORD_EDGE"])
    print(f"4. Connexion edge28             -> {connecter(edge)}  (attendu : Success)")
    edge.publish(f"{P}/edge/capteurs", json.dumps({"test": "autorise"}), qos=1)
    edge.publish(f"{P}/edge/commande/seuil", json.dumps({"seuil": 79}), qos=1)   # interdit par l'ACL
    edge.publish(f"{P}/fog/resultats", json.dumps({"test": "interdit"}), qos=1)   # interdit par l'ACL
    time.sleep(1.5)
    ok = any(t == f"{P}/edge/capteurs" and "autorise" in p for t, p in vus)
    bloque = not any("79" in p or "interdit" in p for t, p in vus)
    print(f"5. edge28 publie ses mesures     -> {'recu par le Fog' if ok else 'NON recu'}  (attendu : recu)")
    print(f"6. edge28 tente d'ecrire une commande de seuil / un resultat Fog -> "
          f"{'BLOQUE par l ACL' if bloque else 'PASSE (probleme !)'}  (attendu : bloque)")
    print("   Preuve cote broker : 'Denied PUBLISH' dans  docker compose logs mosquitto")
    edge.loop_stop()
    fog.loop_stop()


if __name__ == "__main__":
    lire_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["rejeu", "latence", "securite"])
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--periode", type=float, default=0.5)
    a = ap.parse_args()
    {"rejeu": lambda: rejeu(a.n, a.periode), "latence": lambda: latence(a.n), "securite": securite}[a.mode]()
