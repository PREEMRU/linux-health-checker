import http.client
import json
import socket
import ssl
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

PHASES = ("DNS", "TCP", "TLS", "HTTP")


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


def probe_http(url, timeout, emit):
    target = urlsplit(url)
    secure = target.scheme == "https"
    port = target.port or (443 if secure else 80)
    phase = "DNS"

    def record(status, detail, *, timed_out=False):
        step = {"stage": phase, "status": status, "detail": detail}
        if timed_out:
            step["timed_out"] = True
        emit(step)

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
        record("FAIL", str(exc) or type(exc).__name__, timed_out=isinstance(exc, TimeoutError))

    return code


def read_probe_records(output):
    # A terminated probe may leave an incomplete final line.
    return [json.loads(line) for line in output.split(b"\n")[:-1]]


def probe_failure(steps, stage, detail, *, timed_out=False):
    failed = {"stage": stage, "status": "FAIL", "detail": detail}
    if timed_out:
        failed["timed_out"] = True
    return {"status": "DOWN", "code": None, "steps": [*steps, failed]}


def diagnose_http(url, timeout, *, report_deadline=None):
    limit = timeout if report_deadline is None else min(timeout, report_deadline - time.monotonic())
    if limit <= 0:
        return probe_failure([], "PROBE", "Report HTTP time budget exhausted before starting", timed_out=True)

    # A socket timeout cannot interrupt the system resolver or limit a response
    # that arrives slowly in pieces. The subprocess bounds the whole probe.
    try:
        process = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve()), url, str(limit)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=limit,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        steps = [record for record in read_probe_records(exc.output or b"") if "stage" in record]
        stage = PHASES[min(len(steps), len(PHASES) - 1)]
        detail = (
            "Report HTTP time budget exhausted"
            if limit < timeout else f"HTTP check timed out after {timeout:g}s"
        )
        return probe_failure(steps, stage, detail, timed_out=True)
    except OSError as exc:
        return probe_failure([], "PROBE", str(exc) or type(exc).__name__)

    records = read_probe_records(process.stdout)
    if process.returncode or not records or "code" not in records[-1]:
        steps = [record for record in records if "stage" in record]
        return probe_failure(steps, "PROBE", f"HTTP probe exited without a result (code {process.returncode})")

    *steps, result = records
    code = result["code"]
    return {"status": "UP" if is_http_up(code) else "DOWN", "code": code, "steps": steps}


if __name__ == "__main__":
    def emit_record(record):
        print(json.dumps(record), flush=True)

    url, timeout = sys.argv[1:]
    emit_record({"code": probe_http(url, float(timeout), emit_record)})
