"""Run the real login UI in headless Microsoft Edge against a temporary DB."""

import base64
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import traceback
from urllib.request import urlopen

import websocket
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ticket_app import create_app
from scripts.admin_browser_acceptance import admin_acceptance
from scripts.history_browser_acceptance import history_acceptance
from scripts.backend_acceptance import Redactor


def browser_model(message, tools):
    """Replace only the paid model; tools and persistence stay real."""
    try:
        context = json.loads(message)
    except ValueError:
        context = {'message': message}
    if len(tools) == 1:
        name = 'create_ticket'
        arguments = {key: context[key] for key in ('draftId', 'draftVersion')}
    elif '系统卡，进不去' in context['message']:
        name,arguments='clarify_ticket',{'question':'具体是页面响应慢，还是输入账号密码后无法登录？请说明系统名称。'}
    elif '查询' in context['message']:
        name, arguments = 'query_my_tickets', {}
    else:
        name = 'prepare_ticket_draft'
        arguments = {'title': 'VPN 连接失败', 'description': 'VPN 连接失败，提示连接超时。'}
        if '修改' in context['message']:
            arguments = {'title': '办公 VPN 连接超时', 'description': '今天上午开始 VPN 连接超时，同事可以正常连接。'}
        if context['message'] == '我想报修':
            arguments = {'title': None, 'description': None}
        if 'VPN连不尚' in context['message']:
            arguments={'title':'VPN连接失败','description':'ACME-VPN连接失败，提示连接超时；错误码 E-809，已重启客户端。'}
    return [{'type': 'function_call', 'name': name, 'arguments': json.dumps(arguments, ensure_ascii=False)}]


