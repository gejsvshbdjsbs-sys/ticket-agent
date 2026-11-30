from pathlib import Path
from tempfile import TemporaryDirectory

import pytest



import hashlib
import json
import sqlite3
import threading
import time
from contextlib import closing
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from werkzeug.serving import make_server


@pytest.fixture(autouse=True)
def isolate_local_model_config(monkeypatch):
    import ticket_agent
    # README users run tests from the same terminal that loaded .env. Never
    # inherit live provider credentials or account settings into unit fixtures.
    for name in ('TICKET_DEMO_PASSWORD','AGENT_PROVIDER','DEEPSEEK_API_KEY','DEEPSEEK_MODEL',
                 'OPENAI_API_KEY','OPENAI_MODEL'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ticket_agent, 'LOCAL_CONFIG_PATH',
                        Path(__file__).parent / '_no_local_agent_config.json', raising=False)


@pytest.fixture
def ticket_database():
    # Keep each test's database in the workspace. On Windows, pytest's
    # shared system-temp directory can have ACLs from a different account.
    root = Path(__file__).resolve().parents[1] / '.test-tmp'
    root.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix='tickets-', dir=root) as directory:
        yield Path(directory) / 'tickets.sqlite3'


@pytest.fixture
def api(ticket_database, request, account_password_hash):
    from ticket_app import create_app

    path = ticket_database
    if getattr(request, 'param', None) == 'claim-era':
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE users (id TEXT PRIMARY KEY, employee_id TEXT UNIQUE, role TEXT NOT NULL);
                INSERT INTO users VALUES ('it-li', NULL, 'it');
                CREATE TABLE tickets (
                    id INTEGER PRIMARY KEY, ticket_number TEXT NOT NULL UNIQUE,
                    employee_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
                    title TEXT NOT NULL CHECK(length(trim(title)) > 0),
                    description TEXT NOT NULL CHECK(length(trim(description)) > 0),
                    status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN', 'IN_PROGRESS')),
                    assignee_id TEXT REFERENCES users(id), UNIQUE(employee_id, idempotency_key)
                );
                INSERT INTO tickets VALUES
                    (42, 'TKT-LEGACY', 'E001', 'legacy-key', '旧工单', '保留原描述', 'IN_PROGRESS', 'it-li');
            """)
    if getattr(request, 'param', None) == 'legacy':
        # Reproduce the original on-disk schema, including its OPEN-only CHECK.
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE tickets (
                id INTEGER PRIMARY KEY,
                ticket_number TEXT NOT NULL UNIQUE,
                employee_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                title TEXT NOT NULL CHECK(length(trim(title)) > 0),
                description TEXT NOT NULL CHECK(length(trim(description)) > 0),
                status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status = 'OPEN'),
                UNIQUE(employee_id, idempotency_key)
            )""")
            db.execute("INSERT INTO tickets VALUES (42, 'TKT-LEGACY', 'E001', 'legacy-key', "
                       "'旧工单', '保留原描述', 'OPEN')")
    app = create_app(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany('INSERT INTO users(id, employee_id, role, username, password_hash) VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET username = excluded.username, password_hash = excluded.password_hash', [
            ('alice', 'E001', 'EMPLOYEE', 'alice', account_password_hash), ('bob', 'E002', 'EMPLOYEE', 'bob', account_password_hash),
            ('viewer', None, 'VIEWER', 'viewer', account_password_hash), ('broken', None, 'EMPLOYEE', 'broken', account_password_hash),
            ('it-li', None, 'IT', 'xiaoli', account_password_hash), ('it-wang', None, 'IT', 'xiaowang', account_password_hash),
        ])
        db.executemany('INSERT INTO sessions(token_hash, user_id, expires_at) VALUES (?, ?, ?)', [
            (hashlib.sha256(token.encode()).hexdigest(), user, expiry)
            for token, user, expiry in [('expired-token', 'alice', time.time() - 1)]
        ])
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()

    class API:
        _tokens = {}
        _login_lock = threading.Lock()

        def request(self, method, path, token=None, body=None, headers=None):
            request_headers = dict(headers or {})
            if token is not None:
                request_headers['Authorization'] = f'Bearer {token}'
            data = None
            if body is not None:
                data = json.dumps(body).encode()
                request_headers['Content-Type'] = 'application/json'
            req = Request(f'http://127.0.0.1:{server.server_port}{path}',
                          data=data, headers=request_headers, method=method)
            try:
                response = urlopen(req, timeout=15)
            except HTTPError as error:
                response = error
            with response:
                result = (json.load(response) if response.headers.get_content_type() == 'application/json'
                          else response.read().decode())
                return response.status, result

        def login(self, username, password='TestPass!2026'):
            return self.request('POST', '/api/auth/login', body={'username': username, 'password': password})

        def auth_headers(self, token):
            aliases = {'alice-token': 'alice', 'bob-token': 'bob', 'viewer-token': 'viewer',
                       'broken-token': 'broken', 'li-token': 'xiaoli', 'wang-token': 'xiaowang'}
            if token in aliases:
                with self._login_lock:
                    if token not in self._tokens:
                        status, logged_in = self.login(aliases[token])
                        assert status == 200, logged_in
                        self._tokens[token] = logged_in['token']
                    token = self._tokens[token]
            return {'Authorization': f'Bearer {token}'}

        def pending(self, token='li-token', extra_headers=None):
            return self.get(token=token, extra_headers=extra_headers,
                            path='/api/it/tickets/pending')

        def close(self, number, token='li-token', extra_headers=None):
            headers = {}
            if token is not None:
                headers.update(self.auth_headers(token))
            headers.update(extra_headers or {})
            req = Request(f'http://127.0.0.1:{server.server_port}/api/tickets/{number}/close',
                          data=b'', headers=headers, method='POST')
            try:
                response = urlopen(req, timeout=15)
            except HTTPError as error:
                response = error
            with response:
                result = (json.load(response) if response.headers.get_content_type() == 'application/json'
                          else response.read().decode())
                return response.status, result

        def claim(self, number, token='li-token', body=None, extra_headers=None):
            headers = {'Content-Type': 'application/json'}
            if token is not None:
                headers.update(self.auth_headers(token))
            headers.update(extra_headers or {})
            req = Request(
                f'http://127.0.0.1:{server.server_port}/api/tickets/{number}/claim',
                data=json.dumps(body or {}).encode(), headers=headers, method='POST',
            )
            try:
                response = urlopen(req, timeout=15)
            except HTTPError as error:
                response = error
            with response:
                result = (json.load(response) if response.headers.get_content_type() == 'application/json'
                          else response.read().decode())
                return response.status, result

        def get(self, token='alice-token', query='', extra_headers=None, path='/api/tickets'):
            headers = {}
            if token is not None:
                headers.update(self.auth_headers(token))
            headers.update(extra_headers or {})
            req = Request(f'http://127.0.0.1:{server.server_port}{path}{query}',
                          headers=headers, method='GET')
            try:
                response = urlopen(req, timeout=15)
            except HTTPError as error:
                response = error
            with response:
                body = (json.load(response) if response.headers.get_content_type() == 'application/json'
                        else response.read().decode())
                return response.status, body

        def post(self, body=None, key='submission-1', token='alice-token', raw=None,
                 content_type='application/json', extra_headers=None):
            headers = {'Content-Type': content_type}
            if key is not None:
                headers['Idempotency-Key'] = key
            if token is not None:
                headers.update(self.auth_headers(token))
            headers.update(extra_headers or {})
            data = raw if raw is not None else json.dumps(body).encode()
            req = Request(f'http://127.0.0.1:{server.server_port}/api/tickets',
                          data=data, headers=headers, method='POST')
            try:
                response = urlopen(req, timeout=15)
            except HTTPError as error:
                response = error
            with response:
                return response.status, json.load(response)

        def rows(self):
            with closing(sqlite3.connect(path)) as db:
                db.row_factory = sqlite3.Row
                return [dict(row) for row in db.execute('SELECT * FROM tickets ORDER BY id')]

    yield API()
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()



@pytest.fixture(scope="session")
def account_password_hash():
    from werkzeug.security import generate_password_hash
    return generate_password_hash("TestPass!2026")
