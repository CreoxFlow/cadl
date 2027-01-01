/* CADL v16C Official Package: cadl-net implementation (ISO C99 / MSVC-clean) */
#ifndef CADL_NET_CORE_IMPL_DONE
#define CADL_NET_CORE_IMPL_DONE

#include <stdint.h>
#include <string.h>

#define CADL_NET_MAX_HOSTS   16
#define CADL_NET_MAX_QUEUE   256
#define CADL_RB_MAX_SESSIONS 16
#define CADL_RB_MAX_FRAMES   1024

typedef struct {
    int32_t from_host;
    int32_t channel;
    int32_t reliable;
    int32_t seq;
    int32_t frame;
    int32_t payload;
} CadlNetPacket;

typedef struct {
    int in_use;
    int32_t port;
    int32_t max_peers;
    int32_t peer_host;
    int32_t next_seq;
    int32_t q_head;
    int32_t q_tail;
    int32_t q_count;
    CadlNetPacket queue[CADL_NET_MAX_QUEUE];
} CadlNetHost;

typedef struct {
    int in_use;
    int32_t max_window;
    int32_t last_confirmed_frame;
    int32_t last_confirmed_input;
    int32_t needs_rollback;
    int32_t target_frame;
    int32_t rollback_count;
    int32_t local_inputs[CADL_RB_MAX_FRAMES];
    int32_t remote_predicted[CADL_RB_MAX_FRAMES];
    int32_t remote_confirmed[CADL_RB_MAX_FRAMES];
    uint8_t remote_has_confirmed[CADL_RB_MAX_FRAMES];
    uint8_t remote_has_predicted[CADL_RB_MAX_FRAMES];
} CadlRollbackSession;

static CadlNetHost g_cadl_hosts[CADL_NET_MAX_HOSTS];
static CadlRollbackSession g_cadl_rbs[CADL_RB_MAX_SESSIONS];

int32_t cadl_net_host_create(int32_t port, int32_t max_peers) {
    for (int32_t i = 1; i < CADL_NET_MAX_HOSTS; i++) {
        if (!g_cadl_hosts[i].in_use) {
            memset(&g_cadl_hosts[i], 0, sizeof(CadlNetHost));
            g_cadl_hosts[i].in_use = 1;
            g_cadl_hosts[i].port = port;
            g_cadl_hosts[i].max_peers = max_peers;
            return i;
        }
    }
    return -1;
}

void cadl_net_host_destroy(int32_t hid) {
    if (hid > 0 && hid < CADL_NET_MAX_HOSTS) g_cadl_hosts[hid].in_use = 0;
}

int32_t cadl_net_connect_loopback(int32_t host_a, int32_t host_b) {
    if (host_a <= 0 || host_a >= CADL_NET_MAX_HOSTS || !g_cadl_hosts[host_a].in_use) return -1;
    if (host_b <= 0 || host_b >= CADL_NET_MAX_HOSTS || !g_cadl_hosts[host_b].in_use) return -1;
    g_cadl_hosts[host_a].peer_host = host_b;
    g_cadl_hosts[host_b].peer_host = host_a;
    return 1;
}

int32_t cadl_net_send(int32_t host_id, int32_t peer_id, int32_t channel, int32_t reliable,
                      int32_t frame, int32_t payload) {
    (void)peer_id;
    if (host_id <= 0 || host_id >= CADL_NET_MAX_HOSTS || !g_cadl_hosts[host_id].in_use) return -1;
    CadlNetHost *src = &g_cadl_hosts[host_id];
    int32_t dst_id = src->peer_host;
    if (dst_id <= 0 || dst_id >= CADL_NET_MAX_HOSTS || !g_cadl_hosts[dst_id].in_use) return -1;
    CadlNetHost *dst = &g_cadl_hosts[dst_id];
    if (dst->q_count >= CADL_NET_MAX_QUEUE) return -1;

    CadlNetPacket *pkt = &dst->queue[dst->q_tail];
    pkt->from_host = host_id;
    pkt->channel = channel;
    pkt->reliable = reliable;
    pkt->seq = ++src->next_seq;
    pkt->frame = frame;
    pkt->payload = payload;
    dst->q_tail = (dst->q_tail + 1) % CADL_NET_MAX_QUEUE;
    dst->q_count++;
    return pkt->seq;
}

int32_t cadl_net_poll(int32_t host_id) {
    if (host_id <= 0 || host_id >= CADL_NET_MAX_HOSTS || !g_cadl_hosts[host_id].in_use) return 0;
    return g_cadl_hosts[host_id].q_count;
}

int32_t cadl_net_recv_frame(int32_t host_id) {
    if (host_id <= 0 || host_id >= CADL_NET_MAX_HOSTS || g_cadl_hosts[host_id].q_count == 0) return -1;
    return g_cadl_hosts[host_id].queue[g_cadl_hosts[host_id].q_head].frame;
}
int32_t cadl_net_recv_payload(int32_t host_id) {
    if (host_id <= 0 || host_id >= CADL_NET_MAX_HOSTS || g_cadl_hosts[host_id].q_count == 0) return 0;
    return g_cadl_hosts[host_id].queue[g_cadl_hosts[host_id].q_head].payload;
}
int32_t cadl_net_recv_reliable(int32_t host_id) {
    if (host_id <= 0 || host_id >= CADL_NET_MAX_HOSTS || g_cadl_hosts[host_id].q_count == 0) return 0;
    return g_cadl_hosts[host_id].queue[g_cadl_hosts[host_id].q_head].reliable;
}
int32_t cadl_net_recv_seq(int32_t host_id) {
    if (host_id <= 0 || host_id >= CADL_NET_MAX_HOSTS || g_cadl_hosts[host_id].q_count == 0) return 0;
    return g_cadl_hosts[host_id].queue[g_cadl_hosts[host_id].q_head].seq;
}
void cadl_net_recv_pop(int32_t host_id) {
    if (host_id <= 0 || host_id >= CADL_NET_MAX_HOSTS || g_cadl_hosts[host_id].q_count == 0) return;
    CadlNetHost *h = &g_cadl_hosts[host_id];
    h->q_head = (h->q_head + 1) % CADL_NET_MAX_QUEUE;
    h->q_count--;
}