def agent_acceptance(browser, base, database):
    def db_rows(sql, args=()):
        with closing(sqlite3.connect(database)) as db:
            return db.execute(sql, args).fetchall()

    def count():
        return db_rows('SELECT COUNT(*) FROM tickets')[0][0]

    def idle():
        browser.wait('!!document.querySelector("#agent-send") && !document.querySelector("#agent-send").disabled')

    def send(message):
        idle()
        browser.evaluate(f'document.querySelector("#agent-input").value={json.dumps(message)}; document.querySelector("#agent-form").requestSubmit()')
        browser.wait('document.querySelector("#agent-send")?.textContent === "发送"')

    def draft():
        return browser.evaluate('({draftId:document.querySelector(".draft-card").dataset.draftId, draftVersion:Number(document.querySelector(".draft-card").dataset.version), conversationId:document.querySelector("#agent-conversation").value})')

    def new_chat():
        idle()
        browser.evaluate('document.querySelector("#agent-new").click()')

    def reload_chat():
        origin = browser.evaluate('performance.timeOrigin')
        browser.call('Page.reload')
        browser.wait(f'performance.timeOrigin !== {origin} && document.readyState === "complete" && !!document.querySelector("#agent-send") && !document.querySelector("#agent-send").disabled')

    browser.call('Emulation.setDeviceMetricsOverride', {'width':1440,'height':1000,'deviceScaleFactor':1,'mobile':False})
    idle()
    browser.evaluate('document.querySelector("#agent-input").value="   "; document.querySelector("#agent-form").requestSubmit()')
    browser.wait('document.querySelector("#agent-notice").textContent === "请输入内容"')
    # Keep the request pending until the duplicate-click assertions finish.
    # A fixed 500ms delay can expire between CDP calls on a busy runner.
    browser.evaluate('window.agentFetch=window.fetch; window.chatCalls=0; window.fetch=async(url,options)=>{if(url==="/api/agent/chat"){window.chatCalls++;await new Promise(r=>window.releaseAgentReply=r);}return window.agentFetch(url,options)};document.querySelector("#agent-input").value="查询我的工单";document.querySelector("#agent-form").requestSubmit()')
    browser.wait('document.querySelector("#agent-send")?.textContent === "正在回复"')
    assert browser.evaluate('document.querySelector("#agent-send").disabled')
    browser.evaluate('document.querySelector("#agent-form").requestSubmit()')
    assert browser.evaluate('window.chatCalls') == 1, 'Duplicate submission reached fetch while busy'
    browser.evaluate('window.releaseAgentReply()')
    idle()
    assert browser.evaluate('window.chatCalls') == 1
    text = browser.evaluate('document.querySelector("#agent-messages").textContent')
    assert 'EMP-A-001' in text and 'EMP-A-002' in text and 'EMP-B-001' not in text
    query_result = json.loads(db_rows("SELECT content FROM agent_messages WHERE tool_name='query_my_tickets' ORDER BY id DESC LIMIT 1")[0][0])
    expected = db_rows("SELECT ticket_number,title,description,status FROM tickets WHERE employee_id='E001' ORDER BY id")
    assert [(t['ticketNumber'],t['title'],t['description'],t['status']) for t in query_result] == expected
    assert '待接单' in text and '处理中' in text
    browser.evaluate('window.fetch=window.agentFetch')
    print('PASS Agent 1: blank/busy guards; A query reply and actual tool results match A database records')

    baseline = count()
    send('VPN连接失败，提示连接超时。')
    first = draft()
    assert count() == baseline
    browser.wait('document.querySelector(".draft-status").textContent === "待确认"')
    browser.evaluate('document.querySelector("#draft-modify").click()')
    assert '修改要求' in browser.evaluate('document.querySelector("#agent-mode").textContent')
    send('修改描述：今天上午开始，同事可以正常连接。')
    revised = draft()
    assert revised['conversationId'] == first['conversationId'] and revised['draftId'] == first['draftId']
    assert revised['draftVersion'] == first['draftVersion'] + 1
    assert count() == baseline
    assert browser.evaluate('document.querySelectorAll("#draft-confirm").length') == 1
    assert db_rows('SELECT status FROM agent_drafts WHERE draft_id=? ORDER BY version', (first['draftId'],)) == [('SUPERSEDED',), ('AWAITING_CONFIRMATION',)]
    assert browser.evaluate('document.querySelector(".draft-card h3").textContent') == '办公 VPN 连接超时'
    reload_chat()
    assert draft() == revised
    assert browser.evaluate('document.querySelector(".draft-status").textContent') == '待确认'
    assert browser.evaluate('document.querySelector(".draft-card h3").textContent') == '办公 VPN 连接超时'
    browser.screenshot('agent-draft.png')
    print('PASS Agent 2: prepare/modify create zero tickets; version increments and only latest actions remain')

    browser.evaluate('window.realAgentFetch=window.fetch;window.actionResponses=[];window.fetch=async(url,options)=>{const response=await window.realAgentFetch(url,options);if(url==="/api/agent/chat")window.actionResponses.push({body:JSON.parse(options.body),status:response.status});return response};document.querySelector("#draft-confirm").click()')
    browser.wait('document.querySelector(".draft-status")?.textContent === "已提交" && !document.querySelector("#agent-send").disabled')
    number = db_rows('SELECT ticket_number FROM agent_drafts WHERE draft_id=? AND version=?', (revised['draftId'], revised['draftVersion']))[0][0]
    browser.wait(f'Array.from(document.querySelectorAll("#list .ticket")).some(r=>r.dataset.number==={json.dumps(number)})')
    assert browser.evaluate('window.actionResponses[0].status') == 201
    assert count() == baseline + 1
    assert db_rows('SELECT employee_id,title,description,status,assignee_id FROM tickets WHERE ticket_number=?', (number,)) == [('E001','办公 VPN 连接超时','今天上午开始 VPN 连接超时，同事可以正常连接。','OPEN',None)]
    payload = {'action':'confirm', **revised}
    replay = browser.evaluate(f'(async()=>{{const response=await fetch("/api/agent/chat",{{method:"POST",headers:{{"Content-Type":"application/json",Authorization:"Bearer "+sessionStorage.getItem("ticket.token")}},body:JSON.stringify({json.dumps(payload)})}});return {{status:response.status,body:await response.json()}}}})()')
    assert replay['status'] == 200 and replay['body']['ticket']['ticketNumber'] == number
    assert count() == baseline + 1
    assert browser.evaluate('document.querySelector("#draft-confirm").disabled')
    reload_chat()
    assert browser.evaluate('document.querySelector(".draft-status").textContent') == '已提交'
    assert number in browser.evaluate('document.querySelector(".draft-result").textContent')
    browser.screenshot('agent-submitted.png')
    print('PASS Agent 3: confirm 201 refreshes list; replay 200 returns same real ticket; exactly one DB insert')

    new_chat()
    send('VPN连接失败，提示连接超时。')
    timeout_draft = draft()
    before = count()
    # Shorten the application's real 25s deadline to 1s. Hold the committed
    # response until its actual AbortController fires, rather than fabricating
    # a TimeoutError in the UI. Retry still goes to the same real backend.
    browser.evaluate('window.realAgentFetch=window.fetch;window.actionResponses=[];window.realSetTimeout=window.setTimeout;window.setTimeout=(fn,delay,...args)=>window.realSetTimeout(fn,delay===25000?1000:delay,...args);window.fetch=async(url,options)=>{const response=await window.realAgentFetch(url,options);if(url==="/api/agent/chat"){const body=JSON.parse(options.body);window.actionResponses.push({body,status:response.status});if(body.action==="confirm"&&!window.lostConfirmation){window.lostConfirmation=true;return new Promise((resolve,reject)=>{const fail=()=>reject(new DOMException("response lost","AbortError"));if(options.signal.aborted)fail();else options.signal.addEventListener("abort",fail,{once:true});window.realSetTimeout(()=>resolve(response),2000)})}}return response};document.querySelector("#draft-confirm").click()')
    browser.wait('document.querySelector("#agent-notice")?.textContent.includes("提交结果待确认，可重试") && !document.querySelector("#agent-retry").disabled')
    assert count() == before + 1
    assert browser.evaluate('document.querySelector("#draft-modify").disabled && document.querySelector("#draft-cancel").disabled')
    browser.screenshot('agent-timeout.png')
    browser.evaluate('document.querySelector("#agent-retry").click()')
    browser.wait('document.querySelector(".draft-status")?.textContent === "已提交" && !document.querySelector("#agent-send").disabled')
    attempts = browser.evaluate('window.actionResponses.slice(-2)')
    assert [a['status'] for a in attempts] == [201,200]
    assert attempts[0]['body'] == attempts[1]['body'] == {'action':'confirm', **timeout_draft}
    assert count() == before + 1
    browser.evaluate('window.fetch=window.realAgentFetch;window.setTimeout=window.realSetTimeout')
    print('PASS Agent 4: lost confirmation response shows uncertain result; UI retry uses identical draft/version and adds no duplicate')

    new_chat()
    send('VPN连接失败，提示连接超时。')
    cancelled = draft()
    before = count()
    browser.evaluate('document.querySelector("#draft-cancel").click()')
    browser.wait('document.querySelector(".draft-status")?.textContent === "已取消" && !document.querySelector("#agent-send").disabled')
    assert count() == before
    expected_history = browser.evaluate('Array.from(document.querySelectorAll(".chat-bubble")).map(n=>n.textContent)')
    reload_chat()
    assert browser.evaluate('Array.from(document.querySelectorAll(".chat-bubble")).map(n=>n.textContent)') == expected_history
    assert draft() == cancelled
    assert browser.evaluate('document.querySelector(".draft-status").textContent') == '已取消'
    assert count() == before
    browser.screenshot('agent-cancelled.png')
    print('PASS Agent 5: cancellation inserts zero tickets; refresh restores exact DB messages and cancelled latest draft')

    # Simulate a second tab cancelling after this tab displays the draft.
    new_chat()
    send('VPN连接失败，提示连接超时。')
    stale = draft()
    cancel_payload = {'action':'cancel', **stale}
    result = browser.evaluate(f'(async()=>{{const r=await fetch("/api/agent/chat",{{method:"POST",headers:{{"Content-Type":"application/json",Authorization:"Bearer "+sessionStorage.getItem("ticket.token")}},body:JSON.stringify({json.dumps(cancel_payload)})}});return r.status}})()')
    assert result == 200
    browser.evaluate('document.querySelector("#draft-confirm").click()')
    browser.wait('document.querySelector("#agent-notice")?.textContent.includes("草稿状态已变化") && document.querySelector(".draft-status")?.textContent === "已取消"')
    assert count() == before
    browser.evaluate('window.failureFetch=window.fetch;window.fetch=(url,options)=>url==="/api/agent/chat" ? Promise.resolve(new Response("{}",{status:503,headers:{"Content-Type":"application/json"}})):window.failureFetch(url,options)')
    send('查询我的工单')
    browser.wait('document.querySelector("#agent-notice").textContent.includes("系统繁忙，请稍后重试")')
    browser.evaluate('window.fetch=window.failureFetch;document.querySelector("#agent-retry").click()')
    idle()
    assert number in browser.evaluate('document.querySelector("#agent-messages").textContent')
    print('PASS Agent 6: stale action 409 rereads current draft; 503 retry recovers using real backend')

    a_cid = draft()['conversationId']
    browser.evaluate('document.querySelector("#logout").click()')
    browser.wait('location.pathname === "/login" && !!document.querySelector("#login-form")')
    assert not browser.evaluate('Object.keys(sessionStorage).some(k=>k.startsWith("ticket.agent."))')
    browser.login('bob')
    idle()
    assert browser.evaluate('document.querySelectorAll(".chat-message").length') == 0
    send('查询我的工单')
    b_text = browser.evaluate('document.querySelector("#agent-messages").textContent')
    assert 'EMP-B-001' in b_text and 'EMP-A-001' not in b_text and number not in b_text
    assert browser.evaluate('document.querySelectorAll("#list .ticket").length') == 1
    denied = browser.evaluate(f'(async()=>{{const r=await fetch("/api/agent/conversations/{a_cid}",{{headers:{{Authorization:"Bearer "+sessionStorage.getItem("ticket.token")}}}});return r.status}})()')
    assert denied == 403
    reload_chat()
    assert 'EMP-B-001' in browser.evaluate('document.querySelector("#agent-messages").textContent')
    browser.evaluate('document.querySelector("#logout").click()')
    browser.wait('location.pathname === "/login" && !!document.querySelector("#login-form")')
    browser.login('alice')
    idle()
    assert draft()['conversationId'] == a_cid
    assert 'EMP-B-001' not in browser.evaluate('document.querySelector("#agent-messages").textContent')
    print('PASS Agent 7: logout clears local chat state; B history/list isolated; backend denies A conversation; A relogin discovers own persisted session')

    browser.call('Emulation.setDeviceMetricsOverride', {'width':390,'height':844,'deviceScaleFactor':1,'mobile':True})
    browser.screenshot('mobile-agent.png')
    assert browser.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    browser.evaluate('window.expiryFetch=window.fetch;window.fetch=(url,options)=>url==="/api/agent/chat" ? Promise.resolve(new Response("{}",{status:401,headers:{"Content-Type":"application/json"}})):window.expiryFetch(url,options)')
    browser.evaluate('document.querySelector("#agent-input").value="查询我的工单";document.querySelector("#agent-form").requestSubmit()')
    browser.wait('location.pathname === "/login" && document.querySelector("#login-notice")?.textContent === "登录已过期，请重新登录"')
    assert browser.evaluate('sessionStorage.getItem("ticket.token")') is None
    assert browser.evaluate('document.querySelectorAll(".chat-message,.draft-card,#list .ticket").length') == 0
    print('PASS Agent 8: mobile layout fits viewport; Agent 401 uses existing expiry handling and clears chat/draft/tickets')


