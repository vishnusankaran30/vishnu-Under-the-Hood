"""Vercel entry point. vercel.json rewrites every request to /api/index?__p=<original path>;
the middleware below puts the original path back, so Flask routes /, /admin, /api/content ... normally."""
import os
import sys
from urllib.parse import parse_qsl, urlencode

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import app as flask_app  # noqa: E402


def restore_path(wsgi):
    def mw(environ, start_response):
        if environ.get("PATH_INFO", "").startswith("/api/index"):
            q = parse_qsl(environ.get("QUERY_STRING", ""), keep_blank_values=True)
            orig = next((v for k, v in q if k == "__p"), "")
            rest = [(k, v) for k, v in q if k != "__p"]
            path = "/" + orig.lstrip("/")
            environ["PATH_INFO"] = path
            environ["REQUEST_URI"] = path + ("?" + urlencode(rest) if rest else "")
            environ["QUERY_STRING"] = urlencode(rest)
        return wsgi(environ, start_response)
    return mw


flask_app.wsgi_app = restore_path(flask_app.wsgi_app)
app = flask_app  # Vercel looks for `app`
