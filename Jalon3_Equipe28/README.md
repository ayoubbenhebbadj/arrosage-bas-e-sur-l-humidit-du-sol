# Jalon 3 – Équipe 28 – Pipeline IA + communication MQTT

Projet : irrigation intelligente AIoT Edge – Fog – Cloud (Master 2 I2A, UMBB).
Ce dossier ajoute au Jalon 2 : le **pipeline IA complet** et la **communication MQTT sécurisée** avec le Fog et le Cloud.

```
Jalon3_Equipe28/
├── donnees/irrigation_dataset.csv   5 760 échantillons générés (script ia/generer_donnees.py)
├── ia/
│   ├── generer_donnees.py           simulation du bilan hydrique + étiquette "besoin d'arrosage"
│   ├── entrainer.py                 baselines, forêt 100 arbres, compression Edge, exports
│   ├── pipeline_IA_colab.ipynb      même pipeline dans Google Colab (+ graphique)
│   ├── modeles/model_edge.joblib    modèle Edge (version Python)
│   └── resultats/                   metriques.json, tableau_resultats.md
├── edge/                            À COPIER DANS WOKWI
│   ├── sketch.ino                   firmware J2 + inférence TinyML + auto-test + latence
│   ├── model.h                      forêt élaguée exportée en C (micromlgen)
│   ├── test_data.h                  300 échantillons de test rejoués par l'ESP32
│   └── diagram.json, libraries.txt  inchangés depuis le J2
├── fog/service.py + model_fog.joblib     inférence Fog, tampon SQLite, synchro Cloud
├── cloud/app.py + models/                API FastAPI, base SQLite, registre des modèles
├── mosquitto/config/                     broker sécurisé : mots de passe + ACL + pont Wokwi
├── tools/emulateur_edge.py               nœud Edge émulé : tests sécurité, latence, rejeu
├── docker-compose.yml, Dockerfile, requirements.txt
└── .env.exemple, creer_utilisateurs.ps1 / .sh
```

---

## 1. Chaîne complète

```
ESP32 Wokwi ──MQTT──► broker.emqx.io ──pont──► Mosquitto Fog (mdp + ACL) ──► service Fog ──REST──► Cloud FastAPI
  (modèle Edge)                                        ▲                     (modèle Fog,          (SQLite, registre,
                                                       │                      tampon SQLite)        supervision)
  ◄── seuil (retained) + résultats Fog ────────────────┴──────────── GET /api/seuil, /api/modele ◄──┘
```

Pourquoi un **pont** ? Wokwi ne peut pas joindre le PC (Annexe F.4). L'ESP32 reste sur le broker public, comme au J2. Le Mosquitto du Fog s'y connecte et importe **uniquement** les topics de l'Edge. Il exporte **uniquement** la commande de seuil et les résultats du Fog. Les comptes, l'ACL, les données du Fog et le Cloud restent privés.

---

## 2. Lancer le pipeline IA (le plus économe : Google Colab)

1. Ouvrir `ia/pipeline_IA_colab.ipynb` dans Colab, puis téléverser `Jalon3_Equipe28.zip`.
2. Exécuter les cellules dans l'ordre et télécharger `sorties_J3.zip`.

Sur PC (Python 3.10+) : `pip install -r requirements.txt`, puis `python ia/generer_donnees.py` et `python ia/entrainer.py`.

> Les fichiers déjà fournis (`model.h`, `test_data.h`, `.joblib`) sont ceux que produisent ces commandes (graines fixées). Si vous ré-entraînez, recopiez les nouveaux `model.h` et `test_data.h` dans Wokwi.

---

## 3. Edge : mettre à jour le projet Wokwi