def employee_acceptance(browser, base, database):
    def navigate(path):
        browser.navigate(base + path)

    def login(username):
        browser.login(username)
        browser.wait('location.pathname === "/tickets" && !!document.querySelector("#refresh") && !document.querySelector("#refresh").disabled')

    def rows_for(employee):
        with closing(sqlite3.connect(database)) as db:
            return db.execute('SELECT ticket_number, title, description, status FROM tickets WHERE employee_id = ? ORDER BY ticket_number', (employee,)).fetchall()

    def verify_rows(employee):
        actual = browser.evaluate('Array.from(document.querySelectorAll("#tickets-table tbody tr")).map(row => Array.from(row.cells).map(cell=>cell.textContent))')
        labels = {'OPEN': '待接单', 'IN_PROGRESS': '处理中', 'COMPLETED':'已完成', 'CLOSED': '已关闭（历史）'}
        expected = [[number, title, description, labels[status]] for number, title, description, status in rows_for(employee)]
        assert sorted(actual) == sorted(expected), (actual, expected)
        assert browser.evaluate('Array.from(document.querySelectorAll("#tickets-table th")).map(n=>n.textContent)') == ['工单号', '标题', '描述', '状态']

    def logout():
        browser.evaluate('document.querySelector("#logout").click()')
        browser.wait('location.pathname === "/login" && !!document.querySelector("#login-form")')
        assert browser.evaluate('sessionStorage.getItem("ticket.token")') is None
        assert browser.evaluate('sessionStorage.getItem("ticket.user")') is None
        assert browser.evaluate('document.querySelectorAll("#list .ticket").length') == 0

    navigate('/tickets')
    browser.wait('location.pathname === "/login" && !!document.querySelector("#login-form")')
    browser.screenshot('employee-login.png')
    browser.evaluate('document.querySelector("#login-form").requestSubmit()')
    browser.wait('document.querySelector("#error")?.textContent.includes("请填写完整")')
    browser.login('alice', 'wrong')
    browser.wait('document.querySelector("#error")?.textContent === "账号或密码错误"')
    assert browser.evaluate('!document.querySelector("#login-button").disabled && document.querySelector("#login-button").textContent === "登录"')
    print('PASS 1: missing token redirect; blank credentials; wrong password and button recovery')

    browser.evaluate('window.realFetch=window.fetch; window.fetch=(url, options)=>String(url).includes("/api/auth/login") ? Promise.reject(new TypeError("network failure")) : window.realFetch(url,options)')
    browser.login('alice')
    browser.wait('document.querySelector("#error")?.textContent === "登录失败，请稍后重试"')
    assert browser.evaluate('!document.querySelector("#login-button").disabled')
    browser.evaluate('window.fetch=async(url, options)=>{if(String(url).includes("/api/auth/login")){window.loginCount=(window.loginCount||0)+1; await new Promise(r=>setTimeout(r,600));}return window.realFetch(url, options)}')
    browser.login('alice')
    browser.wait('document.querySelector("#login-button")?.textContent === "登录中"')
    assert browser.evaluate('document.querySelector("#login-button").disabled')
    browser.evaluate('document.querySelector("#login-form").requestSubmit()')
    assert browser.evaluate('window.loginCount') == 1
    browser.wait('location.pathname === "/tickets" && document.querySelectorAll("#list .ticket").length === 2')
    verify_rows('E001')
    assert 'alice' in browser.evaluate('document.querySelector("#identity").textContent')
    assert browser.evaluate('JSON.parse(sessionStorage.getItem("ticket.user")).username') == 'alice'
    browser.screenshot('employee-tickets.png')
    print('PASS 2: login network failure; busy/duplicate-click guard; A sees exactly two database-matching tickets')

    calls = browser.me_requests
    browser.call('Page.reload')
    browser.wait('document.querySelectorAll("#list .ticket").length === 2')
    verify_rows('E001')
    assert browser.me_requests > calls
    print('PASS 3: refresh restores identity through /me and reloads A tickets')

    browser.evaluate('window.realFetch=window.fetch; window.failTickets=true; window.fetch=async(url,options)=>{if(String(url)==="/api/tickets" && window.failTickets){window.failTickets=false; return new Response(JSON.stringify({error:"simulated failure"}),{status:500,headers:{"Content-Type":"application/json"}});}return window.realFetch(url,options)}; document.querySelector("#refresh").click()')
    browser.wait('document.querySelector("#list")?.textContent.includes("工单加载失败") && !!document.querySelector("#retry")')
    assert browser.evaluate('document.querySelectorAll("#list .ticket").length') == 0
    browser.screenshot('employee-retry.png')
    browser.evaluate('document.querySelector("#retry").click()')
    browser.wait('document.querySelectorAll("#list .ticket").length === 2')
    verify_rows('E001')
    print('PASS 4: ticket failure clears list; retry reloads real records')

    browser.evaluate('window.fetch=async(url,options)=>{if(String(url)==="/api/tickets")await new Promise(r=>setTimeout(r,700));return window.realFetch(url,options)}; document.querySelector("#refresh").click()')
    browser.wait('document.querySelector("#list")?.textContent.includes("正在加载工单")')
    browser.wait('document.querySelectorAll("#list .ticket").length === 2')
    logout()
    login('bob')
    verify_rows('E002')
    assert browser.evaluate('document.querySelectorAll("#list .ticket").length') == 1
    assert browser.evaluate('JSON.parse(sessionStorage.getItem("ticket.user")).username') == 'bob'
    print('PASS 5: loading indicator; logout clears session; B sees only B ticket')

    logout()
    login('empty')
    browser.wait('document.querySelector("#list")?.textContent.includes("您目前没有工单")')
    assert browser.evaluate('document.querySelectorAll("#list .ticket").length') == 0
    print('PASS 6: employee without tickets sees exact empty state')

    logout()
    login('alice')
    token = browser.evaluate('sessionStorage.getItem("ticket.token")')
    import hashlib
    with closing(sqlite3.connect(database)) as db, db:
        db.execute('UPDATE sessions SET expires_at = 0 WHERE token_hash = ?', (hashlib.sha256(token.encode()).hexdigest(),))
    browser.call('Page.reload')
    browser.wait('location.pathname === "/login" && document.querySelector("#login-notice")?.textContent === "登录已过期，请重新登录"')
    assert browser.evaluate('sessionStorage.getItem("ticket.token")') is None
    assert browser.evaluate('sessionStorage.getItem("ticket.user")') is None
    login('alice')
    browser.evaluate('window.realFetch=window.fetch; window.fetch=(url,options)=>String(url)==="/api/tickets" ? Promise.resolve(new Response("{}",{status:401,headers:{"Content-Type":"application/json"}})) : window.realFetch(url,options); document.querySelector("#refresh").click()')
    browser.wait('location.pathname === "/login" && document.querySelector("#login-notice")?.textContent === "登录已过期，请重新登录"')
    assert browser.evaluate('sessionStorage.getItem("ticket.token")') is None
    print('PASS 7: expired /me and ticket API 401 clear identity/data and show login expiry notice')

    browser.login('xiaoli')
    browser.wait('document.querySelector("#error")?.textContent === "该账号没有员工页面访问权限"')
    navigate('/tickets')
    browser.wait('!!document.querySelector(".denied")')
    assert '该账号没有员工页面访问权限' in browser.evaluate('document.body.innerText')
    browser.evaluate('sessionStorage.clear()')
    navigate('/login')
    browser.wait('!!document.querySelector("#login-form")')
    browser.call('Emulation.setDeviceMetricsOverride', {'width':390,'height':844,'deviceScaleFactor':1,'mobile':True})
    browser.screenshot('mobile-login.png')
    assert browser.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    login('alice')
    verify_rows('E001')
    browser.screenshot('mobile-tickets.png')
    assert browser.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    print('PASS 8: IT employee-page permission denial; mobile login and ticket layouts')


