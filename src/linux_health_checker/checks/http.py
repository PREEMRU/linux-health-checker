import http.client
import socket
import ssl
import time
from contextlib import ExitStack
from urllib.parse import urlsplit


def check_http(url, timeout):
    target = urlsplit(url)
    connection_type = (
        http.client.HTTPSConnection
        if target.scheme == "https"
        else http.client.HTTPConnection
    )
    connection = connection_type(target.hostname, target.port, timeout=timeout)
    try:
        connection.request("GET", target.path or "/")
        with connection.getresponse() as response:
            return response.status
    except (OSError, http.client.HTTPException, UnicodeError):
        return None
    finally:
        connection.close()


def is_http_up(code):
    return code is not None and 200 <= code < 400


def connect_resolved(addresses, timeout):
    deadline = time.monotonic() + timeout
    last_error = OSError("no TCP addresses")
    for family, kind, protocol, _, address in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("TCP connection timed out") from last_error
        try:
            connection = socket.socket(family, kind, protocol)
        except OSError as exc:
            last_error = exc
            continue
        try:
            connection.settimeout(remaining)
            connection.connect(address)
        except OSError as exc:
            connection.close()
            last_error = exc
        else:
            return connection
    raise last_error


def diagnose_http(url, timeout):
    target = urlsplit(url)
    secure = target.scheme == "https"
    port = target.port or (443 if secure else 80)
    steps = []
    phase = "DNS"

    def record(status, detail):
        steps.append({"stage": phase, "status": status, "detail": detail})

    code = None
    try:
        with ExitStack() as resources:
            addresses = socket.getaddrinfo(target.hostname, port, type=socket.SOCK_STREAM)
            ips = dict.fromkeys(address[0] for _, _, _, _, address in addresses)
            record("OK", ", ".join(ips))

            phase = "TCP"
            transport = resources.enter_context(connect_resolved(addresses, timeout))
            peer = transport.getpeername()
            record("OK", f"{peer[0]} (port {peer[1]})")

            phase = "TLS"
            transport.settimeout(timeout)
            if secure:
                context = ssl.create_default_context()
                transport = resources.enter_context(
                    context.wrap_socket(transport, server_hostname=target.hostname)
                )
                record("OK", transport.version())
                connection = http.client.HTTPSConnection(
                    target.hostname, port, timeout=timeout, context=context
                )
            else:
                record("SKIP", "plain HTTP")
                connection = http.client.HTTPConnection(target.hostname, port, timeout=timeout)

            phase = "HTTP"
            resources.callback(connection.close)
            connection.sock = transport
            connection.request("GET", target.path or "/")
            with connection.getresponse() as response:
                code = response.status
            record("OK" if is_http_up(code) else "FAIL", f"HTTP {code}")
    except (OSError, http.client.HTTPException, UnicodeError) as exc:
        record("FAIL", str(exc) or type(exc).__name__)

    return {"status": "UP" if is_http_up(code) else "DOWN", "code": code, "steps": steps}
