from contextlib import closing
import json
import sqlite3
from unittest.mock import Mock

import pytest


@pytest.fixture
def understanding(api,monkeypatch):
    model = Mock()
    def respond(message,tools):
        if len(tools)==1:
            ref=json.loads(message)
            return [{'type':'function_call','name':'create_ticket','arguments':json.dumps({k:ref[k] for k in ('draftId','draftVersion')})}]
        return model.return_value
    model.side_effect=respond
    monkeypatch.setattr('ticket_app.call_agent_model',model)
    token=api.login('alice')[1]['token']
    def send(body):
        return api.request('POST','/api/agent/chat',token=token,body=body)
    return send,model


def call(model,name,args):
    model.return_value=[{'type':'function_call','name':name,'arguments':json.dumps(args,ensure_ascii=False)}]


def ref(result):
    return {'action':'confirm','conversationId':result['conversationId'],'draftId':result['draft']['draftId'],'draftVersion':result['draft']['version']}


def test_normalized_draft_keeps_original_words_then_creates_exact_confirmed_version(api,understanding,ticket_database):
    send,model=understanding
    original='  VPN连不尚，提示连接超市；请保留 ACME-VPN 和错误码 E-809，已经重启客户端。  '
    description='ACME-VPN连接失败，提示连接超时，错误码 E-809；已重启客户端。'
    call(model,'prepare_ticket_draft',{'title':'VPN连接失败','description':description})
    status,result=send({'message':original})
    assert status==200 and result['draft']['description']==description and api.rows()==[]
    with closing(sqlite3.connect(ticket_database)) as db:
        assert db.execute("SELECT content FROM agent_messages WHERE role='user'").fetchone()[0]==original
    status,created=send(ref(result))
    assert status==201 and created['ticket']['description']==description
    assert api.rows()[0]['title']==result['draft']['title'] and api.rows()[0]['description']==description
    assert send(ref(result))[0]==200 and len(api.rows())==1


def test_ambiguous_description_asks_specific_question_before_ready_draft(api,understanding):
    send,model=understanding
    question='具体是页面响应慢，还是输入账号密码后无法登录？请提供系统名称。'
    call(model,'clarify_ticket',{'question':question})
    status,result=send({'message':'系统卡，进不去'})
    assert status==200 and result['reply']==question and not result.get('draft') and api.rows()==[]
    call(model,'prepare_ticket_draft',{'title':'OA系统登录缓慢','description':'OA输入账号密码后长时间无响应，已尝试重新登录。'})
    status,ready=send({'message':'是OA，输入账号密码后一直转圈，重新登录也一样','conversationId':result['conversationId']})
    assert status==200 and ready['draft']['status']=='AWAITING_CONFIRMATION'
    assert api.rows()==[]


def test_ambiguous_edit_invalidates_old_confirmation_until_reclarified(api,understanding):
    send,model=understanding
    call(model,'prepare_ticket_draft',{'title':'VPN故障','description':'连接超时'})
    _,old=send({'message':'VPN连接超时'})
    call(model,'clarify_ticket',{'question':'请问新的表现是连接超时，还是登录后页面响应慢？'})
    status,question=send({'message':'改成系统卡，进不去','conversationId':old['conversationId']})
    assert status==200 and question['draft']['status']=='COLLECTING'
    assert question['draft']['version']==old['draft']['version']+1
    assert send(ref(old))[0]==409 and send(ref(question))[0]==409
    call(model,'prepare_ticket_draft',{'title':'VPN登录缓慢','description':'输入密码后一直转圈，未提示错误码'})
    _,latest=send({'message':'输入密码后一直转圈，没有错误码','conversationId':old['conversationId']})
    assert latest['draft']['version']==question['draft']['version']+1
    assert send(ref(latest))[0]==201 and len(api.rows())==1


@pytest.mark.parametrize('args',[{}, {'question':''},{'question':' '},{'question':42},{'question':'什么系统？','employeeId':'E002'}])
def test_invalid_understanding_tool_results_fail_without_ticket(api,understanding,args):
    send,model=understanding
    call(model,'clarify_ticket',args)
    status,result=send({'message':'系统卡'})
    assert status==503 and result=={'error':'系统繁忙，请稍后重试'} and api.rows()==[]