class Browser:
    def __init__(self, url):
        self.socket = websocket.create_connection(url, timeout=20, suppress_origin=True)
        self.sequence = 0
        self.me_requests = 0

    def call(self, method, params=None):
        self.sequence += 1
        sequence = self.sequence
        self.socket.send(json.dumps({'id': sequence, 'method': method, 'params': params or {}}))
        while True:
            message = json.loads(self.socket.recv())
            if message.get('method') == 'Network.requestWillBeSent':
                if message['params']['request']['url'].endswith('/api/auth/me'):
                    self.me_requests += 1
            if message.get('id') == sequence:
                if 'error' in message:
                    raise AssertionError(message['error'])
                return message.get('result', {})

    def evaluate(self, expression):
        result = self.call('Runtime.evaluate', {'expression': expression, 'returnByValue': True,
                                                'awaitPromise': True})
        if 'exceptionDetails' in result:
            raise AssertionError(result['exceptionDetails'])
        return result.get('result', {}).get('value')

    def wait(self, expression):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                if self.evaluate(expression):
                    return
            except AssertionError as error:
                if 'context' not in str(error).lower():
                    raise
            time.sleep(0.05)
        raise AssertionError(f'Browser timed out: {expression}; page={self.evaluate("document.body.innerText")}')

    def navigate(self, url):
        origin = self.evaluate('performance.timeOrigin')
        self.call('Page.navigate', {'url': url})
        self.wait(f'performance.timeOrigin !== {origin} && document.readyState === "complete"')

    def login(self, username, password='DemoPass!2026'):
        self.wait('!!document.querySelector("#login-form")')
        self.evaluate(f'document.querySelector("#username").value = {json.dumps(username)}; '
                      f'document.querySelector("#password").value = {json.dumps(password)}; '
                      'document.querySelector("#login-form").requestSubmit();')

    def screenshot(self, name):
        output = ROOT / 'outputs' / 'browser-qa'
        output.mkdir(parents=True, exist_ok=True)
        data = self.call('Page.captureScreenshot', {'captureBeyondViewport': True})['data']
        (output / name).write_bytes(base64.b64decode(data))


