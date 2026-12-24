#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <string.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

#include "link.h"

static const char *s_ip;                        /* the gateway */
static uint16_t    s_port;
static int         s_sock = -1;                 /* -1 = not connected */
static bool        s_broken;                    /* a send failed */
static uint8_t     s_rx[4 + STATION_MAX_BODY];  /* received bytes that are not a whole message yet */
static size_t      s_rx_len;

/* The station sends a message: length first, then the JSON text. */
static void link_tx(const uint8_t *body, size_t len, void *ctx)
{
    uint8_t buf[4 + STATION_MSG_MAX] = {0, 0, (uint8_t)(len >> 8), (uint8_t)len};

    (void)ctx;
    memcpy(buf + 4, body, len);
    if (send(s_sock, buf, 4 + len, 0) != (int)(4 + len)) {
        s_broken = true;                        /* link_step closes the connection */
    }
}

/* Returns a connected socket, or -1. Gives up after LINK_CONNECT_TIMEOUT_MS. */
static int connect_to_gateway(void)
{
    struct sockaddr_in addr = {.sin_family = AF_INET, .sin_port = htons(s_port)};
    struct timeval connect_timeout = {.tv_sec = LINK_CONNECT_TIMEOUT_MS / 1000};
    struct timeval recv_timeout = {.tv_usec = LINK_POLL_MS * 1000};
    struct timeval send_timeout = {.tv_sec = 1};
    int yes = 1, error = 0;
    socklen_t error_len = sizeof(error);
    fd_set writable;
    int s = socket(AF_INET, SOCK_STREAM, 0);

    inet_pton(AF_INET, s_ip, &addr.sin_addr);

    /* connect() alone could wait for minutes, so start it without waiting and give it a time limit */
    fcntl(s, F_SETFL, O_NONBLOCK);
    connect(s, (struct sockaddr *)&addr, sizeof(addr));
    FD_ZERO(&writable);
    FD_SET(s, &writable);
    if (select(s + 1, NULL, &writable, NULL, &connect_timeout) <= 0) {
        error = ETIMEDOUT;
    } else {
        getsockopt(s, SOL_SOCKET, SO_ERROR, &error, &error_len);
    }
    if (error != 0) {
        net_say("cannot connect to %s:%u (%s), retrying", s_ip, (unsigned)s_port,
                error == ETIMEDOUT ? "no answer" : strerror(error));
        close(s);
        return -1;
    }
    fcntl(s, F_SETFL, 0);                                                   /* normal, waiting mode again */
    setsockopt(s, IPPROTO_TCP, TCP_NODELAY, &yes, sizeof(yes));             /* send small messages at once */
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &recv_timeout, sizeof(recv_timeout));
    setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &send_timeout, sizeof(send_timeout));
    return s;
}

/* Passes every whole message in s_rx to the station. False if the connection must be closed. */
static bool handle_received(station_t *st)
{
    while (s_rx_len >= 4) {
        size_t len = ((size_t)s_rx[0] << 24) | ((size_t)s_rx[1] << 16) | ((size_t)s_rx[2] << 8) | s_rx[3];

        if (len > STATION_MAX_BODY) {
            net_say("bad message length %u: closing the connection", (unsigned)len);
            return false;
        }
        if (s_rx_len < 4 + len) {
            return true;                        /* the rest has not arrived yet */
        }
        station_on_message(st, s_rx + 4, len, now_ms());
        s_rx_len -= 4 + len;
        memmove(s_rx, s_rx + 4 + len, s_rx_len);
    }
    return true;
}

void link_init(station_t *st, const char *ip, uint16_t port)
{
    s_ip = ip;
    s_port = port;
    st->tx = link_tx;
}

void link_step(station_t *st)
{
    bool ok = true;
    int n;

    if (s_sock < 0) {
        if (net_ready()) {
            s_sock = connect_to_gateway();
        }
        if (s_sock < 0) {
            usleep(LINK_RECONNECT_MS * 1000);
            return;
        }
        s_broken = false;
        s_rx_len = 0;
        station_on_connect(st, now_ms());
    }

    n = (int)recv(s_sock, s_rx + s_rx_len, sizeof(s_rx) - s_rx_len, 0);     /* waits at most LINK_POLL_MS */
    if (n > 0) {
        s_rx_len += (size_t)n;
        ok = handle_received(st);
    } else if (n == 0 || (errno != EAGAIN && errno != EWOULDBLOCK)) {
        ok = false;                             /* the gateway closed the connection, or an error */
    }
    station_tick(st, now_ms());

    if (!ok || s_broken || st->drop_request || !net_ready()) {
        close(s_sock);
        s_sock = -1;
        station_on_disconnect(st);
    }
}
