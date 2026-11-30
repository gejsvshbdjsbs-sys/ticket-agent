import json

import pytest

import ticket_agent


@pytest.fixture
def local_settings(monkeypatch, ticket_database):
    path = ticket_database.parent / 'model.local.json'
    path.write_text(json.dumps({'provider': 'deepseek', 'model': 'deepseek-flash',
                                'api_key': 'local-test-key'}), encoding='utf-8')
    monkeypatch.setattr(ticket_agent, 'LOCAL_CONFIG_PATH', path)
    for name in ['AGENT_PROVIDER', 'DEEPSEEK_API_KEY', 'DEEPSEEK_MODEL', 'OPENAI_API_KEY', 'OPENAI_MODEL']:
        monkeypatch.delenv(name, raising=False)
    return path


def test_local_configuration_is_read_without_environment(local_settings):
    assert ticket_agent.model_settings() == (
        'deepseek', 'local-test-key', 'deepseek-flash', 'https://api.deepseek.com/responses')


def test_environment_overrides_local_credentials(local_settings, monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'override-test-key')
    monkeypatch.setenv('DEEPSEEK_MODEL', 'configured-model')
    assert ticket_agent.model_settings()[1:3] == ('override-test-key', 'configured-model')


def test_changing_provider_never_reuses_another_providers_key(local_settings, monkeypatch):
    monkeypatch.setenv('AGENT_PROVIDER', 'openai')
    assert ticket_agent.model_settings()[1:3] == (None, None)
