import sqlite3
import threading
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest


CONTENT = {'title': '电脑故障', 'description': '无法连接网络'}


@pytest.fixture
def pending_tickets(api, ticket_database):
    with closing(sqlite3.connect(ticket_database)) as db, db:
        db.execute('PRAGMA foreign_keys = ON')
        db.executemany(
            'INSERT INTO tickets '
            '(ticket_number, employee_id, idempotency_key, title, description, status, assignee_id) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            [
                ('IT-001', 'E001', 'seed-1', 'A 的网络故障', 'A 无法连接办公网络', 'OPEN', None),
                ('IT-002', 'E002', 'seed-2', 'B 的打印故障', 'B 无法打印文件', 'OPEN', None),
                ('IT-003', 'E001', 'seed-3', 'A 已解决的问题', '已处理完成的描述', 'CLOSED', 'it-li'),
            ],
        )
    return api


@pytest.mark.parametrize('token', ['li-token', 'wang-token'])
def test_pending_returns_open_tickets_across_employees_matching_database(pending_tickets, token):
    api = pending_tickets
    before = api.rows()
    assert len(before) == 3
    assert {row['employee_id'] for row in before if row['status'] == 'OPEN'} == {'E001', 'E002'}
    status, tickets = api.pending(token=token)
    assert status == 200
    assert isinstance(tickets, list) and len(tickets) == 2
    assert {ticket['ticketNumber'] for ticket in tickets} == {'IT-001', 'IT-002'}
    assert all(set(ticket) == {'ticketNumber', 'title', 'description'} for ticket in tickets)
    expected = {
        row['ticket_number']: {'ticketNumber': row['ticket_number'], 'title': row['title'],
                               'description': row['description']}
        for row in before if row['status'] == 'OPEN'
    }
    assert {ticket['ticketNumber']: ticket for ticket in tickets} == expected
    assert api.rows() == before


def test_pending_excludes_ticket_after_it_claims_it(pending_tickets):
    api = pending_tickets
    status, tickets = api.pending()
    assert status == 200
    assert {ticket['ticketNumber'] for ticket in tickets} == {'IT-001', 'IT-002'}
    claim_status, claimed = api.claim('IT-001', token='li-token')
    assert claim_status == 200
    assert claimed['status'] == 'IN_PROGRESS'
    before = api.rows()
    assert next(row for row in before if row['ticket_number'] == 'IT-001')['assignee_id'] == 'it-li'
    status, tickets = api.pending()
    assert status == 200
    assert len(tickets) == 1
    assert {ticket['ticketNumber'] for ticket in tickets} == {'IT-002'}
    remaining = next(row for row in before if row['ticket_number'] == 'IT-002')
    assert tickets[0] == {'ticketNumber': 'IT-002', 'title': remaining['title'],
                          'description': remaining['description']}
    assert api.rows() == before


def test_pending_returns_empty_array_when_all_tickets_are_in_progress_or_closed(pending_tickets):
    api = pending_tickets
    assert api.claim('IT-001')[0] == 200
    assert api.claim('IT-002')[0] == 200
    before = api.rows()
    assert len(before) == 3
    assert {row['status'] for row in before} == {'IN_PROGRESS', 'CLOSED'}
    assert api.pending() == (200, [])
    assert api.rows() == before


def test_pending_returns_empty_array_when_database_has_no_tickets(api):
    assert api.rows() == []
    assert api.pending() == (200, [])
    assert api.rows() == []


@pytest.mark.parametrize('token,expected', [
    (None, 401), ('unknown-token', 401), ('expired-token', 401),
    ('alice-token', 403), ('viewer-token', 403),
])
def test_pending_requires_verified_it_identity(pending_tickets, token, expected):
    api = pending_tickets
    before = api.rows()
    status, body = api.pending(token=token, extra_headers={'X-Role': 'it', 'X-User-ID': 'it-li'})
    assert status == expected
    assert 'error' in body
    assert api.rows() == before


