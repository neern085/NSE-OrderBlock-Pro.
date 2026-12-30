import json, os, secrets, threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from scanner import Scanner

UI = Path(__file__).parent / 'ui' / 'index.html'
_port = None

def start(folder):
    global _port
    if _port: return _port
    scanner = Scanner(); key = secrets.token_urlsafe(24); saved = os.path.join(folder, 'token.txt')

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def send(self, code, body, kind='application/json'):
            self.send_response(code); self.send_header('Content-Type', kind); self.end_headers(); self.wfile.write(body.encode())
        def ok_host(self): return self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}'
        def do_GET(self):
            if not self.ok_host(): return self.send(403, '{}')
            if self.path == '/': return self.send(200, UI.read_text('utf-8').replace('__KEY__', key), 'text/html; charset=utf-8')
            self.send(200, json.dumps(scanner.state))
        def do_POST(self):
            if not self.ok_host() or self.headers.get('X-Key') != key: return self.send(403, '{}')
            b = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            token = b.get('token', '').strip()
            if token:
                with open(saved, 'w') as f: f.write(token)
            elif os.path.exists(saved):
                with open(saved) as f: token = f.read()
            scanner.start(token, b['mode'], max(1, float(b.get('risk') or 1000)))
            self.send(200, '{}')

    server = ThreadingHTTPServer(('127.0.0.1', 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _port = server.server_port
    return _port
