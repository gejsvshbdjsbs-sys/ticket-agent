"""Persistent, employee-bound conversations and transactional draft submission."""
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from ticket_agent import TOOLS, CREATE_TICKET_TOOL, render_tickets
from knowledge import answer_question


SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_conversations (
    id TEXT PRIMARY KEY, employee_id TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS agent_messages (
    id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES agent_conversations(id),
    role TEXT NOT NULL, content TEXT NOT NULL, tool_name TEXT,
    created_at TEXT, display_content TEXT
);
CREATE TABLE IF NOT EXISTS agent_drafts (
    draft_id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version > 0),
    conversation_id TEXT NOT NULL REFERENCES agent_conversations(id),
    title TEXT, description TEXT,
    status TEXT NOT NULL CHECK(status IN ('COLLECTING','AWAITING_CONFIRMATION','SUPERSEDED','SUBMITTED','CANCELLED')),
    ticket_number TEXT REFERENCES tickets(ticket_number), PRIMARY KEY(draft_id, version)
);
CREATE INDEX IF NOT EXISTS agent_drafts_conversation ON agent_drafts(conversation_id);
CREATE INDEX IF NOT EXISTS agent_messages_conversation ON agent_messages(conversation_id, id);
"""


class ChatError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def initialize_agent_storage(db):
    db.executescript(SCHEMA)
    with db:
        db.execute('BEGIN IMMEDIATE')
        columns = {row['name'] for row in db.execute('PRAGMA table_info(agent_messages)')}
        for column in ('created_at', 'display_content'):
            if column not in columns:
                # The original message time cannot be recovered. Preserve NULL
                # for legacy records instead of substituting migration time.
                db.execute(f'ALTER TABLE agent_messages ADD COLUMN {column} TEXT')


def visible_content(role, content, cid):
    """Decode old envelopes without exposing tool output or action metadata."""
    try:
        decoded = json.loads(content)
    except (ValueError, TypeError):
        return content
    if not isinstance(decoded, dict):
        return content
    if role == 'assistant' and isinstance(decoded.get('reply'), str):
        return decoded['reply']
    if (role == 'user' and set(decoded) == {'action', 'conversationId', 'draftId', 'draftVersion'}
            and decoded['conversationId'] == cid and isinstance(decoded['action'], str)):
        return {'confirm': '确认提交工单', 'cancel': '取消草稿'}.get(decoded['action'], content)
    return content


def read_conversation(db, cid, employee_id):
    conversation(db, cid, employee_id)
    rows = db.execute("SELECT * FROM agent_messages WHERE conversation_id = ? AND role IN ('user','assistant') ORDER BY id",
                      (cid,)).fetchall()
    messages = [{'messageId': row['id'], 'role': row['role'],
                 'content': row['display_content'] if row['display_content'] is not None else visible_content(row['role'], row['content'], cid),
                 'createdAt': row['created_at']} for row in rows]
    draft = db.execute('SELECT * FROM agent_drafts WHERE conversation_id = ? ORDER BY rowid DESC LIMIT 1', (cid,)).fetchone()
    current_draft = draft_info(draft) if draft else None
    if current_draft is not None:
        current_draft.pop('conversationId')
    return {'conversationId': cid, 'messages': messages, 'draft': current_draft}


def conversation(db, cid, employee_id):
    row = db.execute('SELECT * FROM agent_conversations WHERE id = ?', (cid,)).fetchone()
    if row is None:
        raise ChatError(404, '会话不存在')
    if row['employee_id'] != employee_id:
        raise ChatError(403, '无权访问其他员工的会话')
    return row


def record(db, cid, role, content, tool=None, display=None):
    if display is None:
        display = visible_content(role, content, cid) if role == 'assistant' else content
    created = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    db.execute('INSERT INTO agent_messages(conversation_id, role, content, tool_name, created_at, display_content) VALUES (?, ?, ?, ?, ?, ?)',
               (cid, role, content, tool, created, display))


def draft_info(row):
    return {'conversationId': row['conversation_id'], 'draftId': row['draft_id'],
            'version': row['version'], 'title': row['title'], 'description': row['description'],
            'status': row['status'], 'ticketNumber': row['ticket_number']}


@dataclass(frozen=True)
class CreateTicketContext:
    employee_id: str
    conversation_id: str
    action: str
    draft_id: str
    draft_version: int
    role: str


def load_draft(db, employee_id, cid, did, version):
    conversation(db, cid, employee_id)
    draft = db.execute('SELECT d.*, c.employee_id AS owner FROM agent_drafts d '
                       'JOIN agent_conversations c ON c.id = d.conversation_id '
                       'WHERE draft_id = ? ORDER BY version DESC LIMIT 1', (did,)).fetchone()
    if draft is None:
        raise ChatError(404, '草稿不存在')
    if draft['owner'] != employee_id or draft['conversation_id'] != cid:
        raise ChatError(403, '无权访问该草稿')
    if draft['version'] != version or draft['status'] == 'SUPERSEDED':
        raise ChatError(409, '草稿已更新，请确认最新版本')
    return draft


def execute_create_ticket(db, context, arguments, create_record):
    """Execute inside the caller's transaction using trusted request context."""
    if not context.employee_id:
        raise ChatError(401, '您还未登录')
    if context.role != 'EMPLOYEE':
        raise ChatError(403, '没有员工权限')
    conversation(db, context.conversation_id, context.employee_id)
    if (not isinstance(arguments, dict) or set(arguments) != {'draftId', 'draftVersion'}
            or not isinstance(arguments['draftId'], str) or not arguments['draftId'].strip()
            or type(arguments['draftVersion']) is not int or arguments['draftVersion'] < 1):
        raise ChatError(400, 'create_ticket 仅接受草稿编号和整数版本号')
    if (context.action != 'confirm' or arguments['draftId'] != context.draft_id
            or arguments['draftVersion'] != context.draft_version):
        raise ChatError(409, '工具参数与本次确认请求不一致')
    draft = load_draft(db, context.employee_id, context.conversation_id,
                       arguments['draftId'], arguments['draftVersion'])
    if draft['status'] not in ('AWAITING_CONFIRMATION', 'SUBMITTED'):
        raise ChatError(409, '草稿已取消或信息尚不完整，无法提交')
    if not draft['title'] or not draft['description']:
        raise ChatError(409, '草稿信息尚不完整')
    if not db.in_transaction:
        raise RuntimeError('create_ticket requires an encompassing transaction')
    key = f"agent:{draft['draft_id']}:{draft['version']}"
    ticket, status = create_record(db, context.employee_id, key, draft['title'], draft['description'])
    db.execute("UPDATE agent_drafts SET status = 'SUBMITTED', ticket_number = ? WHERE draft_id = ? AND version = ?",
               (ticket['ticketNumber'], draft['draft_id'], draft['version']))
    return {'created': status == 201, **ticket}


