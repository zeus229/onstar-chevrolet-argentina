"""Private, bounded one-request engine transport (stdlib; no HA imports).

Run only by client.py in an isolated interpreter. Never log request/response data.
The OS timer covers DNS, connect, TLS, headers and every body read, including
HTTP error bodies. It remains armed if the owner crashes. There are no retries.
The inherited VIN flock descriptor stays open until process exit: never LOCK_UN
or close it early, since the owner may already be dead before this request sends.
"""
import base64
import json
import signal
import sys
import time
import urllib.error
import urllib.request


def main():
    deadline, limit = float(sys.argv[1]), int(sys.argv[2])
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return 1
    # SIGALRM's default action terminates even a trickling read or DNS resolution.
    # Unsupported platforms fail closed before reading credentials or networking.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.setitimer(signal.ITIMER_REAL, remaining)
    request = json.load(sys.stdin)
    data = request["data"]
    if data is not None:
        data = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, hdrs, newurl):
            return None

    opener = urllib.request.build_opener(NoRedirect())
    req = urllib.request.Request(request["url"], data=data,
                                 headers=request["headers"], method=request["method"])
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return 1
    try:
        response = opener.open(req, timeout=remaining)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        length = response.headers.get("Content-Length")
        if length is not None and (int(length) < 0 or int(length) > limit):
            return 1
        body = response.read(limit + 1)
        if len(body) > limit:
            return 1
        result = [response.code, body.decode("utf-8", errors="replace")]
    if time.monotonic() >= deadline:
        return 1
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(1)
