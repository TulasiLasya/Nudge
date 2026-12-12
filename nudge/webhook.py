"""Private reverse-proxy webhook ingress; verify header before reading an update."""
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from secrets import compare_digest
import json
import re

PATH="/nudge-telegram"
LIMIT=128*1024

def validate_secret(value):
    if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}",value):
        raise ValueError("Set TELEGRAM_WEBHOOK_SECRET to at least 32 random URL-safe characters.")
    return value

def listener(bot, secret, port=8080):
    secret=validate_secret(secret).encode("ascii")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(6)

        def finish_status(self,status):
            self.send_response(status)
            self.send_header("Content-Length","0")
            self.end_headers()

        def do_POST(self):
            if self.path!=PATH:
                return self.finish_status(404)
            header=self.headers.get("X-Telegram-Bot-Api-Secret-Token","")
            if not compare_digest(secret,header.encode("utf-8")):
                return self.finish_status(403)
            if self.headers.get_content_type()!="application/json":
                return self.finish_status(415)
            try:
                size=int(self.headers.get("Content-Length","0"))
                if not 0<size<=LIMIT:
                    return self.finish_status(413)
                update=json.loads(self.rfile.read(size))
                if not isinstance(update,dict):
                    return self.finish_status(400)
            except (ValueError,OSError,RecursionError):
                return self.finish_status(400)
            try:
                bot.state.receive([update],bot.authorized)
            except Exception:
                return self.finish_status(503)  # Allow Telegram to retry a failed commit.
            return self.finish_status(204)

    return HTTPServer(("127.0.0.1",port),Handler)

def run_webhook(bot,secret,port):
    server=listener(bot,secret,port)
    thread=Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        bot.run(polling=False)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
