"""Six-step HTTP/database acceptance. Default: real model; --mock-model is explicit."""
import argparse
import getpass
from contextlib import closing
import json
import logging
import os
import re
import subprocess
from pathlib import Path
import sys
import threading
import uuid
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import ticket_app
from ticket_agent import model_settings


class AcceptanceFailure(Exception):
    pass


class Redactor:
    def __init__(self, secrets=()):
        self.secrets = {value for value in secrets if value}

    def clean(self, value):
        if isinstance(value, dict):
            return {key: ('***' if any(part in key.lower() for part in
                    ('password', 'token', 'authorization', 'cookie', 'api_key'))
                    else self.clean(item)) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.clean(item) for item in value]
        if isinstance(value, str):
            for secret in sorted(self.secrets, key=len, reverse=True):
                value = value.replace(secret, '***')
            # Some providers echo only a key suffix instead of the full secret.
            value = re.sub(r'(?i)(api\s*key\s*[:=]\s*)[^\s"\x27,}]+', r'\1***', value)
        return value


def mock_model(message, tools):
    """Only the external model is replaced. All tools/HTTP/DB writes stay real."""
    if len(tools) == 1 and tools[0]['name'] == 'create_ticket':
        confirmed = json.loads(message)
        name, args = 'create_ticket', {key: confirmed[key] for key in ('draftId', 'draftVersion')}
    else:
        try:
            current = json.loads(message)['message']
        except (ValueError, TypeError, KeyError):
            current = message
        if current == 'VPN连接失败，提示连接超时。':
            name, args = 'prepare_ticket_draft', {'title': 'VPN连接失败', 'description': current}
        elif '修改' in current:
            name, args = 'prepare_ticket_draft', {'title':'VPN 连接超时报修',
                                                 'description':'VPN 连接超时，重启客户端后仍无法连接。'}
        else:
            name, args = 'query_my_tickets', {}
    return [{'type': 'function_call', 'name': name, 'arguments': json.dumps(args, ensure_ascii=False),
             'call_id': 'acceptance-' + uuid.uuid4().hex}]


