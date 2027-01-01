/* CADL Official Package: cadl-http
 * HTTP/1.1 request/response parser & builder, :param route matcher, and query parser.
 */
#ifndef CADL_HTTP_H
#define CADL_HTTP_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void        cadl_http_reset(void);
const char *cadl_http_build_request(const char *method, const char *path, const char *host,
                                    const char *content_type, const char *body);
const char *cadl_http_build_response(int32_t status_code, const char *status_text,
                                     const char *content_type, const char *body);

/* Parse raw HTTP/1.1 request */
int32_t     cadl_http_parse_request(const char *raw_http);
const char *cadl_http_req_method(void);
const char *cadl_http_req_path(void);
const char *cadl_http_req_body(void);
const char *cadl_http_req_header(const char *name);
const char *cadl_http_req_query(const char *key);

/* Route matching with :param extraction (e.g. "/api/users/:id/score") */
int32_t     cadl_http_route_match(const char *pattern, const char *path);
const char *cadl_http_route_param(const char *name);

#ifdef __cplusplus
}
#endif

#ifndef CADL_HTTP_NO_IMPL
#include "../src/cadl_http_core.c"
#endif

#endif /* CADL_HTTP_H */
