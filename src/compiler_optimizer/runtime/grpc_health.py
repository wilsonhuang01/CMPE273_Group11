"""The standard ``grpc.health.v1.Health/Check`` method, for load balancer health checks.

Application Load Balancers check gRPC targets by calling this method and expecting
status code 0. It answers SERVING only while the service's cached readiness reports every
dependency up. It is the one method the bearer-token interceptor lets through
unauthenticated (``PUBLIC_METHODS``), and it reveals nothing beyond that one bit.

The two messages are tiny, so they are encoded by hand instead of pulling in
grpcio-health-checking: ``HealthCheckRequest {string service = 1}`` and
``HealthCheckResponse {ServingStatus status = 1}``.
"""

import grpc

SERVICE = "grpc.health.v1.Health"
CHECK = f"/{SERVICE}/Check"
PUBLIC_METHODS = frozenset({CHECK})
SERVING, NOT_SERVING = 1, 2
MAX_REQUEST_BYTES = 1024


def encode_status(status):
    return bytes((0x08, status))


def decode_status(data):
    if len(data) != 2 or data[0] != 0x08:
        raise ValueError("not a HealthCheckResponse")
    return data[1]


def health_handler(ready):
    """Generic handler serving Check; ``ready()`` returns the cached readiness bit."""

    def check(request, context):
        if len(request) > MAX_REQUEST_BYTES:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "health request too large")
        try:
            serving = bool(ready())
        except Exception:  # noqa: BLE001 - an unknown state is not serving
            serving = False
        return encode_status(SERVING if serving else NOT_SERVING)

    return grpc.method_handlers_generic_handler(
        SERVICE,
        {
            "Check": grpc.unary_unary_rpc_method_handler(
                check,
                request_deserializer=lambda data: data,
                response_serializer=lambda data: data,
            )
        },
    )


def check_health(channel, timeout=3):
    """Client side, used by deploy and acceptance checks: True when SERVING."""
    call = channel.unary_unary(
        CHECK, request_serializer=lambda data: data, response_deserializer=lambda data: data
    )
    return decode_status(call(b"", timeout=timeout)) == SERVING
