import json
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from scripts.backup_db import backup_database
from ticket_app import configured_database


def test_backup_captures_committed_wal_snapshot_and_related_records(ticket_database):
    with closing(sqlite3.connect(ticket_database)) as db, db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.executescript('CREATE TABLE tickets(number TEXT PRIMARY KEY);'
                         'CREATE TABLE agent_conversations(id TEXT PRIMARY KEY);'
                         'CREATE TABLE agent_drafts(id TEXT PRIMARY KEY,ticket_number TEXT REFERENCES tickets(number));'
                         'CREATE TABLE agent_messages(id INTEGER PRIMARY KEY,content TEXT);')
        db.execute("INSERT INTO tickets VALUES('TEST-1')")
        db.execute("INSERT INTO agent_conversations VALUES('conversation-1')")
        db.execute("INSERT INTO agent_drafts VALUES('draft-1','TEST-1')")
        db.execute("INSERT INTO agent_messages(content) VALUES('original message')")
        db.commit()
        assert Path(str(ticket_database)+'-wal').stat().st_size > 0
        result = backup_database(ticket_database, ticket_database.parent/'backups')
        assert result['passed'] and result['integrityCheck'] == ['ok']
        assert result['sourceCounts'] == result['backupCounts'] == {
            'agent_conversations':1,'agent_drafts':1,'agent_messages':1,'tickets':1}
        with closing(sqlite3.connect(result['backup'])) as saved:
            assert saved.execute('SELECT content FROM agent_messages').fetchone()[0] == 'original message'
            assert saved.execute('PRAGMA foreign_key_check').fetchall() == []
        second = backup_database(ticket_database, ticket_database.parent/'backups')
        assert second['backup'] != result['backup'] and Path(result['backup']).is_file()
        assert json.loads(Path(result['verificationReport']).read_text(encoding='utf-8'))['countsMatch']


def test_missing_database_does_not_create_empty_source(ticket_database):
    with pytest.raises(FileNotFoundError):
        backup_database(ticket_database,ticket_database.parent/'backups')
    assert not ticket_database.exists()


def test_backup_uses_the_same_configured_database_as_startup(monkeypatch):
    monkeypatch.setenv('TICKET_DATABASE','instance/custom.sqlite3')
    assert configured_database() == Path('instance/custom.sqlite3')
    assert configured_database('explicit.sqlite3') == Path('explicit.sqlite3')
