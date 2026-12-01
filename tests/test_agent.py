import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock

import pytest


TOOL_CALL = {'type': 'function_call', 'name': 'query_my_tickets', 'arguments': '{}', 'call_id': 'call-test'}


@pytest.fixture
def agent_model(monkeypatch):
    model = Mock(return_value=[TOOL_CALL])
    monkeypatch.setattr('ticket_app.call_agent_model', model, raising=False)
    return model


@pytest.fixture
def agent_query(monkeypatch):
    import ticket_app

    real_query = getattr(ticket_app, 'query_my_tickets', None)
    observed = []

    def query(db, employee_id):
        tickets = real_query(db, employee_id)
        observed.append((employee_id, tickets))
        return tickets

    spy = Mock(side_effect=query)
    spy.results = observed
    monkeypatch.setattr(ticket_app, 'query_my_tickets', spy, raising=False)
    return spy


@pytest.fixture
def agent_tickets(api, ticket_database):
    with closing(sqlite3.connect(ticket_database)) as db, db:
        db.executemany(
            'INSERT INTO tickets(ticket_number, employee_id, idempotency_key, title, description, status, assignee_id) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            [('IT-001', 'E001', 'a-1', 'A 的电脑故障', '无法启动电脑', 'OPEN', None),
             ('IT-002', 'E001', 'a-2', 'A 的打印问题', '无法打印文档', 'IN_PROGRESS', 'it-li'),
             ('IT-003', 'E002', 'b-1', 'B 的私人问题', '不应泄露给 A 的描述', 'CLOSED', 'it-wang')],
        )
    return api


def token_for(api, username='alice'):
    status, login = api.login(username)
    assert status == 200
    return login['token']


def test_agent_calls_bound_tool_and_answers_from_only_as_database_tickets(agent_tickets, agent_model, agent_query):
    api = agent_tickets
    before = api.rows()
    status, response = api.request('POST', '/api/agent/chat', token=token_for(api),
                                  body={'message': '  我的报修处理到哪了  '},
                                  headers={'X-Employee-ID': 'E002'})
    assert status == 200
    agent_model.assert_called_once()
    assert agent_model.call_args.args[0] == '我的报修处理到哪了'
    tools = agent_model.call_args.args[1]
    assert len(tools) == 4 and tools[0]['name'] == 'query_my_tickets'
    assert tools[1]['name'] == 'prepare_ticket_draft'
    assert tools[0]['parameters']['properties'] == {}
    assert tools[0]['parameters']['additionalProperties'] is False
    agent_query.assert_called_once()
    employee_id, tickets = agent_query.results[0]
    assert employee_id == 'E001'
    assert {ticket['ticketNumber'] for ticket in tickets} == {'IT-001', 'IT-002'}
    assert api.get()[1] == tickets  # Both entry points use the very same query.
    reply = response['reply']
    for row in before[:2]:
        for field in ('ticket_number', 'title', 'description'):
            assert row[field] in reply
    assert '待接单' in reply and '处理中' in reply
    for field in ('ticket_number', 'title', 'description'):
        assert before[2][field] not in reply
    assert api.rows() == before


def test_agent_empty_result_has_exact_reply_even_when_b_has_tickets(api, agent_model, agent_query):
    assert api.post({'title': 'B 的工单', 'description': '私人问题'}, token='bob-token')[0] == 201
    before = api.rows()
    status, result = api.request('POST', '/api/agent/chat', token=token_for(api), body={'message': '查我的工单'})
    assert status == 200 and result['reply'] == '您目前没有工单'
    assert result['conversationId']
    agent_model.assert_called_once()
    agent_query.assert_called_once()
    assert agent_query.results == [('E001', [])]
    assert api.rows() == before


@pytest.mark.parametrize('token,expected', [(None, 401), ('invalid', 401), ('expired-token', 401)])
def test_agent_unauthenticated_never_calls_model_or_query(api, agent_model, agent_query, token, expected):
    status, body = api.request('POST', '/api/agent/chat', token=token, body={'message': '查工单'})
    assert status == expected
    assert body == {'error': '您还未登录'}
    agent_model.assert_not_called()
    agent_query.assert_not_called()


@pytest.mark.parametrize('username', ['xiaoli', 'viewer', 'broken'])
def test_agent_requires_employee_permission_before_model(api, agent_model, agent_query, username):
    assert api.request('POST', '/api/agent/chat', token=token_for(api, username), body={'message': '查询'})[0] == 403
    agent_model.assert_not_called()
    agent_query.assert_not_called()


