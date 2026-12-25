
#include <Arduino.h>
#include <WiFi.h>
#include <PubSubClient.h>
#include <DHT.h>
#include <ArduinoJson.h>

// ===== JALON 3 : modele IA embarque (TinyML) =====
// model.h et test_data.h sont generes par ia/entrainer.py
// (dans Wokwi : bouton "+" > New file, coller le contenu)
#include "model.h"
#include "test_data.h"

Eloquent::ML::Port::ModeleIrrigation modeleEdge;

// =====================================================
// 1. CONFIGURATION DES BROCHES
// =====================================================

#define SOIL_PIN 34
#define DHT_PIN 4
#define LDR_PIN 35
#define VALVE_PIN 26

#define DHT_TYPE DHT22

DHT dht(DHT_PIN, DHT_TYPE);

// =====================================================
// 2. CONFIGURATION WIFI ET MQTT
// =====================================================

const char* WIFI_SSID = "Wokwi-GUEST";
const char* WIFI_PASSWORD = "";

const char* MQTT_SERVER = "broker.emqx.io";
const int MQTT_PORT = 1883;

const char* MQTT_CLIENT_ID = "equipe28-edge-mahdi";

const char* TOPIC_SENSOR = "m2i2a/equipe28/edge/capteurs";
const char* TOPIC_STATE = "m2i2a/equipe28/edge/etat";
const char* TOPIC_STATUS = "m2i2a/equipe28/edge/statut";
const char* TOPIC_COMMAND = "m2i2a/equipe28/edge/commande/seuil";
// J3 : reponse du Fog (sert a mesurer la latence aller-retour Edge -> Fog -> Edge)
const char* TOPIC_FOG_RESULT = "m2i2a/equipe28/fog/resultats";

// Heure d'envoi du dernier message (pour la latence aller-retour)
volatile uint32_t lastSentSeq = 0;
volatile uint32_t lastSentMs = 0;

WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);

// =====================================================
// 3. PARAMETRES DU SYSTEME
// =====================================================

float irrigationThreshold = 30.0;

const float HYSTERESIS = 5.0;
const float MARGIN = 10.0;

bool valveState = false;

uint32_t currentPeriod = 6000;
uint32_t sequenceNumber = 0;

unsigned long lastDHTRead = 0;

float lastTemperature = 0;
float lastAirHumidity = 0;

bool dhtValid = false;

// =====================================================
// 4. STRUCTURES DES DONNEES
// =====================================================

struct RawData {
    uint32_t seq;
    uint32_t timestamp;
    int soilRaw;
    int lightRaw;
    float temperature;
    float airHumidity;
    bool dhtOK;
};

struct ProcessedData {
    uint32_t seq;
    uint32_t timestamp;
    float soil;
    float temperature;
    float airHumidity;
    float light;
    bool valve;
    bool dhtOK;
    uint32_t period;
    char mode[20];
    uint8_t ia;          // J3 : prediction du modele Edge (1 = besoin d'arrosage)
    uint32_t infUs;      // J3 : temps d'inference mesure dans le simulateur (indicatif)
};

// =====================================================
// 5. OBJETS FREERTOS
// =====================================================

QueueHandle_t qRaw;
QueueHandle_t qMsg;

SemaphoreHandle_t samplingSemaphore;
SemaphoreHandle_t thresholdMutex;

TimerHandle_t samplingTimer;

// =====================================================
// 6. FILTRE MEDIAN
// =====================================================

float soilHistory[5] = {0, 0, 0, 0, 0};

int historyCount = 0;
int historyIndex = 0;

float medianFilter(float value) {

    soilHistory[historyIndex] = value;
    historyIndex = (historyIndex + 1) % 5;

    if (historyCount < 5) {
        historyCount++;
    }

    float sorted[5];

    for (int i = 0; i < historyCount; i++) {
        sorted[i] = soilHistory[i];
    }

    for (int i = 0; i < historyCount; i++) {
        for (int j = i + 1; j < historyCount; j++) {

            if (sorted[i] > sorted[j]) {
                float temp = sorted[i];
                sorted[i] = sorted[j];
                sorted[j] = temp;
            }
        }
    }

    return sorted[historyCount / 2];
}

// =====================================================
// 7. NORMALISATION DES CAPTEURS
// =====================================================

float soilToPercentage(int rawValue) {

    float percentage = (rawValue / 4095.0) * 100.0;

    return constrain(percentage, 0.0, 100.0);
}

