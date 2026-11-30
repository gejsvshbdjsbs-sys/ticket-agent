from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import sqlite3
import threading

import pytest


@pytest.fixture
def processing(api):
    _, created = api.post({'title':'VPN 故障','description':'连接超时'})
    number = created['ticket_number']
    assert api.claim(number)[0] == 200
    return number


def complete(api, number, summary='已修复 VPN 配置并验证连接', token='li-token'):
    return api.request('POST', f'/api/tickets/{number}/complete',
                       headers=api.auth_headers(token) if token else {}, body={'resolutionSummary':summary})


def test_complete_persists_once_and_moves_to_personal_history(api, processing):
    status, result = complete(api, processing, '  已修复 VPN 配置并验证连接  ')
    assert status == 200 and result['status'] == 'COMPLETED'
    assert result['resolutionSummary'] == '已修复 VPN 配置并验证连接'
    assert datetime.fromisoformat(result['completedAt'].replace('Z','+00:00')).utcoffset().total_seconds() == 0
    saved = api.rows()[0]
    assert saved['status'] == 'COMPLETED' and saved['assignee_id'] == 'it-li'
    assert saved['resolution_summary'] == result['resolutionSummary'] and saved['completed_at'] == result['completedAt']
    assert complete(api, processing) == (200,result)
    assert api.request('GET','/api/it/tickets/assigned',headers=api.auth_headers('li-token')) == (200,[])
    status, history = api.request('GET','/api/it/tickets/history',headers=api.auth_headers('li-token'))
    assert status == 200 and history == {'items':[{**result,'closedAt':None}], 'total':1,'page':1,'pageSize':20}
    assert api.get()[1][0]['status'] == 'COMPLETED'
    assert api.close(processing)[0] == 409
    before = api.rows()
    assert complete(api,processing,'不同的处理说明')[0] == 409
    assert complete(api,processing,token='wang-token')[0] == 403
    assert api.rows() == before


@pytest.mark.parametrize('summary',[None,'','   ',123,True,[],{}])
def test_complete_rejects_invalid_summary_without_changes(api,processing,summary):
    before = api.rows()
    status, result = complete(api,processing,summary)
    assert status == 400 and set(result) == {'error'}
    assert api.rows() == before


def test_complete_rejects_extra_fields(api,processing):
    assert api.request('POST',f'/api/tickets/{processing}/complete',headers=api.auth_headers('li-token'),
                       body={'resolutionSummary':'已修复','completedAt':'fake','assigneeId':'it-wang'})[0] == 400


@pytest.mark.parametrize('token,expected',[(None,401),('invalid',401),('expired-token',401),('alice-token',403),('viewer-token',403)])
def test_completion_and_history_require_backend_it_identity(api,processing,token,expected):
    before = api.rows()
    assert complete(api,processing,token=token)[0] == expected
    assert api.request('GET','/api/it/tickets/history',headers=api.auth_headers(token) if token else {})[0] == expected
    assert api.rows() == before


def test_complete_state_and_owner_checks(api,processing):
    assert complete(api,'missing')[0] == 404
    assert complete(api,processing,token='wang-token')[0] == 403
    _, created = api.post({'title':'待接','description':'还没处理'},key='open')
    assert complete(api,created['ticket_number'],token='wang-token')[0] == 409
    assert api.close(processing)[0] == 200
    assert complete(api,processing)[0] == 409
    assert complete(api,processing,token='wang-token')[0] == 409


def test_legacy_close_keeps_contract_and_records_known_end_time_in_history(api,processing):
    status,closed=api.close(processing)
    assert status==200 and closed=={'ticketNumber':processing,'title':'VPN 故障','status':'CLOSED'}
    row=api.rows()[0]
    assert row['completed_at'] is None and row['resolution_summary'] is None
    assert datetime.fromisoformat(row['closed_at'].replace('Z','+00:00')).utcoffset().total_seconds()==0
    history=api.request('GET','/api/it/tickets/history',headers=api.auth_headers('li-token'))[1]
    assert history['items'][0]['status']=='CLOSED' and history['items'][0]['closedAt']==row['closed_at']
    assert complete(api,processing)[0]==409


def test_completion_and_legacy_close_race_preserve_one_terminal_result(api,processing):
    api.auth_headers('li-token')
    barrier=threading.Barrier(2)
    def attempt(action):
        barrier.wait(timeout=5)
        return complete(api,processing) if action=='complete' else api.close(processing)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(attempt,['complete','close']))
    assert sorted(status for status,_ in results)==[200,409]
    winner=next(body for status,body in results if status==200)
    row=api.rows()[0]
    assert row['status']==winner['status'] and row['assignee_id']=='it-li'
    assert bool(row['completed_at']) != bool(row['closed_at'])


