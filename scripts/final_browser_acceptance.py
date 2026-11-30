"""Final acceptance: two isolated Edge profiles, real HTTP/SQLite/DeepSeek.

No model replacement is supported. A new retained DB is used on every run.
Only the confirmation-response delivery is intercepted for the timeout check;
the application's actual 25-second AbortController deadline still fires.
"""
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from urllib.request import urlopen
import uuid

from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.backend_acceptance import Redactor
from scripts.browser_smoke import Browser
import ticket_app
from ticket_agent import model_settings


class LiveBrowser(Browser):
    def __init__(self, url, output, name):
        super().__init__(url)
        self.socket.settimeout(60)
        self.output, self.name = output, name

    def wait(self, expression, timeout=65):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.evaluate(expression):
                    return
            except AssertionError as error:
                if 'context' not in str(error).lower():
                    raise
            time.sleep(0.08)
        raise AssertionError(f'{self.name} timed out: {expression}; page={self.evaluate("document.body.innerText")}')

    def screenshot(self, name):
        import base64
        data = self.call('Page.captureScreenshot', {'captureBeyondViewport':True})['data']
        (self.output / f'{self.name}-{name}.png').write_bytes(base64.b64decode(data))


@contextmanager
def edge_browser(edge, profile, output, name):
    process = subprocess.Popen([
        str(edge), '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
        '--remote-debugging-port=0', f'--user-data-dir={profile}', 'about:blank'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    browser = None
    try:
        active_port = profile / 'DevToolsActivePort'
        deadline = time.monotonic() + 30
        while not active_port.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        if not active_port.exists():
            raise RuntimeError(f'{name}: Edge did not start')
        port = active_port.read_text().splitlines()[0]
        with urlopen(f'http://127.0.0.1:{port}/json/list') as response:
            pages = json.load(response)
        browser = LiveBrowser(next(p['webSocketDebuggerUrl'] for p in pages if p['type']=='page'),output,name)
        for method in ('Page.enable','Runtime.enable','Network.enable'):
            browser.call(method)
        browser.call('Emulation.setDeviceMetricsOverride', {'width':1440,'height':1000,'deviceScaleFactor':1,'mobile':False})
        yield browser
    finally:
        if browser:
            try:
                browser.call('Browser.close')
            except Exception:
                pass
            browser.socket.close()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=10)


class FinalAcceptance:
    def __init__(self, output, database, redactor):
        self.output, self.database, self.redactor = output, database, redactor
        self.current = None
        self.report = {'startedAt':datetime.now(timezone.utc).isoformat(), 'mode':'real-model',
                       'browser':'Microsoft Edge (two independent profiles)', 'database':str(database),
                       'steps':[], 'http':[], 'modelCalls':[], 'identifiers':{}, 'passed':False}

    def begin(self, step):
        self.current = {'step':step, 'passed':False, 'checks':[]}
        self.report['steps'].append(self.current)

    def expect(self, condition, expected, actual):
        self.current['checks'].append(self.redactor.clean({'expected':expected,'actual':actual,'passed':bool(condition)}))
        if not condition:
            raise AssertionError(expected)

    def finish(self):
        self.current['passed'] = True
        print('PASS ' + self.current['step'], flush=True)
        self.save()

    def save(self):
        (self.output / 'report.json').write_text(json.dumps(self.redactor.clean(self.report),ensure_ascii=False,indent=2),encoding='utf-8')

    def rows(self, sql, args=()):
        with closing(ticket_app.connect(self.database)) as db:
            return [dict(row) for row in db.execute(sql,args)]

    def count(self):
        return self.rows('SELECT COUNT(*) AS n FROM tickets')[0]['n']

    def one_ticket(self, number):
        result = self.rows('SELECT * FROM tickets WHERE ticket_number=?',(number,))
        self.expect(len(result)==1,'exactly one DB row matches actual ticketNumber',result)
        return result[0]

    def current_draft(self, browser):
        return browser.evaluate('({conversationId:document.querySelector("#agent-conversation").value,draftId:document.querySelector(".draft-card").dataset.draftId,draftVersion:Number(document.querySelector(".draft-card").dataset.version),title:document.querySelector(".draft-card h3").textContent,description:document.querySelector(".draft-description").textContent})')

    def confirmation(self, draft, action='confirm'):
        return {'action':action, **{k:draft[k] for k in ('conversationId','draftId','draftVersion')}}

    def fetch(self, browser, method, path, body=None):
        return browser.evaluate(f'(async()=>{{const response=await fetch({json.dumps(path)},{{method:{json.dumps(method)},headers:{{Authorization:"Bearer "+sessionStorage.getItem("ticket.token"),"Content-Type":"application/json"}},...({json.dumps(body)}===null?{{}}:{{body:JSON.stringify({json.dumps(body)})}})}});return {{status:response.status,body:await response.json()}}}})()')

    def idle_agent(self, browser):
        browser.wait('!!document.querySelector("#agent-send") && !document.querySelector("#agent-send").disabled')

    def send(self, browser, message):
        self.idle_agent(browser)
        browser.evaluate(f'document.querySelector("#agent-input").value={json.dumps(message)};document.querySelector("#agent-form").requestSubmit()')
        self.idle_agent(browser)
        notice = browser.evaluate('document.querySelector("#agent-notice").textContent')
        self.expect(not notice,'Agent message completes without UI error',notice)
        return self.report['http'][-1] if self.report['http'] else None

    def wait_admin(self, browser):
        browser.wait('location.pathname==="/admin/tickets" && !!document.querySelector("#refresh") && !document.querySelector("#refresh").disabled')

    def click_ticket(self, browser, queue, number):
        browser.evaluate(f'Array.from(document.querySelectorAll("#{queue}-list .admin-ticket")).find(t=>t.dataset.number==={json.dumps(number)}).querySelector("button").click()')

    def reload(self, browser):
        origin = browser.evaluate('performance.timeOrigin')
        browser.call('Page.reload')
        browser.wait(f'performance.timeOrigin!=={origin} && document.readyState==="complete"')

    def refresh_employee(self, browser):
        browser.evaluate('document.querySelector("#refresh").click()')
        browser.wait('!document.querySelector("#refresh").disabled')

    def verify_employee(self, browser, employee_id):
        actual = browser.evaluate('Array.from(document.querySelectorAll("#tickets-table tbody tr")).map(row=>Array.from(row.cells).map(c=>c.textContent))')
        expected = self.rows('SELECT ticket_number,title,description,status FROM tickets WHERE employee_id=?',(employee_id,))
        labels = {'OPEN':'待接单','IN_PROGRESS':'处理中','COMPLETED':'已完成','CLOSED':'已关闭（历史）'}
        wanted = [[t['ticket_number'],t['title'],t['description'],labels[t['status']]] for t in expected]
        self.expect(sorted(actual)==sorted(wanted),'employee list exactly matches own current DB records',actual)

    def verify_conversation(self, browser, cid):
        response = self.fetch(browser,'GET',f'/api/agent/conversations/{cid}')
        self.expect(response['status']==200,'conversation GET returns 200',response)
        visible = browser.evaluate('Array.from(document.querySelectorAll(".chat-bubble")).map(n=>n.textContent)')
        self.expect(visible==[m['content'] for m in response['body']['messages']], 'visible message content/order matches persisted conversation',visible)
        draft = response['body']['draft']
        if draft:
            card = self.current_draft(browser)
            self.expect(all(card[k]==v for k,v in {'draftId':draft['draftId'],'draftVersion':draft['version'],'title':draft['title'],'description':draft['description']}.items()),'visible latest draft matches conversation DB response',card)
        return response['body']

    def query_state(self, browser, cid, number, status, label):
        before = self.rows('SELECT COALESCE(MAX(id),0) AS n FROM agent_messages')[0]['n']
        self.send(browser, f'请查询我自己的工单处理进度，特别是工单 {number} 的当前状态。')
        reply = browser.evaluate('Array.from(document.querySelectorAll(".from-agent .chat-bubble")).at(-1).textContent')
        parts = [part for part in reply.split('\n\n') if number in part]
        self.expect(len(parts)==1 and label in parts[0],f'Agent reply identifies this ticket as {label}',reply)
        tools = self.rows("SELECT content FROM agent_messages WHERE conversation_id=? AND role='tool' AND tool_name='query_my_tickets' AND id>?",(cid,before))
        self.expect(len(tools)==1,'this message executes query_my_tickets exactly once',tools)
        values = json.loads(tools[0]['content'])
        saved = self.one_ticket(number)
        expected = {'ticketNumber':number,'title':saved['title'],'description':saved['description'],'status':status}
        self.expect([t for t in values if t['ticketNumber']==number]==[expected], 'tool result agrees with actual DB ticket',values)
        own_numbers = {t['ticket_number'] for t in self.rows('SELECT ticket_number FROM tickets WHERE employee_id=?',(saved['employee_id'],))}
        self.expect(all(t['ticketNumber'] in own_numbers for t in values),'query tool contains only A tickets',values)

    def last_action(self, action):
        return next(event for event in reversed(self.report['http']) if event['path']=='/api/agent/chat' and isinstance(event.get('request'),dict) and event['request'].get('action')==action)

    def run(self, a, li, base, password):
        self.begin('0. independent employee/IT logins and fixture baseline')
        a.navigate(base+'/login'); a.login('alice',password); self.idle_agent(a)
        li.navigate(base+'/admin/login'); li.login('xiaoli',password); self.wait_admin(li)
        a_user = a.evaluate('JSON.parse(sessionStorage.getItem("ticket.user"))')
        li_user = li.evaluate('JSON.parse(sessionStorage.getItem("ticket.user"))')
        self.expect(a_user['username']=='alice' and a_user['role']=='EMPLOYEE' and li_user['username']=='xiaoli' and li_user['role']=='IT','separate browsers restore distinct backend identities',[a_user,li_user])
        self.expect(a.evaluate('sessionStorage.getItem("ticket.token")') != li.evaluate('sessionStorage.getItem("ticket.token")'),'independent login tokens',{'employeeToken':'***','itToken':'***'})
        baseline = self.count()
        self.report['baselineTicketCount'] = baseline
        self.finish()

        self.begin('0b. real model clarifies ambiguous symptoms without creating a draft')
        self.send(a,'系统卡，进不去')
        clarification=a.evaluate('Array.from(document.querySelectorAll(".from-agent .chat-bubble")).at(-1).textContent')
        self.expect(('？' in clarification or '?' in clarification) and '登录' in clarification,
                    'ambiguous wording receives a concrete clarification question',clarification)
        self.expect(a.evaluate('document.querySelectorAll(".draft-card").length')==0 and self.count()==baseline,
                    'clarification does not produce a confirmable draft or ticket',self.count()-baseline)
        a.screenshot('00-clarification')
        a.evaluate('document.querySelector("#agent-new").click()')
        self.finish()

        self.begin('1. real model prepares draft; no ticket insert before confirmation')
        original='VPN连不尚，提示连接超市；请准确保留名称 ACME-VPN 和错误码 E-809，我已重启客户端。请整理报修草稿，先不要提交。'
        self.send(a,original)
        a.wait('!!document.querySelector("#draft-confirm") && !document.querySelector("#draft-confirm").disabled')
        initial = self.current_draft(a)
        self.expect(self.count()==baseline,'draft generation inserts zero tickets',self.count()-baseline)
        self.expect(bool(initial['title'].strip()) and bool(initial['description'].strip()),'draft contains nonempty title and description',initial)
        self.expect('连接超时' in initial['description'] and all(term in initial['description'] for term in ('ACME-VPN','E-809','重启'))
                    and '超市' not in initial['description'],'real model corrects clear typos and preserves explicit names/error code/attempt',initial)
        originals=self.rows("SELECT content FROM agent_messages WHERE conversation_id=? AND role='user' ORDER BY id",(initial['conversationId'],))
        self.expect(originals[0]['content']==original,'original employee wording remains unchanged in history',originals)
        self.report['identifiers']['primary'] = dict(initial)
        a.screenshot('01-initial-draft'); self.finish()

        self.begin('2. modify latest draft, confirm 201, replay 200, persist exactly one matching ticket')
        a.evaluate('document.querySelector("#draft-modify").click()')
        self.send(a,'请修改当前草稿：开始时间更正为今天上午10点，补充已重启电脑和 VPN 客户端，仍提示连接超时；保留其他故障信息，标题改为“办公 VPN 连接超时报修”。只更新草稿，暂不提交。')
        revised = self.current_draft(a)
        self.expect(revised['draftId']==initial['draftId'] and revised['draftVersion']==initial['draftVersion']+1 and revised['conversationId']==initial['conversationId'],'same draft advances by exactly one version',revised)
        self.expect(revised['description']!=initial['description'] and '重启' in revised['description'],'revised content incorporates modification',revised)
        self.expect('ACME-VPN' in revised['description'] and 'E-809' in revised['description'],
                    'modified draft still preserves the exact product name and error code',revised)
        self.expect(self.count()==baseline,'editing still inserts zero tickets',self.count()-baseline)
        self.reload(a); self.idle_agent(a)
        self.verify_conversation(a,revised['conversationId']); self.verify_employee(a,a_user['employeeId'])
        a.screenshot('02-revised-draft')
        old_confirmation=self.fetch(a,'POST','/api/agent/chat',self.confirmation(initial))
        self.expect(old_confirmation['status']==409 and self.count()==baseline,'confirming old version returns 409 without ticket insert',old_confirmation)
        a.evaluate('document.querySelector("#draft-confirm").click()')
        a.wait('document.querySelector(".draft-status")?.textContent==="已提交" && !document.querySelector("#agent-send").disabled')
        action = self.last_action('confirm')
        self.expect(action['status']==201,'first confirmed version returns HTTP 201',action)
        number = action['response']['ticket']['ticketNumber']
        self.report['identifiers']['primary'] = {**revised,'initialVersion':initial['draftVersion'],'ticketNumber':number}
        row = self.one_ticket(number)
        self.expect(all(row[k]==v for k,v in {'employee_id':a_user['employeeId'],'title':revised['title'],'description':revised['description'],'status':'OPEN','assignee_id':None}.items()),'saved ticket exactly matches confirmed latest draft and creator',row)
        self.expect(self.count()==baseline+1,'first confirmation adds one ticket',self.count()-baseline)
        saved_draft = self.rows('SELECT status,ticket_number FROM agent_drafts WHERE draft_id=? AND version=?',(revised['draftId'],revised['draftVersion']))
        self.expect(saved_draft==[{'status':'SUBMITTED','ticket_number':number}],'draft records submitted status and real ticketNumber',saved_draft)
        replay = self.fetch(a,'POST','/api/agent/chat',self.confirmation(revised))
        self.expect(replay['status']==200 and replay['body']['ticket']['ticketNumber']==number and replay['body']['ticket']['created'] is False,'authenticated browser replay returns same ticket with created=false',replay)
        self.expect(self.count()==baseline+1,'replay inserts zero additional tickets',self.count()-baseline)
        a.screenshot('03-submitted'); self.finish()

        self.begin('3. Li claims through admin; A real-model query reports IN_PROGRESS')
        li.evaluate('document.querySelector("#refresh").click()'); self.wait_admin(li)
        self.expect(number in li.evaluate('Array.from(document.querySelectorAll("#pending-list .admin-ticket")).map(n=>n.dataset.number)'),'IT pending list contains actual new number',number)
        self.click_ticket(li,'pending',number)
        li.wait(f'Array.from(document.querySelectorAll("#assigned-list .admin-ticket")).some(n=>n.dataset.number==={json.dumps(number)}) && !document.querySelector("#refresh").disabled')
        row = self.one_ticket(number)
        self.expect(row['status']=='IN_PROGRESS' and row['assignee_id']==li_user['id'],'claim persisted current IT user ID',row)
        li.screenshot('04-assigned')
        self.refresh_employee(a); self.verify_employee(a,a_user['employeeId'])
        self.query_state(a,revised['conversationId'],number,'IN_PROGRESS','处理中')
        a.screenshot('05-in-progress-reply'); self.finish()

        self.begin('4. Li completes through admin; A real-model query reports COMPLETED')
        self.click_ticket(li,'assigned',number)
        self.expect(li.evaluate('document.querySelector("#close-ticket-number").textContent')==number and li.evaluate('document.querySelector("#close-ticket-title").textContent')==revised['title'],'close dialog identifies exact ticket',number)
        li.screenshot('06-close-confirm')
        li.evaluate('document.querySelector("#resolution-summary").value="修复 VPN 配置并验证连接正常";document.querySelector("#close-confirm").click()')
        li.wait(f'!document.querySelector("#close-dialog").open && !document.querySelector("#refresh").disabled && !Array.from(document.querySelectorAll("#assigned-list .admin-ticket")).some(n=>n.dataset.number==={json.dumps(number)})')
        row = self.one_ticket(number)
        self.expect(row['status']=='COMPLETED' and row['assignee_id']==li_user['id'] and row['employee_id']==a_user['employeeId'],'final DB row is COMPLETED with original creator and Li assignee',row)
        self.expect(row['resolution_summary']=='修复 VPN 配置并验证连接正常' and bool(row['completed_at']),
                    'completion persists resolution and server timestamp',row)
        history=self.fetch(li,'GET','/api/it/tickets/history')
        self.expect(history['status']==200 and history['body']['items'][0]['ticketNumber']==number,
                    'completed ticket appears in own newest history',history)
        replay=self.fetch(li,'POST',f'/api/tickets/{number}/complete',{'resolutionSummary':row['resolution_summary']})
        self.expect(replay['status']==200 and replay['body']['completedAt']==row['completed_at'],
                    'completion replay returns first completion timestamp',replay)
        self.query_state(a,revised['conversationId'],number,'COMPLETED','已完成')
        self.refresh_employee(a); self.verify_employee(a,a_user['employeeId'])
        self.expect(self.count()==baseline+1,'primary lifecycle adds exactly one ticket in total',self.count()-baseline)
        a.screenshot('07-closed-reply'); self.finish()

        self.begin('5. refresh restores exact employee history/draft and current admin queues; employee IT APIs denied')
        self.reload(a); self.idle_agent(a); self.verify_employee(a,a_user['employeeId'])
        history = self.verify_conversation(a,revised['conversationId'])
        self.expect(history['draft']['status']=='SUBMITTED' and history['draft']['ticketNumber']==number,'refresh restores submitted current draft with linked real number',history['draft'])
        self.reload(li); self.wait_admin(li)
        for kind in ('pending','assigned'):
            result = self.fetch(li,'GET',f'/api/it/tickets/{kind}')
            ui = li.evaluate(f'Array.from(document.querySelectorAll("#{kind}-list .admin-ticket")).map(n=>[n.dataset.number,n.querySelector("h3").textContent,n.querySelector(".admin-description").textContent])')
            self.expect(result['status']==200 and sorted(ui)==sorted([[t['ticketNumber'],t['title'],t['description']] for t in result['body']]),f'refreshed IT {kind} UI matches backend',result)
        for method,path in [('GET','/api/it/tickets/pending'),('GET','/api/it/tickets/assigned'),('POST',f'/api/tickets/{number}/claim'),('POST',f'/api/tickets/{number}/close')]:
            result = self.fetch(a,method,path)
            self.expect(result['status']==403,'ordinary employee IT request rejected with 403',{'path':path,**result})
        a.screenshot('08-restored'); self.finish()

        self.begin('6. actual 25s confirmation timeout; retry identical draft/version; only one insert')
        a.evaluate('document.querySelector("#agent-new").click()')
        self.send(a,'请整理一份新的报修草稿：办公室打印机今天下午无法打印，任务一直停留在队列中，重启打印机后仍无响应，影响打印合同。标题为“办公室打印机无响应”。等待我确认后再提交。')
        timeout_draft = self.current_draft(a)
        before_timeout = self.count()
        # Intercept delivery only AFTER the actual backend and real model finish.
        # Keep the application's unmodified 25s timer and actual signal handling.
        a.evaluate('window.deliveryFetch=window.fetch;window.confirmAttempts=[];window.fetch=async(url,options)=>{const response=await window.deliveryFetch(url,options);if(url==="/api/agent/chat" && options?.body){const body=JSON.parse(options.body);if(body.action==="confirm"){window.confirmAttempts.push({body,status:response.status});if(!window.delayedConfirm){window.delayedConfirm=true;return new Promise((resolve,reject)=>{const abort=()=>reject(new DOMException("Confirmation response delivery interrupted","AbortError"));if(options.signal.aborted)abort();else options.signal.addEventListener("abort",abort,{once:true})})}}}return response};document.querySelector("#draft-confirm").click()')
        a.wait('document.querySelector("#agent-notice")?.textContent.includes("提交结果待确认，可重试") && !document.querySelector("#agent-retry").disabled')
        self.expect(self.count()==before_timeout+1,'timed-out response follows one committed ticket',self.count()-before_timeout)
        self.expect(a.evaluate('document.querySelector("#draft-modify").disabled && document.querySelector("#draft-cancel").disabled'),'unknown-result draft cannot be edited or cancelled',True)
        a.screenshot('09-confirmation-timeout')
        a.evaluate('document.querySelector("#agent-retry").click()')
        a.wait('document.querySelector(".draft-status")?.textContent==="已提交" && !document.querySelector("#agent-send").disabled')
        attempts = a.evaluate('window.confirmAttempts')
        self.expect([t['status'] for t in attempts]==[201,200] and all(t['body']==self.confirmation(timeout_draft) for t in attempts),'timeout retry uses identical conversationId/draftId/version, returning 201 then 200',attempts)
        self.expect(self.count()==before_timeout+1,'timeout retry adds no duplicate ticket',self.count()-before_timeout)
        timeout_number = self.rows('SELECT ticket_number FROM agent_drafts WHERE draft_id=? AND version=?',(timeout_draft['draftId'],timeout_draft['draftVersion']))[0]['ticket_number']
        self.one_ticket(timeout_number)
        self.report['identifiers']['timeout'] = {**timeout_draft,'ticketNumber':timeout_number}
        a.evaluate('window.fetch=window.deliveryFetch')
        # Finish this additional test ticket too; all A test tickets end COMPLETED.
        li.evaluate('document.querySelector("#refresh").click()'); self.wait_admin(li)
        self.click_ticket(li,'pending',timeout_number)
        li.wait(f'Array.from(document.querySelectorAll("#assigned-list .admin-ticket")).some(n=>n.dataset.number==={json.dumps(timeout_number)}) && !document.querySelector("#refresh").disabled')
        self.click_ticket(li,'assigned',timeout_number); li.evaluate('document.querySelector("#resolution-summary").value="修复 VPN 配置并验证连接正常";document.querySelector("#close-confirm").click()')
        li.wait('!document.querySelector("#close-dialog").open && !document.querySelector("#refresh").disabled')
        self.expect(self.one_ticket(timeout_number)['status']=='COMPLETED','supplementary timeout ticket is also completed',timeout_number)
        self.finish()

        self.begin('7. cancel draft; later confirm 409; zero new tickets; refresh preserves cancellation')
        a.evaluate('document.querySelector("#agent-new").click()')
        before_cancel = self.count()
        self.send(a,'请准备新的报修草稿但先不提交：我的办公显示器今天频繁黑屏，电源指示灯亮，更换视频线后仍黑屏，无法正常办公。标题为“办公显示器频繁黑屏”。')
        cancelled = self.current_draft(a)
        a.evaluate('document.querySelector("#draft-cancel").click()')
        a.wait('document.querySelector(".draft-status")?.textContent==="已取消" && !document.querySelector("#agent-send").disabled')
        calls_before = len(self.report['modelCalls'])
        result = self.fetch(a,'POST','/api/agent/chat',self.confirmation(cancelled))
        self.expect(result['status']==409,'confirming cancelled draft returns 409',result)
        self.expect(self.count()==before_cancel and len(self.report['modelCalls'])==calls_before,'cancellation/invalid confirmation insert zero tickets and do not call model',self.count()-before_cancel)
        self.report['identifiers']['cancelled'] = cancelled
        self.reload(a); self.idle_agent(a)
        restored = self.verify_conversation(a,cancelled['conversationId'])
        self.expect(restored['draft']['status']=='CANCELLED' and restored['draft']['ticketNumber'] is None,'cancelled latest draft and history persist on refresh',restored['draft'])
        a.screenshot('10-cancelled'); self.finish()

        self.begin('8. switch employee account; own tickets/conversation only; foreign history denied')
        a.evaluate('document.querySelector("#logout").click()')
        a.wait('location.pathname==="/login" && !!document.querySelector("#login-form")')
        self.expect(a.evaluate('sessionStorage.getItem("ticket.token")') is None and a.evaluate('document.querySelectorAll(".chat-message,.draft-card,#list .ticket").length')==0,'logout clears session/chat/draft/ticket view',True)
        a.login('bob',password); self.idle_agent(a)
        self.verify_employee(a,'E002')
        self.expect(a.evaluate('document.querySelectorAll(".chat-message,.draft-card").length')==0,'B never receives A chat/draft',0)
        result = self.fetch(a,'GET',f'/api/agent/conversations/{revised["conversationId"]}')
        self.expect(result['status']==403,'B cannot read A conversation',result)
        self.expect(li.evaluate('JSON.parse(sessionStorage.getItem("ticket.user")).username')=='xiaoli','IT browser remains independently logged in during employee account switch','xiaoli')
        a.screenshot('11-bob-isolated'); self.finish()

        self.begin('9. genuine server-side login expiry returns each browser to correct login entry')
        for browser,path in ((a,'/login'),(li,'/admin/login')):
            token = browser.evaluate('sessionStorage.getItem("ticket.token")')
            with closing(ticket_app.connect(self.database)) as db,db:
                db.execute('UPDATE sessions SET expires_at=0 WHERE token_hash=?',(hashlib.sha256(token.encode()).hexdigest(),))
            self.reload(browser)
            browser.wait(f'location.pathname==={json.dumps(path)} && document.querySelector("#login-notice")?.textContent==="登录已过期，请重新登录"')
            self.expect(browser.evaluate('sessionStorage.getItem("ticket.token")') is None and browser.evaluate('sessionStorage.getItem("ticket.user")') is None,'expired credentials and cached identity are cleared',{'entry':path,'token':'***'})
            self.expect(browser.evaluate('document.querySelectorAll(".chat-message,.draft-card,.admin-ticket,#list .ticket").length')==0,'expired session leaves no old account data visible',path)
            browser.screenshot('12-expired')
        self.expect(self.one_ticket(number)['status']=='COMPLETED' and self.one_ticket(number)['assignee_id']==li_user['id'],'primary final database state remains COMPLETED and assigned to Li',number)
        self.expect(self.count()==baseline+2,'two distinct confirmed drafts yield exactly two new tickets; cancelled draft yields none',self.count()-baseline)
        self.report['finalTicketCount'] = self.count()
        self.report['passed'] = True
        self.finish()


def main():
    run_id = uuid.uuid4().hex
    output = ROOT / 'outputs' / 'final-browser' / run_id
    output.mkdir(parents=True)
    password = secrets.token_urlsafe(24)
    redactor = Redactor([password])
    audit = FinalAcceptance(output,output/'acceptance.sqlite3',redactor)
    server,thread = None,None
    real_model = ticket_app.call_agent_model
    previous_password = os.environ.get('TICKET_DEMO_PASSWORD')
    try:
        provider, api_key, model, endpoint = model_settings()
        if api_key:
            redactor.secrets.add(api_key)
        if not api_key or not model:
            raise RuntimeError('Configure the real model before running final acceptance')
        audit.report['model'] = {'provider':provider,'model':model,'apiKey':'***','endpoint':endpoint}
        edge = os.environ.get('EDGE_PATH') or shutil.which('msedge') or r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
        if not Path(edge).is_file():
            raise RuntimeError('Microsoft Edge not found; configure EDGE_PATH')
        app = ticket_app.create_app(audit.database)
        os.environ['TICKET_DEMO_PASSWORD'] = password
        seeded = app.test_cli_runner().invoke(args=['seed-demo-users'])
        if seeded.exit_code:
            raise RuntimeError('Test account initialization failed')
        with closing(ticket_app.connect(audit.database)) as db,db:
            ticket_app.create_ticket_record(db,'E002','fixture-bob','B 的办公软件故障','仅供账号隔离检查；这是 B 的工单。')

        def observed_model(message, tools):
            started = time.monotonic()
            event = {'step':audit.current['step'] if audit.current else 'setup','realModel':True}
            try:
                result = real_model(message,tools)
                event['calls'] = [{'name':i.get('name'),'arguments':i.get('arguments')} for i in result if isinstance(i,dict) and i.get('type')=='function_call']
                event['passed'] = True
                return result
            except Exception as error:
                event.update(passed=False,errorType=type(error).__name__)
                raise
            finally:
                event['seconds'] = round(time.monotonic()-started,3)
                audit.report['modelCalls'].append(redactor.clean(event))

        ticket_app.call_agent_model = observed_model

        @app.after_request
        def capture(response):
            from flask import request
            if request.path.startswith('/api/'):
                result = response.get_json(silent=True)
                if isinstance(result,dict) and isinstance(result.get('token'),str):
                    redactor.secrets.add(result['token'])
                audit.report['http'].append(redactor.clean({
                    'method':request.method,'path':request.path,'request':request.get_json(silent=True),
                    'Authorization':request.headers.get('Authorization'), 'status':response.status_code,'response':result}))
            return response

        logging.getLogger('werkzeug').setLevel(logging.ERROR)
        server = make_server('127.0.0.1',0,app,threaded=True)
        thread = threading.Thread(target=lambda:server.serve_forever(poll_interval=0.01),daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        audit.report['baseURL'] = base
        temp_root = ROOT / '.test-tmp'
        temp_root.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=temp_root,prefix='final-browser-',ignore_cleanup_errors=True) as directory,ExitStack() as stack:
            a = stack.enter_context(edge_browser(edge,Path(directory)/'employee-profile',output,'employee'))
            li = stack.enter_context(edge_browser(edge,Path(directory)/'it-profile',output,'it'))
            audit.run(a,li,base,password)
        print('Final real-model browser acceptance: PASS',flush=True)
        print(json.dumps(redactor.clean(audit.report['identifiers']),ensure_ascii=False,indent=2),flush=True)
        return 0
    except Exception as error:
        audit.report['failure'] = redactor.clean({'step':audit.current['step'] if audit.current else 'setup',
                                                  'type':type(error).__name__,'detail':str(error)})
        print('Final real-model browser acceptance: FAIL',flush=True)
        print(json.dumps(audit.report['failure'],ensure_ascii=False,indent=2),flush=True)
        return 1
    finally:
        ticket_app.call_agent_model = real_model
        if previous_password is None:
            os.environ.pop('TICKET_DEMO_PASSWORD',None)
        else:
            os.environ['TICKET_DEMO_PASSWORD'] = previous_password
        if server:
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()
        audit.report['finishedAt'] = datetime.now(timezone.utc).isoformat()
        audit.save()
        print('Report: ' + str(output/'report.json'),flush=True)


if __name__=='__main__':
    sys.exit(main())