1. Ouvrir https://wokwi.com/projects/482688819708706817 et faire **Save a copy** pour ne pas écraser la version J2.
2. Remplacer tout le contenu de `sketch.ino` par `edge/sketch.ino`.
3. Ajouter deux fichiers avec le bouton **▾ → New file…** : `model.h` et `test_data.h`, puis y coller le contenu des fichiers fournis.
4. Lancer la simulation. Le moniteur série affiche d'abord :
   ```
   ====== AUTO-TEST MODELE EDGE (J3) ======
   N=300  TP=.. FP=.. FN=.. TN=..
   Exactitude=0.943 ... F1=...
   Coherence ESP32 / PC : 300/300 predictions identiques
   Temps d'inference moyen : ... us (indicatif, simulateur)
   ```
   → **capture d'écran n°1**. Elle montre que le modèle tourne réellement sur l'ESP32 et qu'il donne les mêmes résultats que sur le PC.
5. Chaque mesure contient maintenant `"ia":0/1` et `"inf_us":...`. Quand le Fog répond, une ligne `LAT seq=.. rtt_ms=..` s'affiche → **capture n°2**.

Ce que l'IA change sur l'Edge : la règle seuil reste un filet de sécurité (sol ≤ seuil ⇒ vanne ouverte). En plus, le modèle **anticipe** : il ouvre la vanne avant que le sol passe sous le seuil quand il fait chaud, sec et ensoleillé. Si le DHT22 est en panne, seule la règle s'applique.

Pour voir l'IA décider avant le seuil dans Wokwi : mettre le sol vers 33–36 %, puis cliquer sur le DHT22 et monter la température (≈ 35 °C) et baisser l'humidité de l'air (≈ 20 %), avec la photorésistance en pleine lumière.

---

## 4. Fog + Cloud avec Docker (sur UN seul PC de l'équipe)

Données mobiles : environ 10 Mo pour l'image Mosquitto et environ 150 Mo pour l'image Python (téléchargée **une seule fois**, partagée par le Fog et le Cloud). Node-RED n'est pas inclus afin de ne pas télécharger 500 Mo de plus.

```powershell
copy .env.exemple .env            # puis choisir VOS mots de passe dans .env
.\creer_utilisateurs.ps1          # crée fog28, edge28, dash28 (mots de passe hachés)
#   si Windows bloque le script : powershell -ExecutionPolicy Bypass -File .\creer_utilisateurs.ps1
docker compose up -d --build
docker compose logs -f fog        # on doit voir "Connecte au broker" puis les mesures Wokwi
```

Vérifications :
```powershell
# Cloud (remplacer LA_CLE par API_KEY du fichier .env)
curl.exe http://localhost:8000/api/sante
curl.exe -H "X-API-Key: LA_CLE" http://localhost:8000/api/mesures?limit=3
curl.exe -H "X-API-Key: LA_CLE" http://localhost:8000/api/modele/version
curl.exe -H "X-API-Key: LA_CLE" http://localhost:8000/api/supervision
# changer le seuil depuis le Cloud -> le Fog le pousse a l'ESP32 (visible dans Wokwi : "New threshold: 35")
curl.exe -X PUT -H "X-API-Key: LA_CLE" -H "Content-Type: application/json" -d "{\"seuil\":35}" http://localhost:8000/api/seuil
# tout le trafic MQTT du projet (compte lecture seule)
docker exec e28-mosquitto mosquitto_sub -u dash28 -P MDP_DASH -t "m2i2a/equipe28/#" -v
```

L'API est aussi testable dans le navigateur : http://localhost:8000/docs

---

## 5. Tests avec le nœud émulé (sécurité, latence, coupures)

Depuis le dossier `tools` (avec Python installé et `pip install paho-mqtt`) :

```powershell
python emulateur_edge.py securite        # preuves E5
python emulateur_edge.py latence --n 100 # 100 allers-retours : moyenne + écart-type -> ia/resultats/latence_edge_fog.csv
python emulateur_edge.py rejeu --n 200   # injecte 200 mesures du jeu de données
```

Résultat attendu du test de sécurité :
```
1. Connexion anonyme            -> Not authorized
2. Mauvais mot de passe         -> Not authorized
3. Connexion fog28              -> Success
4. Connexion edge28             -> Success
5. edge28 publie ses mesures     -> recu par le Fog
6. edge28 tente d'ecrire une commande de seuil / un resultat Fog -> BLOQUE par l ACL
```
Côté broker, `docker compose logs mosquitto` affiche les lignes `Denied PUBLISH`.