def draft_action(db, employee_id, body, create_ticket, model, role):
    required = {'action', 'conversationId', 'draftId', 'draftVersion'}
    if (set(body) != required or body['action'] not in ('confirm', 'cancel')
            or any(not isinstance(body[k], str) or not body[k].strip() for k in ('conversationId', 'draftId'))
            or type(body['draftVersion']) is not int or body['draftVersion'] < 1):
        raise ChatError(400, '草稿操作参数不合法')
    cid = body['conversationId']
    initial = load_draft(db, employee_id, cid, body['draftId'], body['draftVersion'])
    context = CreateTicketContext(employee_id, cid, body['action'], body['draftId'], body['draftVersion'], role)
    arguments = {'draftId': body['draftId'], 'draftVersion': body['draftVersion']}
    if body['action'] == 'confirm' and initial['status'] != 'SUBMITTED':
        if initial['status'] != 'AWAITING_CONFIRMATION':
            raise ChatError(409, '草稿已取消或信息尚不完整，无法提交')
        output = model(json.dumps(body, ensure_ascii=False), [CREATE_TICKET_TOOL])
        if not isinstance(output, list) or any(not isinstance(i, dict) for i in output):
            raise ValueError('Invalid model output')
        calls = [i for i in output if i.get('type') == 'function_call']
        if len(calls) != 1 or calls[0].get('name') != 'create_ticket':
            raise ValueError('Expected create_ticket')
        arguments = json.loads(calls[0]['arguments'])
    with db:
        db.execute('BEGIN IMMEDIATE')
        draft = load_draft(db, employee_id, cid, body['draftId'], body['draftVersion'])
        record(db, cid, 'user', json.dumps(body, ensure_ascii=False),
               display='确认提交工单' if body['action'] == 'confirm' else '取消草稿')
        if body['action'] == 'cancel':
            if draft['status'] == 'SUBMITTED':
                raise ChatError(409, '已提交的草稿不能取消')
            db.execute("UPDATE agent_drafts SET status = 'CANCELLED' WHERE draft_id = ? AND version = ?",
                       (draft['draft_id'], draft['version']))
            reply, status, ticket = '已取消该草稿', 200, None
        else:
            ticket = execute_create_ticket(db, context, arguments, create_ticket)
            status = 201 if ticket['created'] else 200
            record(db, cid, 'tool', json.dumps(ticket, ensure_ascii=False), 'create_ticket')
            reply = f"工单已提交：{ticket['ticketNumber']}"
        updated = db.execute('SELECT * FROM agent_drafts WHERE draft_id = ? AND version = ?',
                             (draft['draft_id'], draft['version'])).fetchone()
        result = {'conversationId': cid, 'draft': draft_info(updated), 'reply': reply}
        if ticket is not None:
            result['ticket'] = ticket
        record(db, cid, 'assistant', json.dumps(result, ensure_ascii=False))
        db.execute('UPDATE agent_conversations SET revision = revision + 1 WHERE id = ?', (cid,))
    return result, status


