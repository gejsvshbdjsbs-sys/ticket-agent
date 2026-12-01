"""Ticket API with server-side sessions and transactional idempotency."""

import hashlib
from datetime import datetime, timezone
import json
import os
from contextlib import closing
from pathlib import Path
import secrets
import sqlite3
import time
import uuid

import click
from flask import Flask, current_app, jsonify, render_template, request
from werkzeug.security import check_password_hash, generate_password_hash

from ticket_agent import call_agent_model
from knowledge import initialize_knowledge, ingest
from agent_conversations import ChatError, chat_message, draft_action, initialize_agent_storage, read_conversation


DUMMY_PASSWORD_HASH = generate_password_hash(secrets.token_urlsafe(32))


TICKET_COLUMNS = """
    id INTEGER PRIMARY KEY,
    ticket_number TEXT NOT NULL UNIQUE,
    employee_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    title TEXT NOT NULL CHECK(length(trim(title)) > 0),
    description TEXT NOT NULL CHECK(length(trim(description)) > 0),
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN', 'IN_PROGRESS', 'COMPLETED', 'CLOSED')),
    assignee_id TEXT REFERENCES users(id),
    resolution_summary TEXT,
    completed_at TEXT,
    closed_at TEXT,
    UNIQUE(employee_id, idempotency_key)
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    employee_id TEXT UNIQUE,
    role TEXT NOT NULL,
    username TEXT UNIQUE,
    password_hash TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    expires_at REAL NOT NULL
);
""" + 'CREATE TABLE IF NOT EXISTS tickets (' + TICKET_COLUMNS + ');'


def initialize_database(db):
    db.execute('PRAGMA journal_mode = WAL')
    db.executescript(SCHEMA)
    # Rebuild SQLite CHECK constraints without deleting rows referenced by
    # agent_drafts. Foreign keys are checked before commit, then re-enabled.
    foreign_keys = db.execute('PRAGMA foreign_keys').fetchone()[0]
    db.execute('PRAGMA foreign_keys = OFF')
    try:
        with db:
            # SQLite cannot alter an existing CHECK in place. Upgrade either old
            # schema atomically, preserving IDs, assignees, content and unique keys.
            db.execute('BEGIN IMMEDIATE')
            user_columns = {row['name'] for row in db.execute('PRAGMA table_info(users)')}
            if 'username' not in user_columns:
                db.execute('ALTER TABLE users ADD COLUMN username TEXT')
            if 'password_hash' not in user_columns:
                db.execute('ALTER TABLE users ADD COLUMN password_hash TEXT')
                # Retire tokens issued by the former password-free practice CLI.
                db.execute('DELETE FROM sessions')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS users_username_unique ON users(username)')
            db.execute("UPDATE users SET role = 'EMPLOYEE' WHERE role = 'employee'")
            db.execute("UPDATE users SET role = 'IT' WHERE role = 'it'")
            columns = {row['name'] for row in db.execute('PRAGMA table_info(tickets)')}
            table_sql = db.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tickets'").fetchone()['sql']
            if not {'assignee_id','resolution_summary','completed_at','closed_at'} <= columns or "'COMPLETED'" not in table_sql:
                db.execute('CREATE TABLE tickets_upgrade (' + TICKET_COLUMNS + ')')
                names = ['id','ticket_number','employee_id','idempotency_key','title','description','status',
                         'assignee_id','resolution_summary','completed_at','closed_at']
                selected = [name if name in columns else 'NULL' for name in names]
                db.execute('INSERT INTO tickets_upgrade (' + ','.join(names) + ') SELECT ' + ','.join(selected) + ' FROM tickets')
                db.execute('DROP TABLE tickets')
                db.execute('ALTER TABLE tickets_upgrade RENAME TO tickets')
            db.execute('CREATE INDEX IF NOT EXISTS tickets_assignee_status ON tickets(assignee_id,status)')
            if db.execute('PRAGMA foreign_key_check').fetchone() is not None:
                raise RuntimeError('Database migration would leave invalid foreign keys')
    finally:
        db.execute(f'PRAGMA foreign_keys = {foreign_keys}')
    initialize_agent_storage(db)


