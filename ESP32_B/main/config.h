#ifndef CONFIG_H
#define CONFIG_H

/* Every tunable number of ESP32 B, in one place.
 * Values marked "contract" come from Interface Contract v1. If the team changes
 * the contract, change them here.
 * Wi-Fi name, passwords and the gateway's address are set in secrets.h. */

/* ---- Network ------------------------------------------------------------- */
/* Your real values go in secrets.h, which git ignores, so they never reach GitHub.
 * Copy secrets.example.h to secrets.h and edit it. */
#if __has_include("build_overrides.h")
#include "build_overrides.h"
#endif
#if __has_include("secrets.h")
#include "secrets.h"
#endif
#ifndef WIFI_SSID
#define WIFI_SSID        "CHANGE_ME"
#endif
#ifndef WIFI_PASSWORD
#define WIFI_PASSWORD    "CHANGE_ME"
#endif
#ifndef GATEWAY_IP
#define GATEWAY_IP       "192.168.1.10"
#endif
#ifndef MQTT_PASSWORD
#define MQTT_PASSWORD    "CHANGE_ME"
#endif
#define GATEWAY_PORT     5000            /* contract: gateway listens on TCP port 5000    */

/* ---- Benchmark mode (Milestone 2) --------------------------------------- */
#define BENCH_TCP_PORT    6001
#define BENCH_UDP_PORT    6002
#define BENCH_MODBUS_PORT 502           /* the standard Modbus TCP port                    */
#define MQTT_USER         "esp32b"
#define BENCH_TOPIC_REQ   "mct431/bench/req"     /* gateway -> ESP32 B */
#define BENCH_TOPIC_RESP  "mct431/bench/resp"    /* ESP32 B -> gateway */

/* ---- Identity (contract: HELLO) ----------------------------------------- */
#define DEVICE_NAME      "esp32_b"
#ifndef FW_VERSION
#define FW_VERSION       "1.0.0"
#endif

/* ---- Bonuses (Encryption, Cloud Relay, Deep Sleep, Wireless OTA) -------- */
#ifndef BONUS_ENCRYPT_ENABLE
#define BONUS_ENCRYPT_ENABLE     1      /* Bonus 3: AES-256-GCM on TCP :5000 & Relay       */
#endif
#ifndef BONUS_AES_KEY_HEX
#define BONUS_AES_KEY_HEX        "4d43543433315f424f4e55535f4145533235365f47434d5f4b45595f32303236"
#endif

#ifndef BONUS_RELAY_ENABLE
#define BONUS_RELAY_ENABLE       1      /* Bonus 2: Cross-network MQTTS TLS cloud relay    */
#endif
#ifndef BONUS_RELAY_FORCE
#define BONUS_RELAY_FORCE        0      /* 1 = force Cloud Relay even when LAN is up       */
#endif
#ifndef RELAY_BROKER_URI
#define RELAY_BROKER_URI         "mqtts://broker.hivemq.com:8883"
#endif
#ifndef RELAY_CHANNEL
#define RELAY_CHANNEL            "mct431-yousef-demo"
#endif
#ifndef RELAY_FALLBACK_TRIES
#define RELAY_FALLBACK_TRIES     2      /* switch to Cloud Relay after N failed LAN tries  */
#endif

#ifndef BONUS_SLEEP_ENABLE
#define BONUS_SLEEP_ENABLE       1      /* Bonus 1: Auto Deep Sleep on fault/drop/idle     */
#endif
#ifndef SLEEP_NET_DROP_MS
#define SLEEP_NET_DROP_MS        40000  /* enter Deep Sleep after 40s offline              */
#endif
#ifndef SLEEP_IDLE_MS
#define SLEEP_IDLE_MS            90000  /* enter Deep Sleep after 90s idle (0 = disabled)  */
#endif
#ifndef SLEEP_WAKE_SECONDS
#define SLEEP_WAKE_SECONDS       10     /* Deep Sleep duration before timer wake-up        */
#endif

#ifndef BONUS_OTA_ENABLE
#define BONUS_OTA_ENABLE         1      /* Bonus 4: Wireless OTA firmware updates          */
#endif

/* ---- Reliability (contract) --------------------------------------------- */
#define STATION_ACK_TIMEOUT_MS   500    /* wait this long for the gateway's ACK            */
#define STATION_MAX_TRIES        4      /* first send + 3 retries, same bytes every time   */
#define STATION_HEARTBEAT_MS     1000   /* send a heartbeat this often                     */
#define STATION_LINK_TIMEOUT_MS  3000   /* nothing valid from the gateway for this long = link lost */
#define STATION_HISTORY          32     /* remembered job_id values and, separately, cmd_id values */

/* ---- Field limits (contract) -------------------------------------------- */
#define STATION_INSPECT_MIN_MS   10
#define STATION_INSPECT_MAX_MS   60000

/* ---- Framing (contract) ------------------------------------------------- */
#define STATION_MAX_BODY         1024   /* largest TCP message body in bytes               */

/* ---- Implementation limits (not in the contract) ------------------------ */
#define STATION_MSG_MAX          192    /* largest message this station builds              */
#define STATION_OUTBOX           4      /* messages waiting for an ACK at the same time     */

/* ---- Connection handling (not in the contract) -------------------------- */
#define LINK_RECONNECT_MS        1000   /* wait this long between connection attempts       */
#define LINK_CONNECT_TIMEOUT_MS  3000   /* give up one connection attempt after this long   */
#define LINK_POLL_MS             5      /* the main loop wakes at least this often          */

#endif