Test de coupure (robustesse) : `docker compose stop cloud`, puis `python emulateur_edge.py rejeu --n 30`, puis `docker compose start cloud`. Le journal du Fog affiche « Cloud injoignable… les mesures restent dans le tampon local », puis « reprise de l'envoi du tampon » : aucune mesure n'est perdue.

---

## 6. Preuves à conserver pour le dossier `03_Simulation`

| N° | Preuve | Commande / endroit |
|---|---|---|
| 1 | Auto-test du modèle sur l'ESP32 | moniteur série Wokwi au démarrage |
| 2 | Mesures avec `ia`, `inf_us` et la ligne `LAT` | moniteur série Wokwi |
| 3 | Trafic MQTT du projet | `mosquitto_sub ... -v` |
| 4 | Sécurité (refus + ACL) | `emulateur_edge.py securite` + `docker compose logs mosquitto` |
| 5 | Inférence du Fog | `docker compose logs fog` |
| 6 | API Cloud | `/api/mesures`, `/api/modele/version`, `/api/supervision` |
| 7 | Changement de seuil de bout en bout | PUT `/api/seuil` → « New threshold » dans Wokwi |
| 8 | Coupure du Cloud et reprise | journal du Fog |

---

## 7. Éléments pour le rapport du Jalon 3