def chat_message(db, employee_id, body, model, query):
    if (not set(body) <= {'message', 'conversationId'} or 'message' not in body
            or not isinstance(body['message'], str) or not body['message'].strip()
            or ('conversationId' in body and (not isinstance(body['conversationId'], str) or not body['conversationId'].strip()))):
        raise ChatError(400, 'message 必须是非空字符串')
    message = body['message'].strip()
    cid = body.get('conversationId') or uuid.uuid4().hex
    revision, draft, context = 0, None, message
    if 'conversationId' in body:
        revision = conversation(db, cid, employee_id)['revision']
        draft = db.execute('SELECT * FROM agent_drafts WHERE conversation_id = ? ORDER BY rowid DESC LIMIT 1', (cid,)).fetchone()
        history = db.execute('SELECT role, content FROM agent_messages WHERE conversation_id = ? ORDER BY id DESC LIMIT 20', (cid,)).fetchall()
        context = json.dumps({'history': [dict(r) for r in reversed(history)],
                              'currentDraft': draft_info(draft) if draft else None,
                              'message': message}, ensure_ascii=False)
    # No database write lock is held while waiting for the external model.
    output = model(context, TOOLS)
    if not isinstance(output, list) or any(not isinstance(i, dict) for i in output):
        raise ValueError('Invalid model output')
    calls = [i for i in output if i.get('type') == 'function_call']
    if len(calls) != 1:
        raise ValueError('Expected one tool call')
    name, args = calls[0].get('name'), json.loads(calls[0]['arguments'])
    if not isinstance(args, dict):
        raise ValueError('Invalid tool arguments')
    if name == 'query_my_tickets' and args:
        raise ValueError('Identity arguments are forbidden')
    if name == 'prepare_ticket_draft':
        if set(args) != {'title', 'description'} or any(v is not None and not isinstance(v, str) for v in args.values()):
            raise ValueError('Invalid draft arguments')
    elif name == 'clarify_ticket':
        if set(args)!={'question'} or not isinstance(args['question'],str) or not args['question'].strip():
            raise ValueError('Invalid clarification question')
    elif name == 'search_knowledge':
        if (set(args) != {'query'} or not isinstance(args['query'],str)
                or not 1 <= len(args['query'].strip()) <= 500):
            raise ValueError('Invalid knowledge search query')
    elif name != 'query_my_tickets':
        raise ValueError('Unknown tool')
    knowledge_result = answer_question(db, args['query'].strip(), model) if name == 'search_knowledge' else None
    with db:
        db.execute('BEGIN IMMEDIATE')
        if 'conversationId' in body:
            if conversation(db, cid, employee_id)['revision'] != revision:
                raise ChatError(409, '会话已更新，请重试并确认最新草稿')
        else:
            db.execute('INSERT INTO agent_conversations(id, employee_id) VALUES (?, ?)', (cid, employee_id))
        record(db, cid, 'user', body['message'])
        result = {'conversationId': cid}
        if name == 'query_my_tickets':
            tickets = query(db, employee_id)
            result['reply'] = render_tickets(tickets)
            record(db, cid, 'tool', json.dumps(tickets, ensure_ascii=False), name)
        elif name == 'search_knowledge':
            for source in knowledge_result['sources']:
                active = db.execute('SELECT active FROM knowledge_documents WHERE id=?', (source['documentId'],)).fetchone()
                if active is None or not active['active']:
                    raise ChatError(409, '知识已下架，请重新提问')
            result.update(knowledge_result)
            record(db, cid, 'tool', json.dumps(knowledge_result['sources'], ensure_ascii=False), name)
        elif name == 'clarify_ticket':
            result['reply']=args['question'].strip()
            # An ambiguous edit must invalidate the previously confirmable
            # version immediately, even before enough detail is collected.
            if draft is not None and draft['status'] in ('COLLECTING','AWAITING_CONFIRMATION'):
                db.execute("UPDATE agent_drafts SET status='SUPERSEDED' WHERE draft_id=? AND version=?",(draft['draft_id'],draft['version']))
                db.execute("INSERT INTO agent_drafts(draft_id,version,conversation_id,title,description,status) VALUES(?,?,?,?,?,'COLLECTING')",
                           (draft['draft_id'],draft['version']+1,cid,draft['title'],draft['description']))
                saved=db.execute('SELECT * FROM agent_drafts WHERE draft_id=? AND version=?',(draft['draft_id'],draft['version']+1)).fetchone()
                result['draft']=draft_info(saved)
            record(db,cid,'tool',json.dumps(args,ensure_ascii=False),'clarify_ticket')
        else:
            title, description = (args[k].strip() if args[k] else None for k in ('title', 'description'))
            active = draft is not None and draft['status'] in ('COLLECTING', 'AWAITING_CONFIRMATION')
            did, version = (draft['draft_id'], draft['version'] + 1) if active else (uuid.uuid4().hex, 1)
            if active:
                db.execute("UPDATE agent_drafts SET status = 'SUPERSEDED' WHERE draft_id = ? AND version = ?", (did, version - 1))
            state = 'AWAITING_CONFIRMATION' if title and description else 'COLLECTING'
            db.execute('INSERT INTO agent_drafts(draft_id, version, conversation_id, title, description, status) VALUES (?, ?, ?, ?, ?, ?)',
                       (did, version, cid, title, description, state))
            saved = db.execute('SELECT * FROM agent_drafts WHERE draft_id = ? AND version = ?', (did, version)).fetchone()
            result['draft'] = draft_info(saved)
            missing = [label for value, label in [(title, '故障标题'), (description, '故障描述（具体现象、影响及发生时间）')] if not value]
            result['reply'] = ('请补充：' + '、'.join(missing)) if missing else f'请确认以下草稿后提交：\n标题：{title}\n描述：{description}'
            record(db, cid, 'tool', json.dumps(result['draft'], ensure_ascii=False), 'prepare_draft')
        record(db, cid, 'assistant', json.dumps(result, ensure_ascii=False))
        db.execute('UPDATE agent_conversations SET revision = revision + 1 WHERE id = ?', (cid,))
    return result, 200
