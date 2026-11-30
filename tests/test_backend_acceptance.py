import json

from scripts import backend_acceptance as acceptance


def test_acceptance_redacts_nested_headers_credentials_and_embedded_secrets():
    redact = acceptance.Redactor(['private-pass', 'private-token'])
    value = {'password': 'private-pass', 'nested': {'token': 'private-token',
             'Authorization': 'Bearer private-token'},
             'actual': 'unexpected private-pass / private-token', 'ticketNumber': 'TKT-REAL'}
    result = redact.clean(value)
    assert result == {'password': '***', 'nested': {'token': '***', 'Authorization': '***'},
                      'actual': 'unexpected *** / ***', 'ticketNumber': 'TKT-REAL'}
    assert redact.clean('Authentication failed, api key: ****1234 is invalid') == 'Authentication failed, api key: *** is invalid'


def test_acceptance_failure_reports_step_request_response_expectation_and_masks_secrets(ticket_database, monkeypatch, capsys):
    test_root = ticket_database.parent
    monkeypatch.setattr(acceptance, 'ROOT', test_root)
    # A malformed external tool response must fail the real draft API with 503.
    monkeypatch.setattr(acceptance, 'mock_model', lambda *args: [])
    assert acceptance.main(['--mock-model']) == 1
    reports = list(test_root.glob('outputs/backend-acceptance/*/report.json'))
    assert len(reports) == 1
    content = reports[0].read_text(encoding='utf-8')
    result = json.loads(content)
    failure = result['failure']
    assert failure['step'].startswith('1.')
    assert failure['requests'][-1]['request']['url'].endswith('/api/agent/chat')
    assert failure['requests'][-1]['response']['status'] == 503
    assert 'HTTP 200' in failure['expected']
    assert 'DemoPass!2026' not in content
    assert all(step['requests'][0]['request']['json']['password'] == '***'
               for step in result['steps'][:1])
    assert failure['requests'][-1]['request']['headers']['Authorization'] == '***'
    captured = capsys.readouterr().out
    assert 'DemoPass!2026' not in captured and '***' in captured