float lightToPercentage(int rawValue) {

    float percentage = (rawValue / 4095.0) * 100.0;

    return constrain(percentage, 0.0, 100.0);
}

// =====================================================
// 8. TIMER FREERTOS
// =====================================================

void timerCallback(TimerHandle_t timer) {

    xSemaphoreGive(samplingSemaphore);
}

// =====================================================
// 9. RECEPTION DES COMMANDES MQTT
// =====================================================

void mqttCallback(
    char* topic,
    byte* payload,
    unsigned int length
) {

    JsonDocument doc;

    DeserializationError error =
        deserializeJson(doc, payload, length);

    if (error) {
        Serial.println("MQTT: Invalid JSON command");
        return;
    }

    // J3 : reponse du Fog -> latence aller-retour (horloge de l'Edge uniquement)
    if (strcmp(topic, TOPIC_FOG_RESULT) == 0) {
        uint32_t seq = doc["seq"] | 0;
        if (seq == lastSentSeq && lastSentMs != 0) {
            Serial.printf("LAT seq=%u rtt_ms=%u fog_y=%d\n",
                          (unsigned)seq, (unsigned)(millis() - lastSentMs),
                          (int)(doc["y"] | -1));
        }
        return;
    }

    if (doc["seuil"].is<float>() ||
        doc["seuil"].is<int>()) {

        float newThreshold = doc["seuil"];

        if (newThreshold >= 5 && newThreshold <= 80) {

            if (xSemaphoreTake(
                thresholdMutex,
                pdMS_TO_TICKS(100)
            ) == pdTRUE) {

                irrigationThreshold = newThreshold;

                xSemaphoreGive(thresholdMutex);

                Serial.print("New threshold: ");
                Serial.println(newThreshold);
            }
        }
    }
}

// =====================================================
// 10. TACHE ACQUISITION
// PRIORITE 3
// =====================================================

void taskAcq(void* parameter) {

    RawData data;

    while (true) {

        if (xSemaphoreTake(
            samplingSemaphore,
            portMAX_DELAY
        ) == pdTRUE) {

            uint32_t now = millis();

            // Lecture du sol
            data.soilRaw = analogRead(SOIL_PIN);

            // Lecture de la lumiere
            data.lightRaw = analogRead(LDR_PIN);

            // Lecture DHT22 toutes les 2 secondes minimum
            if (lastDHTRead == 0 ||
                now - lastDHTRead >= 2000) {

                float temp = dht.readTemperature();
                float humidity = dht.readHumidity();

                lastDHTRead = now;

                if (!isnan(temp) && !isnan(humidity)) {

                    lastTemperature = temp;
                    lastAirHumidity = humidity;
                    dhtValid = true;

                } else {

                    Serial.println("ERROR: DHT22 reading failed");
                }
            }

            data.temperature = lastTemperature;
            data.airHumidity = lastAirHumidity;
            data.dhtOK = dhtValid;

            data.timestamp = now;
            data.seq = ++sequenceNumber;

            // Envoi vers qRaw
            if (xQueueSend(
                qRaw,
                &data,
                pdMS_TO_TICKS(100)
            ) != pdTRUE) {

                Serial.println("WARNING: qRaw is full");
            }
        }
    }
}

// =====================================================
// 11. TACHE TRAITEMENT EDGE
// PRIORITE 2
// =====================================================

