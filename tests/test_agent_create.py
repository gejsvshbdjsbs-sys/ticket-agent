import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import Mock

import pytest


def proposal(title='电脑故障', description='无法开机'):
    return [{'type': 'function_call', 'name': 'prepare_ticket_draft',
             'arguments': json.dumps({'title': title, 'description': description})}]


@pytest.fixture
def chat(api, monkeypatch):
    def respond(message, tools):
        if len(tools) == 1 and tools[0]['name'] == 'create_ticket':
            confirmed = json.loads(message)
            return [{'type': 'function_call', 'name': 'create_ticket', 'arguments': json.dumps({
                'draftId': confirmed['draftId'], 'draftVersion': confirmed['draftVersion']})}]
        return model.return_value

    model = Mock(return_value=proposal(), side_effect=respond)
    monkeypatch.setattr('ticket_app.call_agent_model', model)
    tokens = {name: api.login(name)[1]['token'] for name in ['alice', 'bob']}

    def send(body, user='alice'):
        return api.request('POST', '/api/agent/chat', token=tokens[user], body=body)

    return send, model


def action(draft, name='confirm'):
    return {'action': name, 'conversationId': draft['conversationId'],
            'draftId': draft['draft']['draftId'], 'draftVersion': draft['draft']['version']}


def test_draft_requires_confirmation_and_reuses_creation_logic(api, chat, ticket_database):
    send, model = chat
    status, draft = send({'message': '电脑无法开机，帮我报修'})
    assert status == 200 and api.rows() == []
    assert draft['draft']['status'] == 'AWAITING_CONFIRMATION'
    assert draft['draft']['title'] == '电脑故障'
    assert '确认' in draft['reply']
    status, result = send(action(draft))
    assert status == 201
    assert result['ticket']['title'] == '电脑故障'
    assert result['ticket']['description'] == '无法开机'
    assert result['ticket']['status'] == 'OPEN'
    assert result['draft']['status'] == 'SUBMITTED'
    replay_status, replay = send(action(draft))
    assert replay_status == 200 and replay['ticket'] == {**result['ticket'], 'created': False}
    assert result['ticket']['created'] is True
    rows = api.rows()
    assert len(rows) == 1 and rows[0]['employee_id'] == 'E001'
    assert rows[0]['ticket_number'] == result['ticket']['ticketNumber']
    assert model.call_count == 2  # Initial confirmation calls the constrained create tool; replay does not.
    with closing(sqlite3.connect(ticket_database)) as db:
        assert db.execute('SELECT COUNT(*) FROM agent_messages').fetchone()[0] >= 6
        assert [row[0] for row in db.execute('SELECT role FROM agent_messages ORDER BY id LIMIT 6')] == [
            'user', 'tool', 'assistant', 'user', 'tool', 'assistant']
        saved = db.execute('SELECT status, ticket_number FROM agent_drafts').fetchone()
        assert saved == ('SUBMITTED', rows[0]['ticket_number'])


def test_collect_missing_info_then_modify_increments_version(api, chat):
    send, model = chat
    model.return_value = proposal('电脑故障', None)
    status, incomplete = send({'message': '我要报修电脑'})
    assert status == 200 and '描述' in incomplete['reply']
    assert incomplete['draft']['status'] == 'COLLECTING'
    assert send(action(incomplete))[0] == 409
    model.return_value = proposal('电脑故障', '无法开机')
    status, ready = send({'message': '按电源键没有反应', 'conversationId': incomplete['conversationId']})
    assert status == 200 and ready['draft']['version'] == 2
    assert ready['draft']['draftId'] == incomplete['draft']['draftId']
    assert '无法开机' in ready['reply']
    model.return_value = proposal('电脑故障', '开机后黑屏')
    status, revised = send({'message': '改为开机后黑屏', 'conversationId': ready['conversationId']})
    assert status == 200 and revised['draft']['version'] == 3
    assert send(action(ready))[0] == 409
    assert api.rows() == []
    assert send(action(revised))[0] == 201
    assert api.rows()[0]['description'] == '开机后黑屏'


