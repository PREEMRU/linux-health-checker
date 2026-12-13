import http.client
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
    except OSError, http.client.HTTPException, UnicodeError:
        return None
    finally:
        connection.close()