def test_close_full_lifecycle_retains_one_ticket_and_employee_can_query_it(api):
    assert api.rows() == []
    status, created = api.post(CONTENT, token='alice-token')
    assert status == 201
    number = created['ticket_number']
    original = api.rows()[0]
    assert original['employee_id'] == 'E001'
    assert original['assignee_id'] is None
    assert api.claim(number, token='li-token')[0] == 200
    assert api.rows() == [{**original, 'status': 'IN_PROGRESS', 'assignee_id': 'it-li'}]
    status, closed = api.close(number, token='li-token')
    assert status == 200
    assert closed == {'ticketNumber': number, 'title': CONTENT['title'], 'status': 'CLOSED'}
    closed_at = api.rows()[0]['closed_at']
    assert datetime.fromisoformat(closed_at.replace('Z','+00:00')).utcoffset().total_seconds() == 0
    expected = [{**original, 'status': 'CLOSED', 'assignee_id': 'it-li', 'closed_at':closed_at}]
    assert api.rows() == expected
    assert api.get(token='alice-token') == (200, [{**closed, 'description': CONTENT['description']}])
    assert api.get(token='bob-token') == (200, [])
    # Neither creation replay nor another claim can reopen the persisted row.
    assert api.post(CONTENT) == (200, created)
    assert api.claim(number, token='wang-token')[0] == 409
    assert api.rows() == expected


def test_close_rejects_other_it_and_ignores_forged_identity(api):
    assert api.post(CONTENT)[0] == 201
    number = api.rows()[0]['ticket_number']
    assert api.claim(number, token='li-token')[0] == 200
    before = api.rows()
    status, body = api.close(number, token='wang-token',
                             extra_headers={'X-User-ID': 'it-li', 'X-Role': 'it'})
    assert status == 403 and 'error' in body
    assert api.rows() == before


@pytest.mark.parametrize('token,expected', [
    (None, 401), ('unknown-token', 401), ('expired-token', 401),
    ('alice-token', 403), ('viewer-token', 403),
])
@pytest.mark.parametrize('existing', [True, False])
def test_close_checks_login_and_role_before_ticket(api, token, expected, existing):
    assert api.post(CONTENT)[0] == 201
    number = api.rows()[0]['ticket_number'] if existing else 'TKT-MISSING'
    before = api.rows()
    status, body = api.close(number, token=token, extra_headers={'X-Role': 'it'})
    assert status == expected and 'error' in body
    assert api.rows() == before


def test_close_missing_ticket_returns_404_without_changes(api):
    assert api.post(CONTENT)[0] == 201
    before = api.rows()
    status, body = api.close('TKT-MISSING')
    assert status == 404 and 'error' in body
    assert api.rows() == before


@pytest.mark.parametrize('token', ['li-token', 'wang-token'])
def test_close_open_ticket_returns_409_before_assignee_check(api, token):
    assert api.post(CONTENT)[0] == 201
    before = api.rows()
    status, body = api.close(before[0]['ticket_number'], token=token)
    assert status == 409 and 'error' in body
    assert api.rows() == before


@pytest.mark.parametrize('token', ['li-token', 'wang-token'])
def test_close_closed_ticket_returns_409_before_assignee_check(api, token):
    assert api.post(CONTENT)[0] == 201
    number = api.rows()[0]['ticket_number']
    assert api.claim(number)[0] == 200
    assert api.close(number)[0] == 200
    before = api.rows()
    status, body = api.close(number, token=token)
    assert status == 409 and 'error' in body
    assert api.rows() == before


@pytest.mark.parametrize('attempt', range(5))
def test_close_concurrent_requests_return_200_and_409(api, attempt):
    assert api.post(CONTENT)[0] == 201
    number = api.rows()[0]['ticket_number']
    assert api.claim(number)[0] == 200
    before = api.rows()
    barrier = threading.Barrier(2)

    def close(_):
        barrier.wait(timeout=5)
        return api.close(number, token='li-token')

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(close, range(2)))
    assert sorted(status for status, _ in results) == [200, 409]
    assert next(body for status, body in results if status == 200) == {
        'ticketNumber': number, 'title': CONTENT['title'], 'status': 'CLOSED'}
    assert 'error' in next(body for status, body in results if status == 409)
    closed_at = api.rows()[0]['closed_at']
    assert datetime.fromisoformat(closed_at.replace('Z','+00:00')).utcoffset().total_seconds() == 0
    assert api.rows() == [{**before[0], 'status': 'CLOSED', 'closed_at':closed_at}]


@pytest.mark.parametrize('api', ['legacy', 'claim-era'], indirect=True)
def test_close_migrates_old_schemas_and_closed_ticket_survives_restart(api, ticket_database):
    from ticket_app import create_app

    original = api.rows()[0]
    assert original['id'] == 42 and original['employee_id'] == 'E001'
    if original['status'] == 'OPEN':
        assert api.claim('TKT-LEGACY')[0] == 200
    assert api.close('TKT-LEGACY')[0] == 200
    closed_at = api.rows()[0]['closed_at']
    assert datetime.fromisoformat(closed_at.replace('Z','+00:00')).utcoffset().total_seconds() == 0
    expected = [{**original, 'status': 'CLOSED', 'assignee_id': 'it-li', 'closed_at':closed_at}]
    assert api.rows() == expected
    create_app(ticket_database)
    assert api.rows() == expected
    assert api.get() == (200, [{'ticketNumber': 'TKT-LEGACY', 'title': '旧工单', 'description': '保留原描述', 'status': 'CLOSED'}])
    assert api.close('TKT-LEGACY')[0] == 409
    assert api.rows() == expected


