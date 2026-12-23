#ifndef BENCH_H
#define BENCH_H

/* Benchmark mode, ESP32 B side.
 *
 * The gateway sends one test record (ATR). bench_echo_record() checks its CRC and
 * payload, and the same bytes are sent back. A bad record gets no answer, so the
 * gateway counts it as missing. Only the way the bytes travel differs:
 *
 *   TCP     4-byte length + ATR           (bench_net.c)
 *   UDP     one ATR per datagram          (bench_net.c)
 *   Modbus  ATR written to and read from registers  (bench_net.c)
 *   MQTT    one ATR per message           (bench_mqtt.c)
 */

#define BENCH_MAX_RECORD 138            /* 8 header + 128 payload + 2 CRC */

/* FreeRTOS tasks, they never return */
void bench_tcp_task(void *arg);
void bench_udp_task(void *arg);
void bench_modbus_task(void *arg);

void bench_mqtt_start(void);

#endif