void taskTrait(void* parameter) {

    RawData raw;
    ProcessedData result;

    while (true) {

        if (xQueueReceive(
            qRaw,
            &raw,
            portMAX_DELAY
        ) == pdTRUE) {

            // Conversion des mesures
            float soil = soilToPercentage(raw.soilRaw);
            float light = lightToPercentage(raw.lightRaw);

            // Filtrage median
            soil = medianFilter(soil);

            // Lecture du seuil partage
            float threshold = 30.0;

            if (xSemaphoreTake(
                thresholdMutex,
                pdMS_TO_TICKS(100)
            ) == pdTRUE) {

                threshold = irrigationThreshold;

                xSemaphoreGive(thresholdMutex);
            }

            // ===== J3 : INFERENCE TinyML sur l'Edge (scenario S3) =====
            // Entree dans le meme ordre qu'a l'entrainement : sol, ta, ha, light_pct
            float x[4] = { soil, raw.temperature, raw.airHumidity, light };
            uint32_t t0 = micros();
            int ia = raw.dhtOK ? modeleEdge.predict(x) : 0;   // DHT en panne -> regle seule
            result.infUs = micros() - t0;
            result.ia = ia;

            // Classification
            if (soil <= threshold) {

                strcpy(result.mode, "critique");

            } else if (soil <= threshold + MARGIN) {

                strcpy(result.mode, "proche_seuil");

            } else {

                strcpy(result.mode, "normal");
            }

            // Decision avec hysteresis + IA
            // - la regle seuil reste un filet de securite (sol sec => ON)
            // - l'IA ANTICIPE : elle ouvre avant que le sol passe sous le seuil
            //   quand il fait chaud, sec et ensoleille
            if (soil <= threshold || ia == 1) {

                valveState = true;

            } else if (soil > threshold + HYSTERESIS) {

                valveState = false;
            }

            // L'IA prevoit un besoin : surveiller plus souvent
            if (ia == 1 && strcmp(result.mode, "normal") == 0) {
                strcpy(result.mode, "proche_seuil");
            }

            // Commande vanne
            digitalWrite(
                VALVE_PIN,
                valveState ? HIGH : LOW
            );

            // Periode adaptative
            if (strcmp(result.mode, "normal") == 0) {

                currentPeriod = 6000;

            } else if (
                strcmp(result.mode, "proche_seuil") == 0
            ) {

                currentPeriod = 3000;

            } else {

                currentPeriod = 2000;
            }

            // Mise a jour timer
            xTimerChangePeriod(
                samplingTimer,
                pdMS_TO_TICKS(currentPeriod),
                pdMS_TO_TICKS(10)
            );

            // Preparation des donnees
            result.seq = raw.seq;
            result.timestamp = raw.timestamp;

            result.soil = soil;
            result.temperature = raw.temperature;
            result.airHumidity = raw.airHumidity;
            result.light = light;

            result.valve = valveState;
            result.dhtOK = raw.dhtOK;
            result.period = currentPeriod;

            // Conservation de la derniere mesure
            xQueueOverwrite(qMsg, &result);

            // Affichage Edge
            Serial.println("\n========== EDGE PROCESSING ==========");

            Serial.print("Sequence: ");
            Serial.println(result.seq);

            Serial.print("Soil humidity: ");
            Serial.print(result.soil);
            Serial.println(" %");

            Serial.print("Temperature: ");
            Serial.print(result.temperature);
            Serial.println(" C");

            Serial.print("Air humidity: ");
            Serial.print(result.airHumidity);
            Serial.println(" %");

            Serial.print("Light: ");
            Serial.print(result.light);
            Serial.println(" %");

            Serial.print("Mode: ");
            Serial.println(result.mode);

            Serial.print("IA (besoin arrosage): ");
            Serial.print(result.ia);
            Serial.print("  | inference: ");
            Serial.print(result.infUs);
            Serial.println(" us");

            Serial.print("Valve: ");
            Serial.println(result.valve ? "ON" : "OFF");

            Serial.print("Sampling period: ");
            Serial.print(result.period);
            Serial.println(" ms");

            Serial.println("=====================================");
        }
    }
}

// =====================================================
// 12. CONNEXION MQTT
// =====================================================

bool connectMQTT() {

    if (mqtt.connected()) {
        return true;
    }

    Serial.println("Connecting to MQTT...");

    bool connected = mqtt.connect(
        MQTT_CLIENT_ID,
        TOPIC_STATUS,
        0,
        true,
        "{\"status\":\"offline\"}"
    );

    if (connected) {

        Serial.println("MQTT connected!");

        mqtt.publish(
            TOPIC_STATUS,
            "{\"status\":\"online\"}",
            true
        );

        if (mqtt.subscribe(TOPIC_COMMAND, 1)) {
            Serial.println("MQTT command topic subscribed!");
        }

        mqtt.subscribe(TOPIC_FOG_RESULT, 0);

        return true;

    } else {

        Serial.print("MQTT connection failed: ");
        Serial.println(mqtt.state());

        return false;
    }
}

// =====================================================
// 13. TACHE COMMUNICATION
// PRIORITE 1
// =====================================================

