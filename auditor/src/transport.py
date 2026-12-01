"""Shared HTTP transport for model diagnostics, with source-stage timings."""
from contextlib import contextmanager
import base64
import http.client
from io import BytesIO
import socket
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import getproxies, proxy_bypass


BODY_LIMIT = 4 * 1024 * 1024
STAGES = ("connect", "proxy_connect", "tls", "send_request", "wait_response_headers", "read_response_body")


class TransportTrace:
    def __init__(self, event, route):
        self.data = {"route": route, "failure_stage": None, "stages": {}}
        event["transport"] = self.data

    @contextmanager
    def stage(self, name):
        started = time.monotonic()
        try:
            yield
        except BaseException:
            self.data["failure_stage"] = name
            self.data["stages"][name] = {"status": "error", "ms": round((time.monotonic() - started) * 1000, 2)}
            raise
        else:
            self.data["stages"][name] = {"status": "completed", "ms": round((time.monotonic() - started) * 1000, 2)}

    def finish(self, skipped):
        for phase in STAGES:
            self.data["stages"].setdefault(phase, {"status": "not_applicable" if phase in skipped else "not_observed",
                                                   "ms": None})


class StagedOpener:
    def __init__(self, use_proxy=True, context=None):
        self.use_proxy = use_proxy
        self.context = context or ssl.create_default_context()

    def open(self, request, timeout, *, event=None):
        event = {} if event is None else event
        target = urlsplit(request.full_url)
        use_tls = target.scheme == "https"
        proxy_url = getproxies().get(target.scheme) if self.use_proxy and not proxy_bypass(target.hostname) else None
        proxy = urlsplit(proxy_url if "://" in proxy_url else "http://" + proxy_url) if proxy_url else None
        route = ("https_tunnel" if use_tls else "http_proxy") if proxy else "direct"
        trace = TransportTrace(event, route)
        host = target.hostname
        port = target.port or (443 if use_tls else 80)
        connection = http.client.HTTPConnection(host, port, timeout=timeout)
        response = None
        phases_used = set(("connect", "send_request", "wait_response_headers", "read_response_body"))
        if use_tls:
            phases_used.add("tls")
        if use_tls and proxy:
            phases_used.add("proxy_connect")
        https_proxy = proxy is not None and proxy.scheme != "http"
        try:
            headers = dict(request.header_items())
            tunnel_headers = {}
            if proxy and proxy.username is not None:
                credentials = unquote(proxy.username) + ":" + unquote(proxy.password or "")
                tunnel_headers["Proxy-Authorization"] = "Basic " + base64.b64encode(credentials.encode()).decode("ascii")
            if use_tls and proxy:
                connection.set_tunnel(host, port, tunnel_headers)
            with trace.stage("connect"):
                if https_proxy:
                    raise OSError("Unsupported configured proxy transport")
                address = (proxy.hostname, proxy.port or 80) if proxy else (host, port)
                connection.sock = socket.create_connection(address, timeout)
            if use_tls and proxy:
                with trace.stage("proxy_connect"):
                    connection._tunnel()
            if use_tls:
                with trace.stage("tls"):
                    connection.sock = self.context.wrap_socket(connection.sock, server_hostname=host)
            else:
                headers.update(tunnel_headers)
            headers.setdefault("Connection", "close")
            path = target.path or "/"
            if target.query:
                path += "?" + target.query
            if proxy and not use_tls:
                path = request.full_url
            with trace.stage("send_request"):
                connection.request(request.get_method(), path, body=request.data, headers=headers)
            with trace.stage("wait_response_headers"):
                response = connection.getresponse()
            event["http_status"] = response.status
            request_id = response.headers.get("x-request-id")
            if isinstance(request_id, str) and request_id.isascii() and all(
                    char.isalnum() or char in "-_." for char in request_id) and len(request_id) <= 128:
                event["request_id"] = request_id
            with trace.stage("read_response_body"):
                declared = response.length
                data = response.read(BODY_LIMIT + 1)
                if declared is not None and declared <= BODY_LIMIT and len(data) != declared:
                    raise http.client.IncompleteRead(b"", declared-len(data))
            body = BytesIO(data)
            body.status = response.status
            body.headers = response.headers
            if response.status >= 300:
                raise HTTPError(request.full_url, response.status, "Model gateway HTTP failure", response.headers, body)
            return body
        except http.client.HTTPException as exc:
            # HTTP failures such as a broken body have their phase recorded above.
            raise URLError(exc) from exc
        finally:
            trace.finish(set(STAGES) - phases_used)
            if response is not None:
                response.close()
            connection.close()
