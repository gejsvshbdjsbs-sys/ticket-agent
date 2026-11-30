"""IT browser acceptance; called by browser_smoke against its temporary DB."""
from contextlib import closing
import hashlib
import json
import sqlite3


def admin_acceptance(browser, base, database):
    def rows(sql, args=()):
        with closing(sqlite3.connect(database)) as db:
            return db.execute(sql, args).fetchall()

    def wait_admin():
        browser.wait('location.pathname === "/admin/tickets" && !!document.querySelector("#refresh") && !document.querySelector("#refresh").disabled')

    def idle_agent():
        browser.wait('!!document.querySelector("#agent-send") && !document.querySelector("#agent-send").disabled')

    def logout(path):
        browser.evaluate('document.querySelector("#logout").click()')
        browser.wait(f'location.pathname === {json.dumps(path)} && !!document.querySelector("#login-form")')
        assert browser.evaluate('sessionStorage.getItem("ticket.token")') is None
        assert browser.evaluate('sessionStorage.getItem("ticket.user")') is None
        assert browser.evaluate('document.querySelectorAll(".admin-ticket,.chat-message,.draft-card").length') == 0

    def click_ticket(kind, number):
        browser.evaluate(f'Array.from(document.querySelectorAll("#{kind}-list .admin-ticket")).find(n=>n.dataset.number==={json.dumps(number)}).querySelector("button").click()')

    def numbers(kind):
        return browser.evaluate(f'Array.from(document.querySelectorAll("#{kind}-list .admin-ticket")).map(n=>n.dataset.number)')

    def verify_queues(username):
        actual = browser.evaluate('Object.fromEntries(["pending","assigned"].map(kind=>[kind,Array.from(document.querySelectorAll(`#${kind}-list .admin-ticket`)).map(n=>[n.dataset.number,n.querySelector("h3").textContent,n.querySelector(".admin-description").textContent])]))')
        user_id = rows('SELECT id FROM users WHERE username=?', (username,))[0][0]
        expected_pending = rows("SELECT ticket_number,title,description FROM tickets WHERE status='OPEN'")
        expected_assigned = rows("SELECT ticket_number,title,description FROM tickets WHERE assignee_id=? AND status='IN_PROGRESS'", (user_id,))
        assert sorted(map(tuple,actual['pending'])) == sorted(expected_pending), actual
        assert sorted(map(tuple,actual['assigned'])) == sorted(expected_assigned), actual

    browser.call('Emulation.setDeviceMetricsOverride', {'width':1440,'height':1000,'deviceScaleFactor':1,'mobile':False})
    # This fixture gives Wang a genuine active ticket independent of Li's queue.
    with closing(sqlite3.connect(database)) as db, db:
        wang_id = db.execute("SELECT id FROM users WHERE username='xiaowang'").fetchone()[0]
        db.execute("INSERT INTO tickets(ticket_number,employee_id,idempotency_key,title,description,status,assignee_id) VALUES('WANG-OWN','E002','admin-wang','办公软件故障','软件启动后无响应','IN_PROGRESS',?)", (wang_id,))
    baseline = rows('SELECT COUNT(*) FROM tickets')[0][0]
    browser.navigate(base + '/login')
    browser.login('alice')
    idle_agent()
    browser.evaluate('document.querySelector("#agent-new").click();document.querySelector("#agent-input").value="VPN连接失败，提示连接超时。";document.querySelector("#agent-form").requestSubmit()')
    browser.wait('!!document.querySelector("#draft-confirm") && !document.querySelector("#draft-confirm").disabled')
    assert rows('SELECT COUNT(*) FROM tickets')[0][0] == baseline
    draft_id = browser.evaluate('document.querySelector(".draft-card").dataset.draftId')
    browser.evaluate('document.querySelector("#draft-confirm").click()')
    browser.wait('document.querySelector(".draft-status")?.textContent === "已提交" && !document.querySelector("#agent-send").disabled')
    number = rows('SELECT ticket_number FROM agent_drafts WHERE draft_id=?', (draft_id,))[0][0]
    assert rows('SELECT COUNT(*) FROM tickets')[0][0] == baseline + 1
    logout('/login')
    browser.navigate(base + '/admin/tickets')
    browser.wait('location.pathname === "/admin/login" && !!document.querySelector("#login-form")')
    browser.screenshot('admin-login.png')
    browser.evaluate('document.querySelector("#login-form").requestSubmit()')
    browser.wait('document.querySelector("#error")?.textContent.includes("请填写完整")')
    browser.login('xiaoli', 'wrong')
    browser.wait('document.querySelector("#error")?.textContent === "账号或密码错误"')
    assert browser.evaluate('!document.querySelector("#login-button").disabled')
    browser.login('alice')
    browser.wait('document.querySelector("#error")?.textContent === "该账号没有 IT 管理权限"')
    browser.navigate(base + '/admin/tickets')
    browser.wait('!!document.querySelector(".denied")')
    assert '该账号没有 IT 管理权限' in browser.evaluate('document.body.innerText')
    statuses = browser.evaluate(f'(async()=>{{const headers={{Authorization:"Bearer "+sessionStorage.getItem("ticket.token")}};const results=[];for(const [path,method] of [["/api/it/tickets/pending","GET"],["/api/it/tickets/assigned","GET"],["/api/tickets/{number}/claim","POST"],["/api/tickets/{number}/close","POST"]]){{const response=await fetch(path,{{headers,method}});results.push(response.status)}}return results}})()')
    assert statuses == [403,403,403,403]
    print('PASS Admin 1: A creates through Agent; unauthenticated redirect; bad password; employee page/API permission denial')

    browser.navigate(base + '/admin/login')
    me_calls = browser.me_requests
    browser.evaluate('window.originalFetch=window.fetch;window.adminLogins=0;window.fetch=async(url,options)=>{if(url==="/api/auth/login"){window.adminLogins++;await new Promise(r=>setTimeout(r,500))}return window.originalFetch(url,options)}')
    browser.login('xiaoli')
    browser.wait('document.querySelector("#login-button")?.textContent === "登录中"')
    assert browser.evaluate('document.querySelector("#login-button").disabled')
    browser.evaluate('document.querySelector("#login-form").requestSubmit()')
    assert browser.evaluate('window.adminLogins') == 1
    wait_admin()
    assert browser.me_requests >= me_calls + 2
    verify_queues('xiaoli')
    assert number in numbers('pending') and 'WANG-OWN' not in numbers('assigned')
    browser.screenshot('it-admin.png')
    browser.evaluate('window.adminFetch=window.fetch;window.claimCalls=0;window.fetch=async(url,options)=>{if(url.endsWith("/claim")){window.claimCalls++;await new Promise(r=>setTimeout(r,500))}return window.adminFetch(url,options)}')
    click_ticket('pending', number)
    browser.wait('Array.from(document.querySelectorAll("#pending-list button")).some(b=>b.disabled && b.textContent==="接单中")')
    # Dispatching directly bypasses the DOM disabled guard; the operation guard
    # must still prevent a second HTTP request.
    browser.evaluate(f'Array.from(document.querySelectorAll("#pending-list .admin-ticket")).find(n=>n.dataset.number==={json.dumps(number)}).querySelector("button").dispatchEvent(new MouseEvent("click"))')
    browser.wait(f'Array.from(document.querySelectorAll("#assigned-list .admin-ticket")).some(n=>n.dataset.number==={json.dumps(number)}) && !document.querySelector("#refresh").disabled')
    assert browser.evaluate('window.claimCalls') == 1
    verify_queues('xiaoli')
    li_id = rows("SELECT id FROM users WHERE username='xiaoli'")[0][0]
    assert rows('SELECT status,assignee_id FROM tickets WHERE ticket_number=?', (number,)) == [('IN_PROGRESS',li_id)]
    origin = browser.evaluate('performance.timeOrigin')
    me_calls = browser.me_requests
    browser.call('Page.reload')
    browser.wait(f'performance.timeOrigin !== {origin} && !!document.querySelector("#refresh") && !document.querySelector("#refresh").disabled')
    assert browser.me_requests > me_calls
    verify_queues('xiaoli')
    print('PASS Admin 2: IT login checks /me; lists match DB; claim duplicate guard; own assigned queue and refresh restoration')

    logout('/admin/login')
    browser.login('xiaowang')
    wait_admin()
    verify_queues('xiaowang')
    assert numbers('assigned') == ['WANG-OWN'] and number not in numbers('assigned')
    browser.screenshot('admin-wang.png')
    logout('/admin/login')
    browser.login('xiaoli')
    wait_admin()
    click_ticket('assigned', number)
    browser.wait('document.querySelector("#close-dialog").open')
    assert browser.evaluate('document.querySelector("#close-ticket-number").textContent') == number
    assert browser.evaluate('document.querySelector("#close-ticket-title").textContent') == 'VPN 连接失败'
    browser.screenshot('admin-close-confirm.png')
    browser.evaluate('document.querySelector("#close-cancel").click()')
    assert rows('SELECT status FROM tickets WHERE ticket_number=?', (number,)) == [('IN_PROGRESS',)]
    click_ticket('assigned', number)
    browser.evaluate('window.adminFetch=window.fetch;window.closeCalls=0;window.fetch=async(url,options)=>{if(url.endsWith("/complete")){window.closeCalls++;await new Promise(r=>setTimeout(r,500))}return window.adminFetch(url,options)};document.querySelector("#resolution-summary").value="已修复并验证恢复正常";document.querySelector("#close-confirm").click()')
    browser.wait('document.querySelector("#close-confirm").disabled && document.querySelector("#close-confirm").textContent === "提交中"')
    browser.evaluate('document.querySelector("#close-confirm").dispatchEvent(new MouseEvent("click"))')
    browser.wait(f'!document.querySelector("#close-dialog").open && !document.querySelector("#refresh").disabled && !Array.from(document.querySelectorAll("#assigned-list .admin-ticket")).some(n=>n.dataset.number==={json.dumps(number)})')
    assert browser.evaluate('window.closeCalls') == 1
    verify_queues('xiaoli')
    assert rows('SELECT employee_id,assignee_id,status FROM tickets WHERE ticket_number=?', (number,)) == [('E001',li_id,'COMPLETED')]
    assert rows('SELECT COUNT(*) FROM tickets')[0][0] == baseline + 1
    print('PASS Admin 3: Wang sees own assigned records; completion confirms exact number/title; cancel does not mutate; one completion updates DB/removes row')

    logout('/admin/login')
    browser.navigate(base + '/login')
    browser.login('alice')
    idle_agent()
    browser.evaluate('document.querySelector("#agent-input").value="查询我的工单";document.querySelector("#agent-form").requestSubmit()')
    idle_agent()
    reply = browser.evaluate('Array.from(document.querySelectorAll(".from-agent .chat-bubble")).at(-1).textContent')
    assert number in reply and '已完成' in reply
    tool_result = json.loads(rows("SELECT content FROM agent_messages WHERE tool_name='query_my_tickets' ORDER BY id DESC LIMIT 1")[0][0])
    assert next(t for t in tool_result if t['ticketNumber'] == number)['status'] == 'COMPLETED'
    browser.screenshot('employee-closed-from-admin.png')
    logout('/login')
    browser.navigate(base + '/admin/login')
    browser.login('xiaoli')
    wait_admin()
    print('PASS Admin 4: A Agent query reports the same real ticket COMPLETED; tool result agrees with database')

    for kind in ('pending','assigned'):
        browser.evaluate(f'window.retryFetch=window.fetch;window.failQueue="{kind}";window.fetch=async(url,options)=>{{if(url==="/api/it/tickets/"+window.failQueue){{window.failQueue="";return new Response("{{}}",{{status:500,headers:{{"Content-Type":"application/json"}}}})}}return window.retryFetch(url,options)}};document.querySelector("#refresh").click()')
        browser.wait(f'!!document.querySelector("#{kind}-retry") && !document.querySelector("#refresh").disabled')
        other = 'assigned' if kind == 'pending' else 'pending'
        assert len(numbers(other)) > 0
        assert numbers(kind) == []
        browser.screenshot(f'admin-{kind}-retry.png')
        browser.evaluate(f'document.querySelector("#{kind}-retry").click()')
        browser.wait(f'!document.querySelector("#{kind}-retry") && !document.querySelector("#refresh").disabled')
        verify_queues('xiaoli')
        browser.evaluate('window.fetch=window.retryFetch')
    browser.evaluate('window.loadingFetch=window.fetch;window.fetch=async(url,options)=>{if(url.startsWith("/api/it/tickets/"))await new Promise(r=>setTimeout(r,700));return window.loadingFetch(url,options)};document.querySelector("#refresh").click()')
    browser.wait('document.querySelector("#pending-list").textContent.includes("正在加载待接工单") && document.querySelector("#assigned-list").textContent.includes("正在加载我的处理中")')
    browser.wait('!document.querySelector("#refresh").disabled')
    browser.evaluate('window.fetch=window.loadingFetch')
    verify_queues('xiaoli')
    print('PASS Admin 5: independent list failures/retries preserve the other list; both loading states and DB-matching recovery')

    stale_number = rows("SELECT ticket_number FROM tickets WHERE status='OPEN' ORDER BY id LIMIT 1")[0][0]
    competitor = browser.evaluate(f'(async()=>{{const login=await fetch("/api/auth/login",{{method:"POST",headers:{{"Content-Type":"application/json"}},body:JSON.stringify({{username:"xiaowang",password:"DemoPass!2026"}})}});const user=await login.json();const result=await fetch("/api/tickets/{stale_number}/claim",{{method:"POST",headers:{{Authorization:"Bearer "+user.token}}}});return result.status}})()')
    assert competitor == 200
    click_ticket('pending', stale_number)
    browser.wait('document.querySelector("#admin-notice").textContent === "工单状态已变化" && !document.querySelector("#refresh").disabled')
    assert stale_number not in numbers('pending') and stale_number not in numbers('assigned')
    assert rows('SELECT assignee_id FROM tickets WHERE ticket_number=?', (stale_number,)) == [(wang_id,)]
    failed_close = numbers('assigned')[0]
    browser.evaluate('window.closeFailureFetch=window.fetch;window.fetch=(url,options)=>url.endsWith("/complete")?Promise.resolve(new Response("{}",{status:500,headers:{"Content-Type":"application/json"}})):window.closeFailureFetch(url,options)')
    click_ticket('assigned', failed_close)
    browser.evaluate('document.querySelector("#resolution-summary").value="已修复并验证恢复正常";document.querySelector("#close-confirm").click()')
    browser.wait('document.querySelector("#complete-error").textContent.includes("操作失败") && document.querySelector("#close-dialog").open')
    assert rows('SELECT status FROM tickets WHERE ticket_number=?', (failed_close,)) == [('IN_PROGRESS',)]
    browser.evaluate('document.querySelector("#close-cancel").click();window.fetch=window.closeFailureFetch;document.querySelector("#refresh").click()')
    browser.wait('!document.querySelector("#refresh").disabled')
    verify_queues('xiaoli')
    print('PASS Admin 6: actual competing claim yields 409 and refresh; close failure preserves row and allows refresh')

    # Change only the disposable fixture to exercise genuine empty responses.
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE tickets SET status='COMPLETED' WHERE status='OPEN' OR assignee_id=?", (li_id,))
    browser.evaluate('document.querySelector("#refresh").click()')
    browser.wait('document.querySelector("#pending-list").textContent.includes("暂无待接工单") && document.querySelector("#assigned-list").textContent.includes("暂无处理中工单")')
    verify_queues('xiaoli')
    browser.screenshot('admin-empty.png')
    browser.call('Emulation.setDeviceMetricsOverride', {'width':390,'height':844,'deviceScaleFactor':1,'mobile':True})
    browser.screenshot('mobile-admin.png')
    assert browser.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    browser.evaluate('window.expiryFetch=window.fetch;window.fetch=(url,options)=>url==="/api/it/tickets/assigned"?Promise.resolve(new Response("{}",{status:401,headers:{"Content-Type":"application/json"}})):window.expiryFetch(url,options);document.querySelector("#refresh").click()')
    browser.wait('location.pathname === "/admin/login" && document.querySelector("#login-notice")?.textContent === "登录已过期，请重新登录"')
    assert browser.evaluate('sessionStorage.getItem("ticket.token")') is None
    assert browser.evaluate('sessionStorage.getItem("ticket.user")') is None
    assert browser.evaluate('document.querySelectorAll(".admin-ticket").length') == 0
    browser.screenshot('mobile-admin-login.png')
    assert browser.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    print('PASS Admin 7: real empty queues; mobile layout; assigned 401 clears both lists and session and returns to admin login')

    browser.login('xiaoli')
    wait_admin()
    token = browser.evaluate('sessionStorage.getItem("ticket.token")')
    with closing(sqlite3.connect(database)) as db, db:
        db.execute('UPDATE sessions SET expires_at=0 WHERE token_hash=?', (hashlib.sha256(token.encode()).hexdigest(),))
    browser.call('Page.reload')
    browser.wait('location.pathname === "/admin/login" && document.querySelector("#login-notice")?.textContent === "登录已过期，请重新登录"')
    assert browser.evaluate('sessionStorage.getItem("ticket.token")') is None
    assert browser.evaluate('sessionStorage.getItem("ticket.user")') is None
    print('PASS Admin 8: genuinely expired server session is rejected by /me on refresh and clears cached identity')