def test_claim_then_employee_get_shows_in_progress_with_authenticated_assignee(api):
    create_status, created = api.post(CONTENT, token='alice-token')
    assert create_status == 201
    number = created['ticket_number']
    original = api.rows()[0]

    status, claimed = api.claim(number, token='li-token',
                                body={'assignee_id': 'it-wang', 'role': 'it'},
                                extra_headers={'X-User-ID': 'it-wang'})
    expected = {'ticketNumber': number, 'title': CONTENT['title'], 'status': 'IN_PROGRESS'}
    assert status == 200
    assert claimed == expected
    get_status, tickets = api.get(token='alice-token')
    assert get_status == 200
    assert tickets == [{**expected, 'description': CONTENT['description']}]
    assert api.rows() == [{**original, 'status': 'IN_PROGRESS', 'assignee_id': 'it-li'}]


@pytest.mark.parametrize('token,expected', [
    (None, 401), ('unknown-token', 401), ('expired-token', 401),
    ('alice-token', 403), ('viewer-token', 403),
])
@pytest.mark.parametrize('existing', [True, False])
def test_claim_checks_authentication_and_it_permission_before_ticket_lookup(api, token, expected, existing):
    create_status, created = api.post(CONTENT)
    assert create_status == 201
    before = api.rows()
    number = created['ticket_number'] if existing else 'TKT-NOT-FOUND'
    status, body = api.claim(number, token=token,
                             extra_headers={'X-Role': 'it', 'X-User-ID': 'it-li'})
    assert status == expected
    assert 'error' in body
    assert api.rows() == before


def test_claim_missing_ticket_returns_404_for_it_without_changes(api):
    assert api.post(CONTENT)[0] == 201
    before = api.rows()
    status, body = api.claim('TKT-NOT-FOUND')
    assert status == 404
    assert 'error' in body
    assert api.rows() == before


@pytest.mark.parametrize('second_token', ['li-token', 'wang-token'])
def test_claim_already_claimed_ticket_returns_409_and_preserves_first_assignee(api, second_token):
    create_status, created = api.post(CONTENT)
    assert create_status == 201
    number = created['ticket_number']
    assert api.claim(number, token='li-token')[0] == 200
    before = api.rows()
    assert before[0]['assignee_id'] == 'it-li'
    status, body = api.claim(number, token=second_token)
    assert status == 409
    assert 'error' in body
    assert api.rows() == before
    # Creation replay must not reset a claimed ticket to OPEN.
    replay_status, replay = api.post(CONTENT)
    assert replay_status == 200
    assert replay['ticket_number'] == number
    assert api.rows() == before


@pytest.mark.parametrize('attempt', range(5))
def test_claim_concurrent_it_requests_have_one_winner_matching_database(api, attempt):
    create_status, created = api.post(CONTENT)
    assert create_status == 201
    number = created['ticket_number']
    original = api.rows()[0]
    barrier = threading.Barrier(2)

    def claim(token):
        barrier.wait(timeout=5)
        return token, api.claim(number, token=token)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ['li-token', 'wang-token']))
    assert sorted(result[0] for _, result in results) == [200, 409]
    winner, (_, response) = next(item for item in results if item[1][0] == 200)
    loser_response = next(result[1] for _, result in results if result[0] == 409)
    assert 'error' in loser_response
    assert response == {'ticketNumber': number, 'title': CONTENT['title'], 'status': 'IN_PROGRESS'}
    winner_id = {'li-token': 'it-li', 'wang-token': 'it-wang'}[winner]
    assert api.rows() == [{**original, 'status': 'IN_PROGRESS', 'assignee_id': winner_id}]


@pytest.mark.parametrize('api', ['legacy'], indirect=True)
def test_claim_upgrades_legacy_database_and_preserves_existing_ticket(api, ticket_database):
    from ticket_app import create_app

    before = api.rows()
    assert len(before) == 1
    assert before[0]['id'] == 42
    status, body = api.claim('TKT-LEGACY')
    assert status == 200
    assert body == {'ticketNumber': 'TKT-LEGACY', 'title': '旧工单', 'status': 'IN_PROGRESS'}
    expected = [{**before[0], 'status': 'IN_PROGRESS', 'assignee_id': 'it-li'}]
    assert api.rows() == expected
    # Reopening an upgraded database must preserve both data and sessions.
    create_app(ticket_database)
    assert api.rows() == expected
    assert api.get()[1] == [{**body, 'description': '保留原描述'}]
    replay_status, replay = api.post({'title': '旧工单', 'description': '保留原描述'}, key='legacy-key')
    assert replay_status == 200 and replay['ticket_number'] == 'TKT-LEGACY'
    assert api.rows() == expected