def test_cancel_persists_and_prevents_confirmation(api, chat):
    send, _ = chat
    _, draft = send({'message': '报修'})
    status, cancelled = send(action(draft, 'cancel'))
    assert status == 200 and cancelled['draft']['status'] == 'CANCELLED'
    assert send(action(draft))[0] == 409
    assert api.rows() == []


@pytest.mark.parametrize('operation', ['message', 'confirm', 'cancel'])
def test_foreign_conversation_is_forbidden_before_model_or_write(api, chat, operation):
    send, model = chat
    _, draft = send({'message': '报修'})
    body = ({'message': '查询这个会话', 'conversationId': draft['conversationId']}
            if operation == 'message' else action(draft, operation))
    assert send(body, 'bob')[0] == 403
    assert model.call_count == 1 and api.rows() == []


def test_concurrent_confirm_creates_one_ticket(api, chat):
    send, _ = chat
    _, draft = send({'message': '报修'})
    barrier = threading.Barrier(2)

    def confirm(_):
        barrier.wait(timeout=5)
        return send(action(draft))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(confirm, range(2)))
    assert sorted(status for status, _ in results) == [200, 201]
    assert len({body['ticket']['ticketNumber'] for _, body in results}) == 1
    assert len(api.rows()) == 1


def test_submission_and_draft_result_rollback_together(api, chat, ticket_database):
    send, _ = chat
    _, draft = send({'message': '报修'})
    with closing(sqlite3.connect(ticket_database)) as db:
        db.execute("CREATE TRIGGER fail_draft BEFORE UPDATE ON agent_drafts WHEN NEW.status = 'SUBMITTED' BEGIN SELECT RAISE(ABORT, 'injected'); END")
    assert send(action(draft))[0] == 503
    assert api.rows() == []
    with closing(sqlite3.connect(ticket_database)) as db:
        assert db.execute('SELECT status FROM agent_drafts').fetchone()[0] == 'AWAITING_CONFIRMATION'
        db.execute('DROP TRIGGER fail_draft')
    assert send(action(draft))[0] == 201


def test_restart_keeps_draft_and_confirmation_uses_saved_values(api, chat, ticket_database):
    from ticket_app import create_app
    send, _ = chat
    _, draft = send({'message': '报修'})
    create_app(ticket_database)
    tampered = {**action(draft), 'title': '篡改', 'description': '篡改'}
    assert send(tampered)[0] == 400
    assert send(action(draft))[0] == 201
    assert api.rows()[0]['title'] == '电脑故障'


def test_confirm_requires_login(api):
    assert api.request('POST', '/api/agent/chat', body={'action': 'confirm'})[0] == 401


@pytest.mark.parametrize('version', [0, -1, True, '1'])
def test_invalid_version_never_creates_ticket(api, chat, version):
    send, _ = chat
    _, draft = send({'message': '报修'})
    assert send({**action(draft), 'draftVersion': version})[0] == 400
    assert api.rows() == []


def test_cancelled_and_submitted_drafts_cannot_be_changed_by_actions(api, chat):
    send, _ = chat
    _, draft = send({'message': '报修'})
    assert send(action(draft))[0] == 201
    assert send(action(draft, 'cancel'))[0] == 409
    number = api.rows()[0]['ticket_number']
    assert api.claim(number)[0] == 200
    status, replay = send(action(draft))
    assert status == 200 and replay['ticket']['status'] == 'IN_PROGRESS'
    assert len(api.rows()) == 1


def test_model_cannot_supply_employee_identity_to_create_tool(api, chat):
    send, model = chat
    model.return_value = [{'type': 'function_call', 'name': 'create_ticket',
                           'arguments': json.dumps({'title': '故障', 'description': '无法启动', 'employee_id': 'E002'})}]
    assert send({'message': '报修'})[0] == 503
    assert api.rows() == []


