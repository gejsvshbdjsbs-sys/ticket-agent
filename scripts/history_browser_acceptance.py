"""UI checks for clarification, completion and paginated personal history."""
from contextlib import closing
import json
import sqlite3
from pathlib import Path


def history_acceptance(browser,base,database):
    def rows(sql,args=()):
        with closing(sqlite3.connect(database)) as db:
            return db.execute(sql,args).fetchall()
    def idle():
        browser.wait('!!document.querySelector("#agent-send") && !document.querySelector("#agent-send").disabled')
    def admin():
        browser.wait('location.pathname==="/admin/tickets" && !!document.querySelector("#refresh") && !document.querySelector("#refresh").disabled')
    def send(message):
        idle()
        browser.evaluate(f'document.querySelector("#agent-input").value={json.dumps(message)};document.querySelector("#agent-form").requestSubmit()')
        idle()
    def fetch(method,path,body=None):
        return browser.evaluate(f'(async()=>{{const r=await fetch({json.dumps(path)},{{method:{json.dumps(method)},headers:{{Authorization:"Bearer "+sessionStorage.getItem("ticket.token"),"Content-Type":"application/json"}},...({json.dumps(body)}===null?{{}}:{{body:JSON.stringify({json.dumps(body)})}})}});return {{status:r.status,body:await r.json()}}}})()')
    def card(queue,number):
        return f'Array.from(document.querySelectorAll("#{queue}-list .admin-ticket")).find(n=>n.dataset.number==={json.dumps(number)})'
    def logout():
        browser.evaluate('document.querySelector("#logout").click()')
        browser.wait('!!document.querySelector("#login-form")')

    # Enough genuine historical rows to exercise a second page, including NULL
    # end times. Fixtures belong to distinct IT users, not client-side filters.
    with closing(sqlite3.connect(database)) as db,db:
        li=db.execute("SELECT id FROM users WHERE username='xiaoli'").fetchone()[0]
        wang=db.execute("SELECT id FROM users WHERE username='xiaowang'").fetchone()[0]
        for index in range(23):
            db.execute("INSERT INTO tickets(ticket_number,employee_id,idempotency_key,title,description,status,assignee_id) VALUES(?,?,?,?,?,'CLOSED',?)",
                       (f'HIST-NULL-{index:02}','E002',f'history-null-{index}',f'历史问题 {index}','这是一条需要展开查看的完整原始问题描述。',li))
        db.execute("INSERT INTO tickets(ticket_number,employee_id,idempotency_key,title,description,status,assignee_id,resolution_summary,completed_at) VALUES('WANG-HISTORY','E002','wang-history','小王完成记录','软件异常','COMPLETED',?,'升级客户端并验证','2025-01-01T00:00:00Z')",(wang,))
    baseline=rows('SELECT COUNT(*) FROM tickets')[0][0]
    browser.call('Emulation.setDeviceMetricsOverride',{'width':1440,'height':1000,'deviceScaleFactor':1,'mobile':False})
    browser.navigate(base+'/login'); browser.login('alice'); idle()
    browser.evaluate('document.querySelector("#agent-new").click()')
    send('系统卡，进不去')
    assert '页面响应慢' in browser.evaluate('document.querySelector("#agent-messages").textContent')
    assert browser.evaluate('document.querySelectorAll(".draft-card").length')==0
    original='VPN连不尚，提示连接超市；请保留 ACME-VPN 和 E-809，我已重启客户端。'
    send(original)
    first=browser.evaluate('({conversationId:document.querySelector("#agent-conversation").value,draftId:document.querySelector(".draft-card").dataset.draftId,draftVersion:Number(document.querySelector(".draft-card").dataset.version)})')
    assert '连接超时' in browser.evaluate('document.querySelector(".draft-description").textContent')
    assert rows("SELECT content FROM agent_messages WHERE role='user' ORDER BY id DESC LIMIT 1")[0][0]==original
    browser.evaluate('document.querySelector("#draft-modify").click()')
    send('修改：今天上午开始连接失败，重启后仍提示连接超时。')
    latest=browser.evaluate('({conversationId:document.querySelector("#agent-conversation").value,draftId:document.querySelector(".draft-card").dataset.draftId,draftVersion:Number(document.querySelector(".draft-card").dataset.version)})')
    assert latest['draftVersion']==first['draftVersion']+1
    assert fetch('POST','/api/agent/chat',{'action':'confirm',**first})['status']==409
    assert rows('SELECT COUNT(*) FROM tickets')[0][0]==baseline
    browser.evaluate('document.querySelector("#draft-confirm").click()')
    browser.wait('document.querySelector(".draft-status")?.textContent==="已提交" && !document.querySelector("#agent-send").disabled')
    replay=fetch('POST','/api/agent/chat',{'action':'confirm',**latest})
    assert replay['status']==200
    number=replay['body']['ticket']['ticketNumber']
    assert rows('SELECT COUNT(*) FROM tickets')[0][0]==baseline+1
    assert fetch('GET','/api/it/tickets/history')['status']==403
    assert fetch('POST',f'/api/tickets/{number}/complete',{'resolutionSummary':'冒充处理'})['status']==403
    print('PASS Improvement 1: clarification before draft; normalized text/raw message; old version 409; latest confirmation/replay one insert; employee 403')

    logout(); browser.navigate(base+'/admin/login'); browser.login('xiaoli'); admin()
    browser.evaluate(card('pending',number)+'.querySelector("button").click()')
    browser.wait(card('assigned',number)+' && !document.querySelector("#refresh").disabled')
    browser.evaluate(card('assigned',number)+'.querySelector("button").click()')
    assert browser.evaluate('document.querySelector("#close-heading").textContent')=='是否确认已完成该工单？'
    assert browser.evaluate('document.querySelector("#close-ticket-number").textContent')==number
    browser.evaluate('document.querySelector("#close-confirm").click()')
    assert browser.evaluate('document.querySelector("#complete-error").textContent')=='请填写处理说明'
    assert rows('SELECT status FROM tickets WHERE ticket_number=?',(number,))==[('IN_PROGRESS',)]
    browser.evaluate('window.completionFetch=window.fetch;window.completionCount=0;window.fetch=async(url,options)=>{if(url.endsWith("/complete")){window.completionCount++;await new Promise(r=>setTimeout(r,600))}return window.completionFetch(url,options)};document.querySelector("#resolution-summary").value="重新配置客户端并验证 VPN 连接正常";document.querySelector("#close-confirm").click()')
    browser.wait('document.querySelector("#close-confirm").disabled && document.querySelector("#resolution-summary").disabled')
    browser.evaluate('document.querySelector("#close-confirm").dispatchEvent(new MouseEvent("click"))')
    browser.wait('!document.querySelector("#close-dialog").open && !document.querySelector("#refresh").disabled')
    assert browser.evaluate('window.completionCount')==1
    saved=rows('SELECT status,resolution_summary,completed_at,assignee_id FROM tickets WHERE ticket_number=?',(number,))[0]
    assert saved[0]=='COMPLETED' and saved[1]=='重新配置客户端并验证 VPN 连接正常' and saved[2] and saved[3]==li
    assert not browser.evaluate(card('assigned',number))
    assert browser.evaluate(card('history',number)+'.querySelector(".history-resolution").textContent')==saved[1]
    browser.evaluate(card('history',number)+'.querySelector("summary").click()')
    assert browser.evaluate(card('history',number)+'.querySelector("details").open')
    assert browser.evaluate(card('history',number)+'.querySelector(".admin-description").textContent')==replay['body']['ticket']['description']
    browser.screenshot('completion-history.png')
    again=fetch('POST',f'/api/tickets/{number}/complete',{'resolutionSummary':saved[1]})
    assert again['status']==200 and again['body']['completedAt']==saved[2]
    print('PASS Improvement 2: required resolution; duplicate click guard; COMPLETED DB row and first timestamp; history entry and expandable original description')

    seen=[]
    while True:
        admin()
        seen+=browser.evaluate('Array.from(document.querySelectorAll("#history-list .history-ticket")).map(n=>n.dataset.number)')
        if browser.evaluate('document.querySelector("#history-next").disabled'):
            break
        browser.evaluate('document.querySelector("#history-next").click()')
    expected={t[0] for t in rows("SELECT ticket_number FROM tickets WHERE assignee_id=? AND status IN ('COMPLETED','CLOSED')",(li,))}
    assert len(seen)==len(set(seen)) and set(seen)==expected
    legacy=card('history','HIST-NULL-00')
    assert browser.evaluate(legacy+'.querySelector(".badge").textContent')=='已关闭（历史）'
    assert browser.evaluate(legacy+'.querySelector(".history-time").textContent')=='未记录'
    assert browser.evaluate(legacy+'.querySelector(".history-resolution").textContent')=='未记录'
    browser.screenshot('history-pagination-legacy.png')
    origin=browser.evaluate('performance.timeOrigin'); browser.call('Page.reload')
    browser.wait(f'performance.timeOrigin!=={origin} && !!document.querySelector("#refresh") && !document.querySelector("#refresh").disabled')
    assert browser.evaluate('Boolean('+card('history',number)+')')
    browser.evaluate('window.historyFetch=window.fetch;window.failHistory=true;window.fetch=(url,options)=>String(url).startsWith("/api/it/tickets/history")&&window.failHistory?(window.failHistory=false,Promise.resolve(new Response("{}",{status:500,headers:{"Content-Type":"application/json"}}))):window.historyFetch(url,options);document.querySelector("#refresh").click()')
    browser.wait('!!document.querySelector("#history-retry") && !document.querySelector("#refresh").disabled')
    assert not browser.evaluate('document.querySelector("#pending-list").textContent.includes("加载失败")')
    browser.evaluate('document.querySelector("#history-retry").click()'); admin()
    assert browser.evaluate('Boolean('+card('history',number)+')')
    browser.evaluate('window.fetch=window.historyFetch')
    print('PASS Improvement 3: pagination has no duplicate/missing records; legacy fields show unrecorded; refresh and independent history retry match backend')

    logout(); browser.login('xiaowang'); admin()
    personal=fetch('GET','/api/it/tickets/history?pageSize=100')
    expected_wang={r[0] for r in rows("SELECT ticket_number FROM tickets WHERE assignee_id=? AND status IN ('COMPLETED','CLOSED')",(wang,))}
    assert {t['ticketNumber'] for t in personal['body']['items']}==expected_wang
    assert number not in browser.evaluate('Array.from(document.querySelectorAll(".history-ticket")).map(n=>n.dataset.number)')
    browser.call('Emulation.setDeviceMetricsOverride',{'width':390,'height':844,'deviceScaleFactor':1,'mobile':True})
    browser.screenshot('mobile-history.png')
    assert browser.evaluate('document.documentElement.scrollWidth<=window.innerWidth')
    browser.evaluate('window.expireHistoryFetch=window.fetch;window.fetch=(url,options)=>String(url).startsWith("/api/it/tickets/history")?Promise.resolve(new Response("{}",{status:401,headers:{"Content-Type":"application/json"}})):window.expireHistoryFetch(url,options);document.querySelector("#refresh").click()')
    browser.wait('location.pathname==="/admin/login" && document.querySelector("#login-notice")?.textContent==="登录已过期，请重新登录"')
    assert browser.evaluate('sessionStorage.getItem("ticket.token")') is None
    assert browser.evaluate('document.querySelectorAll(".history-ticket,.admin-ticket").length')==0
    result={'passed':True,'mode':'model-substitute','draft':latest,'ticketNumber':number,
            'status':saved[0],'resolutionSummary':saved[1],'completedAt':saved[2],
            'historyPageCount':(len(seen)+19)//20,'historyTotal':len(seen),'newTicketCount':1}
    output=Path(__file__).resolve().parents[1]/'outputs/browser-qa/completion-history-result.json'
    output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print('PASS Improvement 4: Wang history is personal; mobile layout; history 401 clears all account/list data')
