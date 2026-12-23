/* Benchmark over TCP, UDP and Modbus TCP. See bench.h. */
#include <arpa/inet.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

#include "bench.h"
#include "bench_echo.h"
#include "config.h"

/* ---- helpers ---------------------------------------------------------- */

static uint16_t get16(const uint8_t *p)
{
    return (uint16_t)((p[0] << 8) | p[1]);
}

static void put16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)v;
}

/* Opens a socket that waits on the given port. type is SOCK_STREAM (TCP) or SOCK_DGRAM (UDP). */
static int open_port(int type, uint16_t port)
{
    struct sockaddr_in addr = {0};
    int yes = 1;
    int s = socket(AF_INET, type, 0);

    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons(port);
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
    if (bind(s, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        printf("BENCH cannot open port %u\n", (unsigned)port);
    }
    if (type == SOCK_STREAM) {
        listen(s, 1);
    }
    return s;
}

/* Waits until the gateway connects. */
static int wait_for_gateway(int listener)
{
    struct timeval timeout = {.tv_sec = 10};    /* give up on a gateway that went silent */
    int yes = 1;
    int c;

    while ((c = accept(listener, NULL, NULL)) < 0) {
        sleep(1);
    }
    setsockopt(c, IPPROTO_TCP, TCP_NODELAY, &yes, sizeof(yes));     /* send small messages at once */
    setsockopt(c, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    return c;
}

/* TCP is a stream: one recv may return only part of a message. This reads exactly len bytes. */
static bool read_exact(int s, uint8_t *buf, size_t len)
{
    while (len > 0) {
        int n = (int)recv(s, buf, len, 0);

        if (n <= 0) {
            return false;                       /* closed, or silent for too long */
        }
        buf += n;
        len -= (size_t)n;
    }
    return true;
}

/* ---- TCP: 4-byte length, then the record ------------------------------ */

static bool tcp_answer_one(int c)
{
    uint8_t in[BENCH_MAX_RECORD];
    uint8_t out[4 + BENCH_MAX_RECORD] = {0};
    size_t len;

    if (!read_exact(c, in, 4)) {
        return false;
    }
    len = get16(in + 2);
    if (get16(in) != 0 || len > sizeof(in) || !read_exact(c, in, len)) {
        return false;
    }
    len = bench_echo_record(in, len, out + 4, BENCH_MAX_RECORD);
    if (len == 0) {
        return true;                            /* bad record: no answer */
    }
    put16(out + 2, (uint16_t)len);
    return send(c, out, 4 + len, 0) == (int)(4 + len);
}

void bench_tcp_task(void *arg)
{
    int listener = open_port(SOCK_STREAM, BENCH_TCP_PORT);

    (void)arg;
    for (;;) {
        int c = wait_for_gateway(listener);

        while (tcp_answer_one(c)) {
        }
        close(c);
    }
}

/* ---- UDP: one record per datagram ------------------------------------- */

void bench_udp_task(void *arg)
{
    int s = open_port(SOCK_DGRAM, BENCH_UDP_PORT);

    (void)arg;
    for (;;) {
        uint8_t in[BENCH_MAX_RECORD + 1];       /* +1: a longer datagram is noticed and refused */
        uint8_t out[BENCH_MAX_RECORD];
        struct sockaddr_in from;
        socklen_t from_len = sizeof(from);
        int n = (int)recvfrom(s, in, sizeof(in), 0, (struct sockaddr *)&from, &from_len);
        size_t len;

        if (n < 0) {
            sleep(1);
            continue;
        }
        len = bench_echo_record(in, (size_t)n, out, sizeof(out));
        if (len > 0) {
            sendto(s, out, len, 0, (struct sockaddr *)&from, from_len);
        }
    }
}

/* ---- Modbus TCP: ESP32 B is the server, the gateway is the client ----- */
/*
 * Register map (16-bit registers):
 *     0        request_id     written by the gateway, a new number for each request
 *     1        length         of the record, in bytes
 *     2..70    record
 *   100        done_id        = request_id once THAT request has been processed
 *   101        length
 *   102..170   record (the echo)
 *
 * A successful write only means the registers were stored. The gateway then reads
 * from 100 until done_id equals its request_id, so it never takes an old answer.
 */
#define MB_REQUEST_ADDR   0
#define MB_RESPONSE_ADDR  100
#define MB_REGS           (2 + BENCH_MAX_RECORD / 2)

#define MB_READ           0x03          /* Read Holding Registers   */
#define MB_WRITE          0x10          /* Write Multiple Registers */

static uint8_t s_request[2 * MB_REGS];
static uint8_t s_response[2 * MB_REGS];

static void modbus_process_request(void)
{
    size_t len = get16(s_request + 2);

    if (len > BENCH_MAX_RECORD) {
        return;
    }
    len = bench_echo_record(s_request + 4, len, s_response + 4, BENCH_MAX_RECORD);
    if (len == 0) {
        return;                                 /* bad record: done_id does not change */
    }
    put16(s_response + 2, (uint16_t)len);
    memcpy(s_response, s_request, 2);           /* done_id = request_id, last of all */
}

/* Message: transaction id (2), protocol 0 (2), length (2), unit (1), function (1), data */
static bool modbus_answer_one(int c)
{
    uint8_t in[7 + 6 + 2 * MB_REGS];
    uint8_t out[7 + 2 + 2 * MB_REGS];
    uint8_t *pdu = in + 7;                      /* function code and data */
    uint8_t *reply = out + 7;
    size_t len, reply_len;
    uint16_t addr, count;

    if (!read_exact(c, in, 7)) {
        return false;
    }
    len = get16(in + 4);                        /* counts the unit byte and the pdu */
    if (len < 6 || len > sizeof(in) - 6 || !read_exact(c, pdu, len - 1)) {
        return false;
    }
    addr = get16(pdu + 1);
    count = get16(pdu + 3);

    if (pdu[0] == MB_WRITE && addr == MB_REQUEST_ADDR && count <= MB_REGS && len == 7u + 2u * count) {
        memcpy(s_request, pdu + 6, 2u * count);
        modbus_process_request();
        memcpy(reply, pdu, 5);                  /* repeats function, address and count */
        reply_len = 5;
    } else if (pdu[0] == MB_READ && addr == MB_RESPONSE_ADDR && count >= 1 && count <= MB_REGS) {
        reply[0] = MB_READ;
        reply[1] = (uint8_t)(2 * count);
        memcpy(reply + 2, s_response, 2u * count);
        reply_len = 2u + 2u * count;
    } else {
        reply[0] = pdu[0] | 0x80;               /* Modbus exception: */
        reply[1] = 2;                           /* illegal data address */
        reply_len = 2;
    }
    memcpy(out, in, 7);
    put16(out + 4, (uint16_t)(1 + reply_len));
    return send(c, out, 7 + reply_len, 0) == (int)(7 + reply_len);
}

void bench_modbus_task(void *arg)
{
    int listener = open_port(SOCK_STREAM, BENCH_MODBUS_PORT);

    (void)arg;
    for (;;) {
        int c = wait_for_gateway(listener);

        while (modbus_answer_one(c)) {
        }
        close(c);
    }
}