def test_concurrent_edit_does_not_overwrite_confirmed_draft(api, chat):
    send, model = chat
    _, draft = send({'message': '报修'})
    started, release = threading.Event(), threading.Event()

    original_model = model.side_effect

    def slow_model(*args):
        if len(args[1]) == 1:
            return original_model(*args)
        started.set()
        assert release.wait(timeout=10)
        return proposal('修改后的故障', '修改后的描述')

    model.side_effect = slow_model
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(send, {'message': '修改草稿', 'conversationId': draft['conversationId']})
        assert started.wait(timeout=5)
        try:
            assert send(action(draft))[0] == 201
        finally:
            release.set()
        assert future.result()[0] == 409
    assert api.rows()[0]['title'] == '电脑故障'


@pytest.mark.parametrize('change', [{'draftId': 'another-draft'}, {'draftVersion': 99},
                                  {'draftVersion': True}, {'title': '篡改标题'}])
def test_create_tool_parameters_must_match_confirmation(api, chat, change):
    send, model = chat
    _, draft = send({'message': '报修'})
    args = {'draftId': draft['draft']['draftId'], 'draftVersion': draft['draft']['version'], **change}
    model.side_effect = None
    model.return_value = [{'type': 'function_call', 'name': 'create_ticket', 'arguments': json.dumps(args)}]
    status, _ = send(action(draft))
    assert status == (400 if 'title' in change or type(args['draftVersion']) is not int else 409)
    assert api.rows() == []


def test_foreign_draft_under_own_conversation_is_403(api, chat):
    send, _ = chat
    _, own = send({'message': '自己的草稿'})
    _, foreign = send({'message': '他人的草稿'}, 'bob')
    assert send({**action(foreign), 'conversationId': own['conversationId']})[0] == 403
    assert api.rows() == []


def test_creation_tool_schema_only_accepts_draft_reference():
    from ticket_agent import CREATE_TICKET_TOOL
    schema = CREATE_TICKET_TOOL['parameters']
    assert CREATE_TICKET_TOOL['name'] == 'create_ticket'
    assert schema['properties'] == {'draftId': {'type': 'string'}, 'draftVersion': {'type': 'integer', 'minimum': 1}}
    assert set(schema['required']) == {'draftId', 'draftVersion'}
    assert schema['additionalProperties'] is False


@pytest.mark.parametrize('changed,status', [({'action': 'cancel'}, 409),
                                          ({'draft_id': 'other'}, 409),
                                          ({'draft_version': 2}, 409),
                                          ({'role': 'IT'}, 403),
                                          ({'employee_id': ''}, 401)])
def test_executor_rechecks_trusted_context_without_writing(api, chat, ticket_database, changed, status):
    from dataclasses import replace
    from agent_conversations import ChatError, CreateTicketContext, execute_create_ticket
    from ticket_app import connect, create_ticket_record

    send, _ = chat
    _, draft = send({'message': '报修'})
    request = action(draft)
    context = CreateTicketContext('E001', request['conversationId'], 'confirm', request['draftId'], 1, 'EMPLOYEE')
    with closing(connect(ticket_database)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        with pytest.raises(ChatError) as error:
            execute_create_ticket(db, replace(context, **changed),
                                  {'draftId': request['draftId'], 'draftVersion': 1}, create_ticket_record)
        assert error.value.status == status
    assert api.rows() == []


def test_confirmation_model_failure_leaves_draft_unsubmitted(api, chat, ticket_database):
    send, model = chat
    _, draft = send({'message': '报修'})
    model.side_effect = TimeoutError('provider failed')
    assert send(action(draft))[0] == 503
    assert api.rows() == []
    with closing(sqlite3.connect(ticket_database)) as db:
        assert db.execute('SELECT status FROM agent_drafts').fetchone()[0] == 'AWAITING_CONFIRMATION'
