import json
import subprocess
import sys

import pytest

from scripts import checks


def read_check_report(root):
    files = list((root / 'outputs' / 'engineering' / 'ENG-001').glob('checks-*.json'))
    assert len(files) == 1
    return json.loads(files[0].read_text(encoding='utf-8'))


def test_core_checks_run_all_stages_and_isolate_settings(ticket_database, monkeypatch):
    root = ticket_database.parent
    (root / 'static').mkdir()
    (root / 'static' / 'example.js').write_text('const example = 1;', encoding='utf-8')
    monkeypatch.setattr(checks, 'ROOT', root)
    monkeypatch.setenv('OPENAI_API_KEY', 'test-key')
    monkeypatch.setenv('TICKET_DATABASE', 'daily-database-placeholder')
    invoked = []

    def successful_run(command, *, cwd, env, check):
        assert cwd == root
        assert 'OPENAI_API_KEY' not in env and 'TICKET_DATABASE' not in env
        assert env['PYTHONUTF8'] == '1'
        assert check is False
        invoked.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(checks.subprocess, 'run', successful_run)
    assert checks.main(['--suite', 'core']) == 0
    report = read_check_report(root)
    assert report['passed'] is True and report['notRun'] == []
    assert ['node', '--check', 'static/example.js'] in invoked
    assert invoked[-1] == [sys.executable, '-m', 'pytest', '-q']
    assert all(command[0] in (sys.executable, 'node') for command in invoked)


def test_failed_stage_stops_later_checks_and_reports_failure(ticket_database, monkeypatch):
    root = ticket_database.parent
    monkeypatch.setattr(checks, 'ROOT', root)
    invoked = []

    def failing_run(command, **kwargs):
        invoked.append(command)
        return subprocess.CompletedProcess(command, 42)

    monkeypatch.setattr(checks.subprocess, 'run', failing_run)
    assert checks.main(['--suite', 'core']) == 1
    report = read_check_report(root)
    assert report['passed'] is False
    assert len(invoked) == 1
    assert report['checks'][0]['returnCode'] == 42
    assert 'backend-regression' in report['notRun']


def test_missing_executable_fails_and_preserves_report(ticket_database, monkeypatch):
    root = ticket_database.parent
    monkeypatch.setattr(checks, 'ROOT', root)

    def missing_run(command, **kwargs):
        raise FileNotFoundError('missing test executable')

    monkeypatch.setattr(checks.subprocess, 'run', missing_run)
    assert checks.main(['--suite', 'core']) == 1
    report = read_check_report(root)
    assert report['passed'] is False
    assert report['checks'][0]['errorType'] == 'FileNotFoundError'
    assert report['notRun']


def test_acceptance_plan_explicitly_uses_mock_model():
    commands = checks.commands_for_suite('acceptance')
    assert commands == [
        ('startup-migration-restart', [sys.executable, 'scripts/v1_acceptance.py', '--mock-model']),
        ('browser-smoke', [sys.executable, 'scripts/browser_smoke.py']),
    ]


def test_acceptance_rejects_unsupported_platform(monkeypatch):
    monkeypatch.setattr(checks.sys, 'platform', 'linux')
    with pytest.raises(SystemExit) as result:
        checks.main(['--suite', 'acceptance'])
    assert result.value.code == 2