def test_post_then_get_returns_created_ticket(api):
    assert api.rows() == []
    create_status, created = api.post(CONTENT, key='post-then-get', token='alice-token')
    assert create_status == 201
    number = created['ticket_number']
    assert isinstance(number, str) and number

    persisted = api.rows()
    assert len(persisted) == 1
    assert persisted[0]['employee_id'] == 'E001'
    assert persisted[0]['ticket_number'] == number
    assert persisted[0]['title'] == CONTENT['title']
    assert persisted[0]['description'] == CONTENT['description']
    assert persisted[0]['status'] == 'OPEN'

    query_status, tickets = api.get(token='alice-token')
    assert query_status == 200
    assert tickets == [
        {'ticketNumber': number, 'title': CONTENT['title'], 'description': CONTENT['description'], 'status': 'OPEN'}
    ]
    assert api.rows() == persisted


def test_get_returns_only_current_employees_tickets_matching_database(api):
    assert api.post(CONTENT, key='alice-1')[0] == 201
    assert api.post({'title': '打印机故障', 'description': '无法打印'}, key='alice-2')[0] == 201
    assert api.post({'title': '其他员工的工单', 'description': '私人描述'},
                    token='bob-token')[0] == 201
    before = api.rows()
    assert len(before) == 3
    expected = [
        {'ticketNumber': row['ticket_number'], 'title': row['title'], 'description': row['description'], 'status': row['status']}
        for row in before if row['employee_id'] == 'E001'
    ]
    assert len(expected) == 2

    for query, headers in [('', {}), ('?employee_id=E002', {'X-Employee-ID': 'E002'})]:
        status, body = api.get(query=query, extra_headers=headers)
        assert status == 200
        assert isinstance(body, list) and len(body) == 2
        assert sorted(body, key=lambda row: row['ticketNumber']) == sorted(
            expected, key=lambda row: row['ticketNumber'])
        assert all(set(row) == {'ticketNumber', 'title', 'description', 'status'} for row in body)
        assert api.rows() == before


def test_get_returns_empty_array_when_only_another_employee_has_tickets(api):
    assert api.post(CONTENT, token='bob-token')[0] == 201
    before = api.rows()
    assert len(before) == 1 and before[0]['employee_id'] == 'E002'
    status, body = api.get()
    assert status == 200
    assert body == []
    assert api.rows() == before


@pytest.mark.parametrize('token,expected', [
    (None, 401), ('unknown-token', 401), ('expired-token', 401),
    ('viewer-token', 403), ('broken-token', 403),
])
def test_get_requires_logged_in_employee(api, token, expected):
    assert api.post(CONTENT)[0] == 201
    before = api.rows()
    status, body = api.get(token=token, extra_headers={'X-Employee-ID': 'E001'})
    assert status == expected
    assert 'error' in body
    assert api.rows() == before


@pytest.mark.parametrize('token,expected', [
    (None, 401), ('unknown-token', 401), ('expired-token', 401),
    ('viewer-token', 403), ('broken-token', 403),
])
def test_requires_logged_in_employee(api, token, expected):
    status, body = api.post(CONTENT, token=token,
                            extra_headers={'X-Employee-ID': 'E999'})
    assert status == expected
    assert 'error' in body
    assert api.rows() == []


@pytest.mark.parametrize('payload', [
    {}, {'title': 'a'}, {'description': 'b'},
    {'title': '', 'description': 'b'}, {'title': ' \t\n', 'description': 'b'},
    {'title': 'a', 'description': ''}, {'title': 'a', 'description': ' \t\n'},
    {'title': None, 'description': 'b'}, {'title': 12, 'description': 'b'},
    {'title': True, 'description': 'b'}, {'title': [], 'description': 'b'},
    {'title': 'a', 'description': None}, {'title': 'a', 'description': 1},
    {'title': 'a', 'description': {}}, {'title': 'a', 'description': False},
    {**CONTENT, 'employee_id': 'E999'}, {**CONTENT, 'status': 'CLOSED'},
    {**CONTENT, 'unexpected': 'value'}, [], None, 'text', 123,
])
def test_invalid_body_has_no_side_effect(api, payload):
    status, body = api.post(payload)
    assert status == 400
    assert 'error' in body
    assert api.rows() == []
    # A rejected request must not consume its submission number.
    assert api.post(CONTENT)[0] == 201
    assert len(api.rows()) == 1