@pytest.mark.parametrize('different',[False,True])
def test_concurrent_completion_preserves_first_time_and_resolution(api,processing,different):
    barrier = threading.Barrier(2)
    # Prime login aliases before the concurrent requests.
    api.auth_headers('li-token')
    def attempt(index):
        barrier.wait(timeout=5)
        return complete(api,processing,'修复方案 '+str(index if different else 0))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt,range(2)))
    assert sorted(s for s,_ in results) == ([200,409] if different else [200,200])
    success = [body for status,body in results if status == 200]
    assert all(body == success[0] for body in success)
    assert complete(api,processing,success[0]['resolutionSummary']) == (200,success[0])
    row = api.rows()[0]
    assert row['completed_at'] == success[0]['completedAt'] and row['resolution_summary'] == success[0]['resolutionSummary']


@pytest.fixture
def history_data(api,ticket_database):
    with closing(sqlite3.connect(ticket_database)) as db,db:
        records = [
            ('DONE-NEW','COMPLETED','it-li','2026-12-01T12:00:00Z',None),
            ('DONE-TIE','COMPLETED','it-li','2026-12-01T12:00:00Z',None),
            ('LEGACY-DATED','CLOSED','it-li',None,'2026-12-01T15:00:00+08:00'),
            ('DONE-OLD','COMPLETED','it-li','2026-11-01T00:00:00Z',None),
            ('LEGACY-NULL','CLOSED','it-li',None,None),
            ('WANG-DONE','COMPLETED','it-wang','2026-12-01T13:00:00Z',None),
            ('NOT-DONE','IN_PROGRESS','it-li',None,None),
            ('OPEN','OPEN',None,None,None)]
        db.executemany('INSERT INTO tickets(ticket_number,employee_id,idempotency_key,title,description,status,assignee_id,resolution_summary,completed_at,closed_at) '
                       'VALUES(?,?,?,?,?,?,?,?,?,?)',[(n,'E001',n,n,'完整故障描述',s,who,'处理结果' if s=='COMPLETED' else None,t,c) for n,s,who,t,c in records])
    return api


def test_history_scopes_stably_paginates_orders_real_times_and_preserves_nulls(history_data):
    api = history_data
    before = api.rows()
    seen=[]
    for page in range(1,4):
        status,result=api.request('GET',f'/api/it/tickets/history?page={page}&pageSize=2',headers=api.auth_headers('li-token'))
        assert status == 200 and (result['total'],result['page'],result['pageSize']) == (5,page,2)
        seen.extend(result['items'])
    assert [t['ticketNumber'] for t in seen] == ['DONE-TIE','DONE-NEW','LEGACY-DATED','DONE-OLD','LEGACY-NULL']
    assert len({t['ticketNumber'] for t in seen}) == 5
    assert seen[-1]['completedAt'] is None and seen[-1]['closedAt'] is None and seen[-1]['resolutionSummary'] is None
    assert all(set(t) == {'ticketNumber','title','description','status','resolutionSummary','completedAt','closedAt'} for t in seen)
    for ticket in seen:
        row = next(r for r in before if r['ticket_number'] == ticket['ticketNumber'])
        assert all(ticket[k] == row[col] for k,col in [('title','title'),('description','description'),('status','status'),('resolutionSummary','resolution_summary'),('completedAt','completed_at'),('closedAt','closed_at')])
    assert api.request('GET','/api/it/tickets/history?page=4&pageSize=2',headers=api.auth_headers('li-token'))[1]['items'] == []
    result = api.request('GET','/api/it/tickets/history?assigneeId=it-li',headers=api.auth_headers('wang-token'))[1]
    assert result['total']==1 and result['items'][0]['ticketNumber']=='WANG-DONE'
    assert api.rows() == before


@pytest.mark.parametrize('query',['page=0','page=-1','page=1.5','page=x','page=','page=1&page=2','pageSize=0','pageSize=101','pageSize=-2','pageSize=true','pageSize=','page=999999999999999999999999999999'])
def test_history_rejects_invalid_pagination(api,query):
    status,result=api.request('GET','/api/it/tickets/history?'+query,headers=api.auth_headers('li-token'))
    assert status==400 and set(result)=={'error'}


def test_history_empty_and_max_page_size(api):
    assert api.request('GET','/api/it/tickets/history',headers=api.auth_headers('li-token')) == (200,{'items':[],'total':0,'page':1,'pageSize':20})
    assert api.request('GET','/api/it/tickets/history?pageSize=100',headers=api.auth_headers('li-token'))[1]['pageSize']==100
