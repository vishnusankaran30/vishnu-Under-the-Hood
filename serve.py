"""Production-style server that also works on Windows:  python serve.py"""
import os
from waitress import serve
from app import app

if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    print(f"Serving on http://0.0.0.0:{port}")
    serve(app, host="0.0.0.0", port=port, threads=8)
