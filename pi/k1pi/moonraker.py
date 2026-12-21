"""A small Moonraker HTTP client for the Pi services.

Every method raises MoonrakerError on any network, HTTP or JSON failure. The
message holds only the path and the HTTP status (or the exception class),
never the URL's host part, the query or the API key.
"""
import json
import uuid
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from . import net


class MoonrakerError(Exception):
    pass


class Moonraker:
    def __init__(self, base_url: str, api_key: str = "", timeout: float = 5.0,
                 opener: net.Opener = net.default_opener):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self._opener = opener

    def __repr__(self) -> str:
        return f"Moonraker({self.base_url!r})"

    # --- requests ---------------------------------------------------------
    def _request(self, method: str, path: str, query: str = "",
                 body: Optional[bytes] = None, content_type: str = "") -> bytes:
        url = self.base_url + path + ("?" + query if query else "")
        headers = {"Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type
        if self.api_key:
            headers["X-Api-Key"] = self.api_key
        if method == "POST" and body is None:
            body = b""
        try:
            req = urllib.request.Request(url, data=body, headers=headers,
                                         method=method)
            return self._opener(req, self.timeout)
        except urllib.error.HTTPError as e:
            raise MoonrakerError(f"{path}: HTTP {e.code}") from None
        except Exception as e:  # OSError, ValueError (bad URL), ...
            raise MoonrakerError(f"{path}: {type(e).__name__}") from None

    @staticmethod
    def _result(path: str, data: bytes):
        try:
            reply = json.loads(data)
        except ValueError:
            raise MoonrakerError(f"{path}: reply is not JSON") from None
        if not isinstance(reply, dict) or "result" not in reply:
            raise MoonrakerError(f"{path}: reply has no result")
        return reply["result"]

    # --- API --------------------------------------------------------------
    def query(self, objects: dict) -> dict:
        """result.status of GET /printer/objects/query?obj=f1,f2&obj2."""
        parts = []
        for name, attrs in objects.items():
            item = urllib.parse.quote(name, safe="")
            if attrs:
                item += "=" + ",".join(urllib.parse.quote(a, safe="")
                                       for a in attrs)
            parts.append(item)
        path = "/printer/objects/query"
        result = self._result(path, self._request("GET", path, "&".join(parts)))
        status = result.get("status") if isinstance(result, dict) else None
        if not isinstance(status, dict):
            raise MoonrakerError(f"{path}: reply has no status")
        return status

    def get(self, path: str, params: Optional[dict] = None):
        query = urllib.parse.urlencode(params) if params else ""
        return self._result(path, self._request("GET", path, query))

    def get_raw(self, path: str) -> bytes:
        return self._request("GET", path)

    def post(self, path: str, params: Optional[dict] = None):
        """POST with the parameters as a JSON body (Moonraker accepts both
        the query string and a JSON body)."""
        if params:
            body = json.dumps(params).encode()
            data = self._request("POST", path, body=body,
                                 content_type="application/json")
        else:
            data = self._request("POST", path)
        return self._result(path, data)

    def upload(self, filename: str, data: bytes, root: str = "config",
               path: str = ""):
        """POST /server/files/upload (multipart/form-data): `data` as
        <root>/<path>/<filename>. Returns the reply's result (older
        Moonrakers reply without the "result" wrapper)."""
        boundary = "k1pi-" + uuid.uuid4().hex
        while boundary.encode() in data:
            boundary = "k1pi-" + uuid.uuid4().hex
        parts = []
        for name, value in (("root", root), ("path", path)):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; '
                         f'name="{name}"\r\n\r\n{value}\r\n'.encode())
        # the file goes last: Moonraker reads the form fields before it
        safe = filename.replace('"', "_").replace("\r", "_").replace("\n", "_")
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; '
                     f'name="file"; filename="{safe}"\r\n'
                     f'Content-Type: application/octet-stream\r\n\r\n'.encode()
                     + data + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        api = "/server/files/upload"
        reply = self._request("POST", api, body=b"".join(parts),
                              content_type="multipart/form-data; boundary="
                              + boundary)
        try:
            doc = json.loads(reply)
        except ValueError:
            raise MoonrakerError(f"{api}: reply is not JSON") from None
        if isinstance(doc, dict) and "result" in doc:
            return doc["result"]
        return doc
