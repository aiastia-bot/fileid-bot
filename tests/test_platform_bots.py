from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telegram.error import BadRequest

from db.core import get_session
from db.models import Collection, FileMapping, UserBot
from handlers.master import admin


async def test_platform_bots_pages_edit_one_message_and_preserve_filters(database, monkeypatch):
    monkeypatch.setattr('config.ADMIN_IDS', [99])
    monkeypatch.setattr('config.ROLE', 'standalone')
    monkeypatch.setattr(admin, 'get_bot_manager', lambda: SimpleNamespace(get_all_apps=lambda: {1: object()}))
    overview_query = AsyncMock()
    monkeypatch.setattr(admin, 'get_platform_stats', overview_query)

    page_size = admin.PLATFORM_BOTS_PAGE_SIZE
    total = page_size * 2 + 1
    async with get_session() as session:
        session.add_all([
            UserBot(id=i, bot_username=f'pagebot{i:02d}', bot_firstname='<文件 Bot>',
                    owner_id=99, bot_id=1000 + i, bot_token=f'test-{i}',
                    created_at=f'2025-01-{i:02d} 00:00:00',
                    node_id='worker-2' if i == 2 else 'local')
            for i in range(1, total + 1)
        ])
        session.add_all([
            UserBot(id=100, bot_username='emptybot', owner_id=99, bot_token='empty'),
            UserBot(id=101, bot_username='revokedbot', owner_id=99, bot_token='revoked', status='revoked'),
            UserBot(id=102, bot_username='deletedbot', owner_id=99, bot_token='deleted', status='deleted'),
            UserBot(id=103, bot_username='bannedbot', owner_id=99, bot_token='banned', status='banned'),
        ])
        session.add_all([
            FileMapping(bot_db_id=i, code=f'file{i}', file_type='photo',
                        telegram_file_id=f'id{i}', user_id=1, created_at='2000-01-01')
            for i in range(1, total + 1)
        ])
        session.add(FileMapping(bot_db_id=1, code='today', file_type='photo',
                                telegram_file_id='today', user_id=1, created_at=date.today().isoformat()))
        session.add_all([
            FileMapping(bot_db_id=total, code=f'new{i}', file_type='photo',
                        telegram_file_id=f'new{i}', user_id=1, created_at=date.today().isoformat())
            for i in range(2)
        ])
        session.add_all([
            FileMapping(bot_db_id=total - 1, code=f'old{i}', file_type='photo',
                        telegram_file_id=f'old{i}', user_id=1, created_at='2000-01-01')
            for i in range(3)
        ])
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        session.add(FileMapping(bot_db_id=2, code='ydb2', file_type='photo',
                                telegram_file_id='ydb2', user_id=1, created_at=yesterday))
        session.add_all([
            FileMapping(bot_db_id=3, code=f'ydb3{i}', file_type='photo',
                        telegram_file_id=f'ydb3{i}', user_id=1, created_at=yesterday)
            for i in range(2)
        ])
        session.add(Collection(bot_db_id=1, code='collection', status='completed'))
        await session.commit()

    reply = AsyncMock()
    send_message = AsyncMock()
    message = SimpleNamespace(reply_text=reply)
    admin_user = SimpleNamespace(id=99)
    update = SimpleNamespace(effective_user=admin_user, message=message)
    context = SimpleNamespace(args=['bots'], bot=SimpleNamespace(send_message=send_message))
    await admin.platform_stats_cmd(update, context)

    reply.assert_awaited_once()
    first_page = reply.call_args.args[0]
    assert f'第 1/3 页 · 共 {total} 个' in first_page
    assert '@pagebot01' in first_page and '&lt;文件 Bot&gt;' in first_page
    assert '🟢 运行中' in first_page and '🔴 未加载' in first_page
    assert '文件 2 · 今日 +1 · 昨日 +0 · 集合 1 · 用户 1' in first_page
    assert '@emptybot' not in first_page
    page_buttons = reply.call_args.kwargs['reply_markup'].inline_keyboard[1]
    assert [button.text for button in page_buttons] == ['· 1 ·', '2', '3']

    query = SimpleNamespace(data=page_buttons[2].callback_data, message=message, from_user=admin_user,
                            answer=AsyncMock(), edit_message_text=AsyncMock())
    callback_update = SimpleNamespace(callback_query=query)
    await admin.platform_bots_callback(callback_update, context)
    query.edit_message_text.assert_awaited_once()
    last_page = query.edit_message_text.call_args.args[0]
    assert '第 3/3 页' in last_page
    assert f'@pagebot{total:02d}' in last_page and '@pagebot01' not in last_page

    sort_buttons = query.edit_message_text.call_args.kwargs['reply_markup'].inline_keyboard[-1]
    query.data = next(button.callback_data for button in sort_buttons if button.text == '今日新增')
    await admin.platform_bots_callback(callback_update, context)
    by_today = query.edit_message_text.call_args.args[0]
    assert '第 1/3 页' in by_today and '按今日新增 ↓' in by_today
    assert by_today.index(f'@pagebot{total:02d}') < by_today.index('@pagebot01')
    assert '文件 3 · 今日 +2' in by_today

    markup = query.edit_message_text.call_args.kwargs['reply_markup'].inline_keyboard
    assert markup[0][-1].callback_data == 'platform_bots|active|2|today'
    assert markup[1][-1].callback_data == 'platform_bots|active|3|today'
    assert markup[-2][-1].callback_data == 'platform_bots|all|1|today'
    query.data = markup[0][-1].callback_data
    await admin.platform_bots_callback(callback_update, context)
    assert '第 2/3 页' in query.edit_message_text.call_args.args[0]
    assert '按今日新增 ↓' in query.edit_message_text.call_args.args[0]

    for sort, first_id, second_id in [('created', total, total - 1), ('files', total - 1, total)]:
        query.data = f'platform_bots|active|1|{sort}'
        await admin.platform_bots_callback(callback_update, context)
        sorted_page = query.edit_message_text.call_args.args[0]
        assert sorted_page.index(f'@pagebot{first_id:02d}') < sorted_page.index(f'@pagebot{second_id:02d}')

    query.data = next(button.callback_data for button in sort_buttons if button.text == '昨日新增')
    await admin.platform_bots_callback(callback_update, context)
    by_yesterday = query.edit_message_text.call_args.args[0]
    assert '按昨日新增 ↓' in by_yesterday
    # 昨日有新增的排前：bot3（2 个）→ bot2（1 个）→ 无新增的
    assert by_yesterday.index('@pagebot03') < by_yesterday.index('@pagebot02')
    assert by_yesterday.index('@pagebot02') < by_yesterday.index('@pagebot01')
    assert '文件 3 · 今日 +0 · 昨日 +2' in by_yesterday
    assert '文件 2 · 今日 +0 · 昨日 +1' in by_yesterday

    monkeypatch.setattr('config.ROLE', 'master')
    query.data = 'platform_bots|active|1'
    await admin.platform_bots_callback(callback_update, context)
    worker_page = query.edit_message_text.call_args.args[0]
    assert '已分配至 worker-2 · 运行待确认' in worker_page
    assert '未分配 Worker' in worker_page

    for status, username in [('revoked', 'revokedbot'), ('banned', 'bannedbot'), ('all', 'emptybot')]:
        query.data = f'platform_bots|{status}|1'
        await admin.platform_bots_callback(callback_update, context)
        filtered = query.edit_message_text.call_args.args[0]
        assert f'@{username}' in filtered and '@deletedbot' not in filtered

    send_message.assert_not_awaited()
    overview_query.assert_not_awaited()


async def test_platform_bots_callback_checks_admin_and_tolerates_unchanged_page(monkeypatch):
    monkeypatch.setattr('config.ADMIN_IDS', [99])
    page_query = AsyncMock(return_value=([], 0, 1))
    monkeypatch.setattr(admin, 'get_platform_bot_page', page_query)
    query = SimpleNamespace(
        data='platform_bots|active|1', message=object(), from_user=SimpleNamespace(id=7),
        answer=AsyncMock(), edit_message_text=AsyncMock(side_effect=BadRequest('Message is not modified')),
    )
    await admin.platform_bots_callback(SimpleNamespace(callback_query=query), None)
    assert query.answer.call_args.kwargs['show_alert'] is True
    page_query.assert_not_awaited()
    query.edit_message_text.assert_not_awaited()

    query.from_user.id = 99
    await admin.platform_bots_callback(SimpleNamespace(callback_query=query), None)
    assert '暂无有文件记录的活跃 Bot' in query.edit_message_text.call_args.args[0]
