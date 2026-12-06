
#include <Arduino.h>
#include <WiFi.h>
#include <PubSubClient.h>
#include <DHT.h>
#include <ArduinoJson.h>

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

            // Classification
            if (soil <= threshold) {

                strcpy(result.mode, "critique");

            } else if (soil <= threshold + MARGIN) {

                strcpy(result.mode, "proche_seuil");

            } else {

                strcpy(result.mode, "normal");
            }

            // Decision avec hysteresis
            if (soil <= threshold) {

                valveState = true;

            } else if (soil > threshold + HYSTERESIS) {

                valveState = false;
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

            char jsonBuffer[512];

            serializeJson(doc, jsonBuffer);

            Serial.println("\n========== MQTT MESSAGE ==========");

            Serial.println(jsonBuffer);

            // Publication capteurs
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
// 14. INITIALISATION
// =====================================================

void setup() {

    Serial.begin(115200);

    pinMode(VALVE_PIN, OUTPUT);

    digitalWrite(VALVE_PIN, LOW);

    analogReadResolution(12);

    dht.begin();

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

    BaseType_t taskAcqStatus = xTaskCreate(
        taskAcq,
        "TaskAcq",
        4096,
        NULL,
        3,
        NULL
    );

    BaseType_t taskTraitStatus = xTaskCreate(
        taskTrait,
        "TaskTrait",
        4096,
        NULL,
        2,
        NULL
    );

    BaseType_t taskComStatus = xTaskCreate(
        taskCom,
        "TaskCom",
        6144,
        NULL,
        1,
        NULL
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
