"""Reproduce V1.0 initialization, legacy migration and real process restarts.

Uses the README PowerShell configuration/startup scripts and real HTTP/SQLite.
The model substitute is explicit; no API key or private local config is needed.
"""
import argparse
from contextlib import closing
import hashlib
import json
import logging
import os
from pathlib import Path
import platform
import secrets
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.backend_acceptance import Acceptance, Redactor, mock_model
from ticket_app import connect, create_app
from werkzeug.security import generate_password_hash


def ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def isolated_runtime():
    if sys.prefix != sys.base_prefix:
        return True
    # A Conda environment has equal prefix/base_prefix, unlike venv. Validate
    # its activation and metadata so reports do not mistake it for base.
    active=os.environ.get('CONDA_PREFIX')
    return bool(active and os.environ.get('CONDA_DEFAULT_ENV') not in (None,'base')
                and Path(active).resolve()==Path(sys.prefix).resolve()
                and Path(sys.prefix,'conda-meta').is_dir())


class Service:
    def __init__(self, env_file, output):
        self.env_file, self.output = env_file, output
        self.process = self.log = None
        self.count = 0
        self.pids = []
        self.modes = []

    def start(self, mock=True):
        self.count += 1
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            port = sock.getsockname()[1]
        self.log = (self.output / f'server-{self.count}.log').open('wb')
        command = ['powershell','-NoProfile','-ExecutionPolicy','Bypass','-File',str(ROOT/'scripts/Start.ps1'),
                   '-Python',sys.executable,'-Port',str(port),'-EnvFile',str(self.env_file)]
        if mock:
            command.append('-MockModel')
        self.modes.append('mock-model' if mock else 'normal-startup')
        self.process = subprocess.Popen(command,cwd=ROOT,env=clean_environment(),stdout=self.log,stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.pids.append(self.process.pid)
        base = f'http://127.0.0.1:{port}'
        deadline = time.monotonic()+25
        while time.monotonic()<deadline and self.process.poll() is None:
            try:
                with urlopen(base+'/api/auth/me',timeout=1):
                    raise RuntimeError('An unauthenticated readiness request must not succeed')
            except HTTPError as error:
                if error.code==401:
                    return base
            except (URLError,OSError):
                time.sleep(.1)
        raise RuntimeError('Acceptance service did not start; see its server log')

    def stop(self):
        if self.process is not None:
            if self.process.poll() is None:
                # Stop only this script's PowerShell process and its owned Python
                # child. Terminating just PowerShell would leave Flask running.
                result=subprocess.run(['taskkill','/PID',str(self.process.pid),'/T','/F'],
                                      capture_output=True,text=True,errors='replace',
                                      creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                if result.returncode and self.process.poll() is None:
                    raise RuntimeError('Could not stop owned test service (process-control permission required): '+result.stderr.strip())
            self.process.wait(timeout=10)
            self.process=None
        if self.log:
            self.log.close(); self.log=None


def clean_environment():
    result=os.environ.copy()
    for name in ('TICKET_DATABASE','TICKET_DEMO_PASSWORD','TICKET_TOKEN_TTL_SECONDS',
                 'AGENT_PROVIDER','DEEPSEEK_API_KEY','DEEPSEEK_MODEL','OPENAI_API_KEY','OPENAI_MODEL'):
        result.pop(name,None)
    result['PYTHONIOENCODING']='utf-8'
    result['FLASK_SKIP_DOTENV']='1'
    return result


def configure(env_file,database,password):
    # An ignored, temporary .env is used so secrets never become report files.
    env_file.write_text(f'TICKET_DATABASE="{database}"\nTICKET_DEMO_PASSWORD="{password}"\n'
                        'TICKET_TOKEN_TTL_SECONDS=3600\nAGENT_PROVIDER=deepseek\nDEEPSEEK_MODEL=deepseek-flash\nDEEPSEEK_API_KEY=\n',encoding='utf-8')


def cli(command,env_file,redactor):
    text = f". {ps_quote(ROOT/'scripts/Load-Env.ps1')} -Path {ps_quote(env_file)}; & {ps_quote(sys.executable)} -m flask --app ticket_app:create_app {command}; exit $LASTEXITCODE"
    result = subprocess.run(['powershell','-NoProfile','-ExecutionPolicy','Bypass','-Command',text],cwd=ROOT,
                            env=clean_environment(),capture_output=True,text=True,encoding='utf-8',errors='replace',
                            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:
        raise RuntimeError(redactor.clean(result.stdout+result.stderr))
    return {'command':f'python -m flask --app ticket_app:create_app {command}',
            'exitCode':result.returncode,'output':redactor.clean(result.stdout.strip())}


def action(draft):
    return {'action':'confirm','conversationId':draft['conversationId'],
            'draftId':draft['draft']['draftId'],'draftVersion':draft['draft']['version']}


def prepare_legacy(database,password,token):
    with closing(sqlite3.connect(database)) as db,db:
        db.executescript("""
            CREATE TABLE users(id TEXT PRIMARY KEY,employee_id TEXT UNIQUE,role TEXT NOT NULL,username TEXT UNIQUE,password_hash TEXT);
            CREATE TABLE sessions(token_hash TEXT PRIMARY KEY,user_id TEXT REFERENCES users(id),expires_at REAL NOT NULL);
            CREATE TABLE tickets(id INTEGER PRIMARY KEY,ticket_number TEXT UNIQUE NOT NULL,employee_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,title TEXT NOT NULL,description TEXT NOT NULL,
                status TEXT CHECK(status IN ('OPEN','IN_PROGRESS','CLOSED')),assignee_id TEXT REFERENCES users(id),
                closed_at TEXT,UNIQUE(employee_id,idempotency_key));
            CREATE TABLE agent_conversations(id TEXT PRIMARY KEY,employee_id TEXT NOT NULL,revision INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE agent_messages(id INTEGER PRIMARY KEY,conversation_id TEXT REFERENCES agent_conversations(id),role TEXT,content TEXT,tool_name TEXT);
            CREATE TABLE agent_drafts(draft_id TEXT,version INTEGER,conversation_id TEXT REFERENCES agent_conversations(id),title TEXT,description TEXT,status TEXT,ticket_number TEXT REFERENCES tickets(ticket_number),PRIMARY KEY(draft_id,version));
        """)
        saved_hash=generate_password_hash(password)
        for name,eid,role in [('alice','E001','EMPLOYEE'),('bob','E002','EMPLOYEE'),('xiaoli','IT-LI','IT'),('xiaowang','IT-WANG','IT')]:
            db.execute('INSERT INTO users VALUES(?,?,?,?,?)',('legacy-'+name,eid,role,name,saved_hash))
        db.execute('INSERT INTO sessions VALUES(?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),'legacy-alice',time.time()+3600))
        db.execute("INSERT INTO tickets VALUES(42,'V1-LEGACY-CLOSED','E001','agent:legacy-draft:2','旧标题','旧描述','CLOSED','legacy-xiaoli','2025-01-01T00:00:00Z')")
        db.execute("INSERT INTO tickets VALUES(43,'V1-LEGACY-NULL','E001','old-null','旧记录','缺失结束时间','CLOSED','legacy-xiaoli',NULL)")
        db.executemany('INSERT INTO agent_conversations VALUES(?,?,?)',[
            ('legacy-conversation','E001',2),('legacy-pending','E001',1)])
        db.executemany('INSERT INTO agent_drafts VALUES(?,?,?,?,?,?,?)',[
            ('legacy-draft',1,'legacy-conversation','旧一版','旧描述','SUPERSEDED',None),
            ('legacy-draft',2,'legacy-conversation','旧标题','旧描述','SUBMITTED','V1-LEGACY-CLOSED'),
            ('legacy-pending-draft',1,'legacy-pending','待提交旧草稿','原始故障信息','AWAITING_CONFIRMATION',None)])
        db.executemany('INSERT INTO agent_messages(conversation_id,role,content) VALUES(?,?,?)',[
            ('legacy-conversation','user','员工历史原话'),
            ('legacy-conversation','assistant',json.dumps({'reply':'旧草稿已提交'},ensure_ascii=False)),
            ('legacy-pending','user','请保留这份待确认草稿')])


def verify(output):
    password=secrets.token_urlsafe(24)
    legacy_token=secrets.token_urlsafe(24)
    redactor=Redactor([password,legacy_token])
    report={'version':(ROOT/'VERSION').read_text().strip(),'mode':'mock-model',
            'python':platform.python_version(),'sqlite':sqlite3.sqlite_version,'platform':platform.platform(),
            'isolatedPython':isolated_runtime(),'pythonExecutable':sys.executable,
            'commands':[],'passed':False}
    runner=Acceptance('',output/'fresh.sqlite3',redactor)
    service=None
    try:
        with TemporaryDirectory(dir=ROOT/'.test-tmp',prefix='v1-config-') as directory:
            env_file=Path(directory)/'.env'
            configure(env_file,runner.database,password)
            service=Service(env_file,output)
            runner.begin('1. README configuration, fresh migration and demo initialization')
            for command in ('migrate-db','seed-demo-users','migrate-db'):
                report['commands'].append(cli(command,env_file,redactor))
            runner.base=service.start()
            logins={name:runner.http('POST','/api/auth/login',200,body={'username':name,'password':password})
                    for name in ('alice','bob','xiaoli','xiaowang')}
            a,li=logins['alice'],logins['xiaoli']
            runner.expect(a['user']['role']=='EMPLOYEE' and li['user']['role']=='IT','backend demo roles are correct',[a['user'],li['user']])
            runner.expect(runner.count()==0,'fresh database has no tickets',runner.count())
            runner.finish()

            runner.begin('2. create/edit a persistent draft without inserting a ticket')
            draft=runner.http('POST','/api/agent/chat',200,a['token'],{'message':'VPN连接失败，提示连接超时。'})
            revised=runner.http('POST','/api/agent/chat',200,a['token'],{'message':'修改：重启客户端后仍无法连接','conversationId':draft['conversationId']})
            runner.expect(revised['draft']['version']==draft['draft']['version']+1,'draft version advances',revised['draft'])
            runner.http('POST','/api/agent/chat',409,a['token'],action(draft))
            before=runner.http('GET','/api/agent/conversations/'+draft['conversationId'],200,a['token'])
            runner.expect(runner.count()==0,'drafts do not create tickets',runner.count())
            runner.finish()

            runner.begin('3. stop the process and restart; restore identity/messages/latest draft')
            service.stop(); runner.base=service.start()
            runner.http('GET','/api/auth/me',200,a['token'])
            restored=runner.http('GET','/api/agent/conversations/'+draft['conversationId'],200,a['token'])
            runner.expect(restored==before,'conversation and pending draft survive actual process restart',restored)
            runner.expect(len(set(service.pids))==2,'backend process tree was replaced',service.pids)
            runner.finish()

            runner.begin('4. confirm, claim, complete, query personal history and employee status')
            created=runner.http('POST','/api/agent/chat',201,a['token'],action(revised))
            number=created['ticket']['ticketNumber']
            title,description=revised['draft']['title'],revised['draft']['description']
            runner.verify_ticket(number,title,description,a['user']['employeeId'],'OPEN',None)
            runner.http('POST','/api/agent/chat',200,a['token'],action(revised))
            runner.http('POST',f'/api/tickets/{number}/claim',200,li['token'])
            completed=runner.http('POST',f'/api/tickets/{number}/complete',200,li['token'],{'resolutionSummary':'修复客户端配置并验证恢复正常'})
            runner.verify_ticket(number,title,description,a['user']['employeeId'],'COMPLETED',li['user']['id'])
            history=runner.http('GET','/api/it/tickets/history',200,li['token'])
            runner.expect(history['total']==1 and history['items'][0]['ticketNumber']==number,'completed record is in Li history',history)
            employee=runner.http('GET','/api/tickets',200,a['token'])
            runner.expect(len(employee)==1 and employee[0]['status']=='COMPLETED','employee sees persisted completion',employee)
            runner.agent_query(a['token'],draft['conversationId'],number,'COMPLETED','已完成')
            snapshot=runner.http('GET','/api/agent/conversations/'+draft['conversationId'],200,a['token'])
            runner.finish()

            runner.begin('5. restart completed service; replay draft and completion without duplicates')
            # Verify the normal README Flask startup too. Submitted-draft replay
            # never calls a model, so this stage requires no paid API credential.
            service.stop(); runner.base=service.start(mock=False)
            runner.expect(runner.http('GET','/api/agent/conversations/'+draft['conversationId'],200,a['token'])==snapshot,
                          'messages, draft version and ticket association survive restart',snapshot)
            runner.expect(runner.http('GET','/api/it/tickets/history',200,li['token'])==history,'history survives restart',history)
            replay=runner.http('POST','/api/agent/chat',200,a['token'],action(revised))
            runner.expect(replay['ticket']['ticketNumber']==number and replay['ticket']['status']=='COMPLETED','draft replay returns original current ticket',replay)
            again=runner.http('POST',f'/api/tickets/{number}/complete',200,li['token'],{'resolutionSummary':completed['resolutionSummary']})
            runner.expect(again==completed and runner.count()==1,'completion time/result is unchanged and exactly one ticket exists',again)
            runner.http('GET','/api/it/tickets/history',403,a['token'])
            runner.expect(runner.http('GET','/api/tickets',200,logins['bob']['token'])==[],'B sees only own tickets',[])
            report['fresh']={'database':str(runner.database),'conversationId':draft['conversationId'],
                             'draftId':revised['draft']['draftId'],'draftVersion':revised['draft']['version'],
                             'ticketNumber':number,'completedAt':completed['completedAt'],'ticketCount':runner.count(),
                             'serviceProcessIds':list(service.pids)}
            runner.finish(); service.stop()

            runner.begin('6. upgrade real legacy schema with CLOSED tickets, messages, drafts and foreign keys')
            runner.database=output/'legacy.sqlite3'
            prepare_legacy(runner.database,password,legacy_token)
            configure(env_file,runner.database,password)
            for command in ('migrate-db','seed-demo-users','migrate-db'):
                report['commands'].append(cli(command,env_file,redactor))
            runner.base=service.start()
            a=runner.http('POST','/api/auth/login',200,body={'username':'alice','password':password})
            li=runner.http('POST','/api/auth/login',200,body={'username':'xiaoli','password':password})
            runner.expect(a['user']['id']=='legacy-alice' and li['user']['id']=='legacy-xiaoli','legacy user IDs preserved',[a['user'],li['user']])
            runner.http('GET','/api/auth/me',200,legacy_token)
            old=runner.http('GET','/api/agent/conversations/legacy-conversation',200,a['token'])
            runner.expect([m['content'] for m in old['messages']]==['员工历史原话','旧草稿已提交']
                          and all(m['createdAt'] is None for m in old['messages']),
                          'legacy messages remain readable without invented timestamps',old)
            runner.expect(old['draft']['version']==2 and old['draft']['ticketNumber']=='V1-LEGACY-CLOSED','legacy submitted draft relationship preserved',old['draft'])
            old_ref={'action':'confirm','conversationId':'legacy-conversation','draftId':'legacy-draft','draftVersion':2}
            old_replay=runner.http('POST','/api/agent/chat',200,a['token'],old_ref)
            runner.expect(old_replay['ticket']['ticketNumber']=='V1-LEGACY-CLOSED' and old_replay['ticket']['status']=='CLOSED','legacy draft replay does not reopen old ticket',old_replay)
            history_old=runner.http('GET','/api/it/tickets/history',200,li['token'])
            runner.expect(history_old['total']==2 and history_old['items'][0]['closedAt']=='2025-01-01T00:00:00Z'
                          and history_old['items'][1]['closedAt'] is None,'preserve known closing time and missing history fields',history_old)
            runner.expect(runner.rows('PRAGMA foreign_key_check')==[],'migration preserves all foreign keys',[])
            runner.finish()

            runner.begin('7. use COMPLETED on upgraded data, restart and restore old/new history')
            pending=runner.http('GET','/api/agent/conversations/legacy-pending',200,a['token'])
            pending_response={'conversationId':'legacy-pending','draft':pending['draft']}
            new=runner.http('POST','/api/agent/chat',201,a['token'],action(pending_response))
            new_number=new['ticket']['ticketNumber']
            runner.http('POST',f'/api/tickets/{new_number}/claim',200,li['token'])
            new_done=runner.http('POST',f'/api/tickets/{new_number}/complete',200,li['token'],{'resolutionSummary':'升级后处理并验证成功'})
            new_history=runner.http('GET','/api/it/tickets/history',200,li['token'])
            runner.expect(new_history['total']==3 and new_history['items'][0]['ticketNumber']==new_number,'upgraded database supports new completion fields and sorts history',new_history)
            service.stop(); runner.base=service.start()
            runner.expect(runner.http('GET','/api/it/tickets/history',200,li['token'])==new_history,'upgraded old/new history survives process restart',new_history)
            replay=runner.http('POST','/api/agent/chat',200,a['token'],action(pending_response))
            runner.expect(replay['ticket']['ticketNumber']==new_number and runner.count()==3,'upgraded draft replay remains unique after restart',replay)
            persisted=runner.ticket(new_number)
            runner.expect(persisted['status']=='COMPLETED' and persisted['completed_at']==new_done['completedAt'],
                          'new completion retains its original time after restart',persisted)
            report['legacy']={'database':str(runner.database),'historicalTicketNumbers':['V1-LEGACY-CLOSED','V1-LEGACY-NULL'],
                              'newTicketNumber':new_number,'completedAt':new_done['completedAt'],'ticketCount':runner.count()}
            runner.finish()
            report['passed']=True
    except Exception as error:
        report['failure']={'step':runner.current['step'] if runner.current else 'setup',
                           'errorType':type(error).__name__,'detail':str(error)}
        print(json.dumps(redactor.clean(report['failure']),ensure_ascii=False),flush=True)
    finally:
        if service:
            try:
                service.stop()
            except Exception as error:
                report['passed']=False
                report['cleanupFailure']={'errorType':type(error).__name__,'detail':str(error)}
        report['steps']=runner.steps
        report['commands'].append({'command':'scripts/Start.ps1 -MockModel','serviceStarts':service.count if service else 0})
        report['serviceModes']=service.modes if service else []
        (output/'report.json').write_text(json.dumps(redactor.clean(report),ensure_ascii=False,indent=2),encoding='utf-8')
        print('V1.0 acceptance: '+('PASS' if report['passed'] else 'FAIL'),flush=True)
        print('Report: '+str(output/'report.json'),flush=True)
    return 0 if report['passed'] else 1


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',nargs='?',choices=['verify','serve'],default='verify')
    parser.add_argument('--mock-model',action='store_true')
    parser.add_argument('--host',default='127.0.0.1')
    parser.add_argument('--port',type=int,default=5000)
    args=parser.parse_args()
    if not args.mock_model:
        parser.error('Pass --mock-model explicitly; real-model browser verification uses final_browser_acceptance.py')
    if args.mode=='serve':
        import ticket_app
        ticket_app.call_agent_model=mock_model
        logging.getLogger('werkzeug').setLevel(logging.ERROR)
        print('MODEL MODE: MOCK (explicit local testing only); login and database are real.',flush=True)
        create_app().run(host=args.host,port=args.port,use_reloader=False)
        return 0
    if sys.platform!='win32':
        parser.error('This acceptance verifies the Windows PowerShell startup instructions')
    output=ROOT/'outputs/v1-acceptance'/uuid.uuid4().hex
    output.mkdir(parents=True)
    (ROOT/'.test-tmp').mkdir(exist_ok=True)
    return verify(output)


if __name__=='__main__':
    sys.exit(main())
