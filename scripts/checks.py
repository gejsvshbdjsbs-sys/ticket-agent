"""Run the same credential-free checks locally and in GitHub Actions."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import uuid


ROOT = Path(__file__).resolve().parents[1]
ISOLATED_SETTINGS = (
    'TICKET_DATABASE', 'TICKET_DEMO_PASSWORD', 'TICKET_TOKEN_TTL_SECONDS',
    'AGENT_PROVIDER', 'OPENAI_API_KEY', 'OPENAI_MODEL',
    'DEEPSEEK_API_KEY', 'DEEPSEEK_MODEL',
)


def commands_for_suite(suite):
    commands = []
    if suite in ('core', 'all'):
        commands.extend([
            ('dependencies', [sys.executable, '-m', 'pip', 'check']),
            ('python-syntax', [sys.executable, '-m', 'compileall', '-q',
                               'ticket_app.py', 'ticket_agent.py',
                               'agent_conversations.py', 'knowledge.py', 'scripts', 'tests']),
            ('javascript-runtime', ['node', '--version']),
        ])
        for path in sorted((ROOT / 'static').rglob('*.js')):
            relative = path.relative_to(ROOT).as_posix()
            commands.append(('javascript/' + relative, ['node', '--check', relative]))
        commands.append(('backend-regression', [sys.executable, '-m', 'pytest', '-q']))
    if suite in ('acceptance', 'all'):
        commands.extend([
            ('startup-migration-restart', [sys.executable, 'scripts/v1_acceptance.py', '--mock-model']),
            ('browser-smoke', [sys.executable, 'scripts/browser_smoke.py']),
        ])
    return commands


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--suite', choices=('core', 'acceptance', 'all'), default='core')
    args = parser.parse_args(argv)
    if args.suite in ('acceptance', 'all') and sys.platform != 'win32':
        parser.error('The existing startup and browser acceptance suite targets Windows.')

    environment = os.environ.copy()
    for name in ISOLATED_SETTINGS:
        environment.pop(name, None)
    environment['PYTHONUTF8'] = '1'

    commands = commands_for_suite(args.suite)
    report = {
        'task': 'ENG-001',
        'suite': args.suite,
        'modelMode': 'controlled test doubles',
        'python': sys.version.split()[0],
        'platform': platform.platform(),
        'startedAt': datetime.now(timezone.utc).isoformat(),
        'checks': [],
        'passed': False,
    }
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    output = ROOT / 'outputs' / 'engineering' / 'ENG-001'
    output.mkdir(parents=True, exist_ok=True)
    report_path = output / ('checks-' + stamp + '-' + uuid.uuid4().hex[:8] + '.json')

    try:
        for name, command in commands:
            print('\nCHECK ' + name, flush=True)
            started = time.monotonic()
            item = {'name': name, 'command': command, 'passed': False}
            try:
                result = subprocess.run(command, cwd=ROOT, env=environment, check=False)
                item['returnCode'] = result.returncode
                item['passed'] = result.returncode == 0
            except OSError as error:
                item['errorType'] = type(error).__name__
                item['detail'] = str(error)
            item['seconds'] = round(time.monotonic() - started, 3)
            report['checks'].append(item)
            if not item['passed']:
                break
        report['passed'] = len(report['checks']) == len(commands) and all(
            item['passed'] for item in report['checks'])
    finally:
        report['finishedAt'] = datetime.now(timezone.utc).isoformat()
        report['notRun'] = [name for name, _ in commands[len(report['checks']):]]
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print('\nChecks ' + ('PASS' if report['passed'] else 'FAIL'), flush=True)
        print('Report: ' + str(report_path), flush=True)
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