class Acceptance:
    def __init__(self, base, database, redactor):
        self.base, self.database, self.redactor = base.rstrip('/'), database, redactor
        self.steps = []
        self.current = None

    def begin(self, name):
        self.current = {'step': name, 'requests': [], 'checks': [], 'passed': False}
        self.steps.append(self.current)

    def expect(self, condition, expected, actual):
        self.current['checks'].append({'expected': expected, 'actual': actual, 'passed': bool(condition)})
        if not condition:
            raise AcceptanceFailure(expected)

    def finish(self):
        self.current['passed'] = True
        print('PASS ' + self.current['step'])

    def http(self, method, path, expected_status, token=None, body=None):
        headers = {}
        if token:
            headers['Authorization'] = f'Bearer {token}'
        data = None
        if body is not None:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        item = {'request': {'method': method, 'url': self.base + path, 'headers': headers, 'json': body},
                'expected': {'status': expected_status}}
        self.current['requests'].append(item)
        req = Request(self.base + path, data=data, headers=headers, method=method)
        try:
            response = urlopen(req, timeout=40)
        except HTTPError as error:
            response = error
        except Exception as error:
            item['response'] = {'status': None, 'error': str(error)}
            raise
        with response:
            text = response.read().decode('utf-8', errors='replace')
            try:
                result = json.loads(text)
            except ValueError:
                result = text
            item['response'] = {'status': response.status, 'body': result}
            if isinstance(result, dict) and isinstance(result.get('token'), str):
                self.redactor.secrets.add(result['token'])
            self.expect(response.status == expected_status,
                        f'{method} {path} returns HTTP {expected_status}', item['response'])
            list_paths = {'/api/it/tickets/pending','/api/it/tickets/assigned','/api/tickets','/api/agent/conversations'}
            kind = list if method == 'GET' and path.split('?')[0] in list_paths else dict
            self.expect(isinstance(result, kind), f'{method} {path} returns a JSON {kind.__name__}', result)
            return result

    def fields(self, value, keys, label):
        self.expect(isinstance(value, dict) and set(keys) <= set(value),
                    label + ' contains fields ' + ', '.join(keys), value)

    def rows(self, sql, params=()):
        with closing(ticket_app.connect(self.database)) as db:
            rows = [dict(row) for row in db.execute(sql, params)]
        self.current['checks'].append({'databaseQuery': sql, 'parameters': params, 'actual': rows})
        return rows

    def count(self):
        return self.rows('SELECT COUNT(*) AS count FROM tickets')[0]['count']

    def ticket(self, number):
        rows = self.rows('SELECT * FROM tickets WHERE ticket_number = ?', (number,))
        self.expect(len(rows) == 1, 'exactly one row matches this run ticketNumber', rows)
        return rows[0]

    def verify_ticket(self, number, title, description, employee_id, status, assignee_id):
        row = self.ticket(number)
        expected = {'ticket_number': number, 'title': title, 'description': description,
                    'employee_id': employee_id, 'status': status, 'assignee_id': assignee_id}
        self.expect(all(row[key] == value for key, value in expected.items()),
                    'database ticket matches ' + json.dumps(expected, ensure_ascii=False), row)
        return row

    def agent_query(self, token, cid, number, state, label):
        before = self.rows('SELECT COALESCE(MAX(id), 0) AS id FROM agent_messages')[0]['id']
        result = self.http('POST', '/api/agent/chat', 200, token,
                           {'message': '查询我自己的工单处理进度', 'conversationId': cid})
        self.expect(result.get('conversationId') == cid, 'query belongs to this conversation', result)
        reply = result.get('reply', '')
        # Match the status in this ticket's paragraph, not any other ticket's status.
        paragraphs = [part for part in reply.split('\n\n') if number in part]
        self.expect(len(paragraphs) == 1 and label in paragraphs[0],
                    f'reply contains this ticketNumber with status {label}', reply)
        tool_rows = self.rows('SELECT content FROM agent_messages WHERE conversation_id = ? '
                              "AND role = 'tool' AND tool_name = 'query_my_tickets' AND id > ? ORDER BY id",
                              (cid, before))
        self.expect(len(tool_rows) == 1, 'this request executed query_my_tickets exactly once', tool_rows)
        tools = json.loads(tool_rows[0]['content'])
        matches = [row for row in tools if row['ticketNumber'] == number]
        saved = self.ticket(number)
        expected = {'ticketNumber': number, 'title': saved['title'],
                    'description': saved['description'], 'status': saved['status']}
        self.expect(matches == [expected] and saved['status'] == state,
                    'tool result for this ticket exactly matches database', matches)
        self.expect(all(row['employee_id'] == saved['employee_id'] for row in
                        self.rows('SELECT employee_id FROM tickets WHERE ticket_number IN (' +
                                  ','.join('?' for _ in tools) + ')', tuple(t['ticketNumber'] for t in tools))),
                    'all tool results belong to A', tools)

    def run(self, employee_password, it_password):
        self.begin('0. login and baseline')
        a = self.http('POST', '/api/auth/login', 200, body={'username': 'alice', 'password': employee_password})
        li = self.http('POST', '/api/auth/login', 200, body={'username': 'xiaoli', 'password': it_password})
        for value in (a, li):
            self.fields(value, ['user', 'token'], 'login response')
            self.fields(value['user'], ['id', 'role', 'employeeId'], 'login identity')
        self.expect(a['user']['role'] == 'EMPLOYEE' and li['user']['role'] == 'IT',
                    'A is EMPLOYEE and Li is IT', [a['user'], li['user']])
        baseline = self.count()
        self.finish()
        self.begin('1. draft; zero new tickets')
        draft_response = self.http('POST', '/api/agent/chat', 200, a['token'],
                                   {'message': 'VPN连接失败，提示连接超时。'})
        self.fields(draft_response, ['conversationId', 'draft', 'reply'], 'draft response')
        draft = draft_response['draft']
        self.fields(draft, ['draftId', 'version', 'title', 'description', 'status'], 'saved draft reference')
        cid, did, version = draft_response['conversationId'], draft['draftId'], draft['version']
        title, description = draft['title'], draft['description']
        self.expect(isinstance(cid, str) and bool(cid) and isinstance(did, str) and bool(did)
                    and type(version) is int and version > 0, 'conversation/draft identifiers and version are valid', draft)
        self.expect(isinstance(title, str) and bool(title.strip()) and isinstance(description, str)
                    and bool(description.strip()) and draft['status'] == 'AWAITING_CONFIRMATION'
                    and title in draft_response['reply'] and description in draft_response['reply'],
                    'Agent displays a complete saved draft awaiting confirmation', draft_response)
        self.expect(self.count() == baseline, 'draft creates zero tickets', self.count() - baseline)
        confirmation = {'action': 'confirm', 'conversationId': cid, 'draftId': did, 'draftVersion': version}
        self.finish()
        self.begin('2. confirm; one new OPEN ticket')
        result = self.http('POST', '/api/agent/chat', 201, a['token'], confirmation)
        self.fields(result, ['ticket'], 'confirmation response')
        ticket = result['ticket']
        self.fields(ticket, ['ticketNumber', 'title', 'description', 'status', 'created'], 'created ticket')
        number = ticket['ticketNumber']
        self.expect(isinstance(number, str) and bool(number) and ticket == {
            'created': True, 'ticketNumber': number, 'title': title, 'description': description, 'status': 'OPEN'},
            'created result uses real ticket number and confirmed draft content', ticket)
        initial_row = self.verify_ticket(number, title, description, a['user']['employeeId'], 'OPEN', None)
        self.expect(self.count() - baseline == 1, 'cumulative new ticket count is 1', self.count() - baseline)
        saved_drafts = self.rows('SELECT * FROM agent_drafts WHERE conversation_id = ? AND draft_id = ? AND version = ?', (cid, did, version))
        self.expect(len(saved_drafts) == 1 and saved_drafts[0]['status'] == 'SUBMITTED'
                    and saved_drafts[0]['ticket_number'] == number and saved_drafts[0]['title'] == title
                    and saved_drafts[0]['description'] == description,
                    'saved draft is SUBMITTED and references this ticket', saved_drafts)
        self.finish()
        self.begin('3. repeat confirmation; zero additional tickets')
        before_repeat = self.count()
        replay = self.http('POST', '/api/agent/chat', 200, a['token'], confirmation)
        self.expect(replay['ticket'] == {**ticket, 'created': False}, 'replay returns same ticket with created=false', replay)
        self.expect(self.count() == before_repeat and self.count() - baseline == 1,
                    'repeat delta 0; cumulative delta 1', self.count() - baseline)
        self.finish()
        self.begin('4. pending list and claim')
        pending = self.http('GET', '/api/it/tickets/pending', 200, li['token'])
        self.expect(isinstance(pending, list) and [row for row in pending if row['ticketNumber'] == number] == [
            {'ticketNumber': number, 'title': title, 'description': description}], 'pending contains this ticket exactly once', pending)
        claimed = self.http('POST', f'/api/tickets/{number}/claim', 200, li['token'])
        self.expect(claimed == {'ticketNumber': number, 'title': title, 'status': 'IN_PROGRESS'}, 'claim returns IN_PROGRESS', claimed)
        self.verify_ticket(number, title, description, a['user']['employeeId'], 'IN_PROGRESS', li['user']['id'])
        pending = self.http('GET', '/api/it/tickets/pending', 200, li['token'])
        self.expect(all(row['ticketNumber'] != number for row in pending), 'claimed ticket is removed from pending', pending)
        self.finish()
        self.begin('5. Agent query reports processing')
        self.agent_query(a['token'], cid, number, 'IN_PROGRESS', '处理中')
        self.finish()
        self.begin('6. close and Agent query; still one ticket')
        closed = self.http('POST', f'/api/tickets/{number}/close', 200, li['token'])
        self.expect(closed == {'ticketNumber': number, 'title': title, 'status': 'CLOSED'}, 'close returns CLOSED', closed)
        self.agent_query(a['token'], cid, number, 'CLOSED', '已关闭')
        final_row = self.verify_ticket(number, title, description, a['user']['employeeId'], 'CLOSED', li['user']['id'])
        self.expect(final_row['id'] == initial_row['id'], 'same database row throughout lifecycle', final_row['id'])
        self.expect(self.count() - baseline == 1, 'final cumulative ticket delta is exactly 1', self.count() - baseline)
        self.finish()
        return {'conversationId': cid, 'draftId': did, 'draftVersion': version, 'title': title,
                'description': description, 'ticketNumber': number, 'baseline': baseline,
                'finalCount': self.count(), 'newTickets': 1, 'finalStatus': final_row['status']}


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mock-model', action='store_true', help='Explicitly replace only the external model')
    parser.add_argument('--base-url', help='Optional existing service; requires --database for that same service')
    parser.add_argument('--database', type=Path, help='Database file; otherwise a new isolated run database')
    parser.add_argument('--provider', choices=['openai', 'deepseek'], help='Model provider for the local acceptance service')
    parser.add_argument('--key-stdin', action='store_true', help='Read API key from stdin without echo (automation only)')
    parser.add_argument('--prompt-api-key', action='store_true', help='Prompt for API key without echo')
    args = parser.parse_args(argv)
    if args.provider:
        os.environ['AGENT_PROVIDER'] = args.provider
    if args.key_stdin or args.prompt_api_key:
        if args.key_stdin and args.prompt_api_key:
            parser.error('Choose one key input mode')
        if args.base_url or args.mock_model:
            parser.error('Key input is only for the local real-model service')
        if args.key_stdin:
            print('Ready for API key on stdin (not echoed).', flush=True)
            key = sys.stdin.readline().strip()
        else:
            key = getpass.getpass('API key (hidden): ').strip()
        key_name = 'DEEPSEEK_API_KEY' if os.getenv('AGENT_PROVIDER') == 'deepseek' else 'OPENAI_API_KEY'
        os.environ[key_name] = key
    if args.base_url and (not args.database or args.mock_model):
        parser.error('--base-url requires --database and does not support --mock-model')
    output = ROOT / 'outputs' / 'backend-acceptance' / uuid.uuid4().hex
    output.mkdir(parents=True)
    database = args.database.resolve() if args.database else output / 'acceptance.sqlite3'
    employee_password = os.getenv('ACCEPTANCE_EMPLOYEE_PASSWORD', 'DemoPass!2026')
    it_password = os.getenv('ACCEPTANCE_IT_PASSWORD', 'DemoPass!2026')
    redactor = Redactor([employee_password, it_password, os.getenv('OPENAI_API_KEY'), os.getenv('DEEPSEEK_API_KEY')])
    report = {'mode': 'mock-model' if args.mock_model else 'live-model', 'database': str(database), 'passed': False}
    server = thread = runner = None
    original_model = ticket_app.call_agent_model
    original_logging = logging.getLogger('werkzeug').disabled, logging.getLogger('ticket_app').disabled
    try:
        if not args.mock_model and not args.base_url:
            provider, api_key, model, endpoint = model_settings()
            if api_key:
                redactor.secrets.add(api_key)
            report.update(provider=provider, model=model, modelCalls=[])
            if not api_key or not model:
                raise AcceptanceFailure('Configure model/key for the selected provider, or explicitly use --mock-model')
        base = args.base_url
        if not base:
            app = ticket_app.create_app(database)
            seed_env = os.environ.copy()
            seed_env['TICKET_DATABASE'] = str(database)
            # This standalone fixture uses its documented practice credentials;
            # do not let an unrelated interactive seed setting change them.
            seed_env.pop('TICKET_DEMO_PASSWORD', None)
            # Capture the existing CLI in a child process: console adapters must
            # never write its initial-password banner directly to a terminal.
            seeded = subprocess.run([sys.executable, '-m', 'flask', '--app', 'ticket_app:create_app', 'seed-demo-users'],
                                    cwd=Path(__file__).resolve().parents[1], env=seed_env,
                                    capture_output=True, text=True, encoding='utf-8', errors='replace',
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if seeded.returncode != 0:
                raise AcceptanceFailure('Demo account setup failed: ' + seeded.stdout + seeded.stderr)
            if args.mock_model:
                ticket_app.call_agent_model = mock_model
            else:
                def traced_model(message, tools):
                    call = {'provider': provider, 'model': model, 'passed': False}
                    report['modelCalls'].append(call)
                    try:
                        output = original_model(message, tools)
                        call.update(passed=True, toolNames=[item.get('name') for item in output if item.get('type') == 'function_call'])
                        return output
                    except HTTPError as error:
                        call.update(httpStatus=error.code, providerError=error.read(8192).decode('utf-8', errors='replace'))
                        raise
                    except Exception as error:
                        call.update(errorType=type(error).__name__, error=str(error))
                        raise
                ticket_app.call_agent_model = traced_model
            app.logger.disabled = True
            logging.getLogger('werkzeug').disabled = True
            server = make_server('127.0.0.1', 0, app, threaded=True)
            thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
            thread.start()
            base = f'http://127.0.0.1:{server.server_port}'
        runner = Acceptance(base, database, redactor)
        report['result'] = runner.run(employee_password, it_password)
        report['passed'] = True
    except Exception as error:
        report['failure'] = {'step': runner.current['step'] if runner and runner.current else 'setup',
                             'expected': str(error), 'errorType': type(error).__name__}
        if runner and runner.current:
            report['failure']['requests'] = runner.current['requests']
            report['failure']['checks'] = runner.current['checks']
        report['failure']['modelCalls'] = report.get('modelCalls', [])
        print(json.dumps(redactor.clean({'FAIL': report['failure']}), ensure_ascii=False, indent=2))
    finally:
        if server:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()
        ticket_app.call_agent_model = original_model
        logging.getLogger('werkzeug').disabled, logging.getLogger('ticket_app').disabled = original_logging
        report['steps'] = runner.steps if runner else []
        safe = redactor.clean(report)
        (output / 'report.json').write_text(json.dumps(safe, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(redactor.clean({'passed': report['passed'], 'mode': report['mode'],
                                    'result': report.get('result'), 'report': str(output / 'report.json')}),
                     ensure_ascii=False, indent=2))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