@pytest.mark.parametrize('key', [None, '', '   '])
def test_submission_number_is_required(api, key):
    status, body = api.post(CONTENT, key=key)
    assert status == 400
    assert 'error' in body
    assert api.rows() == []


@pytest.mark.parametrize('raw,content_type', [
    (b'{broken', 'application/json'), (b'', 'application/json'),
    (b'title=a&description=b', 'application/x-www-form-urlencoded'),
    (b'{"title":"a","title":"b","description":"c"}', 'application/json'),
])
def test_malformed_json(api, raw, content_type):
    status, body = api.post(raw=raw, content_type=content_type)
    assert status == 400
    assert 'error' in body
    assert api.rows() == []


def test_first_submission_persists_trimmed_content_and_identity(api):
    status, body = api.post({'title': '  电脑故障\t', 'description': '\n无法连接网络  '},
                            extra_headers={'X-Employee-ID': 'E999'})
    assert status == 201
    assert isinstance(body['ticket_number'], str) and body['ticket_number']
    rows = api.rows()
    assert len(rows) == 1
    assert rows[0]['ticket_number'] == body['ticket_number']
    assert rows[0]['employee_id'] == 'E001'
    assert rows[0]['title'] == CONTENT['title']
    assert rows[0]['description'] == CONTENT['description']
    assert rows[0]['status'] == 'OPEN'
    assert rows[0]['idempotency_key'] == 'submission-1'


def test_replay_uses_trimmed_content_and_returns_original_number(api):
    first_status, first = api.post(CONTENT)
    before = api.rows()
    status, replay = api.post({'title': '  电脑故障 ', 'description': '\n无法连接网络\t'})
    assert (first_status, status) == (201, 200)
    assert replay['ticket_number'] == first['ticket_number']
    assert api.rows() == before


@pytest.mark.parametrize('changed', [
    {**CONTENT, 'title': '其他故障'}, {**CONTENT, 'description': '其他描述'},
])
def test_conflict_preserves_original_ticket(api, changed):
    assert api.post(CONTENT)[0] == 201
    before = api.rows()
    status, body = api.post(changed)
    assert status == 409
    assert 'error' in body
    assert api.rows() == before
    assert api.post(CONTENT)[0] == 200
    assert api.rows() == before


def test_submission_numbers_are_scoped_to_employee(api):
    s1, b1 = api.post(CONTENT)
    s2, b2 = api.post(CONTENT, token='bob-token')
    assert (s1, s2) == (201, 201)
    assert b1['ticket_number'] != b2['ticket_number']
    assert {r['employee_id'] for r in api.rows()} == {'E001', 'E002'}
    assert len(api.rows()) == 2


def test_different_submission_numbers_create_different_tickets(api):
    s1, b1 = api.post(CONTENT, key='first')
    s2, b2 = api.post(CONTENT, key='second')
    assert (s1, s2) == (201, 201)
    assert b1['ticket_number'] != b2['ticket_number']
    assert len(api.rows()) == 2


@pytest.mark.parametrize('attempt', range(5))
def test_concurrent_identical_submissions_create_exactly_one_ticket(api, attempt):
    barrier = threading.Barrier(2)

    def submit():
        barrier.wait(timeout=5)
        return api.post(CONTENT)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: submit(), range(2)))
    assert sorted(status for status, _ in results) == [200, 201]
    numbers = {body['ticket_number'] for _, body in results}
    assert len(numbers) == 1
    rows = api.rows()
    assert len(rows) == 1
    assert rows[0]['ticket_number'] in numbers
    assert rows[0]['status'] == 'OPEN'
    assert rows[0]['title'] == CONTENT['title']
    assert rows[0]['description'] == CONTENT['description']


def test_concurrent_different_contents_preserve_winner(api):
    barrier = threading.Barrier(2)
    contents = [CONTENT, {**CONTENT, 'title': '另一个问题'}]

    def submit(content):
        barrier.wait(timeout=5)
        return content, api.post(content)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, contents))
    assert sorted(result[0] for _, result in results) == [201, 409]
    winner, (_, body) = next(item for item in results if item[1][0] == 201)
    rows = api.rows()
    assert len(rows) == 1
    assert rows[0]['title'] == winner['title']
    assert rows[0]['description'] == winner['description']
    assert rows[0]['ticket_number'] == body['ticket_number']
