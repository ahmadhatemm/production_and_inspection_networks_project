/* ESP32 B on a PC: the real station.c and link.c, without the board.
 *
 *   make -f test.mk sim
 *   ./sim_b 127.0.0.1 5000        (the gateway's address and port)
 */
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "../main/link.h"
#include "../main/station.h"

uint32_t now_ms(void)
{
    struct timespec t;

    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint32_t)((uint64_t)t.tv_sec * 1000u + (uint64_t)t.tv_nsec / 1000000u);
}

bool net_ready(void)
{
    return true;
}

void net_say(const char *fmt, ...)
{
    va_list args;

    va_start(args, fmt);
    printf("NET ");
    vprintf(fmt, args);
    printf("\n");
    va_end(args);
    fflush(stdout);
}

static void log_cb(const char *tag, const char *text, size_t len, void *ctx)
{
    (void)ctx;
    fprintf(stderr, "[%10lu ms] %-3s %.*s\n", (unsigned long)now_ms(), tag, (int)len, text);
}

int main(int argc, char **argv)
{
    static station_t station;

    signal(SIGPIPE, SIG_IGN);           /* sending to a closed connection must not end the program */
    station_init(&station, NULL, log_cb, NULL);
    link_init(&station, argc > 1 ? argv[1] : "127.0.0.1", (uint16_t)(argc > 2 ? atoi(argv[2]) : 5000));
    for (;;) {
        link_step(&station);
    }
}
