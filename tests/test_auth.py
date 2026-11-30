import hashlib
import sqlite3
import time
from contextlib import closing

import pytest
from werkzeug.security import check_password_hash


@pytest.mark.parametrize('username,user_id,role', [
    ('alice', 'alice', 'EMPLOYEE'), ('bob', 'bob', 'EMPLOYEE'),
    ('xiaoli', 'it-li', 'IT'), ('xiaowang', 'it-wang', 'IT'),
])
def test_login_and_me_return_backend_identity_and_expiring_token(api, ticket_database, username, user_id, role):
    status, result = api.login(username)
    assert status == 200
    assert result['tokenType'] == 'Bearer'
    assert result['expiresIn'] > 0
    assert result['user']['id'] == user_id
    assert result['user']['role'] == role
    assert 'password' not in result['user'] and 'password_hash' not in result['user']
    token = result['token']
    assert isinstance(token, str) and len(token) >= 32
    assert api.request('GET', '/api/auth/me', token=token) == (200, result['user'])
    with closing(sqlite3.connect(ticket_database)) as db:
        saved_hash = db.execute('SELECT password_hash FROM users WHERE id = ?', (user_id,)).fetchone()[0]
        assert saved_hash != 'TestPass!2026'
        assert check_password_hash(saved_hash, 'TestPass!2026')
        session = db.execute('SELECT token_hash, user_id, expires_at FROM sessions WHERE token_hash = ?',
                             (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        assert session[0] != token and session[1] == user_id
        assert time.time() < session[2] <= time.time() + result['expiresIn']


@pytest.mark.parametrize('username,password', [
    ('alice', 'wrong'), ('missing-user', 'TestPass!2026'), ('alice', ' TestPass!2026 '),
])
def test_bad_password_or_unknown_user_returns_401_without_session(api, ticket_database, username, password):
    with closing(sqlite3.connect(ticket_database)) as db:
        before = db.execute('SELECT * FROM sessions').fetchall()
    status, body = api.login(username, password)
    assert status == 401 and 'error' in body
    with closing(sqlite3.connect(ticket_database)) as db:
        assert db.execute('SELECT * FROM sessions').fetchall() == before


@pytest.mark.parametrize('payload', [{}, {'username': 'alice'}, {'username': 1, 'password': 'x'},
                                     {'username': 'alice', 'password': ''},
                                     {'username': 'alice', 'password': 'TestPass!2026', 'role': 'IT'}])
def test_login_rejects_invalid_input_and_client_selected_role(api, payload):
    assert api.request('POST', '/api/auth/login', body=payload)[0] == 400


@pytest.mark.parametrize('authorization', [None, 'Bearer invalid', 'Bearer expired-token',
                                         'Basic alice', 'Bearer', 'Bearer a b'])
def test_me_and_all_ticket_routes_require_valid_bearer_credentials(api, authorization):
    headers = {'Cookie': 'session=alice-token', 'X-Role': 'IT', 'X-User-ID': 'it-li'}
    if authorization is not None:
        headers['Authorization'] = authorization
    for method, path in [('GET', '/api/auth/me'), ('GET', '/api/tickets'),
                         ('POST', '/api/tickets'), ('POST', '/api/agent/chat'), ('GET', '/api/it/tickets/pending'),
                         ('GET', '/api/it/tickets/assigned'),
                         ('POST', '/api/tickets/MISSING/claim'), ('POST', '/api/tickets/MISSING/close')]:
        status, body = api.request(method, path, headers=headers)
        assert status == 401 and 'error' in body


def test_cookie_alone_is_rejected_even_if_it_contains_a_valid_login_token(api):
    status, login = api.login('alice')
    assert status == 200
    assert api.request('GET', '/api/auth/me', headers={'Cookie': f"session={login['token']}"})[0] == 401


def test_expired_real_login_token_is_rejected(api, ticket_database):
    status, login = api.login('xiaoli')
    assert status == 200
    with closing(sqlite3.connect(ticket_database)) as db, db:
        db.execute('UPDATE sessions SET expires_at = ? WHERE token_hash = ?',
                   (time.time() - 1, hashlib.sha256(login['token'].encode()).hexdigest()))
    assert api.request('GET', '/api/auth/me', token=login['token'])[0] == 401
    assert api.request('GET', '/api/it/tickets/pending', token=login['token'])[0] == 401


def test_role_is_read_from_backend_on_each_request(api, ticket_database):
    status, login = api.login('xiaoli')
    assert status == 200
    token = login['token']
    assert api.request('GET', '/api/it/tickets/pending', token=token)[0] == 200
    with closing(sqlite3.connect(ticket_database)) as db, db:
        db.execute("UPDATE users SET role = 'EMPLOYEE' WHERE id = 'it-li'")
    assert api.request('GET', '/api/auth/me', token=token)[1]['role'] == 'EMPLOYEE'
    assert api.request('GET', '/api/it/tickets/pending', token=token)[0] == 403


def test_password_login_drives_full_lifecycle_and_employee_isolation(api):
    logins = {name: api.login(name) for name in ['alice', 'bob', 'xiaoli', 'xiaowang']}
    assert all(status == 200 for status, _ in logins.values())
    tokens = {name: result['token'] for name, (_, result) in logins.items()}
    content = {'title': '登录后提交的工单', 'description': '需要 IT 处理'}
    status, created = api.request('POST', '/api/tickets', token=tokens['alice'], body=content,
                                  headers={'Idempotency-Key': 'auth-lifecycle'})
    assert status == 201
    number = created['ticket_number']
    assert api.request('GET', '/api/tickets', token=tokens['bob']) == (200, [])
    for method, path in [('GET', '/api/it/tickets/pending'),
                         ('POST', f'/api/tickets/{number}/claim'), ('POST', f'/api/tickets/{number}/close')]:
        assert api.request(method, path, token=tokens['alice'])[0] == 403
    assert api.request('GET', '/api/it/tickets/pending', token=tokens['xiaoli'])[1] == [
        {'ticketNumber': number, **content}]
    assert api.request('POST', f'/api/tickets/{number}/claim', token=tokens['xiaoli'])[0] == 200
    assert api.request('POST', f'/api/tickets/{number}/close', token=tokens['xiaowang'])[0] == 403
    assert api.request('POST', f'/api/tickets/{number}/close', token=tokens['xiaoli'])[0] == 200
    assert api.request('GET', '/api/tickets', token=tokens['alice']) == (
        200, [{'ticketNumber': number, 'title': content['title'], 'description': content['description'], 'status': 'CLOSED'}])
    rows = api.rows()
    assert len(rows) == 1
    assert rows[0]['employee_id'] == 'E001' and rows[0]['assignee_id'] == 'it-li'
    assert rows[0]['status'] == 'CLOSED'


@pytest.mark.parametrize('path', ['/login', '/admin/login', '/tickets', '/admin'])
def test_frontend_entry_pages_are_available(api, path):
    status, html = api.request('GET', path)
    assert status == 200
    assert '/static/app.js' in html


def test_demo_seed_creates_four_backend_roles_and_does_not_reset_passwords(ticket_database):
    from ticket_app import create_app

    app = create_app(ticket_database)
    runner = app.test_cli_runner()
    assert runner.invoke(args=['seed-demo-users']).exit_code == 0
    with closing(sqlite3.connect(ticket_database)) as db:
        before = db.execute('SELECT * FROM users ORDER BY username').fetchall()
    assert len(before) == 4
    assert runner.invoke(args=['seed-demo-users']).exit_code == 0
    with closing(sqlite3.connect(ticket_database)) as db:
        assert db.execute('SELECT * FROM users ORDER BY username').fetchall() == before
    client = app.test_client()
    for username, role in [('alice', 'EMPLOYEE'), ('bob', 'EMPLOYEE'), ('xiaoli', 'IT'), ('xiaowang', 'IT')]:
        response = client.post('/api/auth/login', json={'username': username, 'password': 'DemoPass!2026'})
        assert response.status_code == 200
        assert response.json['user']['role'] == role
        assert client.get('/api/auth/me', headers={'Authorization': f"Bearer {response.json['token']}"}).status_code == 200


def test_demo_seed_accepts_configured_password_without_printing_or_resetting_it(ticket_database, monkeypatch):
    from ticket_app import create_app

    password = 'Configured-test-password!'
    monkeypatch.setenv('TICKET_DEMO_PASSWORD', password)
    app = create_app(ticket_database)
    result = app.test_cli_runner().invoke(args=['seed-demo-users'])
    assert result.exit_code == 0 and password not in result.output and '***' in result.output
    client = app.test_client()
    for username in ('alice', 'bob', 'xiaoli', 'xiaowang'):
        assert client.post('/api/auth/login', json={'username':username, 'password':password}).status_code == 200
    monkeypatch.setenv('TICKET_DEMO_PASSWORD', 'Different-password!')
    assert app.test_cli_runner().invoke(args=['seed-demo-users']).exit_code == 0
    assert client.post('/api/auth/login', json={'username':'alice', 'password':password}).status_code == 200
    assert client.post('/api/auth/login', json={'username':'alice', 'password':'Different-password!'}).status_code == 401


def test_demo_seed_rejects_blank_configured_password_without_creating_users(ticket_database, monkeypatch):
    from ticket_app import create_app

    monkeypatch.setenv('TICKET_DEMO_PASSWORD', '   ')
    app = create_app(ticket_database)
    assert app.test_cli_runner().invoke(args=['seed-demo-users']).exit_code != 0
    with closing(sqlite3.connect(ticket_database)) as db:
        assert db.execute('SELECT COUNT(*) FROM users').fetchone()[0] == 0


def test_legacy_user_id_is_preserved_and_password_free_sessions_are_retired(ticket_database):
    from ticket_app import create_app

    with closing(sqlite3.connect(ticket_database)) as db, db:
        db.executescript('CREATE TABLE users (id TEXT PRIMARY KEY, employee_id TEXT UNIQUE, role TEXT NOT NULL);'
                         'CREATE TABLE sessions (token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires_at REAL NOT NULL);')
        db.execute("INSERT INTO users VALUES ('legacy-a', 'E001', 'employee')")
        db.execute('INSERT INTO sessions VALUES (?, ?, ?)',
                   (hashlib.sha256(b'old-cli-token').hexdigest(), 'legacy-a', time.time() + 3600))
    app = create_app(ticket_database)
    with closing(sqlite3.connect(ticket_database)) as db:
        assert db.execute('SELECT id, employee_id, role FROM users').fetchall() == [('legacy-a', 'E001', 'EMPLOYEE')]
        assert db.execute('SELECT * FROM sessions').fetchall() == []
    client = app.test_client()
    assert client.get('/api/auth/me', headers={'Authorization': 'Bearer old-cli-token'}).status_code == 401
    assert app.test_cli_runner().invoke(args=['seed-demo-users']).exit_code == 0
    response = client.post('/api/auth/login', json={'username': 'alice', 'password': 'DemoPass!2026'})
    assert response.status_code == 200 and response.json['user']['id'] == 'legacy-a'
