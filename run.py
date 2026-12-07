"""Start the EDGE Swing-Wick Screener:  python run.py   then open http://127.0.0.1:8000"""
import os
import webbrowser
import threading
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

if __name__ == "__main__":
    import uvicorn
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    url = f"http://{host}:{port}"
    print(f"\n  EDGE Swing-Wick Screener  ->  {url}\n")
    if os.getenv("NO_BROWSER") != "1":
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("app.server:app", host=host, port=port, log_level="info")