void taskCom(void* parameter) {

    ProcessedData data;

    bool wifiStarted = false;
    bool wifiAnnounced = false;

    unsigned long lastWifiAttempt = 0;
    unsigned long lastMqttAttempt = 0;

    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);

    while (true) {

        // =================================
        // INITIALISATION WIFI
        // =================================

        if (!wifiStarted) {

            Serial.println("Connecting to WiFi...");

            WiFi.begin(
                WIFI_SSID,
                WIFI_PASSWORD,
                6
            );

            wifiStarted = true;
            lastWifiAttempt = millis();
        }

        // =================================
        // GESTION PERTE WIFI
        // =================================

        if (WiFi.status() != WL_CONNECTED) {

            if (wifiAnnounced) {

                Serial.println("WiFi connection lost!");

                wifiAnnounced = false;

                mqtt.disconnect();
            }

            // Tentative de reconnexion
            if (millis() - lastWifiAttempt >= 10000) {

                Serial.println("Retrying WiFi connection...");

                WiFi.reconnect();

                lastWifiAttempt = millis();
            }

            vTaskDelay(pdMS_TO_TICKS(200));

            continue;
        }

        // =================================
        // WIFI CONNECTE
        // =================================

        if (!wifiAnnounced) {

            Serial.println("WiFi connected!");

            Serial.print("IP address: ");
            Serial.println(WiFi.localIP());

            wifiAnnounced = true;
        }

        // =================================
        // CONNEXION MQTT
        // =================================

        if (!mqtt.connected()) {

            if (millis() - lastMqttAttempt >= 5000) {

                mqtt.setSocketTimeout(3);

                connectMQTT();

                lastMqttAttempt = millis();
            }

            vTaskDelay(pdMS_TO_TICKS(100));

            continue;
        }

        // =================================
        // RECEPTION MQTT
        // =================================

        mqtt.loop();

        // =================================
        // RECUPERATION DERNIERE MESURE
        // =================================

        if (xQueueReceive(
            qMsg,
            &data,
            pdMS_TO_TICKS(100)
        ) == pdTRUE) {

            JsonDocument doc;

            doc["node"] = "edge28";
            doc["ts"] = data.timestamp;
            doc["seq"] = data.seq;

            doc["sol"] = data.soil;
            doc["ta"] = data.temperature;
            doc["ha"] = data.airHumidity;

            doc["light_pct"] = data.light;

            doc["vanne"] = data.valve ? 1 : 0;

            doc["per_ms"] = data.period;

            doc["mode"] = data.mode;

            doc["dht_ok"] = data.dhtOK;

            doc["ia"] = data.ia;            // J3 : decision du modele Edge
            doc["inf_us"] = data.infUs;     // J3 : temps d'inference [I]

            char jsonBuffer[512];

            serializeJson(doc, jsonBuffer);

            Serial.println("\n========== MQTT MESSAGE ==========");

            Serial.println(jsonBuffer);

            // Publication capteurs
            lastSentSeq = data.seq;
            lastSentMs = millis();

            bool published = mqtt.publish(
                TOPIC_SENSOR,
                jsonBuffer
            );

            if (published) {

                Serial.println("Sensor data published!");

            } else {

                Serial.println("MQTT publish failed!");
            }

            // Publication etat vanne
            bool statePublished = mqtt.publish(
                TOPIC_STATE,
                data.valve ? "ON" : "OFF",
                true
            );

            if (statePublished) {
                Serial.println("Valve state published!");
            }

            Serial.println("==================================");
        }

        vTaskDelay(pdMS_TO_TICKS(10));
    }
}

// =====================================================
// 13 bis. J3 : AUTO-TEST DU MODELE EDGE (rejeu du jeu de test)
// Mesure fonctionnelle reproductible : precision, rappel, F1 sur
// des echantillons jamais vus a l'entrainement + coherence avec le PC.
// =====================================================

