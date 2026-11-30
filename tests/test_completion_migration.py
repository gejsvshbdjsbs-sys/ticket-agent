from contextlib import closing
import sqlite3

from ticket_app import create_app,connect
from agent_conversations import SCHEMA as AGENT_SCHEMA


def test_upgrade_preserves_ticket_draft_foreign_keys_and_nullable_history(ticket_database):
    with closing(sqlite3.connect(ticket_database)) as db,db:
        db.executescript("""
            CREATE TABLE users(id TEXT PRIMARY KEY,employee_id TEXT UNIQUE,role TEXT NOT NULL,username TEXT,password_hash TEXT);
            INSERT INTO users VALUES('it-li',NULL,'IT','xiaoli','old-hash');
            CREATE TABLE tickets(id INTEGER PRIMARY KEY,ticket_number TEXT UNIQUE NOT NULL,employee_id TEXT NOT NULL,
              idempotency_key TEXT NOT NULL,title TEXT NOT NULL,description TEXT NOT NULL,
              status TEXT CHECK(status IN ('OPEN','IN_PROGRESS','CLOSED')),assignee_id TEXT REFERENCES users(id),
              UNIQUE(employee_id,idempotency_key));
            INSERT INTO tickets VALUES(42,'LEGACY','E001','stable-key','原始标题','原始描述','CLOSED','it-li');
        """)
        db.executescript(AGENT_SCHEMA)
        db.execute("INSERT INTO agent_conversations VALUES('conversation','E001',3)")
        db.execute("INSERT INTO agent_drafts VALUES('draft',2,'conversation','原始标题','原始描述','SUBMITTED','LEGACY')")
        db.execute("INSERT INTO agent_messages(conversation_id,role,content) VALUES('conversation','user','原话')")
    app=create_app(ticket_database)
    assert app.test_cli_runner().invoke(args=['migrate-db']).exit_code==0
    create_app(ticket_database)
    with closing(connect(ticket_database)) as db,db:
        saved=dict(db.execute("SELECT * FROM tickets WHERE ticket_number='LEGACY'").fetchone())
        assert saved == {'id':42,'ticket_number':'LEGACY','employee_id':'E001','idempotency_key':'stable-key',
                         'title':'原始标题','description':'原始描述','status':'CLOSED','assignee_id':'it-li',
                         'resolution_summary':None,'completed_at':None,'closed_at':None}
        assert db.execute('PRAGMA foreign_keys').fetchone()[0]==1
        assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
        assert db.execute('SELECT ticket_number FROM agent_drafts').fetchone()[0]=='LEGACY'
        assert db.execute('SELECT content FROM agent_messages').fetchone()[0]=='原话'
        db.execute("INSERT INTO tickets(ticket_number,employee_id,idempotency_key,title,description,status,assignee_id) VALUES('NEW','E001','new','新','新','COMPLETED','it-li')")
        assert db.execute("SELECT password_hash FROM users WHERE id='it-li'").fetchone()[0]=='old-hash'


def test_migration_preserves_existing_closed_timestamp(ticket_database):
    with closing(sqlite3.connect(ticket_database)) as db,db:
        db.executescript("""
            CREATE TABLE users(id TEXT PRIMARY KEY,employee_id TEXT,role TEXT,username TEXT,password_hash TEXT);
            INSERT INTO users VALUES('li',NULL,'IT','li',NULL);
            CREATE TABLE tickets(id INTEGER PRIMARY KEY,ticket_number TEXT UNIQUE,employee_id TEXT,idempotency_key TEXT,
                title TEXT,description TEXT,status TEXT CHECK(status IN ('OPEN','IN_PROGRESS','CLOSED')),
                assignee_id TEXT REFERENCES users(id),closed_at TEXT,UNIQUE(employee_id,idempotency_key));
            INSERT INTO tickets VALUES(12,'DATED','E001','dated','题','文','CLOSED','li','2026-01-01T00:00:00Z');
        """)
    create_app(ticket_database)
    with closing(connect(ticket_database)) as db:
        row=db.execute("SELECT * FROM tickets WHERE ticket_number='DATED'").fetchone()
        assert row['closed_at']=='2026-01-01T00:00:00Z' and row['completed_at'] is None