def connect(database):
    db = sqlite3.connect(database, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys = ON')
    return db


def current_identity(db):
    authorization = request.headers.get('Authorization', '').split()
    if len(authorization) != 2 or authorization[0].lower() != 'bearer':
        return None
    token = authorization[1]
    return db.execute(
        'SELECT u.id AS user_id, u.username, u.employee_id, u.role FROM sessions s '
        'JOIN users u ON u.id = s.user_id '
        'WHERE s.token_hash = ? AND s.expires_at > ? AND u.password_hash IS NOT NULL',
        (hashlib.sha256(token.encode()).hexdigest(), time.time()),
    ).fetchone()


def user_info(user):
    return {'id': user['user_id'], 'username': user['username'],
            'employeeId': user['employee_id'], 'role': user['role']}


def query_my_tickets(db, employee_id):
    """Shared employee-scoped read used by both the list API and agent tool."""
    tickets = db.execute(
        'SELECT ticket_number, title, description, status FROM tickets '
        'WHERE employee_id = ? ORDER BY id', (employee_id,),
    ).fetchall()
    return [{'ticketNumber': row['ticket_number'], 'title': row['title'],
             'description': row['description'], 'status': row['status']} for row in tickets]


def ticket_info(row, completed=False):
    result = {'ticketNumber':row['ticket_number'], 'title':row['title'],
              'description':row['description'], 'status':row['status']}
    if completed:
        result.update(resolutionSummary=row['resolution_summary'],completedAt=row['completed_at'])
    return result


def query_it_tickets(db, user_id, history=False, page=1, page_size=20):
    """Both IT queues bind the assignee to the verified user ID."""
    if not history:
        return [ticket_info(row) for row in db.execute(
            "SELECT * FROM tickets WHERE assignee_id=? AND status='IN_PROGRESS' ORDER BY id",(user_id,))]
    condition = "assignee_id=? AND status IN ('COMPLETED','CLOSED')"
    total = db.execute('SELECT COUNT(*) FROM tickets WHERE '+condition,(user_id,)).fetchone()[0]
    end = "julianday(CASE WHEN status='COMPLETED' THEN completed_at ELSE closed_at END)"
    rows = db.execute('SELECT * FROM tickets WHERE '+condition+f' ORDER BY {end} IS NULL,{end} DESC,id DESC LIMIT ? OFFSET ?',
                      (user_id,page_size,(page-1)*page_size)).fetchall()
    return {'items':[{**ticket_info(row,True),'closedAt':row['closed_at']} for row in rows],
            'total':total,'page':page,'pageSize':page_size}


def require_processing_owner(ticket, user_id, allow_completed=False):
    if ticket is None:
        raise ChatError(404,'Ticket not found')
    if ticket['status'] not in (('IN_PROGRESS','COMPLETED') if allow_completed else ('IN_PROGRESS',)):
        raise ChatError(409,'Ticket state does not allow this operation')
    if ticket['assignee_id'] != user_id:
        raise ChatError(403,'Only the assigned IT user can update this ticket')


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00','Z')


def create_ticket_record(db, employee_id, key, title, description):
    """Shared creation logic. The caller owns the encompassing transaction."""
    original = db.execute('SELECT * FROM tickets WHERE employee_id = ? AND idempotency_key = ?',
                          (employee_id, key)).fetchone()
    status = 200
    if original:
        if (original['title'], original['description']) != (title, description):
            raise ChatError(409, 'Submission number already used for different content')
        number = original['ticket_number']
    else:
        number, status = 'TKT-' + uuid.uuid4().hex.upper(), 201
        db.execute('INSERT INTO tickets(ticket_number, employee_id, idempotency_key, title, description, status) '
                   "VALUES (?, ?, ?, ?, ?, 'OPEN')", (number, employee_id, key, title, description))
    saved = db.execute('SELECT * FROM tickets WHERE ticket_number = ?', (number,)).fetchone()
    return {'ticketNumber': number, 'title': saved['title'], 'description': saved['description'], 'status': saved['status']}, status


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON field')
        result[key] = value
    return result


def invalid_constant(value):
    raise ValueError('Invalid JSON constant')


def configured_database(database=None):
    """Shared source of database configuration for startup and safe backups."""
    return Path(database or os.environ.get('TICKET_DATABASE', 'instance/tickets.sqlite3'))


def create_app(database=None):
    app = Flask(__name__)
    app.config['TOKEN_TTL_SECONDS'] = int(os.environ.get('TICKET_TOKEN_TTL_SECONDS', '3600'))
    if app.config['TOKEN_TTL_SECONDS'] <= 0:
        raise ValueError('TICKET_TOKEN_TTL_SECONDS must be positive')
    path = configured_database(database)
    path.parent.mkdir(parents=True, exist_ok=True)
    app.config['DATABASE'] = str(path)
    with closing(connect(path)) as db:
        initialize_database(db)
        initialize_knowledge(db)

    @app.get('/')
    @app.get('/login')
    @app.get('/admin/login')
    @app.get('/tickets')
    @app.get('/admin')
    @app.get('/admin/<path:page>')
    def frontend(page=None):
        return render_template('index.html')

    @app.after_request
    def prevent_api_caching(response):
        if request.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.post('/api/auth/login')
    def login():
        if not request.is_json:
            return jsonify(error='JSON body required'), 400
        try:
            body = json.loads(request.get_data(), object_pairs_hook=unique_object,
                              parse_constant=invalid_constant)
        except (ValueError, UnicodeError):
            return jsonify(error='Invalid JSON'), 400
        if (not isinstance(body, dict) or set(body) != {'username', 'password'}
                or any(not isinstance(body[key], str) or not body[key]
                       for key in ('username', 'password')) or not body['username'].strip()):
            return jsonify(error='username and password are required strings'), 400
        with closing(connect(app.config['DATABASE'])) as db:
            user = db.execute(
                'SELECT id AS user_id, username, employee_id, role, password_hash '
                'FROM users WHERE username = ?', (body['username'].strip(),),
            ).fetchone()
            saved_hash = user['password_hash'] if user and user['password_hash'] else DUMMY_PASSWORD_HASH
            password_valid = check_password_hash(saved_hash, body['password'])
            if not user or not user['password_hash'] or not password_valid:
                return jsonify(error='用户名或密码错误'), 401
            token = secrets.token_urlsafe(32)
            ttl = current_app.config['TOKEN_TTL_SECONDS']
            expires_at = time.time() + ttl
            with db:
                db.execute('INSERT INTO sessions(token_hash, user_id, expires_at) VALUES (?, ?, ?)',
                           (hashlib.sha256(token.encode()).hexdigest(), user['user_id'], expires_at))
            return jsonify(token=token, tokenType='Bearer', expiresIn=ttl,
                           expiresAt=expires_at, user=user_info(user)), 200

    @app.get('/api/auth/me')
    def me():
        with closing(connect(app.config['DATABASE'])) as db:
            identity = current_identity(db)
            if identity is None:
                return jsonify(error='Authentication required'), 401
            return jsonify(user_info(identity)), 200

    @app.get('/api/agent/conversations')
    def list_agent_conversations():
        with closing(connect(app.config['DATABASE'])) as db:
            db.execute('PRAGMA query_only = ON')
            with db:
                db.execute('BEGIN')
                identity = current_identity(db)
                if identity is None:
                    return jsonify(error='您还未登录'), 401
                if identity['role'] != 'EMPLOYEE' or not identity['employee_id']:
                    return jsonify(error='Employee permission required'), 403
                rows = db.execute(
                    'SELECT c.id FROM agent_conversations c LEFT JOIN agent_messages m ON m.conversation_id = c.id '
                    'WHERE c.employee_id = ? GROUP BY c.id ORDER BY MAX(m.id) DESC, c.id DESC',
                    (identity['employee_id'],)).fetchall()
            return jsonify([{'conversationId': row['id']} for row in rows]), 200

    @app.get('/api/agent/conversations/<conversation_id>')
    def get_agent_conversation(conversation_id):
        with closing(connect(app.config['DATABASE'])) as db:
            db.execute('PRAGMA query_only = ON')
            with db:
                # A read transaction provides one snapshot for ownership,
                # messages and draft; SQLite forbids writes on this connection.
                db.execute('BEGIN')
                identity = current_identity(db)
                if identity is None:
                    return jsonify(error='您还未登录'), 401
                if identity['role'] != 'EMPLOYEE' or not identity['employee_id']:
                    return jsonify(error='Employee permission required'), 403
                try:
                    result = read_conversation(db, conversation_id, identity['employee_id'])
                except ChatError as error:
                    return jsonify(error=error.message), error.status
            return jsonify(result), 200

    @app.route('/api/it/knowledge', methods=['GET', 'POST'])
    def knowledge_documents():
        with closing(connect(app.config['DATABASE'])) as db:
            identity = current_identity(db)
            if identity is None:
                return jsonify(error='您还未登录'), 401
            if identity['role'] != 'IT':
                return jsonify(error='IT permission required'), 403
            if request.method == 'GET':
                rows = db.execute('SELECT id AS documentId,title,source,active,created_at AS createdAt '
                                  'FROM knowledge_documents ORDER BY created_at DESC,id').fetchall()
                return jsonify([dict(row) for row in rows]), 200
            if request.content_length is None or request.content_length > 500000:
                return jsonify(error='请求体过大或缺少长度'), 413
            if not request.is_json:
                return jsonify(error='JSON body required'), 400
            try:
                body = json.loads(request.get_data(), object_pairs_hook=unique_object, parse_constant=invalid_constant)
            except (ValueError, UnicodeError):
                return jsonify(error='Invalid JSON'), 400
            if (not isinstance(body, dict) or set(body) != {'title','source','content'} or
                any(not isinstance(body[k],str) or not body[k].strip() for k in ('title','source','content')) or
                len(body['title']) > 200 or len(body['source']) > 300 or len(body['content']) > 100000):
                return jsonify(error='需要 title(1-200)、source(1-300)、content(1-100000) 文本'), 400
            result, status = ingest(db, identity['user_id'], **{k:v.strip() for k,v in body.items()})
            return jsonify(result), status

    @app.delete('/api/it/knowledge/<document_id>')
    def withdraw_knowledge(document_id):
        with closing(connect(app.config['DATABASE'])) as db:
            identity = current_identity(db)
            if identity is None:
                return jsonify(error='您还未登录'), 401
            if identity['role'] != 'IT':
                return jsonify(error='IT permission required'), 403
            with db:
                changed = db.execute('UPDATE knowledge_documents SET active=0 WHERE id=?', (document_id,))
                if not changed.rowcount:
                    return jsonify(error='知识文档不存在'), 404
            return jsonify(documentId=document_id, active=False), 200

    @app.post('/api/agent/chat')
    def agent_chat():
        with closing(connect(app.config['DATABASE'])) as db:
            identity = current_identity(db)
            if identity is None:
                return jsonify(error='您还未登录'), 401
            if identity['role'] != 'EMPLOYEE' or not identity['employee_id']:
                return jsonify(error='Employee permission required'), 403
            if not request.is_json:
                return jsonify(error='JSON body required'), 400
            try:
                body = json.loads(request.get_data(), object_pairs_hook=unique_object,
                                  parse_constant=invalid_constant)
            except (ValueError, UnicodeError):
                return jsonify(error='Invalid JSON'), 400
            if not isinstance(body, dict):
                return jsonify(error='Expected a JSON object'), 400
            try:
                if 'action' in body:
                    result, status = draft_action(db, identity['employee_id'], body, create_ticket_record,
                                                  call_agent_model, identity['role'])
                else:
                    result, status = chat_message(db, identity['employee_id'], body, call_agent_model, query_my_tickets)
            except ChatError as error:
                return jsonify(error=error.message), error.status
            except Exception as error:
                app.logger.warning('Agent dependency failed (%s)', type(error).__name__)
                return jsonify(error='系统繁忙，请稍后重试'), 503
            return jsonify(result), status

    @app.get('/api/it/tickets/pending')
    def list_pending_tickets():
        with closing(connect(app.config['DATABASE'])) as db:
            identity = current_identity(db)
            if identity is None:
                return jsonify(error='Authentication required'), 401
            if identity['role'] != 'IT':
                return jsonify(error='IT permission required'), 403
            tickets = db.execute(
                'SELECT ticket_number, title, description FROM tickets '
                'WHERE status = ? ORDER BY id',
                ('OPEN',),
            ).fetchall()
        return jsonify([
            {'ticketNumber': row['ticket_number'], 'title': row['title'],
             'description': row['description']}
            for row in tickets
        ]), 200

    @app.get('/api/it/tickets/assigned')
    def list_assigned_tickets():
        with closing(connect(app.config['DATABASE'])) as db:
            identity = current_identity(db)
            if identity is None:
                return jsonify(error='Authentication required'), 401
            if identity['role'] != 'IT':
                return jsonify(error='IT permission required'), 403
            tickets = query_it_tickets(db,identity['user_id'])
        return jsonify(tickets),200

    @app.get('/api/it/tickets/history')
    def list_it_history():
        with closing(connect(app.config['DATABASE'])) as db,db:
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            identity=current_identity(db)
            if identity is None:
                return jsonify(error='Authentication required'),401
            if identity['role'] != 'IT':
                return jsonify(error='IT permission required'),403
            try:
                values=[]
                for name,default in [('page','1'),('pageSize','20')]:
                    parts=request.args.getlist(name)
                    value=parts[0] if parts else default
                    if len(parts)>1 or not value.isascii() or not value.isdecimal() or len(value)>19 or int(value)<1:
                        raise ValueError()
                    values.append(int(value))
                page,page_size=values
                if page_size>100 or (page-1)*page_size>9223372036854775807:
                    raise ValueError()
            except ValueError:
                return jsonify(error='page and pageSize must be positive integers; pageSize must not exceed 100'),400
            return jsonify(query_it_tickets(db,identity['user_id'],True,page,page_size)),200

    @app.post('/api/tickets/<ticket_number>/complete')
    def complete_ticket(ticket_number):
        with closing(connect(app.config['DATABASE'])) as db:
            identity=current_identity(db)
            if identity is None:
                return jsonify(error='Authentication required'),401
            if identity['role'] != 'IT':
                return jsonify(error='IT permission required'),403
            try:
                if not request.is_json:
                    raise ValueError()
                body=json.loads(request.get_data(),object_pairs_hook=unique_object,parse_constant=invalid_constant)
                if (not isinstance(body,dict) or set(body)!={'resolutionSummary'}
                    or not isinstance(body['resolutionSummary'],str) or not body['resolutionSummary'].strip()):
                    raise ValueError()
                summary=body['resolutionSummary'].strip()
            except (ValueError,UnicodeError):
                return jsonify(error='resolutionSummary must be a nonempty string; only resolutionSummary is accepted'),400
            try:
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    ticket=db.execute('SELECT * FROM tickets WHERE ticket_number=?',(ticket_number,)).fetchone()
                    require_processing_owner(ticket,identity['user_id'],True)
                    if ticket['status']=='COMPLETED':
                        if ticket['resolution_summary']!=summary:
                            raise ChatError(409,'Completed ticket has a different resolutionSummary')
                        return jsonify(ticket_info(ticket,True)),200
                    updated=db.execute("UPDATE tickets SET status='COMPLETED',resolution_summary=?,completed_at=? "
                        "WHERE ticket_number=? AND assignee_id=? AND status='IN_PROGRESS' RETURNING *",
                        (summary,utc_now(),ticket_number,identity['user_id'])).fetchone()
                    if updated is None:
                        raise ChatError(409,'Ticket state changed')
                    result=ticket_info(updated,True)
            except ChatError as error:
                return jsonify(error=error.message),error.status
            return jsonify(result),200

    @app.post('/api/tickets/<ticket_number>/close')
    def close_ticket(ticket_number):
        with closing(connect(app.config['DATABASE'])) as db:
            identity = current_identity(db)
            if identity is None:
                return jsonify(error='Authentication required'), 401
            if identity['role'] != 'IT':
                return jsonify(error='IT close permission required'), 403
            with db:
                # Lock before reading so checks and update observe one state.
                # A simultaneous second close waits, then sees CLOSED (409).
                db.execute('BEGIN IMMEDIATE')
                ticket = db.execute(
                    'SELECT status, assignee_id FROM tickets WHERE ticket_number = ?',
                    (ticket_number,),
                ).fetchone()
                try:
                    require_processing_owner(ticket,identity['user_id'])
                except ChatError as error:
                    return jsonify(error=error.message),error.status
                closed = db.execute(
                    "UPDATE tickets SET status = 'CLOSED', closed_at = ? "
                    "WHERE ticket_number = ? AND assignee_id = ? AND status = 'IN_PROGRESS' "
                    'RETURNING ticket_number, title, status',
                    (utc_now(), ticket_number, identity['user_id']),
                ).fetchall()
                if not closed:
                    return jsonify(error='Ticket state changed'), 409
                result = closed[0]
            return jsonify(ticketNumber=result['ticket_number'], title=result['title'],
                           status=result['status']), 200

    @app.post('/api/tickets/<ticket_number>/claim')
    def claim_ticket(ticket_number):
        with closing(connect(app.config['DATABASE'])) as db:
            identity = current_identity(db)
            if identity is None:
                return jsonify(error='Authentication required'), 401
            if identity['role'] != 'IT':
                return jsonify(error='IT claim permission required'), 403
            with db:
                # The condition and both assignments are a single atomic write.
                # A concurrent loser sees the committed IN_PROGRESS row and
                # updates nothing; it cannot overwrite the winner's identity.
                claimed = db.execute(
                    "UPDATE tickets SET status = 'IN_PROGRESS', assignee_id = ? "
                    "WHERE ticket_number = ? AND status = 'OPEN' "
                    'RETURNING ticket_number, title, status',
                    (identity['user_id'], ticket_number),
                ).fetchall()
                if not claimed:
                    exists = db.execute('SELECT 1 FROM tickets WHERE ticket_number = ?',
                                        (ticket_number,)).fetchone()
                    if exists is None:
                        return jsonify(error='Ticket not found'), 404
                    return jsonify(error='Ticket is not OPEN'), 409
                ticket = claimed[0]
            return jsonify(ticketNumber=ticket['ticket_number'], title=ticket['title'],
                           status=ticket['status']), 200

    @app.get('/api/tickets')
    def list_tickets():
        with closing(connect(app.config['DATABASE'])) as db:
            identity = current_identity(db)
            if identity is None:
                return jsonify(error='Authentication required'), 401
            if identity['role'] != 'EMPLOYEE' or not identity['employee_id']:
                return jsonify(error='Employee permission required'), 403
            tickets = query_my_tickets(db, identity['employee_id'])
        return jsonify(tickets), 200

    @app.post('/api/tickets')
    def create_ticket():
        with closing(connect(app.config['DATABASE'])) as db:
            identity = current_identity(db)
            if identity is None:
                return jsonify(error='Authentication required'), 401
            if identity['role'] != 'EMPLOYEE' or not identity['employee_id']:
                return jsonify(error='Employee permission required'), 403

            key = request.headers.get('Idempotency-Key')
            if key is None or not key.strip():
                return jsonify(error='Idempotency-Key is required'), 400
            if not request.is_json:
                return jsonify(error='JSON body required'), 400
            try:
                body = json.loads(request.get_data(), object_pairs_hook=unique_object,
                                  parse_constant=invalid_constant)
            except (ValueError, UnicodeError):
                return jsonify(error='Invalid JSON'), 400
            if not isinstance(body, dict) or set(body) != {'title', 'description'}:
                return jsonify(error='Only title and description are accepted'), 400
            if any(not isinstance(body[field], str) or not body[field].strip()
                   for field in ('title', 'description')):
                return jsonify(error='title and description must be nonempty strings'), 400
            title, description = body['title'].strip(), body['description'].strip()

            try:
                with db:
                    db.execute('BEGIN IMMEDIATE')
                    ticket, status = create_ticket_record(db, identity['employee_id'], key, title, description)
            except ChatError as error:
                return jsonify(error=error.message), error.status
            return jsonify(ticket_number=ticket['ticketNumber']), status

    @app.cli.command('migrate-db')
    def migrate_db():
        """App startup already applies the atomic, repeatable migrations."""
        click.echo('Database migrations applied.')

    @app.cli.command('seed-demo-users')
    def seed_demo_users():
        """Create the four local practice accounts without resetting existing passwords."""
        password = os.environ.get('TICKET_DEMO_PASSWORD', 'DemoPass!2026')
        if not password.strip():
            raise click.ClickException('TICKET_DEMO_PASSWORD must not be blank')
        accounts = [('alice', 'E001', 'EMPLOYEE'), ('bob', 'E002', 'EMPLOYEE'),
                    ('xiaoli', 'IT-LI', 'IT'), ('xiaowang', 'IT-WANG', 'IT')]
        with closing(connect(app.config['DATABASE'])) as db, db:
            for username, employee_id, role in accounts:
                existing = db.execute('SELECT * FROM users WHERE username = ? OR employee_id = ?',
                                      (username, employee_id)).fetchall()
                if existing:
                    if (len(existing) != 1 or existing[0]['role'] != role
                            or existing[0]['username'] not in (None, username)
                            or existing[0]['employee_id'] != employee_id):
                        raise click.ClickException(f'Conflicting identity for {username}')
                    if not existing[0]['password_hash']:
                        db.execute('UPDATE users SET username = ?, password_hash = ? WHERE id = ?',
                                   (username, generate_password_hash(password), existing[0]['id']))
                else:
                    db.execute('INSERT INTO users(id, employee_id, role, username, password_hash) '
                               'VALUES (?, ?, ?, ?, ?)',
                               (uuid.uuid4().hex, employee_id, role, username,
                                generate_password_hash(password)))
        click.echo('Demo accounts ready: alice, bob (EMPLOYEE); xiaoli, xiaowang (IT).')
        click.echo('Initial practice password: *** (existing passwords are preserved).')

    return app
