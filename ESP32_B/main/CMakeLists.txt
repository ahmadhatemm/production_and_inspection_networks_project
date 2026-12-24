idf_component_register(SRCS "main.c" "bench_echo.c" "bench_net.c" "bench_mqtt.c"
                            "bonus_crypto.c" "bonus_ota.c" "bonus_relay.c" "bonus_sleep.c"
                            "link.c" "station.c"
                       INCLUDE_DIRS "."
                       PRIV_REQUIRES esp_wifi esp_netif esp_event nvs_flash lwip esp_timer
                                     esp_driver_gpio app_update esp_http_client mbedtls esp_system)