/* --- GGPO Rollback Implementation --- */
int32_t cadl_rb_create(int32_t max_window) {
    for (int32_t i = 1; i < CADL_RB_MAX_SESSIONS; i++) {
        if (!g_cadl_rbs[i].in_use) {
            memset(&g_cadl_rbs[i], 0, sizeof(CadlRollbackSession));
            g_cadl_rbs[i].in_use = 1;
            g_cadl_rbs[i].max_window = (max_window > 0) ? max_window : 16;
            g_cadl_rbs[i].last_confirmed_frame = -1;
            g_cadl_rbs[i].target_frame = -1;
            return i;
        }
    }
    return -1;
}

void cadl_rb_destroy(int32_t rb_id) {
    if (rb_id > 0 && rb_id < CADL_RB_MAX_SESSIONS) g_cadl_rbs[rb_id].in_use = 0;
}

void cadl_rb_push_local(int32_t rb_id, int32_t frame, int32_t input_bits) {
    if (rb_id <= 0 || rb_id >= CADL_RB_MAX_SESSIONS || frame < 0 || frame >= CADL_RB_MAX_FRAMES) return;
    g_cadl_rbs[rb_id].local_inputs[frame] = input_bits;
}

int32_t cadl_rb_predict_remote(int32_t rb_id, int32_t frame) {
    if (rb_id <= 0 || rb_id >= CADL_RB_MAX_SESSIONS || frame < 0 || frame >= CADL_RB_MAX_FRAMES) return 0;
    CadlRollbackSession *rb = &g_cadl_rbs[rb_id];
    if (rb->remote_has_confirmed[frame]) {
        rb->remote_predicted[frame] = rb->remote_confirmed[frame];
        rb->remote_has_predicted[frame] = 1;
        return rb->remote_confirmed[frame];
    }
    int32_t pred = rb->last_confirmed_input;
    rb->remote_predicted[frame] = pred;
    rb->remote_has_predicted[frame] = 1;
    return pred;
}

int32_t cadl_rb_receive_remote(int32_t rb_id, int32_t frame, int32_t input_bits) {
    if (rb_id <= 0 || rb_id >= CADL_RB_MAX_SESSIONS || frame < 0 || frame >= CADL_RB_MAX_FRAMES) return 0;
    CadlRollbackSession *rb = &g_cadl_rbs[rb_id];
    rb->remote_confirmed[frame] = input_bits;
    rb->remote_has_confirmed[frame] = 1;
    if (frame > rb->last_confirmed_frame) {
        rb->last_confirmed_frame = frame;
        rb->last_confirmed_input = input_bits;
    }
    if (rb->remote_has_predicted[frame] && rb->remote_predicted[frame] != input_bits) {
        if (!rb->needs_rollback || frame < rb->target_frame) {
            rb->target_frame = frame;
        }
        rb->needs_rollback = 1;
        rb->rollback_count++;
        return 1; /* Misprediction detected! */
    }
    return 0;
}

int32_t cadl_rb_needs_rollback(int32_t rb_id) {
    if (rb_id <= 0 || rb_id >= CADL_RB_MAX_SESSIONS) return 0;
    return g_cadl_rbs[rb_id].needs_rollback;
}
int32_t cadl_rb_target_frame(int32_t rb_id) {
    if (rb_id <= 0 || rb_id >= CADL_RB_MAX_SESSIONS) return -1;
    return g_cadl_rbs[rb_id].target_frame;
}
int32_t cadl_rb_rollback_count(int32_t rb_id) {
    if (rb_id <= 0 || rb_id >= CADL_RB_MAX_SESSIONS) return 0;
    return g_cadl_rbs[rb_id].rollback_count;
}
void cadl_rb_clear_rollback(int32_t rb_id) {
    if (rb_id <= 0 || rb_id >= CADL_RB_MAX_SESSIONS) return;
    g_cadl_rbs[rb_id].needs_rollback = 0;
    g_cadl_rbs[rb_id].target_frame = -1;
}
int32_t cadl_rb_get_local(int32_t rb_id, int32_t frame) {
    if (rb_id <= 0 || rb_id >= CADL_RB_MAX_SESSIONS || frame < 0 || frame >= CADL_RB_MAX_FRAMES) return 0;
    return g_cadl_rbs[rb_id].local_inputs[frame];
}
int32_t cadl_rb_get_remote(int32_t rb_id, int32_t frame) {
    if (rb_id <= 0 || rb_id >= CADL_RB_MAX_SESSIONS || frame < 0 || frame >= CADL_RB_MAX_FRAMES) return 0;
    CadlRollbackSession *rb = &g_cadl_rbs[rb_id];
    if (rb->remote_has_confirmed[frame]) return rb->remote_confirmed[frame];
    return rb->last_confirmed_input;
}

#endif /* CADL_NET_CORE_IMPL_DONE */
