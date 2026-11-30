import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='PowerShell startup is verified on Windows')


def load_config(path, assertion, override=False):
    script = str(ROOT / 'scripts/Load-Env.ps1').replace("'", "''")
    env_path = str(path).replace("'", "''")
    command = f". '{script}' -Path '{env_path}' " + ('-Override; ' if override else '; ') + assertion
    return subprocess.run(['powershell','-NoProfile','-ExecutionPolicy','Bypass','-Command',command],capture_output=True,text=True)


def test_env_loader_is_literal_and_preserves_process_priority(ticket_database,monkeypatch):
    config = ticket_database.parent / '.env'
    config.write_text('# comment\nV1_EXISTING=file-value\nV1_LITERAL="literal#value=with spaces"\nV1_BLANK=\n',encoding='utf-8')
    monkeypatch.setenv('V1_EXISTING','process-value')
    result = load_config(config,"if ($env:V1_EXISTING -ne 'process-value' -or $env:V1_LITERAL -ne 'literal#value=with spaces') { exit 2 }")
    assert result.returncode == 0
    assert 'literal#value' not in result.stdout and 'file-value' not in result.stdout
    result = load_config(config,"if ($env:V1_EXISTING -ne 'file-value') { exit 3 }",True)
    assert result.returncode == 0


def test_bad_env_is_rejected_without_echoing_values_or_partially_loading(ticket_database):
    config=ticket_database.parent/'.env'
    config.write_text('V1_NEW=private-placeholder\nthis is not a setting\n',encoding='utf-8')
    result=load_config(config,'')
    assert result.returncode != 0
    assert 'private-placeholder' not in result.stdout+result.stderr
    config.write_text('V1_NEW=one\nV1_NEW=two\n',encoding='utf-8')
    assert load_config(config,'').returncode != 0
