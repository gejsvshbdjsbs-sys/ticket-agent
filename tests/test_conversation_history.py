from contextlib import closing
from datetime import datetime
import json
import sqlite3
from unittest.mock import Mock

import pytest


@pytest.fixture
def history(api, monkeypatch):
    def model(message, tools):
        if len(tools) == 1:
            body = json.loads(message)
            return [{'type': 'function_call', 'name': 'create_ticket', 'arguments': json.dumps({
                'draftId': body['draftId'], 'draftVersion': body['draftVersion']})}]
        return stub.return_value

    stub = Mock(side_effect=model, return_value=[{'type': 'function_call', 'name': 'prepare_ticket_draft',
                'arguments': json.dumps({'title': 'VPN 故障', 'description': '连接超时'})}])
    monkeypatch.setattr('ticket_app.call_agent_model', stub)
    tokens = {name: api.login(name)[1]['token'] for name in ('alice', 'bob', 'xiaoli', 'viewer', 'broken')}

    class History:
        model = stub

        def send(self, body):
            return api.request('POST', '/api/agent/chat', token=tokens['alice'], body=body)

        def read(self, cid, user='alice', headers=None):
            return api.request('GET', f'/api/agent/conversations/{cid}', token=tokens.get(user, user), headers=headers)

        def action(self, response, action):
            return self.send({'action': action, 'conversationId': response['conversationId'],
                              'draftId': response['draft']['draftId'], 'draftVersion': response['draft']['version']})

    return History()


def snapshot(path):
    with closing(sqlite3.connect(path)) as db:
        return {table: db.execute(f'SELECT * FROM {table} ORDER BY rowid').fetchall()
                for table in ('agent_conversations', 'agent_messages', 'agent_drafts', 'tickets')}


def test_list_conversations_is_scoped_recent_first_and_read_only(history, api, ticket_database):
    _, first = history.send({'message': '第一张草稿'})
    _, second = history.send({'message': '第二张草稿'})
    bob = api.login('bob')[1]['token']
    _, other = api.request('POST', '/api/agent/chat', token=bob, body={'message': 'B 的草稿'})
    token = api.login('alice')[1]['token']
    before = snapshot(ticket_database)
    history.model.reset_mock()
    assert api.request('GET', '/api/agent/conversations', token=token) == (200, [
        {'conversationId': second['conversationId']}, {'conversationId': first['conversationId']}])
    assert api.request('GET', '/api/agent/conversations', token=bob) == (200, [
        {'conversationId': other['conversationId']}])
    assert snapshot(ticket_database) == before
    history.model.assert_not_called()
    history.send({'message': '继续第一段', 'conversationId': first['conversationId']})
    assert api.request('GET', '/api/agent/conversations', token=token)[1][0] == {'conversationId': first['conversationId']}


def test_list_conversations_empty(api):
    token = api.login('alice')[1]['token']
    assert api.request('GET', '/api/agent/conversations', token=token) == (200, [])


@pytest.mark.parametrize('account,status', [(None, 401), ('invalid', 401), ('expired-token', 401),
                                           ('xiaoli', 403), ('viewer', 403), ('broken', 403)])
def test_list_conversations_requires_employee(api, account, status):
    token = api.login(account)[1]['token'] if account in ('xiaoli', 'viewer', 'broken') else account
    assert api.request('GET', '/api/agent/conversations', token=token)[0] == status


def test_history_matches_visible_dialog_and_database_without_writes(history, ticket_database):
    status, first = history.send({'message': 'VPN 连不上'})
    assert status == 200
    before = snapshot(ticket_database)
    history.model.reset_mock()
    status, response = history.read(first['conversationId'])
    assert status == 200 and response['conversationId'] == first['conversationId']
    assert [(m['role'], m['content']) for m in response['messages']] == [
        ('user', 'VPN 连不上'), ('assistant', first['reply'])]
    assert all(set(m) == {'messageId', 'role', 'content', 'createdAt'} for m in response['messages'])
    ids = [m['messageId'] for m in response['messages']]
    assert ids == sorted(ids) and len(set(ids)) == 2
    for message in response['messages']:
        assert datetime.fromisoformat(message['createdAt'].replace('Z', '+00:00')).utcoffset().total_seconds() == 0
    with closing(sqlite3.connect(ticket_database)) as db:
        actual = db.execute("SELECT id, role, display_content, created_at FROM agent_messages WHERE role IN ('user','assistant') ORDER BY id").fetchall()
    assert [(m['messageId'], m['role'], m['content'], m['createdAt']) for m in response['messages']] == actual
    assert response['draft'] == {key: value for key, value in first['draft'].items() if key != 'conversationId'}
    assert history.read(first['conversationId'])[1] == response
    assert snapshot(ticket_database) == before
    history.model.assert_not_called()


