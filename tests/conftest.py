"""A stand-in for Claude's servers, so the real Claude Code program can be exercised offline."""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # no windows appear during ordinary tests


def text(value):
    return {"type": "text", "text": value}


def act(*actions):
    return {"type": "tool_use", "name": "mcp__pc__act", "input": {"actions": list(actions)}}


class FakeClaude:
    def __init__(self):
        self.turns, self.requests = [], []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                if not any(t["name"] == "mcp__pc__act" for t in body.get("tools", [])):
                    turn = [text("ok")]  # Claude Code's own housekeeping
                else:
                    fake.requests.append(body)
                    turn = fake.turns.pop(0) if fake.turns else [text("(out of script)")]
                if isinstance(turn, int):
                    self.send_response(turn)
                    self.send_header("content-type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"type": "error", "error": {
                        "type": "authentication_error" if turn == 401 else "invalid_request_error", "message": "nope"}}).encode())
                    return
                stop, blocks = turn if isinstance(turn, tuple) else (None, turn)
                stop = stop or ("tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn")
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()

                def send(kind, **data):
                    self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())

                send("message_start", message={
                    "id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "content": [],
                    "stop_reason": None, "stop_sequence": None,
                    "usage": {"input_tokens": 100, "output_tokens": 1, "cache_read_input_tokens": 1000,
                              "cache_creation_input_tokens": 0}})
                for i, b in enumerate(blocks):
                    if b["type"] == "text":
                        send("content_block_start", index=i, content_block={"type": "text", "text": ""})
                        send("content_block_delta", index=i, delta={"type": "text_delta", "text": b["text"]})
                    else:
                        send("content_block_start", index=i, content_block={
                            **b, "input": {}, "id": f"toolu_{len(fake.requests)}_{i}"})
                        send("content_block_delta", index=i, delta={
                            "type": "input_json_delta", "partial_json": json.dumps(b["input"])})
                    send("content_block_stop", index=i)
                send("message_delta", delta={"stop_reason": stop, "stop_sequence": None}, usage={"output_tokens": 50})
                send("message_stop")

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.env = {"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{self.server.server_port}", "ANTHROPIC_API_KEY": "test",
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_MAX_RETRIES": "0"}

    def result(self, request: int) -> list:
        """What Claude was told about its last `act` call, as of the given request."""
        found = [b for m in self.requests[request]["messages"] if isinstance(m["content"], list)
                 for b in m["content"] if b["type"] == "tool_result"]
        return found[-1]["content"]


@pytest.fixture
def claude():
    fake = FakeClaude()
    yield fake
    fake.server.shutdown()


def pytest_addoption(parser):
    parser.addoption("--desktop", action="store_true", help="also run tests that use the real mouse and keyboard")


def pytest_ignore_collect(collection_path, config):
    if collection_path.name == "test_desktop.py" and not config.getoption("--desktop"):
        return True
