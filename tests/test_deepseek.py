from io import BytesIO
import json
from unittest.mock import Mock

import ticket_agent


def test_deepseek_uses_flash_without_thinking_and_preserves_tool_contract(monkeypatch):
    monkeypatch.setenv('AGENT_PROVIDER', 'deepseek')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'test-only-secret')
    monkeypatch.delenv('DEEPSEEK_MODEL', raising=False)
    output = [{'type': 'function_call', 'name': 'create_ticket', 'arguments': '{"draftId":"d1","draftVersion":1}'}]
    transport = Mock(return_value=BytesIO(json.dumps({'output': output}).encode()))
    monkeypatch.setattr(ticket_agent, 'urlopen', transport)
    assert ticket_agent.call_agent_model('confirmed', [ticket_agent.CREATE_TICKET_TOOL]) == output
    request = transport.call_args.args[0]
    assert request.full_url == 'https://api.deepseek.com/responses'
    payload = json.loads(request.data)
    assert payload['model'] == 'deepseek-flash'
    assert payload['reasoning'] == {'effort': 'none'}
    assert payload['max_output_tokens'] == 1024
    assert payload['tool_choice'] == {'type': 'function', 'name': 'create_ticket'}
    assert payload['tools'] == [ticket_agent.CREATE_TICKET_TOOL]
