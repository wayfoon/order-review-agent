"""Local verification for the Agent Chat UI acceptance checklist.

No LangSmith key, no cloud Studio, no internet needed. It only talks to the
local LangGraph server at http://127.0.0.1:2024.

Usage (from the backend project root, with .venv active):
    python verify_local.py                       # list all threads
    python verify_local.py <thread_id>           # show one thread's full state
    python verify_local.py --latest              # show the newest thread's state

Acceptance item #4 (local cross-check, no cloud Studio / key):
  In the browser, click a conversation in the left sidebar and copy the
  threadId from the address bar (?threadId=...). Then run:
      python verify_local.py <thread_id>
  Or open state-viewer.html (optionally ?threadId=...) for a visual view.
  If the messages match what you see in the chat, the thread and its full
  state are proven to live on the local server. No key required.

Acceptance item #5 (cloud Studio, optional):
  Open the Studio link from the server banner. Requires LangSmith login/key
  for tracing runs only; skipping it does NOT fail the checklist.

Acceptance item #6 (restart persistence):
  Run `python verify_local.py` before and after restarting langgraph dev.
  Same thread IDs with the same messages = persistence works (.langgraph_api).
"""

import json
import sys
import urllib.error
import urllib.request

API = "http://127.0.0.1:2024"


def _request(method: str, path: str, body: dict | None = None):
    url = API + path
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"HTTP {exc.code} on {path}: {detail[:400]}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(
            f"Cannot reach {API}. Is langgraph dev running? ({exc.reason})"
        ) from exc


def _text(content) -> str:
    """Flatten message content (str or list of blocks) into one short line."""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(str(block.get("text", "")))
            else:
                parts.append(str(block))
        text = " ".join(parts)
    else:
        text = str(content)
    text = " ".join(text.split())
    return text if len(text) <= 90 else text[:87] + "..."


def list_threads() -> list[dict]:
    return _request("POST", "/threads/search", {"limit": 100}) or []


def get_state(thread_id: str) -> dict:
    return _request("GET", f"/threads/{thread_id}/state") or {}


def show_one(thread_id: str) -> None:
    state = get_state(thread_id)
    values = state.get("values", {}) or {}
    messages = values.get("messages", []) or []
    print(f"Thread: {thread_id}")
    print(f"Messages: {len(messages)}")
    print("-" * 72)
    for i, msg in enumerate(messages, 1):
        role = msg.get("type", "?")
        print(f"[{i:02d}] {role:8} {_text(msg.get('content'))}")
    print("-" * 72)
    if not messages:
        print("WARNING: no messages in state. Did you pick the right thread?")
    else:
        print("RESULT: full state retrieved from LOCAL server. No LangSmith key needed.")


def main() -> None:
    # Keep non-ASCII output readable on legacy Windows consoles.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    if len(sys.argv) > 1:
        arg = sys.argv[1]
        if arg == "--latest":
            threads = list_threads()
            if not threads:
                raise SystemExit("No threads found. Send a message in the UI first.")
            latest = max(threads, key=lambda t: t.get("created_at", ""))
            show_one(latest["thread_id"])
            return
        show_one(arg)
        return

    health = _request("GET", "/ok")
    if not health or not health.get("ok"):
        raise SystemExit("Server health check failed.")
    threads = list_threads()
    print(f"Local server {API} - {len(threads)} thread(s)\n")
    for t in threads:
        msgs = (t.get("values", {}) or {}).get("messages", []) or []
        title = _text(msgs[0].get("content")) if msgs else "(no messages)"
        print(f"{t['thread_id']}  msgs={len(msgs):<3}  {title}")
    print("\nTo verify one thread's full state:")
    print("  python verify_local.py <thread_id>")
    print("  python verify_local.py --latest")


if __name__ == "__main__":
    main()
