#!/bin/sh
# Linux / WSL2 : cree les comptes MQTT (mots de passe hashes) a partir du fichier .env
set -e
. ./.env
docker run --rm -v "$(pwd)/mosquitto/config:/mosquitto/config" eclipse-mosquitto:2 sh -c "\
 mosquitto_passwd -c -b /mosquitto/config/passwd fog28 '$MQTT_PASSWORD_FOG' && \
 mosquitto_passwd -b /mosquitto/config/passwd edge28 '$MQTT_PASSWORD_EDGE' && \
 mosquitto_passwd -b /mosquitto/config/passwd dash28 '$MQTT_PASSWORD_DASH'; \
 chown 1883:1883 /mosquitto/config/passwd /mosquitto/config/acl && \
 chmod 0700 /mosquitto/config/passwd /mosquitto/config/acl; true"
echo "Comptes fog28, edge28, dash28 crees"