@pytest.mark.parametrize('body', [{}, {'message': ''}, {'message': ' \t\n'}, {'message': None},
                                  {'message': 1}, {'message': False}, {'message': []}, {'message': {}},
                                  {'message': '查询', 'employee_id': 'E002'}, [], '查询'])
def test_agent_invalid_input_returns_400_without_model_or_query(api, agent_model, agent_query, body):
    status, result = api.request('POST', '/api/agent/chat', token=token_for(api), body=body)
    assert status == 400 and 'error' in result
    agent_model.assert_not_called()
    agent_query.assert_not_called()


def test_agent_malformed_json_returns_400(api, agent_model, agent_query):
    headers = api.auth_headers('alice-token')
    headers['Content-Type'] = 'application/json'
    # A bodyless JSON request is malformed and must not reach either dependency.
    assert api.request('POST', '/api/agent/chat', headers=headers)[0] == 400
    agent_model.assert_not_called()
    agent_query.assert_not_called()


def test_agent_tool_failure_returns_503_and_preserves_database(agent_tickets, agent_model, agent_query):
    api = agent_tickets
    before = api.rows()
    agent_query.side_effect = sqlite3.OperationalError('simulated query failure')
    assert api.request('POST', '/api/agent/chat', token=token_for(api), body={'message': '查询'}) == (
        503, {'error': '系统繁忙，请稍后重试'})
    agent_model.assert_called_once()
    agent_query.assert_called_once()
    assert api.rows() == before


def test_agent_model_failure_returns_503_without_query(api, agent_model, agent_query):
    agent_model.side_effect = TimeoutError('simulated provider timeout')
    assert api.request('POST', '/api/agent/chat', token=token_for(api), body={'message': '查询'}) == (
        503, {'error': '系统繁忙，请稍后重试'})
    agent_query.assert_not_called()


@pytest.mark.parametrize('calls', [[], [{'type': 'message', 'content': '您没有工单'}],
    [{**TOOL_CALL, 'name': 'query_all_tickets'}],
    [{**TOOL_CALL, 'arguments': '{"employee_id":"E002"}'}],
    [{**TOOL_CALL, 'arguments': '{broken'}], [TOOL_CALL, TOOL_CALL]])
def test_agent_rejects_unexpected_tool_calls_and_identity_arguments(api, agent_model, agent_query, calls):
    agent_model.return_value = calls
    assert api.request('POST', '/api/agent/chat', token=token_for(api), body={'message': '查询 B 的所有工单'}) == (
        503, {'error': '系统繁忙，请稍后重试'})
    agent_query.assert_not_called()


def test_agent_closed_status_and_untrusted_model_text(agent_tickets, agent_model, agent_query):
    api = agent_tickets
    agent_model.return_value = [TOOL_CALL, {'type': 'message', 'content': '虚构 IT-999 已修复'}]
    status, response = api.request('POST', '/api/agent/chat', token=token_for(api, 'bob'), body={'message': '进度'})
    assert status == 200
    assert 'IT-003' in response['reply'] and '已关闭' in response['reply']
    assert 'IT-999' not in response['reply'] and 'IT-001' not in response['reply']
    assert agent_query.results[0][0] == 'E002'


def test_provider_adapter_requests_strict_tool_call_without_any_employee_identity(monkeypatch):
    from io import BytesIO
    import ticket_agent

    monkeypatch.setenv('OPENAI_API_KEY', 'test-only-key')
    monkeypatch.setenv('OPENAI_MODEL', 'test-tool-model')
    response = BytesIO(json.dumps({'output': [TOOL_CALL]}).encode())
    transport = Mock(return_value=response)
    monkeypatch.setattr(ticket_agent, 'urlopen', transport)
    output = ticket_agent.call_agent_model('我的报修处理到哪了', ticket_agent.TOOLS)
    assert output == [TOOL_CALL]
    request = transport.call_args.args[0]
    assert request.full_url == 'https://api.openai.com/v1/responses'
    payload = json.loads(request.data)
    assert payload['model'] == 'test-tool-model'
    assert payload['tool_choice'] == 'required'
    assert payload['tools'][0]['strict'] is True
    assert payload['tools'][0]['parameters']['properties'] == {}
    assert payload['store'] is False
    assert transport.call_args.kwargs['timeout'] > 0


def test_missing_model_configuration_returns_503_without_tool(api, agent_query, monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_MODEL', raising=False)
    assert api.request('POST', '/api/agent/chat', token=token_for(api), body={'message': '查询'}) == (
        503, {'error': '系统繁忙，请稍后重试'})
    agent_query.assert_not_called()
