# -*- coding: utf-8 -*-
"""Analyse de la capture reseau Wokwi (wokwi.pcap) - Jalon 3, equipe 28.

Calcule le volume de donnees transmis par l'ESP32 simule (exigence 4.2,
metrique "Reseau") : repartition par protocole, messages MQTT par topic,
debit en octets par minute pendant la phase MQTT.

Usage :  pip install scapy
         python tools/analyse_pcap.py captures/wokwi.pcap
"""
import sys
import collections
from scapy.all import rdpcap, IP, TCP, UDP

PORT_MQTT = 1883


def lire_publish(segments):
    """Extrait les messages MQTT PUBLISH (temps, topic, taille utile)."""
    out = []
    for t, data in segments:
        i = 0
        while i < len(data):
            entete = data[i]
            mult, longueur, j = 1, 0, i + 1
            while j < len(data):  # longueur restante (codage variable MQTT)
                b = data[j]
                longueur += (b & 127) * mult
                mult *= 128
                j += 1
                if b < 128:
                    break
            corps = data[j:j + longueur]
            if entete >> 4 == 3 and len(corps) > 2:  # 3 = PUBLISH
                lt = (corps[0] << 8) | corps[1]
                topic = corps[2:2 + lt].decode(errors="replace")
                qos = (entete >> 1) & 3
                debut = 2 + lt + (2 if qos else 0)
                out.append((t, topic, len(corps) - debut))
            i = j + longueur
    return out


def main(chemin):
    paquets = rdpcap(chemin)
    t0, t1 = float(paquets[0].time), float(paquets[-1].time)
    nb, octets = collections.Counter(), collections.Counter()
    montant, descendant = [], []  # segments MQTT (temps, taille, contenu)

    for p in paquets:
        taille = len(p)
        if IP in p and TCP in p and PORT_MQTT in (p[TCP].sport, p[TCP].dport):
            cle = "MQTT (TCP 1883)"
            seg = (float(p.time), taille, bytes(p[TCP].payload))
            (montant if p[TCP].dport == PORT_MQTT else descendant).append(seg)
        elif IP in p and UDP in p and 53 in (p[UDP].sport, p[UDP].dport):
            cle = "DNS"
        elif IP in p and UDP in p and 67 in (p[UDP].sport, p[UDP].dport):
            cle = "DHCP"
        elif IP in p:
            cle = "IP autre"
        else:
            cle = "Trames Wi-Fi 802.11 (balises, gestion)"
        nb[cle] += 1
        octets[cle] += taille

    print(f"Capture : {len(paquets)} paquets sur {t1 - t0:.1f} s")
    for cle in nb:
        print(f"  {cle:40s} {nb[cle]:5d} paquets {octets[cle]:8d} octets")

    pub_up = lire_publish([(t, d) for t, _, d in montant])
    pub_down = lire_publish([(t, d) for t, _, d in descendant])
    for nom, liste in (("ESP32 -> broker", pub_up), ("broker -> ESP32", pub_down)):
        print(nom)
        par_topic = collections.defaultdict(list)
        for _, topic, utile in liste:
            par_topic[topic].append(utile)
        for topic, tailles in par_topic.items():
            print(f"  {topic:40s} {len(tailles):4d} messages, "
                  f"charge utile moyenne {sum(tailles) / len(tailles):.1f} o")

    if pub_up:
        a, b = pub_up[0][0], pub_up[-1][0]
        duree = b - a
        up = sum(L for t, L, _ in montant if a <= t <= b)
        down = sum(L for t, L, _ in descendant if a <= t <= b)
        capteurs = [u for _, tp, u in pub_up if tp.endswith("/capteurs")]
        print(f"Phase MQTT : {duree:.1f} s")
        print(f"  Montant (trames completes) : {up / duree * 60:.0f} o/min")
        print(f"  Descendant (trames completes) : {down / duree * 60:.0f} o/min")
        print(f"  Charge utile des mesures : {sum(capteurs) / duree * 60:.0f} o/min "
              f"({len(capteurs)} messages)")


if __name__ == "__main__":
    main(sys.argv[1])
