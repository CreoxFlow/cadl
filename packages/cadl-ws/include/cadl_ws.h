/* CADL Official Package: cadl-ws
 * RFC 6455 WebSocket handshake (Sec-WebSocket-Accept) and frame codec.
 */
#ifndef CADL_WS_H
#define CADL_WS_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* RFC 6455 Sec-WebSocket-Accept = Base64(SHA1(key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11")) */
const char *cadl_ws_accept_key(const char *client_key);

/* Frame codec (opcode: 1=TEXT, 2=BINARY, 8=CLOSE, 9=PING, 10=PONG) */
int32_t     cadl_ws_encode_frame(int32_t opcode, const char *payload, int32_t masked, uint32_t mask_key);
int32_t     cadl_ws_encoded_len(void);
int32_t     cadl_ws_decode_last_frame(void);
int32_t     cadl_ws_decoded_opcode(void);
int32_t     cadl_ws_decoded_masked(void);
const char *cadl_ws_decoded_payload(void);

#ifdef __cplusplus
}
#endif

#ifndef CADL_WS_NO_IMPL
#include "../src/cadl_ws_core.c"
#endif

#endif /* CADL_WS_H */
