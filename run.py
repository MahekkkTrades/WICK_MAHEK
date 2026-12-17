"""Start the EDGE Swing-Wick Screener:  python run.py   then open http://127.0.0.1:8000"""
import json
import os
import socket
import subprocess
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")


def port_busy(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1" if host in ("0.0.0.0", "") else host, port)) == 0


def is_screener(url: str) -> bool:
    try:
        with urllib.request.urlopen(url + "/healthz", timeout=3) as r:
            if json.loads(r.read().decode("utf-8")).get("app") == "edge-screener":
                return True
    except Exception:
        pass
    try:                                   # an older screener (no login yet)
        with urllib.request.urlopen(url + "/api/config", timeout=3) as r:
            return "universe" in json.loads(r.read().decode("utf-8"))
    except Exception:
        return False


def pids_on_port(port: int) -> list[int]:
    """Windows: process ids listening on the port (netstat -ano)."""
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return []
    pids = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] == "TCP" and parts[1].endswith(f":{port}") and parts[3] == "LISTENING":
            pids.add(int(parts[4]))
    pids.discard(0)
    return sorted(pids)


def wait_free(host: str, port: int, secs: float = 10) -> bool:
    import time
    end = time.time() + secs
    while time.time() < end:
        if not port_busy(host, port):
            return True
        time.sleep(0.3)
    return False


if __name__ == "__main__":
    import uvicorn
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    url = f"http://{'127.0.0.1' if host == '0.0.0.0' else host}:{port}"

    # Only one screener can use the port. Starting a second one used to fail with
    # "[Errno 10048] ... only one usage of each socket address" followed by a confusing
    # Databento "can't register atexit after shutdown" error.
    if port_busy(host, port):
        ours = is_screener(url)
        print("\n  " + ("An EDGE screener is ALREADY RUNNING" if ours else "Another program is using")
              + f" on {url}" + (" (probably in another window)." if ours else "."))
        pids = pids_on_port(port) if os.name == "nt" else []
        if ours and pids and sys.stdin.isatty():
            try:
                ans = input("  Stop the old one and start this (new) version? [Y/n] ").strip().lower()
            except EOFError:            # no keyboard (started by a script): leave the running one alone
                ans = "n"
            if ans in ("", "y", "yes"):
                for pid in pids:
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
                if wait_free(host, port):
                    print("  Old screener stopped.\n")
                else:
                    sys.exit("  Could not stop it - close the other screener window, then run this again.")
            else:
                print(f"  Keeping the running one. Open {url} in your browser.")
                if os.getenv("NO_BROWSER") != "1":
                    webbrowser.open(url)
                sys.exit(0)
        else:
            sys.exit(f"  Close the other screener window (or set PORT=8001 in .env), then run this again.")

    print(f"\n  EDGE Swing-Wick Screener  ->  {url}\n")
    if os.getenv("NO_BROWSER") != "1":
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("app.server:app", host=host, port=port, log_level="info")
