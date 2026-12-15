"""Run the real ASGI app on a temporary loopback listener."""

import http.client
import json
import socket
import threading
import time

import uvicorn


class Response:
    def __init__(self, response):
        self.status_code = response.status
        self.text = response.read().decode("utf8")

    def json(self):
        return json.loads(self.text)


class TestClient:
    def __init__(self, app):
        self.server = uvicorn.Server(
            uvicorn.Config(
                app, log_level="error", access_log=False, log_config=None, timeout_keep_alive=1
            )
        )

    def __enter__(self):
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.address = self.socket.getsockname()
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [self.socket]}, daemon=True
        )
        self.thread.start()
        until = time.monotonic() + 8
        while not self.server.started:
            if time.monotonic() > until or not self.thread.is_alive():
                self.__exit__()
                raise RuntimeError("ASGI startup failed")
            time.sleep(0.01)
        return self

    def __exit__(self, *args):
        self.server.should_exit = True
        self.thread.join(timeout=4)
        self.socket.close()
        assert not self.thread.is_alive()

    def _request(self, method, path, headers, body):
        c = http.client.HTTPConnection(*self.address, timeout=4)
        try:
            c.request(
                method,
                path,
                json.dumps(body).encode() if body is not None else None,
                {"Content-Type": "application/json", **(headers or {})},
            )
            return Response(c.getresponse())
        finally:
            c.close()

    def get(self, path, headers=None):
        return self._request("GET", path, headers, None)

    def post(self, path, json=None, headers=None):
        return self._request("POST", path, headers, json)
