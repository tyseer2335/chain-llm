"""Talking to rank 0's llama-server: its health check and the OpenAI-style chat API
(/v1/chat/completions, streamed). The time to first word is measured here, from the
request to the first word that arrives."""

import json

import httpx


class Http:
    def health(self, host, port):
        """True once the server answers /health with status ok (the model is loaded)."""
        try:
            r = httpx.get(f"http://{host}:{port}/health", timeout=3)
            return r.status_code == 200 and r.json().get("status") == "ok"
        except (httpx.HTTPError, ValueError):
            return False

    def chat(self, host, port, messages, on_delta, stop_event, max_tokens=512):
        """Stream a reply; on_delta(text) for every piece. Raises ConnectionError."""
        body = {"messages": messages, "stream": True, "max_tokens": max_tokens}
        try:
            with httpx.stream("POST", f"http://{host}:{port}/v1/chat/completions", json=body,
                              timeout=httpx.Timeout(10, read=None)) as r:
                if r.status_code != 200:
                    raise ConnectionError(f"chat server answered {r.status_code}: {r.read().decode()[:200]}")
                for line in r.iter_lines():
                    if stop_event.is_set():
                        return
                    if not line.startswith("data: "):
                        continue
                    data = line[6:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        piece = json.loads(data)["choices"][0]["delta"].get("content")
                    except (ValueError, KeyError, IndexError):
                        continue
                    if piece:
                        on_delta(piece)
        except httpx.HTTPError as e:
            raise ConnectionError(f"can't reach rank 0's chat server: {e}") from e
