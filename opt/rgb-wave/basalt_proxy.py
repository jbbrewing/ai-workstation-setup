#!/usr/bin/env python3
import http.client
import http.server
import json
import threading
import time

LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = 8080
UPSTREAM_HOST = "127.0.0.1"
UPSTREAM_PORT = 8081

TRACKED_PATHS = (
    "/v1/chat/completions",
    "/v1/completions",
    "/v1/responses",
)
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}


class ProxyState:
    def __init__(self):
        self.lock = threading.Lock()
        self.next_req_id = 1
        self.next_event_id = 1
        self.active = {}
        self.batch_failed = False
        self.ema_tps = 25.0
        self.last_event = {"id": 0, "status": "none", "ts": 0.0}

    def start_request(self, max_tokens, is_stream):
        with self.lock:
            rid = self.next_req_id
            self.next_req_id += 1
            if not self.active:
                self.batch_failed = False
            self.active[rid] = {
                "started_at": time.monotonic(),
                "first_token_at": None,
                "max_tokens": max_tokens,
                "is_stream": is_stream,
                "tokens": 0,
            }
            return rid

    def add_tokens(self, rid, count=1):
        with self.lock:
            req = self.active.get(rid)
            if req is not None:
                if req["first_token_at"] is None:
                    req["first_token_at"] = time.monotonic()
                req["tokens"] += count

    def set_tokens(self, rid, total_tokens):
        with self.lock:
            req = self.active.get(rid)
            if req is not None and total_tokens > req["tokens"]:
                req["tokens"] = total_tokens

    def update_tps(self, tps):
        if tps and tps > 0.5:
            with self.lock:
                self.ema_tps = 0.7 * self.ema_tps + 0.3 * float(tps)

    def finish_request(self, rid, ok):
        with self.lock:
            self.active.pop(rid, None)
            if not ok:
                self.batch_failed = True
            if not self.active:
                status = "error" if self.batch_failed else "success"
                self.last_event = {
                    "id": self.next_event_id,
                    "status": status,
                    "ts": time.time(),
                }
                self.next_event_id += 1
                self.batch_failed = False

    def snapshot(self):
        now = time.monotonic()
        with self.lock:
            reqs = []
            for r in self.active.values():
                reqs.append({
                    "tokens": r["tokens"],
                    "max_tokens": r["max_tokens"],
                    "is_stream": r["is_stream"],
                    "has_first_token": r["first_token_at"] is not None,
                    "elapsed_sec": round(now - r["started_at"], 3),
                })
            return {
                "active_requests": len(reqs),
                "requests": reqs,
                "ema_tps": round(self.ema_tps, 2),
                "last_event": dict(self.last_event),
            }


STATE = ProxyState()


class BasaltProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _read_request_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            while True:
                line = self.rfile.readline().strip()
                if not line:
                    break
                size = int(line.split(b";", 1)[0], 16)
                if size == 0:
                    self.rfile.readline()
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline()
            return b"".join(chunks)
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length > 0 else b""

    def _handle_all(self):
        path_only = self.path.split("?", 1)[0]
        if self.command == "GET" and path_only == "/_rgb_state":
            payload = json.dumps(STATE.snapshot()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        body = self._read_request_body()
        is_tracked = self.command == "POST" and any(path_only.startswith(p) for p in TRACKED_PATHS)
        rid = None

        if is_tracked:
            max_tokens = None
            is_stream = False
            try:
                req_json = json.loads(body.decode("utf-8", errors="ignore"))
                mt = req_json.get("max_tokens") or req_json.get("max_completion_tokens")
                if isinstance(mt, int) and mt > 0:
                    max_tokens = mt
                is_stream = bool(req_json.get("stream", False))
            except Exception:
                pass
            rid = STATE.start_request(max_tokens, is_stream)

        fwd_headers = {}
        for k, v in self.headers.items():
            if k.lower() not in HOP_BY_HOP:
                fwd_headers[k] = v
        if body or self.command in ("POST", "PUT", "PATCH"):
            fwd_headers["Content-Length"] = str(len(body))

        conn = None
        ok = False
        try:
            conn = http.client.HTTPConnection(UPSTREAM_HOST, UPSTREAM_PORT, timeout=600)
            conn.request(self.command, self.path, body=body if body else None, headers=fwd_headers)
            resp = conn.getresponse()

            ctype = (resp.getheader("Content-Type") or "").lower()
            is_sse = "text/event-stream" in ctype
            ok = 200 <= resp.status < 300

            if is_sse:
                self.send_response(resp.status, resp.reason)
                for k, v in resp.getheaders():
                    if k.lower() not in HOP_BY_HOP:
                        self.send_header(k, v)
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()

                while True:
                    line = resp.readline()
                    if not line:
                        break
                    self.wfile.write(f"{len(line):x}\r\n".encode("ascii") + line + b"\r\n")
                    self.wfile.flush()

                    if rid is not None and line.startswith(b"data:"):
                        raw = line[5:].strip()
                        if raw and raw != b"[DONE]":
                            try:
                                chunk = json.loads(raw.decode("utf-8", errors="ignore"))
                                usage = chunk.get("usage")
                                if isinstance(usage, dict) and isinstance(usage.get("completion_tokens"), int):
                                    STATE.set_tokens(rid, usage["completion_tokens"])
                                else:
                                    choices = chunk.get("choices") or []
                                    if choices:
                                        delta = choices[0].get("delta") or {}
                                        if (
                                            delta.get("content")
                                            or delta.get("reasoning_content")
                                            or choices[0].get("text")
                                        ):
                                            STATE.add_tokens(rid, 1)
                                timings = chunk.get("timings")
                                if isinstance(timings, dict):
                                    STATE.update_tps(timings.get("predicted_per_second"))
                            except Exception:
                                pass

                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            else:
                resp_body = resp.read()
                if rid is not None and ok:
                    try:
                        parsed = json.loads(resp_body.decode("utf-8", errors="ignore"))
                        timings = parsed.get("timings")
                        if isinstance(timings, dict):
                            STATE.update_tps(timings.get("predicted_per_second"))
                    except Exception:
                        pass

                self.send_response(resp.status, resp.reason)
                for k, v in resp.getheaders():
                    if k.lower() not in HOP_BY_HOP:
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                self.wfile.write(resp_body)
                self.wfile.flush()
        except Exception as e:
            ok = False
            err_body = json.dumps({"error": f"Basalt upstream error: {e}"}).encode("utf-8")
            try:
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(err_body)))
                self.end_headers()
                self.wfile.write(err_body)
                self.wfile.flush()
            except Exception:
                pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            if rid is not None:
                STATE.finish_request(rid, ok)

    do_GET = _handle_all
    do_POST = _handle_all
    do_PUT = _handle_all
    do_DELETE = _handle_all
    do_PATCH = _handle_all
    do_OPTIONS = _handle_all
    do_HEAD = _handle_all


class ReusableThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    srv = ReusableThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), BasaltProxyHandler)
    print(f"Basalt telemetry proxy listening on {LISTEN_HOST}:{LISTEN_PORT} -> {UPSTREAM_HOST}:{UPSTREAM_PORT}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