### 7.1 Données
- **Source** : simulation d'un bilan hydrique (`ia/generer_donnees.py`, graine 28) sur 40 jours d'été, au pas de 10 min, soit **5 760 échantillons**. Elle modélise une météo journalière (température, humidité de l'air, lumière, nuages, pluies rares), une évapotranspiration qui dépend de T, de la lumière et de 1 − HR, des arrosages aléatoires, et un bruit de capteur (sol ±1,5 %, T ±0,5 °C, HR ±2 %, lumière ±3 %).
- **Pourquoi** : la trace Wokwi du J2 (24 échantillons, T et HR constantes) ne suffit pas pour entraîner un modèle.
- **Étiquette y** : 1 si, sans arrosage, le sol passera sous le seuil (30 %) **dans les 2 heures**. C'est une tâche d'**anticipation** que la règle du J2 ne peut pas résoudre.
- **Découpage sans fuite** : par jours entiers, soit jours 0–27 pour l'entraînement (4 032), 28–33 pour la validation (864) et 34–39 pour le test (864). Des mesures consécutives d'une même journée ne sont jamais partagées entre l'entraînement et le test. Environ 24 % des échantillons ont y = 1.

### 7.2 Résultats sur le jeu de test (`ia/resultats/tableau_resultats.md`)

| Modèle | Précision | Rappel | F1 | Exactitude |
|---|---|---|---|---|
| Règle seuil J2 (baseline) | 0,933 | 0,792 | 0,857 | 0,951 |
| Régression logistique (baseline) | 0,856 | 0,969 | 0,909 | 0,964 |
| Forêt 100 arbres – Fog/Cloud | 0,875 | 0,924 | 0,899 | 0,962 |
| Forêt élaguée – Edge (5 arbres, prof. 3) | 0,860 | 0,887 | 0,873 | 0,953 |

| Ressources | Fog | Edge |
|---|---|---|
| Taille du modèle | 239 Ko (joblib) [M] | 8,3 Ko de code C (71 nœuds) [M] |
| Inférence | ≈ 3,8 ms sur PC [M] | à relever dans Wokwi (`inf_us`) [I] |
| Perte de F1 due à la compression | – | **2,6 points** < 3 → hypothèse H1 respectée [M] |

Lecture honnête de ces résultats :
- Les modèles améliorent surtout le **rappel** par rapport à la règle (0,79 → 0,89–0,97) : ils détectent plus tôt les besoins d'arrosage. La règle reste plus précise, mais elle réagit trop tard.
- La régression logistique obtient le meilleur F1 sur ce jeu. Pour ce problème presque linéaire, une forêt de 100 arbres n'apporte pas de gain. C'est un résultat à discuter, et une piste : une régression logistique se déploie sur l'Edge avec seulement 5 coefficients.
- Le jeu de test ne couvre que 6 jours simulés, donc les écarts de 1 à 2 points de F1 ne sont pas significatifs. Il faudra répéter avec plusieurs graines (`--graine`) pendant WP7.

### 7.3 Compression et déploiement par couche

| Couche | Modèle | Livraison |
|---|---|---|
| Edge | forêt élaguée (choisie sur la **validation** : la plus petite avec une perte de F1 < 3 pts), exportée en C par micromlgen | fichier `model.h` compilé dans le firmware |
| Fog | forêt 100 arbres | fichier joblib ; mise à jour automatique depuis le Cloud |
| Cloud | entraînement + registre versionné (`registre.json` : version, empreinte, F1, statistiques d'entraînement) | REST `GET /api/modele/latest` |

Contrôle de cohérence (Annexe F.6) : l'ESP32 rejoue 300 échantillons de test et compare chaque prédiction à celle du même modèle sur PC (`P_PC`). Attendu : **300/300 identiques**. Ce résultat a été vérifié en compilant `model.h` sur PC. Remarque : le code C vote à la majorité alors que scikit-learn fait la moyenne des probabilités. Le script utilise donc le vote majoritaire comme référence Edge.

### 7.4 Supervision et ré-entraînement
`GET /api/supervision` calcule deux indicateurs sur les 500 dernières mesures :
- l'accord entre le modèle Edge et le modèle Fog ;
- la dérive des données, c'est-à-dire l'écart de chaque moyenne à celle de l'entraînement, en écarts-types.

**Critère de ré-entraînement** : un accord inférieur à 90 % **ou** une dérive supérieure à 1 écart-type. On relance alors `entrainer.py`, ce qui crée une nouvelle version dans le registre. Le Fog la télécharge seul en moins de 30 s.

### 7.5 MQTT : topics et QoS

| Topic (`m2i2a/equipe28/…`) | Sens | QoS / retained | Justification |
|---|---|---|---|
| `edge/capteurs` | Edge → Fog | 0 (ESP32), 1 sur le pont | mesure périodique : une perte isolée est remplacée 2 à 6 s plus tard ; PubSubClient ne publie qu'en QoS 0 |
| `edge/etat`, `edge/statut` | Edge → Fog | 0 / retained | le dernier état est conservé pour tout nouvel abonné ; Last Will « offline » |
| `edge/commande/seuil` | Fog → Edge | 1 / **retained** | une commande ne doit pas se perdre ; retained : l'ESP32 la reçoit dès sa reconnexion |
| `fog/resultats` | Fog → Edge | 0 | réponse immédiate utilisée pour mesurer la latence ; aucune action critique ne dépend d'elle |

### 7.6 Sécurité (E5)
- Mosquitto du Fog avec `allow_anonymous false`, des mots de passe hachés (`mosquitto_passwd`) et une **ACL au moindre privilège** : `edge28` ne peut écrire que ses propres topics, `fog28` a tous les droits du projet, `dash28` est en lecture seule.
- Le Cloud est protégé par une clé API (`X-API-Key`). Le seuil est validé côté Cloud (5–80) **et** côté firmware.
- Aucun secret dans le code : tout est dans `.env`, qui est exclu du ZIP et de GitHub.
- **Limite déclarée** : le tronçon ESP32 ↔ broker public reste sans TLS (contrainte de Wokwi sans passerelle payante). Variante possible : un broker HiveMQ Cloud gratuit avec TLS (`WiFiClientSecure`, port 8883).

### 7.7 Limites de la simulation (à reprendre dans l'encadré F.8)
- Les données sont **synthétiques** : le modèle physique est simplifié et n'est pas calibré sur une parcelle réelle.
- Le modèle a été entraîné pour un seuil de 30 %. Si le seuil change, le modèle Edge suppose toujours 30 % : il faut ré-entraîner, ce que le registre et l'API permettent.
- Les temps d'inférence mesurés dans Wokwi sont **indicatifs [I]**. La latence mesurée avec le nœud émulé couvre le réseau local et le Fog **[M]**, sans le Wi-Fi réel.

---

## 8. Mise à jour du 14 décembre 2026

### 8.1 Projet Wokwi public du Jalon 3
https://wokwi.com/projects/483024957514795009 (aucun mot de passe : Wokwi-GUEST et broker public sans compte).

### 8.2 Installer Docker Desktop sous Windows
1. Dans une PowerShell **administrateur** : `wsl --install --no-distribution`, puis redémarrer le PC.
2. Lancer `Docker Desktop Installer.exe` : **Per-user installation**, moteur **WSL 2**.
3. Vérifier : `docker --version` et `docker compose version`.

### 8.3 Corrections apportées le 14/12
- **Droits du fichier `passwd`** : Mosquitto 2.1 tourne sous l'utilisateur 1883 et ne pouvait pas lire un fichier appartenant à root (droits 0700), d'où un redémarrage en boucle (`Unable to open pwfile`). Les scripts `creer_utilisateurs.ps1` et `.sh` font maintenant `chown 1883:1883` sur `passwd` et `acl` avant le `chmod 0700`.
- **Firmware (`edge/sketch.ino`)** : des redémarrages par chien de garde (`Interrupt wdt timeout`, `TG1WDT_SYS_RESET`) survenaient pendant les reconnexions Wi-Fi. Les tâches sont désormais attachées à un cœur avec `xTaskCreatePinnedToCore` : acquisition et traitement sur le cœur 1 (la lecture du DHT22 bloque brièvement les interruptions), Wi-Fi et MQTT sur le cœur 0. Résultat : 10 min de simulation, 200 mesures, aucun redémarrage.

### 8.4 Nouveaux scripts
| Script | Rôle | Commande |
|---|---|---|
| `tools/analyse_pcap.py` | Volume réseau de l'ESP32 depuis la capture Wokwi (octets/min, messages par topic) | `python tools/analyse_pcap.py captures/wokwi.pcap` |
| `tools/tableau_de_bord.py` | Tableau de bord Matplotlib (E6) : sol et seuil, air, décisions Edge/Fog, inférence Fog | `python tools/tableau_de_bord.py` (API) ou `--db cloud/donnees/cloud.db` |
| `ia/graphique_f1.py` | Graphique précision / rappel / F1 des quatre modèles | `python ia/graphique_f1.py` |

`analyse_pcap.py` demande en plus `pip install scapy`.

### 8.5 Mesures du 14/12 [M]
| Grandeur | Valeur | N |
|---|---|---|
| Latence Edge → Fog → Edge, émulateur et Mosquitto local | 44,9 ms ± 3,2 | 100 |
| Latence Edge → Fog → Edge, Wokwi via le pont Docker (firmware corrigé) | 522 ms ± 124 | 200 |
| Inférence Fog sous Docker | 6,6 à 18,7 ms (premier appel 89,8 ms) | 20 |
| Volume MQTT de l'ESP32 (mesure toutes les 3 s) | 9 243 o/min montant, 6 243 o/min descendant | 58 messages |
| Coupure du Cloud (2 min 13 s) | 20 mesures gardées dans le tampon puis renvoyées, 0 perdue | 20 |
| Supervision (500 dernières mesures) | accord Edge/Fog 100 %, dérive ta 1,79 et ha 1,95 écart-type, ré-entraînement recommandé | 500 |

### 8.6 Preuves (`captures/`, à placer dans `03_Simulation`)
- Captures 1 à 18 (auto-test, anticipation, chaîne MQTT, seuil, supervision, coupure, sécurité, `Denied PUBLISH`, `mosquitto_sub -v`, latence, watchdog).
- Journaux Wokwi et Docker du 14/12, `wokwi.pcap`, `video_chaine_complete.mp4` (1 min 54), `tableau_de_bord.png`, `liens_publics.txt`.

---

*Usage d'outils d'IA générative : code et documentation de ce jalon rédigés avec l'aide de Claude (Anthropic), puis relus, testés et adaptés par l'équipe. À déclarer dans `00_Equipe`.*
