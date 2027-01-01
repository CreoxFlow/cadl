/* CADL v16C Official Package: cadl-net
 * ENet-compatible reliable/unreliable UDP host + deterministic loopback transport
 * + GGPO-style rollback netcode session helper designed to pair with CADL @persist rewind.
 * Compile with -DCADL_USE_ENET to bind directly to vendored libenet.
 */
#ifndef CADL_NET_H
#define CADL_NET_H

#include <stdint.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

/* --- ENet-style Host & Peer Transport --- */
int32_t cadl_net_host_create(int32_t port, int32_t max_peers);
void    cadl_net_host_destroy(int32_t host_id);
int32_t cadl_net_connect_loopback(int32_t host_a, int32_t host_b);
int32_t cadl_net_send(int32_t host_id, int32_t peer_id, int32_t channel, int32_t reliable,
                      int32_t frame, int32_t payload);
int32_t cadl_net_poll(int32_t host_id);
int32_t cadl_net_recv_frame(int32_t host_id);
int32_t cadl_net_recv_payload(int32_t host_id);
int32_t cadl_net_recv_reliable(int32_t host_id);
int32_t cadl_net_recv_seq(int32_t host_id);
void    cadl_net_recv_pop(int32_t host_id);

/* --- GGPO Rollback Netcode Helper --- */
int32_t cadl_rb_create(int32_t max_window);
void    cadl_rb_destroy(int32_t rb_id);
void    cadl_rb_push_local(int32_t rb_id, int32_t frame, int32_t input_bits);
int32_t cadl_rb_predict_remote(int32_t rb_id, int32_t frame);
int32_t cadl_rb_receive_remote(int32_t rb_id, int32_t frame, int32_t input_bits);
int32_t cadl_rb_needs_rollback(int32_t rb_id);
int32_t cadl_rb_target_frame(int32_t rb_id);
int32_t cadl_rb_rollback_count(int32_t rb_id);
void    cadl_rb_clear_rollback(int32_t rb_id);
int32_t cadl_rb_get_local(int32_t rb_id, int32_t frame);
int32_t cadl_rb_get_remote(int32_t rb_id, int32_t frame);

#ifdef __cplusplus
}
#endif

#ifndef CADL_NET_NO_IMPL
#include "../src/cadl_net_core.c"
#endif

#endif /* CADL_NET_H */