def test_history_returns_latest_revision_and_cancelled_draft_with_messages(history):
    _, first = history.send({'message': 'VPN 连接超时'})
    history.model.return_value = [{'type': 'function_call', 'name': 'prepare_ticket_draft',
                                  'arguments': json.dumps({'title': 'VPN 登录故障', 'description': '修改后的描述'})}]
    status, second = history.send({'message': '修改描述', 'conversationId': first['conversationId']})
    assert status == 200
    _, response = history.read(first['conversationId'])
    assert response['draft']['version'] == 2
    assert response['draft']['title'] == 'VPN 登录故障'
    assert response['draft']['description'] == '修改后的描述'
    assert response['draft']['status'] == 'AWAITING_CONFIRMATION'
    assert history.action(second, 'cancel')[0] == 200
    status, response = history.read(first['conversationId'])
    assert status == 200
    assert response['draft']['status'] == 'CANCELLED' and response['draft']['ticketNumber'] is None
    assert [m['role'] for m in response['messages']] == ['user', 'assistant'] * 3
    assert response['messages'][-2]['content'] == '取消草稿'
    assert response['messages'][-1]['content'] == '已取消该草稿'


def test_history_submitted_draft_returns_real_ticket_and_plain_reply(history, api):
    _, draft = history.send({'message': '报修 VPN'})
    status, submitted = history.action(draft, 'confirm')
    assert status == 201
    status, response = history.read(draft['conversationId'])
    assert status == 200 and response['draft']['status'] == 'SUBMITTED'
    assert response['draft']['ticketNumber'] == submitted['ticket']['ticketNumber'] == api.rows()[0]['ticket_number']
    assert response['messages'][-2]['content'] == '确认提交工单'
    assert response['messages'][-1]['content'] == submitted['reply']
    assert all(m['role'] != 'tool' for m in response['messages'])


def test_history_rejects_another_employee(history):
    _, draft = history.send({'message': '报修 VPN'})
    assert history.read(draft['conversationId'], 'bob', headers={'X-Employee-ID': 'E001'})[0] == 403


@pytest.mark.parametrize('user,expected', [(None, 401), ('invalid', 401), ('expired-token', 401),
                                         ('xiaoli', 403), ('viewer', 403), ('broken', 403)])
def test_history_requires_verified_employee(history, user, expected):
    assert history.read('missing', user)[0] == expected


def test_history_missing_conversation_returns_404(history):
    assert history.read('missing')[0] == 404


def test_query_conversation_has_no_draft_and_preserves_json_user_text(history):
    history.model.return_value = [{'type': 'function_call', 'name': 'query_my_tickets', 'arguments': '{}'}]
    message = '{"reply":"这是一条员工消息"}'
    _, first = history.send({'message': message})
    status, response = history.read(first['conversationId'])
    assert status == 200 and response['draft'] is None
    assert [m['content'] for m in response['messages']] == [message, '您目前没有工单']


def test_history_returns_entire_dialog_beyond_model_context_limit(history):
    expected = []
    cid = None
    for index in range(12):
        text = f'第 {index + 1} 次补充故障信息'
        body = {'message': text, **({'conversationId': cid} if cid else {})}
        status, result = history.send(body)
        assert status == 200
        cid = result['conversationId']
        expected.extend([text, result['reply']])
    status, result = history.read(cid)
    assert status == 200
    assert len(result['messages']) == 24
    assert [m['content'] for m in result['messages']] == expected
    assert result['draft']['version'] == 12


def test_current_draft_is_newest_draft_even_when_version_restarts_at_one(history):
    _, original = history.send({'message': '第一份草稿'})
    _, revised = history.send({'message': '修改第一份草稿', 'conversationId': original['conversationId']})
    assert revised['draft']['version'] == 2
    assert history.action(revised, 'cancel')[0] == 200
    status, newest = history.send({'message': '再报修其他问题', 'conversationId': original['conversationId']})
    assert status == 200 and newest['draft']['version'] == 1
    assert newest['draft']['draftId'] != original['draft']['draftId']
    assert history.read(original['conversationId'])[1]['draft'] == {
        key: value for key, value in newest['draft'].items() if key != 'conversationId'}


def test_legacy_messages_upgrade_without_inventing_historical_times(ticket_database):
    from ticket_app import create_app, connect
    from agent_conversations import read_conversation

    with closing(sqlite3.connect(ticket_database)) as db, db:
        db.executescript("""
            CREATE TABLE agent_conversations(id TEXT PRIMARY KEY, employee_id TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE agent_messages(id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES agent_conversations(id), role TEXT NOT NULL, content TEXT NOT NULL, tool_name TEXT);
            INSERT INTO agent_conversations VALUES ('legacy', 'E001', 1);
            INSERT INTO agent_messages VALUES (1, 'legacy', 'user', '原始问题', NULL);
            INSERT INTO agent_messages VALUES (2, 'legacy', 'assistant', '{"conversationId":"legacy","reply":"原始回答"}', NULL);
        """)
    create_app(ticket_database)
    with closing(connect(ticket_database)) as db:
        result = read_conversation(db, 'legacy', 'E001')
        assert [m['content'] for m in result['messages']] == ['原始问题', '原始回答']
        assert all(m['createdAt'] is None for m in result['messages'])
    create_app(ticket_database)
    with closing(connect(ticket_database)) as db:
        assert read_conversation(db, 'legacy', 'E001') == result