def main():
    edge = os.environ.get('EDGE_PATH') or shutil.which('msedge')
    edge = edge or r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
    if not Path(edge).is_file():
        raise SystemExit('Microsoft Edge not found; set EDGE_PATH to the browser executable.')
    temp_root = ROOT / '.test-tmp'
    temp_root.mkdir(exist_ok=True)
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    # Chromium may keep profile files briefly after exit on Windows. Keep its
    # uniquely named profile in the ignored workspace directory if still locked.
    with TemporaryDirectory(dir=temp_root, prefix='browser-', ignore_cleanup_errors=True) as directory:
        path = Path(directory)
        database = path / 'browser.sqlite3'
        app = create_app(database)
        import ticket_app
        ticket_app.call_agent_model = browser_model
        seeded = app.test_cli_runner().invoke(args=['seed-demo-users'], env={'TICKET_DEMO_PASSWORD':'DemoPass!2026'})
        assert seeded.exit_code == 0, seeded.output
        with closing(sqlite3.connect(database)) as db, db:
            password_hash = db.execute("SELECT password_hash FROM users WHERE username = 'alice'").fetchone()[0]
            li_id = db.execute("SELECT id FROM users WHERE username = 'xiaoli'").fetchone()[0]
            db.execute("INSERT INTO users(id, employee_id, role, username, password_hash) VALUES ('empty-user', 'E003', 'EMPLOYEE', 'empty', ?)", (password_hash,))
            db.executemany('INSERT INTO tickets(ticket_number, employee_id, idempotency_key, title, description, status, assignee_id) VALUES (?, ?, ?, ?, ?, ?, ?)', [
                ('EMP-A-001', 'E001', 'browser-a-1', 'VPN 连接失败', '连接办公 VPN 时提示连接超时。', 'OPEN', None),
                ('EMP-A-002', 'E001', 'browser-a-2', '打印机无法打印', '文档已发送至打印队列，但设备没有响应。', 'IN_PROGRESS', li_id),
                ('EMP-B-001', 'E002', 'browser-b-1', '邮件发送异常', '邮件发送功能已恢复正常。', 'CLOSED', li_id),
            ])
        server = make_server('127.0.0.1', 0, app, threaded=True)
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        profile = path / 'edge-profile'
        process = subprocess.Popen([
            str(edge), '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
            '--remote-debugging-port=0', f'--user-data-dir={profile}', 'about:blank',
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        browser = None
        try:
            deadline = time.monotonic() + 25
            active_port = profile / 'DevToolsActivePort'
            while not active_port.exists() and time.monotonic() < deadline:
                time.sleep(0.1)
            assert active_port.exists(), 'Headless Edge did not open its debugging port'
            port = active_port.read_text().splitlines()[0]
            with urlopen(f'http://127.0.0.1:{port}/json/list') as response:
                pages = json.load(response)
            browser = Browser(next(page['webSocketDebuggerUrl'] for page in pages if page['type'] == 'page'))
            for method in ['Page.enable', 'Runtime.enable', 'Network.enable']:
                browser.call(method)
            browser.call('Emulation.setDeviceMetricsOverride', {'width': 1440, 'height': 1000,
                                                               'deviceScaleFactor': 1, 'mobile': False})
            employee_acceptance(browser, base, database)
            agent_acceptance(browser, base, database)
            admin_acceptance(browser, base, database)
            history_acceptance(browser, base, database)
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
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()
    print('Browser smoke: PASS; screenshots: outputs/browser-qa/')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # A traceback could print source containing fixture login credentials.
        # Keep failure diagnostics useful without revealing the practice password.
        redactor=Redactor([Browser.login.__defaults__[0]])
        print(json.dumps(redactor.clean({'passed':False,'errorType':type(error).__name__,
                                        'detail':str(error),
                                        'frames':[{'file':Path(frame.filename).name,
                                                   'line':frame.lineno,'function':frame.name}
                                                  for frame in traceback.extract_tb(error.__traceback__)]}),
                         ensure_ascii=False),flush=True)
        sys.exit(1)