void selfTestEdge() {

    int tp = 0, fp = 0, fn = 0, tn = 0, coherent = 0;
    uint32_t tTotal = 0;

    for (int i = 0; i < NS; i++) {

        float x[NF];
        memcpy_P(x, X_TEST[i], sizeof(x));

        uint32_t t0 = micros();
        int p = modeleEdge.predict(x);
        tTotal += micros() - t0;

        int y = pgm_read_byte(&Y_TEST[i]);
        if (p == pgm_read_byte(&P_PC[i])) coherent++;

        if (p == 1 && y == 1) tp++;
        else if (p == 1 && y == 0) fp++;
        else if (p == 0 && y == 1) fn++;
        else tn++;
    }

    float prec = (tp + fp) ? (float)tp / (tp + fp) : 0;
    float rap = (tp + fn) ? (float)tp / (tp + fn) : 0;
    float f1 = (prec + rap) ? 2 * prec * rap / (prec + rap) : 0;

    Serial.println("====== AUTO-TEST MODELE EDGE (J3) ======");
    Serial.printf("N=%d  TP=%d FP=%d FN=%d TN=%d\n", NS, tp, fp, fn, tn);
    Serial.printf("Exactitude=%.3f Precision=%.3f Rappel=%.3f F1=%.3f\n",
                  (float)(tp + tn) / NS, prec, rap, f1);
    Serial.printf("Coherence ESP32 / PC : %d/%d predictions identiques\n",
                  coherent, NS);
    Serial.printf("Temps d'inference moyen : %.1f us (indicatif, simulateur)\n",
                  (float)tTotal / NS);
    Serial.printf("Heap libre : %u octets\n", (unsigned)ESP.getFreeHeap());
    Serial.println("========================================");
}

// =====================================================
// 14. INITIALISATION
// =====================================================

void setup() {

    Serial.begin(115200);

    pinMode(VALVE_PIN, OUTPUT);

    digitalWrite(VALVE_PIN, LOW);

    analogReadResolution(12);

    dht.begin();

    selfTestEdge();   // J3 : rejeu du jeu de test avant le demarrage des taches

    Serial.println();

    Serial.println("====================================");
    Serial.println("       AIoT SMART IRRIGATION");
    Serial.println("             EQUIPE 28");
    Serial.println("====================================");

    // Configuration MQTT
    mqtt.setServer(MQTT_SERVER, MQTT_PORT);

    mqtt.setCallback(mqttCallback);

    mqtt.setBufferSize(512);

    mqtt.setKeepAlive(30);

    mqtt.setSocketTimeout(3);

    // Creation des queues
    qRaw = xQueueCreate(
        8,
        sizeof(RawData)
    );

    // Queue de taille 1 pour conserver la derniere mesure
    qMsg = xQueueCreate(
        1,
        sizeof(ProcessedData)
    );

    // Semaphore acquisition
    samplingSemaphore = xSemaphoreCreateBinary();

    // Mutex seuil
    thresholdMutex = xSemaphoreCreateMutex();

    // Timer FreeRTOS
    samplingTimer = xTimerCreate(
        "SamplingTimer",
        pdMS_TO_TICKS(6000),
        pdTRUE,
        NULL,
        timerCallback
    );

    // Verification objets FreeRTOS
    if (
        qRaw == NULL ||
        qMsg == NULL ||
        samplingSemaphore == NULL ||
        thresholdMutex == NULL ||
        samplingTimer == NULL
    ) {

        Serial.println("ERROR: FreeRTOS initialization failed!");

        while (true) {
            delay(1000);
        }
    }

    // =================================
    // CREATION DES TROIS TACHES
    // =================================

        // Cœur 1 : acquisition et traitement (la lecture DHT22 bloque
    // brièvement les interruptions) ; cœur 0 : Wi-Fi et MQTT, comme la
    // pile réseau de l'ESP32. Évite le chien de garde d'interruptions.
    BaseType_t taskAcqStatus = xTaskCreatePinnedToCore(
        taskAcq,
        "TaskAcq",
        4096,
        NULL,
        3,
        NULL,
        1
    );

    BaseType_t taskTraitStatus = xTaskCreatePinnedToCore(
        taskTrait,
        "TaskTrait",
        6144,       // J3 : +2 Ko pour l'inference
        NULL,
        2,
        NULL,
        1
    );

    BaseType_t taskComStatus = xTaskCreatePinnedToCore(
        taskCom,
        "TaskCom",
        6144,
        NULL,
        1,
        NULL,
        0
    );

    if (
        taskAcqStatus != pdPASS ||
        taskTraitStatus != pdPASS ||
        taskComStatus != pdPASS
    ) {

        Serial.println("ERROR: Task creation failed!");

        while (true) {
            delay(1000);
        }
    }

    Serial.println("All three FreeRTOS tasks created successfully!");

    // Demarrage timer
    xTimerStart(samplingTimer, 0);

    // Premiere acquisition immediate
    xSemaphoreGive(samplingSemaphore);

    Serial.println("FreeRTOS initialized!");

    Serial.println("Three tasks created!");

    Serial.println("System started successfully!");
}

// =====================================================
// 15. LOOP
// =====================================================

void loop() {

    vTaskDelay(pdMS_TO_TICKS(1000));
}
