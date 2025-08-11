# main.py
import threading, time, webview, os, sys
from pathlib import Path
import uvicorn

ROOT = Path(__file__).parent.resolve()
BACKEND_DIR = ROOT / "AudioTranscriberBackend"
sys.path.insert(0, str(BACKEND_DIR))

# 2) Import the FastAPI app object
from app import app as fastapi_app

def start_server():
    uvicorn.run(fastapi_app, host="127.0.0.1", port=8000, log_level="info")

if __name__ == "__main__":
    t = threading.Thread(target=start_server, daemon=True)
    t.start()
    time.sleep(1)
    webview.create_window("Audio Transcriber", "http://127.0.0.1:8000", width=1024, height=768)
    webview.start()
